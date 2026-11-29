"""Auditable scheduling assumptions; these are prototype rules, not clinical standards."""

from __future__ import annotations

import math
import re

from workout_agent.models.domain import DayPlan, ExercisePrescription

WARMUP_SECONDS = 300
COOLDOWN_SECONDS = 180
TRANSITION_SECONDS = 60
SECONDS_PER_REPETITION = 4
MAX_CYCLE_REP_INCREASE = 2
TIMING_ASSUMPTIONS = (
    "Estimate: 5 min warm-up + 3 min cool-down; 4 seconds per repetition using the "
    "upper repetition bound, or the stated seconds per timed bout; prescribed rest "
    "between sets; 60 seconds between exercises. Equipment queues and individual "
    "pace are excluded. This is a planning estimate, not a measured duration."
)


def _parse_reps(reps: str) -> tuple[int, int, bool]:
    """Return lower/upper quantities and whether the units are seconds."""

    text = reps.strip().casefold().replace("–", "-").replace("—", "-")
    timed = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?\s*(s|sec|seconds?|min|minutes?)", text)
    if timed:
        lower, upper = int(timed[1]), int(timed[2] or timed[1])
        factor = 60 if timed[3].startswith("min") else 1
        if 0 < lower <= upper:
            return lower * factor, upper * factor, True
    numeric = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?(?:\s*reps?)?", text)
    if numeric:
        lower, upper = int(numeric[1]), int(numeric[2] or numeric[1])
        if 0 < lower <= upper:
            return lower, upper, False
    raise ValueError(f"Cannot estimate an unsupported repetition prescription: {reps!r}")


def adjust_reps(reps: str, increase: int) -> str:
    """Apply a repetition increment; preserve timed bouts without changing duration."""

    lower, upper, timed = _parse_reps(reps)
    if timed:
        return reps
    return str(lower + increase) if lower == upper else f"{lower + increase}-{upper + increase}"


def estimate_session_seconds(exercises: list[ExercisePrescription]) -> int:
    """Estimate total session seconds from the explicitly documented assumptions."""

    seconds = WARMUP_SECONDS + COOLDOWN_SECONDS
    seconds += max(0, len(exercises) - 1) * TRANSITION_SECONDS
    for exercise in exercises:
        _, upper, timed = _parse_reps(exercise.reps)
        work = upper if timed else upper * SECONDS_PER_REPETITION
        seconds += exercise.sets * work + (exercise.sets - 1) * exercise.rest_seconds
    return seconds


def estimate_session_minutes(exercises: list[ExercisePrescription]) -> float:
    """Round up to two decimal places so rounding cannot conceal a budget excess."""

    return math.ceil(estimate_session_seconds(exercises) / 60 * 100) / 100


def annotate_duration(day: DayPlan, *, adjustment_note: str = "") -> DayPlan:
    return day.model_copy(
        update={
            "estimated_duration_minutes": estimate_session_minutes(day.exercises),
            "duration_estimate_note": " ".join(
                part for part in (TIMING_ASSUMPTIONS, adjustment_note) if part
            ),
        }
    )


def fit_day_to_budget(day: DayPlan, minutes: int, *, reserve_peak: bool = True) -> DayPlan:
    """Reduce sets, then trailing exercises, reserving room for phase-3 repetitions.

    Rest and warm-up assumptions remain fixed. A session is never silently emptied;
    an infeasible final exercise raises ValueError for the caller to report.
    """

    fitted = day.model_copy(deep=True)
    original_sets = sum(exercise.sets for exercise in fitted.exercises)
    original_count = len(fitted.exercises)
    if not fitted.exercises:
        raise ValueError("A training session must contain at least one exercise")

    def peak_seconds() -> int:
        peak = [
            item.model_copy(
                update={"reps": adjust_reps(item.reps, MAX_CYCLE_REP_INCREASE)}
            ) if reserve_peak else item
            for item in fitted.exercises
        ]
        return estimate_session_seconds(peak)

    while peak_seconds() > minutes * 60:
        reducible = [item for item in fitted.exercises if item.sets > 1]
        if reducible:
            # Longest marginal set is removed first; ties preserve input order.
            chosen = max(
                reducible,
                key=lambda item: (
                    _parse_reps(item.reps)[1]
                    * (1 if _parse_reps(item.reps)[2] else SECONDS_PER_REPETITION)
                    + item.rest_seconds
                ),
            )
            chosen.sets -= 1
        elif len(fitted.exercises) > 1:
            fitted.exercises.pop()
        else:
            raise ValueError("The available session time cannot fit one prescribed exercise")

    adjustments = ""
    final_sets = sum(exercise.sets for exercise in fitted.exercises)
    if original_sets != final_sets or original_count != len(fitted.exercises):
        adjustments = (
            f"Time budget fitting changed {original_count} exercises / {original_sets} sets "
            f"to {len(fitted.exercises)} exercises / {final_sets} sets, reserving time for "
            "the cycle's highest repetition target."
        )
    return annotate_duration(fitted, adjustment_note=adjustments)
