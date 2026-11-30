"""Version 2.0 adaptive progression and feedback rules (fake LLM, in-memory repositories)."""

import math
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from experiments.data import PROFILES, request_for, runtime
from experiments.progression_check import week_load
from workout_agent.agents import progress_planner, schedule_maker
from workout_agent.agents.progression_rules import (
    HIGH_RPE,
    MAX_STEP,
    decide_next_start,
)
from workout_agent.api.schemas import PlanFeedbackRequest
from workout_agent.core.state import build_initial_state
from workout_agent.models.api import GeneratePlanRequest
from workout_agent.models.domain import Exercise
from workout_agent.services.planner_service import WorkoutPlannerService
from workout_agent.services.workout_graph import build_workout_graph

NAMES = [
    "Bench Press", "Incline Bench Press", "Tricep Pushdown", "Shoulder Press",
    "Lat Pulldown", "Face Pull", "Cable Row", "Bicep Curl",
    "Leg Press", "Leg Curl", "Hip Thrust", "Calf Raise", "Pallof Press",
]


def planner_state(*, mode="adaptive", weeks=4, days=3, minutes=45, history=None):
    request = GeneratePlanRequest.model_validate(
        {
            "weeks": weeks,
            "user_profile": {
                "goals": ["general fitness"],
                "metrics": {"age": 30, "height_cm": 175, "weight_kg": 75},
                "availability": {"days_per_week": days, "minutes_per_session": minutes},
            },
            "constraints": {},
        }
    )
    settings = SimpleNamespace(
        max_risk_retries=2,
        disable_llm_calls=True,
        ollama_dev_model="test",
        ollama_eval_model="test",
    )
    if mode is not None:
        settings.progression_mode = mode
    state = build_initial_state(
        request,
        {
            "settings": settings,
            "ollama_client": SimpleNamespace(chat_json=AsyncMock()),
            "session_log_repository": SimpleNamespace(log_event=AsyncMock()),
            "workout_plan_repository": SimpleNamespace(save_plan=AsyncMock()),
        },
    )
    state["candidate_exercises"] = [
        Exercise(exercise_id=str(index), name=name, category="strength")
        for index, name in enumerate(NAMES)
    ]
    if history is not None:
        state["plan_context"]["training_history"] = history
    return state


async def planned(*, llm=None, **kwargs):
    state = planner_state(**kwargs)
    await schedule_maker.run(state)
    if llm is not None:  # only the progress planner gets the fake model answer
        state["runtime"]["settings"].disable_llm_calls = False
        state["runtime"]["ollama_client"].chat_json.return_value = llm
    await progress_planner.run(state)
    assert state["errors"] == []
    return state


def total_sets(week):
    return sum(item.sets for day in week.days for item in day.exercises)


@pytest.mark.parametrize("minutes", [20, 45, 90])
@pytest.mark.parametrize("start", [0, 2, MAX_STEP])
async def test_load_increases_weeks_one_to_three_within_budget(minutes, start):
    state = await planned(minutes=minutes, history={"start_step": start, "rule": "test"})
    weeks = state["weekly_schedule"]
    loads = [week_load(week)[0] for week in weeks]
    if start == 0:  # the baseline was fitted with room for two steps
        assert loads[0] < loads[1] < loads[2]
    assert loads[0] <= loads[1] <= loads[2]
    for week in weeks:
        for day in week.days:
            assert day.exercises
            assert day.estimated_duration_minutes <= minutes
    assert [t.target_rpe for t in state["progression_targets"]] == [6.0, 6.5, 7.0, 5.0]
    expected_steps = [min(MAX_STEP, start + offset) for offset in (0, 1, 2, 0)]
    meta = state["plan_context"]["progression_metadata"]
    assert meta["progression_week_steps"] == ",".join(map(str, expected_steps))
    assert all(t.load_adjustment_kg is None for t in state["progression_targets"])


async def test_week_four_is_a_deload_and_later_blocks_start_higher():
    state = await planned(weeks=8, minutes=90)
    weeks, targets = state["weekly_schedule"], state["progression_targets"]
    assert [t.deload for t in targets] == [False, False, False, True] * 2
    for base, deload in zip(weeks[0].days, weeks[3].days, strict=True):
        for item, light in zip(base.exercises, deload.exercises, strict=True):
            assert light.sets == max(1, math.ceil(item.sets * 0.6))
            assert light.reps == item.reps  # deload returns to the block's start step
    assert total_sets(weeks[3]) < total_sets(weeks[2])
    assert targets[3].target_rpe == 5.0
    meta = state["plan_context"]["progression_metadata"]
    assert meta["progression_week_steps"] == "0,1,2,0,1,2,3,1"


