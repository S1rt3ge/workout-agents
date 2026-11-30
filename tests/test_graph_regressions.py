"""Run the actual LangGraph with in-memory repositories and no external services."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from scripts.seed_exercises import EXERCISES
from workout_agent.agents import risk_assessment
from workout_agent.agents.risk_assessment import RiskAssessmentOutput
from workout_agent.models.api import GeneratePlanRequest
from workout_agent.models.domain import ConstraintProfile, Exercise, SafetyIssue, UserProfile
from workout_agent.services.planner_service import WorkoutPlannerService
from workout_agent.services.workout_graph import build_workout_graph


class Catalog:
    def __init__(self, records):
        self.records = [
            Exercise.model_validate(
                {
                    **record,
                    "exercise_id": record.get("exercise_id", f"catalog-{index}"),
                    "primary_muscles": record.get("muscle_groups", []),
                }
            )
            for index, record in enumerate(records)
        ]

    async def list_exercises(self, *, filters=None, limit=40):
        records = self.records
        if filters and "equipment" in filters:
            available = set(filters["equipment"]["$in"])
            records = [row for row in records if available.intersection(row.equipment)]
        return records[:limit]


def runtime(records):
    logged = []

    async def log_event(**event):
        logged.append({**event, "timestamp": datetime.now(UTC)})

    return {
        "settings": SimpleNamespace(
            max_risk_retries=2,
            disable_llm_calls=True,
            ollama_dev_model="test-model",
            ollama_eval_model="test-model",
            use_vector_search=False,
        ),
        "ollama_client": SimpleNamespace(chat_json=AsyncMock()),
        "exercise_repository": Catalog(records),
        "medical_constraint_repository": SimpleNamespace(
            find_by_aliases_or_names=AsyncMock(return_value=[])
        ),
        "workout_plan_repository": SimpleNamespace(save_plan=AsyncMock()),
        "user_repository": SimpleNamespace(upsert_user_profile=AsyncMock()),
        "session_log_repository": SimpleNamespace(log_event=log_event, events=logged),
    }


def request(days=3, constraints=None):
    return GeneratePlanRequest(
        user_profile=UserProfile(
            user_id="graph-test-user",
            goals=["general fitness"],
            metrics={"age": 30, "height_cm": 175, "weight_kg": 75},
            availability={"days_per_week": days, "minutes_per_session": 45},
            equipment=sorted({item for row in EXERCISES for item in row["equipment"]}),
        ),
        constraints=constraints or ConstraintProfile(),
        weeks=4,
    )


def planner(dependencies):
    return WorkoutPlannerService(graph=build_workout_graph(), runtime_dependencies=dependencies)


@pytest.mark.parametrize("days", range(1, 8))
async def test_full_graph_creates_persisted_nonempty_schedule_for_supported_days(days):
    dependencies = runtime(EXERCISES)
    result = await planner(dependencies).generate_plan(request(days))

    assert result.plan is not None, result.errors
    assert result.errors == []
    assert len(result.plan.weekly_schedule) == 4
    for week in result.plan.weekly_schedule:
        assert len(week.days) == days
        assert len({day.day_name for day in week.days}) == days
        assert all(day.exercises for day in week.days)
    dependencies["workout_plan_repository"].save_plan.assert_awaited_once()
    dependencies["ollama_client"].chat_json.assert_not_awaited()


async def test_full_graph_cannot_approve_unknown_constraint():
    dependencies = runtime(EXERCISES)
    result = await planner(dependencies).generate_plan(
        request(constraints=ConstraintProfile(chronic_conditions=["unknown test condition"]))
    )
    assert result.plan is not None, result.errors
    assert result.plan.status == "needs_review"
    assert any(
        "unknown test condition" in issue.reason for issue in result.plan.safety_assessment.issues
    )


async def test_full_graph_recovers_after_blocking_actual_catalog_id(monkeypatch):
    dependencies = runtime(EXERCISES)
    first_name = None
    first_id = None
    calls = 0

    async def assess(state, **kwargs):
        nonlocal calls, first_name, first_id
        calls += 1
        if calls == 1:
            prescription = state["weekly_schedule"][0].days[0].exercises[0]
            first_name = prescription.exercise_name
            first_id = prescription.exercise_id
            return RiskAssessmentOutput(
                issues=[
                    SafetyIssue(
                        exercise_name=first_name,
                        reason="Synthetic critical finding",
                        severity="critical",
                    )
                ]
            )
        return RiskAssessmentOutput()

    monkeypatch.setattr(risk_assessment, "call_structured_llm", assess)
    result = await planner(dependencies).generate_plan(request())
    assert result.plan is not None, result.errors
    assert calls == 2
    assert result.plan.metadata["risk_retry_count"] == 1
    assert all(
        item.exercise_id != first_id and item.exercise_name != first_name
        for week in result.plan.weekly_schedule
        for day in week.days
        for item in day.exercises
    )
    dependencies["workout_plan_repository"].save_plan.assert_awaited_once()


async def test_full_graph_does_not_export_stale_plan_when_retry_exhausts_candidates(monkeypatch):
    dependencies = runtime(
        [
            {
                "exercise_id": "catalog-only",
                "name": "Bodyweight Squat",
                "equipment": ["bodyweight"],
                "category": "strength",
                "muscle_groups": ["quadriceps"],
            }
        ]
    )
    monkeypatch.setattr(
        risk_assessment,
        "call_structured_llm",
        AsyncMock(
            return_value=RiskAssessmentOutput(
                issues=[
                    SafetyIssue(
                        exercise_name="Bodyweight Squat",
                        reason="Synthetic critical finding",
                        severity="critical",
                    )
                ]
            )
        ),
    )
    result = await planner(dependencies).generate_plan(request(days=1))
    assert result.plan is None
    assert result.status == "failed"
    dependencies["workout_plan_repository"].save_plan.assert_not_awaited()
    assert any(
        event["event"] == "critical_issues_detected"
        for event in dependencies["session_log_repository"].events
    )
    assert dependencies["session_log_repository"].events[-1]["event"] == "failed"


async def test_full_graph_reports_persistence_failure():
    dependencies = runtime(EXERCISES)
    dependencies["workout_plan_repository"].save_plan.side_effect = OSError("database unavailable")
    result = await planner(dependencies).generate_plan(request())
    assert result.plan is None
    assert result.status == "failed"
    assert any(error.agent == "plan_export" for error in result.errors)
    dependencies["workout_plan_repository"].save_plan.assert_awaited_once()
    assert dependencies["session_log_repository"].events[-1]["event"] == "failed"


def _only_risk_review_uses_model(monkeypatch, dependencies, risk_reply):
    """Other stages skip the model silently; the real risk_assessment call reaches the client."""
    from workout_agent.agents import (
        constraint_receiver,
        exercise_selector,
        explainability,
        information_receiver,
        progress_planner,
        schedule_maker,
    )

    async def skipped(*args, **kwargs):
        return None

    for module in (
        constraint_receiver,
        exercise_selector,
        explainability,
        information_receiver,
        progress_planner,
        schedule_maker,
    ):
        monkeypatch.setattr(module, "call_structured_llm", skipped)
    dependencies["settings"].disable_llm_calls = False
    dependencies["ollama_client"].chat_json = AsyncMock(side_effect=risk_reply)


async def test_full_graph_cannot_approve_after_failed_risk_review(monkeypatch):
    dependencies = runtime(EXERCISES)
    _only_risk_review_uses_model(monkeypatch, dependencies, TimeoutError("risk review timed out"))
    result = await planner(dependencies).generate_plan(request())
    assert result.plan is not None, result.errors
    assert dependencies["ollama_client"].chat_json.await_count >= 1
    assert result.plan.status == "needs_review"
    assert any(
        issue.reason == "Automated risk review did not complete." and issue.severity == "high"
        for issue in result.plan.safety_assessment.issues
    )


async def test_full_graph_cannot_approve_after_unusable_risk_review(monkeypatch):
    dependencies = runtime(EXERCISES)
    _only_risk_review_uses_model(
        monkeypatch, dependencies, lambda **kwargs: {"issues": "not a list of issues"}
    )
    result = await planner(dependencies).generate_plan(request())
    assert result.plan is not None, result.errors
    assert result.plan.status == "needs_review"


async def test_full_graph_approves_after_completed_clean_risk_review(monkeypatch):
    # Control for the two tests above: the same setup with a usable review still approves.
    dependencies = runtime(EXERCISES)
    _only_risk_review_uses_model(monkeypatch, dependencies, lambda **kwargs: {"issues": []})
    result = await planner(dependencies).generate_plan(request())
    assert result.plan is not None, result.errors
    assert result.plan.status == "approved", result.plan.safety_assessment.issues


async def test_model_off_flags_unrecognized_free_text_restriction():
    dependencies = runtime(EXERCISES)
    result = await planner(dependencies).generate_plan(
        request(constraints=ConstraintProfile(restrictions=["I can't get down to the floor"]))
    )
    assert result.plan is not None, result.errors
    assert result.plan.status == "needs_review"
