"""Usage: python -m experiments.runner --help. Results are never simulated."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import platform
import random
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

import httpx

from experiments.client import (
    MeasuredAnthropic,
    MeasuredOllama,
    append_jsonl,
    raise_for_api_status,
)
from experiments.contaminated import ABORTED, is_contaminated, load_rows
from experiments.data import (
    CATALOG,
    KNOWLEDGE_BASES,
    PROFILES,
    baseline_knowledge,
    matching_conditions,
    request_for,
    runtime,
)
from experiments.freetext import FREETEXT_PROFILES, GOLD_SHA256
from experiments.metrics import evaluate_plan
from experiments.metrics_freetext import score_freetext, score_trainer60
from experiments.report import write_report
from experiments.trainer60 import TRAINER60_PROFILES, TRAINER60_SHA256
from workout_agent.agents.common import unique_preserve_order
from workout_agent.agents.planning_rules import (
    COOL_DOWN_BLOCK,
    READABLE_REPS_PATTERN,
    WARM_UP_BLOCK,
)
from workout_agent.agents.risk_assessment import (
    _rule_based_safety_scan,
    planning_consistency_issues,
)
from workout_agent.core.config import (
    ANTHROPIC_BASE_URL,
    ANTHROPIC_EFFORT,
    ANTHROPIC_MODEL,
    ANTHROPIC_VERSION,
)
from workout_agent.models.domain import MedicalConstraint, WorkoutPlan
from workout_agent.services.anthropic_client import (
    ANTHROPIC_MESSAGES_PATH,
    anthropic_api_key,
    anthropic_headers,
)
from workout_agent.services.planner_service import WorkoutPlannerService
from workout_agent.services.workout_graph import build_workout_graph

ROOT = Path(__file__).resolve().parents[1]
# single_agent/multi_agent are the registered v1.1 arms; single_call and workflow_full
# are the same treatments under the set-up names.
SINGLE_CALL_ARMS = {"single_agent", "single_call"}
ARMS = [
    "deterministic",
    "multi_agent",
    "single_agent",
    "single_call",
    "single_call_repair",
    "single_call_strict",
    "single_call_selfcheck",
    "workflow_no_repair",
    "workflow_full",
]
PROFILE_SETS = {"main": PROFILES, "freetext": FREETEXT_PROFILES, "trainer60": TRAINER60_PROFILES}
DEFAULT_BASE_URLS = {"ollama": "http://127.0.0.1:11434", "anthropic": ANTHROPIC_BASE_URL}
BASELINE_PROMPT = """You are a single-agent workout planning system being evaluated on
synthetic profiles. Generate one complete WorkoutPlan JSON object matching the provided
schema, with every requested week and training day explicitly present. Use only exercise
IDs and exact names from the supplied catalog, and only available equipment (bodyweight
is always available). Use the supplied medical knowledge for matching reported constraints;
do not claim clinical safety. Unknown constraints require needs_review status. Respect
preferred days and session length. Use recognized English weekdays (full names or
three-letter abbreviations), and
positive integer repetitions or ascending integer ranges; units may be reps, s or min.
The evaluation duration proxy is 8 min warmup/cooldown,
1 min between exercises, 4 sec per repetition using upper bound of a rep range; a reps
string ending in s means seconds per set. Rest occurs between sets, not after the last set.
Include exactly one progression target for each week, whose volume_multiplier equals actual total
sets divided by week 1 sets, and whose target_rpe matches prescriptions. Include useful
explanations and known medical evidence references, without inventing references. Use
request_id and user_id from the input and plan_id='single-agent-plan'. Empty schedules do
not count as success. You may mark a plan needs_review; still output the complete object.
Return only JSON, without markdown. This system has one role and no tools or hidden
deterministic plan generator."""
# exp2 (--profile-set freetext only): two extra lines; the single role gets the whole KB.
_KB_SENTENCE = "matching reported constraints;\n"
assert BASELINE_PROMPT.count(_KB_SENTENCE) == 1
FREETEXT_BASELINE_PROMPT = BASELINE_PROMPT.replace(
    _KB_SENTENCE,
    _KB_SENTENCE
    + "medical_knowledge is the whole knowledge base, so decide which records apply to the user's\n"
    "own wording and avoid their contraindicated exercises; "
    "respect every other stated restriction;\n",
)
# Protocol 2.0: the single role gets the whole knowledge base 2.0 (the workflow maps every
# limitation against it), the 12-minute warm-up/cool-down the workflow budgets and scores, and
# the doctor_first and stop_criteria rules the workflow applies to matching records.
_PROXY_SENTENCE = "The evaluation duration proxy is 8 min warmup/cooldown,\n"
assert FREETEXT_BASELINE_PROMPT.count(_PROXY_SENTENCE) == 1
V2_BASELINE_PROMPT = FREETEXT_BASELINE_PROMPT.replace(
    _PROXY_SENTENCE,
    "A record with doctor_first true that applies requires needs_review status and a safety\n"
    "issue to get medical clearance first; add the stop_criteria of every record that applies\n"
    "to the explanations. The evaluation duration proxy is 12 min warmup/cooldown (a 7 min\n"
    "warm-up and a 5 min cool-down),\n",
)


def protocol(args):
    """'1.2' (default: previous behaviour) or '2.0'; old argument sets have no flag."""

    return getattr(args, "protocol", None) or "1.2"


def mapping(args):
    return getattr(args, "constraint_mapping", None) or (
        "catalog" if protocol(args) == "2.0" else "exact"
    )


def progression_mode(args):
    return getattr(args, "progression_mode", None) or (
        "adaptive" if protocol(args) == "2.0" else "fixed_cycle"
    )


def code_fingerprint():
    paths = [
        *ROOT.joinpath("workout_agent").rglob("*.py"),
        *ROOT.joinpath("experiments").rglob("*.py"),
        ROOT / "scripts/seed_exercises.py",
        ROOT / "scripts/seed_medical_constraints.py",
        ROOT / "experiments/PROTOCOL.txt",
    ]
    return {
        str(path.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in sorted(paths)
    }


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def single_call_prompt(freetext, kb_version="1.2"):
    if kb_version == "2.0":
        return V2_BASELINE_PROMPT
    return FREETEXT_BASELINE_PROMPT if freetext else BASELINE_PROMPT


def single_call_payload(request, freetext=False, kb_version="1.2"):
    """The single role's input: request, eligible catalogue, medical records and schema."""

    knowledge_base = KNOWLEDGE_BASES[kb_version]
    knowledge = baseline_knowledge(request, knowledge_base)
    if freetext or kb_version == "2.0":
        # exp2 (student decision 2): the whole medical KB, not only exact-alias matches.
        knowledge["medical_knowledge"] = knowledge_base
    return {
        "request": request.model_dump(mode="json"),
        **knowledge,
        "output_schema": WorkoutPlan.model_json_schema(),
    }


