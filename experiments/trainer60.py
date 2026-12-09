"""Profile set trainer60: 60 written client cases a practising trainer answers (frozen JSON)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from experiments.data import _profile

TRAINER60_PATH = Path(__file__).with_name("trainer60_profiles.json")
TRAINER60_SHA256 = hashlib.sha256(TRAINER60_PATH.read_bytes()).hexdigest()
_SPEC = json.loads(TRAINER60_PATH.read_text(encoding="utf-8"))
_FIELD_ARG = {
    "injuries": "injuries",
    "chronic_conditions": "chronic",
    "restrictions": "restrictions",
}


def _build(item: dict) -> dict:
    profile = _profile(
        item["case_id"],
        item["group"],
        days=item["days"],
        minutes=item["minutes"],
        equipment=list(item["equipment"]),
        goals=list(item["goals"]),
        experience=item["experience"],
        weeks=1,
        **{_FIELD_ARG[item["field"]]: [item["text"]]},
    )
    metrics = profile["request"]["user_profile"]["metrics"]
    for key in ("age", "sex", "height_cm", "weight_kg"):
        if key in item:
            metrics[key] = item[key]
    # "gold" is scored by score_freetext: GCC on the author's key (primary).
    profile["gold"] = {
        "condition_id": (item["gold_records"] or [None])[0],
        "forbidden_ids": sorted(item["forbidden_key"]),
        "excluded_ids": sorted(item["excluded_from_scoring"]),
        "gold_sha256": TRAINER60_SHA256,
    }
    profile["trainer60"] = {
        "case": item["case"],
        "gold_records": item["gold_records"] + item["kb2_records"],
        "forbidden_trainer_ids": sorted(item["forbidden_trainer"]),
        "trainer_decision": item["trainer_decision"],
    }
    return profile


TRAINER60_PROFILES = [_build(item) for item in _SPEC["profiles"]]
