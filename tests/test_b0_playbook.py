"""Tests for the B0 playbook baseline on a fake, fully controllable lab state."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from baselines.b0_playbook import ADJACENCY_IFACES, NODE_TO_RID, PlaybookBaseline, _alert_pairs
from baselines.base import IncidentContext, get_system
from eval.evaluator import GroundTruthStore, build_report, evaluate
from eval.run_benchmark import run_benchmark
from tools.backend_base import ToolBackend
from tools.network_tools import ToolSession

DEV_DIR = Path(__file__).resolve().parent.parent / "data" / "dev"
UP = ["BROADCAST", "MULTICAST", "UP", "LOWER_UP"]
IFACES = {
    "r1": ["eth1", "eth2", "eth3", "eth4"],
    "r2": ["eth1", "eth2"],
    "r3": ["eth1"],
    "r4": ["eth1", "eth2", "eth3"],
    "r5": ["eth1", "eth2", "eth3"],
    "isp": ["eth1", "eth2"],
    "sw1": ["eth1", "eth2", "eth3"],
}
PASSIVE = {("r2", "eth2"), ("r4", "eth3"), ("r5", "eth3")}


class FakeLab(ToolBackend):
    """Healthy lab state that tests perturb to create one fault at a time."""

    def __init__(self) -> None:
        self.links = {
            d: {i: {"flags": list(UP), "mtu": 1500} for i in ifs} for d, ifs in IFACES.items()
        }
        self.ospf_if = {
            r: {
                i: {
                    "cost": 10,
                    "hello": 10_000,
                    "dead": 40_000,
                    "mtu": 1500,
                    "passive": (r, i) in PASSIVE,
                }
                for i in IFACES[r]
                if i != "eth4"
            }
            for r in ("r1", "r2", "r3", "r4", "r5")
        }
        self.nbr_state = {
            (a, b): "Full/-" for pair in ADJACENCY_IFACES for a in pair for b in pair if a != b
        }
        self.bgp = {
            "r1": {"peer_ip": "172.16.0.2", "remote_as": 65100, "state": "Established"},
            "isp": {"peer_ip": "172.16.0.1", "remote_as": 65001, "state": "Established"},
        }
        self.acl: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self.ping_loss: dict[tuple[str, str], float] = {}

    def search_logs(self, **_: Any) -> dict[str, Any]:
        return {"total_matched": 0, "returned": 0, "entries": []}

    def get_topology(self) -> dict[str, Any]:
        return {"evidence_id": "topo:lab"}

    def get_interface_status(self, device: str) -> dict[str, Any]:
        return {
            "interfaces": [
                {
                    "evidence_id": f"iface:{device}:{i}",
                    "ifname": i,
                    "flags": v["flags"],
                    "mtu": v["mtu"],
                }
                for i, v in self.links[device].items()
            ]
        }

    def get_ospf_neighbors(self, device: str) -> dict[str, Any]:
        nbrs = [
            {
                "evidence_id": f"ospf_nbr:{device}:{NODE_TO_RID[b]}",
                "neighbor_id": NODE_TO_RID[b],
                "state": s,
            }
            for (a, b), s in sorted(self.nbr_state.items())
            if a == device and s is not None
        ]
        return {"summary_evidence_id": f"ospf_nbr:{device}:summary", "neighbors": nbrs}

    def get_ospf_interface(self, device: str) -> dict[str, Any]:
        return {
            "interfaces": [
                {
                    "evidence_id": f"ospf_if:{device}:{i}",
                    "ifname": i,
                    "if_up": "UP" in self.links[device][i]["flags"],
                    "cost": v["cost"],
                    "mtu_bytes": v["mtu"],
                    "hello_interval_ms": v["hello"],
                    "dead_interval_ms": v["dead"],
                    "passive": v["passive"],
                }
                for i, v in self.ospf_if[device].items()
            ]
        }

    def get_bgp_summary(self, device: str) -> dict[str, Any]:
        peer = {"evidence_id": f"bgp:{device}:{self.bgp[device]['peer_ip']}", **self.bgp[device]}
        return {"summary_evidence_id": f"bgp:{device}:summary", "peers": [peer]}

    def get_routes(self, device: str, prefix: str | None = None) -> dict[str, Any]:
        return {"routes": []}

    def get_acl(self, device: str) -> dict[str, Any]:
        chains = {}
        for chain in ("INPUT", "FORWARD", "OUTPUT"):
            rules = [
                {"evidence_id": f"acl:{device}:{chain}:{n}", "num": n, **r}
                for n, r in enumerate(self.acl.get(device, {}).get(chain, []), start=1)
            ]
            chains[chain] = {
                "evidence_id": f"acl:{device}:{chain}:policy",
                "policy": "ACCEPT",
                "rules": rules,
            }
        return {"chains": chains}

    def ping(self, src: str, dst: str) -> dict[str, Any]:
        loss = self.ping_loss.get((src, dst), 0.0)
        return {"evidence_id": f"probe:ping:{src}:{dst}", "loss_pct": loss}

    def traceroute(self, src: str, dst: str) -> dict[str, Any]:
        return {"evidence_id": f"probe:trace:{src}:{dst}", "reached": True, "hops": []}

    # helpers to inject faults
    def drop_adjacency(self, a: str, b: str) -> None:
        self.nbr_state[(a, b)] = self.nbr_state[(b, a)] = None


def _alert(symptom: str = "degraded_or_alarm", obs: list[str] | None = None) -> dict[str, Any]:
    return {"summary": "alert", "symptom_type": symptom, "observations": obs or []}


def _run(lab: FakeLab, alert: dict[str, Any]) -> tuple[Any, ToolSession]:
    session = ToolSession(lab)
    out = PlaybookBaseline().diagnose(IncidentContext("inc_x", "N1", alert, session))
    return out.diagnosis, session


PING_H1_H2 = ["ICMP ping from h1 (10.1.2.10) to h2 (10.1.4.10): 100% packet loss"]


def _healthy(lab: FakeLab) -> None:
    pass


def _admin_down_r1_eth3(lab: FakeLab) -> None:
    lab.links["r1"]["eth3"]["flags"] = ["BROADCAST", "MULTICAST"]
    lab.links["r5"]["eth1"]["flags"] = ["NO-CARRIER", "BROADCAST", "MULTICAST", "UP"]
    lab.drop_adjacency("r1", "r5")


def _admin_down_r5_eth1(lab: FakeLab) -> None:  # the far end of r1:eth3 is the culprit
    lab.links["r5"]["eth1"]["flags"] = ["BROADCAST", "MULTICAST"]
    lab.links["r1"]["eth3"]["flags"] = ["NO-CARRIER", "BROADCAST", "MULTICAST", "UP"]
    lab.drop_adjacency("r1", "r5")


def _sw1_port_to_r2_down(lab: FakeLab) -> None:
    lab.links["sw1"]["eth2"]["flags"] = ["BROADCAST", "MULTICAST"]
    lab.links["r2"]["eth1"]["flags"] = ["NO-CARRIER", "BROADCAST", "MULTICAST", "UP"]
    lab.drop_adjacency("r1", "r2")
    lab.drop_adjacency("r2", "r3")


def _mtu_r4_eth2(lab: FakeLab) -> None:
    lab.ospf_if["r4"]["eth2"]["mtu"] = 1450
    lab.nbr_state[("r5", "r4")] = "ExStart/-"
    lab.nbr_state[("r4", "r5")] = "Exchange/-"


def _timer_r5_eth1(lab: FakeLab) -> None:
    lab.ospf_if["r5"]["eth1"].update(hello=20_000, dead=80_000)
    lab.drop_adjacency("r1", "r5")


def _bgp_wrong_as_isp(lab: FakeLab) -> None:
    lab.bgp["isp"].update(remote_as=65099, state="Idle")
    lab.bgp["r1"]["state"] = "Idle"


def _bgp_shutdown_r1(lab: FakeLab) -> None:
    lab.bgp["r1"]["state"] = "Idle (Admin)"
    lab.bgp["isp"]["state"] = "Active"


def _bgp_tcp_blocked_isp(lab: FakeLab) -> None:
    lab.bgp["r1"]["state"] = lab.bgp["isp"]["state"] = "Connect"
    rule = {
        "target": "REJECT",
        "prot": "tcp",
        "extra": "tcp dpt:179",
        "pkts": 3,
        "source": "0.0.0.0/0",
        "destination": "0.0.0.0/0",
    }
    lab.acl["isp"] = {"OUTPUT": [rule]}


def _ebgp_link_down_isp(lab: FakeLab) -> None:
    lab.bgp["r1"]["state"] = lab.bgp["isp"]["state"] = "Active"
    lab.links["isp"]["eth1"]["flags"] = ["BROADCAST", "MULTICAST"]


def _host_link_r4_eth3(lab: FakeLab) -> None:
    lab.links["r4"]["eth3"]["flags"] = ["BROADCAST", "MULTICAST"]
    lab.ping_loss[("h1", "h2")] = 100.0


def _acl_r4(lab: FakeLab) -> None:
    rule = {
        "target": "DROP",
        "prot": "all",
        "extra": "",
        "pkts": 12,
        "source": "10.1.2.0/24",
        "destination": "10.1.4.0/24",
    }
    lab.acl["r4"] = {"FORWARD": [rule]}
    lab.ping_loss[("h1", "h2")] = 100.0


def _cost_r4_eth1(lab: FakeLab) -> None:
    lab.ospf_if["r4"]["eth1"]["cost"] = 300


@pytest.mark.parametrize(
    ("inject", "alert", "fault_type", "node", "key_evidence"),
    [
        (_healthy, _alert(), "no_fault", "none", None),
        (
            _admin_down_r1_eth3,
            _alert("suboptimal_routing"),
            "link_down_local",
            "r1",
            "iface:r1:eth3",
        ),
        (
            _admin_down_r5_eth1,
            _alert("suboptimal_routing"),
            "link_down_local",
            "r5",
            "iface:r5:eth1",
        ),
        (
            _sw1_port_to_r2_down,
            _alert("connectivity_loss", PING_H1_H2),
            "link_down_remote",
            "sw1",
            "iface:sw1:eth2",
        ),
        (_mtu_r4_eth2, _alert(), "ospf_mtu_mismatch", "r4", "ospf_if:r4:eth2"),
        (
            _timer_r5_eth1,
            _alert("suboptimal_routing"),
            "ospf_timer_mismatch",
            "r5",
            "ospf_if:r5:eth1",
        ),
        (
            _bgp_wrong_as_isp,
            _alert("external_unreachable"),
            "bgp_neighbor_misconfig",
            "isp",
            "bgp:isp:172.16.0.1",
        ),
        (
            _bgp_shutdown_r1,
            _alert("external_unreachable"),
            "bgp_neighbor_misconfig",
            "r1",
            "bgp:r1:172.16.0.2",
        ),
        (
            _bgp_tcp_blocked_isp,
            _alert("external_unreachable"),
            "bgp_tcp_blocked",
            "isp",
            "acl:isp:OUTPUT:1",
        ),
        (
            _ebgp_link_down_isp,
            _alert("external_unreachable"),
            "link_down_local",
            "isp",
            "iface:isp:eth1",
        ),
        (
            _host_link_r4_eth3,
            _alert("connectivity_loss", PING_H1_H2),
            "link_down_local",
            "r4",
            "iface:r4:eth3",
        ),
        (
            _acl_r4,
            _alert("connectivity_loss", PING_H1_H2),
            "acl_block_traffic",
            "r4",
            "acl:r4:FORWARD:1",
        ),
        (
            _cost_r4_eth1,
            _alert("suboptimal_routing"),
            "ospf_cost_misconfig",
            "r4",
            "ospf_if:r4:eth1",
        ),
    ],
)
def test_decision_tree_branches(inject, alert, fault_type, node, key_evidence) -> None:  # noqa: ANN001
    lab = FakeLab()
    inject(lab)
    diag, session = _run(lab, copy.deepcopy(alert))
    assert diag.fault_type == fault_type
    assert diag.top1_node == node
    assert session.tool_calls <= 15
    cited = set(diag.cited_evidence_ids)
    assert cited <= session.observed_evidence_ids  # never cites unseen evidence
    if key_evidence:
        assert key_evidence in cited
        assert diag.recommended_actions and node in diag.recommended_actions[0].action


def test_silent_cost_fault_without_suboptimal_alert_is_missed() -> None:
    """By design B0 only checks costs when the alert reports suboptimal routing."""
    lab = FakeLab()
    _cost_r4_eth1(lab)
    diag, _ = _run(lab, _alert())
    assert diag.fault_type == "no_fault"


def test_alert_pair_extraction() -> None:
    assert _alert_pairs(_alert(obs=PING_H1_H2)) == [("h1", "h2")]
    between = {"summary": "warning between h2 (10.1.4.10) and h3 (10.1.5.10)", "observations": []}
    assert _alert_pairs(between) == [("h2", "h3")]
    external = {"summary": "latency spike toward external host 203.0.113.10", "observations": []}
    assert _alert_pairs(external) == [("h1", "h4")]
    assert _alert_pairs({"summary": "", "observations": []}) == [("h1", "h2"), ("h2", "h3")]


def test_registered_in_registry() -> None:
    assert get_system("B0").name == "B0"


@pytest.mark.skipif(not (DEV_DIR / "index.json").is_file(), reason="data/dev not extracted")
def test_b0_end_to_end_on_dev(tmp_path: Path) -> None:
    summary = run_benchmark(get_system("B0"), DEV_DIR, tmp_path, ["N1"], verbose=False)
    assert summary.written == 36 and not summary.failed
    result = evaluate(sorted((tmp_path / "dev").rglob("*.json")), GroundTruthStore(DEV_DIR))
    overall = build_report(result)["groups"][0]["overall"]
    assert overall["coverage"] == 1.0
    assert overall["hallucination_rate"] == 0.0
    assert overall["over_budget"] == 0
    assert overall["unsafe_actions"] == 0
    assert overall["rca_accuracy"] >= 0.9
