"""Rescore preserved outputs without inference or overwriting original results."""

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from experiments.client import append_jsonl
from experiments.data import KNOWLEDGE_BASES
from experiments.metrics import METRIC_VERSION, evaluate_plan
from experiments.report import write_report
from workout_agent.models.api import GeneratePlanRequest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    source = Path(args.input).resolve()
    destination = Path(args.output).resolve()
    if destination.exists():
        raise ValueError("Rescore output must be a new directory to preserve evidence")
    destination.mkdir(parents=True)
    rows = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines()]
    # A protocol 2.0 run is scored against knowledge base 2.0 and its 12-minute warm-up and
    # cool-down; every older run against 1.2.
    run_manifest = source.with_name("manifest.json")
    version = "1.2"
    if run_manifest.exists():
        if json.loads(run_manifest.read_text(encoding="utf-8")).get("protocol_version") == "2.0":
            version = "2.0"
    for row in rows:
        row["original_metrics"] = row["metrics"]
        row["metrics"] = evaluate_plan(
            row["plan"],
            GeneratePlanRequest.model_validate(row["request"]),
            KNOWLEDGE_BASES[version],
            version,
        )
        append_jsonl(destination / "results.jsonl", row)
    manifest = {
        "operation": "rescore_without_inference",
        "metric_version": METRIC_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "source": str(source),
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "evaluator_sha256": hashlib.sha256(
            Path(__file__).with_name("metrics.py").read_bytes()
        ).hexdigest(),
        "note": "Original pilot scores retained in original_metrics; source is unchanged.",
    }
    (destination / "rescore_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    write_report(destination, rows, expected=len(rows))
    print(json.dumps({"rescored_trials": len(rows), "metric_version": METRIC_VERSION}))


if __name__ == "__main__":
    main()
