"""The prompt's JSON contract must reach the final explanation without fallback."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from workout_agent.agents import explainability
from workout_agent.core.state import AgentState, build_initial_state
from workout_agent.models.api import GeneratePlanRequest
from workout_agent.models.domain import (
    DayPlan,
    Exercise,
    ExercisePrescription,
    MedicalConstraint,
    ProgressionTarget,
    SafetyAssessment,
    WeekPlan,
)


def make_state() -> AgentState:
    request = GeneratePlanRequest.model_validate(
        {
            "weeks": 2,
            "user_profile": {
                "goals": ["endurance"],
                "metrics": {"age": 25, "height_cm": 180, "weight_kg": 80},
                "availability": {"days_per_week": 1, "minutes_per_session": 30},
            },
            "constraints": {},
        }
    )
    state = build_initial_state(
        request,
        {
            "settings": SimpleNamespace(
                max_risk_retries=2,
                disable_llm_calls=False,
                ollama_dev_model="test",
                ollama_eval_model="test",
            ),
            "ollama_client": SimpleNamespace(chat_json=AsyncMock()),
            "session_log_repository": SimpleNamespace(log_event=AsyncMock()),
        },
    )
    # An unassigned candidate must not be described as an exercise in the schedule.
    state["candidate_exercises"] = [Exercise(exercise_id="unused", name="Unused candidate")]
    state["weekly_schedule"] = [
        WeekPlan(
            week_number=week,
            days=[
                DayPlan(
                    day_name="Monday",
                    focus="Conditioning",
                    recovery_hours_after_day=36,
                    exercises=[
                        ExercisePrescription(
                            exercise_id="bike",
                            exercise_name="Exercise Bike",
                            sets=3,
                            reps="10-15",
                            rest_seconds=75,
                        )
                    ],
                )
            ],
        )
        for week in (1, 2)
    ]
    state["progression_targets"] = [
        ProgressionTarget(week_number=week, volume_multiplier=1, intensity_delta_pct=0)
        for week in (1, 2)
    ]
    return state


async def test_json_matching_prompt_is_used_without_fallback() -> None:
    state = make_state()

    async def follow_prompt(**kwargs: object) -> dict:
        prompt = str(kwargs["system_prompt"])
        output = json.loads(prompt.split("Output schema:\n", 1)[1])
        for key, value in output["explanations"][0].items():
            output["explanations"][0][key] = (
                ["LLM factor"] if isinstance(value, list) else "LLM text"
            )
        return output

    state["runtime"]["ollama_client"].chat_json.side_effect = follow_prompt

    await explainability.run(state)

    assert len(state["explanations"]) == 1
    explanation = state["explanations"][0]
    assert explanation.rationale == "LLM text"
    assert explanation.title == "LLM text"
    assert explanation.supporting_factors == ["LLM factor"]
    assert not state["errors"]
    events = state["runtime"]["session_log_repository"].log_event.call_args_list
    assert not any(call.kwargs["event"] == "llm_failure" for call in events)
    payload = state["runtime"]["ollama_client"].chat_json.call_args.kwargs["user_payload"]
    assert payload["requested_weeks"] == 2
    assert payload["scheduled_exercise_names"] == ["Exercise Bike"]


async def test_fallback_uses_actual_goal_duration_and_scheduled_exercises() -> None:
    state = make_state()
    state["runtime"]["settings"].disable_llm_calls = True

    await explainability.run(state)

    items = {item.decision_id: item for item in state["explanations"]}
    text = " ".join(item.rationale for item in state["explanations"])
    assert "endurance" in items["goal_alignment"].rationale
    assert "Exercise Bike" in items["exercise_selection"].rationale
    assert "2 weeks" in items["progression_strategy"].rationale
    assert "2 weekly progression targets" in items["progression_strategy"].rationale
    assert "Unused candidate" not in text
    assert "muscle gain" not in text
    assert "four weeks" not in text
    assert "fits your available time" not in text
    assert items["safety_screening"].rationale == (
        "No automated safety assessment is available for your plan."
    )


async def test_retrieved_guidance_does_not_claim_restrictions_were_avoided() -> None:
    state = make_state()
    state["runtime"]["settings"].disable_llm_calls = True
    state["safety_assessment"] = SafetyAssessment()
    state["resolved_constraints"] = [
        MedicalConstraint(
            condition_id="shoulder",
            canonical_name="Shoulder concern",
            condition_type="injury",
            movement_restrictions=["overhead loading"],
            safe_alternatives=["supported rowing"],
        )
    ]

    await explainability.run(state)

    items = {item.decision_id: item for item in state["explanations"]}
    guidance = items["constraint_shoulder"].rationale
    assert "overhead loading" in guidance
    assert "supported rowing" in guidance
    assert "avoided" not in guidance
    assert "plan favors" not in guidance
    assert "recorded 0 issues" in items["safety_screening"].rationale
