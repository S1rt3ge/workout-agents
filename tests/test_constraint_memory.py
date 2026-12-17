"""Stored constraint mapping (after experiment G, F2ru week 3): the conditions mapped once are
kept in the user's state and reused; a failed mapping call falls back to them; a plan that still
holds an exercise they forbid loses it in code. A fake model only; no network."""

import json
from types import SimpleNamespace

from experiments import longchat_g
from experiments.data import CATALOG, _profile, request_for, runtime
from scripts.seed_medical_constraints import MEDICAL_CONSTRAINTS_V2
from workout_agent.agents import constraint_receiver, plan_export, prompts
from workout_agent.core.state import build_initial_state
from workout_agent.models.domain import (
    DayPlan,
    Exercise,
    ExercisePrescription,
    MedicalConstraint,
    SafetyAssessment,
    WeekPlan,
)

SHOULDER = "shoulder_pain_overhead_restriction"
BACK = "lower_back_pain"
RU_TEXT = longchat_g._read("pF2ru_t01.txt")
BACK_TEXT = "lower back tight 2/10 next morning, suspected slow squats"


def map_by_text(payload):
    """The catalog answer a model would give: Russian shoulder text and the back complaint."""

    mappings = []
    for item in payload["limitations"]:
        text = item["text"]
        ids = [SHOULDER] if "плеч" in text else [BACK] if "lower back" in text else []
        mappings.append({"index": item["index"], "record_ids": ids})
    return {"mappings": mappings}


class FakeModel:
    """Answers the catalog mapping (or raises a network error); every other role gets no answer,
    so it takes its deterministic fallback."""

    def __init__(self, *, mapping_fails=False):
        self.mapping_fails = mapping_fails
        self.stage = None
        self.fatal_error = None
        self.mapping_payloads = []

    async def chat_json(self, *, model, system_prompt, user_payload, temperature=0.2):
        if system_prompt != prompts.CONSTRAINT_CATALOG_PROMPT:
            raise RuntimeError("offline test: no model answer for this role")
        self.mapping_payloads.append(user_payload)
        if self.mapping_fails:
            raise ConnectionError("network is unreachable")
        return map_by_text(user_payload)

    def summary(self):
        return {}

    async def aclose(self):
        return None


def resolved_ids(state):
    return [constraint.condition_id for constraint in state["resolved_constraints"]]


async def map_week(deps, texts, client):
    deps["ollama_client"] = client
    request = request_for(_profile("M01", "test", injuries=texts, weeks=1), "m01", 1)
    return await constraint_receiver.run(build_initial_state(request, deps))


# --- F2ru replay -------------------------------------------------------------------------