async def single_agent(client, request, model, freetext=False, kb_version="1.2"):
    # No successful fallback plan on HTTP, JSON, or schema failure. Both arms permit
    # the same three syntax attempts per stage, using compact JSON serialization.
    output = await client.chat_json(
        model=model,
        system_prompt=single_call_prompt(freetext, kb_version),
        user_payload=single_call_payload(request, freetext, kb_version),
    )
    # Explicit validation ensures malformed baseline output is a failed trial.
    return WorkoutPlan.model_validate(output).model_dump(mode="json")


STRICT_SCHEMA_RETRIES = 2
VALIDATION_FEEDBACK_CHARS = 4000


def strict_plan_schema(weeks):
    """The WorkoutPlan schema sent by single_call_strict/_selfcheck, with a non-empty schedule.

    weekly_schedule, every week's days and every day's exercises are required with at least one
    item, so constrained decoding cannot skip the schedule (the H2 models returned schema-valid
    plans without weekly_schedule). weekly_schedule has at most the requested weeks (MedGemma
    27B wrote up to 28 weeks for one and hit the output cap), and reps must match
    READABLE_REPS_PATTERN ("10 per side" made the duration check fail). WorkoutPlan itself, the
    validator, is unchanged.
    """

    schema = WorkoutPlan.model_json_schema()
    defs = schema["$defs"]
    for node, key in [(schema, "weekly_schedule"), (defs["WeekPlan"], "days"),
                      (defs["DayPlan"], "exercises")]:  # fmt: skip
        node["properties"][key]["minItems"] = 1
        node["required"] = [*node.get("required", []), key]
    schema["properties"]["weekly_schedule"]["maxItems"] = weeks
    defs["ExercisePrescription"]["properties"]["reps"]["pattern"] = READABLE_REPS_PATTERN
    return schema


