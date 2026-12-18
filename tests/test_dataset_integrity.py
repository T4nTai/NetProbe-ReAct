"""Offline regression checks for release QA, Replay and lab recovery."""

import json
from unittest.mock import Mock

import pytest

from datagen import generate_dataset as generation
from datagen.collector import RawLogEntry
from datagen.lab_exec import CmdResult, LabExecutor
from datagen.noise_gen import NOISE_TARGETS, build_noise_levels
from datagen.qa import validate_incident
from datagen.scenarios import get_smoke_scenarios
from tests.test_live_backend import FakeLabExecutor
from tools.network_tools import make_session

START = "2026-12-01T00:00:00.000Z"
END = "2026-12-01T00:00:12.000Z"
EVENT = RawLogEntry(
    START,
    "r1",
    "ip_monitor",
    "kernel",
    "notice",
    "64: eth1@if70: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc noqueue "
    "state UP group default",
)


@pytest.mark.parametrize("count", [0, 51, 116, 200])
def test_fixed_counts_and_no_evidence_loss(count):
    levels, ids = build_noise_levels([EVENT] * count, START, END, 7)
    captured = set(ids.get("r1", []))
    assert len(captured) == count
    for level, rows in levels.items():
        assert len(rows) == NOISE_TARGETS[level]
        assert captured <= {row["evidence_id"] for row in rows}
        assert all(START <= row["timestamp"] <= END for row in rows)
        assert all("@if" not in row["message"] for row in rows)


def test_shared_rendering_and_xrefs():
    logs = [
        EVENT,
        RawLogEntry(START, "r2", "ip_monitor", "kernel", "notice", "altname clab-o-private"),
        RawLogEntry(
            START,
            "r1",
            "frr",
            "ospfd",
            "info",
            "[QY7PX-A76VE] Packet[DD]: Neighbor 10.255.0.2 Negotiation done (Slave).",
        ),
    ]
    levels, ids = build_noise_levels(logs, START, END, 42)
    captured = {eid for dev in ids.values() for eid in dev}
    messages = {r["evidence_id"]: r["message"] for r in levels["N2"]}
    assert not any("clab-" in msg for msg in messages.values())
    background = {msg for key, msg in messages.items() if key not in captured}
    assert all(messages[key] in background for key in captured)


def test_overflow_and_stale_logs_fail_closed():
    with pytest.raises(ValueError, match="capacity"):
        build_noise_levels([EVENT] * 201, START, END, 42)
    with pytest.raises(ValueError, match="outside"):
        build_noise_levels([EVENT], "2026-12-01T00:00:01.000Z", END, 42)


@pytest.fixture
def fake_lab(monkeypatch):
    lab = Mock(wraps=FakeLabExecutor())
    lab.prefix = "test-lab"
    lab.check_healthy = Mock(return_value=(True, "ok"))
    lab.flush_all_acls = Mock()
    lab.clear_frr_logs = Mock()
    lab.hard_reset_lab = Mock()
    monkeypatch.setattr(generation, "LinkMonitorSession", Mock())
    monkeypatch.setattr(generation.time, "sleep", lambda _: None)
    monkeypatch.setattr(generation, "collect_raw_logs", lambda *_: [])
    monkeypatch.setattr(generation.secrets, "randbits", lambda _: 42)
    return lab


def capture(lab, target):
    topology = target.parent / "topology.yml"
    topology.write_text("name: fake\n", encoding="utf8")
    return generation.generate_one_incident(
        lab, get_smoke_scenarios()[-1], target.name, "dev", target, topology
    )


@pytest.fixture
def clean_case(fake_lab, tmp_path):
    path = tmp_path / ("inc_" + "a" * 32)
    assert not capture(fake_lab, path)
    assert not validate_incident(path)
    return path


