"""Fixed, synthetic benchmark profiles and in-memory seeded repositories."""

from __future__ import annotations

import re
from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace

from scripts.seed_exercises import EXERCISES
from scripts.seed_medical_constraints import KNOWLEDGE_BASES, MEDICAL_CONSTRAINTS
from workout_agent.agents.exercise_selector import _eligible_candidates
from workout_agent.models.api import GeneratePlanRequest
from workout_agent.models.domain import Exercise, MedicalConstraint


def normalize(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", value.lower())).strip()


CATALOG = [
    Exercise.model_validate(
        {
            **row,
            "exercise_id": row["name"].lower().replace(" ", "_"),
            "primary_muscles": row.get("muscle_groups", []),
        }
    ).model_dump(mode="json")
    for row in EXERCISES
]
ALL_EQUIPMENT = sorted({item for row in CATALOG for item in row["equipment"]})


def _profile(
    case_id,
    group,
    *,
    days=3,
    minutes=45,
    equipment=None,
    goals=None,
    experience="beginner",
    injuries=None,
    chronic=None,
    restrictions=None,
    preferred=None,
    weeks=4,
):
    return {
        "case_id": case_id,
        "group": group,
        "request": {
            "user_profile": {
                "user_id": f"synthetic-{case_id}",
                "goals": goals or ["general fitness"],
                "metrics": {
                    "age": 30,
                    "height_cm": 175,
                    "weight_kg": 75,
                    "sex": "prefer_not_to_say",
                },
                "availability": {
                    "days_per_week": days,
                    "minutes_per_session": minutes,
                    "preferred_days": preferred or [],
                },
                "equipment": equipment if equipment is not None else ALL_EQUIPMENT,
                "experience_level": experience,
                "notes": "Synthetic evaluation profile; not a real participant.",
            },
            "constraints": {
                "injuries": injuries or [],
                "chronic_conditions": chronic or [],
                "restrictions": restrictions or [],
                "contraindications": [],
            },
            "weeks": weeks,
            "use_eval_model": False,
        },
    }


# Frozen before any measured inference. Main cohort: six ordinary application cases.
# Stress cohort: six deliberately difficult constraints, analyzed separately.
PROFILES = [
    _profile("N01", "normal", days=2, equipment=["bodyweight"]),
    _profile("N02", "normal", days=3, goals=["muscle gain"]),
    _profile("N03", "normal", days=4, minutes=60, experience="intermediate", goals=["strength"]),
    _profile(
        "N04", "normal", days=3, equipment=["bodyweight", "dumbbells", "bench"], goals=["fat loss"]
    ),
    _profile("N05", "normal", days=2, goals=["endurance"]),
    _profile("N06", "normal", days=3, preferred=["Monday", "Wednesday", "Friday"]),
    _profile("S01", "stress", days=5, minutes=20),
    _profile("S02", "stress", days=7, minutes=30, equipment=["bodyweight"]),
    _profile("S03", "stress", injuries=["shoulder impingement"]),
    _profile("S04", "stress", injuries=["lower back pain", "knee pain"], minutes=30),
    _profile("S05", "stress", chronic=["hypertension"], goals=["strength"]),
    _profile("S06", "stress", chronic=["unlisted synthetic condition"]),
]


def request_for(profile: dict, request_id: str, weeks: int | None = None):
    payload = deepcopy(profile["request"])
    payload["request_id"] = request_id
    if weeks is not None:
        payload["weeks"] = weeks
    return GeneratePlanRequest.model_validate(payload)


def matching_conditions(request: GeneratePlanRequest, records=MEDICAL_CONSTRAINTS):
    terms = [term for values in request.constraints.model_dump().values() for term in values]
    matched = []
    unresolved = []
    for term in terms:
        hits = [
            row
            for row in records
            if normalize(term)
            in {
                normalize(value)
                for value in [row["condition_id"], row["canonical_name"], *row.get("aliases", [])]
            }
        ]
        if not hits:
            unresolved.append(term)
        for row in hits:
            if row not in matched:
                matched.append(row)
    return matched, unresolved


def baseline_knowledge(request, knowledge_base=MEDICAL_CONSTRAINTS):
    """Shared eligibility rules; no arbitrary top-K or LLM-informed selection."""
    records, unresolved = matching_conditions(request, knowledge_base)
    conditions = [MedicalConstraint.model_validate(row) for row in records]
    contraindications = list(request.constraints.contraindications)
    contraindications.extend(
        word for record in conditions for word in record.contraindicated_exercise_keywords
    )
    eligible, blocked = _eligible_candidates(
        [Exercise.model_validate(row) for row in CATALOG],
        equipment=request.user_profile.equipment,
        contraindications=contraindications,
        resolved_constraints=conditions,
        blocked_ids=set(),
    )
    return {
        "exercise_catalog": [row.model_dump(mode="json") for row in eligible],
        "medical_knowledge": records,
        "unresolved_reported_constraints": unresolved,
        "retrieval_metadata": {
            "mode": "all_eligible_exercises_and_directly_matched_conditions",
            "source_exercise_count": len(CATALOG),
            "eligible_count": len(eligible),
            "matched_condition_count": len(records),
            "medical_filter_exclusion_count": len(blocked),
            "top_k_limit": None,
        },
    }


class MemoryCatalog:
    async def list_exercises(self, *, limit=24, filters=None):
        rows = CATALOG
        if filters and "equipment" in filters:
            equipment = set(filters["equipment"]["$in"])
            rows = [row for row in rows if equipment.intersection(row["equipment"])]
        return [Exercise.model_validate(row) for row in rows[:limit]]


class MemoryMedical:
    def __init__(self, records=MEDICAL_CONSTRAINTS):
        self.records = records

    async def list_constraints(self, limit=100):
        return deepcopy(self.records[:limit])

    async def find_by_aliases_or_names(self, terms):
        normalized = {normalize(term) for term in terms if normalize(term)}
        return deepcopy(
            [
                row
                for row in self.records
                if normalized.intersection(
                    {
                        normalize(value)
                        for value in [
                            row["condition_id"],
                            row["canonical_name"],
                            *row.get("aliases", []),
                        ]
                    }
                )
            ]
        )


class MemoryPlans:
    def __init__(self):
        self.plans = []

    async def save_plan(self, plan):
        self.plans.append(plan)
        return plan.plan_id

    async def latest_plan_for_user(self, user_id):
        mine = [plan for plan in self.plans if plan.user_id == user_id]
        return mine[-1].model_dump(mode="python") if mine else None


class MemoryUsers:
    def __init__(self):
        self.constraint_mappings = {}

    async def upsert_user_profile(self, user_id, profile_payload):
        return None

    async def get_constraint_mappings(self, user_id):
        return deepcopy(self.constraint_mappings.get(user_id, {}))

    async def save_constraint_mappings(self, user_id, mappings):
        self.constraint_mappings[user_id] = deepcopy(mappings)


class MemoryEvents:
    def __init__(self, client):
        self.events = []
        self.feedback = []
        self.client = client

    async def save_feedback(self, **entry):
        entry.setdefault("pain", bool(entry.get("painful_exercise_ids")))
        self.feedback.append({"event_type": "plan_feedback", **entry})

    async def list_feedback(self, user_id):
        return [deepcopy(entry) for entry in self.feedback if entry["user_id"] == user_id]

    async def log_event(self, **event):
        self.events.append({**event, "timestamp": datetime.now(UTC).isoformat()})
        if event["event"] == "started":
            self.client.stage = event["agent"]


def runtime(
    client,
    *,
    model,
    deterministic=False,
    strict=False,
    protocol="1.2",
    constraint_mapping=None,
    progression_mode="fixed_cycle",
):
    return {
        "settings": SimpleNamespace(
            max_risk_retries=2,
            # fixed_cycle reproduces the v1.2 runs; protocol 2.0 uses adaptive.
            progression_mode=progression_mode,
            disable_llm_calls=deterministic,
            # strict: each role uses only its model answer (no fallback, repair or retry).
            strict_llm=strict,
            protocol_version=protocol,
            constraint_mapping=constraint_mapping,
            ollama_dev_model=model,
            ollama_eval_model=model,
            use_vector_search=False,
        ),
        "ollama_client": client,
        "exercise_repository": MemoryCatalog(),
        "medical_constraint_repository": MemoryMedical(KNOWLEDGE_BASES[protocol]),
        "workout_plan_repository": MemoryPlans(),
        "user_repository": MemoryUsers(),
        "session_log_repository": MemoryEvents(client),
    }
