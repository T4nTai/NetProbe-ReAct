"""Abstract interface shared by ReplayBackend and LiveBackend for the 10 read-only tools."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

VALID_DEVICES: frozenset[str] = frozenset(
    {"r1", "r2", "r3", "r4", "r5", "isp", "sw1", "h1", "h2", "h3", "h4"}
)
VALID_ROUTERS: frozenset[str] = frozenset({"r1", "r2", "r3", "r4", "r5", "isp"})
VALID_OSPF_ROUTERS: frozenset[str] = frozenset({"r1", "r2", "r3", "r4", "r5"})
VALID_BGP_ROUTERS: frozenset[str] = frozenset({"r1", "isp"})
VALID_ACL_DEVICES: frozenset[str] = frozenset({"r1", "r2", "r3", "r4", "r5", "isp", "sw1"})
VALID_HOSTS: frozenset[str] = frozenset({"h1", "h2", "h3", "h4"})

HOST_IP_MAP: dict[str, str] = {
    "h1": "10.1.2.10",
    "h2": "10.1.4.10",
    "h3": "10.1.5.10",
    "h4": "203.0.113.10",
}
IP_TO_HOST_MAP: dict[str, str] = {ip: host for host, ip in HOST_IP_MAP.items()}

ROUTER_LOOPBACK_MAP: dict[str, str] = {
    "r1": "10.255.0.1",
    "r2": "10.255.0.2",
    "r3": "10.255.0.3",
    "r4": "10.255.0.4",
    "r5": "10.255.0.5",
    "isp": "198.51.100.1",
}

MAX_LOG_LIMIT = 50

BASELINE_TOPOLOGY: dict[str, Any] = {
    "evidence_id": "topo:lab",
    "lab_name": "b2-net-rca",
    "nodes": {
        "r1": {"role": "router", "as": 65001, "loopback": "10.255.0.1/32", "protocols": ["ospf", "ebgp"]},
        "r2": {"role": "router", "as": 65001, "loopback": "10.255.0.2/32", "protocols": ["ospf"]},
        "r3": {"role": "router", "as": 65001, "loopback": "10.255.0.3/32", "protocols": ["ospf"]},
        "r4": {"role": "router", "as": 65001, "loopback": "10.255.0.4/32", "protocols": ["ospf"]},
        "r5": {"role": "router", "as": 65001, "loopback": "10.255.0.5/32", "protocols": ["ospf"]},
        "isp": {"role": "router", "as": 65100, "loopback": "198.51.100.1/32", "protocols": ["ebgp"]},
        "sw1": {"role": "switch", "bridge": "br0", "ports": ["eth1", "eth2", "eth3"]},
        "h1": {"role": "host", "ip": "10.1.2.10/24", "gateway": "10.1.2.1", "router": "r2"},
        "h2": {"role": "host", "ip": "10.1.4.10/24", "gateway": "10.1.4.1", "router": "r4"},
        "h3": {"role": "host", "ip": "10.1.5.10/24", "gateway": "10.1.5.1", "router": "r5"},
        "h4": {"role": "host", "ip": "203.0.113.10/24", "gateway": "203.0.113.1", "router": "isp"},
    },
    "links": [
        {"a": "r1:eth1", "a_ip": "10.0.123.1/24", "b": "sw1:eth1", "b_ip": None, "subnet": "10.0.123.0/24", "region": "sw1_segment"},
        {"a": "r2:eth1", "a_ip": "10.0.123.2/24", "b": "sw1:eth2", "b_ip": None, "subnet": "10.0.123.0/24", "region": "sw1_segment"},
        {"a": "r3:eth1", "a_ip": "10.0.123.3/24", "b": "sw1:eth3", "b_ip": None, "subnet": "10.0.123.0/24", "region": "sw1_segment"},
        {"a": "r1:eth2", "a_ip": "10.0.14.1/30", "b": "r4:eth1", "b_ip": "10.0.14.2/30", "subnet": "10.0.14.0/30", "region": "triangle_r1_r4_r5"},
        {"a": "r1:eth3", "a_ip": "10.0.15.1/30", "b": "r5:eth1", "b_ip": "10.0.15.2/30", "subnet": "10.0.15.0/30", "region": "triangle_r1_r4_r5"},
        {"a": "r4:eth2", "a_ip": "10.0.45.1/30", "b": "r5:eth2", "b_ip": "10.0.45.2/30", "subnet": "10.0.45.0/30", "region": "triangle_r1_r4_r5"},
        {"a": "r1:eth4", "a_ip": "172.16.0.1/30", "b": "isp:eth1", "b_ip": "172.16.0.2/30", "subnet": "172.16.0.0/30", "region": "ebgp_r1_isp"},
        {"a": "r2:eth2", "a_ip": "10.1.2.1/24", "b": "h1:eth1", "b_ip": "10.1.2.10/24", "subnet": "10.1.2.0/24", "region": "sw1_segment"},
        {"a": "r4:eth3", "a_ip": "10.1.4.1/24", "b": "h2:eth1", "b_ip": "10.1.4.10/24", "subnet": "10.1.4.0/24", "region": "triangle_r1_r4_r5"},
        {"a": "r5:eth3", "a_ip": "10.1.5.1/24", "b": "h3:eth1", "b_ip": "10.1.5.10/24", "subnet": "10.1.5.0/24", "region": "triangle_r1_r4_r5"},
        {"a": "isp:eth2", "a_ip": "203.0.113.1/24", "b": "h4:eth1", "b_ip": "203.0.113.10/24", "subnet": "203.0.113.0/24", "region": "ebgp_r1_isp"},
    ],
    "design_invariants": {
        "mtu": 1500,
        "ospf_area": "0.0.0.0",
        "ospf_cost": 10,
        "ospf_hello_sec": 10,
        "ospf_dead_sec": 40,
        "ebgp_r1_as": 65001,
        "ebgp_isp_as": 65100,
        "ebgp_keepalive_sec": 5,
        "ebgp_holdtime_sec": 15,
        "acl_default_policy": "ACCEPT",
    },
}


def extract_evidence_ids(payload: Any) -> set[str]:
    """Recursively collect every `evidence_id` / `summary_evidence_id` from a tool response."""
    found: set[str] = set()
    if isinstance(payload, dict):
        for k, v in payload.items():
            if k in ("evidence_id", "summary_evidence_id") and isinstance(v, str) and v:
                found.add(v)
            else:
                found.update(extract_evidence_ids(v))
    elif isinstance(payload, list):
        for item in payload:
            found.update(extract_evidence_ids(item))
    return found


class ToolBackend(ABC):
    """Unified read-only interface implemented by ReplayBackend and LiveBackend."""

    @abstractmethod
    def search_logs(
        self,
        device: str | None = None,
        daemon: str | None = None,
        query: str | None = None,
        severity: str | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search device routing/link logs with pagination (limit capped at 50)."""

    @abstractmethod
    def get_topology(self) -> dict[str, Any]:
        """Return lab topology nodes, links, IP plan, and design invariants."""

    @abstractmethod
    def get_interface_status(self, device: str) -> dict[str, Any]:
        """Return interface link state, flags, MTU, and packet/error counters."""

    @abstractmethod
    def get_ospf_neighbors(self, device: str) -> dict[str, Any]:
        """Return OSPF neighbor table for an OSPF router (r1..r5)."""

    @abstractmethod
    def get_ospf_interface(self, device: str) -> dict[str, Any]:
        """Return OSPF interface parameters (area, cost, MTU, hello/dead timers)."""

    @abstractmethod
    def get_bgp_summary(self, device: str) -> dict[str, Any]:
        """Return eBGP summary and peer states for a BGP router (r1, isp)."""

    @abstractmethod
    def get_routes(self, device: str, prefix: str | None = None) -> dict[str, Any]:
        """Return IPv4 routing table entries, optionally filtered by prefix."""

    @abstractmethod
    def get_acl(self, device: str) -> dict[str, Any]:
        """Return iptables chains, default policies, and rules with packet/byte counters."""

    @abstractmethod
    def ping(self, src: str, dst: str) -> dict[str, Any]:
        """Run ICMP ping (-c 5) from source host/node to destination host/node/IP."""

    @abstractmethod
    def traceroute(self, src: str, dst: str) -> dict[str, Any]:
        """Run numeric traceroute (-n) from source host/node to destination host/node/IP."""
