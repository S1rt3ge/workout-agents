"""Behavioral regressions for applied progression, time budgets, and calendar conflicts."""

import math
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from workout_agent.agents import (
    plan_export,
    planning_rules,
    progress_planner,
    risk_assessment,
    schedule_maker,
)
from workout_agent.agents.planning_rules import (
    _parse_reps,
    adjust_reps,
    estimate_session_minutes,
    fit_day_to_budget,
)
from workout_agent.core.state import build_initial_state
from workout_agent.models.api import GeneratePlanRequest
from workout_agent.models.domain import DayPlan, Exercise, ExercisePrescription, WeekPlan


def make_state(*, weeks=4, days=3, minutes=45, preferred=None):
    request = GeneratePlanRequest.model_validate(
        {
            "weeks": weeks,
            "user_profile": {
                "goals": ["general fitness"],
                "metrics": {"age": 30, "height_cm": 175, "weight_kg": 75},
                "availability": {
                    "days_per_week": days,
                    "minutes_per_session": minutes,
                    "preferred_days": preferred or [],
                },
            },
            "constraints": {},
        }
    )
    state = build_initial_state(
        request,
        {
            "settings": SimpleNamespace(
                max_risk_retries=2,
                disable_llm_calls=True,
                ollama_dev_model="test",
                ollama_eval_model="test",
            ),
            "ollama_client": SimpleNamespace(chat_json=AsyncMock()),
            "session_log_repository": SimpleNamespace(log_event=AsyncMock()),
            "workout_plan_repository": SimpleNamespace(save_plan=AsyncMock()),
        },
    )
    names = [
        "Bench Press", "Incline Bench Press", "Tricep Pushdown", "Shoulder Press",
        "Lat Pulldown", "Face Pull", "Cable Row", "Bicep Curl",
        "Leg Press", "Leg Curl", "Hip Thrust", "Calf Raise", "Pallof Press",
    ]
    state["candidate_exercises"] = [
        Exercise(exercise_id=str(index), name=name, category="strength")
        for index, name in enumerate(names)
    ]
    return state


def prescription(*, name="Example", sets=3, reps="6-10", rest=120):
    return ExercisePrescription(
        exercise_id=name, exercise_name=name, sets=sets, reps=reps, rest_seconds=rest,
    )


def day(*, name="Monday", recovery=36, exercises=None):
    return DayPlan(
        day_name=name,
        focus="Full Body",
        recovery_hours_after_day=recovery,
        exercises=exercises if exercises is not None else [prescription()],
    )


def test_duration_estimate_includes_work_rest_transitions_and_one_overhead():
    # 480s overhead + 60s transition + (3*10*4 + 2*120) + (2*60 + 1*60) = 1080s.
    exercises = [prescription(), prescription(name="Bike", sets=2, reps="60 s", rest=60)]
    assert estimate_session_minutes(exercises) == 18.0


def test_timed_prescriptions_do_not_receive_repetition_increments():
    assert adjust_reps("30 s", 2) == "30 s"
    assert adjust_reps("1-2 min", 2) == "1-2 min"
    assert adjust_reps("6–10", 2) == "8-12"


@pytest.mark.parametrize("reps", ["unknown", "0", "12-6", "0 s", "AMRAP"])
def test_unquantified_or_invalid_prescriptions_are_not_silently_estimated(reps):
    with pytest.raises(ValueError, match="Cannot estimate"):
        estimate_session_minutes([prescription(reps=reps)])


REPS_UNITS = ["rep", "reps", "s", "sec", "second", "seconds", "min", "minute", "minutes"]
REPS_SUFFIXES = ["", *REPS_UNITS, *(f" {unit}" for unit in REPS_UNITS)]


def test_every_reps_pattern_match_parses():
    # Table E.10 H9: the strict format schema allows only reps that _parse_reps reads.
    pattern = re.compile(planning_rules.READABLE_REPS_PATTERN)
    numbers = [*range(0, 121), 199, 200, 201, 999, 1000]
    quantities = [
        *map(str, numbers),
        *(f"{a}-{b}" for a in numbers for b in numbers),
        *(f"0{a}" for a in numbers),
    ]
    matched = 0
    for quantity in quantities:
        for suffix in REPS_SUFFIXES:
            if pattern.fullmatch(quantity + suffix):
                _parse_reps(quantity + suffix)  # raises if the pattern let it through wrongly
                matched += 1
    assert matched > 100_000


@pytest.mark.parametrize(
    "reps", ["6-10", "8-12 reps", "30 s", "60s", "1-2 min", "45-60 s", "10-10", "9-120", "999"]
)
def test_reps_pattern_accepts_the_prompt_forms(reps):
    assert re.fullmatch(planning_rules.READABLE_REPS_PATTERN, reps)


@pytest.mark.parametrize(
    "reps", ["10-12 per leg", "10 per side", "AMRAP", "12-6", "20-19", "0", "0 s", ""]
)
def test_reps_pattern_rejects_what_the_estimate_cannot_read(reps):
    assert not re.fullmatch(planning_rules.READABLE_REPS_PATTERN, reps)