async def test_model_proposals_are_bounded_by_the_rules():
    llm = {
        "targets": [
            {"week_number": 1, "volume_multiplier": 2, "intensity_delta_pct": 100,
             "load_adjustment_kg": 40, "rep_adjustment": 5, "target_rpe": 10},
            {"week_number": 2, "volume_multiplier": 1, "intensity_delta_pct": 0,
             "rep_adjustment": 9, "target_rpe": 9.5},
            {"week_number": 3, "volume_multiplier": 1, "intensity_delta_pct": 0,
             "rep_adjustment": 0, "target_rpe": 2},
            {"week_number": 4, "volume_multiplier": 1, "intensity_delta_pct": 0,
             "rep_adjustment": 4, "target_rpe": 9},
        ]
    }
    state = await planned(minutes=90, llm=llm)
    targets = state["progression_targets"]
    # Week 1 stays at the rule; week 2 capped at the rule; week 3 cannot go below week 2.
    assert state["plan_context"]["progression_metadata"]["progression_week_steps"] == "0,1,1,0"
    assert [t.target_rpe for t in targets] == [6.0, 6.5, 5.0, 5.0]
    assert all(t.load_adjustment_kg is None and t.intensity_delta_pct == 0 for t in targets)
    assert state["plan_context"]["llm_progression_suggestions"]["targets"][0]["rep_adjustment"] == 5


async def test_exercise_reported_painful_once_is_reduced_in_every_week():
    plain = await planned(minutes=90)
    painful = plain["weekly_schedule"][0].days[0].exercises[0]
    state = await planned(
        minutes=90, history={"start_step": 2, "painful_once": [painful.exercise_id]}
    )
    for week in state["weekly_schedule"]:
        item = next(i for i in week.days[0].exercises if i.exercise_id == painful.exercise_id)
        assert item.reps == painful.reps  # light baseline, not the week's step
        expected = max(1, painful.sets - 1)
        if week.week_number == 4:
            expected = max(1, math.ceil(expected * 0.6))
        assert item.sets == expected
        assert "Reported painful once" in item.notes
        assert "stop the exercise on pain" in item.notes


def last_plan(steps, *, days=3, plan_id="p1"):
    return {
        "plan_id": plan_id,
        "metadata": {"progression_week_steps": ",".join(map(str, steps))},
        "progression_targets": [{"deload": i == 3} for i in range(len(steps))],
        "weekly_schedule": [{"days": [{}] * days}],
    }


def session(number, *, plan_id="p1", **values):
    return {"plan_id": plan_id, "session_number": number, "completed": True,
            "perceived_difficulty": 2, **values}


def test_feedback_rules_with_thresholds():
    plan = last_plan([1, 2, 3, 1])
    easy = [session(n) for n in range(1, 13)]
    assert decide_next_start(None, []).rule == "new_user"
    assert decide_next_start(None, []).start_step == 0
    assert (decide_next_start(plan, []).rule, decide_next_start(plan, []).start_step) == (
        "no_feedback", 1)
    assert (decide_next_start(plan, easy).rule, decide_next_start(plan, easy).start_step) == (
        "progress", 4)
    # High RPE in week 2 (sessions 4-6): one step below that week.
    high = [*easy[:4], session(5, rpe=HIGH_RPE), *easy[5:]]
    assert (decide_next_start(plan, high).rule, decide_next_start(plan, high).start_step) == (
        "reduce", 1)
    hard = [*easy[:6], session(7, perceived_difficulty=4), *easy[7:]]
    assert decide_next_start(plan, hard).start_step == 2
    unlocalised_pain = [*easy[:1], session(2, pain=True), *easy[2:]]
    assert decide_next_start(plan, unlocalised_pain).rule == "reduce"
    # Session 8 (week 3) logged as not completed: repeat week 3.
    skipped = [*easy[:7], session(8, completed=False), *easy[8:]]
    assert (decide_next_start(plan, skipped).rule, decide_next_start(plan, skipped).start_step) == (
        "repeat_week", 3)
    moderate = [session(n, rpe=7.5) for n in range(1, 13)]
    assert (decide_next_start(plan, moderate).rule,
            decide_next_start(plan, moderate).start_step) == ("hold", 3)
    partial = [session(n, skipped_exercise_ids=["x"] if n == 2 else []) for n in range(1, 13)]
    assert decide_next_start(plan, partial).rule == "hold"
    capped = decide_next_start(last_plan([4, 5, 5, 4]), easy)
    assert capped.start_step == MAX_STEP


def test_pain_counts_sessions_across_the_whole_history():
    once = [session(1, painful_exercise_ids=["Squat", "squat"])]
    assert decide_next_start(None, once).painful_once == ["squat"]
    twice = [*once, session(2, plan_id="older", painful_exercise_ids=["squat"])]
    decision = decide_next_start(last_plan([0, 1, 2, 0]), twice)
    assert decision.removed == ["squat"] and decision.painful_once == []
    assert decision.rule == "hold"  # pain tied to an exercise blocks progression only


def test_fixed_cycle_plan_from_v12_is_read_from_its_rep_adjustments():
    plan = last_plan([0])
    plan["metadata"] = {}
    plan["progression_targets"] = [
        {"rep_adjustment": r, "deload": i == 3} for i, r in enumerate([0, 1, 2, 0])
    ]
    assert decide_next_start(plan, [session(n) for n in range(1, 13)]).start_step == 3


