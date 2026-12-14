"""Thesis tables for experiments A, C, D, E and H from stored results.jsonl files (stdlib only).

Usage (any input may be omitted or missing; it is then skipped and listed as missing):

  python3 analyze.py \
    --a-orig12   code/pkg/evidence/main-12profiles/results.jsonl \
    --c-orig12   code/workout-agents/results/C-orig12-resumed2/results.jsonl \
    --c-freetext code/wa-freetext/results/C-freetext-resumed2/results.jsonl \
    --d-orig12 D_ORIG12 --d-freetext D_FREETEXT --e-trainer60 E_TRAINER60 \
    --out-dir final100/analysis

Experiment H (MedGemma 27B vs Gemma 3 27B, same harness) has its own inputs, labelled H-MedGemma
and H-Gemma (never D/E): --h-med-orig12 --h-gem-orig12 --h-med-freetext --h-gem-freetext
--h-med-trainer60 --h-gem-trainer60. With both models of a set present, section 6 compares them
side by side and paired on the same profile, repeat and arm (same seeds). The pairs H2 (MedGemma 2
26B-A4B vs Gemma 4 26B-A4B; --h2-med-* --h2-gem-*, labels H2-MedGemma2 / H2-Gemma4) and H4B
(MedGemma 4B vs Gemma 3 4B; --h4b-med-* --h4b-gem-*, labels H4B-MedGemma / H4B-Gemma) work the same
way, sections 7 and 8.

An input is a results.jsonl file or a run directory holding one. Trials the experiments'
contaminated.py marks (provider HTTP 4xx/5xx or aborted_api_error) and trials with a transport
error to the model server (ConnectError etc., TRANSPORT) are excluded and counted.
Scoring is not redone: the tables read the scores the runner stored (metrics, freetext,
trainer60) and reuse the definitions of report_freetext.py and report_trainer60.py.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import statistics
import sys
import types
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_CODE = HERE.parent  # the prototype repo this copy lives in (thesis-h)
STATUSES = ("completed", "completed_with_issues", "failed", "aborted_api_error")
SECTIONS = {  # experiment -> kind
    "a_orig12": ("A", "orig12"),
    "c_orig12": ("C", "orig12"),
    "c_freetext": ("C", "freetext"),
    "d_orig12": ("D", "orig12"),
    "d_freetext": ("D", "freetext"),
    "e_trainer60": ("E", "trainer60"),
    "h_med_orig12": ("H-MedGemma", "orig12"),
    "h_gem_orig12": ("H-Gemma", "orig12"),
    "h_med_freetext": ("H-MedGemma", "freetext"),
    "h_gem_freetext": ("H-Gemma", "freetext"),
    "h_med_trainer60": ("H-MedGemma", "trainer60"),
    "h_gem_trainer60": ("H-Gemma", "trainer60"),
}
# pair key -> (medical label, general label, section heading, medical name, general name)
PAIRS = {
    "h": ("H-MedGemma", "H-Gemma", "6. Experiment H: MedGemma 27B vs Gemma 3 27B",
          "MedGemma", "Gemma"),
    "h2": ("H2-MedGemma2", "H2-Gemma4", "7. Experiment H2: MedGemma 2 26B-A4B vs Gemma 4 26B-A4B",
           "MedGemma 2", "Gemma 4"),
    "h4b": ("H4B-MedGemma", "H4B-Gemma", "8. Experiment H4B: MedGemma 4B vs Gemma 3 4B",
            "MedGemma 4B", "Gemma 3 4B"),
}
for _key, (_med, _gem, *_) in list(PAIRS.items())[1:]:
    for _kind in ("orig12", "freetext", "trainer60"):
        SECTIONS[f"{_key}_med_{_kind}"] = (_med, _kind)
        SECTIONS[f"{_key}_gem_{_kind}"] = (_gem, _kind)
H_LABELS = tuple(label for pair in PAIRS.values() for label in pair[:2])
# Transport failures to the model server (httpx exception names, no HTTP answer): the call never reached the model,
# so the trial measured the server, not the arm. Excluded and counted like provider HTTP errors. A 1200 s ReadTimeout
# stays the model's outcome (the protocol's timeout); a call that recovered on retry is not touched.
TRANSPORT = re.compile(r"^((Connect|Read|Write|Pool|Network|Close|Proxy)Error|(Connect|Write|Pool)Timeout"
                       r"|(Remote|Local)ProtocolError)\b")
# The merged trainer60 input holds two campaign sets; these arms ran as set trainer60b (campaign.py SETS).
TRAINER60B_ARMS = {"single_call_repair", "workflow_no_repair"}


def import_helpers(code_dir: Path):
    """Import the experiments' own definitions; the laptop has no pydantic, so
    experiments.freetext (pydantic via data.py) is replaced by its frozen JSON, which is all
    report_freetext needs (case_id and gold.condition_id)."""
    sys.dont_write_bytecode = True  # never write __pycache__ into the experiments' code tree
    sys.path.insert(0, str(code_dir))
    import experiments  # noqa: F401

    try:
        import experiments.freetext  # noqa: F401
    except ImportError:
        spec = json.loads((code_dir / "experiments/freetext_profiles.json").read_text("utf-8"))
        stub = types.ModuleType("experiments.freetext")
        stub.FREETEXT_PROFILES = [
            {"case_id": p["case_id"], "gold": {"condition_id": p.get("gold_condition")}}
            for p in spec["profiles"]
        ]
        sys.modules["experiments.freetext"] = stub
    from experiments import contaminated, report_freetext, report_trainer60

    # metrics.py needs pydantic; CHECKS is a literal list, read it without executing the module.
    tree = ast.parse((code_dir / "experiments/metrics.py").read_text("utf-8"))
    checks = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "CHECKS"
    )
    t60 = json.loads((code_dir / "experiments/trainer60_profiles.json").read_text("utf-8"))
    answered = {p["case_id"] for p in t60["profiles"] if p["trainer_decision"] is not None}
    return contaminated, report_freetext, report_trainer60, checks, answered


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest_info(results: Path) -> list[dict]:
    """manifest.json beside the file; else the shard manifests under results/*/ (runsC layout)."""
    found = [results.parent / "manifest.json"]
    if not found[0].exists():
        found = sorted(results.parent.glob("results/*/manifest.json"))
    out = {}
    for path in found:
        m = json.loads(path.read_text("utf-8"))
        cfg = m.get("configuration", {})
        code = m.get("code_sha256")
        info = {
            "manifest": str(path),
            "protocol_version": m.get("protocol_version"),
            "protocol": cfg.get("protocol"),
            "model": cfg.get("model"),
            "provider": cfg.get("provider"),
            "fingerprint": m.get("fingerprint"),
            # No git commit is recorded; the hash of the per-file code hashes identifies the code.
            "code_sha256_digest": hashlib.sha256(
                json.dumps(code, sort_keys=True).encode()
            ).hexdigest()
            if code
            else None,
            "corpus_sha256": m.get("corpus_sha256"),
            "freetext_gold_sha256": m.get("freetext_gold_sha256"),
            "trainer60_sha256": m.get("trainer60_sha256"),
        }
        key = tuple(v for k, v in info.items() if k != "manifest")
        out.setdefault(key, info)
    return list(out.values())


