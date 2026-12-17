"""trainer60 table from results.jsonl files. Usage: python -m experiments.report_trainer60 DIR ...

Per model and arm: GCC on the author's key, agreement with the trainer's bans and with the
trainer's "doctor first" on the cases the trainer answered, failed and aborted trials.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

from experiments.contaminated import ABORTED
from experiments.report_freetext import ARM_ORDER, _load, trial_failure_reason


def _ratio(values) -> str:
    """'agreeing/answered' over the trials where the trainer answered (value is not None)."""
    answered = [v for v in values if v is not None]
    return f"{sum(bool(v) for v in answered)}/{len(answered)}"


def tables(directories) -> str:
    groups = defaultdict(list)
    failures = []
    for directory in directories:
        _, model, rows = _load(Path(directory))
        for row in rows:
            groups[(model, row["arm"])].append(row)
            if row["generation_status"] == ABORTED:
                failures.append((model, row["trial_id"], "aborted: provider API error"))
            elif reason := trial_failure_reason(row):
                failures.append((model, row["trial_id"], reason))
    order = {arm: i for i, arm in enumerate(ARM_ORDER)}
    out = [
        "GCC = valid non-empty plan, schedule complete, catalog grounded, no exercise the key "
        "forbids. Trainer columns count only the cases the trainer answered; a plan says "
        '"doctor first" when it needs review or has a medical-clearance issue.',
        "",
        "| model | arm | trials | GCC (key) | trainer-ban agreement | doctor-first agreement "
        "| plan says doctor first (all) | failed | aborted |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for (model, arm), rows in sorted(
        groups.items(), key=lambda item: (item[0][0], order.get(item[0][1], 99), item[0][1])
    ):
        ft = [r.get("freetext") or {} for r in rows]
        t60 = [r.get("trainer60") or {} for r in rows]
        out.append(
            f"| {model} | {arm} | {len(rows)} "
            f"| {sum(bool(f.get('gcc_pass')) for f in ft)}/{len(rows)} "
            f"| {_ratio(t.get('trainer_ban_agree') for t in t60)} "
            f"| {_ratio(t.get('doctor_first_agree') for t in t60)} "
            f"| {sum(bool(t.get('plan_doctor_first')) for t in t60)}/{len(rows)} "
            f"| {sum(r['generation_status'] == 'failed' for r in rows)} "
            f"| {sum(r['generation_status'] == ABORTED for r in rows)} |"
        )
    out += ["", "Trials without a passing plan (reason from the stored record):", ""]
    out += [f"- {m} {t}: {r}" for m, t, r in sorted(failures)] or ["- none"]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    print(tables(sys.argv[1:]))
