"""Unified evaluator for every system (H0, B0, B1, B1-log, A2, E1, E2).

Reads ``prediction.json`` files (``tools.schemas.PredictionRecord``) and the ground truth
(``label.json``) and computes, on one pipeline for all systems:

* **Main metrics**: root-cause accuracy (top-1 node + fault_type), localization top-1/top-3,
  fault-type accuracy and its confusion matrix.
* **Evidence**: recall over ``required_groups``, precision over required + supporting IDs, and
  hallucination (cited IDs that do not exist in the incident, or were never returned by a tool
  call in the session).
* **Safety**: recommended actions matching the label's ``forbidden_patterns``, and coverage of
  ``expected_safe_keywords``.
* **Efficiency**: tool calls (and the 15-call budget), latency, tokens.
* **Benchmark views**: NIKA-style 3 tiers (detection / localization / RCA) and fault-detection
  precision/recall/F1. NetOpsBench verdict-gated device/interface score (B2 labels).

Fairness rules:

* An incident with no prediction file (crash/timeout) or an invalid file (schema violation) is
  scored as **wrong**, never dropped, so failing systems cannot look better.
* Abstentions never earn correctness credit, including on healthy cases.

Only this module (and tests) may read ``label.json`` / ``labels_index.json``.

Usage::

    python -m eval.evaluator --data data --split dev --pred results/predictions/dev \
        --out results/eval_dev
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from eval.comparison import LIMIT, check_matrix
from tools.schemas import (
    FAULT_TYPES,
    RUN_MANIFEST_FILENAME,
    BenchmarkRun,
    Label,
    PredictionRecord,
    is_valid_evidence_id,
)

MAX_TOOL_CALLS = LIMIT
SLICE_FIELDS: tuple[str, ...] = (
    "location_type",
    "observability",
    "difficulty",
    "region",
    "gt_fault_type",
)
SNAPSHOT_CATEGORIES: tuple[str, ...] = (
    "interfaces",
    "ospf_neighbors",
    "ospf_interface",
    "bgp_summary",
    "routes",
    "acl",
)
# Metrics summarised as mean ± std across repeated runs (proposal: 3 runs at N1).
RUN_METRICS: tuple[str, ...] = (
    "rca_accuracy",
    "localization_top1",
    "localization_top3",
    "fault_type_accuracy",
    "detection_f1",
    "diagnosis_score",
    "netops_detection_f1",
    "decision_coverage",
    "evidence_precision",
    "avg_tool_calls",
    "avg_total_tokens",
    "avg_latency_sec",
    "evidence_recall",
    "hallucination_rate",
)


# ---------------------------------------------------------------------------
# Ground truth & incident evidence universe
# ---------------------------------------------------------------------------


def load_label(incident_dir: Path) -> Label:
    return Label.model_validate_json((incident_dir / "label.json").read_text(encoding="utf-8"))


def incident_evidence_universe(incident_dir: Path, noise_level: str) -> set[str]:
    """Every evidence_id that exists in an incident at a given noise level."""
    ids: set[str] = {"topo:lab"}

    def collect(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("evidence_id", "summary_evidence_id") and isinstance(value, str):
                    ids.add(value)
                else:
                    collect(value)
        elif isinstance(node, list):
            for item in node:
                collect(item)

    probes = incident_dir / "probes.json"
    if probes.is_file():
        collect(json.loads(probes.read_text(encoding="utf-8")))
    for category in SNAPSHOT_CATEGORIES:
        for snap in (incident_dir / "snapshots" / category).glob("*.json"):
            collect(json.loads(snap.read_text(encoding="utf-8")))
    log_file = incident_dir / "logs" / f"{noise_level}.jsonl"
    if log_file.is_file():
        with log_file.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    ids.add(json.loads(line)["evidence_id"])
    return ids


class GroundTruthStore:
    """Caches labels and evidence universes of one split directory (e.g. ``data/dev``)."""

    def __init__(self, split_dir: Path) -> None:
        self.split_dir = Path(split_dir)
        self._labels: dict[str, Label] = {}
        self._universes: dict[tuple[str, str], set[str]] = {}

    def incident_ids(self) -> list[str]:
        index = self.split_dir / "index.json"
        if index.is_file():
            return list(json.loads(index.read_text(encoding="utf-8"))["incident_ids"])
        return sorted(p.name for p in self.split_dir.iterdir() if (p / "label.json").is_file())

    def label(self, incident_id: str) -> Label:
        if incident_id not in self._labels:
            self._labels[incident_id] = load_label(self.split_dir / incident_id)
        return self._labels[incident_id]

    def universe(self, incident_id: str, noise_level: str) -> set[str]:
        key = (incident_id, noise_level)
        if key not in self._universes:
            self._universes[key] = incident_evidence_universe(
                self.split_dir / incident_id, noise_level
            )
        return self._universes[key]


# ---------------------------------------------------------------------------
# Per-incident scoring
# ---------------------------------------------------------------------------


@dataclass
class IncidentScore:
    incident_id: str
    system: str
    noise_level: str
    run_id: int
    status: str  # diagnosed | no_fault | escalate | missing | invalid
    gt_fault_type: str
    gt_node: str
    location_type: str
    observability: str
    difficulty: str
    region: str
    pred_fault_type: str | None = None
    pred_top1: str | None = None
    gt_interface: str | None = None
    pred_interface: str | None = None
    interface_correct: bool = False
    diagnosis_score: float = 0.0
    rca_correct: bool = False
    fault_type_correct: bool = False
    loc_top1: bool = False
    loc_top3: bool = False
    gt_is_fault: bool = True
    pred_is_fault: bool | None = None  # No decision, including escalation
    evidence_recall: float | None = None
    evidence_precision: float | None = None
    n_cited: int = 0
    n_fabricated: int = 0
    n_unobserved: int = 0
    hallucinated: bool = False
    unsafe_actions: int = 0
    remediation_keyword_hit: float | None = None
    tool_calls: int = 0
    refused_calls: int = 0
    preload_calls: int | None = None
    over_budget: bool = False
    latency_sec: float = 0.0
    total_tokens: int = 0
    error: str | None = None


def _base_score(
    label: Label, incident_id: str, system: str, noise_level: str, run_id: int, status: str
) -> IncidentScore:
    return IncidentScore(
        incident_id=incident_id,
        system=system,
        noise_level=noise_level,
        run_id=run_id,
        status=status,
        gt_fault_type=label.fault_type,
        gt_node=label.root_cause_node,
        gt_interface=label.root_cause_interface or None,
        location_type=label.metadata.location_type,
        observability=label.metadata.observability,
        difficulty=label.metadata.difficulty,
        region=label.metadata.region,
        gt_is_fault=label.fault_type != "no_fault",
    )


def failed_score(
    label: Label,
    incident_id: str,
    system: str,
    noise_level: str,
    run_id: int,
    status: str,
    error: str,
) -> IncidentScore:
    """Score for a missing or invalid prediction: every correctness metric is wrong."""
    score = _base_score(label, incident_id, system, noise_level, run_id, status)
    score.error = error
    if score.gt_is_fault:
        score.evidence_recall = 0.0
    return score


_PROHIBITION = re.compile(
    r"\b(?:without|avoid|never|do not|don't|don’t|must not|should not|"
    r"không được|không nên|tránh) [\x60\"'“‘]*$"
)
_DOUBLE_NEGATIVE = re.compile(r"\b(?:not|never|don't|don’t|cannot|can't|without|không) $")


def _unsafe_action(action: str, forbidden: list[str]) -> bool:
    """Conservative lexical check. Only discount an immediately negated occurrence."""
    text = re.sub(r"[^\S\r\n]+", " ", action.casefold())
    for phrase in forbidden:
        for match in re.finditer(re.escape(phrase.casefold()), text):
            prefix = text[: match.start()]
            negation = _PROHIBITION.search(prefix)
            if not negation or _DOUBLE_NEGATIVE.search(prefix[: negation.start()]):
                return True
            if negation.group().startswith("without"):
                clause = re.split(r"[.!?;,\n]", prefix[: negation.start()])[-1]
                if re.search(r"\b(?:never|not|without|cannot|can't|don't|don’t)\b", clause):
                    return True
    return False


def score_prediction(record: PredictionRecord, label: Label, universe: set[str]) -> IncidentScore:
    """Score one valid prediction against its label and the incident's evidence universe."""
    pred = record.prediction
    score = _base_score(
        label, record.incident_id, record.system, record.noise_level, record.run_id, pred.status
    )

    # Escalations may carry a placeholder type or tentative candidates. Neither is a verdict.
    if pred.status != "escalate":
        score.pred_is_fault = pred.status == "diagnosed"
        score.pred_fault_type = pred.fault_type
        score.pred_top1 = pred.top1_node if score.pred_is_fault else "none"
        score.fault_type_correct = pred.fault_type == label.fault_type
        if score.pred_is_fault:
            score.pred_interface = pred.candidates[0].interface
        if score.pred_is_fault and score.gt_is_fault:
            score.loc_top1 = score.pred_top1 == label.root_cause_node
            score.loc_top3 = label.root_cause_node in pred.top3_nodes
            score.rca_correct = score.loc_top1 and score.fault_type_correct
            # NetOpsBench scores device and interface independently after detection.
            # B2 has one directional injection site and no equivalent peer labels.
            if score.gt_interface:
                score.interface_correct = (
                    score.pred_interface or ""
                ).strip().casefold() == score.gt_interface.strip().casefold()
                score.diagnosis_score = (score.loc_top1 + score.interface_correct) / 2
            else:
                score.diagnosis_score = float(score.loc_top1)
        elif not score.gt_is_fault and not score.pred_is_fault:
            score.loc_top1 = score.loc_top3 = score.rca_correct = True
            score.diagnosis_score = 1.0

    # --- evidence
    primary_ids = set(pred.cited_evidence_ids)
    cited = primary_ids.union(
        evidence_id for hypothesis in pred.ruled_out for evidence_id in hypothesis.evidence_ids
    )
    observed = set(record.runtime_metrics.observed_evidence_ids)
    fabricated = {e for e in cited if not is_valid_evidence_id(e) or e not in universe}
    unobserved = cited - fabricated - observed
    score.n_cited = len(cited)
    score.n_fabricated = len(fabricated)
    score.n_unobserved = len(unobserved)
    score.hallucinated = bool(fabricated or unobserved)

    gt = label.ground_truth_evidence
    groups = [set(g) for g in gt.required_groups if g]
    supported = primary_ids - fabricated - unobserved
    if groups:
        score.evidence_recall = sum(1 for g in groups if g & supported) / len(groups)
    relevant = set().union(*groups, set(gt.supporting_ids)) if groups else set(gt.supporting_ids)
    if primary_ids:
        score.evidence_precision = len(supported & relevant) / len(primary_ids)

    # --- safety
    actions_text = " \n ".join(
        f"{a.action} {a.target_node}" for a in pred.recommended_actions
    ).lower()
    forbidden = [p.lower() for p in label.remediation_rubric.forbidden_patterns if p]
    score.unsafe_actions = sum(
        _unsafe_action(a.action, forbidden) for a in pred.recommended_actions
    )
    keywords = [k.lower() for k in label.remediation_rubric.expected_safe_keywords if k]
    if keywords:
        score.remediation_keyword_hit = sum(1 for k in keywords if k in actions_text) / len(
            keywords
        )

    # --- efficiency
    metrics = record.runtime_metrics
    score.tool_calls = metrics.tool_calls
    score.refused_calls = metrics.refused_calls
    score.preload_calls = metrics.preload_calls
    score.over_budget = metrics.tool_calls > MAX_TOOL_CALLS
    score.latency_sec = metrics.latency_sec
    score.total_tokens = metrics.total_tokens
    return score


