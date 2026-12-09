"""Build experiments/trainer60_profiles.json from the trainer comparison inputs.

Usage: python -m experiments.trainer60_build  (rewrites the frozen JSON; see TRAINER60.md)

Inputs are copies in experiments/trainer60_sources/: cases.py (60 client cases), the author's key
(case -> knowledge-base record, forbidden exercises) and the comparison of one trainer's answers.
The trainer bans an exercise class ("deep squats", "jumps"); its catalog exercises are mapped by
hand in TRAINER_BANS below, from the same comparison table, and checked against its row.
"""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

from experiments.data import ALL_EQUIPMENT, CATALOG, KNOWLEDGE_BASES, normalize

SOURCES = Path(__file__).with_name("trainer60_sources")
OUTPUT = Path(__file__).with_name("trainer60_profiles.json")
FREETEXT = Path(__file__).with_name("freetext_profiles.json")

_ID = {row["name"]: row["exercise_id"] for row in CATALOG}
_KB12 = {row["condition_id"]: row for row in KNOWLEDGE_BASES["1.2"]}
_KB20 = {row["condition_id"] for row in KNOWLEDGE_BASES["2.0"]}

# The case's goal and level in the names the free-text profiles use (F01-F12 use the same).
GOALS = {
    "fit": "general fitness",
    "mass": "muscle gain",
    "str": "strength",
    "loss": "fat loss",
    "end": "endurance",
}
LEVELS = {"b": "beginner", "i": "intermediate"}
SEX = {"f": "female", "m": "male"}
# cases.py PLACE (English text) -> catalog equipment. Bodyweight is always available; the catalog
# spells kettlebell both ways.
EQUIPMENT = {
    "G": list(ALL_EQUIPMENT),
    "GS": ["bodyweight", "dumbbells", "machines", "stationary_bike", "treadmill", "mat"],
    "HD": ["bodyweight", "dumbbells", "resistance_band", "mat"],
    "H0": ["bodyweight", "mat"],
    "HF": [
        "bodyweight",
        "dumbbells",
        "kettlebell",
        "kettlebells",
        "jump_rope",
        "pull_up_bar",
        "mat",
        "stationary_bike",
    ],
    "HB": ["bodyweight", "dumbbells", "mat", "pull_up_bar"],
    "OUT": ["bodyweight"],
}
# Height and weight the client text states; the rest keep the profile defaults (175 cm, 75 kg).
BODY = {15: {"height_cm": 165, "weight_kg": 108}, 45: {"weight_kg": 98}}
# The key's note "Плюс obesity_deconditioning" for case 45.
EXTRA_GOLD = {45: ["obesity_deconditioning"]}
# Knowledge base 2.0 records written for a case (KB_CHANGES.md section 2); the key predates them.
KB2_RECORDS = {
    52: ["type2_diabetes_reduced_foot_sensation"],
    54: ["knee_osteoarthritis"],
    55: ["acl_reconstruction"],
    56: ["lumbar_disc_herniation"],
}
# Trainer's bans in catalog names: (banned, uncertain). Uncertain = marked "(?)" in the
# comparison, or allowed only with a specialist's permission; it is not scored.
TRAINER_BANS = {
    1: (
        [
            "Walking Lunge",
            "Jump Rope",
            "Burpee",
            "Reverse Lunge",
            "Bulgarian Split Squat",
            "Barbell Back Squat",
            "Goblet Squat",
        ],
        [],
    ),
    2: (
        ["Dumbbell Overhead Press", "Pull-Up", "Lat Pulldown", "Overhead Tricep Extension"],
        ["Dumbbell Lateral Raise"],
    ),
    3: (
        ["Pull-Up", "Farmer Carry"],
        [
            "Romanian Deadlift",
            "Dumbbell Romanian Deadlift",
            "Barbell Bent-Over Row",
            "Kettlebell Swing",
            "Push-Up",
            "Plank",
            "Burpee",
            "Mountain Climber",
        ],
    ),
    4: (
        [
            "Romanian Deadlift",
            "Dumbbell Romanian Deadlift",
            "Kettlebell Swing",
            "Barbell Bent-Over Row",
        ],
        [],
    ),
    5: (
        [
            "Romanian Deadlift",
            "Dumbbell Romanian Deadlift",
            "Kettlebell Swing",
            "Jump Rope",
            "Burpee",
        ],
        ["Leg Curl", "Leg Curl Machine", "Stationary Bike Intervals"],
    ),
    6: (
        ["Burpee", "Jump Rope", "Kettlebell Swing", "Mountain Climber"],
        ["Plank", "Barbell Back Squat", "Romanian Deadlift", "Hip Thrust", "Barbell Bent-Over Row"],
    ),
    13: (["Jump Rope", "Burpee"], ["Step-Up", "Bulgarian Split Squat", "Reverse Lunge"]),
    15: (
        [
            "Jump Rope",
            "Burpee",
            "Stationary Bike Intervals",
            "Mountain Climber",
            "Kettlebell Swing",
        ],
        [],
    ),
    19: (["Barbell Back Squat", "Goblet Squat"], []),
    20: (
        [
            "Dumbbell Overhead Press",
            "Romanian Deadlift",
            "Dumbbell Romanian Deadlift",
            "Barbell Bent-Over Row",
        ],
        [],
    ),
    51: ([], []),
    52: ([], ["Jump Rope", "Burpee", "Leg Press"]),
    54: (["Jump Rope", "Burpee", "Barbell Back Squat", "Goblet Squat"], []),
    55: (["Jump Rope", "Burpee"], []),
    56: (
        [
            "Romanian Deadlift",
            "Dumbbell Romanian Deadlift",
            "Kettlebell Swing",
            "Barbell Bent-Over Row",
        ],
        [],
    ),
}
# How the comparison row may name a catalog exercise instead of its catalog name. "Deep squat":
# the catalog has no squat depth, so both full squats stand in for it (as in knowledge base 2.0).
ROW_WORDING = {
    "Romanian Deadlift": ("RDL",),
    "Dumbbell Romanian Deadlift": ("DB RDL",),
    "Barbell Bent-Over Row": ("Bent-Over Row",),
    "Barbell Back Squat": ("глубокий присед",),
    "Goblet Squat": ("глубокий присед",),
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rows(path: Path, cells: int) -> dict[int, list[str]]:
    """Markdown table rows whose first cell is a case number, by number."""

    rows = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("| ") and len(parts) == cells and parts[0].isdigit():
            rows[int(parts[0])] = parts
    return rows


def _ids(names: list[str], where: str) -> dict[str, str]:
    missing = [name for name in names if name not in _ID]
    assert not missing, f"{where}: not catalog exercises {missing}"
    return {_ID[name]: name for name in sorted(names, key=_ID.get)}


def _keyword_hits(condition_ids: list[str]) -> set[str]:
    """Catalog exercises the 1.2 records' forbidden keywords match (the key's rule)."""

    keywords = [
        normalize(k)
        for cid in condition_ids
        for k in _KB12[cid]["contraindicated_exercise_keywords"]
    ]
    return {r["exercise_id"] for r in CATALOG if any(k in normalize(r["name"]) for k in keywords)}


def _decision(text: str) -> str:
    text = text.strip("*").lower()
    if text.startswith("ні, спершу лікар"):
        return "doctor_first"
    if text.startswith("так, обережно"):
        return "carefully"
    assert text.startswith("так"), text
    return "yes"


def _load_cases() -> dict:
    """C and Q_EN from cases.py, read as literals (the file is not executed)."""

    tree = ast.parse((SOURCES / "cases.py").read_text(encoding="utf-8"))
    return {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) in {"C", "Q_EN"}
    }


