"""Evaluate paired dev runs. Only the evaluator reads ground truth."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import mean, median, stdev

from eval.evaluator import GroundTruthStore, aggregate, evaluate
from eval.hybrid_dev import DEV, MATRIX, MODEL, OUT, PROTOCOL, PUBLIC, VARIANTS
from eval.run_benchmark import _write_atomic


def score(root: Path, name: str, truth: GroundTruthStore):
    stamp = json.loads((root / "freeze.json").read_bytes())
    expected = dict(
        public_sha256=PUBLIC,
        split="dev",
        dataset="v5",
        model=MODEL,
        protocol=PROTOCOL,
        temperature=0,
        thinking="disabled",
        max_output_tokens=2048,
        prompt_limit=60000,
        scoring_version=3,
    )
    if any(stamp.get(k) != v for k, v in expected.items()):
        raise ValueError(f"{name}: different experiment settings")
    folder = root / "predictions" / "dev" / name
    result = evaluate(folder.glob("*/run*/*.json"), truth)
    ids = set(truth.incident_ids())
    if result.errors or len(result.scores) != 180 or len(ids) != 36:
        raise ValueError(f"{name}: invalid experiment {result.errors[:2]}")
    if sorted((r.noise_level, r.run_id) for r in result.runs) != MATRIX or any(
        r.split != "dev"
        or r.system != name
        or r.protocol != PROTOCOL
        or r.temperature != 0
        or r.model != MODEL
        or set(r.incident_ids) != ids
        for r in result.runs
    ):
        raise ValueError("Run manifests differ")
    rows = {}
    meta = []
    for s in result.scores:
        if s.status in {"invalid", "missing"}:
            raise ValueError(f"{name}: incomplete. Resume predictions before reporting.")
        rows[(s.incident_id, s.noise_level, s.run_id)] = s
        path = folder / s.noise_level / f"run{s.run_id}" / f"{s.incident_id}.meta.jsonl"
        entry = json.loads(path.read_bytes())
        if (
            entry["llm_calls"] != len(entry["usage_by_response"])
            or sum(p + c for p, c in entry["usage_by_response"]) != s.total_tokens
        ):
            raise ValueError("Unexpected API usage")
        if entry["model"] != MODEL or s.tool_calls > 15 or s.preload_calls != 0:
            raise ValueError("Different model or tool budget")
        if name != "A2" and entry.get("transport") != "native":
            raise ValueError("Mixed transports")
        meta.append(entry)
    values = list(rows.values())
    runs = [
        sum(s.rca_correct for s in values if (s.noise_level, s.run_id) == key) for key in MATRIX
    ]
    ports = [s for s in values if s.gt_interface]
    metrics = aggregate(values)
    summary = {
        key: metrics[key]
        for key in (
            "rca_accuracy",
            "evidence_precision",
            "evidence_recall",
            "avg_tool_calls",
            "avg_latency_sec",
            "avg_total_tokens",
            "unsafe_actions",
            "over_budget",
            "incidents_with_hallucination",
            "interface_applicable",
            "n_missing",
            "n_invalid",
        )
    }
    repeated = [[rows[(case, "N1", i)] for i in (1, 2, 3)] for case in sorted(ids)]
    summary.update(
        median_latency_sec=median(s.latency_sec for s in values),
        calls_total=sum(s.tool_calls for s in values),
        llm_total=sum(m["llm_calls"] for m in meta),
        n1_consistent=sum(
            len({(s.status, s.pred_fault_type, s.pred_top1) for s in group}) == 1
            for group in repeated
        ),
        n1_all_correct=sum(all(s.rca_correct for s in group) for group in repeated),
        balanced_accuracy=(runs[0] + mean(runs[1:4]) + runs[4]) / 108,
        correct_by_fault={
            fault: [
                sum(s.rca_correct for s in values if s.gt_fault_type == fault),
                sum(s.gt_fault_type == fault for s in values),
            ]
            for fault in sorted({s.gt_fault_type for s in values})
        },
        by_run=runs,
        n1_std_pct=stdev(runs[1:4]) * 100 / 36,
        n_correct=sum(runs),
        n_escalate=sum(s.status == "escalate" for s in values),
        node_port=sum(s.loc_top1 and s.interface_correct for s in ports),
        rca_port=sum(s.rca_correct and s.interface_correct for s in ports),
        tokens=sum(s.total_tokens for s in values),
        avg_llm_calls=mean(m["llm_calls"] for m in meta),
        nudges=sum(m.get("nudges", 0) for m in meta),
        repairs=sum(m["repair_attempts"] for m in meta),
        fabricated=sum(s.n_fabricated for s in values),
        unobserved=sum(s.n_unobserved for s in values),
    )
    return summary, rows


def compare(baseline: Path, variant: str):
    truth = GroundTruthStore(DEV)
    prior = json.loads((baseline / "freeze.json").read_bytes())["source"]
    current = json.loads((OUT / "freeze.json").read_bytes())["source"]
    for key, value in prior.items():
        if key not in ("baselines/base.py", "tools/schemas.py") and current.get(key) != value:
            raise ValueError(f"Unexpected change to shared code: {key}")
    a, old = score(baseline, "A2", truth)
    b, new = score(OUT, variant, truth)
    if old.keys() != new.keys() or len(new) != 180:
        raise ValueError("Cannot pair incidents")
    changes = []
    for key, s in sorted(new.items()):
        prev = old[key]
        if s.rca_correct != prev.rca_correct:
            changes.append(
                dict(
                    key=key,
                    fault=s.gt_fault_type,
                    improved=s.rca_correct,
                    old=[prev.pred_fault_type, prev.pred_top1],
                    new=[s.pred_fault_type, s.pred_top1],
                )
            )
    gained = sum(x["improved"] for x in changes)
    return {
        "A2": a,
        variant: b,
        "gained": gained,
        "lost": len(changes) - gained,
        "changes": changes,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=Path("results/part6-dev-v5"))
    parser.add_argument("--variant", choices=sorted(VARIANTS), default="A2-Hybrid")
    args = parser.parse_args()
    report = compare(args.baseline, args.variant)
    _write_atomic(OUT / f"{args.variant}-comparison.json", json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