def test_time_fitting_never_returns_an_empty_session_or_mutates_input():
    original = day(exercises=[prescription(name=str(i), sets=5) for i in range(6)])
    fitted = fit_day_to_budget(original, 20)
    assert fitted.exercises
    assert all(item.sets == 5 for item in original.exercises)
    peak = [
        item.model_copy(update={"reps": adjust_reps(item.reps, 2)}) for item in fitted.exercises
    ]
    assert estimate_session_minutes(peak) <= 20
    assert "Time budget fitting changed" in fitted.duration_estimate_note
    with pytest.raises(ValueError, match="cannot fit"):
        fit_day_to_budget(day(exercises=[prescription(sets=1, reps="2000 s")]), 20)
    with pytest.raises(ValueError, match="at least one"):
        fit_day_to_budget(day(exercises=[]), 20)


@pytest.mark.parametrize("weeks", range(1, 25))
async def test_every_accepted_horizon_applies_cycles_and_reports_actual_targets(weeks):
    state = make_state(weeks=weeks)
    await schedule_maker.run(state)
    await progress_planner.run(state)
    assert state["errors"] == []
    assert len(state["weekly_schedule"]) == len(state["progression_targets"]) == weeks
    baseline = state["weekly_schedule"][0]
    baseline_sets = sum(item.sets for item_day in baseline.days for item in item_day.exercises)
    for week, target in zip(state["weekly_schedule"], state["progression_targets"], strict=True):
        phase = (week.week_number - 1) % 4
        increment = [0, 1, 2, 0][phase]
        target_rpe = [7.0, 7.0, 7.5, 6.0][phase]
        actual_sets = sum(item.sets for item_day in week.days for item in item_day.exercises)
        assert target.volume_multiplier == actual_sets / baseline_sets
        assert target.load_adjustment_kg is None
        assert target.intensity_delta_pct == 0
        assert target.deload is (phase == 3)
        assert f"Week {week.week_number}," in target.notes
        for actual_day, base_day in zip(week.days, baseline.days, strict=True):
            for actual, base in zip(actual_day.exercises, base_day.exercises, strict=True):
                assert actual.exercise_id == base.exercise_id
                # Independent expected numeric values: generated strength baseline is 6-10.
                assert actual.reps == f"{6 + increment}-{10 + increment}"
                expected_sets = max(1, math.ceil(base.sets * .6)) if phase == 3 else base.sets
                assert actual.sets == expected_sets
                assert actual.target_rpe == target.target_rpe == target_rpe


@pytest.mark.parametrize("minutes", [20, 45, 180])
@pytest.mark.parametrize("days", range(1, 8))
async def test_peak_and_deload_weeks_remain_nonempty_within_requested_time(minutes, days):
    state = make_state(weeks=8, minutes=minutes, days=days)
    await schedule_maker.run(state)
    await progress_planner.run(state)
    assert state["errors"] == []
    for week in state["weekly_schedule"]:
        assert len(week.days) == days
        for planned_day in week.days:
            assert planned_day.exercises
            # Independent calculation for the all-strength test pool.
            seconds = 480 + (len(planned_day.exercises) - 1) * 60
            seconds += sum(
                item.sets * int(item.reps.split("-")[-1]) * 4
                + (item.sets - 1) * item.rest_seconds
                for item in planned_day.exercises
            )
            assert seconds <= minutes * 60
            assert planned_day.estimated_duration_minutes == math.ceil(seconds / 60 * 100) / 100


async def test_partial_or_extreme_llm_targets_cannot_replace_applied_numeric_policy():
    state = make_state(weeks=8)
    await schedule_maker.run(state)
    state["runtime"]["settings"].disable_llm_calls = False
    state["runtime"]["ollama_client"].chat_json.return_value = {
        "targets": [{"week_number": 99, "volume_multiplier": 2, "intensity_delta_pct": 100,
                     "load_adjustment_kg": 50, "target_rpe": 10}]
    }
    await progress_planner.run(state)
    assert [target.week_number for target in state["progression_targets"]] == list(range(1, 9))
    assert all(target.load_adjustment_kg is None for target in state["progression_targets"])
    assert state["plan_context"]["llm_progression_suggestions"]["targets"][0]["week_number"] == 99


async def test_calendar_conflict_crossing_week_boundary_forces_review():
    state = make_state(weeks=2, days=2, preferred=["Sunday", "Monday"])
    await schedule_maker.run(state)
    await progress_planner.run(state)
    await risk_assessment.run(state)
    await plan_export.run(state)
    assert state["final_plan"].status == "needs_review"
    assert any(
        "week 2 Monday" in issue.reason and "24 h" in issue.reason
        for issue in state["safety_assessment"].issues
    )
    assert state["should_reselect_exercises"] is False


def test_calendar_check_uses_dates_even_when_session_list_is_unsorted():
    state = make_state(weeks=1, days=2)
    state["weekly_schedule"] = [
        WeekPlan(week_number=1, days=[day(name="Thursday", recovery=48), day(name="Monday")])
    ]
    assert risk_assessment.planning_consistency_issues(state) == []


async def test_time_and_target_mismatches_are_exposed_before_export():
    state = make_state(weeks=1, days=1, minutes=20)
    await schedule_maker.run(state)
    await progress_planner.run(state)
    planned_day = state["weekly_schedule"][0].days[0]
    planned_day.exercises = [prescription(name=str(i), sets=10) for i in range(6)]
    planned_day.estimated_duration_minutes = 10
    state["progression_targets"][0].volume_multiplier = .5
    await risk_assessment.run(state)
    await plan_export.run(state)
    reasons = " ".join(issue.reason for issue in state["safety_assessment"].issues)
    assert "exceeds" in reasons
    assert "reported duration" in reasons
    assert "set-count ratio" in reasons
    assert "RPE differs" in reasons
    assert state["final_plan"].status == "needs_review"
