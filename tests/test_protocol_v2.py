"""Protocol 2.0: knowledge base 2.0, catalog constraint mapping, doctor-first, stop criteria and
warm-up/cool-down blocks. A fake model only; no network."""

import hashlib
import json

import pytest

from experiments import metrics
from experiments.data import CATALOG, _profile, request_for, runtime
from experiments.freetext import FREETEXT_PROFILES, GOLD_SHA256
from scripts.seed_medical_constraints import (
    KNOWLEDGE_BASES,
    MEDICAL_CONSTRAINTS,
    MEDICAL_CONSTRAINTS_V2,
)
from workout_agent.agents import constraint_receiver, prompts
from workout_agent.agents.common import normalize_free_text
from workout_agent.agents.planning_rules import (
    COOL_DOWN_BLOCK,
    TIMING_ASSUMPTIONS,
    WARM_UP_BLOCK,
    estimate_day_minutes,
)
from workout_agent.agents.risk_assessment import constraint_review_issues
from workout_agent.core.state import build_initial_state
from workout_agent.models.domain import (
    DayPlan,
    ExercisePrescription,
    MedicalConstraint,
    WorkoutPlan,
)
from workout_agent.services.planner_service import WorkoutPlannerService
from workout_agent.services.workout_graph import build_workout_graph

V1_KB_SHA256 = "08261467344e6dbf8df985be0895d104b451f4133e8c4a2dff2270c27b6b2e39"
NEW_IDS = {
    "type2_diabetes_reduced_foot_sensation",
    "knee_osteoarthritis",
    "acl_reconstruction",
    "lumbar_disc_herniation",
}
DOCTOR_FIRST_IDS = {
    "hamstring_strain",
    "postpartum_early_phase",
    "type2_diabetes_reduced_foot_sensation",
    "acl_reconstruction",
}
F01_TEXT = "my kneecap aches when I walk down stairs"
CLEARANCE = "get medical clearance first"


class FakeModel:
    """Answers every call with one fixed answer (or raises it) and records the payloads."""

    def __init__(self, answer=None):
        self.answer = answer
        self.stage = None
        self.sent = []

    async def chat_json(self, *, model, system_prompt, user_payload, temperature=0.2):
        self.sent.append((system_prompt, user_payload))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def state_for(texts, client, **options):
    request = request_for(_profile("T01", "test", injuries=texts, weeks=1), "t01", 1)
    return build_initial_state(request, runtime(client, model="m", **options))


def resolved_ids(state):
    return [constraint.condition_id for constraint in state["resolved_constraints"]]


# --- knowledge base ----------------------------------------------------------------------


def test_every_v2_forbidden_keyword_matches_a_catalog_exercise():
    names = [normalize_free_text(row["name"]) for row in CATALOG]
    dead = [
        (record["condition_id"], keyword)
        for record in MEDICAL_CONSTRAINTS_V2
        for keyword in record["contraindicated_exercise_keywords"]
        if not any(normalize_free_text(keyword) in name for name in names)
    ]
    assert dead == []


def test_the_1_2_knowledge_base_is_frozen():
    assert KNOWLEDGE_BASES["1.2"] is MEDICAL_CONSTRAINTS
    digest = hashlib.sha256(json.dumps(MEDICAL_CONSTRAINTS, sort_keys=True).encode()).hexdigest()
    assert digest == V1_KB_SHA256
    assert len(MEDICAL_CONSTRAINTS) == 14
    assert not any("doctor_first" in row or "stop_criteria" in row for row in MEDICAL_CONSTRAINTS)


def test_v2_records_are_complete_and_cite_named_guidelines():
    ids = [record["condition_id"] for record in MEDICAL_CONSTRAINTS_V2]
    assert len(ids) == len(set(ids)) == 18
    assert set(ids) == {row["condition_id"] for row in MEDICAL_CONSTRAINTS} | NEW_IDS
    assert {r["condition_id"] for r in MEDICAL_CONSTRAINTS_V2 if r.get("doctor_first")} == (
        DOCTOR_FIRST_IDS
    )
    for record in MEDICAL_CONSTRAINTS_V2:
        MedicalConstraint.model_validate(record)
        assert record["stop_criteria"], record["condition_id"]
        assert all(rule.endswith(".") and len(rule) < 140 for rule in record["stop_criteria"])
    for record in MEDICAL_CONSTRAINTS_V2:
        if record["condition_id"] in NEW_IDS:
            for source in record["sources"]:
                assert source["title"] and source["issuing_body"] and source["year"]
    new_sources = [
        source
        for record in MEDICAL_CONSTRAINTS_V2
        if record["condition_id"] in NEW_IDS
        for source in record["sources"]
        if source not in [s for row in MEDICAL_CONSTRAINTS for s in row["sources"]]
    ]
    # No invented links: new sources carry no URL until the author verifies one.
    assert new_sources and all(source["url"] is None for source in new_sources)


