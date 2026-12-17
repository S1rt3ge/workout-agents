"""Assert-based check of analyze.py's same-card timing rule (PLAN_H «Single card»). Run on build2:
python3 analysis/check_same_card.py   (exit 0 and "PASS" when the rule holds)

Twins H2 orig12: profile N01 ran on card A for MedGemma 2 and card B for Gemma 4 (cross-card),
N02 on card A for both. Timing must use N02 only; pass/fail must use both profiles.
"""

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import analyze  # noqa: E402


def row(case, card, latency, passed):
    return {
        "trial_id": f"{case}-r1-single_call", "case_id": case, "arm": "single_call", "repeat": 1,
        "generation_status": "completed" if passed else "failed", "latency_seconds": latency,
        "metrics": {"technical_pass": passed, "passed_checks": 9 if passed else 0}, "plan": {},
        "inference": {"http_calls": 1}, "calls": [], "events": [],
        "host_card": {"uuid": card, "timing_may_include_pauses": False},
    }


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    for name, rows in {
        "med": [row("N01", "A", 1000.0, False), row("N02", "A", 10.0, True)],
        "gem": [row("N01", "B", 2000.0, True), row("N02", "A", 20.0, True)],
    }.items():
        (tmp / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    analyze.main(["--code-dir", str(HERE.parent), "--h2-med-orig12", str(tmp / "med.jsonl"),
                  "--h2-gem-orig12", str(tmp / "gem.jsonl"), "--out-dir", str(tmp / "out")])
    out = json.loads((tmp / "out/tables.json").read_text())

med, gem = (out["orig12"][label]["single_call"] for label in ("H2-MedGemma2", "H2-Gemma4"))
assert (med["latency_median_s"], gem["latency_median_s"]) == (10.0, 20.0), (med, gem)
assert (med["timed_trials"], gem["timed_trials"]) == (1, 1), (med, gem)
assert (med["technical_pass"], med["n"], gem["technical_pass"], gem["n"]) == (1, 2, 2, 2)
print("PASS")
