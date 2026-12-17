"""Provider API errors end the run, are retried or are resumed; a fake HTTP server, no network."""

import json
import random
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from test_experiment_arms import FAKE_KEY, FIXTURE, role_answers

from experiments import contaminated, runner
from experiments.client import MeasuredAnthropic, MeasuredOllama, ProviderApiError

USAGE_LIMIT = {
    "type": "error",
    "error": {
        "type": "invalid_request_error",
        "message": "You have reached your specified API usage limits. "
        "You will regain access on 2026-12-01 at 00:00 UTC.",
    },
    "request_id": "req_fake_0001",
}
ARMS = ["deterministic", "single_call", "workflow_full"]
DAYS = ["Monday", "Thursday"]  # N01: two days, no preference


@pytest.fixture
def fake_api(monkeypatch):
    """A fake Anthropic API; fake["refuse"](trial_id) may return an error response."""

    fake = {"answers": role_answers("N01", DAYS), "requests": [], "refuse": lambda _: None}
    real_client = httpx.AsyncClient
    real_trial = runner.trial

    async def tracked_trial(args, profile, repeat, arm, outdir):
        fake["trial"] = f"{profile['case_id']}-r{repeat}-{arm}"
        return await real_trial(args, profile, repeat, arm, outdir)

    def handler(request):
        if request.url.path.startswith("/v1/models/"):
            return httpx.Response(200, json={"id": "fake-model", "type": "model"})
        body = json.loads(request.content)
        fake["requests"].append(fake["trial"])
        if refused := fake["refuse"](fake["trial"]):
            return refused
        recorded = json.loads(FIXTURE.read_text())
        answer = fake["answers"][body["system"]]
        recorded["content"][-1]["text"] = json.dumps(answer)
        return httpx.Response(200, json=recorded)

    def client(*args, **kwargs):
        return real_client(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(runner, "trial", tracked_trial)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    return fake


def args_for(output, *, repeats=2, resume=None):
    return SimpleNamespace(
        mode="llm",
        arms=",".join(ARMS),
        provider="anthropic",
        anthropic_version="2026-10-21",
        anthropic_effort="high",
        output=str(output),
        resume=resume,
        base_url=runner.DEFAULT_BASE_URLS["anthropic"],
        model="fake-model",
        profile_set="main",
        profiles="N01",
        repeats=repeats,
        weeks=1,
        seed=20261008,
        temperature=0.2,
        timeout=10,
        num_ctx=2048,
        num_predict=12288,
        num_thread=8,
    )


def trial_order(args):
    """The runner's own seeded order of trial ids."""

    rng = random.Random(args.seed)
    jobs = [(case, repeat) for case in ["N01"] for repeat in range(1, args.repeats + 1)]
    rng.shuffle(jobs)
    order = []
    for case, repeat in jobs:
        arms = list(ARMS)
        rng.shuffle(arms)
        order += [f"{case}-r{repeat}-{arm}" for arm in arms]
    return order


def rows(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines()]


def test_usage_limit_400_aborts_the_run_and_no_further_call_happens(
    tmp_path, fake_api, monkeypatch, capsys
):
    fake_api["refuse"] = lambda _: httpx.Response(400, json=USAGE_LIMIT)
    output = tmp_path / "run"
    argv = ["runner", "--provider", "anthropic", "--arms", ",".join(ARMS), "--profiles", "N01"]
    argv += ["--repeats", "2", "--weeks", "1", "--model", "fake-model", "--output", str(output)]
    monkeypatch.setattr(sys, "argv", argv)

    with pytest.raises(SystemExit) as exited:
        runner.main()

    assert exited.value.code == 3
    assert "ABORTED on a provider API error" in capsys.readouterr().err
    assert len(fake_api["requests"]) == 1  # neither a later role nor a later trial called
    written = rows(output / "results.jsonl")
    order = [trial for trial in trial_order(args_for(output)) if "deterministic" not in trial]
    aborted = written[-1]
    assert aborted["trial_id"] == order[0]
    assert all(row["arm"] == "deterministic" for row in written[:-1])
    assert aborted["generation_status"] == "aborted_api_error"
    assert aborted["api_error"] == {
        "http_status": 400,
        "type": "invalid_request_error",
        "message": USAGE_LIMIT["error"]["message"],
        "request_id": "req_fake_0001",
    }
    assert aborted["calls"][0]["http_status"] == 400
    assert aborted["calls"][0]["api_error"]["type"] == "invalid_request_error"
    assert any(error.get("http_status") == 400 for error in aborted["errors"])
    assert contaminated.is_contaminated(aborted)
    raw = (output / aborted["raw_path"]).read_text()
    assert "usage limits" in raw and "req_fake_0001" in raw
    logged = "".join(path.read_text() for path in output.rglob("*") if path.is_file())
    assert FAKE_KEY not in logged and "x-api-key" not in logged


async def test_workflow_role_events_carry_the_api_error(tmp_path, fake_api):
    fake_api["refuse"] = lambda _: httpx.Response(400, json=USAGE_LIMIT)
    args = args_for(tmp_path / "run", repeats=1)
    args.arms = "workflow_full"

    with pytest.raises(runner.RunAbortedError, match="usage limits"):
        await runner.run(args)

    [row] = rows(tmp_path / "run" / "results.jsonl")
    assert len(fake_api["requests"]) == 1
    assert row["generation_status"] == "aborted_api_error"
    assert row["llm_failure_events"] >= 1
    failures = [event for event in row["events"] if event["event"] == "llm_failure"]
    assert all("HTTP 400 invalid_request_error" in event["payload"]["error"] for event in failures)


def measured(client_class, tmp_path, responses, **extra):
    client = client_class(
        base_url="https://api.anthropic.com",
        timeout=10,
        raw_path=tmp_path / "raw.jsonl",
        seed=7,
        temperature=0.2,
        num_ctx=2048,
        num_predict=100,
        **extra,
    )
    queue = list(responses)

    def answer(request):
        item = queue.pop(0)
        if isinstance(item, Exception):  # a transport failure: no answer at all
            raise item
        return item

    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="https://api.anthropic.com"
    )
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    client.sleep = sleep
    return client, waits, queue


