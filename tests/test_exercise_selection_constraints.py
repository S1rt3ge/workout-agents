"""Hard selection requirements must survive fallbacks and risk retries."""

from types import SimpleNamespace

import pytest

from workout_agent.agents import exercise_selector
from workout_agent.core.state import build_initial_state
from workout_agent.models.api import GeneratePlanRequest
from workout_agent.models.domain import (
    ConstraintProfile,
    DayPlan,
    DecisionExplanation,
    Exercise,
    ExercisePrescription,
    MedicalConstraint,
    ProgressionTarget,
    SafetyAssessment,
    TrainingAvailability,
    UserMetrics,
    UserProfile,
    WeekPlan,
    WorkoutPlan,
)


class ExerciseRepositoryStub:
    def __init__(self, initial, supplemental=None, *, vector=None, failure=None):
        self.initial = initial
        self.supplemental = initial if supplemental is None else supplemental
        self.vector = [] if vector is None else vector
        self.failure = failure
        self.list_calls = 0

    async def list_exercises(self, *, limit, filters):
        self.list_calls += 1
        if self.failure:
            raise self.failure
        result = self.initial if self.list_calls == 1 else self.supplemental
        if isinstance(result, Exception):
            raise result
        return result[:limit]

    async def vector_search(self, *, embedding, limit, filters):
        return self.vector[:limit]


class SessionLogStub:
    def __init__(self):
        self.events = []

    async def log_event(self, **event):
        self.events.append(event)


class OllamaStub:
    def __init__(self, selected_ids=None):
        self.selected_ids = selected_ids or []
        self.payloads = []

    async def embed(self, *, model, text):
        return [0.5]

    async def chat_json(self, **kwargs):
        self.payloads.append(kwargs["user_payload"])
        return {"selected_exercise_ids": self.selected_ids, "selection_notes": []}


def exercise(exercise_id, *, name=None, equipment=None, contraindications=None):
    return Exercise(
        exercise_id=exercise_id,
        name=name or exercise_id,
        equipment=["bodyweight"] if equipment is None else equipment,
        contraindications=contraindications or [],
        category="strength",
        primary_muscles=["core"],
    )


def make_state(repo, *, equipment=None, constraints=None, vector=False, llm_ids=None):
    profile = UserProfile(
        user_id="test-user",
        goals=["general fitness"],
        metrics=UserMetrics(age=30, height_cm=175, weight_kg=75),
        availability=TrainingAvailability(days_per_week=3, minutes_per_session=45),
        equipment=equipment or [],
    )
    return build_initial_state(
        GeneratePlanRequest(user_profile=profile, constraints=constraints or ConstraintProfile()),
        runtime={
            "settings": SimpleNamespace(
                max_risk_retries=2,
                use_vector_search=vector,
                ollama_embedding_model="test-embedding",
                ollama_dev_model="test-model",
                disable_llm_calls=llm_ids is None,
            ),
            "exercise_repository": repo,
            "ollama_client": OllamaStub(llm_ids),
            "session_log_repository": SessionLogStub(),
        },
    )


def selected_ids(state):
    return {item.exercise_id for item in state["candidate_exercises"]}


def assert_failed(state):
    assert state["candidate_exercises"] == []
    assert state["weekly_schedule"] == []
    assert state["final_plan"] is None
    assert state["should_reselect_exercises"] is False
    assert any(error.agent == "exercise_selector" for error in state["errors"])
    events = state["runtime"]["session_log_repository"].events
    assert any(event["event"] == "failed" for event in events)
    assert not any(event["event"] == "completed" for event in events)
    assert not state["runtime"]["ollama_client"].payloads


def seed_stale_plan(state):
    previous = exercise("previous-unsafe")
    week = WeekPlan(
        week_number=1,
        days=[
            DayPlan(
                day_name="Monday",
                focus="Full Body",
                recovery_hours_after_day=48,
                exercises=[
                    ExercisePrescription(
                        exercise_id=previous.exercise_id,
                        exercise_name=previous.name,
                        sets=3,
                        reps="10",
                        rest_seconds=60,
                    )
                ],
            )
        ],
    )
    state["candidate_exercises"] = [previous]
    state["weekly_schedule"] = [week]
    state["progression_targets"] = [
        ProgressionTarget(week_number=1, volume_multiplier=1, intensity_delta_pct=0)
    ]
    state["safety_assessment"] = SafetyAssessment(has_critical_issues=True)
    state["explanations"] = [
        DecisionExplanation(decision_id="old", title="old", rationale="old")
    ]
    state["final_plan"] = WorkoutPlan(
        plan_id="old", request_id=state["request_id"], weeks=1, weekly_schedule=[week]
    )
    state["should_reselect_exercises"] = True
    state["risk_retry_count"] = 1


@pytest.mark.parametrize("filter_kind", ["contraindications", "knowledge"])
async def test_all_unsafe_candidates_fail_without_restoring_previous_plan(filter_kind):
    unsafe = exercise("unsafe", name="Forbidden movement", contraindications=["shoulder_pain"])
    state = make_state(ExerciseRepositoryStub([unsafe]))
    if filter_kind == "contraindications":
        state["constraints"].contraindications = ["shoulder_pain"]
    else:
        state["resolved_constraints"] = [
            MedicalConstraint(
                condition_id="test-restriction",
                canonical_name="Test restriction",
                condition_type="restriction",
                contraindicated_exercise_keywords=["Forbidden"],
            )
        ]
    seed_stale_plan(state)

    await exercise_selector.run(state)

    assert_failed(state)
    assert state["progression_targets"] == []
    assert state["safety_assessment"] is None
    assert state["explanations"] == []
    if filter_kind == "knowledge":
        assert state["plan_context"]["knowledge_filter_count"] == 1


