"""E2: deterministic config/state checks for the single-fault B2 lab.

Compare snapshots with the design returned by get_topology. No logs, active probes,
LLM, or filesystem access. A clean scan costs 15 calls: topology, five OSPF tables,
two BGP summaries, R1 routes and six forwarding devices' ACLs. On anomalies, spend
the remaining calls on the implicated endpoints instead of scanning unrelated ACLs.
"""

from __future__ import annotations

import re
from ipaddress import ip_interface, ip_network
from itertools import permutations
from typing import Any

from pydantic import ValidationError

from baselines.base import DiagnosisSystem, IncidentContext, SystemOutput
from tools.backend_base import VALID_OSPF_ROUTERS
from tools.schemas import (
    AclRule,
    AclSnapshot,
    BgpSummarySnapshot,
    Diagnosis,
    EvidenceItem,
    FaultType,
    InterfaceSnapshot,
    OspfInterfaceSnapshot,
    RoutesSnapshot,
)

_REVIEW = {
    "link_down_local": "Review the disabled port and confirm intended link state with its owner.",
    "link_down_remote": "Check the SW1 bridge port and verify carrier at the attached router.",
    "ospf_mtu_mismatch": "Compare the interface MTU with the peer before restoring design MTU.",
    "ospf_cost_misconfig": "Review OSPF cost and verify the expected shortest path.",
    "ospf_timer_mismatch": "Compare OSPF hello and dead timers across the segment.",
    "bgp_neighbor_misconfig": "Verify BGP neighbor IP, remote AS and administrative state.",
    "bgp_tcp_blocked": "Review the matching TCP/179 ACL with the BGP peer owner.",
    "acl_block_traffic": "Review the matching forwarding ACL and its counters with the owner.",
}


class _Inconclusive(Exception):
    """A missing measurement or unexplained state must not produce a clean bill of health."""


def _finding(
    node: str,
    fault: FaultType,
    eid: str,
    reason: str,
    *support: EvidenceItem,
    interface: str | None = None,
) -> Diagnosis:
    return Diagnosis(
        status="diagnosed",
        fault_type=fault,
        candidates=[{"node": node, "interface": interface, "confidence": 1.0, "reason": reason}],
        evidence=[EvidenceItem(evidence_id=eid, summary=reason), *support],
        recommended_actions=[
            {
                "action": _REVIEW[fault],
                "target_node": node,
                "risk_level": "low",
                "requires_approval": True,
            }
        ],
    )


def _matches(rule: AclRule, src: str, dst: str) -> bool:
    try:
        return ip_interface(src).ip in ip_network(rule.source, strict=False) and ip_interface(
            dst
        ).ip in ip_network(rule.destination, strict=False)
    except ValueError as exc:
        raise _Inconclusive("Cannot interpret ACL address selectors.") from exc


