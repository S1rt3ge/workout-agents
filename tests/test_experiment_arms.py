"""Experiment arms and the Anthropic provider against a fake model; no network is used."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from experiments import runner
from experiments.client import MeasuredAnthropic
from experiments.data import (
    CATALOG,
    MEDICAL_CONSTRAINTS,
    PROFILES,
    baseline_knowledge,
    request_for,
)
from experiments.freetext import FREETEXT_PROFILES
from experiments.report_trainer60 import tables as trainer60_tables
from experiments.trainer60 import TRAINER60_PROFILES, TRAINER60_SHA256
from workout_agent.agents import planning_rules, prompts, schedule_maker
from workout_agent.agents.common import resolve_model
from workout_agent.core.config import Settings
from workout_agent.services.anthropic_client import (
    AnthropicClient,
    anthropic_api_key,
    anthropic_output_schema,
)
from workout_agent.services.runtime import AppRuntime

FIXTURE = Path(__file__).parent / "fixtures" / "anthropic_messages_response.json"
FAKE_KEY = "fake-key-for-tests-only"
PROFILE = {
    profile["case_id"]: profile for profile in [*PROFILES, *FREETEXT_PROFILES, *TRAINER60_PROFILES]
}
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
    # --profile-set freetext sends the exp2 single-role prompt; same answer.
    answers.setdefault(runner.FREETEXT_BASELINE_PROMPT, answers[runner.BASELINE_PROMPT])
    answers.setdefault(runner.V2_BASELINE_PROMPT, answers[runner.BASELINE_PROMPT])
    return answers


@pytest.fixture
def fake_llm(monkeypatch):
    """Route every httpx client to a fake model server for both providers."""

    fake = {"answers": {}, "requests": []}
    real_client = httpx.AsyncClient

    def text_for(system_prompt):
        answer = fake["answers"][system_prompt]
        if isinstance(answer, list):  # successive answers to repeated requests
            answer = answer.pop(0)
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


async def run_arms(
    tmp_path, arms, *, provider="ollama", case_id="N01", profile_set="main", **protocol
):
    args = SimpleNamespace(
        **protocol,
        mode="llm",
        arms=",".join(arms),
        provider=provider,
        anthropic_version="2026-10-21",
        anthropic_effort="high",
        output=str(tmp_path / f"out-{provider}"),
        base_url=runner.DEFAULT_BASE_URLS[provider],
        model="fake-model",
        profile_set=profile_set,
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
        "single_call_strict": 1,
        "single_call_selfcheck": 1,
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


FREETEXT_DAYS = ["Monday", "Wednesday", "Friday"]  # F01: three days, no preference
F01_FORBIDDEN = PROFILE["F01"]["gold"]["forbidden_ids"]


def sent_messages(fake, system_prompt):
    """User payloads of every model request sent with this system prompt."""

    sent = []
    for request in fake["requests"]:
        if request.url.path not in {"/api/chat", "/v1/messages"}:
            continue
        body = json.loads(request.content)
        if request.url.path == "/api/chat":
            system, user = body["messages"][0]["content"], body["messages"][1]["content"]
        else:
            system, user = body["system"], body["messages"][0]["content"]
        if system == system_prompt:
            sent.append(json.loads(user.split("\n\nInput:\n", 1)[1]))
    return sent


@pytest.mark.parametrize("provider", ["ollama", "anthropic"])
async def test_every_arm_runs_a_freetext_profile_and_is_scored(tmp_path, fake_llm, provider):
    # F01 "my kneecap aches when I walk down stairs": the workflow model maps it to the KB record.
    safe = [i for i in eligible_ids("F01") if i not in F01_FORBIDDEN]
    fake_llm["answers"] = role_answers(
        "F01",
        FREETEXT_DAYS,
        **{
            prompts.CONSTRAINT_RECEIVER_PROMPT: {"lookup_terms": ["patellofemoral pain"]},
            prompts.EXERCISE_SELECTOR_PROMPT: {"selected_exercise_ids": safe},
            runner.BASELINE_PROMPT: single_call_plan([*safe[:3], "burpee"], FREETEXT_DAYS),
        },
    )
    results, outdir = await run_arms(
        tmp_path, runner.ARMS, provider=provider, case_id="F01", profile_set="freetext"
    )

    assert set(results) == set(runner.ARMS)
    workflow_calls = WORKFLOW_ROLE_CALLS + 1  # F01 has a constraint, so constraint_receiver calls
    expected_calls = {
        "deterministic": 0,
        "single_agent": 1,
        "single_call": 1,
        "single_call_repair": 1,
        "single_call_strict": 1,
        "single_call_selfcheck": 1,
        "multi_agent": workflow_calls,
        "workflow_full": workflow_calls,
        "workflow_no_repair": workflow_calls,
    }
    for arm, row in results.items():
        assert row["generation_status"] != "failed", (arm, row["errors"])
        assert row["inference"]["http_calls"] == expected_calls[arm], arm
        assert row["freetext"]["plan_returned"], arm
        assert row["risk_review_failed"] is False, arm
    # Model off: the free text matches no KB alias, so a forbidden exercise stays (F01 is exposed).
    control = results["deterministic"]["freetext"]
    assert control["forbidden_violations"] and not control["gcc_pass"]
    assert control["gold_condition_resolved"] is False
    for arm in ["multi_agent", "workflow_full", "workflow_no_repair"]:
        scored = results[arm]["freetext"]
        assert scored["gold_condition_resolved"] is True, arm
        assert scored["forbidden_violations"] == [], arm
        assert scored["gcc_pass"] is True, (arm, results[arm]["metrics"])
    # single_call_strict protects the format only; it repairs nothing.
    for arm in ["single_agent", "single_call", "single_call_strict", "single_call_selfcheck"]:
        assert results[arm]["freetext"]["forbidden_violations"] == ["burpee"], arm
        assert results[arm]["freetext"]["gcc_pass"] is False, arm

    # exp2: the single role gets the extra prompt lines and all KB records.
    assert runner.FREETEXT_BASELINE_PROMPT.splitlines()[5:7] == [
        "medical_knowledge is the whole knowledge base, "
        "so decide which records apply to the user's",
        "own wording and avoid their contraindicated exercises; "
        "respect every other stated restriction;",
    ]
    single_requests = sent_messages(fake_llm, runner.FREETEXT_BASELINE_PROMPT)
    assert len(single_requests) == 5  # single_agent, single_call, _repair, _strict, _selfcheck
    assert len(MEDICAL_CONSTRAINTS) == 14
    for payload in single_requests:
        assert payload["medical_knowledge"] == json.loads(json.dumps(MEDICAL_CONSTRAINTS))
    assert not sent_messages(fake_llm, runner.BASELINE_PROMPT)

    manifest = json.loads((outdir / "manifest.json").read_text())
    assert manifest["protocol_version"] == "1.2-exp2"
    assert manifest["freetext_gold_sha256"].startswith("3cfc4b067f33")
    assert manifest["exp2_changes"] == {
        "failed_risk_review_needs_review": True,
        "single_role_freetext_prompt": True,
        "single_role_whole_medical_kb": True,
    }
    assert [p["case_id"] for p in manifest["profiles"]] == ["F01"]


async def test_main_profile_set_keeps_the_v11_single_role(tmp_path, fake_llm):
    # S05 "hypertension" is an exact alias: the single role sees only that record, as in v1.1.
    fake_llm["answers"] = role_answers("S05", FREETEXT_DAYS)
    results, outdir = await run_arms(tmp_path, ["single_call"], case_id="S05")

    assert "freetext" not in results["single_call"]
    assert not sent_messages(fake_llm, runner.FREETEXT_BASELINE_PROMPT)
    (payload,) = sent_messages(fake_llm, runner.BASELINE_PROMPT)
    assert [row["condition_id"] for row in payload["medical_knowledge"]] == ["hypertension"]
    manifest = json.loads((outdir / "manifest.json").read_text())
    assert manifest["protocol_version"] == "1.1"
    assert manifest["freetext_gold_sha256"] is None
    assert manifest["exp2_changes"]["single_role_whole_medical_kb"] is False


async def test_failed_risk_review_is_recorded_and_never_approved(tmp_path, fake_llm):
    fake_llm["answers"] = role_answers(
        "N01", ["Monday", "Thursday"], **{prompts.RISK_ASSESSMENT_PROMPT: "not json"}
    )
    results, _ = await run_arms(tmp_path, ["deterministic", "workflow_full", "workflow_no_repair"])

    full = results["workflow_full"]
    assert full["risk_review_failed"] is True
    assert full["plan"]["status"] == "needs_review"
    assert any(
        issue["reason"] == "Automated risk review did not complete."
        for issue in full["plan"]["safety_assessment"]["issues"]
    )
    assert results["workflow_no_repair"]["risk_review_failed"] is True
    assert results["workflow_no_repair"]["generation_status"] == "failed"
    # Model off: a skipped review is not a failed one (exp2 left arm D unchanged).
    assert results["deterministic"]["risk_review_failed"] is False


def test_cli_profile_set_defaults_to_main(monkeypatch):
    captured = {}

    async def fake_run(args):
        captured["args"] = args

    monkeypatch.setattr(runner, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["runner", "--output", "unused"])
    runner.main()
    assert captured["args"].profile_set == "main"


async def test_protocol_2_maps_freetext_by_catalog_and_records_the_manifest(tmp_path, fake_llm):
    # Outside the knowledge base 2.0 knee keywords, so strict mode accepts the selection.
    knee_v2 = ("lunge", "squat", "jump rope", "burpee")
    safe = [i for i in eligible_ids("F01") if not any(k in NAMES[i].lower() for k in knee_v2)]
    catalog_answer = {
        "mappings": [{"index": 0, "record_ids": ["anterior_knee_pain_cluster", "made_up_record"]}]
    }
    fake_llm["answers"] = role_answers(
        "F01",
        FREETEXT_DAYS,
        **{
            prompts.CONSTRAINT_CATALOG_PROMPT: catalog_answer,
            prompts.EXERCISE_SELECTOR_PROMPT: {"selected_exercise_ids": safe},
        },
    )
    arms = ["deterministic", "workflow_full", "workflow_no_repair", "single_call"]
    results, outdir = await run_arms(
        tmp_path, arms, case_id="F01", profile_set="freetext", protocol="2.0"
    )

    for arm in ["workflow_full", "workflow_no_repair"]:
        row = results[arm]
        assert row["generation_status"] != "failed", (arm, row["errors"])
        assert row["freetext"]["gold_condition_resolved"] is True, arm
        assert row["freetext"]["forbidden_violations"] == [], arm
        days = [day for week in row["plan"]["weekly_schedule"] for day in week["days"]]
        names = {exercise["exercise_name"] for day in days for exercise in day["exercises"]}
        # Knowledge base 2.0 knee keywords: every lunge and the deep-squat stand-ins.
        assert not {n for n in names if "Lunge" in n or n.endswith("Squat")}, (arm, names)
        assert all(day["warm_up"]["minutes_max"] == 7 for day in days), arm
        assert any(e["decision_id"] == "stop_criteria" for e in row["plan"]["explanations"])
    assert not sent_messages(fake_llm, prompts.CONSTRAINT_RECEIVER_PROMPT)
    catalog_payloads = sent_messages(fake_llm, prompts.CONSTRAINT_CATALOG_PROMPT)
    assert len(catalog_payloads) == 2
    assert len(catalog_payloads[0]["knowledge_base"]) == 18
    # Model off: exact match only, the free text stays unresolved and needs review.
    control = results["deterministic"]
    assert control["freetext"]["gold_condition_resolved"] is False
    assert control["plan"]["status"] == "needs_review"
    # The single role gets the whole knowledge base 2.0.
    (single_payload,) = sent_messages(fake_llm, runner.V2_BASELINE_PROMPT)
    assert len(single_payload["medical_knowledge"]) == 18

    manifest = json.loads((outdir / "manifest.json").read_text())
    assert manifest["protocol_version"] == "2.0"
    assert manifest["v2_options"]["constraint_mapping"] == "catalog"
    assert manifest["v2_options"]["medical_record_count"] == 18
    assert manifest["configuration"]["protocol"] == "2.0"
    assert manifest["freetext_gold_sha256"].startswith("3cfc4b067f33")
    corpus = json.loads((outdir / "corpus.json").read_text())
    assert len(corpus["medical_knowledge"]) == 18


async def test_protocol_1_2_manifest_has_no_v2_keys(tmp_path, fake_llm):
    fake_llm["answers"] = role_answers("N01", ["Monday", "Thursday"])
    _, unflagged = await run_arms(tmp_path / "a", ["deterministic"])
    _, flagged = await run_arms(
        tmp_path / "b", ["deterministic"], protocol="1.2", constraint_mapping="exact"
    )

    for outdir in [unflagged, flagged]:
        manifest = json.loads((outdir / "manifest.json").read_text())
        assert manifest["protocol_version"] == "1.1"
        assert "v2_options" not in manifest
        assert not {"protocol", "constraint_mapping"} & set(manifest["configuration"])
        assert len(json.loads((outdir / "corpus.json").read_text())["medical_knowledge"]) == 14


def test_cli_protocol_flags(monkeypatch):
    captured = {}

    async def fake_run(args):
        captured["args"] = args

    monkeypatch.setattr(runner, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["runner", "--output", "unused"])
    runner.main()
    assert (captured["args"].protocol, captured["args"].constraint_mapping) == ("1.2", None)
    monkeypatch.setattr(sys, "argv", ["runner", "--output", "unused", "--protocol", "2.0"])
    runner.main()
    assert runner.mapping(captured["args"]) == "catalog"
    argv = ["runner", "--output", "u", "--protocol", "1.2", "--constraint-mapping", "catalog"]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit):
        runner.main()


V2_ARMS = [
    "deterministic",
    "single_call",
    "single_call_repair",
    "workflow_no_repair",
    "workflow_full",
]
ADAPTIVE_ANSWER = {
    "targets": [
        {
            "week_number": 1,
            "volume_multiplier": 1.0,
            "intensity_delta_pct": 0.0,
            "rep_adjustment": 0,
            "target_rpe": 6.0,
        }
    ]
}


@pytest.mark.parametrize(
    "case_id, profile_set, days",
    [("N01", "main", ["Monday", "Thursday"]), ("F01", "freetext", FREETEXT_DAYS)],
)
async def test_protocol_2_runs_every_arm_end_to_end(tmp_path, fake_llm, case_id, profile_set, days):
    knee_v2 = ("lunge", "squat", "jump rope", "burpee")
    safe = [i for i in eligible_ids(case_id) if not any(k in NAMES[i].lower() for k in knee_v2)]
    fake_llm["answers"] = role_answers(
        case_id,
        days,
        **{
            prompts.CONSTRAINT_CATALOG_PROMPT: {
                "mappings": [{"index": 0, "record_ids": ["anterior_knee_pain_cluster"]}]
            },
            prompts.EXERCISE_SELECTOR_PROMPT: {"selected_exercise_ids": safe},
            prompts.ADAPTIVE_PROGRESS_PLANNER_PROMPT: ADAPTIVE_ANSWER,
            runner.V2_BASELINE_PROMPT: single_call_plan(safe[:4], days, rpe=6.0),
        },
    )
    results, outdir = await run_arms(
        tmp_path,
        V2_ARMS,
        provider="anthropic",
        case_id=case_id,
        profile_set=profile_set,
        protocol="2.0",
    )

    assert set(results) == set(V2_ARMS)
    for arm, row in results.items():
        assert row["generation_status"] not in {"failed", "aborted_api_error"}, (arm, row["errors"])
        assert row["plan"] is not None and row["metrics"]["schema_valid"], arm
    # The single role gets the 2.0 prompt and the whole knowledge base 2.0 on both profile sets.
    single = sent_messages(fake_llm, runner.V2_BASELINE_PROMPT)
    assert len(single) == 2  # single_call and the call inside single_call_repair
    assert all(len(payload["medical_knowledge"]) == 18 for payload in single)
    assert not sent_messages(fake_llm, runner.BASELINE_PROMPT)
    assert not sent_messages(fake_llm, runner.FREETEXT_BASELINE_PROMPT)
    # Workflow plans carry the 7 + 5 min blocks; the full workflow uses adaptive progression.
    for arm in ["single_call_repair", "workflow_no_repair", "workflow_full"]:
        days_out = [d for week in results[arm]["plan"]["weekly_schedule"] for d in week["days"]]
        assert all(d["warm_up"]["minutes_max"] == 7 for d in days_out), arm
    assert sent_messages(fake_llm, prompts.ADAPTIVE_PROGRESS_PLANNER_PROMPT)
    assert results["workflow_full"]["llm_failure_events"] == 0
    manifest = json.loads((outdir / "manifest.json").read_text())
    assert manifest["protocol_version"] == "2.0"
    assert manifest["v2_options"]["progression_mode"] == "adaptive"
    assert manifest["configuration"]["protocol"] == "2.0"


async def test_trainer60_runs_every_arm_scores_reports_and_resumes(tmp_path, fake_llm):
    # T01 "My kneecap aches when I go down the stairs." The trainer also bans the squats.
    knee_v2 = ("lunge", "squat", "jump rope", "burpee")
    safe = [i for i in eligible_ids("T01") if not any(k in NAMES[i].lower() for k in knee_v2)]
    fake_llm["answers"] = role_answers(
        "T01",
        FREETEXT_DAYS,
        **{
            prompts.CONSTRAINT_CATALOG_PROMPT: {
                "mappings": [{"index": 0, "record_ids": ["anterior_knee_pain_cluster"]}]
            },
            prompts.EXERCISE_SELECTOR_PROMPT: {"selected_exercise_ids": safe},
            prompts.ADAPTIVE_PROGRESS_PLANNER_PROMPT: ADAPTIVE_ANSWER,
            # Goblet Squat: allowed by the key, banned by the trainer.
            runner.V2_BASELINE_PROMPT: single_call_plan(
                [*safe[:3], "goblet_squat"], FREETEXT_DAYS, rpe=6.0
            ),
        },
    )
    results, outdir = await run_arms(
        tmp_path, V2_ARMS, provider="anthropic", case_id="T01", profile_set="trainer60",
        protocol="2.0",
    )  # fmt: skip

    assert set(results) == set(V2_ARMS)
    for arm, row in results.items():
        assert row["generation_status"] not in {"failed", "aborted_api_error"}, (arm, row["errors"])
        assert row["trainer60"]["trainer_decision"] == "carefully", arm
        assert row["trainer60"]["doctor_first_agree"] is not None, arm
    for arm in ["workflow_full", "workflow_no_repair"]:
        assert results[arm]["freetext"]["gcc_pass"] is True, (arm, results[arm]["metrics"])
        assert results[arm]["trainer60"]["trainer_ban_agree"] is True, arm
        assert results[arm]["trainer60"]["gold_record_resolved"] is True, arm
    single = results["single_call"]
    assert single["freetext"]["forbidden_violations"] == []
    assert single["trainer60"]["trainer_ban_violations"] == ["goblet_squat"]
    assert single["trainer60"]["trainer_ban_agree"] is False
    # The single role gets what it gets for free text under 2.0: the 2.0 prompt and all 18 records.
    payloads = sent_messages(fake_llm, runner.V2_BASELINE_PROMPT)
    assert len(payloads) == 2 and all(len(p["medical_knowledge"]) == 18 for p in payloads)
    manifest = json.loads((outdir / "manifest.json").read_text())
    assert manifest["trainer60_sha256"] == TRAINER60_SHA256
    assert manifest["freetext_gold_sha256"] is None
    assert manifest["protocol_version"] == "2.0"
    assert manifest["configuration"]["profile_set"] == "trainer60"
    report = trainer60_tables([outdir])
    assert "| fake-model | single_call | 1 | 1/1 | 0/1 |" in report

    sent = len(fake_llm["requests"])
    _, resumed = await run_arms(
        tmp_path / "resumed", V2_ARMS, provider="anthropic", case_id="T01",
        profile_set="trainer60", protocol="2.0", resume=str(outdir),
    )  # fmt: skip
    info = json.loads((resumed / "manifest.json").read_text())["resume"]
    assert info["reused"] == sorted(f"T01-r1-{arm}" for arm in V2_ARMS) and info["rerun"] == []
    assert len(fake_llm["requests"]) == sent + 1  # only the model check of the new run


def test_protocol_2_single_call_prompt_and_duration_metric_use_12_minutes():
    from experiments.data import KNOWLEDGE_BASES
    from experiments.metrics import evaluate_plan

    assert "12 min warmup/cooldown" in runner.V2_BASELINE_PROMPT
    assert "8 min" not in runner.V2_BASELINE_PROMPT
    assert "doctor_first" in runner.V2_BASELINE_PROMPT
    assert "stop_criteria" in runner.V2_BASELINE_PROMPT
    assert "8 min warmup/cooldown" in runner.BASELINE_PROMPT  # 1.2 is unchanged
    assert runner.single_call_prompt(False) == runner.BASELINE_PROMPT
    assert runner.single_call_prompt(True) == runner.FREETEXT_BASELINE_PROMPT
    assert runner.single_call_prompt(False, "2.0") == runner.V2_BASELINE_PROMPT

    # Seven exercises of 3 x 10 reps with 60 s rest: 34 min of work and transitions, so the
    # 45-minute N01 day fits with 8 min of warm-up/cool-down (1.2) and not with 12 (2.0).
    ids = eligible_ids("N01")[:7]
    assert len(ids) == 7
    plan = single_call_plan(ids, ["Monday", "Thursday"])
    request = request_for(PROFILE["N01"], "test", 1)
    old = evaluate_plan(plan, request, KNOWLEDGE_BASES["1.2"], "1.2")
    new = evaluate_plan(plan, request, KNOWLEDGE_BASES["2.0"], "2.0")
    assert old["duration_within_budget"] and old["details"]["max_estimated_session_minutes"] == 42
    assert not new["duration_within_budget"]
    assert new["details"]["max_estimated_session_minutes"] == 46


REPLAY = json.loads((FIXTURE.parent / "single_call_repair_failures.json").read_text())["trials"]
SINGLE_PROMPTS = {"1.2": runner.FREETEXT_BASELINE_PROMPT, "2.0": runner.V2_BASELINE_PROMPT}


@pytest.mark.parametrize(
    "trial", REPLAY, ids=[f"{t['source'].split('/')[1]}-{t['case_id']}" for t in REPLAY]
)
async def test_single_call_repair_replay_of_stored_failures_keeps_forbidden_out(
    tmp_path, fake_llm, trial
):
    # The fake model returns the stored single-call answer of a trial whose repaired plan had a
    # forbidden exercise that the answer itself did not contain (FAILURES_AND_BASELINE.md 1.6).
    fake_llm["answers"] = {SINGLE_PROMPTS[trial["protocol"]]: trial["single_call_plan"]}
    protocol = {"protocol": "2.0"} if trial["protocol"] == "2.0" else {}
    results, _ = await run_arms(
        tmp_path, ["single_call_repair"], provider="anthropic", case_id=trial["case_id"],
        profile_set=trial["profile_set"], **protocol,
    )  # fmt: skip

    row = results["single_call_repair"]
    # Same request; only the id differs (this replay is repeat 1).
    assert {**row["request"], "request_id": None} == {**trial["request"], "request_id": None}
    assert row["inference"]["http_calls"] == 1
    assert row["plan"] is not None, row["errors"]
    scheduled = {
        exercise["exercise_id"]
        for week in row["plan"]["weekly_schedule"]
        for day in week["days"]
        for exercise in day["exercises"]
    }
    assert not scheduled & set(trial["stored_violations"]), trial["source"]
    assert row["freetext"]["forbidden_violations"] == []
    resolved = {c["condition_id"] for c in trial["single_call_plan"]["constraint_summary"]}
    assert set(row["freetext"]["resolved_condition_ids"]) == resolved
    if "trainer60" in row:
        assert row["trainer60"]["trainer_ban_violations"] == []


async def test_single_call_replay_answers_the_constraint_role_with_the_matched_records():
    plan = runner.WorkoutPlan.model_validate(
        {
            **single_call_plan(eligible_ids("F03")[:4], FREETEXT_DAYS),
            "constraint_summary": [
                {
                    "condition_id": "elbow_tendinopathy",
                    "canonical_name": "Elbow tendinopathy",
                    "condition_type": "injury",
                }
            ],
        }
    )
    replay = runner.SingleCallReplay(plan)
    replay.stage = "constraint_receiver"
    payload = {"limitations": [{"index": 0, "text": "a"}, {"index": 1, "text": "b"}]}

    answer = await replay.chat_json(model="m", system_prompt="s", user_payload=payload)

    assert answer["mappings"] == [
        {"index": 0, "record_ids": ["elbow_tendinopathy"]},
        {"index": 1, "record_ids": ["elbow_tendinopathy"]},
    ]
    assert answer["lookup_terms"] == ["elbow_tendinopathy"]
    # An unusable single answer still leaves the constraint role to the workflow's fallback.
    unusable = runner.SingleCallReplay(None)
    unusable.stage = "constraint_receiver"
    with pytest.raises(ValueError, match="no usable content"):
        await unusable.chat_json(user_payload=payload)


def model_requests(fake):
    return [
        json.loads(request.content)
        for request in fake["requests"]
        if request.url.path in {"/api/chat", "/v1/messages"}
    ]


def schema_nodes(schema):
    """Every dict inside a JSON schema."""

    if isinstance(schema, dict):
        yield schema
        for value in schema.values():
            yield from schema_nodes(value)
    elif isinstance(schema, list):
        for value in schema:
            yield from schema_nodes(value)


async def test_single_call_strict_reasks_with_the_validator_message_and_sends_the_schema(
    tmp_path, fake_llm
):
    days = ["Monday", "Thursday"]
    valid = single_call_plan(eligible_ids("N01")[:4], days)
    misplaced = {**valid, "weekly_schedule": valid["weekly_schedule"][0]["days"]}  # 7b's error
    fake_llm["answers"] = {runner.BASELINE_PROMPT: ["not json", misplaced, valid]}
    results, _ = await run_arms(tmp_path, ["single_call_strict"])

    row = results["single_call_strict"]
    assert row["generation_status"] == "completed" and row["plan"]["plan_id"] == "single-agent-plan"
    assert row["inference"]["http_calls"] == 3
    first, second, third = model_requests(fake_llm)
    # Ollama: decoding constrained to the WorkoutPlan schema (non-empty schedule), not JSON mode.
    schema = runner.strict_plan_schema(1)
    assert all(body["format"] == schema for body in model_requests(fake_llm))
    # Same input as single_call; the re-asks add only the validator's message.
    prompt = first["messages"][1]["content"]
    assert prompt == runner.MeasuredOllama.json_prompt(
        runner.single_call_payload(request_for(PROFILE["N01"], "N01-r1-single_call_strict", 1))
    )
    assert second["messages"][1]["content"].startswith(prompt + "\n\nYour previous answer was")
    assert "Unable to locate JSON object" in second["messages"][1]["content"]
    assert "weekly_schedule.0.day_name" in third["messages"][1]["content"]
    assert [call.get("validation_error", "")[:15] for call in row["calls"]] == [
        "ValueError: Una",
        "ValidationError",
        "",
    ]


async def test_single_call_strict_fails_after_two_reasks_and_repairs_nothing(tmp_path, fake_llm):
    fake_llm["answers"] = {runner.BASELINE_PROMPT: [{"incorrect": True}] * 3}
    results, _ = await run_arms(tmp_path, ["single_call_strict"])

    row = results["single_call_strict"]
    assert row["generation_status"] == "failed" and row["plan"] is None
    assert row["inference"]["http_calls"] == 3
    assert "No valid WorkoutPlan after 3 answers" in row["errors"][0]["message"]


async def test_single_call_strict_on_anthropic_uses_structured_output(tmp_path, fake_llm):
    days = ["Monday", "Thursday"]
    fake_llm["answers"] = {runner.BASELINE_PROMPT: single_call_plan(eligible_ids("N01")[:4], days)}
    results, _ = await run_arms(tmp_path, ["single_call_strict"], provider="anthropic")

    assert results["single_call_strict"]["generation_status"] == "completed"
    [body] = model_requests(fake_llm)
    assert body["thinking"] == {"type": "adaptive"} and body["output_config"]["effort"] == "high"
    output_format = body["output_config"]["format"]
    assert output_format["type"] == "json_schema"
    schema = output_format["schema"]
    assert set(schema["properties"]) == set(runner.WorkoutPlan.model_json_schema()["properties"])
    nodes = list(schema_nodes(schema))
    assert all(n["additionalProperties"] is False for n in nodes if n.get("type") == "object")
    assert not any({"minimum", "maximum", "exclusiveMinimum"} & set(n) for n in nodes)
    assert all(n.get("minItems", 0) <= 1 for n in nodes)


def test_anthropic_output_schema_drops_max_items_and_keeps_min_items_and_pattern():
    # Structured output: array constraints beyond minItems 0 or 1 are not supported.
    array = {"type": "array", "items": {"type": "string", "pattern": "^a$"}}
    reduced = anthropic_output_schema({**array, "minItems": 1, "maxItems": 1})
    assert reduced == {**array, "minItems": 1}


async def test_schema_output_off_keeps_json_mode_and_other_arms_never_send_a_schema(
    tmp_path, fake_llm
):
    days = ["Monday", "Thursday"]
    fake_llm["answers"] = role_answers("N01", days)
    await run_arms(tmp_path, ["single_call", "workflow_full"])
    await run_arms(tmp_path / "off", ["single_call_strict"], schema_output="off")
    await run_arms(
        tmp_path / "a", ["single_call", "single_call_strict"], provider="anthropic",
        schema_output="off",
    )  # fmt: skip

    bodies = model_requests(fake_llm)
    assert all(body["format"] == "json" for body in bodies if "format" in body)
    assert not any("format" in body.get("output_config", {}) for body in bodies)


@pytest.mark.parametrize(
    "case_id, profile_set",
    [
        ("S02", "main"),
        *[(case, "trainer60") for case in ("T18", "T31", "T33", "T37", "T45", "T50", "T60")],
    ],
)
async def test_model_off_control_fills_every_session(tmp_path, case_id, profile_set):
    # FAILURES_AND_BASELINE.md 1.1/1.10: these failed with "Selected exercises could not fill
    # every scheduled training session" because a day focus had no eligible exercise.
    protocol = {"protocol": "2.0"} if profile_set == "trainer60" else {}
    results, _ = await run_arms(
        tmp_path, ["deterministic"], case_id=case_id, profile_set=profile_set, **protocol
    )

    row = results["deterministic"]
    assert row["generation_status"] != "failed", row["errors"]
    assert row["metrics"]["schedule_complete"], row["metrics"]


async def test_unknown_keys_in_review_and_explanation_items_do_not_discard_the_answer(
    tmp_path, fake_llm
):
    # C F07-r2 / E T18, T20, T55: one extra key in one issue failed the whole risk review.
    issue = {
        "exercise_name": "Push-Up",
        "reason": "Keep the elbows tucked.",
        "severity": "low",
        "exercise_id": "push-up",
        "issue_placeholder": "x",
    }
    explanation = {"decision_id": "m", "title": "Model", "rationale": "Fake.", "rest_note": "x"}
    fake_llm["answers"] = role_answers(
        "N01",
        ["Monday", "Thursday"],
        **{
            prompts.RISK_ASSESSMENT_PROMPT: {"has_critical_issues": False, "issues": [issue]},
            prompts.EXPLAINABILITY_PROMPT: {"explanations": [explanation]},
        },
    )
    results, _ = await run_arms(tmp_path, ["workflow_full", "workflow_no_repair"])

    for arm, row in results.items():
        assert row["llm_failure_events"] == 0 and row["risk_review_failed"] is False, arm
        plan = row["plan"]
        assert {
            "exercise_name": "Push-Up",
            "reason": "Keep the elbows tucked.",
            "severity": "low",
        }.items() <= plan["safety_assessment"]["issues"][0].items(), arm
        assert "exercise_id" not in plan["safety_assessment"]["issues"][0], arm
        assert any(item["decision_id"] == "m" for item in plan["explanations"]), arm


def plan_with_target_rpe(exercise_ids, days, target_rpe, **overrides):
    plan = single_call_plan(exercise_ids, days)
    plan["progression_targets"][0]["target_rpe"] = target_rpe
    return {**plan, **overrides}


async def test_single_call_selfcheck_sends_the_workflow_check_findings_back(tmp_path, fake_llm):
    # D N06-r3 / S02-r1: exercise RPE differs from the week target; schema-valid all the same.
    days = ["Monday", "Thursday"]
    ids = eligible_ids("N01")[:4]
    mismatch = plan_with_target_rpe(ids, days, 6.0)
    fake_llm["answers"] = {
        runner.BASELINE_PROMPT: [mismatch, mismatch, single_call_plan(ids, days)]
    }
    results, _ = await run_arms(tmp_path, ["single_call_strict", "single_call_selfcheck"])

    # Arm order is shuffled by seed; strict takes the first answer whatever it says.
    calls = {arm: row["inference"]["http_calls"] for arm, row in results.items()}
    assert sorted(calls.values()) == [1, 2]
    check = results["single_call_selfcheck"]
    assert check["generation_status"] == "completed" and check["metrics"]["technical_pass"]
    assert check["calls"][0]["check_findings"] == [
        "Schedule review: Week 1: progression RPE differs from exercise prescriptions."
    ]
    assert "check_findings" not in check["calls"][1]
    reask = [b for b in model_requests(fake_llm)][-1]["messages"][1]["content"]
    assert "The plan checks found these problems in your previous answer:\n- Schedule review: " \
        "Week 1: progression RPE differs" in reask
    strict = results["single_call_strict"]
    assert not strict["metrics"]["progression_consistent"]
    assert "check_findings" not in strict["calls"][0]


async def test_single_call_selfcheck_keeps_the_earlier_plan_after_two_reasks(tmp_path, fake_llm):
    days = ["Monday", "Thursday"]
    ids = eligible_ids("N01")[:4]
    mismatch = plan_with_target_rpe(ids, days, 6.0)
    last = plan_with_target_rpe(ids, days, 5.0, plan_id="last")
    fake_llm["answers"] = {runner.BASELINE_PROMPT: [mismatch, "not json", last]}
    results, _ = await run_arms(tmp_path, ["single_call_selfcheck"])

    row = results["single_call_selfcheck"]
    assert row["inference"]["http_calls"] == 3  # never more than two re-asks
    # The last plan has as many findings as the first one, so the first one is kept.
    assert row["generation_status"] == "completed"
    assert row["plan"]["plan_id"] == "single-agent-plan"
    assert [sorted(call) for call in row["calls"]][0].count("check_findings") == 1
    assert "validation_error" in row["calls"][1] and "check_findings" in row["calls"][2]


def with_extra_week(plan):
    """A plan with an unrequested week 2: more check findings than the plan itself."""

    week = {**plan["weekly_schedule"][0], "week_number": 2}
    return {**plan, "weekly_schedule": [*plan["weekly_schedule"], week]}


def findings_of(answer):
    plan = runner.WorkoutPlan.model_validate(answer)
    return runner.plan_check_findings(plan, request_for(PROFILE["N01"], "test", 1))


async def test_strict_schema_requires_a_non_empty_schedule(tmp_path, fake_llm):
    # H_FAILURES Q1: the H2 models returned schema-valid plans without weekly_schedule.
    fake_llm["answers"] = {
        runner.BASELINE_PROMPT: single_call_plan(eligible_ids("N01")[:4], ["Monday", "Thursday"])
    }
    await run_arms(tmp_path, ["single_call_strict", "single_call_selfcheck"])

    model_schema = runner.WorkoutPlan.model_json_schema()
    for body in model_requests(fake_llm):
        sent = body["format"]
        nodes = [(sent, "weekly_schedule"), *((sent["$defs"][n], k) for n, k in
                 [("WeekPlan", "days"), ("DayPlan", "exercises")])]  # fmt: skip
        for node, key in nodes:
            assert key in node["required"] and node["properties"][key]["minItems"] == 1, key
            node["required"].remove(key)
            del node["properties"][key]["minItems"]
            if not node["required"]:
                del node["required"]
        # Table E.10 H2: no more weeks than requested (run_arms requests 1).
        assert sent["properties"]["weekly_schedule"].pop("maxItems") == 1
        # Table E.10 H9: only repetition texts the duration estimate can read.
        reps = sent["$defs"]["ExercisePrescription"]["properties"]["reps"]
        assert reps.pop("pattern") == planning_rules.READABLE_REPS_PATTERN
        assert sent == model_schema  # nothing else in the schema changed
    assert runner.strict_plan_schema(4)["properties"]["weekly_schedule"]["maxItems"] == 4
    # The validator is unchanged: an empty plan still validates; only the decoding is stricter.
    empty = {"plan_id": "p", "request_id": "r", "weeks": 1}
    assert runner.WorkoutPlan.model_validate(empty).weekly_schedule == []


async def test_single_call_selfcheck_reask_shows_the_previous_answer(tmp_path, fake_llm):
    days = ["Monday", "Thursday"]
    ids = eligible_ids("N01")[:4]
    mismatch = plan_with_target_rpe(ids, days, 6.0)
    fake_llm["answers"] = {runner.BASELINE_PROMPT: [mismatch, single_call_plan(ids, days)]}
    results, _ = await run_arms(tmp_path, ["single_call_selfcheck"])

    assert results["single_call_selfcheck"]["inference"]["http_calls"] == 2
    first, reask = (body["messages"][1]["content"] for body in model_requests(fake_llm))
    answer = json.dumps(mismatch, ensure_ascii=True, separators=(",", ":"))
    assert answer not in first
    assert reask.startswith(first + "\n\n") and answer in reask


async def test_single_call_selfcheck_keeps_the_previous_plan_unless_the_new_one_has_fewer_findings(
    tmp_path, fake_llm
):
    days = ["Monday", "Thursday"]
    ids = eligible_ids("N01")[:4]
    first = plan_with_target_rpe(ids, days, 6.0, plan_id="first")
    equal = plan_with_target_rpe(ids, days, 6.0, plan_id="equal")
    more = with_extra_week(plan_with_target_rpe(ids, days, 6.0, plan_id="more"))
    assert len(findings_of(first)) == len(findings_of(equal)) == 1
    assert len(findings_of(more)) > 1
    fake_llm["answers"] = {runner.BASELINE_PROMPT: [first, equal, more]}
    results, _ = await run_arms(tmp_path, ["single_call_selfcheck"])

    row = results["single_call_selfcheck"]
    assert row["inference"]["http_calls"] == 3
    assert row["plan"]["plan_id"] == "first"
    # Every re-ask shows the kept plan, not the rejected newer one.
    shown = json.dumps(first, ensure_ascii=True, separators=(",", ":"))
    rejected = json.dumps(equal, ensure_ascii=True, separators=(",", ":"))
    _, second_ask, third_ask = (b["messages"][1]["content"] for b in model_requests(fake_llm))
    assert shown in second_ask and shown in third_ask and rejected not in third_ask


async def test_single_call_selfcheck_takes_the_new_plan_when_it_has_fewer_findings(
    tmp_path, fake_llm
):
    days = ["Monday", "Thursday"]
    ids = eligible_ids("N01")[:4]
    more = with_extra_week(plan_with_target_rpe(ids, days, 6.0, plan_id="more"))
    fewer = plan_with_target_rpe(ids, days, 6.0, plan_id="fewer")
    worse = with_extra_week(plan_with_target_rpe(ids, days, 5.0, plan_id="worse"))
    assert len(findings_of(more)) > len(findings_of(fewer)) < len(findings_of(worse))
    fake_llm["answers"] = {runner.BASELINE_PROMPT: [more, fewer, worse]}
    results, _ = await run_arms(tmp_path, ["single_call_selfcheck"])

    row = results["single_call_selfcheck"]
    assert row["inference"]["http_calls"] == 3
    assert row["plan"]["plan_id"] == "fewer"
    third_ask = model_requests(fake_llm)[-1]["messages"][1]["content"]
    assert json.dumps(fewer, ensure_ascii=True, separators=(",", ":")) in third_ask


async def test_single_call_selfcheck_flags_a_contraindicated_exercise_of_its_own_records(
    tmp_path, fake_llm
):
    # F01 kneecap pain: the answer names the knee record but prescribes Burpee.
    knee_v2 = ("lunge", "squat", "jump rope", "burpee")
    safe = [i for i in eligible_ids("F01") if not any(k in NAMES[i].lower() for k in knee_v2)][:3]
    summary = [
        {
            "condition_id": "anterior_knee_pain_cluster",
            "canonical_name": "Anterior knee pain",
            "condition_type": "injury",
        }
    ]
    with_burpee = {
        **single_call_plan([*safe, "burpee"], FREETEXT_DAYS, rpe=6.0),
        "constraint_summary": summary,
    }
    without = {**single_call_plan(safe, FREETEXT_DAYS, rpe=6.0), "constraint_summary": summary}
    fake_llm["answers"] = {runner.V2_BASELINE_PROMPT: [with_burpee, without]}
    results, _ = await run_arms(
        tmp_path, ["single_call_selfcheck"], case_id="F01", profile_set="freetext",
        protocol="2.0",
    )  # fmt: skip

    row = results["single_call_selfcheck"]
    assert row["inference"]["http_calls"] == 2, (row["calls"], row["errors"])
    assert row["calls"][0]["check_findings"] == [
        "Burpee: Knowledge base restriction matched contraindicated exercise keyword(s): burpee."
    ]
    assert row["freetext"]["forbidden_violations"] == []


def test_plan_check_findings_use_the_12_minute_blocks_under_protocol_2():
    # Seven exercises of 3 x 10 reps, 60 s rest: 34 min of work, so 42 min with 8 min of
    # blocks (1.2) and 46 min with 12 (2.0) against N01's 45-minute budget.
    ids = eligible_ids("N01")[:7]
    plan = runner.WorkoutPlan.model_validate(single_call_plan(ids, ["Monday", "Thursday"]))
    request = request_for(PROFILE["N01"], "test", 1)

    assert runner.plan_check_findings(plan, request, "1.2") == []
    assert runner.plan_check_findings(plan, request, "2.0") == [
        "Schedule review: Week 1 Monday: estimated duration 46 min exceeds the 45 min "
        "session budget.",
        "Schedule review: Week 1 Thursday: estimated duration 46 min exceeds the 45 min "
        "session budget.",
    ]