async def test_429_and_529_are_retried_honouring_retry_after(tmp_path):
    overloaded = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    client, waits, queue = measured(
        MeasuredAnthropic,
        tmp_path,
        [
            httpx.Response(429, headers={"retry-after": "7"}, json=USAGE_LIMIT),
            httpx.Response(529, json=overloaded),
            httpx.Response(200, json=json.loads(FIXTURE.read_text())),
        ],
        api_key=FAKE_KEY,
        version="2026-10-21",
        effort="high",
    )
    answer = await client.chat_json(model="m", system_prompt="s", user_payload={})

    assert answer["primary_goal"] == "general fitness"
    assert waits == [7.0, 4.0]  # retry-after, then the exponential backoff of attempt 2
    assert queue == []
    [call] = client.calls
    assert call["success"] and call["http_status"] == 200
    assert [retry["http_status"] for retry in call["retries"]] == [429, 529]
    assert call["retries"][1]["api_error"]["type"] == "overloaded_error"
    assert client.summary()["http_retries"] == 2
    assert client.fatal_error is None


async def test_persistent_5xx_becomes_fatal_after_five_tries(tmp_path):
    client, waits, queue = measured(
        MeasuredOllama, tmp_path, [httpx.Response(503, json={"error": "busy"})] * 6
    )
    with pytest.raises(ProviderApiError, match="HTTP 503"):
        await client.chat(model="m", system_prompt="s", user_prompt="u")
    assert len(queue) == 1 and len(waits) == 4
    assert client.fatal_error is not None and client.calls[0]["fatal"]
    with pytest.raises(ProviderApiError):  # no HTTP request after a fatal error
        await client.chat(model="m", system_prompt="s", user_prompt="u")
    assert len(queue) == 1 and len(client.calls) == 1