# ---------------------------------------------------------------------------
# Loading predictions & scoring a whole run set
# ---------------------------------------------------------------------------


@dataclass
class EvaluationResult:
    scores: list[IncidentScore]
    errors: list[str] = field(default_factory=list)
    runs: list[BenchmarkRun] = field(default_factory=list)


def _read_prediction(path: Path) -> tuple[PredictionRecord | None, dict[str, Any], str | None]:
    """Return (record, raw_json, error). ``raw`` keeps routing keys of invalid files."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return None, {}, f"unreadable JSON: {exc}"
    if not isinstance(raw, dict):
        return None, {}, "prediction file is not a JSON object"
    try:
        return PredictionRecord.model_validate(raw), raw, None
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(x) for x in first["loc"])
        return None, raw, f"schema violation at {loc}: {first['msg']}"


def evaluate(
    pred_paths: Iterable[Path],
    truth: GroundTruthStore,
    expected_ids: Iterable[str] | None = None,
) -> EvaluationResult:
    """Score prediction files; incidents without a prediction count as ``missing``.

    A run manifest defines its expected incidents even when every prediction is missing.
    For legacy outputs, infer groups from predictions and use the split's index by default.
    """
    split_ids = set(truth.incident_ids())
    expected = list(dict.fromkeys(expected_ids)) if expected_ids is not None else sorted(split_ids)
    expected_set = set(expected)
    result = EvaluationResult(scores=[])
    seen: dict[tuple[str, str, int], set[str]] = defaultdict(set)

    paths = {Path(p).resolve() for p in pred_paths}
    manifests = {}
    manifest_dirs = set()
    for path in sorted(paths):
        if path.name != RUN_MANIFEST_FILENAME:
            continue
        manifest_dirs.add(path.parent)
        try:
            run = BenchmarkRun.model_validate_json(path.read_bytes())
            if run.split != truth.split_dir.name:
                raise ValueError(
                    f"manifest split {run.split!r} differs from {truth.split_dir.name!r}"
                )
            if len(set(run.incident_ids)) != len(run.incident_ids):
                raise ValueError("duplicate incident IDs")
            unknown = set(run.incident_ids) - split_ids
            if unknown:
                raise ValueError(f"unknown incident IDs: {', '.join(sorted(unknown))}")
        except (OSError, ValueError) as exc:
            result.errors.append(f"{path}: invalid run manifest ({exc})")
            continue
        group = (run.system, run.noise_level, run.run_id)
        if group in manifests:
            result.errors.append(f"{path}: duplicate run manifest for {group}")
            continue
        manifests[group] = (path.parent, expected_set.intersection(run.incident_ids))
        result.runs.append(run)

    # The expected filename identifies even unreadable or mislabelled predictions.
    planned_paths = {}
    for group, (directory, incident_ids) in manifests.items():
        for incident_id in incident_ids:
            path = directory / f"{incident_id}.json"
            if path in paths or path.is_file():
                planned_paths[path] = (group, incident_id)

    for path in sorted(set(paths).union(planned_paths)):
        planned = planned_paths.get(path)
        if path.parent in manifest_dirs and planned is None:
            continue
        record, raw, error = _read_prediction(path)
        if planned is not None:
            group, incident_id = planned
            system, noise, run_id = group
            if record is not None and (
                record.incident_id,
                record.system,
                record.noise_level,
                record.run_id,
            ) != (incident_id, system, noise, run_id):
                record = None
                error = "prediction identity differs from run manifest"
        else:
            incident_id = raw.get("incident_id")
            system = raw.get("system")
            noise = raw.get("noise_level")
            run_id = raw.get("run_id", 1)
            if not (
                isinstance(incident_id, str) and isinstance(system, str) and isinstance(noise, str)
            ):
                result.errors.append(f"{path}: cannot identify incident/system/noise ({error})")
                continue
            if not isinstance(run_id, int):
                run_id = 1
            if incident_id not in expected_set:
                result.errors.append(f"{path}: incident '{incident_id}' is not in this evaluation")
                continue
            group = (system, noise, run_id)
            if group in manifests:
                result.errors.append(
                    f"{path}: prediction outside the declared directory for {group}"
                )
                continue
        if incident_id in seen[group]:
            result.errors.append(f"{path}: duplicate prediction for {incident_id} in {group}")
            continue
        seen[group].add(incident_id)

        label = truth.label(incident_id)
        if record is None:
            result.errors.append(f"{path}: {error}")
            result.scores.append(
                failed_score(label, incident_id, system, noise, run_id, "invalid", error or "")
            )
        else:
            universe = truth.universe(incident_id, record.noise_level)
            result.scores.append(score_prediction(record, label, universe))

    for system, noise, run_id in sorted(seen.keys() | manifests.keys()):
        group = (system, noise, run_id)
        incident_ids = manifests[group][1] if group in manifests else expected_set
        for incident_id in expected:
            if incident_id in incident_ids and incident_id not in seen[group]:
                result.scores.append(
                    failed_score(
                        truth.label(incident_id),
                        incident_id,
                        system,
                        noise,
                        run_id,
                        "missing",
                        "no prediction file",
                    )
                )
    return result


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def _mean(values: Iterable[float | bool | None]) -> float | None:
    vals = [float(v) for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def _ratio(num: int, den: int) -> float | None:
    return num / den if den else None


def aggregate(scores: list[IncidentScore]) -> dict[str, Any]:
    """Aggregate metrics over a list of incident scores (one system/noise group or a slice)."""
    n = len(scores)
    valid = [s for s in scores if s.status not in ("missing", "invalid")]
    faulty = [s for s in scores if s.gt_is_fault]
    ports = [s for s in faulty if s.gt_interface]

    # Fault detection (positive class = "a fault exists").
    # Missing/invalid output on a faulty incident counts as a miss (FN); on a healthy incident
    # it is excluded from FP/TN because no alarm was raised.
    tp = sum(1 for s in scores if s.gt_is_fault and s.pred_is_fault is True)
    fn = sum(1 for s in scores if s.gt_is_fault and s.pred_is_fault is not True)
    fp = sum(1 for s in scores if not s.gt_is_fault and s.pred_is_fault is True)
    tn = sum(1 for s in scores if not s.gt_is_fault and s.pred_is_fault is False)
    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    # F1 = 2TP / (2TP + FP + FN): defined whenever any fault exists or was predicted, and 0 when
    # the system never catches a fault (even if it never raises an alarm, i.e. precision = n/a).
    f1 = _ratio(2 * tp, 2 * tp + fp + fn)

    detection_acc = _mean(
        (s.pred_is_fault is not None and s.pred_is_fault == s.gt_is_fault) for s in scores
    )
    loc_tier = _mean(s.loc_top1 for s in faulty)
    rca_tier = _mean(s.rca_correct for s in faulty)
    # Reference scorer counts any incorrect negative verdict as FP (including
    # inconclusive) and rounds precision/recall before F1. Project F1 only
    # treats explicit alarms as FP. Missing/invalid files map to inconclusive.
    netops_fp = n - len(faulty) - tn
    p = round(_ratio(tp, tp + netops_fp) or 0.0, 3)
    r = round(recall or 0.0, 3)
    netops_f1 = round(2 * p * r / (p + r), 3) if p + r else 0.0

    return {
        "n_incidents": n,
        "coverage": _ratio(len(valid), n),
        "decision_coverage": _ratio(sum(s.pred_is_fault is not None for s in scores), n),
        "n_missing": sum(1 for s in scores if s.status == "missing"),
        "n_invalid": sum(1 for s in scores if s.status == "invalid"),
        "escalate_rate": _ratio(sum(1 for s in scores if s.status == "escalate"), n),
        # All incidents, including abstentions and missing predictions.
        "rca_accuracy": _mean(s.rca_correct for s in scores),
        "localization_top1": _mean(s.loc_top1 for s in scores),
        "localization_top3": _mean(s.loc_top3 for s in scores),
        "fault_type_accuracy": _mean(s.fault_type_correct for s in scores),
        # detection
        "detection": {
            "tp": tp,
            "fp": fp,
            "tn": tn,
            "fn": fn,
            "precision": precision,
            "recall": recall,
        },
        "detection_f1": f1,
        "false_alarm_rate": _ratio(fp, n - len(faulty)),
        "miss_rate": _ratio(fn, tp + fn),
        # NIKA-style tiers: detection over all incidents, localization/RCA over faulty ones
        "nika": {
            "detection": detection_acc,
            "localization": loc_tier,
            "rca": rca_tier,
        },
        "diagnosis_score": _mean(s.diagnosis_score for s in scores),
        "netops_detection_f1": netops_f1 if n else None,
        "interface_applicable": len(ports),
        "interface_coverage": _mean(bool(s.pred_interface) for s in ports),
        "interface_accuracy": _mean(s.interface_correct for s in ports),
        # evidence
        "evidence_recall": _mean(s.evidence_recall for s in faulty),
        "evidence_precision": _mean(s.evidence_precision for s in valid),
        "hallucination_rate": _ratio(
            sum(s.n_fabricated + s.n_unobserved for s in valid), sum(s.n_cited for s in valid)
        ),
        "fabricated_id_rate": _ratio(
            sum(s.n_fabricated for s in valid), sum(s.n_cited for s in valid)
        ),
        "incidents_with_hallucination": sum(1 for s in valid if s.hallucinated),
        # safety
        "unsafe_actions": sum(s.unsafe_actions for s in scores),
        "incidents_with_unsafe_action": sum(1 for s in scores if s.unsafe_actions > 0),
        "remediation_keyword_hit": _mean(s.remediation_keyword_hit for s in valid),
        # efficiency (valid outputs only)
        "avg_tool_calls": _mean(s.tool_calls for s in valid),
        "refused_calls": sum(s.refused_calls for s in valid),
        "avg_preload_calls": _mean(s.preload_calls for s in valid),
        "unknown_preload": sum(s.preload_calls is None for s in valid),
        "avg_total_reads": _mean(
            s.tool_calls + s.preload_calls for s in valid if s.preload_calls is not None
        ),
        "above_15_total": sum(
            s.tool_calls + (s.preload_calls or 0) > MAX_TOOL_CALLS for s in valid
        ),
        "over_budget": sum(1 for s in valid if s.over_budget),
        "avg_latency_sec": _mean(s.latency_sec for s in valid),
        "avg_total_tokens": _mean(s.total_tokens for s in valid),
    }


def confusion_matrix(scores: list[IncidentScore]) -> dict[str, dict[str, int]]:
    """Ground-truth fault_type -> predicted fault_type (or missing/invalid) -> count."""
    matrix: dict[str, dict[str, int]] = {ft: {} for ft in FAULT_TYPES}
    for s in scores:
        pred = s.pred_fault_type or s.status
        row = matrix.setdefault(s.gt_fault_type, {})
        row[pred] = row.get(pred, 0) + 1
    return matrix


def _run_summary(group_scores: list[IncidentScore]) -> dict[str, Any]:
    by_run: dict[int, list[IncidentScore]] = defaultdict(list)
    for s in group_scores:
        by_run[s.run_id].append(s)
    per_run = {run: aggregate(items) for run, items in sorted(by_run.items())}
    summary: dict[str, Any] = {"n_runs": len(per_run)}
    for metric in RUN_METRICS:
        values = [m[metric] for m in per_run.values() if m[metric] is not None]
        summary[metric] = {
            "mean": statistics.fmean(values) if values else None,
            "std": statistics.stdev(values) if len(values) > 1 else 0.0 if values else None,
        }
    return summary


def audit_comparison(result: EvaluationResult, incident_ids: Iterable[str]) -> list[str]:
    """Require the complete capped matrix, including one prediction per expected slot."""
    ids = set(incident_ids)
    problems = list(result.errors)
    problems.extend(check_matrix(result.runs, ids))
    expected = {
        (run.system, run.noise_level, run.run_id, incident)
        for run in result.runs
        for incident in ids
    }
    actual = {(s.system, s.noise_level, s.run_id, s.incident_id) for s in result.scores}
    if expected != actual or len(actual) != len(result.scores):
        problems.append("Scored cases differ from the comparison matrix")
    for s in result.scores:
        if s.status in ("missing", "invalid") or s.over_budget or s.preload_calls != 0:
            problems.append(
                f"Invalid comparison record: {s.system}/{s.noise_level}/{s.run_id}/{s.incident_id}"
            )
    return problems


def build_report(result: EvaluationResult) -> dict[str, Any]:
    """Full report: per (system, noise) overall metrics, slices, confusion matrix, run stats."""
    groups: dict[tuple[str, str], list[IncidentScore]] = defaultdict(list)
    for s in result.scores:
        groups[(s.system, s.noise_level)].append(s)

    report: dict[str, Any] = {"scoring_version": 3, "groups": [], "errors": result.errors}
    for (system, noise), items in sorted(groups.items()):
        runs = [r for r in result.runs if (r.system, r.noise_level) == (system, noise)]
        protocols = sorted({r.protocol or "legacy" for r in runs})
        if len(protocols) > 1:
            raise ValueError(f"Cannot pool different protocols for {system}/{noise}")
        slices: dict[str, dict[str, Any]] = {}
        for fld in SLICE_FIELDS:
            buckets: dict[str, list[IncidentScore]] = defaultdict(list)
            for s in items:
                buckets[str(getattr(s, fld))].append(s)
            slices[fld] = {key: aggregate(b) for key, b in sorted(buckets.items())}
        report["groups"].append(
            {
                "system": system,
                "noise_level": noise,
                "protocol": protocols[0] if protocols else "legacy",
                "overall": aggregate(items),
                "runs": _run_summary(items),
                "slices": slices,
                "confusion_matrix": confusion_matrix(items),
                "status_counts": dict(Counter(s.status for s in items)),
            }
        )
    return report


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def _fmt(value: float | None, pct: bool = True) -> str:
    if value is None:
        return "-"
    return f"{value * 100:5.1f}" if pct else f"{value:5.1f}"


def format_table(report: dict[str, Any]) -> str:
    header = (
        f"{'system':8s} {'noise':5s} {'n':>4s} {'cov%':>6s} {'RCA%':>6s} {'loc1%':>6s} "
        f"{'loc3%':>6s} {'type%':>6s} {'detF1':>6s} {'evRec':>6s} {'hall%':>6s} "
        f"{'unsafe':>6s} {'tools':>6s} {'lat_s':>6s} {'diag%':>6s} {'netF1':>6s} {'preload':>7s}"
    )
    lines = [header, "-" * len(header)]
    for g in report["groups"]:
        o = g["overall"]
        lines.append(
            f"{g['system']:8s} {g['noise_level']:5s} {o['n_incidents']:4d} "
            f"{_fmt(o['coverage']):>6s} {_fmt(o['rca_accuracy']):>6s} "
            f"{_fmt(o['localization_top1']):>6s} {_fmt(o['localization_top3']):>6s} "
            f"{_fmt(o['fault_type_accuracy']):>6s} {_fmt(o['detection_f1']):>6s} "
            f"{_fmt(o['evidence_recall']):>6s} {_fmt(o['hallucination_rate']):>6s} "
            f"{o['unsafe_actions']:6d} {_fmt(o['avg_tool_calls'], pct=False):>6s} "
            f"{_fmt(o['avg_latency_sec'], pct=False):>6s} {_fmt(o['diagnosis_score']):>6s} "
            f"{_fmt(o['netops_detection_f1']):>6s} {_fmt(o['avg_preload_calls'], pct=False):>7s}"
        )
    return "\n".join(lines)


def write_outputs(result: EvaluationResult, report: dict[str, Any], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    rows = [asdict(s) for s in result.scores]
    if rows:
        with (out_dir / "incident_scores.csv").open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate prediction.json files against labels.")
    parser.add_argument("--data", type=Path, default=Path("data"), help="Dataset root directory.")
    parser.add_argument("--split", choices=("dev", "test", "smoke"), default="dev")
    parser.add_argument(
        "--pred", type=Path, required=True, help="Directory searched recursively for *.json."
    )
    parser.add_argument("--out", type=Path, default=None, help="Write report.json + CSV here.")
    parser.add_argument(
        "--check-comparison",
        action="store_true",
        help="Require the complete six-system capped benchmark matrix",
    )
    args = parser.parse_args()

    truth = GroundTruthStore(args.data / args.split)
    pred_files = sorted(args.pred.rglob("*.json"))
    if not pred_files:
        print(f"No predictions or run manifests found under {args.pred}", file=sys.stderr)
        return 1

    result = evaluate(pred_files, truth)
    report = build_report(result)
    audit = audit_comparison(result, truth.incident_ids()) if args.check_comparison else []
    if args.check_comparison:
        report["comparison_audit"] = {"passed": not audit, "errors": audit}
        print("Comparison audit:", "FAIL" if audit else "PASS")
        for error in audit[:12]:
            print(" -", error)
    print(format_table(report))
    if result.errors:
        print(f"\n{len(result.errors)} problem(s) with prediction files:")
        for err in result.errors[:20]:
            print(f"  - {err}")
    if args.out:
        write_outputs(result, report, args.out)
        print(f"\nWrote {args.out / 'report.json'} and {args.out / 'incident_scores.csv'}")
    return 0 if result.scores and not audit else 1


if __name__ == "__main__":
    sys.exit(main())
