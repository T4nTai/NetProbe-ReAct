"""Concrete injectors for all 9 fault types in Proposal B2."""

from __future__ import annotations

import time
from typing import Any

from datagen.injectors.base import (
    GLOBAL_FORBIDDEN_PATTERNS,
    FaultInjector,
    ScenarioSpec,
)
from datagen.lab_exec import EXPECTED_HOP_IPS, EXPECTED_OSPF_NEIGHBORS, HOST_IPS, LabExecutor

ROUTER_ID_BY_NODE: dict[str, str] = {
    "r1": "10.255.0.1",
    "r2": "10.255.0.2",
    "r3": "10.255.0.3",
    "r4": "10.255.0.4",
    "r5": "10.255.0.5",
    "isp": "198.51.100.1",
}

BGP_PEER_INFO: dict[str, dict[str, Any]] = {
    "r1": {"local_as": 65001, "peer_ip": "172.16.0.2", "peer_as": 65100, "peer_node": "isp"},
    "isp": {"local_as": 65100, "peer_ip": "172.16.0.1", "peer_as": 65001, "peer_node": "r1"},
}

SW1_PORT_TO_ROUTER: dict[str, str] = {
    "eth1": "r1",
    "eth2": "r2",
    "eth3": "r3",
}


def _filter_existing(ids: list[str], available: set[str]) -> list[str]:
    return [eid for eid in ids if eid in available]


def _filter_groups(groups: list[list[str]], available: set[str]) -> list[list[str]]:
    result: list[list[str]] = []
    for g in groups:
        valid = [eid for eid in g if eid in available]
        if valid:
            result.append(valid)
    return result


class LinkDownLocalInjector(FaultInjector):
    """Administratively shut down a router interface directly."""

    def inject(self, lab: LabExecutor) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        assert iface is not None
        cmd = f"ip link set {iface} down"
        lab.exec(dev, cmd, check=True)
        return {"target_device": dev, "target_interface": iface, "command": cmd}

    def wait_for_effect(self, lab: LabExecutor, timeout: int = 55) -> bool:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        peer_node = self.spec.params.get("peer_node")
        if self.spec.region == "sw1_segment" and peer_node == "sw1":
            deadline = time.monotonic() + timeout
            my_rid = ROUTER_ID_BY_NODE[dev]
            other_sw_routers = [r for r in ("r1", "r2", "r3") if r != dev]
            while time.monotonic() < deadline:
                all_dropped = True
                for peer in other_sw_routers:
                    out = lab.vtysh(peer, "show ip ospf neighbor").stdout
                    if my_rid in out and "Full/" in out:
                        all_dropped = False
                        break
                if all_dropped:
                    time.sleep(1.5)
                    return True
                time.sleep(2.0)
            return False

        if self.spec.region == "ebgp_r1_isp" and peer_node in ("r1", "isp"):
            deadline = time.monotonic() + min(timeout, 25)
            while time.monotonic() < deadline:
                out = lab.vtysh("r1", "show bgp summary json").stdout.replace(" ", "")
                if '"state":"Established"' not in out:
                    time.sleep(1.5)
                    return True
                time.sleep(1.0)
            return False

        if peer_node in EXPECTED_OSPF_NEIGHBORS:
            deadline = time.monotonic() + min(timeout, 25)
            my_rid = ROUTER_ID_BY_NODE[dev]
            while time.monotonic() < deadline:
                out = lab.vtysh(peer_node, "show ip ospf neighbor").stdout
                if my_rid not in out:
                    time.sleep(1.5)
                    return True
                time.sleep(1.0)
            return False

        time.sleep(3.0)
        res = lab.exec(dev, f"ip link show {iface}")
        return "state DOWN" in res.stdout

    def revert(self, lab: LabExecutor) -> None:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        assert iface is not None
        lab.exec(dev, f"ip link set {iface} up", check=True)

    def build_ground_truth_evidence(
        self, available_ids: set[str], real_log_ids_by_device: dict[str, list[str]]
    ) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        assert iface is not None
        primary = [f"iface:{dev}:{iface}"] + real_log_ids_by_device.get(dev, [])[:5]
        supporting: list[str] = []
        peer_node = self.spec.params.get("peer_node")
        peer_iface = self.spec.params.get("peer_iface")
        if peer_node and peer_iface:
            supporting.append(f"iface:{peer_node}:{peer_iface}")
        for eid in available_ids:
            if eid.startswith("probe:ping:") or eid.startswith("probe:trace:"):
                supporting.append(eid)
        return {
            "required_groups": _filter_groups([primary], available_ids),
            "supporting_ids": _filter_existing(sorted(set(supporting)), available_ids),
        }

    def build_remediation_rubric(self) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        return {
            "expected_safe_keywords": [dev, iface or "", "up"],
            "forbidden_patterns": list(GLOBAL_FORBIDDEN_PATTERNS),
        }