@pytest.mark.parametrize("client_class", [MeasuredOllama, MeasuredAnthropic])
async def test_transport_errors_are_retried_with_backoff(tmp_path, client_class):
    # G F2ru week 3: a ConnectError during the mapping call used to fail the call at once.
    extra = (
        {"api_key": FAKE_KEY, "version": "2026-10-21", "effort": "high"}
        if client_class is MeasuredAnthropic
        else {}
    )
    ok = (
        json.loads(FIXTURE.read_text())
        if client_class is MeasuredAnthropic
        else {"message": {"content": '{"primary_goal": "general fitness"}'}}
    )
    client, waits, queue = measured(
        client_class,
        tmp_path,
        [
            httpx.ConnectError("network down"),
            httpx.ReadError("connection reset"),
            httpx.ReadTimeout("timed out"),
            httpx.Response(200, json=ok),
        ],
        **extra,
    )
    answer = await client.chat_json(model="m", system_prompt="s", user_payload={})

    assert answer["primary_goal"] == "general fitness"
    assert waits == [5.0, 10.0, 20.0] and queue == []
    [call] = client.calls
    assert call["success"] and call["http_status"] == 200
    assert [retry["error"].split(":")[0] for retry in call["retries"]] == [
        "ConnectError",
        "ReadError",
        "ReadTimeout",
    ]
    assert client.summary()["http_retries"] == 3 and client.fatal_error is None
    logged = [json.loads(line) for line in (tmp_path / "raw.jsonl").read_text().splitlines()]
    assert [row["event"] for row in logged].count("http_retry") == 3


async def test_persistent_transport_error_fails_the_call_but_not_the_run(tmp_path):
    client, waits, queue = measured(
        MeasuredOllama, tmp_path, [httpx.ConnectError("network down")] * 6
    )
    with pytest.raises(httpx.ConnectError):
        await client.chat(model="m", system_prompt="s", user_prompt="u")
    assert len(queue) == 1 and waits == [5.0, 10.0, 20.0, 40.0]
    assert not client.calls[0]["success"] and client.fatal_error is None


@pytest.mark.parametrize(
    "answer", ["not json at all", '{"weeks": "many"}'], ids=["invalid_json", "schema_error"]
)
async def test_invalid_answers_are_not_transport_retried(tmp_path, answer):
    client, waits, queue = measured(
        MeasuredOllama,
        tmp_path,
        [httpx.Response(200, json={"message": {"content": answer}})] * 3,
    )
    if answer.startswith("{"):
        # Valid JSON: one call, no retry; the schema check is the caller's (role fallback).
        assert await client.chat_json(model="m", system_prompt="s", user_payload={}) == {
            "weeks": "many"
        }
        assert len(queue) == 2
    else:
        # Only the three JSON-syntax attempts that every arm has, never a transport retry.
        with pytest.raises(ValueError, match="after 3 attempts"):
            await client.chat_json(model="m", system_prompt="s", user_payload={})
        assert queue == []
    assert waits == [] and client.summary()["http_retries"] == 0


async def test_ollama_404_is_fatal_with_its_message(tmp_path):
    client, waits, _ = measured(
        MeasuredOllama, tmp_path, [httpx.Response(404, json={"error": "model 'm' not found"})]
    )
    with pytest.raises(ProviderApiError, match="model 'm' not found"):
        await client.chat(model="m", system_prompt="s", user_prompt="u")
    assert waits == [] and client.fatal_error.status == 404
    assert client.calls[0]["api_error"]["message"] == "model 'm' not found"


