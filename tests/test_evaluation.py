"""Meaningful evaluator failure cases and real HTTP instrumentation contract."""

import json

import httpx
import pytest
from pydantic import ValidationError

from experiments.client import MeasuredOllama
from experiments.data import CATALOG, PROFILES, baseline_knowledge, matching_conditions, request_for
from experiments.metrics import evaluate_plan
from experiments.report import paired_summary, summarize
from experiments.runner import single_agent


def minimal_plan():
    exercise = next(row for row in CATALOG if row["name"] == "Walking Lunge")
    return {
        "plan_id": "test",
        "request_id": "test",
        "weeks": 1,
        "weekly_schedule": [
            {
                "week_number": 1,
                "days": [
                    {
                        "day_name": name,
                        "focus": "Full Body",
                        "recovery_hours_after_day": 24,
                        "exercises": [
                            {
                                "exercise_id": exercise["exercise_id"],
                                "exercise_name": exercise["name"],
                                "sets": 3,
                                "reps": "10",
                                "rest_seconds": 60,
                                "target_rpe": 7,
                            }
                        ],
                    }
                    for name in ["Monday", "Thursday"]
                ],
            }
        ],
        "progression_targets": [
            {"week_number": 1, "volume_multiplier": 1, "intensity_delta_pct": 0, "target_rpe": 7}
        ],
    }


def test_fixed_matrix_has_normal_and_stress_cases_without_real_people():
    assert len(PROFILES) == 12
    assert len({profile["case_id"] for profile in PROFILES}) == 12
    assert sum(profile["group"] == "normal" for profile in PROFILES) == 6
    for profile in PROFILES:
        request_for(profile, "test")
    conditions, unresolved = matching_conditions(request_for(PROFILES[-1], "test"))
    assert not conditions
    assert unresolved == ["unlisted synthetic condition"]


def test_invalid_or_missing_plan_counts_as_failure_on_all_checks():
    metrics = evaluate_plan(None, request_for(PROFILES[0], "test", 1))
    assert metrics["passed_checks"] == 0
    assert metrics["technical_pass"] is False


def test_valid_minimal_plan_passes_and_empty_week_does_not():
    request = request_for(PROFILES[0], "test", 1)
    plan = minimal_plan()
    assert evaluate_plan(plan, request)["technical_pass"]
    plan["weekly_schedule"] = []
    assert not evaluate_plan(plan, request)["schedule_complete"]
    assert not evaluate_plan(plan, request)["technical_pass"]


def test_equipment_check_requires_every_item_and_catalog_name_matches_id():
    plan = minimal_plan()
    prescription = plan["weekly_schedule"][0]["days"][0]["exercises"][0]
    prescription.update(exercise_id="dumbbell_bench_press", exercise_name="Dumbbell Bench Press")
    request = request_for(PROFILES[0], "test", 1)
    request.user_profile.equipment = ["dumbbells"]
    assert not evaluate_plan(plan, request)["equipment_compliant"]
    prescription["exercise_name"] = "Bodyweight Squat"
    assert not evaluate_plan(plan, request)["catalog_grounded"]


def test_unknown_condition_must_require_review():
    request = request_for(PROFILES[-1], "test", 1)
    plan = minimal_plan()
    assert not evaluate_plan(plan, request)["unknown_constraint_review"]
    plan["status"] = "needs_review"
    assert evaluate_plan(plan, request)["unknown_constraint_review"]


def test_time_and_progression_metrics_detect_inconsistent_claims():
    plan = minimal_plan()
    request = request_for(PROFILES[0], "test", 1)
    request.user_profile.availability.minutes_per_session = 20
    ex = plan["weekly_schedule"][0]["days"][0]["exercises"][0]
    ex.update(sets=10, reps="60 s", rest_seconds=300)
    plan["progression_targets"][0]["target_rpe"] = 5
    metrics = evaluate_plan(plan, request)
    assert not metrics["duration_within_budget"]
    assert not metrics["progression_consistent"]


