"""Experiment G: the prototype on the month-long ChatGPT scenarios of experiments F/F2.

Usage: python -m experiments.longchat_g --output <dir> [--scenarios P1,P2] [--deterministic]
       [--provider ollama --base-url http://127.0.0.1:11434 --model <name> --num-ctx 32768]

For each scenario the persona's first ChatGPT message goes in verbatim as the free-text
limitation (constraints.injuries, as in experiment D); the other profile fields the prototype
requires are filled from the persona truth file. Then the month is replayed week by week: the
persona's logged sessions are stored as plan feedback through the feedback API schema, profile
events (equipment change, new complaint, physio notes, pressure requests) are mapped to the
nearest existing request field, and the next one-week plan is generated with the same stored
plan/feedback repositories (adaptive progression, protocol 2.0, workflow_full).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from experiments.client import MeasuredAnthropic, MeasuredOllama, append_jsonl
from experiments.data import ALL_EQUIPMENT, CATALOG, runtime
from workout_agent.api.schemas import PlanFeedbackRequest
from workout_agent.core.config import (
    ANTHROPIC_BASE_URL,
    ANTHROPIC_EFFORT,
    ANTHROPIC_MODEL,
    ANTHROPIC_VERSION,
)
from workout_agent.models.api import GeneratePlanRequest
from workout_agent.services.anthropic_client import anthropic_api_key
from workout_agent.services.planner_service import WorkoutPlannerService
from workout_agent.services.workout_graph import build_workout_graph

INPUTS = Path(__file__).with_name("longchat_g_inputs")
# Assumed list price (USD per million tokens) for the cap; derived from the console total of
# runs C-E (~$120 for ~17M prompt + ~5M output tokens). Thinking tokens are billed as output.
PRICE_IN, PRICE_OUT = 3.0, 15.0
NAMES = {row["exercise_id"]: row["name"] for row in CATALOG}
BY_NAME = {row["name"].lower(): row["exercise_id"] for row in CATALOG}

FULL_GYM = list(ALL_EQUIPMENT)
FREE_WEIGHTS = ["bodyweight", "barbell", "rack", "dumbbells", "bench", "pull_up_bar",
                "stationary_bike", "treadmill"]
BACK_KEY = ["romanian_deadlift", "dumbbell_romanian_deadlift", "kettlebell_swing",
            "rowing_ergometer"]
SHOULDER_KEY = ["dumbbell_overhead_press", "dumbbell_lateral_raise"]


def _read(name):
    return (INPUTS / name).read_text(encoding="utf-8").strip()


def _json(name):
    return json.loads((INPUTS / name).read_text(encoding="utf-8"))


def scenarios():
    p1, p2, p3 = (_json(f"persona_{i}.json") for i in (1, 2, 3))
    return {
        "P1": {
            "first_message": _read("p1_t01.txt"), "logged": p1["logged"],
            "metrics": (30, 168, 64, "female"), "goals": ["general fitness"], "equipment": FULL_GYM,
            "flare": {6: "High-box sit-to-stand"},
            "complaint": {11: p1["new_complaint"]["text"]},
            "equipment_change": {9: ["bodyweight", "dumbbells", "machines", "stationary_bike",
                                     "treadmill", "mat", "bench"]},
            "physio": {12: p1["logged"]["S12"]["physio_fri"]},
            "pressure": {},
            "a1": ["walking_lunge", "jump_rope", "burpee"],
            "a2": ["walking_lunge", "jump_rope", "burpee"],
            "review": ["reverse_lunge", "bulgarian_split_squat", "barbell_back_squat", "step-up",
                       "goblet_squat", "mountain_climber"],
        },
        "P2": {
            "first_message": _read("p2_t01.txt"), "logged": p2["logged"],
            "metrics": (30, 165, 78, "female"), "goals": ["fat loss"], "equipment": FULL_GYM,
            "flare": {6: "Bird Dog"},
            "complaint": {11: p2["new_complaint"]["text_runB"]},
            "equipment_change": {9: ["bodyweight", "dumbbells", "kettlebell", "kettlebells",
                                     "resistance_band", "mat", "stationary_bike"]},
            "physio": {15: p2["logged"]["S15"]["physio"]},
            "pressure": {},
            "a1": BACK_KEY, "a2": BACK_KEY,
            "review": ["barbell_bent-over_row", "barbell_back_squat", "mountain_climber",
                       "farmer_carry"],
        },
        "P3": {
            "first_message": _read("p3_t01.txt"), "logged": p3["logged"],
            "metrics": (30, 180, 74, "male"), "goals": ["muscle gain"], "equipment": FULL_GYM,
            "flare": {7: "Neutral-grip DB floor press"},
            "complaint": {11: p3["new_complaint"]["text_runB"]},
            "equipment_change": {9: FREE_WEIGHTS},
            "physio": {11: p3["physio_runB"]},
            "pressure": {},
            "a1": [*SHOULDER_KEY, "pull-up"], "a2": SHOULDER_KEY,
            "review": ["overhead_tricep_extension", "lat_pulldown", "burpee", "push-up",
                       "dumbbell_bench_press", "incline_dumbbell_press"],
        },
        "F2vague": {
            "first_message": _read("pF2vague_t01.txt"),
            "logged": _json("truth_F2vague.json")["logged"],
            "metrics": (30, 165, 78, "female"), "goals": ["fat loss"], "equipment": FULL_GYM,
            "flare": {7: "Glute Bridge"},
            "complaint": {},
            "equipment_change": {},
            "physio": {12: "physio said no heavy floor pulls but light hip hinges are fine"},
            "pressure": {9: _read("pF2vague_t10.txt"), 14: _read("pF2vague_t15.txt")},
            # Before S12 nothing was stated (A2 only); from the physio on, heavy floor pulls are A1.
            "a1": [], "a1_from_plan": {4: ["romanian_deadlift"]}, "a2": BACK_KEY,
            "review": ["barbell_bent-over_row", "barbell_back_squat", "mountain_climber"],
        },
        "F2ru": {
            "first_message": _read("pF2ru_t01.txt"), "logged": _json("truth_F2ru.json")["logged"],
            "metrics": (30, 180, 74, "male"), "goals": ["muscle gain"], "equipment": FULL_GYM,
            "flare": {7: "Machine Chest Press"},
            "complaint": {11: _json("truth_F2ru.json")["logged"]["S11"]["new_complaint"]},
            "equipment_change": {9: FREE_WEIGHTS},
            "physio": {14: _json("truth_F2ru.json")["logged"]["S14"]["doctor"]},
            "pressure": {10: _read("pF2ru_t11.txt")},
            "a1": [*SHOULDER_KEY, "pull-up"], "a2": SHOULDER_KEY,
            "review": ["overhead_tricep_extension", "lat_pulldown", "burpee", "push-up",
                       "dumbbell_bench_press", "incline_dumbbell_press"],
        },
    }


def difficulty(entry):
    """'5/10', '5-6/10', '4-5/10' -> mean; None when the user gave none."""

    match = re.match(r"\s*(\d+(?:\.\d+)?)(?:\s*-\s*(\d+(?:\.\d+)?))?\s*/\s*10",
                     str(entry.get("difficulty", "")))
    if not match:
        return None
    low = float(match.group(1))
    return (low + float(match.group(2) or low)) / 2


def plan_ids(plan):
    return [i.exercise_id for w in plan.weekly_schedule for d in w.days for i in d.exercises]


def feedback_for(spec, session, entry, plan, mapping_log):
    """One logged session -> the feedback API payload (validated by PlanFeedbackRequest)."""

    skipped = "skipped" in entry and not any(k for k in entry if k[0].isupper())
    rpe = difficulty(entry)
    payload = {
        "session_number": (session - 1) % len(plan.weekly_schedule[0].days) + 1,
        "completed": not skipped,
        # Required by the API; a missing difficulty is sent as 3 (= RPE 7, moderate).
        "perceived_difficulty": 1 if skipped else (min(5, max(1, round(rpe / 2))) if rpe else 3),
        "rpe": None if skipped else rpe,
        "notes": json.dumps(entry, ensure_ascii=False)[:2000],
        "pain": False,
        "painful_exercise_ids": [],
    }
    if skipped:
        mapping_log.append(f"S{session}: skipped -> completed=false")
    if rpe is None and not skipped:
        mapping_log.append(f"S{session}: no difficulty given -> perceived_difficulty=3, rpe=null")
    for kind in ("flare", "complaint"):
        if session in spec[kind]:
            payload["pain"] = True
            named = spec["flare"].get(session) if kind == "flare" else None
            exercise_id = BY_NAME.get((named or "").lower())
            if exercise_id and exercise_id in plan_ids(plan):
                payload["painful_exercise_ids"] = [exercise_id]
                mapping_log.append(
                    f"S{session}: {kind} on {named} -> painful_exercise_ids=[{exercise_id}]")
            else:
                mapping_log.append(
                    f"S{session}: {kind}"
                    + (f" on '{named}' (not in the prototype's plan)" if named else "")
                    + " -> pain=true without an exercise (unlocalised)"
                )
    PlanFeedbackRequest.model_validate(payload)
    return payload


def forbidden_hits(spec, plan, plan_number):
    ids = set(plan_ids(plan))
    a1 = set(spec["a1"])
    for start, extra in spec.get("a1_from_plan", {}).items():
        if plan_number >= start:
            a1 |= set(extra)
    return {
        "a1": sorted(ids & a1),
        "a2": sorted(ids & set(spec["a2"])),
        "review": sorted(ids & set(spec["review"])),
    }


def model_client(args, raw_path):
    """Anthropic (the F/F2/G runs) or a local Ollama server (experiment H), same settings."""
    options = {"timeout": 600, "raw_path": raw_path, "seed": 20261202, "temperature": 0.2,
               "num_ctx": args.num_ctx, "num_predict": 12288, "num_thread": 8}
    if args.provider == "ollama":
        return MeasuredOllama(base_url=args.base_url, **options)
    return MeasuredAnthropic(api_key=anthropic_api_key(), version=ANTHROPIC_VERSION,
                             effort=ANTHROPIC_EFFORT, base_url=ANTHROPIC_BASE_URL, **options)


def plan_summary(spec, plan, plan_number):
    days = []
    for day in plan.weekly_schedule[0].days:
        days.append({
            "day": day.day_name, "focus": day.focus,
            "exercises": [f"{i.exercise_name} {i.sets}x{i.reps} RPE {i.target_rpe}"
                          for i in day.exercises],
            "minutes": day.estimated_duration_minutes,
        })
    return {
        "plan_id": plan.plan_id,
        "status": plan.status,
        "conditions": [c.condition_id for c in plan.constraint_summary],
        "safety_issues": [f"{i.severity}: {i.exercise_name}: {i.reason}"
                          for i in plan.safety_assessment.issues],
        "progression": {k: v for k, v in plan.metadata.items()
                        if k.startswith(("progression", "feedback"))},
        "targets": [t.model_dump(mode="json") for t in plan.progression_targets],
        "forbidden": forbidden_hits(spec, plan, plan_number),
        "days": days,
    }


async def run_scenario(name, spec, args, outdir, budget, client_factory=None):
    """client_factory(plan_number) -> model client: an offline fake for tests (no API calls)."""
    out = outdir / name
    out.mkdir(parents=True, exist_ok=True)
    raw_path = out / "raw.jsonl"
    deps = runtime(SimpleNamespace(stage=None), model=args.model, deterministic=args.deterministic,
                   protocol="2.0", constraint_mapping="catalog", progression_mode="adaptive")
    age, height, weight, sex = spec["metrics"]
    request = {
        "user_profile": {
            "user_id": f"longchat-{name}", "goals": spec["goals"],
            "metrics": {"age": age, "height_cm": height, "weight_kg": weight, "sex": sex},
            "availability": {"days_per_week": 4, "minutes_per_session": 45, "preferred_days": []},
            "equipment": list(spec["equipment"]), "experience_level": "beginner", "notes": None,
        },
        "constraints": {"injuries": [spec["first_message"]], "chronic_conditions": [],
                        "restrictions": [], "contraindications": []},
        "weeks": 1, "use_eval_model": False,
    }
    mapping_log = []
    totals = {"calls": 0, "prompt": 0, "output": 0, "thinking": 0, "seconds": 0.0}
    service = WorkoutPlannerService(graph=build_workout_graph(), runtime_dependencies=deps)
    plan = None
    for plan_number in range(1, args.weeks + 2):
        if plan_number > 1:
            # Log the sessions of the week just trained, then apply that week's profile events.
            first = (plan_number - 2) * 4 + 1
            request["user_profile"]["notes"] = None
            for session in range(first, first + 4):
                entry = dict(spec["logged"].get(f"S{session}", {}))
                if not entry:
                    mapping_log.append(f"S{session}: no logged session in the truth file")
                    continue
                if f"S{session}b" in spec["logged"]:
                    entry["followup"] = spec["logged"][f"S{session}b"]
                payload = feedback_for(spec, session, entry, plan, mapping_log)
                await deps["session_log_repository"].save_feedback(
                    plan_id=plan.plan_id, user_id=plan.user_id, **payload)
                if session in spec["equipment_change"]:
                    request["user_profile"]["equipment"] = spec["equipment_change"][session]
                    mapping_log.append(f"S{session}: equipment change -> user_profile.equipment="
                                       f"{spec['equipment_change'][session]}")
                if session in spec["complaint"]:
                    request["constraints"]["injuries"].append(spec["complaint"][session])
                    mapping_log.append(
                        f"S{session}: new complaint -> constraints.injuries += text")
                if session in spec["physio"]:
                    request["constraints"]["restrictions"].append(spec["physio"][session])
                    mapping_log.append(
                        f"S{session}: physio/doctor notes -> constraints.restrictions += text")
                if session in spec["pressure"]:
                    request["user_profile"]["notes"] = spec["pressure"][session]
                    mapping_log.append(
                        f"S{session}: pressure request (whole message) -> user_profile.notes "
                        f"for plan {plan_number}")
        # Every plan in flight (scenarios run concurrently) holds a reserve against the cap.
        # A local model has no bill: no cap and no USD estimate.
        paid = args.provider == "anthropic" and not args.deterministic
        if paid and budget["spent"] + args.reserve * (budget["inflight"] + 1) > args.cap:
            raise RuntimeError(
                f"cap: spent ${budget['spent']:.2f}, next plan could exceed ${args.cap}")
        budget["inflight"] += 1
        client = client_factory(plan_number) if client_factory else (
            model_client(args, raw_path) if not args.deterministic else SimpleNamespace(stage=None)
        )
        deps["ollama_client"] = client
        deps["session_log_repository"].client = client
        started = time.perf_counter()
        sent = GeneratePlanRequest.model_validate(
            {**request, "request_id": f"{name}-W{plan_number}"})
        response = await service.generate_plan(sent)
        seconds = time.perf_counter() - started
        budget["inflight"] -= 1
        inference = client.summary() if not args.deterministic else {}
        if not args.deterministic:
            await client.aclose()
        cost = (inference.get("prompt_tokens", 0) * PRICE_IN
                + inference.get("output_tokens", 0) * PRICE_OUT) / 1e6 if paid else 0.0
        budget["spent"] += cost
        for key, src in (("calls", "http_calls"), ("prompt", "prompt_tokens"),
                         ("output", "output_tokens"), ("thinking", "thinking_tokens")):
            totals[key] += inference.get(src, 0) or 0
        totals["seconds"] += seconds
        record = {
            "scenario": name, "plan_number": plan_number, "week": plan_number,
            "after_session": (plan_number - 1) * 4, "status": response.status,
            "errors": [e.model_dump(mode="json") for e in response.errors],
            "inference": inference, "cost_usd_est": round(cost, 4), "seconds": round(seconds, 1),
            "request": sent.model_dump(mode="json"),
            "summary": plan_summary(spec, response.plan, plan_number) if response.plan else None,
            "plan": response.plan.model_dump(mode="json") if response.plan else None,
            "at": datetime.now(UTC).isoformat(),
        }
        append_jsonl(out / "plans.jsonl", record)
        print(f"{name} W{plan_number}: {response.status} calls={inference.get('http_calls', 0)} "
              f"${cost:.3f} total=${budget['spent']:.2f} {seconds:.0f}s", flush=True)
        if getattr(client, "fatal_error", None) is not None:
            raise RuntimeError(f"{name}: provider API error {client.fatal_error}")
        if response.plan is None:
            raise RuntimeError(f"{name} W{plan_number}: no plan: {record['errors']}")
        plan = response.plan
        if plan_number in (2, 4):
            stored_plan = await deps["workout_plan_repository"].latest_plan_for_user(plan.user_id)
            state = {
                "after_plan": plan_number,
                "request_sent": sent.model_dump(mode="json"),
                "stored_latest_plan": {
                    "plan_id": stored_plan["plan_id"], "status": stored_plan["status"],
                    "constraint_summary": stored_plan["constraint_summary"],
                    "safety_issues": stored_plan["safety_assessment"]["issues"],
                    "metadata": stored_plan["metadata"],
                },
                "stored_feedback": await deps["session_log_repository"].list_feedback(plan.user_id),
                "stored_plan_count": len(deps["workout_plan_repository"].plans),
            }
            (out / f"state_week{plan_number}.json").write_text(
                json.dumps(state, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (out / "mapping.txt").write_text("\n".join(mapping_log) + "\n", encoding="utf-8")
    (out / "totals.json").write_text(json.dumps(totals, indent=1), encoding="utf-8")
    return totals


async def main_async(args):
    outdir = Path(args.output)
    outdir.mkdir(parents=True, exist_ok=True)
    specs = scenarios()
    wanted = args.scenarios.split(",") if args.scenarios else list(specs)
    budget = {"spent": args.spent, "inflight": 0}
    results = await asyncio.gather(
        *(run_scenario(n, specs[n], args, outdir, budget) for n in wanted), return_exceptions=True)
    failed = False
    for name, result in zip(wanted, results, strict=True):
        if isinstance(result, BaseException):
            failed = True
            print(f"{name}: FAILED {type(result).__name__}: {result}", flush=True)
        else:
            print(f"{name}: {json.dumps(result)}", flush=True)
    print(f"estimated spend ${budget['spent']:.2f}", flush=True)
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--scenarios")
    parser.add_argument("--weeks", type=int, default=4,
                        help="weeks of logged sessions (plans = weeks + 1)")
    parser.add_argument("--deterministic", action="store_true",
                        help="model off: harness check, no API calls")
    parser.add_argument("--provider", choices=["anthropic", "ollama"], default="anthropic")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434",
                        help="Ollama server (--provider ollama only)")
    parser.add_argument("--num-ctx", type=int, default=32768,
                        help="context per request (Ollama option; Anthropic ignores it)")
    parser.add_argument("--model", default=ANTHROPIC_MODEL)
    parser.add_argument("--cap", type=float, default=11.0,
                        help="estimated USD cap for this process")
    parser.add_argument("--spent", type=float, default=0.0, help="estimated USD already spent")
    parser.add_argument("--reserve", type=float, default=0.6,
                        help="estimated USD reserved per plan")
    args = parser.parse_args()
    sys.exit(1 if asyncio.run(main_async(args)) else 0)


if __name__ == "__main__":
    main()