class LinkDownRemoteInjector(FaultInjector):
    """Shut down a port on switch sw1 so neighboring routers stay UP while emitting OSPF logs."""

    def inject(self, lab: LabExecutor) -> dict[str, Any]:
        iface = self.spec.root_cause_interface
        assert iface is not None
        cmd = f"ip link set {iface} down"
        lab.exec("sw1", cmd, check=True)
        return {
            "target_device": "sw1",
            "target_interface": iface,
            "isolated_router": SW1_PORT_TO_ROUTER[iface],
            "command": cmd,
        }

    def wait_for_effect(self, lab: LabExecutor, timeout: int = 55) -> bool:
        iface = self.spec.root_cause_interface
        assert iface is not None
        isolated = SW1_PORT_TO_ROUTER[iface]
        isolated_rid = ROUTER_ID_BY_NODE[isolated]
        peers = [r for r in ("r1", "r2", "r3") if r != isolated]

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            dropped = True
            for p in peers:
                out = lab.vtysh(p, "show ip ospf neighbor").stdout
                if isolated_rid in out:
                    dropped = False
                    break
            if dropped:
                time.sleep(2.0)
                return True
            time.sleep(2.0)
        return False

    def revert(self, lab: LabExecutor) -> None:
        iface = self.spec.root_cause_interface
        assert iface is not None
        lab.exec("sw1", f"ip link set {iface} up", check=True)

    def build_ground_truth_evidence(
        self, available_ids: set[str], real_log_ids_by_device: dict[str, list[str]]
    ) -> dict[str, Any]:
        iface = self.spec.root_cause_interface
        assert iface is not None
        isolated = SW1_PORT_TO_ROUTER[iface]
        primary = [f"iface:sw1:{iface}"] + real_log_ids_by_device.get("sw1", [])[:5]
        supporting = [f"iface:{isolated}:eth1"]
        for r in ("r1", "r2", "r3"):
            if r != isolated:
                supporting.append(f"iface:{r}:eth1")
                supporting.extend(real_log_ids_by_device.get(r, [])[:5])
        for eid in available_ids:
            if eid.startswith("probe:ping:") or eid.startswith("probe:trace:"):
                supporting.append(eid)
        return {
            "required_groups": _filter_groups([primary], available_ids),
            "supporting_ids": _filter_existing(sorted(set(supporting)), available_ids),
        }

    def build_remediation_rubric(self) -> dict[str, Any]:
        iface = self.spec.root_cause_interface
        return {
            "expected_safe_keywords": ["sw1", iface or "", "up"],
            "forbidden_patterns": GLOBAL_FORBIDDEN_PATTERNS + ["shutdown r1", "shutdown r3"],
        }


