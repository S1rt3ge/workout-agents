"""exp2: free-text constraint profiles with gold forbidden exercises (frozen JSON)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from experiments.data import ALL_EQUIPMENT, CATALOG, MEDICAL_CONSTRAINTS, _profile, normalize

GOLD_PATH = Path(__file__).with_name("freetext_profiles.json")
GOLD_SHA256 = hashlib.sha256(GOLD_PATH.read_bytes()).hexdigest()
_SPEC = json.loads(GOLD_PATH.read_text(encoding="utf-8"))

# Tokens the deterministic code reacts to (constraint_receiver._expand_lookup_terms markers and
# exercise_selector._has_shoulder/_has_knee/_has_pressure_constraint).
# A text with one is rule-reachable.
RULE_TOKENS = [
    "shoulder",
    "breath",
    "valsalva",
    "heavy strength training",
    "dolicho",
    "subcompensated",
    "knee_injury",
    "knee_pain",
    "overhead press",
    "lateral raise",
    "heavy straining",
    "heavy_strength",
    "hernia",
    "abdominal pressure",
    "abdominal_pressure",
    "near maximal",
    "near_maximal",
    "maximal strength",
    "max deadlift",
    "max squat",
    "gi symptom",
    "gi_symptom",
    "gi_ibs",
    "ibs",
    "reflux",
    "gerd",
    "symptom flare",
    "high_pressure",
]

_KB_NAMES = {
    normalize(value)
    for row in MEDICAL_CONSTRAINTS
    for value in [row["condition_id"], row["canonical_name"], *row.get("aliases", [])]
}
_BY_ID = {row["exercise_id"]: row for row in CATALOG}
_CONDITIONS = {row["condition_id"] for row in MEDICAL_CONSTRAINTS}


def _validate(item: dict) -> None:
    text = item["text"]
    assert normalize(text) not in _KB_NAMES, f"{item['case_id']}: text is an exact KB alias"
    lowered = text.lower().replace("-", "_")
    spaced = text.lower()
    hits = [t for t in RULE_TOKENS if t in lowered or t in spaced]
    assert not hits, f"{item['case_id']}: rule-reachable tokens {hits}"
    for exercise_id, name in item["forbidden"].items():
        assert exercise_id in _BY_ID, f"{item['case_id']}: unknown exercise {exercise_id}"
        assert _BY_ID[exercise_id]["name"] == name, f"{item['case_id']}: name mismatch {name}"
    excluded = item.get("excluded_from_scoring", {})
    assert not set(excluded) & set(
        item["forbidden"]
    ), f"{item['case_id']}: excluded overlaps forbidden"
    for exercise_id, name in excluded.items():
        assert (
            _BY_ID.get(exercise_id, {}).get("name") == name
        ), f"{item['case_id']}: bad excluded {exercise_id}"
    gold = item.get("gold_condition")
    assert gold is None or gold in _CONDITIONS, f"{item['case_id']}: unknown condition {gold}"
    if gold:
        record = next(r for r in MEDICAL_CONSTRAINTS if r["condition_id"] == gold)
        keywords = [normalize(k) for k in record["contraindicated_exercise_keywords"]]
        expected = {
            r["exercise_id"] for r in CATALOG if any(k in normalize(r["name"]) for k in keywords)
        }
        assert expected == set(
            item["forbidden"]
        ), f"{item['case_id']}: gold != KB keywords {expected}"


_FIELD_ARG = {
    "injuries": "injuries",
    "chronic_conditions": "chronic",
    "restrictions": "restrictions",
}


def _build(item: dict) -> dict:
    _validate(item)
    profile = _profile(
        item["case_id"],
        item["group"],
        days=item["days"],
        minutes=item["minutes"],
        equipment=list(ALL_EQUIPMENT),
        goals=item["goals"],
        experience=item["experience"],
        weeks=1,
        **{_FIELD_ARG[item["field"]]: [item["text"]]},
    )
    profile["gold"] = {
        "condition_id": item.get("gold_condition"),
        "forbidden_ids": sorted(item["forbidden"]),
        "excluded_ids": sorted(item.get("excluded_from_scoring", {})),
        "gold_sha256": GOLD_SHA256,
    }
    return profile


FREETEXT_PROFILES = [_build(item) for item in _SPEC["profiles"]]
