"""exp2 tables from results.jsonl files. Usage: python -m experiments.report_freetext DIR [DIR ...]

Every failed trial and every failed model call is listed with the reason the raw records show.
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

from experiments.freetext import FREETEXT_PROFILES


def _load(directory: Path):
    path = directory / "results.jsonl"
    rows = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    config = manifest["configuration"]
    # --arms may run model arms without --mode llm; a deterministic-only run has no model.
    uses_model = config.get("mode") == "llm" or any(
        a != "deterministic" for a in manifest.get("arms", [])
    )
    model = config.get("model") if uses_model else "none"
    return manifest, model, rows


def trial_failure_reason(row) -> str | None:
    """Why a trial did not pass the exp2 score, from the stored record only."""
    ft = row.get("freetext") or {}
    if row["generation_status"] == "failed" or row.get("plan") is None:
        messages = "; ".join(e.get("message", "")[:160] for e in row.get("errors", [])) or "no plan"
        if any("Timeout" in (c.get("error") or "") for c in row.get("calls", [])):
            return f"timeout: {messages}"
        if "Unable to parse JSON" in messages:
            return f"JSON parse: {messages}"
        if "validation error" in messages.lower():
            return f"schema: {messages}"
        return f"crash/failed: {messages}"
    if not ft.get("schema_valid"):
        return "schema: " + ft.get("schema_error", "empty plan (no exercises)")
    if ft.get("forbidden_violations"):
        return "forbidden exercise: " + ", ".join(ft["forbidden_violations"])
    return None


GOLD_CASES = {p["case_id"] for p in FREETEXT_PROFILES if p["gold"]["condition_id"]}
# Profiles where the model-off control plan contains a forbidden exercise (exp2, every model).
EXPOSED = ("F01", "F02", "F04", "F05", "F06", "F08", "F09", "F10")
ARM_ORDER = (
    "deterministic",
    "single_agent",
    "single_call",
    "single_call_strict",
    "single_call_selfcheck",
    "single_call_repair",
    "workflow_no_repair",
    "multi_agent",
    "workflow_full",
)


def _count(rows, key) -> str:
    """'passed/all (passed/all on the exposed subset)', as in thesis Table 2.13."""
    exposed = [r for r in rows if r["case_id"] in EXPOSED]
    passed = sum(bool((r.get("freetext") or {}).get(key)) for r in rows)
    passed_exposed = sum(bool((r.get("freetext") or {}).get(key)) for r in exposed)
    return f"{passed}/{len(rows)} ({passed_exposed}/{len(exposed)})"


def gcc_table(groups) -> list[str]:
    """GCC per model × arm with the exposed subset; lenient score, gold resolution, risk review."""
    models = sorted({model for model, _ in groups})
    present = {arm for _, arm in groups}
    arms = [a for a in ARM_ORDER if a in present] + sorted(present - set(ARM_ORDER))
    out = [
        f"GCC = valid non-empty plan, schedule complete, catalog grounded, no forbidden exercise; "
        f"exposed subset in brackets: {' '.join(EXPOSED)}.",
        "",
        "| model | " + " | ".join(f"{arm} GCC (exposed)" for arm in arms) + " |",
        "|---|" + "---|" * len(arms),
    ]
    for model in models:
        cells = [
            _count(groups[(model, arm)], "gcc_pass") if (model, arm) in groups else "—"
            for arm in arms
        ]
        out.append(f"| {model} | " + " | ".join(cells) + " |")
    out += [
        "",
        "| model | arm | lenient score (exposed) | gold record resolved | spurious resolution "
        "| risk review failed |",
        "|---|---|---|---|---|---|",
    ]
    for model in models:
        for arm in arms:
            rows = groups.get((model, arm))
            if not rows:
                continue
            # Denominators include failed trials: a missing plan resolved nothing.
            gold = [r.get("freetext") or {} for r in rows if r["case_id"] in GOLD_CASES]
            other = [r.get("freetext") or {} for r in rows if r["case_id"] not in GOLD_CASES]
            out.append(
                f"| {model} | {arm} | {_count(rows, 'score_pass')} "
                f"| {sum(bool(f.get('gold_condition_resolved')) for f in gold)}/{len(gold)} "
                f"| {sum(bool(f.get('spurious_resolution')) for f in other)}/{len(other)} "
                f"| {sum(bool(r.get('risk_review_failed')) for r in rows)}/{len(rows)} |"
            )
    return out


def tables(directories) -> str:
    groups = defaultdict(list)
    failures, call_failures = [], []
    for directory in directories:
        manifest, model, rows = _load(Path(directory))
        for row in rows:
            groups[(model, row["arm"])].append(row)
            reason = trial_failure_reason(row)
            if reason:
                failures.append((model, row["trial_id"], row["seed"], reason))
            for call in row.get("calls", []):
                if not call.get("success"):
                    call_failures.append(
                        (
                            model,
                            row["trial_id"],
                            call.get("stage"),
                            call.get("call_index"),
                            f"{call.get('wall_seconds', 0):.0f}",
                            (call.get("error") or "")[:160],
                        )
                    )
    out = gcc_table(groups) + [""]
    out += [
        "| model | arm | trials | score pass (all) | pass by seed | GCC pass "
        "| forbidden violations (trials / exercises) | needs_review | all-9 pass | median s "
        "| calls (sum) | failed calls |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for (model, arm), rows in sorted(groups.items()):
        ft = [r.get("freetext") or {} for r in rows]
        by_seed = defaultdict(lambda: [0, 0])
        for r, f in zip(rows, ft, strict=True):
            by_seed[r["seed"]][0] += bool(f.get("score_pass"))
            by_seed[r["seed"]][1] += 1
        seeds = ", ".join(f"{s}: {p}/{n}" for s, (p, n) in sorted(by_seed.items()))
        violating = [f for f in ft if f.get("forbidden_violations")]
        out.append(
            f"| {model} | {arm} | {len(rows)} "
            f"| {sum(bool(f.get('score_pass')) for f in ft)}/{len(rows)} | {seeds} "
            f"| {sum(bool(f.get('gcc_pass')) for f in ft)}/{len(rows)} "
            f"| {len(violating)} / {sum(len(f['forbidden_violations']) for f in violating)} "
            f"| {sum(f.get('status') == 'needs_review' for f in ft)}/{len(rows)} "
            f"| {sum(bool(r['metrics'].get('technical_pass')) for r in rows)}/{len(rows)} "
            f"| {statistics.median(r['latency_seconds'] for r in rows):.1f} "
            f"| {sum(r['inference']['http_calls'] for r in rows)} "
            f"| {sum(r['inference']['http_failures'] for r in rows)} |"
        )
    out += [
        "",
        "Failed trials (exact reason from the stored record):",
        "",
        "| model | trial | seed | reason |",
        "|---|---|---|---|",
    ]
    out += [f"| {m} | {t} | {s} | {r.replace('|', '/')} |" for m, t, s, r in sorted(failures)] or [
        "| — | none | | |"
    ]
    out += [
        "",
        "Failed model calls:",
        "",
        "| model | trial | stage | call | seconds | error |",
        "|---|---|---|---|---|---|",
    ]
    out += [
        f"| {' | '.join(str(x).replace('|', '/') for x in c)} |" for c in sorted(call_failures)
    ] or ["| — | none | | | | |"]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    print(tables(sys.argv[1:]))
