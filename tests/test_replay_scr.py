"""Offline single_call_repair replay: the stored answer only, never a model call."""

import json
from pathlib import Path

import pytest

from experiments import replay_scr

FIXTURE = Path(__file__).parent / "fixtures" / "single_call_repair_failures.json"


def stored_row(trial, **overrides):
    return {
        **trial,
        "group": "test",
        "repeat": 2,
        "arm": "single_call_repair",
        "seed": 1,
        "errors": [],
        "latency_seconds": 30.0,
        "calls": [{"call_index": 1, "stage": "single_agent", "success": True}],
        "inference": {"http_calls": 1},
        "generation_status": "completed",
        **overrides,
    }


async def test_replay_scores_the_stored_answer_with_the_current_code():
    trial = json.loads(FIXTURE.read_text())["trials"][1]  # D F03-r2: pull-up in the stored plan
    row = await replay_scr.replay(stored_row(trial))

    assert row["generation_status"] != "failed" and row["plan"] is not None
    assert row["freetext"]["forbidden_violations"] == []
    assert row["freetext"]["gold_condition_resolved"] is True
    assert row["calls"] == stored_row(trial)["calls"]  # the same single call
    assert row["replay"]["source"] == trial["source"]


async def test_unusable_stored_answer_fails_again_with_its_stored_error():
    trial = json.loads(FIXTURE.read_text())["trials"][1]
    error = {"agent": "single_call", "message": "ValidationError: extra_forbidden"}
    row = await replay_scr.replay(stored_row(trial, single_call_plan=None, errors=[error]))

    assert row["single_call_plan"] is None
    assert row["errors"][0]["message"] == "ValueError: " + error["message"]


async def test_replay_refuses_an_arm_that_needs_a_second_model_call(monkeypatch):
    trial = json.loads(FIXTURE.read_text())["trials"][1]

    async def two_calls(client, *args):
        await client.chat_json()
        await client.chat_json()
        raise AssertionError("not reached")

    monkeypatch.setattr(replay_scr, "single_call_repair", two_calls)
    with pytest.raises(replay_scr.ModelCallNeededError):
        await replay_scr.replay(stored_row(trial))