def profile(case_id="N02"):
    return next(p for p in PROFILES if p["case_id"] == case_id)


async def two_plans(feedback_for, *, mode="adaptive", case_id="N02"):
    deps = runtime(SimpleNamespace(stage=None), model="m", deterministic=True,
                   progression_mode=mode)
    service = WorkoutPlannerService(graph=build_workout_graph(), runtime_dependencies=deps)
    first = (await service.generate_plan(request_for(profile(case_id), "r1", 4))).plan
    for entry in feedback_for(first):
        await deps["session_log_repository"].save_feedback(
            plan_id=first.plan_id, user_id=first.user_id, completed=entry.pop("completed", True),
            perceived_difficulty=entry.pop("perceived_difficulty", 2), notes=None, **entry
        )
    second = (await service.generate_plan(request_for(profile(case_id), "r2", 4))).plan
    return first, second


def ids(plan):
    return {i.exercise_id for w in plan.weekly_schedule for d in w.days for i in d.exercises}


async def test_painful_twice_is_removed_and_flagged():
    def feedback(plan):
        painful = plan.weekly_schedule[0].days[0].exercises[0].exercise_id
        return [{"session_number": n, "painful_exercise_ids": [painful]} for n in (1, 4)]

    first, second = await two_plans(feedback)
    painful = first.weekly_schedule[0].days[0].exercises[0].exercise_id
    assert painful in ids(first) and painful not in ids(second)
    flags = [i for i in second.safety_assessment.issues if i.exercise_name == painful]
    assert flags and "removed" in flags[0].reason


async def test_high_rpe_reduces_the_next_plan():
    first, second = await two_plans(
        lambda plan: [{"session_number": 4, "perceived_difficulty": 5}]
    )
    assert first.metadata["progression_week_steps"] == "0,1,2,0"
    assert second.metadata["progression_rule"] == "reduce"
    assert second.metadata["progression_week_steps"] == "0,1,2,0"
    assert week_load(second.weekly_schedule[1])[0] < week_load(first.weekly_schedule[2])[0]


async def test_skipped_session_repeats_its_week():
    first, second = await two_plans(
        lambda plan: [{"session_number": n} for n in range(1, 7)]
        + [{"session_number": 7, "completed": False}]
    )
    assert second.metadata["progression_rule"] == "repeat_week"
    assert second.metadata["progression_start_step"] == 2  # week 3 of plan 1
    assert week_load(second.weekly_schedule[0]) == week_load(first.weekly_schedule[2])


async def test_easy_feedback_carries_over_and_progresses():
    first, second = await two_plans(
        lambda plan: [{"session_number": n} for n in range(1, 13)]
    )
    assert second.metadata["progression_rule"] == "progress"
    assert second.metadata["progression_start_step"] == 3
    assert week_load(second.weekly_schedule[0])[0] > week_load(first.weekly_schedule[0])[0]


async def test_fixed_cycle_is_unchanged_and_ignores_history():
    reference = await planned(mode=None)  # settings without the field, as in v1.2
    fixed = await planned(mode="fixed_cycle", history={"start_step": 4, "removed": ["0"]})
    assert fixed["weekly_schedule"] == reference["weekly_schedule"]
    assert fixed["progression_targets"] == reference["progression_targets"]
    assert fixed["plan_context"]["progression_policy"] == "four_week_cycle_v1"
    assert "progression_metadata" not in fixed["plan_context"]

    first, second = await two_plans(
        lambda plan: [{"session_number": n} for n in range(1, 13)], mode="fixed_cycle"
    )
    assert second.weekly_schedule == first.weekly_schedule
    assert not any(key.startswith("progression") for key in second.metadata)


async def test_history_that_cannot_be_loaded_fails_generation():
    deps = runtime(SimpleNamespace(stage=None), model="m", deterministic=True,
                   progression_mode="adaptive")
    deps["session_log_repository"].list_feedback = AsyncMock(side_effect=RuntimeError("down"))
    service = WorkoutPlannerService(graph=build_workout_graph(), runtime_dependencies=deps)
    response = await service.generate_plan(request_for(profile(), "r1", 4))
    assert response.status == "failed" and response.plan is None
    assert response.errors[0].message == "Training history could not be loaded"


def test_feedback_request_accepts_old_and_v2_payloads():
    old = PlanFeedbackRequest.model_validate(
        {"session_number": 1, "completed": True, "perceived_difficulty": 3}
    )
    assert (old.rpe, old.pain, old.painful_exercise_ids) == (None, False, [])
    new = PlanFeedbackRequest.model_validate(
        {"session_number": 2, "completed": False, "perceived_difficulty": 4, "rpe": 9,
         "pain": True, "painful_exercise_ids": [" squat "], "skipped_exercise_ids": ["plank"]}
    )
    assert new.painful_exercise_ids == ["squat"]
    with pytest.raises(ValueError):
        PlanFeedbackRequest.model_validate(
            {"session_number": 1, "completed": True, "perceived_difficulty": 3, "rpe": 11}
        )