def test_v2_names_and_aliases_belong_to_one_record_each():
    seen = {}
    for record in MEDICAL_CONSTRAINTS_V2:
        for term in [record["condition_id"], record["canonical_name"], *record["aliases"]]:
            key = normalize_free_text(term)
            assert seen.setdefault(key, record["condition_id"]) == record["condition_id"], term


def test_freetext_profiles_stay_frozen_and_free_text_under_v2():
    assert GOLD_SHA256 == "3cfc4b067f3309421463e9ad50c8379cd2f61b3635f7ce10a9c5960066583b3d"
    names = {
        normalize_free_text(term)
        for record in MEDICAL_CONSTRAINTS_V2
        for term in [record["condition_id"], record["canonical_name"], *record["aliases"]]
    }
    texts = [
        text
        for profile in FREETEXT_PROFILES
        for values in profile["request"]["constraints"].values()
        for text in values
    ]
    assert len(texts) == 12
    assert not [text for text in texts if normalize_free_text(text) in names]


# --- catalog mapping ---------------------------------------------------------------------


async def test_catalog_mapping_accepts_existing_ids_and_rejects_invented_ones():
    client = FakeModel(
        {"mappings": [{"index": 0, "record_ids": ["anterior_knee_pain_cluster", "made_up_knee"]}]}
    )
    state = await constraint_receiver.run(state_for([F01_TEXT], client, protocol="2.0"))

    assert resolved_ids(state) == ["anterior_knee_pain_cluster"]
    assert state["plan_context"]["rejected_constraint_ids"] == ["made_up_knee"]
    assert state["plan_context"]["unresolved_constraints"] == []
    assert "lunge" in state["constraints"].contraindications
    assert constraint_review_issues(state) == []
    ((system, payload),) = client.sent
    assert system == prompts.CONSTRAINT_CATALOG_PROMPT
    assert payload["limitations"] == [{"index": 0, "text": F01_TEXT}]
    assert [entry["id"] for entry in payload["knowledge_base"]] == [
        record["condition_id"] for record in MEDICAL_CONSTRAINTS_V2
    ]
    for entry in payload["knowledge_base"]:
        assert set(entry) == {"id", "canonical_name", "aliases", "description"}
        assert entry["description"].startswith("Affects ") and "\n" not in entry["description"]


@pytest.mark.parametrize(
    "mappings",
    [
        [{"index": 0, "record_ids": ["made_up_knee"]}],
        [{"index": 3, "record_ids": ["anterior_knee_pain_cluster"]}],
        [{"index": 0, "record_ids": []}],
    ],
    ids=["invented_id", "index_out_of_range", "no_record"],
)
async def test_catalog_mapping_without_a_valid_id_keeps_the_text_for_review(mappings):
    state = await constraint_receiver.run(
        state_for([F01_TEXT], FakeModel({"mappings": mappings}), protocol="2.0")
    )

    assert resolved_ids(state) == []
    assert state["plan_context"]["unresolved_constraints"] == [F01_TEXT]
    (issue,) = constraint_review_issues(state)
    assert issue.severity == "high" and F01_TEXT in issue.reason


@pytest.mark.parametrize(
    "options, answer",
    [
        ({"deterministic": True}, None),
        ({}, ValueError("model call failed")),
        ({}, {"mappings": "not a list"}),
    ],
    ids=["model_off", "call_failed", "invalid_answer"],
)
async def test_catalog_mapping_falls_back_to_exact_name_and_alias_match(options, answer):
    client = FakeModel(answer)
    state = await constraint_receiver.run(
        state_for(["knee pain", F01_TEXT], client, protocol="2.0", **options)
    )

    assert resolved_ids(state) == ["anterior_knee_pain_cluster"]
    assert state["plan_context"]["unresolved_constraints"] == [F01_TEXT]
    assert len(client.sent) == (0 if options else 1)


async def test_exact_match_stays_as_a_floor_when_the_model_skips_a_limitation():
    client = FakeModel({"mappings": [{"index": 1, "record_ids": ["anterior_knee_pain_cluster"]}]})
    state = await constraint_receiver.run(
        state_for(["early postpartum", F01_TEXT], client, protocol="2.0")
    )

    assert resolved_ids(state) == ["postpartum_early_phase", "anterior_knee_pain_cluster"]
    assert state["plan_context"]["unresolved_constraints"] == []


@pytest.mark.parametrize(
    "options", [{}, {"protocol": "2.0", "constraint_mapping": "exact"}], ids=["1.2", "2.0_exact"]
)
async def test_exact_mapping_sends_the_previous_normalization_prompt(options):
    client = FakeModel({"lookup_terms": []})
    state = await constraint_receiver.run(state_for([F01_TEXT], client, **options))

    assert [system for system, _ in client.sent] == [prompts.CONSTRAINT_RECEIVER_PROMPT]
    assert "rejected_constraint_ids" not in state["plan_context"]
    assert state["plan_context"]["unresolved_constraints"] == [F01_TEXT]


# --- doctor-first, stop criteria, warm-up/cool-down ----------------------------------------


