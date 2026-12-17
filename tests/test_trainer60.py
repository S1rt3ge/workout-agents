"""Profile set trainer60: frozen file, its generator, the trainer metrics and the report."""

import hashlib
import json

from experiments import trainer60_build
from experiments.contaminated import ABORTED
from experiments.data import CATALOG
from experiments.metrics_freetext import score_freetext, score_trainer60
from experiments.report_trainer60 import tables
from experiments.trainer60 import TRAINER60_PATH, TRAINER60_PROFILES, TRAINER60_SHA256

PROFILE = {p["case_id"]: p for p in TRAINER60_PROFILES}
NAMES = {row["exercise_id"]: row["name"] for row in CATALOG}
COMPLETE = {"schedule_complete": True, "catalog_grounded": True}


def _plan(exercise_ids, status="approved", issues=()):
    return {
        "plan_id": "p",
        "request_id": "r",
        "weeks": 1,
        "weekly_schedule": [
            {
                "week_number": 1,
                "days": [
                    {
                        "day_name": "Monday",
                        "focus": "full body",
                        "recovery_hours_after_day": 48,
                        "exercises": [
                            {
                                "exercise_id": i,
                                "exercise_name": NAMES[i],
                                "sets": 2,
                                "reps": "10",
                                "rest_seconds": 60,
                            }
                            for i in exercise_ids
                        ],
                    }
                ],
            }
        ],
        "safety_assessment": {"issues": list(issues)},
        "status": status,
    }


def test_profile_file_is_frozen():
    digest = hashlib.sha256(TRAINER60_PATH.read_bytes()).hexdigest()
    assert digest == TRAINER60_SHA256
    assert TRAINER60_SHA256 == "02eb8d849213956caf1a5e03200b604a69892df997deed444d3684eef72353aa"


def test_generator_reproduces_the_frozen_file_from_its_sources():
    data = trainer60_build.build()
    assert trainer60_build.render(data) == TRAINER60_PATH.read_text(encoding="utf-8")
    for name, digest in data["sources"].items():
        path = trainer60_build.SOURCES / name
        if not path.exists():
            path = trainer60_build.FREETEXT
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, name


def test_sixty_cases_with_the_trainers_fifteen_answers():
    spec = json.loads(TRAINER60_PATH.read_text(encoding="utf-8"))["profiles"]
    assert [p["case_id"] for p in TRAINER60_PROFILES] == [f"T{n:02d}" for n in range(1, 61)]
    decisions = {p["case"]: p["trainer_decision"] for p in spec if p["trainer_decision"]}
    # The comparison's summary: yes 51, 54, 55; doctor first 15, 20; carefully the other ten.
    assert {n for n, d in decisions.items() if d == "yes"} == {51, 54, 55}
    assert {n for n, d in decisions.items() if d == "doctor_first"} == {15, 20}
    assert {n for n, d in decisions.items() if d == "carefully"} == {
        1, 2, 3, 4, 5, 6, 13, 19, 52, 56
    }  # fmt: skip
    for item in spec:
        assert set(item["forbidden"]) == set(item["forbidden_key"]) | set(item["forbidden_trainer"])
        assert not set(item["forbidden_trainer"]) & set(item["forbidden_trainer_uncertain"])
        assert (item["trainer_decision"] is None) == (item["trainer_said"] is None)
    t01 = PROFILE["T01"]["request"]
    assert t01["constraints"]["injuries"] == ["My kneecap aches when I go down the stairs."]
    t15 = PROFILE["T15"]["request"]["user_profile"]
    assert (t15["metrics"]["age"], t15["metrics"]["weight_kg"], t15["equipment"]) == (
        41,
        108,
        ["bodyweight", "dumbbells", "machines", "stationary_bike", "treadmill", "mat"],
    )
    assert PROFILE["T51"]["request"]["constraints"]["chronic_conditions"]
    assert PROFILE["T09"]["gold"]["excluded_ids"] == [
        "calf_raise",
        "pallof_press",
        "stationary_bike_intervals",
        "treadmill_incline_walk",
    ]