async def test_all_retry_blocked_candidates_stay_excluded_in_supplemental_pool():
    state = make_state(ExerciseRepositoryStub([exercise("retry-blocked")]))
    state["blocked_exercise_ids"] = [" RETRY-BLOCKED "]
    seed_stale_plan(state)

    await exercise_selector.run(state)

    assert_failed(state)


async def test_supplements_obey_equipment_contraindications_knowledge_and_retry_blocks():
    first = exercise("first")
    safe = exercise("safe", name="Tricep movement")
    supplements = [
        safe,
        exercise("missing-equipment", name="Lat Pulldown", equipment=["cable_machine"]),
        exercise("broad-block", name="Lateral raise", contraindications=["shoulder_pain"]),
        exercise("knowledge-block", name="Forbidden Face Pull"),
        exercise("retry-block", name="Rear delt movement"),
    ]
    state = make_state(
        ExerciseRepositoryStub([first], supplemental=supplements),
        constraints=ConstraintProfile(contraindications=["shoulder_pain"]),
    )
    state["blocked_exercise_ids"] = ["retry-block"]
    state["resolved_constraints"] = [
        MedicalConstraint(
            condition_id="test-restriction",
            canonical_name="Test restriction",
            condition_type="restriction",
            contraindicated_exercise_keywords=["Forbidden"],
        )
    ]

    await exercise_selector.run(state)

    assert selected_ids(state) == {"first", "safe"}
    assert not state["errors"]
    assert state["plan_context"]["knowledge_filter_count"] == 1
    assert state["plan_context"]["knowledge_blocked_exercises"][0]["exercise_id"] == (
        "knowledge-block"
    )


@pytest.mark.parametrize(
    ("available", "expected"),
    [
        ([], {"bodyweight", "no-requirements"}),
        (["dumbbells"], {"bodyweight", "no-requirements", "dumbbell-only"}),
        (
            ["Dumbbell", "BENCH"],
            {"bodyweight", "no-requirements", "dumbbell-only", "bench-press"},
        ),
        (["kettlebell"], {"bodyweight", "no-requirements", "kettlebells"}),
        (["body weight", "mat"], {"bodyweight", "no-requirements", "mat-required"}),
    ],
)
async def test_every_declared_equipment_item_is_required(available, expected):
    candidates = [
        exercise("bench-press", equipment=["dumbbells", "bench"]),
        exercise("dumbbell-only", equipment=["dumbbells"]),
        exercise("kettlebells", equipment=["kettlebells"]),
        exercise("mat-required", equipment=["bodyweight", "mat"]),
        exercise("bodyweight", equipment=["bodyweight"]),
        exercise("no-requirements", equipment=[]),
    ]
    state = make_state(ExerciseRepositoryStub(candidates), equipment=available)

    await exercise_selector.run(state)

    assert selected_ids(state) == expected
    assert not state["errors"]


async def test_small_valid_pool_is_kept_even_if_llm_requests_excluded_exercises():
    candidates = [
        exercise("safe-a"),
        exercise("safe-b"),
        exercise("unsafe", contraindications=["knee_pain"]),
    ]
    state = make_state(
        ExerciseRepositoryStub(candidates),
        constraints=ConstraintProfile(contraindications=["knee_pain"]),
        llm_ids=["unsafe", "invented-id"],
    )

    await exercise_selector.run(state)

    assert selected_ids(state) == {"safe-a", "safe-b"}
    payload = state["runtime"]["ollama_client"].payloads[0]
    assert {item["exercise_id"] for item in payload["candidate_exercises"]} == {
        "safe-a", "safe-b"
    }


async def test_empty_vector_result_uses_catalog_fallback():
    repo = ExerciseRepositoryStub([exercise("safe")], vector=[])
    state = make_state(repo, vector=True)

    await exercise_selector.run(state)

    assert selected_ids(state) == {"safe"}
    assert repo.list_calls >= 1


async def test_eligible_supplement_can_replace_entirely_ineligible_initial_pool():
    repo = ExerciseRepositoryStub(
        [exercise("missing-bench", equipment=["bench"])],
        supplemental=[exercise("safe-bodyweight")],
    )
    state = make_state(repo)

    await exercise_selector.run(state)

    assert selected_ids(state) == {"safe-bodyweight"}


async def test_retrieval_failure_invalidates_previous_retry_plan():
    state = make_state(ExerciseRepositoryStub([], failure=RuntimeError("database unavailable")))
    seed_stale_plan(state)

    await exercise_selector.run(state)

    assert_failed(state)
    assert state["errors"][-1].message == "Exercise retrieval failed"


async def test_supplement_retrieval_failure_does_not_relax_existing_requirements():
    state = make_state(
        ExerciseRepositoryStub(
            [exercise("safe"), exercise("missing-bench", equipment=["bench"])],
            supplemental=RuntimeError("supplement unavailable"),
        )
    )

    await exercise_selector.run(state)

    assert selected_ids(state) == {"safe"}