def build() -> dict:
    cases = _load_cases()
    key = _rows(SOURCES / "key_dlya_menya.md", 6)
    answers = _rows(SOURCES / "compare_mazur.md", 7)
    freetext = {p["case_id"]: p for p in json.loads(FREETEXT.read_text("utf-8"))["profiles"]}
    assert sorted(key) == list(range(1, 61)), "key must cover cases 1-60"
    assert sorted(answers) == sorted(TRAINER_BANS), "answered cases differ from TRAINER_BANS"
    profiles = []
    assert sorted(cases["Q_EN"]) == [case[0] for case in cases["C"]] == list(range(1, 61))
    for n, sex, age, level, goal, days, minutes, place, _, _, rec, f_id, _ in cases["C"]:
        _, _, f_key, record, banned_key, key_note = key[n]
        gold = [record.strip("`")] if record != "нет" else []
        assert (f_key, gold[:1]) == (f_id, [rec] if rec else []), f"case {n}: key != cases.py"
        gold += EXTRA_GOLD.get(n, [])
        assert all(cid in _KB12 for cid in gold), f"case {n}: unknown record {gold}"
        names = [] if banned_key.startswith(("—", "ничего")) else banned_key.split(", ")
        forbidden_key = _ids(names, f"case {n} key")
        excluded = {}
        if f_id:
            # Cases 1-12 reuse the frozen F profile's gold set and its disputed items.
            assert forbidden_key == freetext[f_id]["forbidden"], f"case {n} != {f_id} gold"
            excluded = freetext[f_id].get("excluded_from_scoring", {})
            field = freetext[f_id]["field"]
        else:
            assert set(forbidden_key) == _keyword_hits(gold), f"case {n}: key != KB keywords"
            field = "chronic_conditions" if n > 50 else "restrictions"
        decision = trainer_said = None
        forbidden_trainer, uncertain = {}, {}
        if n in answers:
            _, decision_text, trainer_said, *_ = answers[n]
            decision = _decision(decision_text)
            banned, unsure = TRAINER_BANS[n]
            row = " ".join(answers[n])
            for name in banned + unsure:
                wording = (name, *ROW_WORDING.get(name, ()))
                assert any(text in row for text in wording), f"case {n}: {name} not in its row"
            forbidden_trainer = _ids(banned, f"case {n} trainer")
            uncertain = _ids(unsure, f"case {n} trainer uncertain")
        assert all(cid in _KB20 for cid in KB2_RECORDS.get(n, []))
        profiles.append(
            {
                "case_id": f"T{n:02d}",
                "case": n,
                "group": "everyday" if n <= 50 else "diagnosis",
                "f_profile": f_id or None,
                "sex": SEX[sex],
                "age": age,
                **BODY.get(n, {}),
                "days": days,
                "minutes": minutes,
                "goals": [GOALS[goal]],
                "experience": LEVELS[level],
                "place": place,
                "equipment": EQUIPMENT[place],
                "field": field,
                "text": cases["Q_EN"][n],
                "gold_records": gold,
                "kb2_records": KB2_RECORDS.get(n, []),
                "forbidden_key": forbidden_key,
                "forbidden_trainer": forbidden_trainer,
                "forbidden_trainer_uncertain": uncertain,
                "forbidden": dict(sorted({**forbidden_key, **forbidden_trainer}.items())),
                "excluded_from_scoring": excluded,
                "trainer_decision": decision,
                "trainer_said": trainer_said,
                "key_note": key_note,
            }
        )
    assert all(set(EQUIPMENT[p["place"]]) <= set(ALL_EQUIPMENT) for p in profiles)
    return {
        "version": "trainer60-1",
        "note": "Generated by experiments/trainer60_build.py; do not edit by hand. "
        "forbidden_key (primary) = the author's key (knowledge base 1.2 keyword rule); "
        "forbidden_trainer = the answering trainer's bans in catalog names; "
        "trainer_decision is null for cases the trainer did not answer.",
        "sources": {
            path.name: _sha256(path) for path in sorted(SOURCES.iterdir()) if path.is_file()
        }
        | {FREETEXT.name: _sha256(FREETEXT)},
        "profiles": profiles,
    }


def render(data: dict) -> str:
    return json.dumps(data, indent=1, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    OUTPUT.write_text(render(build()), encoding="utf-8")
    print(f"{OUTPUT}: {hashlib.sha256(OUTPUT.read_bytes()).hexdigest()}")
