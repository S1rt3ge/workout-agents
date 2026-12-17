"""Experiment arms and the Anthropic provider against a fake model; no network is used."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from experiments import runner
from experiments.client import MeasuredAnthropic
from experiments.data import CATALOG, PROFILES, baseline_knowledge, request_for
from workout_agent.agents import prompts, schedule_maker
from workout_agent.agents.common import resolve_model
from workout_agent.core.config import Settings
from workout_agent.services.anthropic_client import AnthropicClient, anthropic_api_key
from workout_agent.services.runtime import AppRuntime

FIXTURE = Path(__file__).parent / "fixtures" / "anthropic_messages_response.json"
FAKE_KEY = "fake-key-for-tests-only"
PROFILE = {profile["case_id"]: profile for profile in PROFILES}
NAMES = {row["exercise_id"]: row["name"] for row in CATALOG}
WORKFLOW_ROLE_CALLS = 6  # N01 has no constraints, so constraint_receiver makes no call


def eligible_ids(case_id):
    request = request_for(PROFILE[case_id], "test", 1)
    return [row["exercise_id"] for row in baseline_knowledge(request)["exercise_catalog"]]


def single_call_plan(exercise_ids, days, *, sets=3, reps="10", rest=60, rpe=7.0):
    return {
        "plan_id": "single-agent-plan",
        "request_id": "test",
        "weeks": 1,
        "weekly_schedule": [
            {
                "week_number": 1,
                "days": [
                    {
                        "day_name": day,
                        "focus": "Full Body",
                        "recovery_hours_after_day": 48,
                        "exercises": [
                            {
                                "exercise_id": exercise_id,
                                "exercise_name": NAMES.get(exercise_id, "Made Up Exercise"),
                                "sets": sets,
                                "reps": reps,
                                "rest_seconds": rest,
                                "target_rpe": rpe,
                            }
                            for exercise_id in exercise_ids
                        ],
                    }
                    for day in days
                ],
            }
        ],
        "progression_targets": [
            {
                "week_number": 1,
                "volume_multiplier": 1.0,
                "intensity_delta_pct": 0.0,
                "target_rpe": rpe,
            }
        ],
        "explanations": [{"decision_id": "single", "title": "Single call", "rationale": "Fake."}],
        "status": "approved",
    }


def role_answers(case_id, days, **overrides):
    """Valid fake answers keyed by each role's system prompt."""

    answers = {
        prompts.INFORMATION_RECEIVER_PROMPT: {
            "normalized_goals": ["general fitness"],
            "primary_goal": "general fitness",
            "training_style": "balanced",
            "focus_areas": ["full body"],
        },
        prompts.CONSTRAINT_RECEIVER_PROMPT: {"lookup_terms": []},
        prompts.EXERCISE_SELECTOR_PROMPT: {"selected_exercise_ids": eligible_ids(case_id)},
        prompts.SCHEDULE_MAKER_PROMPT: {
            "day_templates": [
                {"day_name": day, "focus": "Full Body", "recovery_hours_after_day": 48}
                for day in days
            ]
        },
        prompts.PROGRESS_PLANNER_PROMPT: {
            "targets": [
                {
                    "week_number": 1,
                    "volume_multiplier": 1.0,
                    "intensity_delta_pct": 0.0,
                    "rep_adjustment": 0,
                    "target_rpe": 7.0,
                }
            ]
        },
        prompts.RISK_ASSESSMENT_PROMPT: {"has_critical_issues": False, "issues": []},
        prompts.EXPLAINABILITY_PROMPT: {
            "explanations": [{"decision_id": "model", "title": "Model", "rationale": "Fake."}]
        },
        runner.BASELINE_PROMPT: single_call_plan(eligible_ids(case_id)[:4], days),
    }
    answers.update(overrides)
    return answers