@pytest.mark.parametrize("kind", ["snapshot", "probe", "log", "nested", "raw"])
def test_private_fields_rejected_by_qa_and_replay(clean_case, kind):
    if kind in ("snapshot", "nested"):
        path = clean_case / "snapshots/interfaces/r1.json"
        payload = json.loads(path.read_bytes())
        if kind == "snapshot":
            payload["root_cause_node"] = "SENTINEL"
        else:
            payload["interfaces"][0]["unexpected"] = "SENTINEL"
        tool, args = "get_interface_status", {"device": "r1"}
    elif kind in ("probe", "raw"):
        path = clean_case / "probes.json"
        payload = json.loads(path.read_bytes())
        key = "fault_type" if kind == "probe" else "raw"
        payload["ping"]["h1->h2"][key] = "SENTINEL fault_type=no_fault"
        tool, args = "ping", {"src": "h1", "dst": "h2"}
    else:
        path = clean_case / "logs/N0.jsonl"
        rows = path.read_text(encoding="utf8").splitlines()
        payload = json.loads(rows[0])
        payload["message"] += " SENTINEL fault_type=no_fault"
        tool, args = "search_logs", {}
    content = json.dumps(payload)
    if kind == "log":
        content = "\n".join([content, *rows[1:]])
    path.write_text(content, encoding="utf8")
    assert validate_incident(clean_case)
    session = make_session("replay", clean_case, "N0")
    result = session.call(tool, **args)
    assert "error" in result and "SENTINEL" not in str(result)
    assert not session.observed_evidence_ids


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("duplicate", "Duplicate"),
        ("window", "outside"),
        ("content", "changed"),
        ("count", "count"),
        ("extra", "private"),
    ],
)
def test_log_integrity(clean_case, mutation, reason):
    path = clean_case / "logs/N0.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    if mutation == "duplicate":
        rows[1] = rows[0]
    elif mutation == "window":
        rows[0]["timestamp"] = "2000-01-01T00:00:00.000Z"
    elif mutation == "content":
        rows[0]["message"] += " changed"
    elif mutation == "count":
        rows.pop()
    else:
        rows[0]["extra"] = "unexpected"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
    assert reason in str(validate_incident(clean_case))


@pytest.mark.parametrize("method", ["clear_frr_logs", "flush_all_acls"])
def test_failed_cleanup_command_is_fatal(monkeypatch, method):
    run = Mock(return_value=CmdResult(1, "", "failure"))
    monkeypatch.setattr("datagen.lab_exec.subprocess.run", run)
    with pytest.raises(RuntimeError, match="rc=1"):
        getattr(LabExecutor(), method)()
    assert "|| true" not in str(run.call_args)


def test_acl_readback_must_confirm_baseline(monkeypatch):
    policies = "-P INPUT ACCEPT\n-P FORWARD ACCEPT\n-P OUTPUT ACCEPT\n"
    run = Mock(return_value=CmdResult(0, policies + "-A INPUT -j DROP\n", ""))
    monkeypatch.setattr("datagen.lab_exec.subprocess.run", run)
    with pytest.raises(RuntimeError, match="ACL state"):
        LabExecutor().flush_all_acls()


def test_dirty_after_reset_aborts_before_injection(fake_lab, tmp_path):
    fake_lab.clear_frr_logs.side_effect = RuntimeError("dirty")
    target = tmp_path / ("inc_" + "a" * 32)
    with pytest.raises(RuntimeError, match="dirty"):
        capture(fake_lab, target)
    fake_lab.hard_reset_lab.assert_called_once()
    generation.LinkMonitorSession.assert_not_called()
    assert not target.exists()


def test_failed_recovery_does_not_publish(fake_lab, tmp_path):
    fake_lab.flush_all_acls.side_effect = [None, RuntimeError("dirty"), None]
    target = tmp_path / ("inc_" + "a" * 32)
    assert "dirty" in str(capture(fake_lab, target))
    fake_lab.hard_reset_lab.assert_called_once()
    assert fake_lab.clear_frr_logs.call_count == 2
    assert not target.exists()
