"""Tests for ReplayBackend: tool outputs, Live parity, input validation, and anti-leakage."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from datagen.collector import (
    RawLogEntry,
    collect_probes,
    collect_snapshots,
    extract_snapshot_evidence_ids,
)
from datagen.noise_gen import build_noise_levels
from tests.test_live_backend import FakeLabExecutor
from tools.backend_base import MAX_LOG_LIMIT, extract_evidence_ids
from tools.live_backend import LiveBackend
from tools.replay_backend import LeakageError, ReplayBackend, list_incidents
from tools.schemas import is_valid_evidence_id

DEV_DIR = Path(__file__).resolve().parent.parent / "data" / "dev"


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture()
def incident(tmp_path: Path) -> Path:
    """Build a synthetic incident with the real datagen collectors run on the fake lab.

    Using the same collectors as datagen guarantees Replay sees exactly the Live output format.
    """
    split_dir = tmp_path / "dev"
    inc = split_dir / "inc_0001"
    fake = FakeLabExecutor()

    probes = collect_probes(fake)
    _write_json(inc / "probes.json", probes)
    for category, per_device in collect_snapshots(fake).items():
        for device, payload in per_device.items():
            _write_json(inc / "snapshots" / category / f"{device}.json", payload)

    raw = [
        RawLogEntry(
            timestamp="2026-11-25T10:15:12.402Z",
            device="r1",
            source="frr",
            daemon="ospfd",
            severity="notice",
            message="[Y05P2-YJVXY] AdjChg: Nbr 10.255.0.2 on eth1: Full -> Deleted",
        )
    ]
    levels, _ = build_noise_levels(
        raw, "2026-11-25T10:14:30.000Z", "2026-11-25T10:16:30.000Z", seed=7
    )
    for level, records in levels.items():
        path = inc / "logs" / f"{level}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    _write_json(
        inc / "alert.json",
        {
            "incident_id": "inc_0001",
            "timestamp": "2026-11-25T10:15:30.000Z",
            "window_start": "2026-11-25T10:14:30.000Z",
            "window_end": "2026-11-25T10:16:30.000Z",
            "severity": "critical",
            "symptom_type": "connectivity_loss",
            "affected_hosts": ["h1"],
            "summary": "h1 cannot reach h2.",
            "observations": [],
        },
    )
    (inc / "topology.clab.yml").write_text("name: b2-net-rca\n", encoding="utf-8")
    _write_json(inc / "label.json", {"fault_type": "SECRET"})
    _write_json(split_dir / "labels_index.json", {"incidents": ["SECRET"]})
    _write_json(
        split_dir / "index.json", {"split": "dev", "count": 1, "incident_ids": ["inc_0001"]}
    )
    return inc


def _call_all_tools(backend: Any) -> dict[str, dict[str, Any]]:
    return {
        "get_topology": backend.get_topology(),
        "get_interface_status": backend.get_interface_status("sw1"),
        "get_ospf_neighbors": backend.get_ospf_neighbors("r1"),
        "get_ospf_interface": backend.get_ospf_interface("r1"),
        "get_bgp_summary": backend.get_bgp_summary("r1"),
        "get_routes": backend.get_routes("r2", prefix="203.0.113.0/24"),
        "get_acl": backend.get_acl("r1"),
        "ping": backend.ping("h1", "h2"),
        "traceroute": backend.traceroute("h1", "10.1.4.10"),
        "search_logs": backend.search_logs(device="r1", daemon="ospfd", query="AdjChg"),
    }


def test_all_10_tools(incident: Path) -> None:
    backend = ReplayBackend(incident, noise_level="N1")
    out = _call_all_tools(backend)
    assert not [name for name, res in out.items() if "error" in res]

    assert out["get_topology"]["evidence_id"] == "topo:lab"
    assert out["get_topology"]["topology_file_exists"] is True
    assert [i["evidence_id"] for i in out["get_interface_status"]["interfaces"]] == [
        "iface:sw1:eth2"
    ]
    assert out["get_ospf_neighbors"]["neighbors"][0]["evidence_id"] == "ospf_nbr:r1:10.255.0.2"
    assert out["get_ospf_interface"]["interfaces"][0]["dead_interval_ms"] == 40000
    assert out["get_bgp_summary"]["peers"][0]["evidence_id"] == "bgp:r1:172.16.0.2"
    assert [r["evidence_id"] for r in out["get_routes"]["routes"]] == ["route:r2:203.0.113.0/24"]
    assert out["get_acl"]["chains"]["FORWARD"]["rules"][0]["evidence_id"] == "acl:r1:FORWARD:1"
    assert out["ping"]["evidence_id"] == "probe:ping:h1:h2"
    assert out["traceroute"]["evidence_id"] == "probe:trace:h1:h2"
    assert out["traceroute"]["reached"] is True
    logs = out["search_logs"]
    assert logs["mode"] == "replay"
    assert logs["returned"] == len(logs["entries"])
    assert any(row["message"].endswith("Full -> Deleted") for row in logs["entries"])

    every_id = set().union(*(extract_evidence_ids(r) for r in out.values()))
    assert every_id == backend.observed_evidence_ids
    assert all(is_valid_evidence_id(e) for e in every_id)


def test_output_shape_matches_live_backend(incident: Path) -> None:
    replay = _call_all_tools(ReplayBackend(incident))
    live = _call_all_tools(LiveBackend(lab=FakeLabExecutor()))
    for name in replay:
        expected = set(live[name]) - {"mode", "collected_at"}
        assert expected <= set(replay[name]), f"{name}: missing keys {expected - set(replay[name])}"
    assert replay["search_logs"].keys() == live["search_logs"].keys()


def test_never_reads_ground_truth(incident: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    real_read_text, real_open = Path.read_text, Path.open

    def spy_read_text(self: Path, *a: Any, **kw: Any) -> str:
        opened.append(self.name)
        return real_read_text(self, *a, **kw)

    def spy_open(self: Path, *a: Any, **kw: Any) -> Any:
        opened.append(self.name)
        return real_open(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", spy_read_text)
    monkeypatch.setattr(Path, "open", spy_open)

    backend = ReplayBackend(incident, noise_level="N2")
    _call_all_tools(backend)
    backend.get_alert()
    list_incidents(incident.parent)

    assert opened, "spy did not observe any reads"
    assert not {"label.json", "labels_index.json"} & set(opened)


def test_guard_blocks_forbidden_paths(incident: Path) -> None:
    backend = ReplayBackend(incident)
    for rel in ("label.json", "../labels_index.json", "../../outside.json", "logs/../label.json"):
        with pytest.raises(LeakageError):
            backend._read_json(rel)


def test_noise_levels_and_log_paging(incident: Path) -> None:
    totals = {
        lvl: ReplayBackend(incident, lvl).search_logs()["total_matched"]
        for lvl in ("N0", "N1", "N2")
    }
    assert totals == {"N0": 200, "N1": 500, "N2": 5000}

    backend = ReplayBackend(incident, "N1")
    page1 = backend.search_logs(limit=999)
    assert page1["limit"] == MAX_LOG_LIMIT and page1["returned"] == MAX_LOG_LIMIT
    page2 = backend.search_logs(limit=MAX_LOG_LIMIT, offset=MAX_LOG_LIMIT)
    ids1 = {e["evidence_id"] for e in page1["entries"]}
    ids2 = {e["evidence_id"] for e in page2["entries"]}
    assert ids1.isdisjoint(ids2)
    assert backend.search_logs(limit="5")["returned"] == 5  # LLMs often send strings
    assert backend.search_logs(query="([unbalanced")["total_matched"] == 0  # falls back to literal


def test_results_do_not_mutate_cache(incident: Path) -> None:
    backend = ReplayBackend(incident)
    filtered = backend.get_routes("r2", prefix="203.0.113.0/24")
    filtered["routes"].clear()
    assert len(backend.get_routes("r2")["routes"]) == 1
    backend.search_logs()["entries"][0]["message"] = "tampered"
    assert backend.search_logs()["entries"][0]["message"] != "tampered"


@pytest.mark.parametrize(
    ("call", "fragment"),
    [
        (lambda b: b.get_interface_status("r1; rm -rf /"), "Unknown device"),
        (lambda b: b.get_ospf_neighbors("isp"), "does not run OSPF"),
        (lambda b: b.get_bgp_summary("r2"), "does not run BGP"),
        (lambda b: b.get_routes("sw1"), "not a router"),
        (lambda b: b.get_acl("h1"), "not supported"),
        (lambda b: b.ping("h1", "10.1.4.10; id"), "Invalid destination"),
        (lambda b: b.ping("r1", "h2"), "host-to-host"),
        (lambda b: b.ping("h1", "r4"), "host-to-host"),
        (lambda b: b.traceroute("h1", "8.8.8.8"), "host-to-host"),
        (lambda b: b.ping("h1", "h1"), "same host"),
        (lambda b: b.search_logs(device="unknown_box"), "Unknown device"),
        (lambda b: b.search_logs(daemon="sshd"), "Unknown daemon"),
        (lambda b: b.search_logs(severity="loud"), "Unknown severity"),
        (lambda b: b.search_logs(limit="many"), "integers"),
        (lambda b: b.search_logs(query="a" * 201), "too long"),
    ],
)
def test_invalid_inputs_return_errors(incident: Path, call: Any, fragment: str) -> None:
    result = call(ReplayBackend(incident))
    assert fragment in result.get("error", ""), result


def test_constructor_validation(incident: Path) -> None:
    with pytest.raises(ValueError):
        ReplayBackend(incident, noise_level="N3")
    with pytest.raises(FileNotFoundError):
        ReplayBackend(incident.parent)
    assert list_incidents(incident.parent) == [incident.parent / "inc_0001"]


# ---------------------------------------------------------------- real dev data


def _dev_incidents() -> list[Path]:
    return list_incidents(DEV_DIR) if (DEV_DIR / "index.json").is_file() else []


@pytest.mark.skipif(not _dev_incidents(), reason="data/dev not extracted (see README: dataset v2)")
@pytest.mark.parametrize("inc_dir", _dev_incidents(), ids=lambda p: p.name)
def test_dev_ground_truth_is_observable_through_tools(inc_dir: Path) -> None:
    """Every required ground-truth evidence ID must be reachable with the 10 tools.

    The label is read here by the *test* (playing evaluator), never by the backend.
    """
    backend = ReplayBackend(inc_dir, noise_level="N0")
    devices = ("r1", "r2", "r3", "r4", "r5", "isp", "sw1", "h1", "h2", "h3", "h4")
    hosts = ("h1", "h2", "h3", "h4")
    backend.get_topology()
    for dev in devices:
        for tool in (
            backend.get_interface_status,
            backend.get_ospf_neighbors,
            backend.get_ospf_interface,
            backend.get_bgp_summary,
            backend.get_routes,
            backend.get_acl,
        ):
            tool(dev)
    for src in hosts:
        for dst in hosts:
            if src != dst:
                backend.ping(src, dst)
                backend.traceroute(src, dst)
    offset = 0
    while True:
        page = backend.search_logs(limit=MAX_LOG_LIMIT, offset=offset)
        offset += page["returned"]
        if offset >= page["total_matched"] or page["returned"] == 0:
            break

    seen = backend.observed_evidence_ids
    assert all(is_valid_evidence_id(e) for e in seen)

    probes = json.loads((inc_dir / "probes.json").read_text(encoding="utf-8"))
    snapshots = {
        cat: {
            p.stem: json.loads(p.read_text(encoding="utf-8"))
            for p in (inc_dir / "snapshots" / cat).glob("*.json")
        }
        for cat in (
            "interfaces",
            "ospf_neighbors",
            "ospf_interface",
            "bgp_summary",
            "routes",
            "acl",
        )
    }
    assert extract_snapshot_evidence_ids(probes, snapshots) <= seen

    label = json.loads((inc_dir / "label.json").read_text(encoding="utf-8"))
    for group in label["ground_truth_evidence"]["required_groups"]:
        assert set(group) & seen, f"No ID of required group {group} is reachable via tools"
