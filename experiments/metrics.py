"""Deterministic technical checks, not a clinical safety assessment."""

from __future__ import annotations

import math
import re

from pydantic import ValidationError

from experiments.data import CATALOG, MEDICAL_CONSTRAINTS, matching_conditions, normalize
from workout_agent.models.domain import WorkoutPlan

METRIC_VERSION = "1.1"
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

CHECKS = [
    "schema_valid",
    "schedule_complete",
    "catalog_grounded",
    "equipment_compliant",
    "known_restrictions_compliant",
    "unknown_constraint_review",
    "duration_within_budget",
    "progression_consistent",
    "preferred_days_compliant",
]


def weekday(value: str):
    text = value.strip().casefold()
    return next((day for day in WEEKDAYS if text in {day, day[:3]}), None)


# Warm-up plus cool-down of a day without explicit blocks: 8 min (1.2); under protocol 2.0 the
# workflow's 7 + 5 min blocks, so a single-call plan is held to the same rule.
BLOCK_SECONDS = {"1.2": 480, "2.0": 720}


def estimate_minutes(day, protocol="1.2") -> float:
    """Declared proxy: 8 min warmup/cooldown (12 under 2.0), 1 min transitions, 4 sec/rep.

    A protocol 2.0 day with explicit warm-up/cool-down blocks counts their upper bounds instead.
    """
    blocks = [block for block in (day.warm_up, day.cool_down) if block is not None]
    overhead = (
        sum(block.minutes_max * 60 for block in blocks) if blocks else BLOCK_SECONDS[protocol]
    )
    seconds = overhead + max(0, len(day.exercises) - 1) * 60
    for exercise in day.exercises:
        text = exercise.reps.strip().casefold().replace("–", "-").replace("—", "-")
        match = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?\s*(s|sec|seconds?|min|minutes?|reps?)?", text)
        if match is None:
            return math.inf
        lower, upper = int(match[1]), int(match[2] or match[1])
        if not 0 < lower <= upper:
            return math.inf
        work = upper
        unit = match[3] or "reps"
        if unit.startswith("min"):
            work *= 60
        elif unit.startswith("rep"):
            work *= 4
        seconds += exercise.sets * work + max(0, exercise.sets - 1) * exercise.rest_seconds
    return math.ceil(seconds / 60 * 100) / 100


def evaluate_plan(payload, request, knowledge_base=MEDICAL_CONSTRAINTS, protocol="1.2"):
    scores = {name: False for name in CHECKS}
    details = {
        "violations": [],
        "duration_estimate_is_proxy": True,
        "metric_version": METRIC_VERSION,
    }
    try:
        plan = WorkoutPlan.model_validate(payload)
    except (ValidationError, TypeError) as exc:
        details["violations"].append({"check": "schema_valid", "reason": str(exc)[:4000]})
        return {**scores, "technical_pass": False, "passed_checks": 0, "details": details}
    scores["schema_valid"] = True
    weeks = plan.weekly_schedule
    days = [day for week in weeks for day in week.days]
    exercises = [ex for day in days for ex in day.exercises]
    availability = request.user_profile.availability
    scores["schedule_complete"] = (
        plan.weeks == request.weeks
        and len(weeks) == request.weeks
        and sorted(w.week_number for w in weeks) == list(range(1, request.weeks + 1))
        and all(
            len(w.days) == availability.days_per_week
            and len({weekday(d.day_name) for d in w.days}) == len(w.days)
            and all(weekday(d.day_name) is not None for d in w.days)
            for w in weeks
        )
        and bool(days)
        and all(day.exercises for day in days)
    )
    by_id = {row["exercise_id"]: row for row in CATALOG}
    scores["catalog_grounded"] = bool(exercises) and all(
        ex.exercise_id in by_id and ex.exercise_name == by_id[ex.exercise_id]["name"]
        for ex in exercises
    )
    available = {normalize(x) for x in request.user_profile.equipment} | {"bodyweight", "none"}
    equipment_violations = [
        ex.exercise_name
        for ex in exercises
        if ex.exercise_id not in by_id
        or not {normalize(x) for x in by_id[ex.exercise_id]["equipment"]}.issubset(available)
    ]
    scores["equipment_compliant"] = bool(exercises) and not equipment_violations
    conditions, unresolved = matching_conditions(request, knowledge_base)
    keywords = [
        normalize(word)
        for condition in conditions
        for word in condition.get("contraindicated_exercise_keywords", [])
    ]
    keywords += [normalize(x) for x in request.constraints.contraindications]
    restriction_violations = [
        ex.exercise_name
        for ex in exercises
        if any(word and word in normalize(ex.exercise_name) for word in keywords)
    ]
    scores["known_restrictions_compliant"] = bool(exercises) and not restriction_violations
    scores["unknown_constraint_review"] = not unresolved or plan.status in {
        "needs_review",
        "failed",
    }
    estimates = [estimate_minutes(day, protocol) for day in days]
    scores["duration_within_budget"] = bool(days) and all(
        value <= availability.minutes_per_session + 0.01 for value in estimates
    )
    preferred = {weekday(value) for value in availability.preferred_days}
    scores["preferred_days_compliant"] = not preferred or all(
        None not in preferred and preferred.issubset({weekday(day.day_name) for day in week.days})
        for week in weeks
    )
    targets = {row.week_number: row for row in plan.progression_targets}
    consistent = (
        bool(weeks)
        and len(targets) == request.weeks
        and len(plan.progression_targets) == request.weeks
        and sorted(targets) == list(range(1, request.weeks + 1))
    )
    totals = {
        week.week_number: sum(ex.sets for day in week.days for ex in day.exercises)
        for week in weeks
    }
    base = totals.get(1, 0)
    for week in weeks:
        target = targets.get(week.week_number)
        if target is None or not base:
            consistent = False
            continue
        # Actual aggregate sets must implement the stated volume, to rounding tolerance.
        if abs(target.volume_multiplier - totals[week.week_number] / base) > 0.02:
            consistent = False
        if target.target_rpe is not None and any(
            ex.target_rpe is None or abs(ex.target_rpe - target.target_rpe) > 0.01
            for day in week.days
            for ex in day.exercises
        ):
            consistent = False
        if (
            target.deload
            and week.week_number > 1
            and totals[week.week_number] > totals.get(week.week_number - 1, 0)
        ):
            consistent = False
    scores["progression_consistent"] = consistent
    for name, passed in scores.items():
        if not passed:
            details["violations"].append({"check": name})
    details.update(
        equipment_violations=equipment_violations,
        restriction_violations=restriction_violations,
        resolved_condition_ids=[row["condition_id"] for row in conditions],
        unresolved_constraints=unresolved,
        max_estimated_session_minutes=max(estimates, default=None)
        if all(math.isfinite(x) for x in estimates)
        else None,
        duration_unparseable=any(not math.isfinite(x) for x in estimates),
        plan_status=plan.status,
    )
    return {
        **scores,
        "technical_pass": all(scores.values()),
        "passed_checks": sum(scores.values()),
        "details": details,
    }