async def generate(texts, *, protocol="1.2", days=3, minutes=45, weeks=4):
    profile = _profile("T02", "test", injuries=texts, days=days, minutes=minutes, weeks=weeks)
    dependencies = runtime(FakeModel(), model="m", deterministic=True, protocol=protocol)
    service = WorkoutPlannerService(graph=build_workout_graph(), runtime_dependencies=dependencies)
    response = await service.generate_plan(request_for(profile, "t02"))
    assert response.plan is not None, response.errors
    return response.plan


async def test_doctor_first_record_makes_the_plan_need_review_with_a_clearance_note():
    plan = await generate(["early postpartum"], protocol="2.0")

    assert plan.status == "needs_review"
    clearance = [
        issue for issue in plan.safety_assessment.issues if CLEARANCE in issue.reason.lower()
    ]
    assert [issue.condition_id for issue in clearance] == ["postpartum_early_phase"]
    assert clearance[0].severity == "high"
    assert clearance[0].recommendation.startswith("Get medical clearance first")
    (stop,) = (item for item in plan.explanations if item.decision_id == "stop_criteria")
    record = next(
        r for r in MEDICAL_CONSTRAINTS_V2 if r["condition_id"] == "postpartum_early_phase"
    )
    assert stop.supporting_factors == [
        f"{record['canonical_name']}: {rule}" for rule in record["stop_criteria"]
    ]


async def test_record_without_doctor_first_gets_no_clearance_issue():
    plan = await generate(["knee pain"], protocol="2.0")

    assert not [i for i in plan.safety_assessment.issues if CLEARANCE in i.reason.lower()]
    assert any(item.decision_id == "stop_criteria" for item in plan.explanations)


async def test_protocol_1_2_plan_has_no_v2_output():
    plan = await generate(["early postpartum"])

    assert not [i for i in plan.safety_assessment.issues if CLEARANCE in i.reason.lower()]
    assert not any(item.decision_id == "stop_criteria" for item in plan.explanations)
    days = [day for week in plan.weekly_schedule for day in week.days]
    assert all(day.warm_up is None and day.cool_down is None for day in days)
    dumped = json.dumps(plan.model_dump(mode="json"))
    assert "warm_up" not in dumped and "cool_down" not in dumped
    assert all(day.duration_estimate_note.startswith(TIMING_ASSUMPTIONS) for day in days)


@pytest.mark.parametrize(
    "days, minutes", [(5, 20), (3, 45), (4, 60)], ids=["5x20min", "3x45min", "4x60min"]
)
async def test_warm_up_and_cool_down_blocks_are_counted_in_the_budget(days, minutes):
    plan = await generate([], protocol="2.0", days=days, minutes=minutes)
    request = request_for(_profile("T02", "test", days=days, minutes=minutes), "t02")

    all_days = [day for week in plan.weekly_schedule for day in week.days]
    assert len(plan.weekly_schedule) == 4
    for day in all_days:
        assert (day.warm_up.minutes_min, day.warm_up.minutes_max) == (5, 7)
        assert (day.cool_down.minutes_min, day.cool_down.minutes_max) == (3, 5)
        assert day.estimated_duration_minutes == estimate_day_minutes(day) <= minutes
        assert abs(metrics.estimate_minutes(day) - day.estimated_duration_minutes) <= 0.011
        assert "7 min warm-up + 5 min cool-down" in day.duration_estimate_note
    assert metrics.evaluate_plan(plan.model_dump(mode="json"), request)["duration_within_budget"]
    dumped = plan.model_dump(mode="json")["weekly_schedule"][0]["days"][0]
    assert dumped["warm_up"]["minutes_max"] == 7 and dumped["cool_down"]["minutes_max"] == 5


def test_blocks_count_their_upper_bounds_and_the_default_stays_8_minutes():
    exercise = ExercisePrescription(
        exercise_id="plank", exercise_name="Plank", sets=1, reps="60 s", rest_seconds=60
    )
    plain = DayPlan(
        day_name="Monday", focus="Core", recovery_hours_after_day=48, exercises=[exercise]
    )
    blocks = plain.model_copy(update={"warm_up": WARM_UP_BLOCK, "cool_down": COOL_DOWN_BLOCK})

    assert estimate_day_minutes(plain) == 9.0  # 5 + 3 + 1 min work
    assert estimate_day_minutes(blocks) == 13.0  # 7 + 5 + 1 min work
    assert "5 min warm-up + 3 min cool-down" in TIMING_ASSUMPTIONS


def test_v2_fields_stay_out_of_the_schema_and_1_2_dumps():
    schema = json.dumps(WorkoutPlan.model_json_schema())
    for name in ["warm_up", "cool_down", "SessionBlock", "doctor_first", "stop_criteria"]:
        assert name not in schema
    dumped = MedicalConstraint.model_validate(MEDICAL_CONSTRAINTS[0]).model_dump(mode="python")
    assert "doctor_first" not in dumped and "stop_criteria" not in dumped
