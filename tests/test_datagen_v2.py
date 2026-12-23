"""Regression tests for dataset collection, split isolation, and label-independent noise."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from datagen import generate_dataset as generation
from datagen.collector import RawLogEntry, TelemetryError
from datagen.generate_dataset import _can_resume
from datagen.noise_gen import NOISE_DEVICES, NOISE_GENERATOR_VERSION, build_noise_levels
from datagen.qa import ALLOWED_LOG_SOURCES, FRR_XREF_TAG_RE, _config_signature
from datagen.scenarios import build_disjoint_dev_test_catalog, get_smoke_scenarios
from tests.test_live_backend import FakeLabExecutor
from tools.live_backend import LiveBackend


def test_fix1_topology_mtu_1500() -> None:
    topo = Path("lab/topology.clab.yml").read_text(encoding="utf-8")
    assert topo.count("mtu: 1500") == 11, "Expected mtu: 1500 on all 11 links"


def test_fix3_frr10_ospf_keys_not_none() -> None:
    backend = LiveBackend(lab=FakeLabExecutor())
    ospf_if = backend.get_ospf_interface("r1")["interfaces"][0]
    assert ospf_if["hello_interval_ms"] == 10000
    assert ospf_if["dead_interval_ms"] == 40000

    nbr = backend.get_ospf_neighbors("r1")["neighbors"][0]
    assert nbr["priority"] == 10
    assert nbr["state"] == "Full/DROther"
    assert nbr["dead_time_msec"] == 36100


def test_fix4_dev_test_zero_overlap() -> None:
    dev, test = build_disjoint_dev_test_catalog()
    assert len(dev) == 36
    assert len(test) == 81

    dev_sigs = set()
    for s in dev:
        lbl = {
            "fault_type": s.fault_type,
            "root_cause_node": s.root_cause_node,
            "root_cause_interface": s.root_cause_interface,
            "scenario_key": s.scenario_key,
            "fault_params": s.params,
        }
        dev_sigs.add(_config_signature(lbl))

    overlaps = []
    for s in test:
        lbl = {
            "fault_type": s.fault_type,
            "root_cause_node": s.root_cause_node,
            "root_cause_interface": s.root_cause_interface,
            "scenario_key": s.scenario_key,
            "fault_params": s.params,
        }
        sig = _config_signature(lbl)
        if sig in dev_sigs:
            overlaps.append((s.scenario_key, sig))

    assert not overlaps, f"Found dev/test overlaps: {overlaps}"


def test_fix5_noise_indistinguishable_and_no_syslog() -> None:
    raw = [
        RawLogEntry(
            timestamp="2026-11-25T10:15:12.402Z",
            device="r1",
            source="frr",
            daemon="ospfd",
            severity="notice",
            message="[Y05P2-YJVXY] AdjChg: Nbr 10.255.0.2 on eth1: Full -> Deleted",
        ),
    ]
    levels, real_ids = build_noise_levels(
        raw_logs=raw,
        window_start="2026-11-25T10:14:30.000Z",
        window_end="2026-11-25T10:16:30.000Z",
        seed=42,
    )
    assert len(levels["N0"]) == 200
    assert len(levels["N1"]) == 500
    assert len(levels["N2"]) == 5000

    n2 = levels["N2"]
    sources = {r["source"] for r in n2}
    assert sources == ALLOWED_LOG_SOURCES, f"Unexpected sources: {sources}"

    frr_lines = [r for r in n2 if r["source"] == "frr"]
    assert len(frr_lines) > 3000
    assert all(FRR_XREF_TAG_RE.match(r["message"]) for r in frr_lines), "Missing FRR tag"

    # Every logging device can receive self-recovered events, including a fault's source.
    red_herrings = [
        r for r in n2 if "transient" in r["message"].lower() or "remains" in r["message"].lower()
    ]
    assert len(red_herrings) > 50
    assert {r["device"] for r in red_herrings} == set(NOISE_DEVICES)

    # Verify real log ID preserved across N0, N1, N2
    real_eid = real_ids["r1"][0]
    for lvl in ("N0", "N1", "N2"):
        assert any(r["evidence_id"] == real_eid for r in levels[lvl])


@pytest.mark.parametrize("seed", [7, 42, 2001, 2117])
def test_noise_is_reproducible_and_preserves_nested_levels(seed: int) -> None:
    args = {
        "raw_logs": [],
        "window_start": "2026-11-25T10:14:30.000Z",
        "window_end": "2026-11-25T10:16:30.000Z",
        "seed": seed,
    }
    levels, real_ids = build_noise_levels(**args)
    assert (levels, real_ids) == build_noise_levels(**args)
    ids = {level: {r["evidence_id"] for r in records} for level, records in levels.items()}
    assert ids["N0"] <= ids["N1"] <= ids["N2"]
    for level, records in levels.items():
        assert len(ids[level]) == len(records)
        assert records == sorted(records, key=lambda r: (r["timestamp"], r["evidence_id"]))


@pytest.mark.parametrize("device", NOISE_DEVICES)
def test_background_noise_is_independent_of_real_log_device(device: str) -> None:
    def generate(real_device: str) -> list[dict]:
        raw = [
            RawLogEntry(
                timestamp="2026-11-25T10:15:12.402Z",
                device=real_device,
                source="ip_monitor",
                daemon="kernel",
                severity="warning",
                message="4: eth1: state DOWN",
            )
        ]
        levels, real_ids = build_noise_levels(
            raw, "2026-11-25T10:14:30.000Z", "2026-11-25T10:16:30.000Z", seed=42
        )
        captured_ids = set(real_ids[real_device])
        return [r for r in levels["N2"] if r["evidence_id"] not in captured_ids]

    noise = generate(device)
    assert noise == generate("r1")
    recovered_devices = {
        r["device"]
        for r in noise
        if "transient" in r["message"].lower() or "remains" in r["message"].lower()
    }
    assert device in recovered_devices


@pytest.mark.parametrize("version", [None, 2, 3, NOISE_GENERATOR_VERSION])
def test_resume_regenerates_incidents_with_older_noise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: int | None
) -> None:
    metadata = {} if version is None else {"noise_generator_version": version}
    spec = get_smoke_scenarios()[0]
    metadata["alert_generator_version"] = generation.ALERT_GENERATOR_VERSION
    metadata["dataset_version"] = generation.VERSION
    metadata["scenario_sha256"] = generation.scenario_digest(spec)
    label = {
        "incident_id": tmp_path.name,
        "split": "dev",
        "scenario_key": spec.scenario_key,
        "fault_type": spec.fault_type,
        "root_cause_node": spec.root_cause_node,
        "root_cause_interface": spec.root_cause_interface,
        "metadata": metadata,
    }
    (tmp_path / "label.json").write_text(json.dumps(label), encoding="utf-8")
    monkeypatch.setattr("datagen.generate_dataset.validate_incident", lambda _: [])
    assert _can_resume(tmp_path, spec, "dev") == (version == NOISE_GENERATOR_VERSION)
    assert not _can_resume(tmp_path, get_smoke_scenarios()[1], "dev")
    metadata.pop("alert_generator_version")
    (tmp_path / "label.json").write_text(json.dumps(label), encoding="utf-8")
    assert not _can_resume(tmp_path, spec, "dev")


@pytest.mark.parametrize("effect_confirmed", [False, True])
def test_capture_failure_restores_lab_and_preserves_previous_incident(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    effect_confirmed: bool,
) -> None:
    lab = Mock()
    lab.check_healthy.return_value = (True, "ok")
    lab.wait_healthy.return_value = False
    monitor = Mock()
    injector = Mock()
    injector.wait_for_effect.return_value = effect_confirmed
    probes = Mock(side_effect=TelemetryError("collector command failed"))
    monkeypatch.setattr(generation, "collect_probes", probes)
    monkeypatch.setattr(generation, "make_injector", lambda spec: injector)
    monkeypatch.setattr(generation, "LinkMonitorSession", lambda **kwargs: monitor)
    out_dir = tmp_path / "inc_0001"
    out_dir.mkdir()
    previous_label = out_dir / "label.json"
    previous_label.write_text("previous", encoding="utf-8")

    errors = generation.generate_one_incident(
        lab, get_smoke_scenarios()[0], out_dir.name, "dev", out_dir, tmp_path / "topology.yml"
    )

    assert ("collector command failed" if effect_confirmed else "could not be confirmed") in errors[
        0
    ]
    assert probes.called is effect_confirmed
    injector.revert.assert_called_once_with(lab)
    monitor.stop.assert_called_once()
    lab.hard_reset_lab.assert_called_once()
    assert previous_label.read_text(encoding="utf-8") == "previous"
    assert list(tmp_path.iterdir()) == [out_dir]


def test_full_generation_excludes_failed_incidents_from_indexes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = get_smoke_scenarios()[:2]
    monkeypatch.setattr(sys, "argv", ["generate_dataset", "--full", "--out", str(tmp_path)])
    monkeypatch.setattr(
        generation, "build_disjoint_dev_test_catalog", lambda: ([first, second], [])
    )
    capture = Mock(side_effect=[["unconfirmed effect"], []])
    # This index-publication test intentionally supplies a two-case catalog.
    monkeypatch.setattr(generation, "validate_catalog", lambda *_: [])
    monkeypatch.setattr(generation, "generate_one_incident", capture)
    assert generation.main() == 1
    index = json.loads((tmp_path / "dev/index.json").read_bytes())
    labels = json.loads((tmp_path / "dev/labels_index.json").read_bytes())
    assert index["count"] == labels["count"] == 1
    _, accepted = capture.call_args_list
    assert index["incident_ids"] == [accepted.args[2]]
    assert [item["incident_id"] for item in labels["incidents"]] == index["incident_ids"]
    assert labels["incidents"][0]["scenario_key"] == accepted.args[1].scenario_key


@pytest.mark.parametrize("qa_errors", [[], ["invalid snapshot"]])
def test_generation_publishes_only_after_qa(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    qa_errors: list[str],
) -> None:
    lab = FakeLabExecutor()
    monkeypatch.setattr(lab, "prefix", "test-lab", raising=False)
    monkeypatch.setattr(lab, "check_healthy", lambda: (True, "ok"), raising=False)
    monkeypatch.setattr(lab, "flush_all_acls", lambda: None, raising=False)
    monkeypatch.setattr(lab, "clear_frr_logs", lambda: None, raising=False)
    monitor = Mock()
    monitor.stop.return_value = []
    monkeypatch.setattr(generation, "LinkMonitorSession", lambda **kwargs: monitor)
    monkeypatch.setattr(generation.time, "sleep", lambda _: None)
    monkeypatch.setattr(generation, "collect_raw_logs", lambda lab, events: [])
    topology = tmp_path / "topology.clab.yml"
    topology.write_text("name: test-lab\n", encoding="utf-8")
    out_dir = tmp_path / ("inc_" + "a" * 32)
    out_dir.mkdir()
    previous = out_dir / "previous.txt"
    previous.write_text("previous", encoding="utf-8")
    real_validate = generation.validate_incident

    def check_staged(incident: Path) -> list[str]:
        assert incident != out_dir
        assert previous.is_file()
        assert not real_validate(incident)
        return qa_errors

    monkeypatch.setattr(generation, "validate_incident", check_staged)
    assert (
        generation.generate_one_incident(
            lab, get_smoke_scenarios()[-1], out_dir.name, "dev", out_dir, topology
        )
        == qa_errors
    )

    assert previous.is_file() == bool(qa_errors)
    assert (out_dir / "label.json").is_file() == (not qa_errors)
    assert sorted(tmp_path.iterdir()) == sorted([out_dir, topology])
    if not qa_errors:
        assert not real_validate(out_dir)
        alert_path = out_dir / "alert.json"
        alert = json.loads(alert_path.read_bytes())
        alert["summary"] = "Label-specific template"
        alert_path.write_text(json.dumps(alert), encoding="utf-8")
        assert "Alert does not match measured probe symptoms" in real_validate(out_dir)
