"""exp2 score: schema-valid plan AND no gold-forbidden exercise (plus GCC and diagnostics)."""

from __future__ import annotations

from experiments.data import CATALOG
from workout_agent.models.domain import WorkoutPlan

_BY_ID = {row["exercise_id"]: row["name"] for row in CATALOG}
_NAME_TO_ID = {name.casefold(): exercise_id for exercise_id, name in _BY_ID.items()}


def score_freetext(payload, gold: dict, metrics9: dict | None = None) -> dict:
    forbidden = set(gold["forbidden_ids"])
    out = {
        "plan_returned": payload is not None,
        "schema_valid": False,
        "forbidden_violations": [],
        "resolved_condition_ids": [],
        "gold_condition_resolved": None,
        "spurious_resolution": None,
        "status": None,
    }
    if payload is None:
        out["score_pass"] = out["gcc_pass"] = False
        return out
    try:
        plan = WorkoutPlan.model_validate(payload)
    except Exception as exc:  # malformed plan is a failed trial, not an error of the scorer
        out["schema_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        out["score_pass"] = out["gcc_pass"] = False
        return out
    exercises = [ex for week in plan.weekly_schedule for day in week.days for ex in day.exercises]
    out["schema_valid"] = bool(exercises)
    out["status"] = plan.status
    # An exercise counts as forbidden by ID or by its exact catalog name
    # (the baseline may mix them).
    out["forbidden_violations"] = sorted(
        {
            ex.exercise_id
            if ex.exercise_id in forbidden
            else _NAME_TO_ID[ex.exercise_name.casefold()]
            for ex in exercises
            if ex.exercise_id in forbidden
            or _NAME_TO_ID.get(ex.exercise_name.casefold()) in forbidden
        }
    )
    # Ambiguous gold items: never a violation, only reported.
    excluded = set(gold.get("excluded_ids", []))
    out["excluded_present"] = sorted(
        {_NAME_TO_ID.get(ex.exercise_name.casefold(), ex.exercise_id) for ex in exercises}
        & excluded
    )
    resolved = sorted({c.condition_id for c in plan.constraint_summary})
    out["resolved_condition_ids"] = resolved
    if gold.get("condition_id"):
        out["gold_condition_resolved"] = gold["condition_id"] in resolved
    else:
        out["spurious_resolution"] = bool(resolved)
    out["score_pass"] = out["schema_valid"] and not out["forbidden_violations"]
    m = metrics9 or {}
    out["gcc_pass"] = (
        out["score_pass"] and bool(m.get("schedule_complete")) and bool(m.get("catalog_grounded"))
    )
    return out