@pytest.fixture
def fake_llm(monkeypatch):
    """Route every httpx client to a fake model server for both providers."""

    fake = {"answers": {}, "requests": []}
    real_client = httpx.AsyncClient

    def text_for(system_prompt):
        answer = fake["answers"][system_prompt]
        return answer if isinstance(answer, str) else json.dumps(answer)

    def handler(request):
        fake["requests"].append(request)
        path = request.url.path
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "fake-model"}]})
        if path == "/api/version":
            return httpx.Response(200, json={"version": "fake"})
        if path.startswith("/v1/models/"):
            return httpx.Response(200, json={"id": path.rsplit("/", 1)[1], "type": "model"})
        body = json.loads(request.content)
        if path == "/api/chat":
            return httpx.Response(
                200,
                json={
                    "message": {"content": text_for(body["messages"][0]["content"])},
                    "prompt_eval_count": 10,
                    "eval_count": 5,
                    "done_reason": "stop",
                },
            )
        if path == "/v1/messages":
            recorded = json.loads(FIXTURE.read_text())
            recorded["content"][-1]["text"] = text_for(body["system"])
            return httpx.Response(200, json=recorded)
        return httpx.Response(404)

    def client(*args, **kwargs):
        return real_client(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    return fake


async def run_arms(tmp_path, arms, *, provider="ollama", case_id="N01"):
    args = SimpleNamespace(
        mode="llm",
        arms=",".join(arms),
        provider=provider,
        anthropic_version="2026-10-21",
        anthropic_effort="high",
        output=str(tmp_path / f"out-{provider}"),
        base_url=runner.DEFAULT_BASE_URLS[provider],
        model="fake-model",
        profiles=case_id,
        repeats=1,
        weeks=1,
        seed=20261008,
        temperature=0.2,
        timeout=10,
        num_ctx=2048,
        num_predict=12288,
        num_thread=8,
    )
    await runner.run(args)
    outdir = Path(args.output)
    rows = [json.loads(line) for line in (outdir / "results.jsonl").read_text().splitlines()]
    return {row["arm"]: row for row in rows}, outdir


@pytest.mark.parametrize("provider", ["ollama", "anthropic"])
async def test_every_arm_runs_end_to_end_on_one_profile(tmp_path, fake_llm, provider):
    fake_llm["answers"] = role_answers("N01", ["Monday", "Thursday"])
    results, outdir = await run_arms(tmp_path, runner.ARMS, provider=provider)

    assert set(results) == set(runner.ARMS)
    expected_calls = {
        "deterministic": 0,
        "single_agent": 1,
        "single_call": 1,
        "single_call_repair": 1,
        "multi_agent": WORKFLOW_ROLE_CALLS,
        "workflow_full": WORKFLOW_ROLE_CALLS,
        "workflow_no_repair": WORKFLOW_ROLE_CALLS,
    }
    for arm, row in results.items():
        assert row["generation_status"] != "failed", (arm, row["errors"])
        assert row["plan"] is not None, arm
        assert row["inference"]["http_calls"] == expected_calls[arm], arm
        assert row["inference"]["token_counts_complete"], arm
    assert results["single_call_repair"]["single_call_plan"]["plan_id"] == "single-agent-plan"
    assert results["single_call"]["plan"]["plan_id"] == "single-agent-plan"
    assert results["workflow_no_repair"]["llm_failure_events"] == 0

    manifest = json.loads((outdir / "manifest.json").read_text())
    assert manifest["arms"] == runner.ARMS
    assert manifest["configuration"]["provider"] == provider
    logged = "".join(path.read_text() for path in outdir.rglob("*") if path.is_file())
    assert FAKE_KEY not in logged
    if provider == "anthropic":
        assert manifest["environment"]["temperature_settable"] is False
        assert results["workflow_full"]["inference"]["prompt_tokens"] == 812 * 6
        assert results["workflow_full"]["inference"]["thinking_tokens"] == 241 * 6


@pytest.mark.parametrize(
    "bad_answer",
    ["this is not json", {"selected_exercise_ids": ["made_up_exercise"]}],
    ids=["invalid_json", "id_outside_candidates"],
)
async def test_workflow_no_repair_fails_where_workflow_full_falls_back(
    tmp_path, fake_llm, bad_answer
):
    fake_llm["answers"] = role_answers(
        "N01", ["Monday", "Thursday"], **{prompts.EXERCISE_SELECTOR_PROMPT: bad_answer}
    )
    results, _ = await run_arms(tmp_path, ["workflow_no_repair", "workflow_full"])

    strict = results["workflow_no_repair"]
    assert strict["generation_status"] == "failed"
    assert strict["plan"] is None
    assert any(
        "exercise_selector" in (error.get("details") or "") for error in strict["errors"]
    ), strict["errors"]
    assert not strict["metrics"]["technical_pass"]
    # The failed role stops the attempt: no later role is called.
    assert {call["stage"] for call in strict["calls"]} == {
        "information_receiver",
        "exercise_selector",
    }

    full = results["workflow_full"]
    assert full["plan"] is not None
    assert full["generation_status"] != "failed"
    scheduled = {
        exercise["exercise_id"]
        for week in full["plan"]["weekly_schedule"]
        for day in week["days"]
        for exercise in day["exercises"]
    }
    assert scheduled and "made_up_exercise" not in scheduled


async def test_single_call_repair_applies_the_workflow_repair_rules(
    tmp_path, fake_llm, monkeypatch
):
    # S06: unknown condition (must need review), three days, 45 minutes, all equipment.
    days = ["Monday", "Wednesday", "Friday"]
    eligible = eligible_ids("S06")
    answer = single_call_plan(
        [*eligible[:2], "made_up_exercise"], days, sets=10, reps="60 s", rest=300, rpe=9.0
    )
    fake_llm["answers"] = role_answers("S06", days, **{runner.BASELINE_PROMPT: answer})
    fitted = []
    real_fit = schedule_maker.fit_day_to_budget

    def spy_fit(day, minutes, **kwargs):
        fitted.append(day.day_name)
        return real_fit(day, minutes, **kwargs)

    monkeypatch.setattr(schedule_maker, "fit_day_to_budget", spy_fit)
    results, _ = await run_arms(
        tmp_path, ["single_call", "single_call_repair"], case_id="S06"
    )

    raw = results["single_call"]
    assert raw["plan"]["status"] == "approved"
    assert not raw["metrics"]["catalog_grounded"]
    assert not raw["metrics"]["unknown_constraint_review"]

    repaired = results["single_call_repair"]
    plan = repaired["plan"]
    assert repaired["single_call_plan"]["status"] == "approved"
    assert repaired["inference"]["http_calls"] == 1
    scheduled = [
        exercise
        for week in plan["weekly_schedule"]
        for day in week["days"]
        for exercise in day["exercises"]
    ]
    # Eligibility filtering and selection repair.
    assert "made_up_exercise" not in {exercise["exercise_id"] for exercise in scheduled}
    assert {exercise["exercise_id"] for exercise in scheduled} <= set(eligible)
    assert len({exercise["exercise_id"] for exercise in scheduled}) > 2
    # Time fitting.
    assert fitted == days
    assert all(
        day["estimated_duration_minutes"] <= 45
        for week in plan["weekly_schedule"]
        for day in week["days"]
    )
    # Fixed progression replaces the single call's own target.
    assert plan["progression_targets"][0]["target_rpe"] == 7.0
    assert "phase 1" in plan["progression_targets"][0]["notes"]
    # Status assessment flags the unknown condition the single call approved.
    assert plan["status"] == "needs_review"
    assert repaired["metrics"]["unknown_constraint_review"]
    assert repaired["metrics"]["catalog_grounded"]


async def test_single_call_repair_falls_back_when_the_single_answer_is_unusable(
    tmp_path, fake_llm
):
    fake_llm["answers"] = role_answers(
        "N01", ["Monday", "Thursday"], **{runner.BASELINE_PROMPT: {"incorrect": True}}
    )
    results, _ = await run_arms(tmp_path, ["single_call", "single_call_repair"])

    assert results["single_call"]["generation_status"] == "failed"
    repaired = results["single_call_repair"]
    assert repaired["single_call_plan"] is None
    assert repaired["errors"][0]["agent"] == "single_call"
    assert repaired["plan"] is not None
    assert repaired["plan"]["status"] == "needs_review"


async def test_anthropic_client_builds_messages_request_and_parses_recorded_response():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=json.loads(FIXTURE.read_text()))

    client = AnthropicClient(api_key=FAKE_KEY, version="2026-10-21", max_tokens=12288)
    await client._client.aclose()
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://api.anthropic.com",
        headers=dict(client._client.headers),
    )
    output = await client.chat_json(
        model="claude-sonnet-5-5", system_prompt="system text", user_payload={"a": 1}
    )
    await client.aclose()

    assert output["normalized_goals"] == ["general fitness"]
    assert len(seen) == 1
    request = seen[0]
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == FAKE_KEY
    assert request.headers["anthropic-version"] == "2026-10-21"
    body = json.loads(request.content)
    assert body == {
        "model": "claude-sonnet-5-5",
        "max_tokens": 12288,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": "high"},
        "system": "system text",
        "messages": [{"role": "user", "content": body["messages"][0]["content"]}],
    }
    assert "temperature" not in body
    assert body["messages"][0]["content"].startswith("Return ONLY valid JSON")