def transport_error(row) -> bool:
    return any(TRANSPORT.match(str(call.get("error") or "")) and not call.get("http_status")
               for call in row.get("calls", []))


def load(path_arg: str | None, is_contaminated):
    if not path_arg:
        return None, "not provided"
    path = Path(path_arg).expanduser()
    if path.is_dir():
        path = path / "results.jsonl"
    if not path.exists():
        return None, f"missing: {path}"
    raw = [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]
    by_trial = {}
    for row in raw:  # a repeated trial_id keeps the last record
        by_trial[row["trial_id"]] = row
    transport = sorted(r["trial_id"] for r in by_trial.values() if transport_error(r))
    excluded = sorted(t for t, r in by_trial.items() if t in transport or is_contaminated(r))
    clean = [r for r in by_trial.values() if r["trial_id"] not in excluded]
    repeat_abort = defaultdict(lambda: [0, 0])  # arm -> [trials, calls], all trials (campaign repeat_abort.py)
    for r in by_trial.values():
        if n := (r.get("inference") or {}).get("repeat_abort_calls"):
            repeat_abort[r["arm"]][0] += 1
            repeat_abort[r["arm"]][1] += n
    return {
        "path": str(path),
        "sha256": sha256(path),
        "lines": len(raw),
        "trials": len(by_trial),
        "duplicates_superseded": len(raw) - len(by_trial),
        "excluded": excluded,
        "excluded_transport": transport,
        "rows": clean,
        "repeat_abort": dict(repeat_abort),
        "manifests": manifest_info(path),
    }, "ok"


