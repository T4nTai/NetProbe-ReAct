"""Offline dev-only QA of public log timing. Does not call an LLM or generate predictions."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from datetime import timedelta
from pathlib import Path

from baselines.observations import parse_timestamp, public_observation
from eval.evaluator import GroundTruthStore
from tools.schemas import NOISE_LEVELS

PRIVATE = re.compile(
    r'"\s*(timestamp|window_start|window_end|incident_id|noise_seed|collected_at|scenario_key|'
    r'ground_truth|root_cause_node|fault_type)"\s*:|\d{4}-\d\d-\d\dT\d\d:|inc_[a-f0-9]{32}',
    re.I,
)


def inspect_times(folder: Path, noise: str) -> list[int]:
    """Check all records, including those outside the agent's first page."""
    alert = json.loads((folder / "alert.json").read_bytes())
    ref = parse_timestamp(alert.get("timestamp"))
    if ref is None:
        raise ValueError("Missing alert reference")
    lines = (folder / "logs" / f"{noise}.jsonl").read_bytes().splitlines()
    shift = timedelta(days=371, hours=7)
    times = []
    for line in lines:
        row = json.loads(line)
        visible = public_observation(row, ref)
        ts = parse_timestamp(row.get("timestamp"))
        if ts is None or PRIVATE.search(json.dumps(visible)):
            raise ValueError("Invalid timestamp or private metadata")
        shifted = dict(row, timestamp=(ts + shift).isoformat())
        if visible != public_observation(shifted, ref + shift):
            raise ValueError("Log view depends on capture date")
        offset = visible["offset_from_alert_sec"]
        if (
            offset is None
            or not -180 <= offset <= 0
            or visible["evidence_id"] != row["evidence_id"]
        ):
            raise ValueError("Unexpected offset or evidence ID")
        times.append(round(offset * 1000))
    if not times or times != sorted(times):
        raise ValueError("Expected a non-empty chronological log")
    return times


def gap_counts(times: list[int]) -> list[int]:
    gaps = [b - a for a, b in zip(times, times[1:])]
    return [sum(g <= t for g in gaps) for t in (0, 10, 100, 1000)]


def timing_control(features: list[list[int]], labels: list[str]) -> dict:
    """Exploratory leave-one-incident-out nearest neighbour, ties by index order."""
    correct = Counter()
    for i, x in enumerate(features):

        def distance(j: int) -> int:
            return sum((u - v) ** 2 for u, v in zip(x, features[j]))

        peer = min((j for j in range(len(features)) if i != j), key=distance)
        if labels[i] == labels[peer]:
            correct[labels[i]] += 1
    return {"correct": sum(correct.values()), "n": len(labels), "by_class": dict(correct)}


def audit(root: Path) -> dict:
    dev = root / "dev"
    truth = GroundTruthStore(dev)
    cases = truth.incident_ids()
    if len(cases) < 2:
        raise ValueError("At least two dev incidents required")
    result = {}
    for noise in NOISE_LEVELS:
        times = [inspect_times(dev / case, noise) for case in cases]
        full = [gap_counts(t) for t in times]
        page = [gap_counts(t[:50]) for t in times]
        labels = [truth.label(case).fault_type for case in cases]
        result[noise] = {
            "log_rows": sum(map(len, times)),
            "full": timing_control(full, labels),
            "first_page": timing_control(page, labels),
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data/v5"))
    print(json.dumps(audit(parser.parse_args().data), indent=2))