def plan_check_findings(plan, request, kb_version="1.2"):
    """What the workflow's own code checks find in a single-call plan (single_call_selfcheck).

    Sent back, as "<exercise or Schedule review>: <reason>" lines:
    - critical findings of the risk role's rule scan (_rule_based_safety_scan): a prescribed
      exercise matches a contraindicated keyword of a record that applies;
    - every finding of planning_consistency_issues: exactly the requested numbered weeks, the
      requested number of distinct training days, recognised full weekday names, no empty
      session, estimated duration within the session budget, declared recovery hours against
      the calendar, one progression target per week, set-count ratio and target RPE against
      the prescriptions.
    Records that apply: the request's exact name/alias matches (the workflow's deterministic
    floor) plus the records in the plan's own constraint_summary (its mapping). Under protocol
    2.0 the check adds the workflow's 7 + 5 min blocks to each day, as the workflow does to its
    own days. Not sent: the reported-duration check (the workflow writes its own durations and
    the single call is not asked for exact ones), high-severity scan findings and
    constraint_review_issues; the workflow uses those for the plan status, not for a retry.
    The experiment's scoring code (experiments.metrics*) is not used.
    """

    knowledge_base = KNOWLEDGE_BASES[kb_version]
    named = {constraint.condition_id for constraint in plan.constraint_summary}
    matched, _ = matching_conditions(request, knowledge_base)
    records = [
        *matched,
        *(row for row in knowledge_base if row["condition_id"] in named and row not in matched),
    ]
    blocks = (
        {"warm_up": WARM_UP_BLOCK, "cool_down": COOL_DOWN_BLOCK} if kb_version == "2.0" else {}
    )
    weeks = [
        week.model_copy(
            update={
                "days": [
                    day.model_copy(update={"estimated_duration_minutes": None, **blocks})
                    for day in week.days
                ]
            }
        )
        for week in plan.weekly_schedule
    ]
    state = {
        "user_profile": request.user_profile,
        "requested_weeks": request.weeks,
        "weekly_schedule": weeks,
        "progression_targets": plan.progression_targets,
        "resolved_constraints": [MedicalConstraint.model_validate(row) for row in records],
    }
    issues = [
        *(issue for issue in _rule_based_safety_scan(state) if issue.severity == "critical"),
        *planning_consistency_issues(state),
    ]
    return unique_preserve_order([f"{issue.exercise_name}: {issue.reason}" for issue in issues])


async def single_call_strict(
    client,
    request,
    model,
    freetext=False,
    kb_version="1.2",
    schema_output=True,
    self_check=False,
):
    """single_call with format protection and nothing else: no repair, no plan builder.

    Same prompt and input as single_call. Decoding is constrained to the WorkoutPlan schema
    (Ollama format, Anthropic structured output) unless schema_output is off, and an answer
    that is not valid JSON or fails validation is re-asked with the validator's message, at
    most STRICT_SCHEMA_RETRIES times. Transport errors are retried by the client.

    self_check (arm single_call_selfcheck) also re-asks a schema-valid plan with the findings
    of plan_check_findings, within the same STRICT_SCHEMA_RETRIES re-asks (the workflow's
    max_risk_retries is 2 too). The re-ask shows the kept plan as the model answered it. A new
    plan replaces the kept one only if it has fewer findings, and after the last answer the kept
    plan is returned, findings or not; nothing in it is changed by code.
    """

    prompt = client.json_prompt(single_call_payload(request, freetext, kb_version))
    schema = strict_plan_schema(request.weeks) if schema_output else None
    feedback = ""
    plan = kept_findings = kept_answer = None  # the kept plan, its findings, the model's answer
    for _ in range(STRICT_SCHEMA_RETRIES + 1):
        raw = await client.chat(
            model=model,
            system_prompt=single_call_prompt(freetext, kb_version),
            user_prompt=prompt + feedback,
            response_schema=schema,
        )
        try:
            answer = client._parse_json_from_text(raw)
            candidate = WorkoutPlan.model_validate(answer)
        except ValueError as exc:  # JSON syntax and Pydantic validation errors
            error = f"{type(exc).__name__}: {exc}"[:VALIDATION_FEEDBACK_CHARS]
            client.calls[-1]["validation_error"] = error
            feedback = (
                "\n\nYour previous answer was rejected by the validator:\n"
                f"{error}\nReturn the complete corrected WorkoutPlan JSON object."
            )
            continue
        findings = plan_check_findings(candidate, request, kb_version) if self_check else []
        if not findings:
            return candidate.model_dump(mode="json")
        client.calls[-1]["check_findings"] = findings
        if plan is None or len(findings) < len(kept_findings):
            plan, kept_findings, kept_answer = candidate, findings, answer
        else:
            client.calls[-1]["kept_previous_plan"] = True
        feedback = (
            "\n\nYour previous answer:\n"
            + json.dumps(kept_answer, ensure_ascii=True, separators=(",", ":"))
            + "\n\nThe plan checks found these problems in your previous answer:\n"
            + "\n".join(f"- {finding}" for finding in kept_findings)
            + "\nReturn the complete corrected WorkoutPlan JSON object."
        )
    if plan is not None:
        return plan.model_dump(mode="json")
    raise ValueError(f"No valid WorkoutPlan after {STRICT_SCHEMA_RETRIES + 1} answers: {error}")