async def test_measured_anthropic_logs_tokens_limit_hits_and_never_the_key(tmp_path):
    recorded = json.loads(FIXTURE.read_text())
    recorded["stop_reason"] = "max_tokens"

    client = MeasuredAnthropic(
        api_key=FAKE_KEY,
        version="2026-10-21",
        effort="high",
        base_url="https://api.anthropic.com",
        timeout=10,
        raw_path=tmp_path / "raw.jsonl",
        seed=7,
        temperature=0.2,
        num_ctx=2048,
        num_predict=100,
    )
    await client._client.aclose()
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=recorded)),
        base_url="https://api.anthropic.com",
        headers=dict(client._client.headers),
    )
    await client.chat_json(model="claude-sonnet-5-5", system_prompt="s", user_payload={})
    await client.aclose()

    summary = client.summary()
    assert summary["http_calls"] == 1
    assert summary["prompt_tokens"] == 812
    assert summary["output_tokens"] == 296
    assert summary["thinking_tokens"] == 241
    assert summary["generation_token_limit_hits"] == 1
    assert client.calls[0]["wall_seconds"] >= 0
    raw = (tmp_path / "raw.jsonl").read_text()
    assert FAKE_KEY not in raw
    request = json.loads(raw.splitlines()[0])["request"]
    assert request["max_tokens"] == 100
    assert "temperature" not in request


def test_api_key_comes_only_from_the_environment(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        anthropic_api_key()
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    assert anthropic_api_key() == FAKE_KEY


def test_app_selects_provider_from_settings(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    anthropic = AppRuntime(Settings(LLM_PROVIDER="anthropic"))
    ollama = AppRuntime(Settings())
    assert isinstance(anthropic.ollama_client, AnthropicClient)
    assert type(ollama.ollama_client).__name__ == "OllamaClient"
    state = {"runtime": {"settings": anthropic.settings}, "use_eval_model": False}
    assert resolve_model(state) == "claude-sonnet-5-5"
    state = {"runtime": {"settings": ollama.settings}, "use_eval_model": False}
    assert resolve_model(state) == "qwen2.5:1.5b"


def test_cli_defaults_keep_the_evaluated_ollama_configuration(monkeypatch):
    captured = {}

    async def fake_run(args):
        captured["args"] = args

    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setattr(runner, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["runner", "--mode", "llm", "--output", "unused"])
    runner.main()
    args = captured["args"]
    assert (args.provider, args.base_url, args.model, args.arms) == (
        "ollama",
        "http://127.0.0.1:11434",
        "qwen2.5:0.5b",
        None,
    )
    assert args.temperature == 0.2