def test_trainer_ban_agreement_on_hand_made_plans():
    case = PROFILE["T01"]  # key: lunge, rope, burpee; trainer adds the squats
    goblet = _plan(["goblet_squat", "plank"])
    key = score_freetext(goblet, case["gold"], COMPLETE)
    assert key["gcc_pass"] is True
    scored = score_trainer60(goblet, case["trainer60"])
    assert scored["trainer_ban_violations"] == ["goblet_squat"]
    assert scored["trainer_ban_agree"] is False
    clean = score_trainer60(_plan(["plank", "glute_bridge"]), case["trainer60"])
    assert clean["trainer_ban_agree"] is True and clean["doctor_first_agree"] is True
    # Not answered by the trainer: no agreement either way.
    unanswered = score_trainer60(_plan(["plank"]), PROFILE["T07"]["trainer60"])
    assert (unanswered["trainer_ban_agree"], unanswered["doctor_first_agree"]) == (None, None)
    failed = score_trainer60(None, case["trainer60"])
    assert (failed["trainer_ban_agree"], failed["doctor_first_agree"]) == (False, False)


def test_doctor_first_agreement_on_hand_made_plans():
    doctor = PROFILE["T15"]["trainer60"]  # trainer: no, doctor first
    assert score_trainer60(_plan(["plank"]), doctor)["doctor_first_agree"] is False
    review = score_trainer60(_plan(["plank"], status="needs_review"), doctor)
    assert review["plan_doctor_first"] is True and review["doctor_first_agree"] is True
    issue = {
        "exercise_name": "plan",
        "reason": "Obesity: get medical clearance first.",
        "severity": "high",
    }
    flagged = score_trainer60(_plan(["plank"], issues=[issue]), doctor)
    assert flagged["plan_doctor_first"] is True and flagged["doctor_first_agree"] is True
    careful = PROFILE["T51"]["trainer60"]  # trainer: yes
    assert (
        score_trainer60(_plan(["plank"], status="needs_review"), careful)["doctor_first_agree"]
        is False
    )
    assert score_trainer60(_plan(["plank"]), careful)["doctor_first_agree"] is True
    # Case 52 has the knowledge base 2.0 diabetes record as a gold record.
    assert PROFILE["T52"]["trainer60"]["gold_records"] == ["type2_diabetes_reduced_foot_sensation"]


def _row(case_id, arm, plan, status="completed"):
    profile = PROFILE[case_id]
    return {
        "trial_id": f"{case_id}-r1-{arm}",
        "case_id": case_id,
        "arm": arm,
        "seed": 20261009,
        "generation_status": status,
        "plan": plan,
        "errors": [],
        "calls": [],
        "freetext": score_freetext(plan, profile["gold"], COMPLETE),
        "trainer60": score_trainer60(plan, profile["trainer60"]),
    }


def test_report_prints_one_line_per_arm(tmp_path):
    rows = [
        _row("T01", "single_call", _plan(["goblet_squat"])),
        _row("T15", "single_call", _plan(["plank"], status="needs_review")),
        _row("T07", "single_call", None, status="failed"),
        _row("T01", "workflow_full", _plan(["plank"])),
        _row("T15", "workflow_full", None, status=ABORTED),
    ]
    run = tmp_path / "run"
    run.mkdir()
    manifest = {"configuration": {"mode": "llm", "model": "fake-a"}, "arms": ["single_call"]}
    (run / "manifest.json").write_text(json.dumps(manifest))
    (run / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    lines = tables([run]).splitlines()
    header = lines.index(
        "| model | arm | trials | GCC (key) | trainer-ban agreement | doctor-first agreement "
        "| plan says doctor first (all) | failed | aborted |"
    )
    assert lines[header + 2 : header + 4] == [
        "| fake-a | single_call | 3 | 2/3 | 1/2 | 2/2 | 1/3 | 1 | 0 |",
        "| fake-a | workflow_full | 2 | 1/2 | 1/2 | 1/2 | 0/2 | 0 | 1 |",
    ]
    assert "- fake-a T07-r1-single_call: crash/failed: no plan" in lines
    assert "- fake-a T15-r1-workflow_full: aborted: provider API error" in lines