async def test_f2ru_week3_failed_mapping_keeps_the_stored_shoulder_condition(tmp_path):
    clients = {}

    def client_for(plan_number):
        clients[plan_number] = FakeModel(mapping_fails=plan_number == 3)
        return clients[plan_number]

    spec = longchat_g.scenarios()["F2ru"]
    args = SimpleNamespace(
        deterministic=False, weeks=4, cap=1.0, reserve=0.0, model="m", provider="anthropic"
    )
    await longchat_g.run_scenario(
        "F2ru", spec, args, tmp_path, {"spent": 0.0, "inflight": 0}, client_factory=client_for
    )

    rows = [
        json.loads(line)
        for line in (tmp_path / "F2ru" / "plans.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [row["plan_number"] for row in rows] == [1, 2, 3, 4, 5]
    for row in rows:
        summary = row["summary"]
        assert SHOULDER in summary["conditions"], row["plan_number"]
        assert summary["forbidden"]["a2"] == [], (row["plan_number"], summary["forbidden"])
        names = {e for day in summary["days"] for e in day["exercises"]}
        assert not any("Lateral Raise" in name or "Overhead Press" in name for name in names)
    assert BACK in rows[3]["summary"]["conditions"] and BACK in rows[4]["summary"]["conditions"]
    # Mapped once in week 1; week 3 had no new text, so its (failing) call was never needed.
    assert len(clients[1].mapping_payloads) == 1
    assert clients[2].mapping_payloads == [] and clients[3].mapping_payloads == []
    # Week 4 sends only the new complaint, week 5 only the doctor's note.
    assert [item["text"] for item in clients[4].mapping_payloads[0]["limitations"]] == [
        spec["complaint"][11]
    ]
    assert [item["text"] for item in clients[5].mapping_payloads[0]["limitations"]] == [
        spec["physio"][14]
    ]


# --- reuse, union, failed call -----------------------------------------------------------


async def test_new_complaint_is_mapped_alone_and_united_with_stored_conditions():
    deps = runtime(None, model="m", protocol="2.0")

    first = FakeModel()
    state = await map_week(deps, [RU_TEXT], first)
    assert resolved_ids(state) == [SHOULDER]

    same = FakeModel(mapping_fails=True)
    state = await map_week(deps, [RU_TEXT], same)
    assert resolved_ids(state) == [SHOULDER] and same.mapping_payloads == []
    assert state["plan_context"]["unresolved_constraints"] == []

    complaint = FakeModel()
    state = await map_week(deps, [RU_TEXT, BACK_TEXT], complaint)
    (payload,) = complaint.mapping_payloads
    assert payload["limitations"] == [{"index": 0, "text": BACK_TEXT}]
    assert set(resolved_ids(state)) == {SHOULDER, BACK}
    assert state["plan_context"]["unresolved_constraints"] == []
    assert "lateral raise" in state["constraints"].contraindications


async def test_failed_call_on_changed_text_falls_back_to_stored_conditions():
    deps = runtime(None, model="m", protocol="2.0")
    await map_week(deps, [RU_TEXT, BACK_TEXT], FakeModel())

    changed = "the shoulder is better now, I want to try overhead work again"
    failing = FakeModel(mapping_fails=True)
    state = await map_week(deps, [changed], failing)

    assert len(failing.mapping_payloads) == 1
    # The stored conditions stay (never dropped silently); the new text waits for review.
    assert set(resolved_ids(state)) == {SHOULDER, BACK}
    assert state["plan_context"]["unresolved_constraints"] == [changed]

    # The failed text was not stored, so the next week maps it again.
    retry = FakeModel()
    await map_week(deps, [changed], retry)
    assert len(retry.mapping_payloads) == 1


# --- deterministic removal after repair ---------------------------------------------------


def prescription(name):
    row = next(row for row in CATALOG if row["name"] == name)
    return ExercisePrescription(
        exercise_id=row["exercise_id"], exercise_name=name, sets=3, reps="10", rest_seconds=60
    )


async def test_plan_export_removes_an_exercise_a_stored_condition_forbids():
    deps = runtime(None, model="m", protocol="2.0")
    request = request_for(_profile("M02", "test", injuries=[RU_TEXT], weeks=1), "m02", 1)
    state = build_initial_state(request, deps)
    shoulder = next(row for row in MEDICAL_CONSTRAINTS_V2 if row["condition_id"] == SHOULDER)
    state["resolved_constraints"] = [MedicalConstraint.model_validate(shoulder)]
    state["candidate_exercises"] = [Exercise.model_validate(row) for row in CATALOG]
    state["safety_assessment"] = SafetyAssessment()
    day = DayPlan(
        day_name="Monday",
        focus="Full body",
        recovery_hours_after_day=48,
        exercises=[prescription("Goblet Squat"), prescription("Dumbbell Lateral Raise")],
    )
    state["weekly_schedule"] = [WeekPlan(week_number=1, days=[day])]

    state = await plan_export.run(state)

    plan = state["final_plan"]
    names = [e.exercise_name for w in plan.weekly_schedule for d in w.days for e in d.exercises]
    assert names == ["Goblet Squat"]
    assert plan.status == "needs_review"
    issues = plan.safety_assessment.issues
    (issue,) = (i for i in issues if i.exercise_name == "Dumbbell Lateral Raise")
    assert issue.severity == "high" and issue.condition_id == SHOULDER
    assert "removed" in issue.reason