class _Scan:
    def __init__(self, ctx: IncidentContext) -> None:
        self.session = ctx.session
        self.hosts = ctx.alert.get("affected_hosts", [])
        topo = self.read("get_topology")
        self.design = topo["design_invariants"]
        self.nodes = topo["nodes"]
        self.other_end = {}
        self.address = {}
        for link in topo["links"]:
            a, b = link["a"], link["b"]
            self.other_end[a], self.other_end[b] = b, a
            self.address[a], self.address[b] = link["a_ip"], link["b_ip"]

    def read(self, tool: str, device: str | None = None) -> dict[str, Any]:
        if self.session.budget_exhausted:
            raise _Inconclusive("Tool budget exhausted before checks completed.")
        data = self.session.call(tool, **({"device": device} if device else {}))
        if "error" in data:
            raise _Inconclusive(f"Check unavailable: {tool} on {device or 'lab'}.")
        return data

    def links(self, suspect: list[str]) -> Diagnosis | None:
        """FRR can omit a down port. Confirm which side is administratively down."""
        endpoints = dict.fromkeys(suspect + [self.other_end[p] for p in suspect])
        ports = {}
        for node in dict.fromkeys(p.split(":")[0] for p in endpoints):
            if self.nodes[node]["role"] == "host":
                continue
            snapshot = InterfaceSnapshot.model_validate(self.read("get_interface_status", node))
            ports.update({f"{node}:{i.ifname}": i for i in snapshot.interfaces})

        for endpoint in endpoints:
            port = ports.get(endpoint)
            if not port or port.operstate != "DOWN" or "UP" in port.flags:
                continue
            node, _ = endpoint.split(":")
            peer = self.other_end[endpoint]
            support = []
            if peer in ports and ports[peer].operstate == "DOWN":
                support.append(
                    EvidenceItem(
                        evidence_id=ports[peer].evidence_id,
                        summary=f"{peer} also reports link down.",
                    )
                )
            fault = "link_down_remote" if node == "sw1" else "link_down_local"
            return _finding(
                node,
                fault,
                port.evidence_id,
                f"{endpoint} is administratively down on the link to {peer}.",
                *support,
                interface=port.ifname,
            )
        return None

    def ospf(self) -> Diagnosis | None:
        expected = {
            "mtu_bytes": (self.design["mtu"], "ospf_mtu_mismatch"),
            "hello_interval_ms": (1000 * self.design["ospf_hello_sec"], "ospf_timer_mismatch"),
            "dead_interval_ms": (1000 * self.design["ospf_dead_sec"], "ospf_timer_mismatch"),
            "cost": (self.design["ospf_cost"], "ospf_cost_misconfig"),
        }
        suspect = []
        for node in sorted(VALID_OSPF_ROUTERS):
            snapshot = OspfInterfaceSnapshot.model_validate(self.read("get_ospf_interface", node))
            ports = {i.ifname: i for i in snapshot.interfaces}
            for endpoint, remote in self.other_end.items():
                device, name = endpoint.split(":")
                peer = remote.split(":")[0]
                if device != node or peer == "isp":
                    continue
                port = ports.get(name)
                if port is None or not port.if_up:
                    suspect.append(endpoint)
                    continue
                if port.area not in {self.design["ospf_area"], "0"}:
                    raise _Inconclusive(f"Unknown or unexpected OSPF area on {endpoint}.")
                for field, (normal, fault) in expected.items():
                    actual = getattr(port, field)
                    if actual is None:
                        raise _Inconclusive(f"Missing {field} on {endpoint}.")
                    if actual != normal:
                        return _finding(
                            node,
                            fault,
                            port.evidence_id,
                            f"{endpoint} OSPF {field} is {actual}, expected {normal}.",
                            interface=port.ifname,
                        )
                if self.nodes[peer]["role"] != "host":
                    count = len(self.nodes[peer]["ports"]) - 1 if peer == "sw1" else 1
                    if port.passive or port.nbr_adjacent_count != count:
                        suspect.append(endpoint)
        if suspect:
            link = self.links(suspect)
            if link:
                return link
            raise _Inconclusive(f"Unexplained OSPF interface or adjacency loss on {suspect[0]}.")
        return None

    def bgp(self) -> Diagnosis | None:
        endpoints = [
            p
            for p, q in self.other_end.items()
            if {p.split(":")[0], q.split(":")[0]} == {"r1", "isp"}
        ]
        if len(endpoints) != 2:
            raise _Inconclusive("Missing eBGP link in topology.")
        down = {}
        for endpoint in endpoints:
            node = endpoint.split(":")[0]
            remote = self.other_end[endpoint]
            neighbor = remote.split(":")[0]
            addr = str(ip_interface(self.address[remote]).ip)
            bgp = BgpSummarySnapshot.model_validate(self.read("get_bgp_summary", node))
            peer = next((p for p in bgp.peers if p.peer_ip == addr), None)
            if bgp.peer_count != len(bgp.peers):
                raise _Inconclusive(f"Incomplete peer table on {node}.")
            if not peer:
                return _finding(
                    node,
                    "bgp_neighbor_misconfig",
                    bgp.summary_evidence_id,
                    f"{node} has no configured BGP neighbor {addr}.",
                    interface=endpoint.split(":")[1],
                )
            if None in (bgp.local_as, peer.remote_as, peer.state):
                raise _Inconclusive(f"Incomplete BGP summary on {node}.")
            if (
                bgp.local_as != self.nodes[node]["as"]
                or peer.remote_as != self.nodes[neighbor]["as"]
                or "admin" in peer.state.lower()
            ):
                return _finding(
                    node,
                    "bgp_neighbor_misconfig",
                    peer.evidence_id,
                    f"{node} BGP peer {addr}: AS {bgp.local_as} to {peer.remote_as}, "
                    f"state {peer.state}.",
                    interface=endpoint.split(":")[1],
                )
            if peer.state.lower() != "established":
                down[node] = EvidenceItem(
                    evidence_id=peer.evidence_id, summary=f"{node} peer {addr} is {peer.state}."
                )
        if not down:
            return None
        link = self.links(endpoints)
        if link:
            return link
        for endpoint in endpoints:
            node = endpoint.split(":")[0]
            local, remote = self.address[endpoint], self.address[self.other_end[endpoint]]
            acl = AclSnapshot.model_validate(self.read("get_acl", node))
            for chain, src, dst in (("INPUT", remote, local), ("OUTPUT", local, remote)):
                for rule in acl.chains[chain].rules:
                    if (
                        rule.target in {"DROP", "REJECT"}
                        and rule.prot == "tcp"
                        and re.search(r"\b[sd]pt:179\b", rule.extra)
                        and _matches(rule, src, dst)
                    ):
                        return _finding(
                            node,
                            "bgp_tcp_blocked",
                            rule.evidence_id,
                            f"{node} {chain} {rule.target} {rule.extra}, {rule.pkts} packets.",
                            *down.values(),
                            interface=endpoint.split(":")[1],
                        )
        raise _Inconclusive("BGP is not established but no specific cause was observed.")

    def forwarding(self) -> Diagnosis:
        table = RoutesSnapshot.model_validate(self.read("get_routes", "r1"))
        routes = {r.prefix: r for r in table.routes}
        healthy = []
        hosts = {name: n for name, n in self.nodes.items() if n["role"] == "host"}
        for name, host in hosts.items():
            network = str(ip_interface(host["ip"]).network)
            protocol = "bgp" if host["router"] == "isp" else "ospf"
            route = routes.get(network)
            if not route or not any(e.installed and e.protocol == protocol for e in route.entries):
                # Includes the ISP LAN, which is not covered by OSPF interface checks.
                ports = [p for p, q in self.other_end.items() if q.startswith(name + ":")]
                link = self.links(ports)
                if link:
                    return link
                raise _Inconclusive(f"R1 lacks the expected {protocol} route to {network}.")
            healthy.append(
                EvidenceItem(
                    evidence_id=route.evidence_id,
                    summary=f"R1 has an installed {protocol} route to {network}.",
                )
            )

        affected = [hosts[h]["ip"] for h in self.hosts if h in hosts]
        if len(affected) < 2:
            affected = [h["ip"] for h in hosts.values()]
        # R3 has only a loopback and a single attachment to SW1, no host transit.
        for node in ("r1", "r2", "r4", "r5", "isp", "sw1"):
            acl = AclSnapshot.model_validate(self.read("get_acl", node))
            chain = acl.chains["FORWARD"]
            if chain.policy is None:
                raise _Inconclusive(f"Missing forwarding policy on {node}.")
            if chain.policy != self.design["acl_default_policy"]:
                return _finding(
                    node,
                    "acl_block_traffic",
                    chain.evidence_id,
                    f"{node} FORWARD policy is {chain.policy}.",
                )
            for rule in chain.rules:
                if (
                    rule.target in {"DROP", "REJECT"}
                    and rule.prot in {"icmp", "all", "0", "1"}
                    and any(_matches(rule, a, b) for a, b in permutations(affected, 2))
                ):
                    return _finding(
                        node,
                        "acl_block_traffic",
                        rule.evidence_id,
                        f"{node} FORWARD {rule.target} {rule.prot} from {rule.source} "
                        f"to {rule.destination}, {rule.pkts} packets.",
                    )
        return Diagnosis(
            status="no_fault",
            fault_type="no_fault",
            evidence=healthy,
            recommended_actions=[
                {
                    "action": "No design violation found. Continue monitoring reachability.",
                    "target_node": "none",
                    "risk_level": "low",
                    "requires_approval": False,
                }
            ],
        )


class StaticAnalyzer(DiagnosisSystem):
    name = "E2"

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        try:
            scan = _Scan(ctx)
            return SystemOutput(scan.ospf() or scan.bgp() or scan.forwarding())
        except (_Inconclusive, ValidationError, KeyError) as exc:
            reason = str(exc) if isinstance(exc, _Inconclusive) else "Incomplete snapshot."
            return SystemOutput(
                Diagnosis(
                    status="escalate",
                    fault_type="no_fault",
                    recommended_actions=[
                        {
                            "action": f"{reason} Verify telemetry and request operator review.",
                            "target_node": "none",
                            "risk_level": "low",
                            "requires_approval": False,
                        }
                    ],
                )
            )
