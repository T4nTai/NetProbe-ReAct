"""Regression tests verifying all 5 dataset v2 audit fixes."""

from __future__ import annotations

import re
from pathlib import Path

from datagen.collector import RawLogEntry
from datagen.noise_gen import build_noise_levels
from datagen.qa import ALLOWED_LOG_SOURCES, FRR_XREF_TAG_RE, _config_signature
from datagen.scenarios import build_disjoint_dev_test_catalog
from tests.test_live_backend import FakeLabExecutor
from tools.live_backend import LiveBackend


def test_fix1_topology_mtu_1500() -> None:
    topo = Path("lab/topology.clab.yml").read_text(encoding="utf-8")
    assert topo.count("mtu: 1500") == 11, f"Expected mtu: 1500 on all 11 links, got {topo.count('mtu: 1500')}"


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
        }
        dev_sigs.add(_config_signature(lbl))

    overlaps = []
    for s in test:
        lbl = {
            "fault_type": s.fault_type,
            "root_cause_node": s.root_cause_node,
            "root_cause_interface": s.root_cause_interface,
            "scenario_key": s.scenario_key,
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
        root_cause_node="sw1",
    )
    assert len(levels["N0"]) == 50
    assert len(levels["N1"]) == 500
    assert len(levels["N2"]) == 5000

    n2 = levels["N2"]
    sources = {r["source"] for r in n2}
    assert sources == ALLOWED_LOG_SOURCES, f"Unexpected sources: {sources}"

    frr_lines = [r for r in n2 if r["source"] == "frr"]
    assert len(frr_lines) > 3000
    assert all(FRR_XREF_TAG_RE.match(r["message"]) for r in frr_lines), "Some FRR noise lacks [XXXXX-XXXXX] tag"

    # Verify red-herring entries exist on non-root-cause devices and NEVER on root_cause_node
    red_herrings = [r for r in n2 if "transient" in r["message"].lower() or "remains" in r["message"].lower()]
    assert len(red_herrings) > 50
    assert all(r["device"] != "sw1" for r in red_herrings)

    # Verify real log ID preserved across N0, N1, N2
    real_eid = real_ids["r1"][0]
    for lvl in ("N0", "N1", "N2"):
        assert any(r["evidence_id"] == real_eid for r in levels[lvl])
