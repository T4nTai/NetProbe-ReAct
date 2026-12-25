"""E2 rules on synthetic state plus a replay integration check on dev when available."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from baselines.base import IncidentContext, get_system
from eval.run_benchmark import run_incident
from tools.backend_base import BASELINE_TOPOLOGY, ToolBackend
from tools.network_tools import ToolSession
from tools.replay_backend import list_incidents
from tools.schemas import Diagnosis

DEV = Path(__file__).resolve().parents[1] / "data" / "dev"


@pytest.fixture
def lab() -> Mock:
    backend = Mock(spec=ToolBackend)
    backend.get_topology.return_value = BASELINE_TOPOLOGY
    backend.ospf = {}
    backend.ports = {}
    backend.bgp = {}
    backend.acl = {}
    for node in ("r1", "r2", "r3", "r4", "r5", "isp", "sw1"):
        base = {"device": node, "collected_at": "now"}
        backend.ospf[node] = {**base, "interfaces": []}
        backend.ports[node] = {**base, "interfaces": []}
        backend.acl[node] = {
            **base,
            "chains": {
                c: {"evidence_id": f"acl:{node}:{c}:policy", "policy": "ACCEPT", "rules": []}
                for c in ("INPUT", "OUTPUT", "FORWARD")
            },
        }
    for link in BASELINE_TOPOLOGY["links"]:
        for a, b in (("a", "b"), ("b", "a")):
            node, port = link[a].split(":")
            peer = link[b].split(":")[0]
            if node not in backend.ports:
                continue
            backend.ports[node]["interfaces"].append(
                {
                    "evidence_id": f"iface:{node}:{port}",
                    "ifname": port,
                    "operstate": "UP",
                    "flags": ["UP"],
                    "mtu": 1500,
                }
            )
            if node in ("sw1", "isp") or peer == "isp":
                continue
            backend.ospf[node]["interfaces"].append(
                {
                    "evidence_id": f"ospf_if:{node}:{port}",
                    "ifname": port,
                    "if_up": True,
                    "area": "0.0.0.0",
                    "mtu_bytes": 1500,
                    "cost": 10,
                    "hello_interval_ms": 10000,
                    "dead_interval_ms": 40000,
                    "nbr_adjacent_count": 2 if peer == "sw1" else 1,
                    "passive": peer.startswith("h"),
                }
            )
    for node, addr, local, remote in (
        ("r1", "172.16.0.2", 65001, 65100),
        ("isp", "172.16.0.1", 65100, 65001),
    ):
        backend.bgp[node] = {
            "device": node,
            "collected_at": "now",
            "local_as": local,
            "peer_count": 1,
            "summary_evidence_id": f"bgp:{node}:summary",
            "peers": [
                {
                    "peer_ip": addr,
                    "remote_as": remote,
                    "state": "Established",
                    "evidence_id": f"bgp:{node}:{addr}",
                }
            ],
        }
    backend.get_ospf_interface.side_effect = lambda device: backend.ospf[device]
    backend.get_interface_status.side_effect = lambda device: backend.ports[device]
    backend.get_bgp_summary.side_effect = lambda device: backend.bgp[device]
    backend.get_acl.side_effect = lambda device: backend.acl[device]
    backend.get_routes.return_value = {
        "device": "r1",
        "collected_at": "now",
        "routes": [
            {
                "prefix": p,
                "evidence_id": f"route:r1:{p}",
                "entries": [
                    {
                        "protocol": "bgp" if p.startswith("203.") else "ospf",
                        "installed": True,
                        "nexthops": [],
                    }
                ],
            }
            for p in ("10.1.2.0/24", "10.1.4.0/24", "10.1.5.0/24", "203.0.113.0/24")
        ],
    }
    return backend


def diagnose(lab: Mock, budget: int = 15) -> Diagnosis:
    session = ToolSession(lab, max_calls=budget)
    alert = {"affected_hosts": ["h2", "h1"]}
    out = get_system("E2").diagnose(IncidentContext("opaque", "N2", alert, session))
    assert out.prompt_tokens == out.completion_tokens == 0
    assert not out.visible_evidence_ids
    if out.diagnosis.status == "escalate":
        assert out.metadata["review_reason"]
        assert not out.diagnosis.recommended_actions
    assert session.tool_calls <= budget and not session.refused_calls
    assert not {"search_logs", "ping", "traceroute"} & {c.tool for c in session.call_log}
    assert set(out.diagnosis.cited_evidence_ids) <= session.observed_evidence_ids
    return out.diagnosis


@pytest.mark.parametrize(
    ("field", "value", "fault"),
    [
        ("cost", 35, "ospf_cost_misconfig"),
        ("mtu_bytes", 1440, "ospf_mtu_mismatch"),
        ("hello_interval_ms", 2000, "ospf_timer_mismatch"),
        ("dead_interval_ms", 9000, "ospf_timer_mismatch"),
    ],
)
def test_ospf_deviation(lab, field, value, fault):
    lab.ospf["r4"]["interfaces"][0][field] = value
    diag = diagnose(lab)
    assert (diag.top1_node, diag.fault_type) == ("r4", fault)
    assert diag.cited_evidence_ids == ["ospf_if:r4:eth1"]


@pytest.mark.parametrize("remote", [False, True])
def test_admin_down_distinguished_from_carrier_loss(lab, remote):
    lab.ospf["r2"]["interfaces"].pop(0)
    for node, index in (("r2", 0), ("sw1", 1)):
        admin_down = (node == "sw1") == remote
        lab.ports[node]["interfaces"][index].update(
            operstate="DOWN", flags=[] if admin_down else ["UP", "NO-CARRIER"]
        )
    diag = diagnose(lab)
    assert diag.top1_node == ("sw1" if remote else "r2")
    assert diag.fault_type == ("link_down_remote" if remote else "link_down_local")
    assert set(diag.cited_evidence_ids) == {"iface:r2:eth1", "iface:sw1:eth2"}


@pytest.mark.parametrize(
    "change", [{"state": "Idle (Admin)"}, {"remote_as": 65519}, {"peer_ip": "172.16.0.99"}]
)
def test_bgp_peer_drift(lab, change):
    lab.bgp["r1"]["peers"][0].update(change)
    diag = diagnose(lab)
    assert (diag.fault_type, diag.top1_node) == ("bgp_neighbor_misconfig", "r1")


def block(node, chain, prot, **kwargs):
    return {
        "evidence_id": f"acl:{node}:{chain}:1",
        "target": "REJECT",
        "prot": prot,
        "source": "0.0.0.0/0",
        "destination": "0.0.0.0/0",
        "in_iface": "*",
        "out_iface": "*",
        "num": 1,
        "pkts": 10,
        "bytes": 400,
        **kwargs,
    }


@pytest.mark.parametrize("port", [179, 1790])
def test_bgp_acl_requires_matching_port_and_failed_session(lab, port):
    lab.acl["r1"]["chains"]["INPUT"]["rules"] = [
        block("r1", "INPUT", "tcp", extra=f"tcp dpt:{port}")
    ]
    assert diagnose(lab).status == "no_fault"
    lab.bgp["r1"]["peers"][0]["state"] = "Active"
    diag = diagnose(lab)
    if port == 179:
        assert (diag.fault_type, diag.top1_node) == ("bgp_tcp_blocked", "r1")
        assert set(diag.cited_evidence_ids) == {"bgp:r1:172.16.0.2", "acl:r1:INPUT:1"}
    else:
        assert diag.status == "escalate"


def test_forward_acl_checks_alert_subnets_in_either_direction(lab):
    rule = block("r4", "FORWARD", "icmp", source="10.1.2.0/24", destination="10.1.5.0/24")
    lab.acl["r4"]["chains"]["FORWARD"]["rules"] = [rule]
    assert diagnose(lab).status == "no_fault"
    rule["destination"] = "10.1.4.0/24"
    diag = diagnose(lab)
    assert (diag.top1_node, diag.fault_type) == ("r4", "acl_block_traffic")


def test_clean_scan_requires_full_budget(lab):
    review = diagnose(lab, 14)
    healthy = diagnose(lab)
    assert review.status == "escalate"
    assert healthy.status == "no_fault"
    assert not review.recommended_actions and not healthy.recommended_actions


def test_missing_route_checks_isp_lan_before_diagnosing(lab):
    lab.get_routes.return_value["routes"].pop()
    assert diagnose(lab).status == "escalate"
    lab.ports["isp"]["interfaces"][1].update(operstate="DOWN", flags=[])
    diag = diagnose(lab)
    assert (diag.top1_node, diag.fault_type) == ("isp", "link_down_local")


@pytest.mark.parametrize("failure", [{"error": "collector unavailable"}, {}, {"interfaces": []}])
def test_incomplete_telemetry_is_not_healthy(lab, failure):
    lab.ospf["r1"] = failure
    assert diagnose(lab).status == "escalate"


def test_unclassified_area_drift(lab):
    lab.ospf["r1"]["interfaces"][0]["area"] = "0.0.0.1"
    assert diagnose(lab).status == "escalate"


@pytest.mark.skipif(not (DEV / "index.json").exists(), reason="dev dataset not extracted")
def test_dev_replay_is_noise_independent():
    system = get_system("E2")
    for path in list_incidents(DEV):
        first, calls, _ = run_incident(system, path, "N0", 1)
        second, _, _ = run_incident(system, path, "N2", 1)
        assert first.prediction == second.prediction
        assert first.prediction.status != "escalate", path.name
        assert first.prediction.evidence
        assert all(c["ok"] for c in calls)
        assert len(calls) == first.runtime_metrics.tool_calls <= 15
        assert set(first.prediction.cited_evidence_ids) <= set(
            first.runtime_metrics.observed_evidence_ids
        )
