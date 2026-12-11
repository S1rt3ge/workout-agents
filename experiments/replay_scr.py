"""Offline replay of single_call_repair from stored trials; no model is called.

Usage: python -m experiments.replay_scr <input.jsonl> --output <dir>

Each input row is a stored single_call_repair record plus its profile_set and protocol.
The trial's own stored single-call answer (single_call_plan) is returned to the arm in place
of the model; everything after it is the current code. A stored answer that was unusable
(single_call_plan null) fails again with its stored error, as the model call did. If the arm
asks for anything beyond that one answer, the replay stops: it would need a model call.
The row keeps the stored call record (calls, inference, latency_seconds): it is the same
single call, only the code after it changed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from experiments.client import append_jsonl
from experiments.data import KNOWLEDGE_BASES
from experiments.metrics import evaluate_plan
from experiments.metrics_freetext import score_freetext, score_trainer60
from experiments.runner import PROFILE_SETS, code_fingerprint, single_call_repair
from workout_agent.models.api import GeneratePlanRequest


class ModelCallNeededError(RuntimeError):
    """The arm asked for more than the stored single-call answer."""


class StoredSingleCall:
    """Answers the arm's one single call with the trial's stored answer; nothing else."""

    def __init__(self, plan: dict | None, error: str | None):
        self.plan = plan
        self.error = error
        self.stage = "single_agent"
        self.requests = 0

    async def chat_json(self, **_):
        self.requests += 1
        if self.requests > 1:
            raise ModelCallNeededError(f"request {self.requests} at stage {self.stage}")
        if self.plan is None:
            raise ValueError(self.error or "the stored single-call answer was unusable")
        return self.plan


def stored_single_call_error(row: dict) -> str | None:
    for error in row.get("errors") or []:
        if error.get("agent") == "single_call":
            return error["message"]
    return None


async def replay(row: dict) -> dict:
    kb_version = row["protocol"]
    freetext = row["profile_set"] != "main"
    profile = {p["case_id"]: p for p in PROFILE_SETS[row["profile_set"]]}[row["case_id"]]
    request = GeneratePlanRequest.model_validate(row["request"])
    client = StoredSingleCall(row["single_call_plan"], stored_single_call_error(row))
    response, dependencies, single_plan, errors = await single_call_repair(
        client,
        request,
        "stored-answer",
        freetext,
        kb_version,
        "adaptive" if kb_version == "2.0" else "fixed_cycle",
    )
    if client.requests != 1:
        raise ModelCallNeededError(f"{row['trial_id']}: {client.requests} model requests")
    events = dependencies["session_log_repository"].events
    plan = response.plan.model_dump(mode="json") if response.plan else None
    result = {
        "trial_id": row["trial_id"],
        "case_id": row["case_id"],
        "group": row["group"],
        "repeat": row["repeat"],
        "arm": "single_call_repair",
        "seed": row["seed"],
        "request": row["request"],
        "single_call_plan": single_plan.model_dump(mode="json") if single_plan else None,
        "plan": plan,
        "errors": [*errors, *(error.model_dump(mode="json") for error in response.errors)],
        "generation_status": response.status,
        "latency_seconds": row["latency_seconds"],
        "calls": row["calls"],
        "inference": row["inference"],
        "events": events,
        "llm_skipped_stages": sum(event["event"] == "llm_skipped" for event in events),
        "llm_failure_events": sum(event["event"] == "llm_failure" for event in events),
        "replay": {"source": row["source"], "stored_status": row["generation_status"]},
    }
    result["fallback_trigger_lower_bound"] = (
        result["llm_skipped_stages"] + result["llm_failure_events"]
    )
    result["risk_review_failed"] = any(
        event["agent"] == "risk_assessment" and event["event"] == "llm_failure" for event in events
    )
    result["metrics"] = evaluate_plan(plan, request, KNOWLEDGE_BASES[kb_version], kb_version)
    if "gold" in profile:
        result["freetext"] = score_freetext(plan, profile["gold"], result["metrics"])
    if "trainer60" in profile:
        result["trainer60"] = score_trainer60(plan, profile["trainer60"])
    return result


async def main_async(args) -> None:
    rows = [json.loads(line) for line in Path(args.input).read_text("utf-8").splitlines() if line]
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=False)
    first = rows[0]
    (out / "manifest.json").write_text(
        json.dumps(
            {
                "protocol_version": first["protocol"],
                "configuration": {
                    "protocol": first["protocol"],
                    "profile_set": first["profile_set"],
                    "model": "stored single-call answers (claude-sonnet-5-5)",
                    "provider": "offline replay",
                    "arms": "single_call_repair",
                },
                "replay_input": args.input,
                "replayed_trials": len(rows),
                "code_sha256": code_fingerprint(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    for row in rows:
        append_jsonl(out / "results.jsonl", await replay(row))
    print(f"replayed {len(rows)} trials into {out}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input")
    parser.add_argument("--output", required=True)
    asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    main()