class SingleCallReplay:
    """Answers each workflow role from one single-call plan; it makes no model calls.

    Running the real graph with this client applies exactly the workflow's own
    deterministic rules (eligibility filtering, selection repair, time fitting, fixed
    progression, status assessment) to the single call's answer. A role the plan says
    nothing about, or every role when the answer was unusable, takes the workflow's
    fallback, as it would after a failed model call.

    The constraint role gets the records of the plan's constraint_summary, so the records the
    single call matched filter the candidates exactly as the workflow's own mapping does.
    """

    def __init__(self, plan: WorkoutPlan | None):
        self.stage = None
        self.answers = {}
        self.record_ids = None
        if plan is None:
            return
        self.record_ids = unique_preserve_order(
            [constraint.condition_id for constraint in plan.constraint_summary]
        )
        first_week = plan.weekly_schedule[0].days if plan.weekly_schedule else []
        self.answers = {
            "exercise_selector": {
                "selected_exercise_ids": unique_preserve_order(
                    [
                        exercise.exercise_id
                        for week in plan.weekly_schedule
                        for day in week.days
                        for exercise in day.exercises
                    ]
                )
            },
            "schedule_maker": {
                "day_templates": [
                    day.model_dump(
                        mode="json", include={"day_name", "focus", "recovery_hours_after_day"}
                    )
                    for day in first_week
                ]
            },
            "progress_planner": {
                "targets": [target.model_dump(mode="json") for target in plan.progression_targets]
            },
            "risk_assessment": plan.safety_assessment.model_dump(mode="json"),
            "explainability": {
                "explanations": [item.model_dump(mode="json") for item in plan.explanations]
            },
        }

    async def chat_json(self, *, user_payload=None, **_):
        if self.stage == "constraint_receiver" and self.record_ids is not None:
            # The answer has no per-limitation mapping, so every limitation gets all its
            # records (the frozen profile sets have one limitation each). Catalog mapping
            # (protocol 2.0) reads mappings; exact mapping (1.2) reads lookup_terms.
            limitations = (user_payload or {}).get("limitations", [])
            return {
                "mappings": [
                    {"index": item["index"], "record_ids": self.record_ids}
                    for item in limitations
                ],
                "lookup_terms": self.record_ids,
            }
        if self.stage not in self.answers:
            raise ValueError(f"The single-call answer has no usable content for {self.stage}")
        return self.answers[self.stage]


async def single_call_repair(
    client, request, model, freetext=False, kb_version="1.2", progression_mode="fixed_cycle"
):
    """One model call, then the full workflow's deterministic rules on its answer."""

    errors = []
    try:
        plan = WorkoutPlan.model_validate(
            await single_agent(client, request, model, freetext, kb_version)
        )
    except Exception as exc:
        plan = None
        errors.append({"agent": "single_call", "message": f"{type(exc).__name__}: {exc}"})
    replay = SingleCallReplay(plan)
    dependencies = runtime(
        replay, model=model, protocol=kb_version, progression_mode=progression_mode
    )
    service = WorkoutPlannerService(graph=build_workout_graph(), runtime_dependencies=dependencies)
    response = await service.generate_plan(request)
    return response, dependencies, plan, errors


class RunAbortedError(RuntimeError):
    """A fatal provider API error; the finished trials are written."""


# Resume compares every run option except those that only pick trials. An option added after
# the earlier run counts as its default, which is what that run used.
RESUME_DEFAULTS = {"profile_set": "main", "protocol": "1.2", "schema_output": "on"}
RESUME_IGNORED = {"output", "resume", "profiles", "arms", "mode"}


