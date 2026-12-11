"""Regression coverage for deterministic scheduling and failed retry cleanup."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from workout_agent.agents import schedule_maker
from workout_agent.core.state import AgentState, build_initial_state
from workout_agent.models.api import GeneratePlanRequest
from workout_agent.models.domain import ConstraintProfile, Exercise


def make_state(days: int, preferred_days: list[str] | None = None) -> AgentState:
    request = GeneratePlanRequest.model_validate(
        {
            "weeks": 2,
            "user_profile": {
                "goals": ["strength"],
                "metrics": {"age": 25, "height_cm": 180, "weight_kg": 80},
                "availability": {
                    "days_per_week": days,
                    "minutes_per_session": 60,
                    "preferred_days": preferred_days or [],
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
        },
    )
    state["candidate_exercises"] = [
        Exercise(exercise_id=name, name=name, category="strength")
        for name in ["Bench Press", "Lat Pulldown", "Leg Press", "Pallof Press"]
    ]
    return state


@pytest.mark.parametrize("days", range(1, 8))
async def test_fallback_schedules_entire_supported_day_range(days: int) -> None:
    state = make_state(days)

    await schedule_maker.run(state)

    assert not state["errors"]
    assert len(state["weekly_schedule"]) == 2
    for week in state["weekly_schedule"]:
        names = [day.day_name for day in week.days]
        assert len(names) == len(set(names)) == days
        assert set(names) <= set(schedule_maker.WEEKDAYS)
        assert all(day.exercises for day in week.days)


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (1, [("Monday", "Full Body")]),
        (2, [("Monday", "Full Body"), ("Tuesday", "Conditioning")]),
        (3, [("Monday", "Push"), ("Wednesday", "Pull"), ("Friday", "Lower Body")]),
        (
            4,
            [
                ("Monday", "Push"),
                ("Tuesday", "Lower Body"),
                ("Thursday", "Pull"),
                ("Saturday", "Upper Body"),
            ],
        ),
    ],
)
def test_existing_default_day_patterns_remain(days: int, expected: list[tuple[str, str]]) -> None:
    templates = schedule_maker._build_default_day_templates(days)
    assert [(day.day_name, day.focus) for day in templates] == expected


async def test_preferences_are_normalized_deduplicated_and_filled() -> None:
    state = make_state(3, [" sunday ", "SUN", "not a day", "fri"])

    await schedule_maker.run(state)

    assert [day.day_name for day in state["weekly_schedule"][0].days] == [
        "Monday", "Friday", "Sunday"
    ]


async def test_complete_preferences_take_precedence_over_llm_days() -> None:
    state = make_state(3, ["Tuesday", "Thursday", "Saturday"])
    state["runtime"]["settings"].disable_llm_calls = False
    state["runtime"]["ollama_client"].chat_json.return_value = {
        "day_templates": [
            {"day_name": name, "focus": focus, "recovery_hours_after_day": 36}
            for name, focus in [("Monday", "Push"), ("Wednesday", "Pull"), ("Friday", "Lower")]
        ]
    }

    await schedule_maker.run(state)

    assert [day.day_name for day in state["weekly_schedule"][0].days] == [
        "Tuesday", "Thursday", "Saturday"
    ]


async def test_duplicate_llm_days_are_replaced_with_distinct_weekdays() -> None:
    state = make_state(3)
    state["runtime"]["settings"].disable_llm_calls = False
    state["runtime"]["ollama_client"].chat_json.return_value = {
        "day_templates": [
            {"day_name": name, "focus": focus, "recovery_hours_after_day": 36}
            for name, focus in [("Monday", "Push"), ("mon", "Pull"), ("unknown", "Lower")]
        ]
    }

    await schedule_maker.run(state)

    assert [day.day_name for day in state["weekly_schedule"][0].days] == [
        "Monday", "Wednesday", "Friday"
    ]


async def test_empty_reselection_clears_previous_schedule() -> None:
    state = make_state(3)
    await schedule_maker.run(state)
    assert state["weekly_schedule"]
    state["plan_context"]["coach_notes"] = ["stale note"]
    state["candidate_exercises"] = []

    await schedule_maker.run(state)

    assert not state["weekly_schedule"]
    assert "coach_notes" not in state["plan_context"]
    assert state["errors"][-1].message == "No selected exercises available for scheduling"


async def test_unfillable_session_discards_entire_schedule() -> None:
    state = make_state(3)
    await schedule_maker.run(state)
    assert state["weekly_schedule"]
    # After reselection the only exercise is barred by the shoulder limitation on every day.
    state["constraints"] = ConstraintProfile(injuries=["shoulder pain"])
    state["candidate_exercises"] = [Exercise(exercise_id="ohp", name="Overhead Press")]

    await schedule_maker.run(state)

    assert not state["weekly_schedule"]
    assert state["errors"][-1].message == (
        "Selected exercises could not fill every scheduled training session"
    )


async def test_focus_without_exercises_becomes_a_full_body_day() -> None:
    # S02: body weight only, so the default Pull day had no exercise and the plan failed.
    state = make_state(3)
    state["candidate_exercises"] = [
        Exercise(exercise_id=name.lower(), name=name, category="strength")
        for name in ["Push-Up", "Bodyweight Squat", "Plank", "Glute Bridge", "Dead Bug"]
    ]

    await schedule_maker.run(state)

    assert not state["errors"]
    [week, _] = state["weekly_schedule"]
    assert [day.focus for day in week.days] == ["Push", "Full Body", "Lower Body"]
    assert all(day.exercises for day in week.days)