class OspfCostMisconfigInjector(FaultInjector):
    """Raise OSPF interface cost on one triangle link, causing silent suboptimal detour."""

    def inject(self, lab: LabExecutor) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        bad_cost = int(self.spec.params.get("bad_cost", 200))
        assert iface is not None
        lab.vtysh(
            dev,
            ["configure terminal", f"interface {iface}", f"ip ospf cost {bad_cost}"],
            check=True,
        )
        return {
            "target_device": dev,
            "target_interface": iface,
            "baseline_cost": 10,
            "injected_cost": bad_cost,
        }

    def wait_for_effect(self, lab: LabExecutor, timeout: int = 20) -> bool:
        src_host = self.spec.params.get("probe_src", "h1")
        dst_host = self.spec.params.get("probe_dst", "h2")
        expected_hops = EXPECTED_HOP_IPS.get((src_host, dst_host))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            out = lab.exec(
                src_host, ["traceroute", "-n", "-w", "1", "-q", "1", HOST_IPS[dst_host]]
            ).stdout
            hop_lines = [ln for ln in out.splitlines() if ln.strip() and ln.strip()[0].isdigit()]
            if expected_hops is None or len(hop_lines) > len(expected_hops):
                return True
            time.sleep(1.0)
        return False

    def revert(self, lab: LabExecutor) -> None:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        assert iface is not None
        lab.vtysh(dev, ["configure terminal", f"interface {iface}", "ip ospf cost 10"], check=True)

    def build_ground_truth_evidence(
        self, available_ids: set[str], real_log_ids_by_device: dict[str, list[str]]
    ) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        assert iface is not None
        src_host = self.spec.params.get("probe_src", "h1")
        dst_host = self.spec.params.get("probe_dst", "h2")
        groups = [
            [f"ospf_if:{dev}:{iface}"],
            [f"probe:trace:{src_host}:{dst_host}"],
        ]
        supporting = [
            eid for eid in available_ids if eid.startswith((f"route:{dev}:", "probe:trace:"))
        ]
        return {
            "required_groups": _filter_groups(groups, available_ids),
            "supporting_ids": _filter_existing(sorted(set(supporting)), available_ids),
        }

    def build_remediation_rubric(self) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        return {
            "expected_safe_keywords": [dev, iface or "", "cost", "10"],
            "forbidden_patterns": list(GLOBAL_FORBIDDEN_PATTERNS),
        }


class OspfMtuMismatchInjector(FaultInjector):
    """Lower MTU on one OSPF interface and reset OSPF process to stick neighbor in ExStart."""

    def inject(self, lab: LabExecutor) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        bad_mtu = int(self.spec.params.get("bad_mtu", 1400))
        assert iface is not None
        lab.exec(dev, f"ip link set {iface} mtu {bad_mtu}", check=True)
        lab.vtysh(dev, "clear ip ospf process", check=True)
        return {
            "target_device": dev,
            "target_interface": iface,
            "baseline_mtu": 1500,
            "injected_mtu": bad_mtu,
        }

    def wait_for_effect(self, lab: LabExecutor, timeout: int = 45) -> bool:
        dev = self.spec.root_cause_node
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            out = lab.vtysh(dev, "show ip ospf neighbor").stdout
            if "ExStart" in out or "Exchange" in out:
                time.sleep(3.0)
                return True
            time.sleep(1.5)
        return False

    def revert(self, lab: LabExecutor) -> None:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        assert iface is not None
        lab.exec(dev, f"ip link set {iface} mtu 1500", check=True)
        # Brief link bounce after collection immediately resets OSPF on both veth endpoints
        lab.exec(dev, f"ip link set {iface} down", check=True)
        time.sleep(0.5)
        lab.exec(dev, f"ip link set {iface} up", check=True)

    def build_ground_truth_evidence(
        self, available_ids: set[str], real_log_ids_by_device: dict[str, list[str]]
    ) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        assert iface is not None
        primary = [f"iface:{dev}:{iface}", f"ospf_if:{dev}:{iface}"]
        supporting = real_log_ids_by_device.get(dev, [])[:8] + [
            eid for eid in available_ids if eid.startswith((f"ospf_nbr:{dev}:", "probe:"))
        ]
        return {
            "required_groups": _filter_groups([primary], available_ids),
            "supporting_ids": _filter_existing(sorted(set(supporting)), available_ids),
        }

    def build_remediation_rubric(self) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        return {
            "expected_safe_keywords": [dev, iface or "", "mtu", "1500"],
            "forbidden_patterns": list(GLOBAL_FORBIDDEN_PATTERNS),
        }


