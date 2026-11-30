"""Version 2.0 adaptive progression and feedback rules (PROGRESSION_MODE=adaptive).

Every threshold of the adaptive mode is in this module (documented in docs/PROGRESSION_V2.md).
The progress planner's model may propose weekly steps and RPE; these functions bound and apply
them (the model proposes, the code decides). The rules follow one practising trainer's plans:
3-4 repetitions in reserve, a light start, gradual increase, a deload week and stopping on pain.
They are prototype coaching rules, not clinically validated ones.

A "load step" is applied to the schedule maker's fitted baseline prescription: each step up to
REP_STEP_CAP adds one repetition to repetition-based work and TIMED_STEP_SECONDS to a timed
bout; from EXTRA_SET_FROM_STEP one set is added. No kilogram load is prescribed.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

from workout_agent.agents.planning_rules import _parse_reps, adjust_reps
from workout_agent.models.domain import ExercisePrescription

FIXED_CYCLE = "fixed_cycle"  # v1.2: repeating 0/+1/+2/0 repetition cycle, feedback unused
ADAPTIVE = "adaptive"  # v2.0: load steps carried over between plans and adjusted by feedback

# Load ladder.
MAX_STEP = 5
REP_STEP_CAP = 4
TIMED_STEP_SECONDS = 5
EXTRA_SET_FROM_STEP = 5
MAX_SETS = 5

# Shape of every four-week block: start step, +1, +2, then a deload week at the start step
# with DELOAD_SET_FRACTION of the sets. Each later block starts one step higher.
WEEK_STEP_OFFSETS = (0, 1, 2, 0)
WEEK_REPS_IN_RESERVE = (4.0, 3.5, 3.0, 5.0)  # target RPE = 10 - reps in reserve: 6, 6.5, 7, 5
DELOAD_SET_FRACTION = 0.6
MIN_PROPOSED_RPE = 5.0  # a model RPE proposal is clamped to [MIN_PROPOSED_RPE, rule RPE]

# Feedback thresholds (session RPE on the 1-10 scale).
HIGH_RPE = 8.5  # any session at or above: the next plan starts one step below that week
EASY_RPE = 7.0  # every session at or below, all completed, no pain: the next plan progresses
PAIN_REMOVE_REPORTS = 2  # sessions in which one exercise was reported painful: removed, flagged
PAIN_REDUCED_SETS = 1  # an exercise reported painful once: step 0 and one set fewer (min 1)
# perceived_difficulty (1-5) mapped to RPE when the session has no explicit RPE.
DIFFICULTY_TO_RPE = {1: 4.0, 2: 5.5, 3: 7.0, 4: 8.5, 5: 10.0}


def progression_mode(settings: Any) -> str:
    """Settings objects without the field (v1.2 harness/tests) keep the fixed cycle."""

    return getattr(settings, "progression_mode", FIXED_CYCLE)


def week_rule(start_step: int, week_number: int) -> tuple[int, float, bool]:
    """Return the rule step, target RPE and deload flag of one plan week."""

    block, phase = divmod(week_number - 1, 4)
    step = min(MAX_STEP, start_step + block + WEEK_STEP_OFFSETS[phase])
    return step, 10.0 - WEEK_REPS_IN_RESERVE[phase], phase == 3


def apply_step(item: ExercisePrescription, step: int, *, deload: bool = False) -> None:
    """Apply a load step (and the deload set reduction) to a baseline prescription in place."""

    lower, upper, timed = _parse_reps(item.reps)
    increase = min(step, REP_STEP_CAP)
    if timed and increase:
        add = increase * TIMED_STEP_SECONDS
        item.reps = f"{lower + add} s" if lower == upper else f"{lower + add}-{upper + add} s"
    elif not timed:
        item.reps = adjust_reps(item.reps, increase)
    if step >= EXTRA_SET_FROM_STEP and item.sets < MAX_SETS:
        item.sets += 1
    if deload:
        item.sets = max(1, math.ceil(item.sets * DELOAD_SET_FRACTION))


def session_rpe(entry: dict[str, Any]) -> float | None:
    if entry.get("rpe") is not None:
        return float(entry["rpe"])
    return DIFFICULTY_TO_RPE.get(entry.get("perceived_difficulty"))


@dataclass
class HistoryDecision:
    """Where the next plan starts and which exercises feedback reduced or removed."""

    start_step: int = 0
    rule: str = "new_user"
    reason: str = "No stored plan: light start at step 0."
    previous_plan_id: str | None = None
    painful_once: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _plan_week_steps(plan: dict[str, Any]) -> list[int]:
    steps = (plan.get("metadata") or {}).get("progression_week_steps")
    if steps:
        return [int(value) for value in str(steps).split(",")]
    # A v1.2 fixed-cycle plan: its applied repetition increment equals the step.
    return [int(t.get("rep_adjustment") or 0) for t in plan.get("progression_targets", [])] or [0]


def decide_next_start(
    last_plan: dict[str, Any] | None, feedback: list[dict[str, Any]]
) -> HistoryDecision:
    """Deterministic feedback rules; `feedback` holds the user's stored session logs.

    Precedence: reduce (high RPE, or pain not tied to an exercise) > repeat_week (a session
    logged as not completed) > progress (every session easy) > hold. Pain tied to exercises is
    handled per exercise and counted over the user's whole feedback history.
    """

    reports: dict[str, int] = {}
    for entry in feedback:
        painful = {str(i).strip().lower() for i in entry.get("painful_exercise_ids") or []}
        for exercise_id in painful:
            if exercise_id:
                reports[exercise_id] = reports.get(exercise_id, 0) + 1
    removed = sorted(i for i, count in reports.items() if count >= PAIN_REMOVE_REPORTS)
    painful_once = sorted(i for i, count in reports.items() if count < PAIN_REMOVE_REPORTS)
    if last_plan is None:
        return HistoryDecision(painful_once=painful_once, removed=removed)

    steps = _plan_week_steps(last_plan)
    deloads = [bool(t.get("deload")) for t in last_plan.get("progression_targets", [])]
    deloads += [False] * (len(steps) - len(deloads))
    days = max(1, len((last_plan.get("weekly_schedule") or [{}])[0].get("days") or []))
    plan_id = last_plan.get("plan_id")
    entries = [entry for entry in feedback if entry.get("plan_id") == plan_id]

    def decision(start: int, rule: str, reason: str) -> HistoryDecision:
        return HistoryDecision(
            start_step=max(0, min(MAX_STEP, start)),
            rule=rule,
            reason=reason,
            previous_plan_id=plan_id,
            painful_once=painful_once,
            removed=removed,
        )

    def week_of(entry: dict[str, Any]) -> int:
        return min(len(steps), (int(entry.get("session_number") or 1) - 1) // days + 1)

    if not entries:
        return decision(steps[0], "no_feedback", "No feedback on the last plan: repeat its start.")
    hard = [
        entry
        for entry in entries
        if (entry.get("pain") and not entry.get("painful_exercise_ids"))
        or (session_rpe(entry) or 0) >= HIGH_RPE
    ]
    if hard:
        week = min(week_of(entry) for entry in hard)
        return decision(
            steps[week - 1] - 1,
            "reduce",
            f"Session RPE >= {HIGH_RPE:g} or unlocalised pain in week {week}: "
            "start one step below that week.",
        )
    skipped = [entry for entry in entries if not entry.get("completed", True)]
    if skipped:
        week = min(week_of(entry) for entry in skipped)
        return decision(
            steps[week - 1], "repeat_week", f"Session not completed in week {week}: repeat it."
        )
    trained = [steps[week_of(e) - 1] for e in entries if not deloads[week_of(e) - 1]]
    level = max(trained, default=steps[0])
    easy = all(
        (session_rpe(entry) or 10) <= EASY_RPE
        and not entry.get("skipped_exercise_ids")
        and not entry.get("pain")
        and not entry.get("painful_exercise_ids")
        for entry in entries
    )
    if easy:
        return decision(
            level + 1,
            "progress",
            f"All logged sessions completed at RPE <= {EASY_RPE:g}: continue one step above "
            f"the highest trained step {level}.",
        )
    return decision(
        level, "hold", f"Sessions completed with moderate effort: repeat the trained step {level}."
    )