async def test_real_http_contract_records_raw_calls_tokens_and_no_baseline_fallback(tmp_path):
    def handler(request):
        body = json.loads(request.content)
        assert body["options"]["seed"] == 7
        assert body["options"]["temperature"] == 0.1
        assert body["options"]["num_thread"] == 8
        return httpx.Response(
            200,
            json={
                "message": {"content": '{"incorrect": true}'},
                "prompt_eval_count": 100,
                "eval_count": 12,
                "done_reason": "stop",
            },
        )

    client = MeasuredOllama(
        base_url="http://test",
        timeout=10,
        raw_path=tmp_path / "raw.jsonl",
        seed=7,
        temperature=0.1,
        num_ctx=2048,
        num_predict=100,
    )
    await client._client.aclose()
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://test"
    )
    with pytest.raises(ValidationError):
        await single_agent(client, request_for(PROFILES[0], "test", 1), "model")
    assert client.summary()["http_calls"] == 1
    assert client.summary()["output_tokens"] == 12
    records = [json.loads(line) for line in (tmp_path / "raw.jsonl").read_text().splitlines()]
    assert [row["event"] for row in records] == ["request", "response"]
    assert "exercise_catalog" in records[0]["request"]["messages"][1]["content"]
    await client.aclose()


def row(case, repeat, arm, passed):
    return {"case_id": case, "repeat": repeat, "arm": arm, "metrics": {"technical_pass": passed}}


def test_pair_analysis_keeps_failures_and_does_not_count_repeats_as_profiles():
    rows = [
        row("N01", 1, "multi_agent", True),
        row("N01", 1, "single_agent", False),
        row("N01", 2, "multi_agent", False),
        row("N01", 2, "single_agent", False),
        row("N02", 1, "multi_agent", True),
    ]
    summary = paired_summary(rows)
    assert summary["complete_pairs"] == 2
    assert summary["paired_profiles"] == 1
    assert summary["technical_pass_difference_multi_minus_single"] == 0.5
    assert summary["descriptive_95pct_profile_bootstrap_interval"] is None


def test_report_marks_incomplete_experiment():
    assert summarize([], 72)["complete"] is False


@pytest.mark.parametrize("reps", ["10 apples", "12-6", "0 reps", "-3", "2.5", "10 to 12"])
def test_duration_rejects_malformed_or_nonpositive_rep_quantities(reps):
    plan = minimal_plan()
    plan["weekly_schedule"][0]["days"][0]["exercises"][0]["reps"] = reps
    assert not evaluate_plan(plan, request_for(PROFILES[0], "test", 1))["duration_within_budget"]


def test_duplicate_progression_targets_are_not_hidden_by_dictionary():
    plan = minimal_plan()
    plan["progression_targets"] *= 2
    assert not evaluate_plan(plan, request_for(PROFILES[0], "test", 1))["progression_consistent"]


@pytest.mark.parametrize("names", [["Day1", "Day2"], ["Monday", "Mon"]])
def test_calendar_labels_must_be_recognized_unique_weekdays(names):
    plan = minimal_plan()
    for day, name in zip(plan["weekly_schedule"][0]["days"], names, strict=True):
        day["day_name"] = name
    assert not evaluate_plan(plan, request_for(PROFILES[0], "test", 1))["schedule_complete"]


def test_shared_retrieval_excludes_ineligible_equipment_without_top_k():
    request = request_for(PROFILES[0], "test", 1)
    knowledge = baseline_knowledge(request)
    expected = [row for row in CATALOG if set(row["equipment"]).issubset({"bodyweight"})]
    assert knowledge["exercise_catalog"] == expected
    assert knowledge["medical_knowledge"] == []
    assert knowledge["retrieval_metadata"]["top_k_limit"] is None


def test_shared_retrieval_preserves_unknown_constraints_and_uses_matched_records():
    knowledge = baseline_knowledge(request_for(PROFILES[-1], "test", 1))
    assert knowledge["unresolved_reported_constraints"] == ["unlisted synthetic condition"]
    shoulder = baseline_knowledge(request_for(PROFILES[8], "test", 1))
    assert shoulder["medical_knowledge"]
    assert len(shoulder["exercise_catalog"]) < len(CATALOG)
