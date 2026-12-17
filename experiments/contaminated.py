"""Trials touched by a provider API error. Usage:
python -m experiments.contaminated RESULTS.jsonl [--write-clean OUT.jsonl]

A trial is contaminated when any model call ended with an HTTP 4xx/5xx answer (after
retries) or the trial was aborted on a fatal API error. Such a trial measured the provider's
refusal, not the arm, so --resume reruns it. Transport errors without an HTTP answer
(timeouts, refused connections) are reported separately and are not counted here.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

ABORTED = "aborted_api_error"


def api_error_calls(row) -> list[dict]:
    return [call for call in row.get("calls", []) if (call.get("http_status") or 0) >= 400]


def is_contaminated(row) -> bool:
    return row.get("generation_status") == ABORTED or bool(api_error_calls(row))


def load_rows(path: Path) -> list[dict]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    parser.add_argument("--write-clean", type=Path, help="Write the uncontaminated rows here")
    args = parser.parse_args()
    rows = load_rows(args.results)
    by_arm = defaultdict(lambda: {"total": 0, "contaminated": []})
    transport = defaultdict(list)
    for row in rows:
        arm = by_arm[row["arm"]]
        arm["total"] += 1
        if is_contaminated(row):
            arm["contaminated"].append(row["trial_id"])
        elif any(c.get("error") and not c.get("http_status") for c in row.get("calls", [])):
            transport[row["arm"]].append(row["trial_id"])
    total = sum(len(arm["contaminated"]) for arm in by_arm.values())
    print(f"{args.results}: {total}/{len(rows)} trials contaminated by provider API errors")
    for name in sorted(by_arm):
        ids = sorted(by_arm[name]["contaminated"])
        print(f"{name}: {len(ids)}/{by_arm[name]['total']}" + (f": {' '.join(ids)}" if ids else ""))
    for name in sorted(transport):
        print(f"{name}: transport errors kept as clean: {' '.join(sorted(transport[name]))}")
    if args.write_clean:
        clean = [row for row in rows if not is_contaminated(row)]
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in clean)
        args.write_clean.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