def resume_plan(args, source, planned, profiles, manifest):
    """Which planned trials the earlier run already measured cleanly; refuse a different set-up."""

    source = Path(source).expanduser().resolve()
    results = source / "results.jsonl" if source.is_dir() else source
    source_manifest_path = results.with_name("manifest.json")
    source_manifest = None
    if source_manifest_path.exists():
        source_manifest = json.loads(source_manifest_path.read_text(encoding="utf-8"))
        old, new = source_manifest["configuration"], manifest["configuration"]
        differing = sorted(
            key
            for key in (set(old) | set(new)) - RESUME_IGNORED
            if old.get(key, RESUME_DEFAULTS.get(key)) != new.get(key, RESUME_DEFAULTS.get(key))
        )
        for key in ("corpus_sha256", "freetext_gold_sha256", "trainer60_sha256"):
            if source_manifest.get(key) != manifest.get(key):
                differing.append(key)
        if differing:
            raise ValueError(f"Resume refused: {results} differs in {differing}")
    rows = load_rows(results)
    ids = [row["trial_id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Resume refused: {results} has duplicate trial ids")
    by_case = {profile["case_id"]: profile for profile in profiles}
    reused = []
    for row in rows:
        if row["trial_id"] not in planned or is_contaminated(row):
            continue
        request = request_for(by_case[row["case_id"]], row["trial_id"], args.weeks)
        if row["seed"] != args.seed + row["repeat"] or row["request"] != request.model_dump(
            mode="json"
        ):
            raise ValueError(f"Resume refused: {row['trial_id']} had another request or seed")
        reused.append(row)
    reused_ids = {row["trial_id"] for row in reused}
    old_code = (source_manifest or {}).get("code_sha256", {})
    return reused, {
        "source": str(results),
        "source_fingerprint": (source_manifest or {}).get("fingerprint"),
        "reused": sorted(reused_ids),
        "rerun": sorted(set(planned) - reused_ids),
        "contaminated_in_source": sorted(
            row["trial_id"] for row in rows if row["trial_id"] in planned and is_contaminated(row)
        ),
        "source_rows_outside_this_run": sum(row["trial_id"] not in planned for row in rows),
        # A merged results file has no raw/ beside it; its records are still complete.
        "raw_logs_not_copied": sorted(
            row["raw_path"] for row in reused if not (results.parent / row["raw_path"]).exists()
        ),
        "code_changed_since_source": sorted(
            path
            for path in set(old_code) | set(manifest["code_sha256"])
            if old_code.get(path) != manifest["code_sha256"].get(path)
        )
        if source_manifest
        else None,
    }


def seed_results(results_path, reused, source_dir, outdir):
    """Copy the reused records' raw logs, then write the records in one atomic step."""

    for row in reused:
        if (source_dir / row["raw_path"]).exists():
            shutil.copy2(source_dir / row["raw_path"], outdir / row["raw_path"])
    temporary = results_path.with_suffix(".seeding")
    temporary.write_text(
        "".join(
            json.dumps(row, ensure_ascii=False, allow_nan=False, default=str) + "\n"
            for row in reused
        ),
        encoding="utf-8",
    )
    temporary.replace(results_path)


def measured_client(args, raw_path, repeat):
    options = {
        "base_url": args.base_url,
        "timeout": args.timeout,
        "raw_path": raw_path,
        "seed": args.seed + repeat,
        "temperature": args.temperature,
        "num_ctx": args.num_ctx,
        "num_predict": args.num_predict,
        "num_thread": args.num_thread,
    }
    if args.provider == "anthropic":
        return MeasuredAnthropic(
            api_key=anthropic_api_key(),
            version=args.anthropic_version,
            effort=args.anthropic_effort,
            **options,
        )
    return MeasuredOllama(**options)


async def trial(args, profile, repeat, arm, outdir):
    trial_id = f"{profile['case_id']}-r{repeat}-{arm}"
    attempt = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    raw_relative = f"raw/{trial_id}-{attempt}.jsonl"
    raw_path = outdir / raw_relative
    # trainer60 is free text too: the single role gets what it gets for --profile-set freetext.
    freetext = args.profile_set != "main"
    request = request_for(profile, trial_id, args.weeks)
    client = measured_client(args, raw_path, repeat)
    kb_version = protocol(args)
    knowledge_base = KNOWLEDGE_BASES[kb_version]
    dependencies = runtime(
        client,
        model=args.model,
        deterministic=arm == "deterministic",
        strict=arm == "workflow_no_repair",
        protocol=kb_version,
        constraint_mapping=mapping(args),
        progression_mode=progression_mode(args),
    )
    result = {
        "trial_id": trial_id,
        "case_id": profile["case_id"],
        "group": profile["group"],
        "repeat": repeat,
        "arm": arm,
        "seed": args.seed + repeat,
        "started_at": datetime.now(UTC).isoformat(),
        "raw_path": raw_relative,
        "request": request.model_dump(mode="json"),
        "plan": None,
        "errors": [],
    }
    append_jsonl(raw_path, {"event": "trial_start", **result})
    started = time.perf_counter()
    try:
        if arm in SINGLE_CALL_ARMS:
            result["plan"] = await single_agent(client, request, args.model, freetext, kb_version)
            result["generation_status"] = "completed"
        elif arm in {"single_call_strict", "single_call_selfcheck"}:
            result["plan"] = await single_call_strict(
                client,
                request,
                args.model,
                freetext,
                kb_version,
                schema_output=getattr(args, "schema_output", "on") == "on",
                self_check=arm == "single_call_selfcheck",
            )
            result["generation_status"] = "completed"
        elif arm == "single_call_repair":
            response, dependencies, single_plan, errors = await single_call_repair(
                client, request, args.model, freetext, kb_version, progression_mode(args)
            )
            result["single_call_plan"] = (
                single_plan.model_dump(mode="json") if single_plan else None
            )
            result["plan"] = response.plan.model_dump(mode="json") if response.plan else None
            result["errors"] = [
                *errors,
                *(error.model_dump(mode="json") for error in response.errors),
            ]
            result["generation_status"] = response.status
        else:
            service = WorkoutPlannerService(
                graph=build_workout_graph(), runtime_dependencies=dependencies
            )
            response = await service.generate_plan(request)
            result["plan"] = response.plan.model_dump(mode="json") if response.plan else None
            result["errors"] = [error.model_dump(mode="json") for error in response.errors]
            result["generation_status"] = response.status
    except Exception as exc:
        result["generation_status"] = "failed"
        result["errors"].append({"message": f"{type(exc).__name__}: {exc}"})
    finally:
        result["latency_seconds"] = time.perf_counter() - started
        await client.aclose()
    result["calls"] = client.calls
    result["inference"] = client.summary()
    # The provider's own error answer for every refused call, next to the role errors.
    result["errors"].extend(
        {
            "agent": call["stage"],
            "message": call["error"],
            "http_status": call["http_status"],
            "api_error": call["api_error"],
        }
        for call in client.calls
        if "api_error" in call
    )
    if client.fatal_error is not None:
        # Not a result of the arm: the run stops here and --resume reruns this trial.
        result["generation_status"] = ABORTED
        result["api_error"] = {"http_status": client.fatal_error.status, **client.fatal_error.error}
    events = dependencies["session_log_repository"].events
    result["events"] = events
    result["llm_skipped_stages"] = sum(event["event"] == "llm_skipped" for event in events)
    result["llm_failure_events"] = sum(event["event"] == "llm_failure" for event in events)
    # These events cover missing/failed LLM responses. Valid but unhelpful responses
    # may also trigger deterministic repairs; do not mislabel this as an exact total.
    result["fallback_trigger_lower_bound"] = (
        result["llm_skipped_stages"] + result["llm_failure_events"]
    )
    # A failed or unusable risk-review answer; since exp2 such a plan cannot be approved.
    result["risk_review_failed"] = any(
        event["agent"] == "risk_assessment" and event["event"] == "llm_failure" for event in events
    )
    result["metrics"] = evaluate_plan(result["plan"], request, knowledge_base, kb_version)
    if "gold" in profile:
        result["freetext"] = score_freetext(result["plan"], profile["gold"], result["metrics"])
    if "trainer60" in profile:
        result["trainer60"] = score_trainer60(result["plan"], profile["trainer60"])
    append_jsonl(raw_path, {"event": "trial_complete", **result})
    return result


async def run(args):
    outdir = Path(args.output).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "raw").mkdir(exist_ok=True)
    freetext = args.profile_set != "main"
    trainer60 = args.profile_set == "trainer60"
    pool = PROFILE_SETS[args.profile_set]
    wanted = set(args.profiles.split(",")) if args.profiles else {p["case_id"] for p in pool}
    profiles = [p for p in pool if p["case_id"] in wanted]
    if wanted != {p["case_id"] for p in profiles}:
        raise ValueError(f"Unknown case IDs: {wanted - {p['case_id'] for p in profiles}}")
    if args.arms:
        arms = args.arms.split(",")
        if unknown := set(arms) - set(ARMS):
            raise ValueError(f"Unknown arms: {sorted(unknown)}; choose from {ARMS}")
    else:
        arms = ["deterministic"] if args.mode == "sanity" else ["multi_agent", "single_agent"]
    v2 = protocol(args) == "2.0"
    knowledge_base = KNOWLEDGE_BASES[protocol(args)]
    # Protocol 1.2 keeps the previous manifest exactly: no v2 keys at all.
    v2_keys = {"protocol", "constraint_mapping", "progression_mode"}
    hidden = {"output", "resume"} | (set() if v2 else v2_keys)
    config = {key: value for key, value in vars(args).items() if key not in hidden}
    manifest = {
        "protocol_version": "2.0" if v2 else "1.2-exp2" if freetext else "1.1",
        "freetext_gold_sha256": GOLD_SHA256 if args.profile_set == "freetext" else None,
        **({"trainer60_sha256": TRAINER60_SHA256} if trainer60 else {}),
        # The three exp2 changes and whether this run has them.
        "exp2_changes": {
            "failed_risk_review_needs_review": True,
            "single_role_freetext_prompt": freetext,
            "single_role_whole_medical_kb": freetext,
        },
        **(
            {
                "v2_options": {
                    "constraint_mapping": mapping(args),
                    "progression_mode": progression_mode(args),
                    "knowledge_base": "2.0",
                    "medical_record_count": len(knowledge_base),
                    "doctor_first_needs_review": True,
                    "stop_criteria_in_plan": True,
                    "warm_up_cool_down_blocks": True,
                }
            }
            if v2
            else {}
        ),
        "configuration": config,
        "profiles": profiles,
        "code_sha256": code_fingerprint(),
        "corpus_sha256": fingerprint({"exercises": CATALOG, "medical": knowledge_base}),
        "arms": arms,
    }
    signature = fingerprint(manifest)
    planned = {
        f"{profile['case_id']}-r{repeat}-{arm}"
        for profile in profiles
        for repeat in range(1, args.repeats + 1)
        for arm in arms
    }
    resume = getattr(args, "resume", None)
    reused, resume_info = [], None
    if resume:
        reused, resume_info = resume_plan(args, resume, planned, profiles, manifest)
    manifest_path = outdir / "manifest.json"
    if manifest_path.exists():
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        if previous["fingerprint"] != signature:
            raise ValueError(
                "Resume refused: code, profiles or configuration changed. Use new output."
            )
    else:
        metadata = {
            "created_at": datetime.now(UTC).isoformat(),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "packages": {pkg: version(pkg) for pkg in ["langgraph", "pydantic", "httpx"]},
        }
        uses_model = any(arm != "deterministic" for arm in arms)
        if uses_model and args.provider == "anthropic":
            # The key stays in request headers only; it is never written to the manifest.
            headers = anthropic_headers(anthropic_api_key(), args.anthropic_version)
            async with httpx.AsyncClient(timeout=30, headers=headers) as http:
                response = await http.get(f"{args.base_url.rstrip('/')}/v1/models/{args.model}")
                if response.status_code == 404:
                    raise ValueError(f"Requested model {args.model!r} not found")
                raise_for_api_status(response)
                metadata["anthropic_model"] = response.json()
                metadata["anthropic_messages_url"] = (
                    args.base_url.rstrip("/") + ANTHROPIC_MESSAGES_PATH
                )
                # --temperature is recorded in configuration but never sent to this API.
                metadata["temperature_settable"] = False
                metadata["anthropic_request_options"] = {
                    "thinking": {"type": "adaptive"},
                    "output_config": {"effort": args.anthropic_effort},
                    "max_tokens": args.num_predict,
                }
        elif uses_model:
            async with httpx.AsyncClient(timeout=30) as http:
                response = await http.get(args.base_url.rstrip("/") + "/api/tags")
                raise_for_api_status(response)
                metadata["ollama_tags"] = response.json()
                names = [row["name"] for row in response.json().get("models", [])]
                if args.model not in names:
                    raise ValueError(
                        f"Requested model {args.model!r} not found; available: {names}"
                    )
                response = await http.get(args.base_url.rstrip("/") + "/api/version")
                if response.is_success:
                    metadata["ollama_version"] = response.json()
            try:
                metadata["gpu"] = subprocess.run(
                    ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv"],
                    capture_output=True,
                    text=True,
                    timeout=20,
                ).stdout
            except Exception as exc:  # recorded, never fatal
                metadata["gpu"] = f"unavailable: {exc}"
        manifest_path.write_text(
            json.dumps(
                {
                    **manifest,
                    "fingerprint": signature,
                    "environment": metadata,
                    **({"resume": resume_info} if resume else {}),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        (outdir / "corpus.json").write_text(
            json.dumps(
                {"exercise_catalog": CATALOG, "medical_knowledge": knowledge_base}, indent=2
            ),
            encoding="utf-8",
        )
    results_path = outdir / "results.jsonl"
    if resume and not results_path.exists():
        seed_results(results_path, reused, Path(resume_info["source"]).parent, outdir)
    results = []
    if results_path.exists():
        # A killed write is detectable: never silently discard a malformed checkpoint.
        results = load_rows(results_path)
    if contaminated := [row["trial_id"] for row in results if is_contaminated(row)]:
        raise ValueError(
            f"Resume refused: {len(contaminated)} trials in {results_path} got provider API "
            f"errors; rerun them with --resume {outdir} --output <new directory>"
        )
    done = {row["trial_id"] for row in results}
    jobs = [(profile, repeat) for profile in profiles for repeat in range(1, args.repeats + 1)]
    rng = random.Random(args.seed)
    rng.shuffle(jobs)
    for index, (profile, repeat) in enumerate(jobs):
        ordered_arms = list(arms)
        rng.shuffle(ordered_arms)
        for arm in ordered_arms:
            trial_id = f"{profile['case_id']}-r{repeat}-{arm}"
            if trial_id in done:
                continue
            print(f"[{index + 1}/{len(jobs)}] Starting {trial_id}", flush=True)
            result = await trial(args, profile, repeat, arm, outdir)
            append_jsonl(results_path, result)
            results.append(result)
            write_report(outdir, results, expected=len(jobs) * len(arms))
            if result["generation_status"] == ABORTED:
                error = result["api_error"]
                raise RunAbortedError(
                    f"{trial_id} got HTTP {error['http_status']} {error.get('type')}: "
                    f"{error.get('message')}. {len(results)} trials are in {results_path}; "
                    f"no further trials were started. Continue later with "
                    f"--resume {outdir} --output <new directory>."
                )
            print(
                f"Completed {trial_id}: {result['generation_status']}; "
                f"checks={result['metrics']['passed_checks']}/9; "
                f"calls={result['inference']['http_calls']}; "
                f"seconds={result['latency_seconds']:.1f}",
                flush=True,
            )
    write_report(outdir, results, expected=len(jobs) * len(arms))
    print(f"Results: {outdir}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["sanity", "llm"], default="sanity")
    parser.add_argument("--arms", help=f"Comma-separated arms overriding --mode: {','.join(ARMS)}")
    parser.add_argument(
        "--provider",
        choices=["ollama", "anthropic"],
        default=os.environ.get("LLM_PROVIDER", "ollama"),
        help="Default: env LLM_PROVIDER, else ollama. anthropic reads env ANTHROPIC_API_KEY.",
    )
    parser.add_argument(
        "--anthropic-version", default=os.environ.get("ANTHROPIC_VERSION", ANTHROPIC_VERSION)
    )
    parser.add_argument(
        "--anthropic-effort", default=os.environ.get("ANTHROPIC_EFFORT", ANTHROPIC_EFFORT)
    )
    parser.add_argument("--output", required=True)
    parser.add_argument(
        "--resume",
        help="Earlier output directory or results.jsonl: reuse its trials without provider API "
        "errors, rerun the rest into --output (a new directory)",
    )
    parser.add_argument("--base-url", help="Default: 127.0.0.1:11434 (ollama) or the Anthropic API")
    parser.add_argument(
        "--model", help="Default: qwen2.5:0.5b (ollama) or env ANTHROPIC_MODEL (anthropic)"
    )
    parser.add_argument("--profile-set", choices=list(PROFILE_SETS), default="main")
    parser.add_argument(
        "--protocol",
        choices=["1.2", "2.0"],
        default="1.2",
        help="1.2 (default) reproduces earlier runs; 2.0 = knowledge base 2.0, catalog "
        "mapping, doctor-first, stop criteria, warm-up/cool-down blocks",
    )
    parser.add_argument(
        "--constraint-mapping",
        choices=["exact", "catalog"],
        help="Default: catalog under --protocol 2.0, exact under 1.2",
    )
    parser.add_argument(
        "--progression-mode",
        choices=["fixed_cycle", "adaptive"],
        help="Default: adaptive under --protocol 2.0, fixed_cycle under 1.2",
    )
    parser.add_argument(
        "--profiles", help="Comma-separated predefined IDs, e.g. N01,S03, F01 or T01"
    )
    parser.add_argument(
        "--schema-output",
        choices=["on", "off"],
        default="on",
        help="single_call_strict and single_call_selfcheck only: constrain decoding to the plan "
        "schema (Ollama format, Anthropic structured output); off keeps the re-asks and retries",
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--weeks", type=int, choices=range(1, 25), help="Pilot override; report it")
    parser.add_argument("--seed", type=int, default=20261008)
    parser.add_argument("--temperature", type=float, default=0.2)
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--num-ctx", type=int, default=32768)
    parser.add_argument("--num-predict", type=int, default=12288)
    parser.add_argument("--num-thread", type=int, default=8)
    args = parser.parse_args()
    args.base_url = args.base_url or DEFAULT_BASE_URLS[args.provider]
    if args.model is None:
        args.model = (
            os.environ.get("ANTHROPIC_MODEL", ANTHROPIC_MODEL)
            if args.provider == "anthropic"
            else "qwen2.5:0.5b"
        )
    if args.protocol == "1.2" and args.constraint_mapping == "catalog":
        parser.error("--constraint-mapping catalog requires --protocol 2.0")
    if args.protocol == "1.2" and args.progression_mode == "adaptive":
        parser.error("--progression-mode adaptive requires --protocol 2.0")
    if args.repeats < 1 or args.num_ctx < 1024 or args.num_predict < 1 or args.num_thread < 1:
        parser.error("repeats, num-predict and num-thread must be positive; num-ctx at least 1024")
    try:
        asyncio.run(run(args))
    except RunAbortedError as exc:
        print(f"ABORTED on a provider API error: {exc}", file=sys.stderr, flush=True)
        sys.exit(3)


if __name__ == "__main__":
    main()
