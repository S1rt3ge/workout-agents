"""Experiment H in analysis/analyze.py: own labels (never D/E) and the MedGemma-vs-Gemma table."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "analysis"))

import analyze  # noqa: E402


def row(case, arm, passed, error=None):
    failure = {"agent": "plan", "event": "llm_failure", "payload": {"error": error}}
    events = [failure] if error else []
    return {
        "trial_id": f"{case}-r1-{arm}",
        "arm": arm,
        "case_id": case,
        "repeat": 1,
        "generation_status": "completed" if passed else "failed",
        "calls": [{"http_status": 200}],
        "latency_seconds": 10.0,
        "inference": {"http_calls": 1, "prompt_tokens": 100, "output_tokens": 50},
        "plan": {} if passed else None,
        "metrics": {"technical_pass": passed, "passed_checks": 9 if passed else 0},
        "events": events,
        "llm_failure_events": len(events),
    }


def write(path, rows):
    path.mkdir(parents=True)
    (path / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(path)


def test_h_inputs_get_h_labels_and_a_paired_model_table(tmp_path):
    med = write(
        tmp_path / "med", [row("N01", "single_call", True), row("N02", "single_call", True)]
    )
    gem = write(
        tmp_path / "gem",
        [
            row("N01", "single_call", True),
            row("N02", "single_call", False, "Expecting value: line 1 column 1 (char 0)"),
        ],
    )
    out = tmp_path / "out"
    analyze.main(["--h-med-orig12", med, "--h-gem-orig12", gem, "--out-dir", str(out)])
    md = (out / "tables.md").read_text()
    assert "### Experiment H-MedGemma" in md and "### Experiment H-Gemma" in md
    assert "Experiment D" not in md and "Experiment E" not in md
    assert "| single_call | technical pass | 2/2 | 1/2 | 1 / 1 / 0 / 0 |" in md
    assert "| single_call | Gemma | 2 | 1 | 1 / 0 / 0 / 0 | 1 | 10.0 |" in md
    tables = json.loads((out / "tables.json").read_text())
    assert tables["h"]["orig12"]["single_call"]["technical pass"]["wins"] == 1


def test_failure_kinds():
    assert analyze.failure_kind("Expecting value: line 1 column 1 (char 0)") == "json"
    assert analyze.failure_kind("1 validation error for PlanOutput\nfield required") == "schema"
    assert analyze.failure_kind("ReadTimeout") == "no answer"


def test_timing_excludes_paused_gpu0_trials(tmp_path):
    """GPU0 trials (build2, 2026-12-12) may include governor pauses: not a timing."""
    gpu1 = row("N01", "single_call", True)
    gpu1["host_card"] = {"index": 1, "timing_may_include_pauses": False}
    gpu0 = row("N02", "single_call", True)
    gpu0["latency_seconds"] = 500.0
    gpu0["host_card"] = {"index": 0, "timing_may_include_pauses": True}
    med = write(tmp_path / "med", [gpu1, gpu0])
    gem = write(tmp_path / "gem", [row("N01", "single_call", True)])
    out = tmp_path / "out"
    analyze.main(["--h-med-orig12", med, "--h-gem-orig12", gem, "--out-dir", str(out)])
    md = (out / "tables.md").read_text()
    assert "| single_call | MedGemma | 2 | 0 | 0 / 0 / 0 / 0 | 0 | 10.0 |" in md
    tables = json.loads((out / "tables.json").read_text())
    s = tables["orig12"]["H-MedGemma"]["single_call"]
    assert (s["latency_median_s"], s["latency_max_s"], s["timed_trials"]) == (10.0, 10.0, 1)


def test_h2_and_h4b_inputs_get_their_own_labels_and_pair_tables(tmp_path):
    """H2 (MedGemma 2 26B-A4B vs Gemma 4 26B-A4B), H4B (MedGemma 4B vs Gemma 3 4B), 2026-12-12."""
    rows = [row("N01", "single_call", True)]
    args = []
    for flag in ("h2-med", "h2-gem", "h4b-med", "h4b-gem"):
        args += [f"--{flag}-orig12", write(tmp_path / flag, rows)]
    out = tmp_path / "out"
    analyze.main([*args, "--out-dir", str(out)])
    md = (out / "tables.md").read_text()
    for label in ("H2-MedGemma2", "H2-Gemma4", "H4B-MedGemma", "H4B-Gemma"):
        assert f"### Experiment {label}" in md
    assert "Experiment H-MedGemma" not in md and "Experiment D" not in md
    assert "Experiment H2: MedGemma 2 26B-A4B vs Gemma 4 26B-A4B" in md
    assert "Experiment H4B: MedGemma 4B vs Gemma 3 4B" in md
    assert "| single_call | MedGemma 2 | 1 | 0 | 0 / 0 / 0 / 0 | 0 | 10.0 |" in md
    assert "| single_call | Gemma 3 4B | 1 | 0 | 0 / 0 / 0 / 0 | 0 | 10.0 |" in md
    tables = json.loads((out / "tables.json").read_text())
    assert tables["h2"]["orig12"]["single_call"]["technical pass"]["ties"] == 1
    assert tables["h4b"]["orig12"]["single_call"]["technical pass"]["ties"] == 1
    assert tables["h"] == {}