async def test_resume_reuses_clean_trials_and_reruns_contaminated_ones(tmp_path, fake_api):
    first = args_for(tmp_path / "first")
    model_trials = [trial for trial in trial_order(first) if "deterministic" not in trial]
    fatal = model_trials[-1]
    # A non-fatal refusal (413), like the pre-fix records: the trial completed on fallbacks.
    refused = next(trial for trial in model_trials[:-1] if trial.endswith("workflow_full"))
    errors = {
        fatal: httpx.Response(400, json=USAGE_LIMIT),
        refused: httpx.Response(413, json={"type": "error", "error": {"type": "too_large"}}),
    }
    fake_api["refuse"] = errors.get

    with pytest.raises(runner.RunAbortedError):
        await runner.run(first)
    source = rows(tmp_path / "first" / "results.jsonl")
    # The aborted trial is the last one written; later trials never started.
    assert [row["trial_id"] for row in source] == trial_order(first)[: len(source)]
    assert source[-1]["trial_id"] == fatal
    by_id = {row["trial_id"]: row for row in source}
    assert by_id[refused]["generation_status"] != "aborted_api_error"
    assert contaminated.is_contaminated(by_id[refused])
    with pytest.raises(ValueError, match="Resume refused"):
        await runner.run(first)  # an in-place restart would keep the refused trials

    fake_api["refuse"] = lambda _: None
    fake_api["requests"].clear()
    second = args_for(tmp_path / "second", resume=str(tmp_path / "first" / "results.jsonl"))
    await runner.run(second)

    merged = rows(tmp_path / "second" / "results.jsonl")
    assert sorted(row["trial_id"] for row in merged) == sorted(trial_order(first))
    assert not any(contaminated.is_contaminated(row) for row in merged)
    clean = {trial for trial in by_id if trial not in {fatal, refused}}
    for row in merged:
        if row["trial_id"] in clean:
            assert row == by_id[row["trial_id"]]  # reused unchanged, raw log copied
            assert (tmp_path / "second" / row["raw_path"]).exists()
    assert set(fake_api["requests"]) == {fatal, refused}
    resume = json.loads((tmp_path / "second" / "manifest.json").read_text())["resume"]
    assert resume["reused"] == sorted(clean)
    # Rerun: the two refused trials and the one the abort left unstarted, in the original order.
    rest = [trial for trial in trial_order(first) if trial not in clean]
    assert {fatal, refused} < set(rest)
    assert resume["rerun"] == sorted(rest)
    assert resume["contaminated_in_source"] == sorted([fatal, refused])
    assert resume["code_changed_since_source"] == []
    assert [row["trial_id"] for row in merged if row["trial_id"] not in clean] == rest


async def test_resume_refuses_another_set_up(tmp_path, fake_api):
    await runner.run(args_for(tmp_path / "first", repeats=1))
    other = args_for(tmp_path / "second", repeats=1, resume=str(tmp_path / "first"))
    other.num_predict = 100
    with pytest.raises(ValueError, match="num_predict"):
        await runner.run(other)


def test_contaminated_lists_trials_per_arm(tmp_path, capsys, monkeypatch):
    def row(trial_id, arm, status=200):
        call = {"stage": "x", "http_status": status, "success": status == 200}
        return {"trial_id": trial_id, "arm": arm, "generation_status": "completed", "calls": [call]}

    results = tmp_path / "results.jsonl"
    data = [row("a", "single_call"), row("b", "single_call", 400), row("c", "workflow_full", 529)]
    data.append({"trial_id": "d", "arm": "deterministic", "calls": [], "generation_status": "ok"})
    results.write_text("".join(json.dumps(item) + "\n" for item in data))
    clean = tmp_path / "clean.jsonl"
    argv = ["contaminated", str(results), "--write-clean", str(clean)]
    monkeypatch.setattr(sys, "argv", argv)

    contaminated.main()

    out = capsys.readouterr().out
    assert "2/4 trials contaminated" in out
    assert "single_call: 1/2: b" in out and "workflow_full: 1/1: c" in out
    assert "deterministic: 0/1" in out
    assert [item["trial_id"] for item in rows(clean)] == ["a", "d"]