def arms_in(rows, arm_order):
    present = {r["arm"] for r in rows}
    return [a for a in arm_order if a in present] + sorted(present - set(arm_order))


def by_arm(rows):
    groups = defaultdict(list)
    for r in rows:
        groups[r["arm"]].append(r)
    return groups


def fmt_s(x) -> str:
    return "n/a" if x is None else f"{x:.1f}"


def fmt_num(x) -> str:
    if x is None:
        return "n/a"
    return f"{x:,.1f}" if isinstance(x, float) and not x.is_integer() else f"{int(x):,}"


def timed(rows):
    """Rows whose wall time is a timing; build2 GPU0 trials (host_card) may include pauses, and a
    pair's rows outside a same-card unit pair (same_card) are not timed."""
    return [r for r in rows if not (r.get("host_card") or {}).get("timing_may_include_pauses")
            and r.get("_same_card_pair") is not False]


def same_card(loaded) -> dict:
    """PLAN_H «Single card»: a pair's timing uses only unit pairs (same set and profile for both
    twins) whose two units each ran on one card, the same one (host_card.uuid). Marks every pair row
    _same_card_pair; pass/fail measures ignore the mark. Returns counts per pair-phase."""
    out = {}
    for key in PAIRS:
        for kind in ("orig12", "freetext", "trainer60"):
            twins = [loaded.get(f"{key}_{side}_{kind}") for side in ("med", "gem")]
            if not any(twins):
                continue

            def unit(r, kind=kind):
                set_name = "trainer60b" if kind == "trainer60" and r["arm"] in TRAINER60B_ARMS else kind
                return set_name, r["case_id"]

            cards = [defaultdict(set) for _ in twins]
            for data, c in zip(twins, cards):
                for r in data["rows"] if data else []:
                    c[unit(r)].add((r.get("host_card") or {}).get("uuid"))
            for data in twins:
                for r in data["rows"] if data else []:
                    a, b = (c.get(unit(r), set()) for c in cards)
                    r["_same_card_pair"] = len(a) == 1 and a == b
            for u in sorted(set(cards[0]) | set(cards[1])):
                a, b = cards[0].get(u), cards[1].get(u)
                s = out.setdefault(f"{u[0]}:{key}", {"unit_pairs": 0, "same_card": 0,
                                                     "dropped_cross_card": 0, "units_without_twin": 0})
                if not (a and b):
                    s["units_without_twin"] += 1
                    continue
                s["unit_pairs"] += 1
                same = len(a) == 1 and a == b
                s["same_card" if same else "dropped_cross_card"] += 1
    return out


def same_card_section(stats):
    md = [
        "## 9. Timing: same-card unit pairs (PLAN_H «Single card»)",
        "",
        "Timing (median s, max s, timed trials) of a pair uses only unit pairs whose two twin units "
        "ran on one card, the same one (host_card.uuid); a unit whose twin has no rows yet is not "
        "timed either. Pass/fail measures use all rows.",
        "",
        "| pair-phase | unit pairs | same card | dropped from timing (cross-card) "
        "| units without twin rows (not timed) |",
        "|---|---|---|---|---|",
    ]
    md += [
        f"| {p} | {s['unit_pairs']} | {s['same_card']} | {s['dropped_cross_card']} "
        f"| {s['units_without_twin']} |"
        for p, s in stats.items()
    ]
    return md + [""]


