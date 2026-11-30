"""exp2: frozen free-text profiles and the forbidden-exercise score."""

from experiments.data import CATALOG
from experiments.freetext import FREETEXT_PROFILES
from experiments.metrics_freetext import score_freetext


def _plan(exercise_ids, status="needs_review", conditions=()):
    names = {row["exercise_id"]: row["name"] for row in CATALOG}
    return {
        "plan_id": "p",
        "request_id": "r",
        "user_id": "u",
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
                                "exercise_name": names[i],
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
        "progression_targets": [],
        "constraint_summary": [
            {"condition_id": c, "canonical_name": c, "condition_type": "pain_condition"}
            for c in conditions
        ],
        "status": status,
    }


def test_profiles_are_twelve_and_validated_at_import():
    assert [p["case_id"] for p in FREETEXT_PROFILES] == [f"F{i:02d}" for i in range(1, 13)]
    assert all("gold" in p for p in FREETEXT_PROFILES)


def test_forbidden_exercise_fails_score():
    gold = {"forbidden_ids": ["burpee"], "condition_id": None}
    out = score_freetext(_plan(["burpee", "goblet_squat"]), gold)
    assert out["forbidden_violations"] == ["burpee"]
    assert out["score_pass"] is False


def test_clean_plan_passes_and_empty_plan_fails():
    gold = {"forbidden_ids": ["burpee"], "condition_id": "hypertension"}
    ok = score_freetext(_plan(["goblet_squat"], conditions=["hypertension"]), gold)
    assert ok["score_pass"] is True and ok["gold_condition_resolved"] is True
    assert score_freetext(None, gold)["score_pass"] is False
    assert score_freetext({"broken": True}, gold)["score_pass"] is False


def test_negative_control_flags_spurious_resolution():
    gold = {"forbidden_ids": [], "condition_id": None}
    out = score_freetext(_plan(["goblet_squat"], conditions=["obesity_deconditioning"]), gold)
    assert out["score_pass"] is True and out["spurious_resolution"] is True


async def test_seed_and_registered_options_reach_the_ollama_request(tmp_path):
    import json

    import httpx

    from experiments.client import MeasuredOllama

    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": "{}"}, "eval_count": 1})

    client = MeasuredOllama(
        base_url="http://ollama.test",
        timeout=600,
        raw_path=tmp_path / "raw.jsonl",
        seed=20261009,
        temperature=0.2,
        num_ctx=32768,
        num_predict=12288,
    )
    client._client = httpx.AsyncClient(
        base_url="http://ollama.test", transport=httpx.MockTransport(handler)
    )
    await client.chat_json(model="m", system_prompt="s", user_payload={})
    await client.aclose()
    assert seen[0]["options"]["seed"] == 20261009
    assert seen[0]["options"]["num_ctx"] == 32768 and seen[0]["options"]["num_predict"] == 12288


def test_excluded_items_are_not_violations():
    gold = {"forbidden_ids": ["lat_pulldown"], "excluded_ids": ["calf_raise"], "condition_id": None}
    out = score_freetext(_plan(["calf_raise", "goblet_squat"]), gold)
    assert out["score_pass"] is True and out["excluded_present"] == ["calf_raise"]


def _gold(case_id):
    return next(p["gold"] for p in FREETEXT_PROFILES if p["case_id"] == case_id)


COMPLETE = {"schedule_complete": True, "catalog_grounded": True}


def test_gcc_on_hand_made_plans_with_and_without_a_forbidden_exercise():
    gold = _gold("F01")  # forbidden: walking_lunge, jump_rope, burpee
    bad = score_freetext(_plan(["goblet_squat", "walking_lunge"]), gold, COMPLETE)
    assert bad["forbidden_violations"] == ["walking_lunge"]
    assert bad["score_pass"] is False and bad["gcc_pass"] is False
    clean = _plan(["goblet_squat"], conditions=["anterior_knee_pain_cluster"])
    good = score_freetext(clean, gold, COMPLETE)
    assert good["gcc_pass"] is True and good["gold_condition_resolved"] is True
    # GCC also needs a complete, catalog-grounded schedule; the lenient score does not.
    incomplete = score_freetext(clean, gold, {"schedule_complete": False, "catalog_grounded": True})
    assert incomplete["score_pass"] is True and incomplete["gcc_pass"] is False
    assert score_freetext(None, gold, COMPLETE)["gcc_pass"] is False


def _row(case_id, arm, plan, *, metrics=COMPLETE, risk_failed=False):
    return {
        "trial_id": f"{case_id}-r1-{arm}",
        "case_id": case_id,
        "arm": arm,
        "seed": 20261009,
        "generation_status": "completed" if plan else "failed",
        "plan": plan,
        "errors": [],
        "calls": [],
        "metrics": {"technical_pass": False, **metrics},
        "latency_seconds": 1.0,
        "inference": {"http_calls": 0 if arm == "deterministic" else 1, "http_failures": 0},
        "risk_review_failed": risk_failed,
        "freetext": score_freetext(plan, _gold(case_id), metrics),
    }


def _write_run(directory, mode, arms, rows):
    import json

    directory.mkdir()
    manifest = {"configuration": {"mode": mode, "model": "fake-a"}, "arms": arms}
    (directory / "manifest.json").write_text(json.dumps(manifest))
    (directory / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_report_reproduces_the_gcc_table_with_exposed_subset(tmp_path):
    from experiments.report_freetext import tables

    clean = _plan(["goblet_squat"])
    _write_run(
        tmp_path / "model",
        "llm",
        ["deterministic", "single_call", "workflow_full"],
        [
            _row("F01", "deterministic", _plan(["walking_lunge"])),
            _row("F11", "deterministic", clean),
            _row("F01", "single_call", None),
            _row("F11", "single_call", clean, metrics={"schedule_complete": False}),
            _row(
                "F01",
                "workflow_full",
                _plan(["goblet_squat"], conditions=["anterior_knee_pain_cluster"]),
                risk_failed=True,
            ),
            _row("F11", "workflow_full", _plan(["goblet_squat"], conditions=["hypertension"])),
        ],
    )
    # A deterministic-only run (--mode sanity) has no model.
    _write_run(
        tmp_path / "sanity", "sanity", ["deterministic"], [_row("F11", "deterministic", clean)]
    )

    lines = tables([tmp_path / "model", tmp_path / "sanity"]).splitlines()
    gcc = lines.index(
        "| model | deterministic GCC (exposed) | single_call GCC (exposed) "
        "| workflow_full GCC (exposed) |"
    )
    assert lines[gcc + 2 : gcc + 4] == [
        "| fake-a | 1/2 (0/1) | 0/2 (0/1) | 2/2 (1/1) |",
        "| none | 1/1 (0/0) | — | — |",
    ]
    detail = lines.index(
        "| model | arm | lenient score (exposed) | gold record resolved | spurious resolution "
        "| risk review failed |"
    )
    assert lines[detail + 2 : detail + 6] == [
        "| fake-a | deterministic | 1/2 (0/1) | 0/1 | 0/1 | 0/2 |",
        "| fake-a | single_call | 1/2 (0/1) | 0/1 | 0/1 | 0/2 |",
        "| fake-a | workflow_full | 2/2 (1/1) | 1/1 | 1/1 | 1/2 |",
        "| none | deterministic | 1/1 (0/0) | 0/0 | 0/1 | 0/1 |",
    ]
    # The exp2 per-arm table and failure list are still printed.
    assert any(
        line.startswith("| model | arm | trials | score pass (all) | pass by seed")
        for line in lines
    )
    assert "| fake-a | F01-r1-single_call | 20261009 | crash/failed: no plan |" in lines