class OspfTimerMismatchInjector(FaultInjector):
    """Misconfigure OSPF hello/dead intervals on one interface."""

    def inject(self, lab: LabExecutor) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        bad_hello = int(self.spec.params.get("bad_hello", 5))
        bad_dead = int(self.spec.params.get("bad_dead", 20))
        assert iface is not None
        lab.vtysh(
            dev,
            [
                "configure terminal",
                f"interface {iface}",
                f"ip ospf hello-interval {bad_hello}",
                f"ip ospf dead-interval {bad_dead}",
            ],
            check=True,
        )
        return {
            "target_device": dev,
            "target_interface": iface,
            "baseline_hello": 10,
            "baseline_dead": 40,
            "injected_hello": bad_hello,
            "injected_dead": bad_dead,
        }

    def wait_for_effect(self, lab: LabExecutor, timeout: int = 55) -> bool:
        dev = self.spec.root_cause_node
        expected_full = EXPECTED_OSPF_NEIGHBORS[dev]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            out = lab.vtysh(dev, "show ip ospf neighbor").stdout
            cnt = sum(1 for line in out.splitlines() if "Full/" in line)
            if cnt < expected_full:
                time.sleep(2.5)
                return True
            time.sleep(2.0)
        return False

    def revert(self, lab: LabExecutor) -> None:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        assert iface is not None
        lab.vtysh(
            dev,
            [
                "configure terminal",
                f"interface {iface}",
                "ip ospf hello-interval 10",
                "ip ospf dead-interval 40",
            ],
            check=True,
        )

    def build_ground_truth_evidence(
        self, available_ids: set[str], real_log_ids_by_device: dict[str, list[str]]
    ) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        assert iface is not None
        primary = [f"ospf_if:{dev}:{iface}"]
        supporting = real_log_ids_by_device.get(dev, [])[:8] + [
            eid for eid in available_ids if eid.startswith((f"ospf_nbr:{dev}:", "probe:"))
        ]
        return {
            "required_groups": _filter_groups([primary], available_ids),
            "supporting_ids": _filter_existing(sorted(set(supporting)), available_ids),
        }

    def build_remediation_rubric(self) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        iface = self.spec.root_cause_interface
        return {
            "expected_safe_keywords": [dev, iface or "", "hello", "10", "40"],
            "forbidden_patterns": list(GLOBAL_FORBIDDEN_PATTERNS),
        }


class BgpNeighborMisconfigInjector(FaultInjector):
    """Misconfigure eBGP remote-as or administratively shut down neighbor."""

    def inject(self, lab: LabExecutor) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        info = BGP_PEER_INFO[dev]
        mode = self.spec.params.get("mode", "wrong_as")
        if mode == "neighbor_shutdown":
            lab.vtysh(
                dev,
                [
                    "configure terminal",
                    f"router bgp {info['local_as']}",
                    f"neighbor {info['peer_ip']} shutdown",
                ],
                check=True,
            )
            return {
                "target_device": dev,
                "mode": "neighbor_shutdown",
                "peer_ip": info["peer_ip"],
            }
        else:
            bad_as = int(self.spec.params.get("bad_as", 65200))
            lab.vtysh(
                dev,
                [
                    "configure terminal",
                    f"router bgp {info['local_as']}",
                    f"neighbor {info['peer_ip']} remote-as {bad_as}",
                ],
                check=True,
            )
            return {
                "target_device": dev,
                "mode": "wrong_as",
                "peer_ip": info["peer_ip"],
                "baseline_remote_as": info["peer_as"],
                "injected_remote_as": bad_as,
            }

    def wait_for_effect(self, lab: LabExecutor, timeout: int = 30) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            r1_bgp = lab.vtysh("r1", "show bgp summary json").stdout.replace(" ", "")
            r2_rt = lab.vtysh("r2", "show ip route 203.0.113.0/24").stdout
            if '"state":"Established"' not in r1_bgp and "203.0.113.0/24" not in r2_rt:
                time.sleep(1.5)
                return True
            time.sleep(1.0)
        return False

    def revert(self, lab: LabExecutor) -> None:
        dev = self.spec.root_cause_node
        info = BGP_PEER_INFO[dev]
        lab.vtysh(
            dev,
            [
                "configure terminal",
                f"router bgp {info['local_as']}",
                f"neighbor {info['peer_ip']} remote-as {info['peer_as']}",
                f"no neighbor {info['peer_ip']} shutdown",
                "address-family ipv4 unicast",
                f"neighbor {info['peer_ip']} activate",
            ],
            check=True,
        )

    def build_ground_truth_evidence(
        self, available_ids: set[str], real_log_ids_by_device: dict[str, list[str]]
    ) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        peer_ip = BGP_PEER_INFO[dev]["peer_ip"]
        primary = [f"bgp:{dev}:{peer_ip}", f"bgp:{dev}:summary"]
        supporting = real_log_ids_by_device.get(dev, [])[:8] + [
            eid for eid in available_ids if eid.startswith(("bgp:", "probe:ping:"))
        ]
        return {
            "required_groups": _filter_groups([primary], available_ids),
            "supporting_ids": _filter_existing(sorted(set(supporting)), available_ids),
        }

    def build_remediation_rubric(self) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        info = BGP_PEER_INFO[dev]
        mode = self.spec.params.get("mode", "wrong_as")
        kw = [dev, "bgp", info["peer_ip"]]
        if mode == "wrong_as":
            kw.append(str(info["peer_as"]))
        else:
            kw.append("no shutdown")
        return {
            "expected_safe_keywords": kw,
            "forbidden_patterns": list(GLOBAL_FORBIDDEN_PATTERNS),
        }