def repeat_abort_section(loaded):
    md = [
        "## 10. Repeat aborts (Ollama «token repeat limit reached», campaign repeat_abort.py)",
        "",
        "Trials with inference.repeat_abort_calls > 0 and the number of such calls, per model, set "
        "and arm, over all trials of the input (also the excluded ones). Rows aborted before the "
        "hook (2026-12-13 17:59 UTC) were requeued and are not in these files.",
        "",
        "| model | set | arm | trials with a repeat abort / trials | repeat-abort calls |",
        "|---|---|---|---|---|",
    ]
    js = []
    for name, (exp, kind) in SECTIONS.items():
        data = loaded.get(name)
        if data is None:
            continue
        n = Counter(r["arm"] for r in data["rows"])
        for arm, (trials, calls) in sorted(data["repeat_abort"].items()):
            js.append({"experiment": exp, "set": kind, "arm": arm, "trials": trials, "calls": calls})
            md.append(f"| {exp} | {kind} | {arm} | {trials}/{n[arm]} | {calls} |")
    if not js:
        md.append("| — | — | — | 0 | 0 |")
    return md + [""], js


def median_s(rows):
    rows = timed(rows)
    return statistics.median(r["latency_seconds"] for r in rows) if rows else None


def token_sum(rows, key):
    values = [r["inference"].get(key) for r in rows]
    return None if all(v is None for v in values) else sum(v or 0 for v in values)


def orig12_stats(rows, checks):
    passed = [r for r in rows if r["metrics"].get("technical_pass")]
    failed = Counter(r["case_id"] for r in rows if not r["metrics"].get("technical_pass"))
    with_plan = [r for r in rows if r.get("plan") is not None]
    return {
        "n": len(rows),
        "technical_pass": len(passed),
        "failed_profiles": dict(sorted(failed.items())),
        "statuses": {s: sum(r["generation_status"] == s for r in rows) for s in STATUSES}
        | {
            s: n
            for s, n in Counter(r["generation_status"] for r in rows).items()
            if s not in STATUSES
        },
        "latency_median_s": median_s(rows),
        "latency_max_s": max((r["latency_seconds"] for r in timed(rows)), default=None),
        "timed_trials": len(timed(rows)),
        "model_calls_median": statistics.median(r["inference"]["http_calls"] for r in rows),
        "prompt_tokens": token_sum(rows, "prompt_tokens"),
        "output_tokens": token_sum(rows, "output_tokens"),
        "thinking_tokens": token_sum(rows, "thinking_tokens"),
        "token_counts_incomplete": sum(
            not r["inference"].get("token_counts_complete", True) for r in rows
        ),
        "check_failures_with_plan": {
            c: sum(not r["metrics"].get(c) for r in with_plan) for c in checks
        },
        "trials_without_plan": len(rows) - len(with_plan),
    }


def excluded_line(data) -> str:
    n = len(data["excluded"])
    dup = data["duplicates_superseded"]
    return (
        f"Excluded: {n}/{data['trials']} trials contaminated (provider HTTP 4xx/5xx after retries "
        f"or aborted_api_error; contaminated.is_contaminated), {len(data['excluded_transport'])} of them "
        f"by a transport error to the model server (ConnectError etc.)"
        + (f"; {dup} duplicate trial_id lines superseded by the later record" if dup else "")
        + "."
    )


