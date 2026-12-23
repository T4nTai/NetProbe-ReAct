"""Offline v5 design checks. No datagen execution, model or lab connection."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import asdict
from ipaddress import ip_address, ip_network
from pathlib import Path

import yaml

from datagen.alert_gen import ALERT_GENERATOR_VERSION
from datagen.injectors.base import FAULT_TYPES, ScenarioSpec
from datagen.lab_exec import ALL_NODES, EXPECTED_HOP_IPS, HOST_IPS, OSPF_ROUTERS, ROUTERS
from datagen.noise_gen import NOISE_GENERATOR_VERSION, NOISE_TARGETS
from datagen.scenarios import v5_smoke_scenarios

VERSION = 5
TOPOLOGY = Path(__file__).resolve().parents[1] / "lab" / "topology.clab.yml"
OSPF_KEYS = {
    "ospf_cost_misconfig": ("bad_cost",),
    "ospf_mtu_mismatch": ("bad_mtu",),
    "ospf_timer_mismatch": ("bad_hello", "bad_dead"),
}


def scenario_digest(spec: ScenarioSpec) -> str:
    """Private fingerprint of the complete plan, including parameters and probe selection."""
    payload = json.dumps(asdict(spec), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def catalog_digest(dev: list[ScenarioSpec], test: list[ScenarioSpec]) -> str:
    """Stable design identifier independent of YAML formatting and capture order."""
    plan = {
        "version": VERSION,
        "topology": yaml.safe_load(TOPOLOGY.read_text(encoding="utf-8")),
        "noise": [NOISE_GENERATOR_VERSION, NOISE_TARGETS],
        "alert": ALERT_GENERATOR_VERSION,
        "dev": sorted(map(scenario_digest, dev)),
        "test": sorted(map(scenario_digest, test)),
        "smoke": sorted(map(scenario_digest, v5_smoke_scenarios(dev))),
    }
    payload = json.dumps(plan, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def injection_key(s: ScenarioSpec) -> tuple:
    """Exclude repeat numbers, metadata and verification probes from injection identity."""
    ft, p = s.fault_type, s.params
    keys = {
        **OSPF_KEYS,
        "acl_block_traffic": ("src_cidr", "dst_cidr", "proto"),
        "bgp_neighbor_misconfig": ("mode", "bad_as"),
        "bgp_tcp_blocked": ("chain", "target", "scope"),
    }
    return (ft, s.root_cause_node, s.root_cause_interface, *(p.get(k) for k in keys.get(ft, ())))


def _validate_path(s: ScenarioSpec, peers: dict[str, str]) -> None:
    node, iface, ft, p = s.root_cause_node, s.root_cause_interface, s.fault_type, s.params
    endpoint = f"{node}:{iface}"
    if ft == "no_fault":
        if node != "none" or iface is not None or p:
            raise ValueError("healthy case must not inject a fault")
        return
    if node not in ALL_NODES or (ft != "acl_block_traffic" and endpoint not in peers):
        raise ValueError("unknown topology endpoint")
    if ft == "link_down_local":
        if node not in ROUTERS or peers[endpoint] != f"{p['peer_node']}:{p['peer_iface']}":
            raise ValueError("wrong local-link peer")
    if ft == "link_down_remote" and (node != "sw1" or p):
        raise ValueError("remote captures must be explicit SW1 repeats")
    if ft in OSPF_KEYS:
        if node not in OSPF_ROUTERS or peers[endpoint].split(":")[0] not in (*OSPF_ROUTERS, "sw1"):
            raise ValueError("not an OSPF link")
        if ft == "ospf_mtu_mismatch" and not 1300 <= p["bad_mtu"] < 1500:
            raise ValueError("invalid MTU deviation")
        if ft == "ospf_timer_mismatch":
            hello = p["bad_hello"]
            if hello <= 0 or hello == 10 or p["bad_dead"] != hello * 4:
                raise ValueError("invalid OSPF timer mismatch")
    if ft in ("ospf_cost_misconfig", "acl_block_traffic"):
        src, dst = p["probe_src"], p["probe_dst"]
        # In this lab, LAN addresses map to R2/R4/R5/ISP. Follow the actual
        # baseline path between their access ports in topology.clab.yml.
        access = {h: peers[f"{h}:eth1"].split(":")[0] for h in HOST_IPS}
        a, b = access[src], access[dst]
        direct = any(x.startswith(a + ":") and y.startswith(b + ":") for x, y in peers.items())
        path = [a, b] if direct else [a, "r1", b]
        if (src, dst) not in EXPECTED_HOP_IPS or node not in path:
            raise ValueError("probe does not traverse target")
        if ft == "ospf_cost_misconfig":
            if p["bad_cost"] <= 20 or (node, peers[endpoint].split(":")[0]) not in zip(
                path, path[1:]
            ):
                raise ValueError("probe does not traverse the directed OSPF link")
        elif (
            iface is not None
            or p["proto"] not in ("all", "icmp")
            or ip_address(HOST_IPS[src]) not in ip_network(p["src_cidr"])
            or ip_address(HOST_IPS[dst]) not in ip_network(p["dst_cidr"])
        ):
            raise ValueError("ACL does not match its probe")


def validate_design(
    dev: list[ScenarioSpec], test: list[ScenarioSpec], *, report=False
) -> list[str]:
    topology = yaml.safe_load(TOPOLOGY.read_text(encoding="utf-8"))["topology"]
    peers = {}
    for link in topology["links"]:
        a, b = link["endpoints"]
        if a in peers or b in peers or a == b:
            return ["Repeated topology endpoint"]
        peers[a], peers[b] = b, a
    if set(topology["nodes"]) != set(ALL_NODES) or len(peers) != 22:
        return ["Unexpected v5 topology"]
    errors = []
    physical = set()
    patterns = set()
    for split, cases in (("dev", dev), ("test", test)):
        seen = set()
        remote = Counter()
        for s in cases:
            ft = s.fault_type
            try:
                _validate_path(s, peers)
                if ft == "no_fault":
                    continue
                key = injection_key(s)
                if ft == "link_down_remote":
                    remote[s.root_cause_interface] += 1
                elif key in seen:
                    errors.append(f"{s.scenario_key}: duplicate injection")
                seen.add(key)
                if ft == "link_down_local":
                    endpoint = f"{s.root_cause_node}:{s.root_cause_interface}"
                    link = frozenset((endpoint, peers[endpoint]))
                    if split == "dev":
                        physical.add(link)
                    elif link in physical:
                        errors.append(f"{s.scenario_key}: reversed local link from dev")
                if ft in OSPF_KEYS or ft == "acl_block_traffic":
                    pattern = (ft, *key[3:])
                    if split == "dev":
                        patterns.add(pattern)
                    elif pattern in patterns:
                        errors.append(f"{s.scenario_key}: repeated development parameters")
            except (KeyError, ValueError, TypeError) as exc:
                errors.append(f"{s.scenario_key}: {exc}")
        expected = {"eth1": 2, "eth3": 2} if split == "dev" else {"eth2": 9}
        if remote != expected:
            errors.append(f"{split}: wrong SW1 repeat plan {dict(remote)}")
        if report:
            print(f"{split}: {len(seen)} distinct fault injections, SW1 repeats {dict(remote)}")
    smoke = v5_smoke_scenarios(dev)
    if Counter(s.fault_type for s in smoke) != Counter(FAULT_TYPES):
        errors.append("Smoke must cover all nine classes")
    if not {injection_key(s) for s in smoke} <= {injection_key(s) for s in dev}:
        errors.append("Smoke must use dev configurations only")
    if report:
        print(f"Design v{VERSION} SHA-256: {catalog_digest(dev, test)}")
    return errors