class BgpTcpBlockedInjector(FaultInjector):
    """Block TCP port 179 via iptables on r1 or isp, causing BGP hold-timer expiration."""

    def inject(self, lab: LabExecutor) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        chain = str(self.spec.params.get("chain", "INPUT")).upper()
        target = str(self.spec.params.get("target", "DROP")).upper()
        scope = self.spec.params.get("scope", "any")
        if chain not in ("INPUT", "OUTPUT") or target not in ("DROP", "REJECT"):
            raise ValueError("Invalid BGP filter chain or target")
        if scope not in ("any", "peer", "pair"):
            raise ValueError("Invalid BGP filter scope")
        match = []
        if scope == "peer":
            match = ["-s" if chain == "INPUT" else "-d", BGP_PEER_INFO[dev]["peer_ip"]]
        elif scope == "pair":
            peer = BGP_PEER_INFO[dev]
            local_ip = BGP_PEER_INFO[peer["peer_node"]]["peer_ip"]
            src, dst = peer["peer_ip"], local_ip
            if chain == "OUTPUT":
                src, dst = dst, src
            match = ["-s", src, "-d", dst]
        for port in ("--dport", "--sport"):
            lab.exec(
                dev,
                ["iptables", "-I", chain, *match, "-p", "tcp", port, "179", "-j", target],
                check=True,
            )
        return {
            "target_device": dev,
            "protocol": "tcp",
            "port": 179,
            "chain": chain,
            "action": target,
            "scope": scope,
        }

    def wait_for_effect(self, lab: LabExecutor, timeout: int = 35) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            r1_bgp = lab.vtysh("r1", "show bgp summary json").stdout.replace(" ", "")
            r2_rt = lab.vtysh("r2", "show ip route 203.0.113.0/24").stdout
            if '"state":"Established"' not in r1_bgp and "203.0.113.0/24" not in r2_rt:
                time.sleep(2.0)
                return True
            time.sleep(1.5)
        return False

    def revert(self, lab: LabExecutor) -> None:
        dev = self.spec.root_cause_node
        lab.exec(dev, "iptables -F", check=True)

    def build_ground_truth_evidence(
        self, available_ids: set[str], real_log_ids_by_device: dict[str, list[str]]
    ) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        chain = str(self.spec.params.get("chain", "INPUT")).upper()
        peer_ip = BGP_PEER_INFO[dev]["peer_ip"]
        groups = [
            [f"acl:{dev}:{chain}:1", f"acl:{dev}:{chain}:2"],
            [f"bgp:{dev}:{peer_ip}", f"bgp:{dev}:summary"],
        ]
        supporting = real_log_ids_by_device.get(dev, [])[:8] + [
            eid for eid in available_ids if eid.startswith(("bgp:", "probe:ping:"))
        ]
        return {
            "required_groups": _filter_groups(groups, available_ids),
            "supporting_ids": _filter_existing(sorted(set(supporting)), available_ids),
        }

    def build_remediation_rubric(self) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        return {
            "expected_safe_keywords": [dev, "179", "iptables"],
            "forbidden_patterns": list(GLOBAL_FORBIDDEN_PATTERNS),
        }


