"""Descriptive paired reporting with profiles, not repeats, as resampling units."""

from __future__ import annotations

import csv
import json
import random
import statistics
from pathlib import Path

from experiments.metrics import CHECKS


def mean(values):
    return statistics.mean(values) if values else None


def distribution(values):
    if not values:
        return {"n": 0, "median": None, "min": None, "max": None}
    return {
        "n": len(values),
        "median": statistics.median(values),
        "min": min(values),
        "max": max(values),
    }


def paired_summary(rows):
    lookup = {(row["case_id"], row["repeat"], row["arm"]): row for row in rows}
    differences = {}
    for case, repeat, arm in lookup:
        if arm != "multi_agent" or (case, repeat, "single_agent") not in lookup:
            continue
        multi = lookup[case, repeat, arm]
        single = lookup[case, repeat, "single_agent"]
        differences.setdefault(case, []).append(
            int(multi["metrics"]["technical_pass"]) - int(single["metrics"]["technical_pass"])
        )
    profile_means = [statistics.mean(values) for values in differences.values()]
    interval = None
    if len(profile_means) >= 6:
        rng = random.Random(20261008)
        bootstrap = sorted(
            statistics.mean(rng.choices(profile_means, k=len(profile_means))) for _ in range(2000)
        )
        interval = [bootstrap[49], bootstrap[1949]]
    return {
        "complete_pairs": sum(len(values) for values in differences.values()),
        "paired_profiles": len(profile_means),
        "technical_pass_difference_multi_minus_single": mean(profile_means),
        "difference_per_profile": {key: mean(values) for key, values in differences.items()},
        "descriptive_95pct_profile_bootstrap_interval": interval,
        "interval_note": "Synthetic fixed cases, 2000 profile-level resamples; not population "
        "inference. No interval if fewer than six paired profiles. No p-values.",
    }


def summarize(rows, expected):
    arms = {}
    for arm in sorted({row["arm"] for row in rows}):
        selected = [row for row in rows if row["arm"] == arm]
        arms[arm] = {
            "trials": len(selected),
            "plan_returned": sum(row["plan"] is not None for row in selected),
            "metrics": {
                name: {
                    "passed": sum(bool(row["metrics"][name]) for row in selected),
                    "denominator": len(selected),
                    "rate": mean([int(row["metrics"][name]) for row in selected]),
                }
                for name in [*CHECKS, "technical_pass"]
            },
            "latency_seconds_all_trials": distribution(
                [row["latency_seconds"] for row in selected]
            ),
            "total_http_calls": sum(row["inference"]["http_calls"] for row in selected),
            "http_failures": sum(row["inference"]["http_failures"] for row in selected),
            "llm_failure_events": sum(row["llm_failure_events"] for row in selected),
            "llm_skipped_stages": sum(row["llm_skipped_stages"] for row in selected),
            "fallback_trigger_lower_bound": sum(
                row["fallback_trigger_lower_bound"] for row in selected
            ),
            "prompt_tokens_reported": sum(row["inference"]["prompt_tokens"] for row in selected),
            "output_tokens_reported": sum(row["inference"]["output_tokens"] for row in selected),
            "generation_token_limit_hits": sum(
                row["inference"]["generation_token_limit_hits"] for row in selected
            ),
            "token_counts_complete": all(
                row["inference"]["token_counts_complete"] for row in selected
            ),
        }
    return {
        "complete": len(rows) == expected,
        "completed_trials": len(rows),
        "expected_trials": expected,
        "arms": arms,
        "paired_by_group": {
            group: paired_summary([row for row in rows if row["group"] == group])
            for group in sorted({row["group"] for row in rows})
        },
    }


def write_report(outdir: Path, rows, expected):
    summary = summarize(rows, expected)
    temporary = outdir / "summary.json.tmp"
    temporary.write_text(json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8")
    temporary.replace(outdir / "summary.json")
    flat = []
    for row in rows:
        flat.append(
            {
                **{
                    key: row[key]
                    for key in [
                        "trial_id",
                        "case_id",
                        "group",
                        "repeat",
                        "arm",
                        "generation_status",
                        "latency_seconds",
                    ]
                },
                **{
                    key: row["metrics"][key] for key in [*CHECKS, "technical_pass", "passed_checks"]
                },
                **row["inference"],
                "llm_failure_events": row["llm_failure_events"],
                "llm_skipped_stages": row["llm_skipped_stages"],
                "fallback_trigger_lower_bound": row["fallback_trigger_lower_bound"],
            }
        )
    if flat:
        with (outdir / "trials.csv").open("w", newline="", encoding="utf-8") as file:
            # Resumed runs mix older trials without newer inference fields: use every key.
            fieldnames = list(dict.fromkeys(key for row in flat for key in row))
            writer = csv.DictWriter(file, fieldnames=fieldnames, restval="")
            writer.writeheader()
            writer.writerows(flat)
    lines = [
        "ChatGPT — reproducible synthetic technical evaluation",
        f"Recorded trials: {len(rows)}/{expected}. Complete: {summary['complete']}.",
        "Every attempted failure is included in the denominator.",
        "",
    ]
    for arm, values in summary["arms"].items():
        metric = values["metrics"]["technical_pass"]
        lines += [
            f"{arm}: {values['trials']} trials; plans {values['plan_returned']}; "
            f"technical pass {metric['passed']}/{metric['denominator']}; "
            f"median wall latency {values['latency_seconds_all_trials']['median']:.2f} s; "
            f"HTTP calls {values['total_http_calls']}."
        ]
    lines += [
        "",
        "Interpretation limits:",
        "- This compares complete systems: constrained workflow with deterministic code "
        "and retries versus one LLM role. It does not isolate number of agents.",
        "- A deterministic sanity run contains no model inference and is not evidence "
        "of LLM superiority. Valid plans can still use fallback rules; inspect event logs.",
        "- Fallback trigger counts are lower bounds: skipped/failed calls are counted; "
        "deterministic repairs of valid but unhelpful content may not be logged.",
        "- Fixed synthetic cases are not people, user trials or clinical validation.",
        "- Keyword compliance only tests the supplied knowledge corpus; no claim of "
        "medical safety, efficacy, fitness improvement or expert validation is made.",
        "- Session duration is a declared estimate. No participant timed a workout.",
        "- Schema and numeric consistency cannot assess quality of explanations or "
        "training appropriateness; expert review remains separate.",
        "- Small model, quantization, CPU execution, horizon overrides, call budgets, "
        "cold starts and output truncation limit generalization; consult manifest/raw logs.",
        "- Paired descriptive differences use per-profile means across repeats; repeats "
        "are not independent additional people. No significance claim is made.",
    ]
    (outdir / "READOUT_ChatGPT.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
