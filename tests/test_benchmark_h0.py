"""Tests for baselines/base.py, the H0 baseline and eval/run_benchmark.py."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from baselines.base import DiagnosisSystem, IncidentContext, SystemOutput, get_system
from baselines.h0_hot_device import HotDeviceBaseline, classify_fault
from eval.evaluator import GroundTruthStore, build_report, evaluate
from eval.run_benchmark import run_benchmark
from tests.test_evaluator import FAULT_LABEL
from tests.test_replay_backend import incident  # noqa: F401  (pytest fixture)
from tools.network_tools import ToolSession
from tools.replay_backend import ReplayBackend
from tools.schemas import Diagnosis, PredictionRecord

DEV_DIR = Path(__file__).resolve().parent.parent / "data" / "dev"


def _entry(message: str, daemon: str = "ospfd") -> dict[str, Any]:
    return {"message": message, "daemon": daemon}


@pytest.mark.parametrize(
    ("device", "messages", "expected"),
    [
        (
            "r1",
            [("%NOTIFICATION: sent (OPEN Message Error/Bad Peer AS)", "bgpd")],
            "bgp_neighbor_misconfig",
        ),
        ("isp", [("%NOTIFICATION: received (Hold Timer Expired)", "bgpd")], "bgp_tcp_blocked"),
        (
            "r4",
            [("Hello:RECV]: RouterDeadInterval mismatch on eth2", "ospfd")],
            "ospf_timer_mismatch",
        ),
        ("r5", [("Link State Update: Unknown Neighbor 10.0.45.1", "ospfd")], "ospf_mtu_mismatch"),
        (
            "sw1",
            [("4: eth2@if18: <BROADCAST,MULTICAST> mtu 1500 master br0 state DOWN", "kernel")],
            "link_down_remote",
        ),
        (
            "r2",
            [("4: eth2@if9: <BROADCAST,MULTICAST> mtu 1500 state DOWN", "kernel")],
            "link_down_local",
        ),
        (
            "r1",
            [("AdjChg: Nbr 10.255.0.2: Full -> Deleted (InactivityTimer)", "ospfd")],
            "link_down_local",
        ),
    ],
)
def test_classify_fault_rules(device: str, messages: list[tuple[str, str]], expected: str) -> None:
    assert classify_fault(device, [_entry(m, d) for m, d in messages]) == expected


def _context(inc_dir: Path, noise: str = "N1") -> IncidentContext:
    session = ToolSession(ReplayBackend(inc_dir, noise))
    return IncidentContext(inc_dir.name, noise, session.backend.get_alert(), session, inc_dir)


@pytest.fixture
def controlled_logs(incident: Path) -> Path:  # noqa: F811
    """Isolate H0 rules from randomly sampled, self-recovered interruptions."""
    path = incident / "logs/N1.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    event = next(r for r in rows if r["message"].endswith("Full -> Deleted"))
    routine = next(r for r in rows if "SPF calculation completed" in r["message"])
    path.write_text(json.dumps(routine) + "\n" + json.dumps(event) + "\n", encoding="utf-8")
    return incident


def test_h0_on_synthetic_incident(controlled_logs: Path) -> None:
    ctx = _context(controlled_logs)
    out = HotDeviceBaseline().diagnose(ctx)
    diag = out.diagnosis
    assert diag.status == "diagnosed"
    assert diag.top1_node == "r1"  # the only real fault log line is on r1
    assert diag.fault_type == "link_down_local"
    assert diag.evidence and all(e.evidence_id.startswith("log:r1:") for e in diag.evidence)
    assert ctx.session.tool_calls == 8  # 7 counting calls + 1 fetch, within the 15-call budget
    assert {e.evidence_id for e in diag.evidence} <= ctx.session.observed_evidence_ids


def test_h0_reports_no_fault_without_anomalous_logs(controlled_logs: Path) -> None:
    log = controlled_logs / "logs/N1.jsonl"
    routine, _ = log.read_text(encoding="utf-8").splitlines()
    log.write_text(routine + "\n", encoding="utf-8")
    out = HotDeviceBaseline().diagnose(_context(controlled_logs))
    assert out.diagnosis.status == "no_fault"
    assert out.diagnosis.fault_type == "no_fault"


def test_get_system_registry() -> None:
    assert get_system("H0").name == "H0"
    with pytest.raises(ValueError):
        get_system("Z9")


class _Crashy(DiagnosisSystem):
    name = "B0"

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        raise RuntimeError("boom")


class _Lazy(DiagnosisSystem):
    name = "B1"

    def __init__(self) -> None:
        self.calls = 0

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        self.calls += 1
        ctx.session.call("get_topology")
        return SystemOutput(
            Diagnosis(status="no_fault", fault_type="no_fault"),
            prompt_tokens=100,
            completion_tokens=10,
            extra_observed_ids={"iface:sw1:eth2"},
        )


def test_run_benchmark_writes_predictions_and_resumes(incident: Path, tmp_path: Path) -> None:  # noqa: F811
    split_dir, out = incident.parent, tmp_path / "preds"
    system = _Lazy()
    summary = run_benchmark(system, split_dir, out, ["N0", "N2"], runs=2, verbose=False)
    assert summary.written == 4 and not summary.failed

    pred = out / "dev" / "B1" / "N2" / "run2" / "inc_0001.json"
    record = PredictionRecord.model_validate_json(pred.read_text(encoding="utf-8"))
    assert (record.system, record.noise_level, record.run_id) == ("B1", "N2", 2)
    assert record.runtime_metrics.tool_calls == 1
    assert record.runtime_metrics.total_tokens == 110
    assert set(record.runtime_metrics.observed_evidence_ids) == {"topo:lab", "iface:sw1:eth2"}
    calls = (pred.parent / "inc_0001.calls.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(calls[0])["tool"] == "get_topology"

    again = run_benchmark(system, split_dir, out, ["N0", "N2"], runs=2, resume=True, verbose=False)
    assert again.skipped == 4 and again.written == 0 and system.calls == 4


def test_crash_is_logged_and_scored_as_missing(incident: Path, tmp_path: Path) -> None:  # noqa: F811
    (incident / "label.json").write_text(json.dumps(FAULT_LABEL), encoding="utf-8")
    out = tmp_path / "preds"
    summary = run_benchmark(_Crashy(), incident.parent, out, ["N1"], runs=2, verbose=False)
    assert summary.failed == ["N1/run1/inc_0001", "N1/run2/inc_0001"]
    run_dir = out / "dev" / "B0" / "N1" / "run1"
    assert "RuntimeError: boom" in (run_dir / "inc_0001.error.txt").read_text(encoding="utf-8")
    assert not (run_dir / "inc_0001.json").exists()
    result = evaluate(out.rglob("*.json"), GroundTruthStore(incident.parent))
    assert not result.errors
    assert [(s.run_id, s.status) for s in result.scores] == [(1, "missing"), (2, "missing")]
    overall = build_report(result)["groups"][0]["overall"]
    assert overall["coverage"] == overall["rca_accuracy"] == 0.0
    assert overall["n_missing"] == 2

    (run_dir / "inc_0001.json").write_text("{", encoding="utf-8")
    result = evaluate(out.rglob("*.json"), GroundTruthStore(incident.parent))
    assert [(s.run_id, s.status) for s in result.scores] == [(1, "invalid"), (2, "missing")]


def test_run_manifest_scores_only_selected_incidents(incident: Path, tmp_path: Path) -> None:  # noqa: F811
    split_dir = incident.parent
    split_index = {"split": "dev", "count": 2, "incident_ids": ["inc_0001", "inc_0002"]}
    (split_dir / "index.json").write_text(json.dumps(split_index), encoding="utf-8")
    (incident / "label.json").write_text(json.dumps(FAULT_LABEL), encoding="utf-8")
    out = tmp_path / "preds"
    summary = run_benchmark(
        _Lazy(), split_dir, out, ["N1"], incident_ids=["inc_0001"], verbose=False
    )
    assert summary.written == 1
    run_dir = out / "dev" / "B1" / "N1" / "run1"
    (run_dir / "inc_0002.json").write_text("{", encoding="utf-8")
    result = evaluate(out.rglob("*.json"), GroundTruthStore(split_dir))
    assert not result.errors
    assert [(s.incident_id, s.status) for s in result.scores] == [("inc_0001", "no_fault")]


@pytest.mark.skipif(not (DEV_DIR / "index.json").is_file(), reason="data/dev not extracted")
def test_h0_end_to_end_on_dev(tmp_path: Path) -> None:
    summary = run_benchmark(get_system("H0"), DEV_DIR, tmp_path, ["N1"], verbose=False)
    assert summary.written == 36 and not summary.failed

    result = evaluate(sorted((tmp_path / "dev").rglob("*.json")), GroundTruthStore(DEV_DIR))
    assert not result.errors
    overall = build_report(result)["groups"][0]["overall"]
    assert overall["coverage"] == 1.0
    assert overall["hallucination_rate"] == 0.0  # H0 only cites IDs returned by its own tool calls
    assert overall["over_budget"] == 0
    # Weak by design, but better than chance on the logged faults.
    assert 0.2 < overall["rca_accuracy"] < 0.9
