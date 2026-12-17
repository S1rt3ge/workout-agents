"""Assert-based check: a trial whose model call ended in a transport error to the model server (ConnectError etc.,
no HTTP answer) is excluded and counted like a provider HTTP error; a call that recovered on retry is not.
Run on build2: python3 analysis/check_transport.py   (exit 0 and "PASS" when the rule holds)
"""

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import analyze  # noqa: E402


def row(trial, calls):
    return {
        "trial_id": trial, "case_id": trial[:3], "arm": "single_call", "repeat": int(trial[5]),
        "generation_status": "failed", "latency_seconds": 1.0,
        "metrics": {"technical_pass": False, "passed_checks": 0}, "plan": None,
        "inference": {"http_calls": len(calls)}, "calls": calls, "events": [],
    }


retried = {"retries": [{"attempt": 1, "error": "ConnectError: All connection attempts failed"}], "success": True}
rows = [
    row("S02-r1-single_call", [{"success": False, "error": "ConnectError: All connection attempts failed"}]),
    row("S02-r2-single_call", [{"success": False, "error": "RemoteProtocolError: Server disconnected"}]),
    row("S02-r3-single_call", [retried]),
    row("S03-r1-single_call", [{"success": True}]),
]
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    (tmp / "r.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    analyze.main(["--code-dir", str(HERE.parent), "--h-gem-orig12", str(tmp / "r.jsonl"),
                  "--out-dir", str(tmp / "out")])
    out = json.loads((tmp / "out/tables.json").read_text())

prov = out["provenance"]["h_gem_orig12"]
assert out["orig12"]["H-Gemma"]["single_call"]["n"] == 2, out["orig12"]["H-Gemma"]["single_call"]["n"]
assert prov["excluded"] == ["S02-r1-single_call", "S02-r2-single_call"], prov["excluded"]
assert prov["excluded_transport"] == ["S02-r1-single_call", "S02-r2-single_call"], prov.get("excluded_transport")
print("PASS")