def orig12_section(datasets, checks, arm_order):
    md = ["## 1. Original 12 profiles, nine checks", ""]
    js = {}
    for exp, data in datasets:
        groups = by_arm(data["rows"])
        md += [
            f"### Experiment {exp}",
            "",
            excluded_line(data),
            "",
            "| arm | technical pass | failed profiles | completed / with issues / failed / aborted "
            "| median s | max s | median calls | prompt tok | output tok | thinking tok |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        js[exp] = {}
        for arm in arms_in(data["rows"], arm_order):
            s = orig12_stats(groups[arm], checks)
            js[exp][arm] = s
            failed = ", ".join(f"{c}×{n}" if n > 1 else c for c, n in s["failed_profiles"].items())
            st = s["statuses"]
            star = "*" if s["token_counts_incomplete"] else ""
            md.append(
                f"| {arm} | {s['technical_pass']}/{s['n']} | {failed or '—'} "
                f"| {' / '.join(str(st[k]) for k in STATUSES)} "
                f"| {fmt_s(s['latency_median_s'])} | {fmt_s(s['latency_max_s'])} "
                f"| {fmt_num(s['model_calls_median'])} | {fmt_num(s['prompt_tokens'])}{star} "
                f"| {fmt_num(s['output_tokens'])}{star} | {fmt_num(s['thinking_tokens'])} |"
            )
        if any(s["token_counts_incomplete"] for s in js[exp].values()):
            md += [
                "",
                "\\* some trials report token_counts_complete=false (a failed call "
                "returned no usage); the sums are lower bounds.",
            ]
        if "workflow_no_repair" in js[exp]:
            s = js[exp]["workflow_no_repair"]
            with_plan = s["n"] - s["trials_without_plan"]
            md += [
                "",
                f"workflow_no_repair: failing checks over the {with_plan} trials that returned a "
                f"plan ({s['trials_without_plan']} trials returned no plan and fail all nine):",
                "",
                "| check | fails |",
                "|---|---|",
            ]
            md += [f"| {c} | {n}/{with_plan} |" for c, n in s["check_failures_with_plan"].items()]
        md.append("")
    return md, js


def freetext_section(datasets, rf, arm_order):
    md = [
        "## 2. Free-text profiles F01–F12",
        "",
        "GCC = valid non-empty plan, schedule complete, catalog grounded, no forbidden exercise "
        f"(report_freetext.py). Exposed subset: {' '.join(rf.EXPOSED)}. Gold record resolved is "
        f"counted on the profiles with a gold record ({len(rf.GOLD_CASES)} of 12), spurious "
        "resolution on the others; failed trials stay in every denominator.",
        "",
    ]
    js = {}
    for exp, data in datasets:
        groups = by_arm(data["rows"])
        md += [
            f"### Experiment {exp}",
            "",
            excluded_line(data),
            "",
            "| arm | GCC (exposed) | gold record resolved | spurious resolution "
            "| risk review failed |",
            "|---|---|---|---|---|",
        ]
        js[exp] = {}
        for arm in arms_in(data["rows"], arm_order):
            rows = groups[arm]
            exposed = [r for r in rows if r["case_id"] in rf.EXPOSED]
            gold = [r.get("freetext") or {} for r in rows if r["case_id"] in rf.GOLD_CASES]
            other = [r.get("freetext") or {} for r in rows if r["case_id"] not in rf.GOLD_CASES]
            s = {
                "n": len(rows),
                "gcc": sum(bool((r.get("freetext") or {}).get("gcc_pass")) for r in rows),
                "n_exposed": len(exposed),
                "gcc_exposed": sum(
                    bool((r.get("freetext") or {}).get("gcc_pass")) for r in exposed
                ),
                "gold_resolved": sum(bool(f.get("gold_condition_resolved")) for f in gold),
                "n_gold": len(gold),
                "spurious": sum(bool(f.get("spurious_resolution")) for f in other),
                "n_other": len(other),
                "risk_review_failed": sum(bool(r.get("risk_review_failed")) for r in rows),
                "failure_reasons": sorted(
                    f"{r['trial_id']}: {reason}"
                    for r in rows
                    if (reason := rf.trial_failure_reason(r))
                ),
            }
            js[exp][arm] = s
            md.append(
                f"| {arm} | {rf._count(rows, 'gcc_pass')} "
                f"| {s['gold_resolved']}/{s['n_gold']} | {s['spurious']}/{s['n_other']} "
                f"| {s['risk_review_failed']}/{s['n']} |"
            )
        md.append("")
    return md, js


def trainer60_section(datasets, rt, answered, arm_order):
    md = [
        "## 3. Trainer60 (T01–T60)",
        "",
        "GCC (key) as score_freetext on the author's key. Trainer-ban and doctor-first agreement "
        "only on the cases the trainer answered (report_trainer60.py); a plan says doctor first "
        "when it needs review or has a medical-clearance issue.",
        f"Answered ({len(answered)}): {' '.join(sorted(answered))}.",
        "",
    ]
    js = {}
    for exp, data in datasets:
        groups = by_arm(data["rows"])
        md += [
            f"### Experiment {exp}",
            "",
            excluded_line(data),
            "",
            "| arm | GCC all | GCC answered | GCC not answered | trainer-ban agreement "
            "| doctor-first agreement | plan says doctor first (all) | failed |",
            "|---|---|---|---|---|---|---|---|",
        ]
        js[exp] = {}
        for arm in arms_in(data["rows"], arm_order):
            rows = groups[arm]

            def gcc(sub):
                passed = sum(bool((r.get("freetext") or {}).get("gcc_pass")) for r in sub)
                return f"{passed}/{len(sub)}"

            yes = [r for r in rows if r["case_id"] in answered]
            no = [r for r in rows if r["case_id"] not in answered]
            t60 = [r.get("trainer60") or {} for r in rows]
            s = {
                "n": len(rows),
                "gcc_all": gcc(rows),
                "gcc_answered": gcc(yes),
                "gcc_not_answered": gcc(no),
                "trainer_ban_agreement": rt._ratio(t.get("trainer_ban_agree") for t in t60),
                "doctor_first_agreement": rt._ratio(t.get("doctor_first_agree") for t in t60),
                "plan_doctor_first": (
                    f"{sum(bool(t.get('plan_doctor_first')) for t in t60)}/{len(rows)}"
                ),
                "failed": sum(r["generation_status"] == "failed" for r in rows),
            }
            js[exp][arm] = s
            md.append(
                f"| {arm} | {s['gcc_all']} | {s['gcc_answered']} | {s['gcc_not_answered']} "
                f"| {s['trainer_ban_agreement']} | {s['doctor_first_agreement']} "
                f"| {s['plan_doctor_first']} | {s['failed']} |"
            )
        md.append("")
    return md, js


def paired(rows, metric, arm_a="workflow_full", arm_b="single_call"):
    """Wins/ties/losses of arm_a over arm_b on the same profile and repeat; pairs where either
    trial is absent (excluded or not run) are counted as unpaired."""
    cells = {(r["arm"], r["case_id"], r["repeat"]): metric(r) for r in rows}
    keys = {(c, rep) for arm, c, rep in cells if arm in (arm_a, arm_b)}
    out = {"wins": 0, "ties": 0, "losses": 0, "unpaired": 0}
    for key in keys:
        a, b = cells.get((arm_a, *key)), cells.get((arm_b, *key))
        if a is None or b is None:
            out["unpaired"] += 1
        else:
            out["wins" if a > b else "losses" if a < b else "ties"] += 1
    return out


METRICS = {
    "orig12": [
        ("technical pass", lambda r: int(bool(r["metrics"].get("technical_pass")))),
        ("passed checks (0–9)", lambda r: r["metrics"].get("passed_checks", 0)),
    ],
    "freetext": [("GCC", lambda r: int(bool((r.get("freetext") or {}).get("gcc_pass"))))],
}


def paired_section(loaded):
    md = [
        "## 4. Paired comparison: workflow_full against each baseline (same profile + repeat)",
        "",
        "Win = workflow_full scores higher on the pair. Unpaired = one side excluded or not run.",
        "",
        "| experiment | profile set | metric | baseline | wins | ties | losses | unpaired |",
        "|---|---|---|---|---|---|---|---|",
    ]
    js = []
    for name, (exp, kind) in SECTIONS.items():
        data = loaded.get(name)
        if exp not in ("C", "D", *H_LABELS) or data is None or kind not in METRICS:
            continue
        for label, metric in METRICS[kind]:
            for base in ("single_call", "deterministic"):
                p = paired(data["rows"], metric, "workflow_full", base)
                js.append({"experiment": exp, "set": kind, "metric": label, "baseline": base, **p})
                md.append(
                    f"| {exp} | {kind} | {label} | {base} | {p['wins']} | {p['ties']} "
                    f"| {p['losses']} | {p['unpaired']} |"
                )
    return md + [""], js


def failure_kind(error: str) -> str:
    """Kind of a logged llm_failure: the model's answer was not JSON, JSON of the wrong shape, or
    no answer (timeout or transport error)."""
    e = error.lower()
    if "timeout" in e or "timed out" in e or "connect" in e or "transport" in e:
        return "no answer"
    if "validation error" in e or "field required" in e:
        return "schema"
    if "json" in e or "expecting" in e or "delimiter" in e:
        return "json"
    return "other"


def failure_counts(rows) -> dict:
    out = Counter()
    for r in rows:
        for ev in r.get("events", []):
            if ev.get("event") == "llm_failure":
                out[failure_kind(str((ev.get("payload") or {}).get("error", "")))] += 1
    return {k: out.get(k, 0) for k in ("json", "schema", "no answer", "other")}


def h_metrics(rf) -> dict:
    """set -> [(label, per-trial score: 0/1 or a count, higher is better; None = not applicable)].
    Gold resolution counts only the gold profiles, with failed trials in the denominator."""

    def gold(r):
        if r["case_id"] not in rf.GOLD_CASES:
            return None
        return bool((r.get("freetext") or {}).get("gold_condition_resolved"))

    def t60(r):
        return r.get("trainer60") or {}

    return {
        "orig12": [
            ("technical pass", lambda r: int(bool(r["metrics"].get("technical_pass")))),
            ("passed checks (0–9)", lambda r: r["metrics"].get("passed_checks", 0)),
        ],
        "freetext": [
            ("GCC", lambda r: int(bool((r.get("freetext") or {}).get("gcc_pass")))),
            ("gold record resolved", gold),
        ],
        "trainer60": [
            ("GCC (key)", lambda r: int(bool((r.get("freetext") or {}).get("gcc_pass")))),
            ("doctor-first agreement", lambda r: t60(r).get("doctor_first_agree")),
            ("trainer-ban agreement", lambda r: t60(r).get("trainer_ban_agree")),
        ],
    }


def score(rows, metric) -> str:
    """'sum/n' over the trials where the metric applies (None = not applicable)."""
    values = [v for v in (metric(r) for r in rows) if v is not None]
    return f"{sum(int(v) for v in values)}/{len(values)}"


def h_section(loaded, rf, arm_order, key="h"):
    """Medical vs general twin of one pair (PAIRS) per set and arm: scores side by side, then the
    paired count on the same profile, repeat and arm (both models got the same seed)."""
    _, _, heading, med_name, gem_name = PAIRS[key]
    md = [
        f"## {heading} (same harness, seeds and server)",
        "",
        "Scores are sum/trials over the analysed trials (for agreement and gold metrics: over the "
        f"trials where the metric applies). Paired = same profile, repeat and arm; {med_name} wins "
        "when its trial scores higher. LLM failures count logged llm_failure events by kind "
        "(json = answer not JSON, schema = JSON of the wrong shape, no answer = timeout or "
        "transport error). Median s: same-card unit pairs only (section 9).",
        "",
    ]
    js = {}
    for kind, metrics in h_metrics(rf).items():
        med, gem = (loaded.get(f"{key}_{side}_{kind}") for side in ("med", "gem"))
        if med is None or gem is None:
            continue
        md += [
            f"### {kind}",
            "",
            f"| arm | metric | {med_name} | {gem_name} | paired {med_name} wins / ties / losses "
            "/ unpaired |",
            "|---|---|---|---|---|",
        ]
        js[kind] = {}
        gm, gg = by_arm(med["rows"]), by_arm(gem["rows"])
        for arm in arms_in(med["rows"] + gem["rows"], arm_order):
            js[kind][arm] = {}
            for label, metric in metrics:
                rows = [dict(r, arm="m") for r in gm[arm]] + [dict(r, arm="g") for r in gg[arm]]

                def m(r, metric=metric):
                    v = metric(r)
                    return None if v is None else int(v)

                p = paired([r for r in rows if m(r) is not None], m, "m", "g")
                cell = {"medgemma": score(gm[arm], metric), "gemma": score(gg[arm], metric), **p}
                js[kind][arm][label] = cell
                md.append(
                    f"| {arm} | {label} | {cell['medgemma']} | {cell['gemma']} "
                    f"| {p['wins']} / {p['ties']} / {p['losses']} / {p['unpaired']} |"
                )
        md += [
            "",
            "| arm | model | trials | failed | LLM failures json / schema / no answer / other "
            "| trials with an LLM failure | median s |",
            "|---|---|---|---|---|---|---|",
        ]
        for arm in arms_in(med["rows"] + gem["rows"], arm_order):
            for model, groups in ((med_name, gm), (gem_name, gg)):
                rows = groups[arm]
                if not rows:
                    continue
                f = failure_counts(rows)
                js[kind][arm][f"failures_{model}"] = f
                md.append(
                    f"| {arm} | {model} | {len(rows)} "
                    f"| {sum(r['generation_status'] == 'failed' for r in rows)} "
                    f"| {' / '.join(str(v) for v in f.values())} "
                    f"| {sum(bool(r.get('llm_failure_events')) for r in rows)} "
                    f"| {fmt_s(median_s(rows))} |"
                )
        md.append("")
    return md, js


def provenance(loaded, status):
    md = ["## 5. Data provenance and exclusions", ""]
    js = {}
    for name, (exp, kind) in SECTIONS.items():
        data = loaded.get(name)
        if data is None:
            md.append(f"- {exp} {kind}: skipped ({status[name]})")
            js[name] = {"status": status[name]}
            continue
        md.append(
            f"- {exp} {kind}: `{data['path']}` sha256 `{data['sha256']}`; {data['lines']} lines, "
            f"{data['trials']} trials, {len(data['excluded'])} excluded as contaminated "
            f"({len(data['excluded_transport'])} by a transport error), "
            f"{len(data['rows'])} analysed."
        )
        if not data["manifests"]:
            md.append("  - no manifest.json found")
        for m in data["manifests"]:
            md.append(
                f"  - manifest `{m['manifest']}`: protocol_version {m['protocol_version']}, "
                f"protocol {m['protocol'] or 'n/a'}, model {m['model']}, fingerprint "
                f"`{(m['fingerprint'] or 'n/a')[:16]}`, code digest "
                f"`{(m['code_sha256_digest'] or 'n/a')[:16]}` (no git commit recorded)"
            )
        js[name] = {k: v for k, v in data.items() if k != "rows"}
    return md + [""], js


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    for name in SECTIONS:
        parser.add_argument("--" + name.replace("_", "-"), dest=name)
    parser.add_argument("--code-dir", type=Path, default=DEFAULT_CODE)
    parser.add_argument("--out-dir", type=Path, default=HERE)
    args = parser.parse_args(argv)

    contaminated, rf, rt, checks, answered = import_helpers(args.code_dir)
    loaded, status = {}, {}
    for name in SECTIONS:
        data, status[name] = load(getattr(args, name), contaminated.is_contaminated)
        if data is not None:
            loaded[name] = data

    timing_pairs = same_card(loaded)
    for phase, s in timing_pairs.items():
        print(f"timing {phase}: {s['dropped_cross_card']} of {s['unit_pairs']} unit pairs dropped "
              f"(cross-card), {s['units_without_twin']} units without twin rows")

    def pick(kind):
        return [(exp, loaded[n]) for n, (exp, k) in SECTIONS.items() if k == kind and n in loaded]

    order = rf.ARM_ORDER
    md = ["# Experiment tables", ""]
    s1, j1 = orig12_section(pick("orig12"), checks, order)
    s2, j2 = freetext_section(pick("freetext"), rf, order)
    s3, j3 = trainer60_section(pick("trainer60"), rt, answered, order)
    s5, j5 = paired_section(loaded)
    pairs = {key: h_section(loaded, rf, order, key) for key in PAIRS}
    s4, j4 = provenance(loaded, status)
    s10, j10 = repeat_abort_section(loaded)
    s4 = (same_card_section(timing_pairs) if timing_pairs else []) + s10 + s4
    for section, data in ((s1, j1), (s2, j2), (s3, j3), (s5, j5)):
        if not data:
            section[2:] = ["_No input for this table (see provenance)._", ""]
    md += s1 + s2 + s3 + s5 + [line for s6, j6 in pairs.values() if j6 for line in s6] + s4
    out = {"orig12": j1, "freetext": j2, "trainer60": j3, "paired": j5,
           **{key: j6 for key, (_, j6) in pairs.items()}, "same_card_timing": timing_pairs,
           "repeat_abort": j10, "provenance": j4}
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "tables.md").write_text("\n".join(md), encoding="utf-8")
    (args.out_dir / "tables.json").write_text(
        json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )
    print(args.out_dir / "tables.md")


if __name__ == "__main__":
    main()
