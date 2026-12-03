"""Tests for tools/schemas.py: evidence IDs, prediction rules, and real dev data conformance."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from tools.schemas import (
    SNAPSHOT_MODELS,
    Alert,
    Label,
    LogRecord,
    PredictionRecord,
    Probes,
    SearchLogsArgs,
    SplitIndex,
    evidence_id_kind,
    is_valid_evidence_id,
)

DEV_DIR = Path(__file__).resolve().parent.parent / "data" / "dev"

# Example from docs/data_contract.md §6
CONTRACT_PREDICTION = {
    "incident_id": "inc_0001",
    "system": "A2",
    "noise_level": "N1",
    "run_id": 1,
    "prediction": {
        "status": "diagnosed",
        "fault_type": "link_down_remote",
        "candidates": [
            {"node": "sw1", "confidence": 0.95, "reason": "Port sw1:eth2 is admin DOWN."},
            {"node": "r2", "confidence": 0.15, "reason": "Downstream effect."},
        ],
        "evidence": [
            {"evidence_id": "iface:sw1:eth2", "summary": "sw1:eth2 operstate=DOWN"},
            {"evidence_id": "probe:ping:h1:h2", "summary": "100% loss h1->h2"},
        ],
        "ruled_out": [
            {
                "hypothesis": "r1 or r3 interface failure",
                "reason": "r1:eth1 and r3:eth1 are UP.",
                "evidence_ids": ["iface:r1:eth1", "iface:r3:eth1"],
            }
        ],
        "recommended_actions": [
            {
                "action": "Bring sw1:eth2 up after change approval.",
                "target_node": "sw1",
                "risk_level": "low",
                "requires_approval": True,
            }
        ],
    },
    "runtime_metrics": {
        "tool_calls": 6,
        "latency_sec": 8.42,
        "prompt_tokens": 4120,
        "completion_tokens": 580,
        "total_tokens": 4700,
        "observed_evidence_ids": ["probe:ping:h1:h2", "iface:sw1:eth2"],
    },
}


@pytest.mark.parametrize(
    ("eid", "kind"),
    [
        ("log:r1:000042", "log"),
        ("log:sw1:903275", "log"),
        ("topo:lab", "topo"),
        ("iface:sw1:eth2", "iface"),
        ("iface:r1:lo", "iface"),
        ("ospf_nbr:r1:10.255.0.2", "ospf_nbr"),
        ("ospf_nbr:r3:summary", "ospf_nbr"),
        ("ospf_if:r1:eth2", "ospf_if"),
        ("bgp:isp:172.16.0.1", "bgp"),
        ("bgp:r1:summary", "bgp"),
        ("route:r2:203.0.113.0/24", "route"),
        ("acl:r4:FORWARD:1", "acl"),
        ("acl:r1:INPUT:policy", "acl"),
        ("probe:ping:h1:h2", "probe"),
        ("probe:trace:h3:h4", "probe"),
        ("probe:ping:r1:10.255.0.5", "probe"),
    ],
)
def test_valid_evidence_ids(eid: str, kind: str) -> None:
    assert evidence_id_kind(eid) == kind


@pytest.mark.parametrize(
    "eid",
    [
        "",
        "log:r1:42",  # must be 6 digits
        "log:r9:000042",  # unknown device
        "topo:other",
        "ospf_nbr:isp:10.0.0.1",  # isp does not run OSPF
        "bgp:r2:summary",  # r2 does not run BGP
        "route:r1:not-a-prefix",
        "acl:r1:FORWARD:first",
        "probe:ping:h1",
        "iface:sw1:eth2 extra",
        "made_up:r1:x",
    ],
)
def test_invalid_evidence_ids(eid: str) -> None:
    assert not is_valid_evidence_id(eid)


def test_contract_prediction_example_is_valid() -> None:
    rec = PredictionRecord.model_validate(CONTRACT_PREDICTION)
    assert rec.prediction.top1_node == "sw1"
    assert rec.prediction.top3_nodes == ["sw1", "r2"]
    assert rec.prediction.cited_evidence_ids == ["iface:sw1:eth2", "probe:ping:h1:h2"]


def _with(**changes: object) -> dict:
    data = copy.deepcopy(CONTRACT_PREDICTION)
    data["prediction"].update(changes)
    return data


@pytest.mark.parametrize(
    "bad",
    [
        _with(status="no_fault"),  # no_fault status with a real fault_type
        _with(fault_type="no_fault"),  # diagnosed but no_fault
        _with(candidates=[]),  # diagnosed without candidates
        _with(
            candidates=[
                {"node": "r2", "confidence": 0.1, "reason": "x"},
                {"node": "sw1", "confidence": 0.9, "reason": "y"},
            ]
        ),  # not sorted by confidence
        _with(candidates=[{"node": "sw1", "confidence": 1.5, "reason": "x"}]),
        _with(candidates=[{"node": "r9", "confidence": 0.5, "reason": "x"}]),
        _with(fault_type="cable_cut"),
        _with(evidence=[{"evidence_id": "", "summary": "empty"}]),
        _with(unexpected_field=1),  # strict writer
    ],
)
def test_invalid_predictions_rejected(bad: dict) -> None:
    with pytest.raises(ValidationError):
        PredictionRecord.model_validate(bad)


def test_malformed_cited_id_is_accepted_for_hallucination_scoring() -> None:
    """One bad citation must not void the whole prediction; the evaluator flags it instead."""
    rec = PredictionRecord.model_validate(
        _with(evidence=[{"evidence_id": "iface:sw1", "summary": "malformed"}])
    )
    assert rec.prediction.cited_evidence_ids == ["iface:sw1"]
    assert not is_valid_evidence_id("iface:sw1")


def test_no_fault_and_escalate_predictions() -> None:
    no_fault = _with(status="no_fault", fault_type="no_fault", candidates=[], evidence=[])
    assert PredictionRecord.model_validate(no_fault).prediction.top1_node == "none"
    escalate = _with(status="escalate", candidates=[])
    assert PredictionRecord.model_validate(escalate).prediction.status == "escalate"


def test_search_logs_args_enforce_limit() -> None:
    assert SearchLogsArgs(limit=50).limit == 50
    with pytest.raises(ValidationError):
        SearchLogsArgs(limit=51)
    with pytest.raises(ValidationError):
        SearchLogsArgs(device="r9")


# ---------------------------------------------------------------- real dev data


def _dev_incidents() -> list[Path]:
    if not DEV_DIR.is_dir():
        return []
    return sorted(p for p in DEV_DIR.iterdir() if p.is_dir() and p.name.startswith("inc_"))


requires_dev_data = pytest.mark.skipif(
    not _dev_incidents(), reason="data/dev not extracted (see README: dataset v2)"
)


@requires_dev_data
def test_dev_split_index_conforms() -> None:
    index = SplitIndex.model_validate_json((DEV_DIR / "index.json").read_text(encoding="utf-8"))
    assert index.split == "dev"
    assert sorted(index.incident_ids) == [p.name for p in _dev_incidents()]


@requires_dev_data
@pytest.mark.parametrize("inc_dir", _dev_incidents(), ids=lambda p: p.name)
def test_dev_incident_conforms_to_contract(inc_dir: Path) -> None:
    def load(rel: str) -> object:
        return json.loads((inc_dir / rel).read_text(encoding="utf-8"))

    Alert.model_validate(load("alert.json"))
    Probes.model_validate(load("probes.json"))
    Label.model_validate(load("label.json"))  # evaluator-side file, validated here only
    for level in ("N0", "N1", "N2"):
        with (inc_dir / "logs" / f"{level}.jsonl").open(encoding="utf-8") as fh:
            for line in fh:
                LogRecord.model_validate_json(line)
    for category, model in SNAPSHOT_MODELS.items():
        for snap in sorted((inc_dir / "snapshots" / category).glob("*.json")):
            model.model_validate_json(snap.read_text(encoding="utf-8"))