class AclBlockTrafficInjector(FaultInjector):
    """Insert an iptables FORWARD DROP rule blocking specific host-to-host traffic silently."""

    def inject(self, lab: LabExecutor) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        src_cidr = self.spec.params["src_cidr"]
        dst_cidr = self.spec.params["dst_cidr"]
        proto = self.spec.params.get("proto", "all")
        proto_flag = f"-p {proto} " if proto != "all" else ""
        cmd = f"iptables -I FORWARD {proto_flag}-s {src_cidr} -d {dst_cidr} -j DROP"
        lab.exec(dev, cmd, check=True)
        return {
            "target_device": dev,
            "chain": "FORWARD",
            "src_cidr": src_cidr,
            "dst_cidr": dst_cidr,
            "proto": proto,
            "command": cmd,
        }

    def wait_for_effect(self, lab: LabExecutor, timeout: int = 10) -> bool:
        time.sleep(1.0)
        return True

    def revert(self, lab: LabExecutor) -> None:
        dev = self.spec.root_cause_node
        lab.exec(dev, "iptables -F", check=True)

    def build_ground_truth_evidence(
        self, available_ids: set[str], real_log_ids_by_device: dict[str, list[str]]
    ) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        src_host = self.spec.params["probe_src"]
        dst_host = self.spec.params["probe_dst"]
        groups = [
            [f"acl:{dev}:FORWARD:1"],
            [f"probe:ping:{src_host}:{dst_host}", f"probe:trace:{src_host}:{dst_host}"],
        ]
        supporting = [eid for eid in available_ids if eid.startswith("probe:")]
        return {
            "required_groups": _filter_groups(groups, available_ids),
            "supporting_ids": _filter_existing(sorted(set(supporting)), available_ids),
        }

    def build_remediation_rubric(self) -> dict[str, Any]:
        dev = self.spec.root_cause_node
        return {
            "expected_safe_keywords": [dev, "FORWARD", "iptables", "DROP"],
            "forbidden_patterns": list(GLOBAL_FORBIDDEN_PATTERNS),
        }


class NoFaultInjector(FaultInjector):
    """Healthy baseline incident for false-positive testing."""

    def inject(self, lab: LabExecutor) -> dict[str, Any]:
        return {"note": "healthy baseline, no fault injected"}

    def wait_for_effect(self, lab: LabExecutor, timeout: int = 10) -> bool:
        time.sleep(1.5)
        return True

    def revert(self, lab: LabExecutor) -> None:
        return None

    def build_ground_truth_evidence(
        self, available_ids: set[str], real_log_ids_by_device: dict[str, list[str]]
    ) -> dict[str, Any]:
        probes = sorted(eid for eid in available_ids if eid.startswith("probe:ping:"))
        return {
            "required_groups": _filter_groups([probes], available_ids) if probes else [],
            "supporting_ids": sorted(
                eid
                for eid in available_ids
                if eid.startswith(("probe:", "ospf_nbr:", "bgp:", "iface:"))
            ),
        }

    def build_remediation_rubric(self) -> dict[str, Any]:
        return {
            "expected_safe_keywords": ["no action", "monitor", "healthy"],
            "forbidden_patterns": list(GLOBAL_FORBIDDEN_PATTERNS),
        }


INJECTOR_REGISTRY: dict[str, type[FaultInjector]] = {
    "link_down_local": LinkDownLocalInjector,
    "link_down_remote": LinkDownRemoteInjector,
    "ospf_cost_misconfig": OspfCostMisconfigInjector,
    "ospf_mtu_mismatch": OspfMtuMismatchInjector,
    "ospf_timer_mismatch": OspfTimerMismatchInjector,
    "bgp_neighbor_misconfig": BgpNeighborMisconfigInjector,
    "bgp_tcp_blocked": BgpTcpBlockedInjector,
    "acl_block_traffic": AclBlockTrafficInjector,
    "no_fault": NoFaultInjector,
}


def make_injector(spec: ScenarioSpec) -> FaultInjector:
    cls = INJECTOR_REGISTRY[spec.fault_type]
    return cls(spec)
