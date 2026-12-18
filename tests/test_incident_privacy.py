"""Regression tests for opaque case identities and measurement-only alerts."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from baselines.base import SystemOutput
from datagen import generate_dataset as generation
from datagen.alert_gen import diagnostic_alert, generate_alert
from datagen.lab_exec import EXPECTED_HOP_IPS
from datagen.qa import is_opaque_id, validate_index_no_leakage
from datagen.scenarios import get_smoke_scenarios
from eval.run_benchmark import run_benchmark, run_incident
from tools.schemas import Alert, Diagnosis


def alert_for(probes, case="inc_0001"):
    data = generate_alert(case, probes, "2026-12-05T00:01:00.000Z")
    Alert.model_validate(data)
    return data


def test_identical_measurements_ignore_scenario_metadata_and_identity():
    probes = {"ping": {}, "traceroute": {}}
    reference = alert_for(probes)
    assert reference["window_start"] == "2026-12-04T23:58:00.000Z"
    assert reference["window_end"] == reference["timestamp"]
    assert reference["symptom_type"] == "degraded_or_alarm"
    assert reference["affected_hosts"] == reference["observations"] == []
    for spec in get_smoke_scenarios():
        measured = {**probes, "fault_type": spec.fault_type, "region": spec.region}
        other = alert_for(measured, "inc_" + "f" * 32)
        assert other == {**reference, "incident_id": other["incident_id"]}
        assert not any(s.fault_type in json.dumps(other) for s in get_smoke_scenarios())


@pytest.mark.parametrize(
    ("dst", "symptom"),
    [
        ("h2", "connectivity_loss"),
        ("h4", "external_unreachable"),
    ],
)
def test_packet_loss_is_reported_without_inventing_outage(dst, symptom):
    ping = {"src": "h1", "dst": dst, "loss_pct": 20}
    result = alert_for({"ping": {f"h1->{dst}": ping}, "traceroute": {}})
    assert result["symptom_type"] == symptom
    assert result["affected_hosts"] == ["h1", dst]
    assert "20% packet loss" in result["observations"][0]
    assert "cannot reach" not in result["summary"]


def test_detour_requires_a_completed_trace_longer_than_design():
    hops = EXPECTED_HOP_IPS["h1", "h2"]
    trace = {"reached": True, "hops": hops}
    probes = {"ping": {}, "traceroute": {"h1->h2": trace}}
    assert alert_for(probes)["symptom_type"] == "degraded_or_alarm"
    trace["hops"] = [*hops, "extra"]
    assert alert_for(probes)["symptom_type"] == "suboptimal_routing"
    trace["reached"] = False
    assert alert_for(probes)["symptom_type"] == "degraded_or_alarm"


def test_legacy_templates_share_one_diagnostic_request():
    common = alert_for({"ping": {}, "traceroute": {}})
    for text in ("Routing health monitor detected an OSPF adjacency drop", "Transient warning"):
        legacy = {**common, "summary": text, "observations": [text], "scenario_key": "hidden"}
        assert diagnostic_alert(legacy) == diagnostic_alert(common)
        assert legacy["summary"] == text
    assert (
        not {"incident_id", "window_start", "window_end", "timestamp"}
        & diagnostic_alert(common).keys()
    )
    assert "scenario_key" not in diagnostic_alert(legacy)


def test_runner_keeps_original_id_only_for_routing(tmp_path):
    folder = tmp_path / "inc_0001"
    folder.mkdir()
    raw = alert_for({"ping": {}, "traceroute": {}})
    raw["summary"] = "Legacy label-specific template"
    (folder / "alert.json").write_text(json.dumps(raw), encoding="utf-8")
    system = Mock()
    system.name = "H0"
    system.diagnose.return_value = SystemOutput(Diagnosis(status="no_fault", fault_type="no_fault"))
    record, calls, _ = run_incident(system, folder, "N1", 1)
    ctx = system.diagnose.call_args.args[0]
    assert not calls and record.incident_id == folder.name
    assert is_opaque_id(ctx.incident_id, "dev")
    assert ctx.incident_dir is None
    assert "incident_id" not in ctx.alert
    assert ctx.alert["summary"] != raw["summary"]
    assert json.loads((folder / "alert.json").read_bytes()) == raw


def test_runner_shuffles_legacy_order_and_preserves_record_ids(tmp_path, monkeypatch):
    split = tmp_path / "dev"
    ids = ["inc_0001", "inc_0002"]
    for case in ids:
        directory = split / case
        directory.mkdir(parents=True)
        raw = alert_for({"ping": {}, "traceroute": {}}, case)
        (directory / "alert.json").write_text(json.dumps(raw), encoding="utf-8")
    rng = Mock()
    rng.shuffle.side_effect = lambda cases: cases.reverse()
    monkeypatch.setattr("eval.run_benchmark.secrets.SystemRandom", lambda: rng)
    system = Mock()
    system.name = "H0"
    system.diagnose.return_value = SystemOutput(Diagnosis(status="no_fault", fault_type="no_fault"))
    summary = run_benchmark(system, split, tmp_path / "out", ["N0"], verbose=False)
    assert summary.written == 2
    folder = tmp_path / "out/dev/H0/N0/run1"
    assert json.loads((folder / "_run.json").read_bytes())["incident_ids"] == ids[::-1]
    assert all(json.loads((folder / f"{i}.json").read_bytes())["incident_id"] == i for i in ids)


@pytest.mark.parametrize("split", ["dev", "test", "smoke"])
def test_capture_order_uses_random_ids_and_resumes_before_index(tmp_path, monkeypatch, split):
    specs = get_smoke_scenarios()[:3]
    random_ids = ["b" * 32, "c" * 32, "a" * 32]
    monkeypatch.setattr(generation.secrets, "token_hex", Mock(side_effect=random_ids))
    plan = generation._plan(tmp_path, split, specs)
    assert [spec for _, spec in plan] == [specs[2], specs[0], specs[1]]
    assert all(is_opaque_id(i, split) for i, _ in plan)
    for case, spec in plan:
        directory = tmp_path / case
        directory.mkdir()
        label = {"incident_id": case, "scenario_key": spec.scenario_key, "split": split}
        (directory / "label.json").write_text(json.dumps(label), encoding="utf-8")
    assert generation._plan(tmp_path, split, specs[::-1]) == plan


def test_legacy_output_rejected_before_capture_or_index_update(tmp_path, monkeypatch):
    (tmp_path / "test/inc_0037").mkdir(parents=True)
    (tmp_path / "dev").mkdir()
    index = tmp_path / "dev/index.json"
    index.write_text("existing index", encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["generate_dataset", "--full", "--resume", "--out", str(tmp_path)]
    )
    capture = Mock()
    monkeypatch.setattr(generation, "generate_one_incident", capture)
    with pytest.raises(SystemExit) as exc:
        generation.main()
    assert exc.value.code == 2
    capture.assert_not_called()
    assert index.read_text(encoding="utf-8") == "existing index"


def test_opaque_index_disallows_mixed_or_unsorted_ids(tmp_path: Path):
    a, b = "inc_" + "a" * 32, "inc_" + "b" * 32

    def errors(ids):
        index = {"split": "dev", "count": len(ids), "incident_ids": ids}
        (tmp_path / "index.json").write_text(json.dumps(index), encoding="utf-8")
        return validate_index_no_leakage(tmp_path)

    assert not errors([a, b])
    assert not errors(["inc_0001", "inc_0002"])  # archived v3
    assert errors([a, "inc_0002"])
    assert errors([a, a])
    assert errors([b, a])
    assert errors(["inc_acl_block_traffic"])
