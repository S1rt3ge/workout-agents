"""Regression checks for export, review warnings, and terminal API events."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from workout_agent.agents import constraint_receiver, plan_export, risk_assessment
from workout_agent.api.routes import generate_plan, stream_session_events
from workout_agent.core.state import build_initial_state
from workout_agent.models.api import GeneratePlanRequest
from workout_agent.models.domain import (
    ConstraintProfile,
    DayPlan,
    ExercisePrescription,
    SafetyAssessment,
    TrainingAvailability,
    UserMetrics,
    UserProfile,
    WeekPlan,
)
from workout_agent.services.planner_service import WorkoutPlannerService


@pytest.fixture
def state():
    request = GeneratePlanRequest(
        user_profile=UserProfile(
            user_id="regression-user",
            goals=["general fitness"],
            metrics=UserMetrics(age=30, height_cm=175, weight_kg=75),
            availability=TrainingAvailability(days_per_week=1, minutes_per_session=45),
        ),
        constraints=ConstraintProfile(),
        weeks=1,
    )
    runtime = {
        "settings": SimpleNamespace(
            max_risk_retries=2,
            disable_llm_calls=True,
            ollama_dev_model="test-model",
            ollama_eval_model="test-model",
            use_vector_search=False,
        ),
        "ollama_client": SimpleNamespace(chat_json=AsyncMock()),
        "exercise_repository": SimpleNamespace(list_exercises=AsyncMock(return_value=[])),
        "medical_constraint_repository": SimpleNamespace(
            find_by_aliases_or_names=AsyncMock(return_value=[])
        ),
        "workout_plan_repository": SimpleNamespace(save_plan=AsyncMock()),
        "user_repository": SimpleNamespace(upsert_user_profile=AsyncMock()),
        "session_log_repository": SimpleNamespace(log_event=AsyncMock()),
    }
    result = build_initial_state(request, runtime)
    result["weekly_schedule"] = [
        WeekPlan(
            week_number=1,
            days=[
                DayPlan(
                    day_name="Monday",
                    focus="Full Body",
                    recovery_hours_after_day=48,
                    exercises=[
                        ExercisePrescription(
                            exercise_id="catalog-entry-42",
                            exercise_name="Test Exercise",
                            sets=3,
                            reps="10",
                            rest_seconds=60,
                        )
                    ],
                )
            ],
        )
    ]
    result["safety_assessment"] = SafetyAssessment()
    return result


def events(state):
    return [
        call.kwargs for call in state["runtime"]["session_log_repository"].log_event.call_args_list
    ]


async def test_export_returns_only_a_persisted_plan(state):
    await plan_export.run(state)
    saved = state["runtime"]["workout_plan_repository"].save_plan.call_args.args[0]
    assert state["final_plan"] is saved
    assert saved.status == "approved"
    assert events(state)[-1]["event"] == "completed"


async def test_save_failure_clears_previous_plan_and_emits_failure(state):
    await plan_export.run(state)
    state["runtime"]["session_log_repository"].log_event.reset_mock()
    state["runtime"]["workout_plan_repository"].save_plan.side_effect = OSError(
        "database unavailable"
    )

    await plan_export.run(state)

    assert state["final_plan"] is None
    assert state["errors"][-1].message == "Failed to persist final workout plan"
    assert events(state)[-1]["event"] == "failed"
    assert not any(event["event"] == "completed" for event in events(state))


@pytest.mark.parametrize("empty_part", ["schedule", "week", "day"])
async def test_export_rejects_empty_training_content(state, empty_part):
    if empty_part == "schedule":
        state["weekly_schedule"] = []
    elif empty_part == "week":
        state["weekly_schedule"][0].days = []
    else:
        state["weekly_schedule"][0].days[0].exercises = []

    await plan_export.run(state)

    assert state["final_plan"] is None
    state["runtime"]["workout_plan_repository"].save_plan.assert_not_awaited()
    assert events(state)[-1]["event"] == "failed"


async def test_unknown_constraint_is_visible_and_cannot_be_approved_without_llm(state):
    state["constraints"] = ConstraintProfile(chronic_conditions=["unknown condition"])
    await constraint_receiver.run(state)
    await risk_assessment.run(state)
    await plan_export.run(state)

    plan = state["final_plan"]
    assert plan.status == "needs_review"
    issues = [
        issue for issue in plan.safety_assessment.issues if "unknown condition" in issue.reason
    ]
    assert len(issues) == 1
    assert issues[0].severity == "high"
    state["runtime"]["ollama_client"].chat_json.assert_not_awaited()


async def test_export_preserves_review_warning_even_if_risk_stage_misses_it(state):
    state["plan_context"]["unresolved_constraints"] = ["unknown condition"]
    await plan_export.run(state)
    assert state["final_plan"].status == "needs_review"
    assert "unknown condition" in state["final_plan"].safety_assessment.issues[0].reason


async def test_missing_assessment_requires_review(state):
    state["safety_assessment"] = None
    await plan_export.run(state)
    assert state["final_plan"].status == "needs_review"
    assert "not completed" in state["final_plan"].safety_assessment.issues[0].reason


async def test_unmatched_non_ascii_input_is_not_lost_beside_known_condition(state):
    state["constraints"] = ConstraintProfile(injuries=["known condition", "боль"])
    state["runtime"]["medical_constraint_repository"].find_by_aliases_or_names.return_value = [
        {
            "condition_id": "known",
            "canonical_name": "Known condition",
            "condition_type": "injury",
        }
    ]
    await constraint_receiver.run(state)
    assert state["plan_context"]["unresolved_constraints"] == ["боль"]
    await risk_assessment.run(state)
    await plan_export.run(state)
    assert state["final_plan"].status == "needs_review"


async def test_lookup_expansions_are_not_misreported_as_unknown_user_conditions(state):
    state["constraints"] = ConstraintProfile(injuries=["shoulder pain"])
    state["runtime"]["medical_constraint_repository"].find_by_aliases_or_names.return_value = [
        {
            "condition_id": "shoulder",
            "canonical_name": "Shoulder condition",
            "condition_type": "injury",
            "aliases": ["shoulder pain"],
        }
    ]
    await constraint_receiver.run(state)
    assert len(state["constraint_lookup_terms"]) > 1
    assert state["plan_context"]["unresolved_constraints"] == []


async def test_risk_retry_blocks_real_catalog_id_instead_of_name_slug(state):
    state["runtime"]["settings"].disable_llm_calls = False
    state["runtime"]["ollama_client"].chat_json.return_value = {
        "issues": [{"exercise_name": "Test Exercise", "reason": "test", "severity": "critical"}]
    }
    await risk_assessment.run(state)
    assert state["blocked_exercise_ids"] == ["catalog-entry-42"]
    assert state["should_reselect_exercises"] is True


async def test_missing_schedule_does_not_repeat_a_stale_risk_retry(state):
    state["weekly_schedule"] = []
    state["should_reselect_exercises"] = True
    await risk_assessment.run(state)
    assert state["should_reselect_exercises"] is False


async def test_api_returns_failure_after_export_cannot_save(state):
    state["runtime"]["workout_plan_repository"].save_plan.side_effect = OSError("unavailable")
    await plan_export.run(state)
    service = WorkoutPlannerService(
        graph=SimpleNamespace(ainvoke=AsyncMock(return_value=state)),
        runtime_dependencies=state["runtime"],
    )
    request = GeneratePlanRequest(
        user_profile=state["user_profile"], constraints=ConstraintProfile()
    )
    response = await generate_plan(request, SimpleNamespace(workout_planner_service=service))
    assert response.status_code == 500
    assert b'"success":false' in response.body
    assert b'"data":null' in response.body


@pytest.mark.parametrize("agent", ["plan_export", "graph"])
async def test_failure_closes_sse_stream_without_success_event(state, agent):
    repository = SimpleNamespace(
        list_events=AsyncMock(
            return_value=[
                {
                    "request_id": state["request_id"],
                    "agent": agent,
                    "event": "failed",
                    "payload": {"message": "Plan generation failed"},
                    "timestamp": datetime.now(UTC),
                }
            ]
        )
    )
    response = await stream_session_events(
        state["request_id"], SimpleNamespace(session_log_repository=repository)
    )
    chunks = [chunk async for chunk in response.body_iterator]
    assert "event: failed" in chunks[-1]
    assert not any("event: done" in chunk for chunk in chunks)
    repository.list_events.assert_awaited_once()


async def test_graph_exception_is_logged_as_terminal_failure(state):
    service = WorkoutPlannerService(
        graph=SimpleNamespace(ainvoke=AsyncMock(side_effect=RuntimeError("test failure"))),
        runtime_dependencies=state["runtime"],
    )
    request = GeneratePlanRequest(
        user_profile=state["user_profile"], constraints=ConstraintProfile()
    )
    response = await service.generate_plan(request)
    assert response.plan is None
    assert response.status == "failed"
    assert events(state)[-1]["agent"] == "graph"
    assert events(state)[-1]["event"] == "failed"
