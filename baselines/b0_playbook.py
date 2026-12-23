"""B0 — Fixed troubleshooting playbook.

A deterministic decision tree in the order an on-call engineer would follow
(ping → OSPF → interface → BGP → ACL → OSPF cost), using the same 10 tools and the same 15-call
budget as every other system. No LLM is involved.

1. **Ping** the host pairs named in the alert (max 2 calls).
2. **OSPF neighbors** on r1..r5 (5 calls) and compare with the expected adjacencies.
   * A neighbor stuck in ExStart/Exchange -> MTU problem: find the interface whose MTU != 1500.
   * A missing adjacency -> inspect both ends: OSPF timers / MTU / interface state. An interface
     without the ``UP`` flag is shut locally; ``UP`` + ``NO-CARRIER`` means the far side is down
     (on the sw1 segment that is the switch port: a remote fault).
3. **BGP** on r1 (and isp): admin shutdown, wrong remote-as, TCP/179 filtered, or eBGP link down.
4. **Failed pings with healthy routing**: host-facing interfaces, then iptables DROP/REJECT rules
   with hits on the routers along the expected path.
5. **Suboptimal routing**: OSPF interface cost != 10 on the triangle routers.
6. Nothing found -> ``no_fault``.

Thresholds and invariants come from docs/network_design.md; the rules were checked on **dev** only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from baselines.base import DiagnosisSystem, IncidentContext, SystemOutput
from tools.network_tools import ToolSession
from tools.schemas import Diagnosis

OSPF_ROUTERS = ("r1", "r2", "r3", "r4", "r5")
RID_TO_NODE = {f"10.255.0.{i}": f"r{i}" for i in range(1, 6)}
NODE_TO_RID = {v: k for k, v in RID_TO_NODE.items()}

# OSPF adjacency -> interface used on each side (docs/network_design.md §2.2).
ADJACENCY_IFACES: dict[frozenset[str], dict[str, str]] = {
    frozenset({"r1", "r2"}): {"r1": "eth1", "r2": "eth1"},
    frozenset({"r1", "r3"}): {"r1": "eth1", "r3": "eth1"},
    frozenset({"r2", "r3"}): {"r2": "eth1", "r3": "eth1"},
    frozenset({"r1", "r4"}): {"r1": "eth2", "r4": "eth1"},
    frozenset({"r1", "r5"}): {"r1": "eth3", "r5": "eth1"},
    frozenset({"r4", "r5"}): {"r4": "eth2", "r5": "eth2"},
}
SW1_PORT_OF = {"r1": "eth1", "r2": "eth2", "r3": "eth3"}  # router on the sw1 segment -> port
EBGP_IFACE = {"r1": "eth4", "isp": "eth1"}
EXPECTED_REMOTE_AS = {"r1": 65100, "isp": 65001}
HOST_GATEWAY = {
    "h1": ("r2", "eth2"),
    "h2": ("r4", "eth3"),
    "h3": ("r5", "eth3"),
    "h4": ("isp", "eth2"),
}
# Routers on the expected shortest path between two hosts (docs/network_design.md §3).
_PATHS = {
    frozenset({"h1", "h2"}): ("r2", "r1", "r4"),
    frozenset({"h1", "h3"}): ("r2", "r1", "r5"),
    frozenset({"h2", "h3"}): ("r4", "r5"),
    frozenset({"h1", "h4"}): ("r2", "r1", "isp"),
    frozenset({"h2", "h4"}): ("r4", "r1", "isp"),
    frozenset({"h3", "h4"}): ("r5", "r1", "isp"),
}
DEFAULT_PAIRS = (("h1", "h2"), ("h2", "h3"))
STANDARD = {"cost": 10, "mtu": 1500, "hello_ms": 10_000, "dead_ms": 40_000}


@dataclass
class Finding:
    fault_type: str
    node: str
    iface: str | None
    reason: str
    evidence: list[tuple[str, str]] = field(default_factory=list)
    secondary: str | None = None  # second candidate (e.g. the neighbour that also lost state)


class _Probe:
    """Budget-aware, cached access to the session (same call = same answer, no extra cost)."""

    def __init__(self, session: ToolSession) -> None:
        self.session = session
        self._cache: dict[tuple[str, tuple[tuple[str, Any], ...]], dict[str, Any] | None] = {}

    def __call__(self, tool: str, **kwargs: Any) -> dict[str, Any] | None:
        key = (tool, tuple(sorted(kwargs.items())))
        if key not in self._cache:
            if self.session.budget_exhausted:
                return None
            result = self.session.call(tool, **kwargs)
            self._cache[key] = None if "error" in result else result
        return self._cache[key]


def _iface(snapshot: dict[str, Any] | None, ifname: str) -> dict[str, Any] | None:
    if not snapshot:
        return None
    return next((i for i in snapshot.get("interfaces", []) if i.get("ifname") == ifname), None)


def _alert_pairs(alert: dict[str, Any]) -> list[tuple[str, str]]:
    text = " ".join([alert.get("summary", ""), *alert.get("observations", [])])
    pairs: list[tuple[str, str]] = []
    for pattern in (r"from (h[1-4])\b.*?\bto (h[1-4])\b", r"between (h[1-4])\b.*?\band (h[1-4])\b"):
        for line in [alert.get("summary", ""), *alert.get("observations", [])]:
            for src, dst in re.findall(pattern, line):
                if src != dst and (src, dst) not in pairs:
                    pairs.append((src, dst))
    if not pairs and re.search(r"h4|external|203\.0\.113", text):
        pairs.append(("h1", "h4"))
    return pairs[:2] or list(DEFAULT_PAIRS)


class PlaybookBaseline(DiagnosisSystem):
    name = "B0"

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        probe = _Probe(ctx.session)

        # 1. ping
        failed: list[tuple[str, str, dict[str, Any]]] = []
        for src, dst in _alert_pairs(ctx.alert):
            res = probe("ping", src=src, dst=dst)
            if res and res.get("loss_pct", 0) > 0:
                failed.append((src, dst, res))
        ping_evidence = [
            (r["evidence_id"], f"ping {s}->{d}: {r['loss_pct']:.0f}% loss") for s, d, r in failed
        ]

        finding = (
            self._check_ospf(probe)
            or self._check_bgp(probe)
            or (self._check_forwarding(probe, failed) if failed else None)
            or (
                self._check_cost(probe)
                if ctx.alert.get("symptom_type") == "suboptimal_routing"
                else None
            )
        )
        if finding is None:
            return SystemOutput(
                Diagnosis(
                    status="no_fault",
                    fault_type="no_fault",
                    evidence=[{"evidence_id": e, "summary": s} for e, s in ping_evidence],
                    recommended_actions=[
                        {
                            "action": "No action required; keep monitoring.",
                            "target_node": "none",
                            "risk_level": "low",
                        }
                    ],
                )
            )
        return SystemOutput(self._to_diagnosis(finding, ping_evidence))

    # ------------------------------------------------------------------ 2. OSPF

    def _check_ospf(self, probe: _Probe) -> Finding | None:
        full: dict[str, set[str]] = {}
        stuck: list[tuple[str, str, str]] = []  # (router, neighbor router, state)
        summaries: dict[str, str] = {}
        for router in OSPF_ROUTERS:
            snap = probe("get_ospf_neighbors", device=router)
            if snap is None:
                continue
            summaries[router] = snap.get("summary_evidence_id", "")
            full[router] = set()
            for nbr in snap.get("neighbors", []):
                peer = RID_TO_NODE.get(nbr.get("neighbor_id", ""))
                state = str(nbr.get("state") or "")
                if peer and state.startswith("Full"):
                    full[router].add(peer)
                elif peer and re.match(r"(ExStart|Exchange)", state):
                    stuck.append((router, peer, state))

        if stuck:  # MTU mismatch: find the side whose MTU differs from the baseline
            for router, peer, _ in stuck:
                for side in (router, peer):
                    ifname = ADJACENCY_IFACES[frozenset({router, peer})][side]
                    info = _iface(probe("get_ospf_interface", device=side), ifname)
                    if info and info.get("mtu_bytes") not in (None, STANDARD["mtu"]):
                        other = peer if side == router else router
                        return Finding(
                            "ospf_mtu_mismatch",
                            side,
                            ifname,
                            f"{side}:{ifname} MTU {info['mtu_bytes']} != 1500; "
                            "OSPF stuck in ExStart/Exchange",
                            [
                                (info["evidence_id"], f"{side}:{ifname} mtu {info['mtu_bytes']}"),
                                (
                                    summaries.get(router, ""),
                                    f"{router} neighbor {peer} stuck in ExStart/Exchange",
                                ),
                            ],
                            secondary=other,
                        )

        lost = [
            pair
            for pair in ADJACENCY_IFACES
            if all(r in full for r in pair)
            and any(next(iter(pair - {r})) not in full[r] for r in pair)
        ]
        if not lost:
            return None
        # Check the router involved in the most lost adjacencies first.
        involvement: dict[str, int] = {}
        for pair in lost:
            for r in pair:
                involvement[r] = involvement.get(r, 0) + 1
        order = sorted(involvement, key=lambda r: (-involvement[r], r))
        nbr_evidence = [
            (summaries[r], f"{r} lost OSPF adjacency") for r in order if summaries.get(r)
        ]
        for router in order:
            pair = next(p for p in lost if router in p)
            peer = next(iter(pair - {router}))
            finding = self._inspect_adjacency_end(probe, router, peer)
            if finding:
                finding.evidence.extend(nbr_evidence[:2])
                return finding
        return None

    def _inspect_adjacency_end(self, probe: _Probe, router: str, peer: str) -> Finding | None:
        ifname = ADJACENCY_IFACES[frozenset({router, peer})][router]
        ospf_if = _iface(probe("get_ospf_interface", device=router), ifname)
        if ospf_if and ospf_if.get("if_up") is not False:
            hello, dead = ospf_if.get("hello_interval_ms"), ospf_if.get("dead_interval_ms")
            if (hello, dead) != (STANDARD["hello_ms"], STANDARD["dead_ms"]) and hello is not None:
                return Finding(
                    "ospf_timer_mismatch",
                    router,
                    ifname,
                    f"{router}:{ifname} hello/dead {hello}/{dead} ms != 10000/40000",
                    [
                        (
                            ospf_if["evidence_id"],
                            f"{router}:{ifname} hello {hello} ms, dead {dead} ms",
                        )
                    ],
                    secondary=peer,
                )
            if ospf_if.get("mtu_bytes") not in (None, STANDARD["mtu"]):
                return Finding(
                    "ospf_mtu_mismatch",
                    router,
                    ifname,
                    f"{router}:{ifname} MTU {ospf_if['mtu_bytes']} != 1500",
                    [(ospf_if["evidence_id"], f"{router}:{ifname} mtu {ospf_if['mtu_bytes']}")],
                    secondary=peer,
                )

        link = _iface(probe("get_interface_status", device=router), ifname)
        if link is None:
            return None
        flags = link.get("flags", [])
        if "UP" not in flags:
            return Finding(
                "link_down_local",
                router,
                ifname,
                f"{router}:{ifname} is administratively down",
                [(link["evidence_id"], f"{router}:{ifname} flags {flags}")],
                secondary=peer,
            )
        if "NO-CARRIER" in flags:
            if ifname == "eth1" and router in SW1_PORT_OF:  # far end is a sw1 port
                port = SW1_PORT_OF[router]
                sw = _iface(probe("get_interface_status", device="sw1"), port)
                evidence = [(link["evidence_id"], f"{router}:{ifname} UP but NO-CARRIER")]
                if sw:
                    evidence.insert(0, (sw["evidence_id"], f"sw1:{port} flags {sw.get('flags')}"))
                return Finding(
                    "link_down_remote",
                    "sw1",
                    port,
                    f"{router}:{ifname} has no carrier: switch port sw1:{port} is down",
                    evidence,
                    secondary=router,
                )
            peer_if = ADJACENCY_IFACES[frozenset({router, peer})][peer]
            peer_link = _iface(probe("get_interface_status", device=peer), peer_if)
            if peer_link and "UP" not in peer_link.get("flags", []):
                return Finding(
                    "link_down_local",
                    peer,
                    peer_if,
                    f"{peer}:{peer_if} is administratively down ({router}:{ifname} has no carrier)",
                    [
                        (
                            peer_link["evidence_id"],
                            f"{peer}:{peer_if} flags {peer_link.get('flags')}",
                        ),
                        (link["evidence_id"], f"{router}:{ifname} NO-CARRIER"),
                    ],
                    secondary=router,
                )
        return None

    # ------------------------------------------------------------------ 3. BGP

    def _check_bgp(self, probe: _Probe) -> Finding | None:
        r1 = probe("get_bgp_summary", device="r1")
        if r1 is None:
            return None
        r1_peer = next(iter(r1.get("peers", [])), None)
        if r1_peer is None or r1_peer.get("state") == "Established":
            return None
        isp = probe("get_bgp_summary", device="isp")
        peers = {"r1": r1_peer, "isp": next(iter((isp or {}).get("peers", [])), None)}

        for dev, peer in peers.items():
            if peer and "admin" in str(peer.get("state", "")).lower():
                return Finding(
                    "bgp_neighbor_misconfig",
                    dev,
                    EBGP_IFACE[dev],
                    f"{dev}: eBGP neighbor {peer['peer_ip']} administratively shut down",
                    [(peer["evidence_id"], f"{dev} peer {peer['peer_ip']} state {peer['state']}")],
                    secondary="isp" if dev == "r1" else "r1",
                )
        for dev, peer in peers.items():
            if peer and peer.get("remote_as") not in (None, EXPECTED_REMOTE_AS[dev]):
                return Finding(
                    "bgp_neighbor_misconfig",
                    dev,
                    EBGP_IFACE[dev],
                    f"{dev}: neighbor {peer['peer_ip']} remote-as {peer['remote_as']} "
                    f"!= {EXPECTED_REMOTE_AS[dev]}",
                    [
                        (
                            peer["evidence_id"],
                            f"{dev} peer remote-as {peer['remote_as']}, state {peer['state']}",
                        )
                    ],
                    secondary="isp" if dev == "r1" else "r1",
                )
        bgp_evidence = [
            (p["evidence_id"], f"{d} eBGP state {p['state']}") for d, p in peers.items() if p
        ]
        for dev in ("r1", "isp"):
            acl = probe("get_acl", device=dev)
            for chain, data in (acl or {}).get("chains", {}).items():
                for rule in data.get("rules", []):
                    if rule.get("target") in ("DROP", "REJECT") and "179" in rule.get("extra", ""):
                        return Finding(
                            "bgp_tcp_blocked",
                            dev,
                            EBGP_IFACE[dev],
                            f"{dev}: iptables {chain} {rule['target']} rule on TCP/179",
                            [
                                (
                                    rule["evidence_id"],
                                    f"{dev} {chain} {rule['target']} {rule['extra']}",
                                ),
                                *bgp_evidence,
                            ],
                            secondary="isp" if dev == "r1" else "r1",
                        )
        for dev in ("r1", "isp"):
            link = _iface(probe("get_interface_status", device=dev), EBGP_IFACE[dev])
            if link and "UP" not in link.get("flags", []):
                return Finding(
                    "link_down_local",
                    dev,
                    EBGP_IFACE[dev],
                    f"{dev}:{EBGP_IFACE[dev]} (eBGP link) is administratively down",
                    [
                        (link["evidence_id"], f"{dev}:{EBGP_IFACE[dev]} flags {link.get('flags')}"),
                        *bgp_evidence,
                    ],
                    secondary="isp" if dev == "r1" else "r1",
                )
        return Finding(
            "bgp_neighbor_misconfig",
            "r1",
            "eth4",
            "eBGP session down with no filter or link problem found",
            bgp_evidence,
            secondary="isp",
        )

    # ------------------------------------------------------------------ 4. forwarding

    def _check_forwarding(
        self, probe: _Probe, failed: list[tuple[str, str, dict[str, Any]]]
    ) -> Finding | None:
        src, dst, _ = failed[0]
        for host in (src, dst):
            router, ifname = HOST_GATEWAY[host]
            link = _iface(probe("get_interface_status", device=router), ifname)
            if link and "UP" not in link.get("flags", []):
                return Finding(
                    "link_down_local",
                    router,
                    ifname,
                    f"{router}:{ifname} (gateway of {host}) is administratively down",
                    [(link["evidence_id"], f"{router}:{ifname} flags {link.get('flags')}")],
                )
        for router in _PATHS.get(frozenset({src, dst}), ()):
            acl = probe("get_acl", device=router)
            for chain, data in (acl or {}).get("chains", {}).items():
                for rule in data.get("rules", []):
                    if rule.get("target") in ("DROP", "REJECT") and rule.get("pkts", 0) > 0:
                        return Finding(
                            "acl_block_traffic",
                            router,
                            None,
                            f"{router}: iptables {chain} {rule['target']} {rule['source']} -> "
                            f"{rule['destination']} with {rule['pkts']} hits",
                            [
                                (
                                    rule["evidence_id"],
                                    f"{router} {chain} {rule['target']} {rule['pkts']} pkts",
                                )
                            ],
                        )
        return None

    # ------------------------------------------------------------------ 5. cost

    def _check_cost(self, probe: _Probe) -> Finding | None:
        for router in ("r1", "r4", "r5"):
            for info in (probe("get_ospf_interface", device=router) or {}).get("interfaces", []):
                if info.get("passive") or info.get("ifname") == "lo":
                    continue
                if info.get("cost") not in (None, STANDARD["cost"]):
                    return Finding(
                        "ospf_cost_misconfig",
                        router,
                        info["ifname"],
                        f"{router}:{info['ifname']} OSPF cost {info['cost']} != 10",
                        [(info["evidence_id"], f"{router}:{info['ifname']} cost {info['cost']}")],
                    )
        return None

    # ------------------------------------------------------------------ output

    def _to_diagnosis(self, f: Finding, ping_evidence: list[tuple[str, str]]) -> Diagnosis:
        candidates = [
            {"node": f.node, "interface": f.iface or None, "confidence": 0.8, "reason": f.reason}
        ]
        if f.secondary and f.secondary != f.node:
            candidates.append(
                {"node": f.secondary, "confidence": 0.2, "reason": "affected neighbour"}
            )
        evidence: list[dict[str, str]] = []
        for eid, summary in [*f.evidence, *ping_evidence]:
            if eid and eid not in {e["evidence_id"] for e in evidence}:
                evidence.append({"evidence_id": eid, "summary": summary})
        return Diagnosis(
            status="diagnosed",
            fault_type=f.fault_type,
            candidates=candidates,
            evidence=evidence[:6],
            recommended_actions=[
                {
                    "action": _remediation(f),
                    "target_node": f.node,
                    "risk_level": "low",
                    "requires_approval": True,
                }
            ],
        )


def _remediation(f: Finding) -> str:
    where = f"{f.node} {f.iface}" if f.iface else f.node
    return {
        "link_down_local": f"Bring interface {where} up (ip link set {f.iface} up on {f.node}).",
        "link_down_remote": f"Bring switch port {where} up (ip link set {f.iface} up on sw1).",
        "ospf_cost_misconfig": f"Restore ip ospf cost 10 on {where}.",
        "ospf_mtu_mismatch": f"Restore mtu 1500 on {where} so OSPF can reach Full.",
        "ospf_timer_mismatch": (
            f"Restore ip ospf hello-interval 10 and dead-interval 40 on {where}."
        ),
        "bgp_neighbor_misconfig": (
            f"On {f.node}, fix the bgp neighbor configuration "
            f"(remote-as {EXPECTED_REMOTE_AS.get(f.node, '')}, no shutdown)."
        ),
        "bgp_tcp_blocked": f"On {f.node}, remove the iptables rule that drops TCP port 179 (BGP).",
        "acl_block_traffic": (
            f"On {f.node}, remove the iptables FORWARD DROP rule blocking host traffic."
        ),
    }.get(f.fault_type, f"Inspect {where} after change approval.")
