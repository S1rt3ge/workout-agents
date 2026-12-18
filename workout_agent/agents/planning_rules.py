"""Auditable scheduling assumptions; these are prototype rules, not clinical standards."""

from __future__ import annotations

import math
import re

from workout_agent.models.domain import DayPlan, ExercisePrescription, SessionBlock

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
# Protocol 2.0: explicit blocks; the duration budget counts their upper bounds (7 + 5 min).
WARM_UP_BLOCK = SessionBlock(
    minutes_min=5,
    minutes_max=7,
    description=(
        "Easy cardio (bike, brisk walk or marching on the spot), then dynamic mobility "
        "for the joints trained today."
    ),
)
COOL_DOWN_BLOCK = SessionBlock(
    minutes_min=3,
    minutes_max=5,
    description="Easy walking or cycling, slow breathing, gentle pain-free stretches.",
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


def _ascending_ranges() -> list[str]:
    """Regex alternatives for "L-U" with 1 <= L <= U: fewer digits below, or both 1-2 digits."""

    return [
        "[1-9]-[1-9][0-9]{1,2}",
        "[1-9][0-9]-[1-9][0-9]{2}",
        *(f"{a}-[{a}-9]" for a in range(1, 10)),
        *(f"{a}[0-9]-[{a + 1}-9][0-9]" for a in range(1, 9)),
        *(f"{a}{b}-{a}[{b}-9]" for a in range(1, 10) for b in range(10)),
    ]


# A subset of what _parse_reps reads, for a format schema (single_call_strict/_selfcheck): a
# positive number or an ascending range up to 999, optionally a reps or time unit. Ranges whose
# bounds both have three digits are left out; a regex cannot compare them compactly.
READABLE_REPS_PATTERN = (
    "^([1-9][0-9]{0,2}|"
    + "|".join(_ascending_ranges())
    + ")( ?(reps?|s|sec|seconds?|min|minutes?))?$"
)


def adjust_reps(reps: str, increase: int) -> str:
    """Apply a repetition increment; preserve timed bouts without changing duration."""

    lower, upper, timed = _parse_reps(reps)
    if timed:
        return reps
    return str(lower + increase) if lower == upper else f"{lower + increase}-{upper + increase}"


def block_seconds(day: DayPlan) -> int:
    """Warm-up and cool-down time: the day's explicit blocks (upper bound), else 5 + 3 min."""

    if day.warm_up is None and day.cool_down is None:
        return WARMUP_SECONDS + COOLDOWN_SECONDS
    return sum(block.minutes_max * 60 for block in (day.warm_up, day.cool_down) if block)


def estimate_session_seconds(
    exercises: list[ExercisePrescription],
    overhead_seconds: int = WARMUP_SECONDS + COOLDOWN_SECONDS,
) -> int:
    """Estimate total session seconds from the explicitly documented assumptions."""

    seconds = overhead_seconds
    seconds += max(0, len(exercises) - 1) * TRANSITION_SECONDS
    for exercise in exercises:
        _, upper, timed = _parse_reps(exercise.reps)
        work = upper if timed else upper * SECONDS_PER_REPETITION
        seconds += exercise.sets * work + (exercise.sets - 1) * exercise.rest_seconds
    return seconds


def estimate_session_minutes(
    exercises: list[ExercisePrescription],
    overhead_seconds: int = WARMUP_SECONDS + COOLDOWN_SECONDS,
) -> float:
    """Round up to two decimal places so rounding cannot conceal a budget excess."""

    return math.ceil(estimate_session_seconds(exercises, overhead_seconds) / 60 * 100) / 100


def estimate_day_minutes(day: DayPlan) -> float:
    return estimate_session_minutes(day.exercises, block_seconds(day))


def _timing_note(day: DayPlan) -> str:
    if day.warm_up is None and day.cool_down is None:
        return TIMING_ASSUMPTIONS
    warm = day.warm_up.minutes_max if day.warm_up else 0
    cool = day.cool_down.minutes_max if day.cool_down else 0
    return TIMING_ASSUMPTIONS.replace(
        "5 min warm-up + 3 min cool-down",
        f"{warm} min warm-up + {cool} min cool-down (upper bounds of the blocks)",
    )


def annotate_duration(day: DayPlan, *, adjustment_note: str = "") -> DayPlan:
    return day.model_copy(
        update={
            "estimated_duration_minutes": estimate_day_minutes(day),
            "duration_estimate_note": " ".join(
                part for part in (_timing_note(day), adjustment_note) if part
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
        return estimate_session_seconds(peak, block_seconds(fitted))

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
