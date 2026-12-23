"""Dashboard data providers. Only public telemetry is used by the viewer."""

from __future__ import annotations

import copy
import itertools
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from datagen.lab_exec import ACL_DEVICES, BGP_ROUTERS, HOSTS, OSPF_ROUTERS, ROUTERS
from datagen.scenarios import get_smoke_scenarios
from tools.backend_base import BASELINE_TOPOLOGY, MAX_LOG_LIMIT
from tools.live_backend import LiveBackend
from tools.replay_backend import ReplayBackend, list_incidents

ROOT = Path(__file__).resolve().parents[1]
DEV = ROOT / "data" / "dev"
DEV_V4 = ROOT / "data" / "v4" / "dev"
DESIGN = BASELINE_TOPOLOGY["nodes"]
SCENARIOS = {s.fault_type: s for s in get_smoke_scenarios() if s.fault_type != "no_fault"}
PAIRS = [
    *itertools.combinations(("r1", "r2", "r3"), 2),
    *itertools.combinations(("r1", "r4", "r5"), 2),
]


def topology():
    lab = yaml.safe_load((ROOT / "lab/topology.clab.yml").read_text(encoding="utf8"))
    wiring = lab["topology"]
    expected = {frozenset((row["a"], row["b"])): row for row in BASELINE_TOPOLOGY["links"]}
    if set(wiring["nodes"]) != set(DESIGN):
        raise ValueError("Node list differs from the NetProbe data contract")
    links = []
    for link in wiring["links"]:
        row = expected.pop(frozenset(link["endpoints"]))
        links.append({**row, "mtu": link["mtu"]})
    if expected:
        raise ValueError("Incomplete topology")
    return {
        "name": lab["name"],
        "nodes": DESIGN,
        "links": links,
        "pairs": PAIRS,
        "faults": [
            {"id": s.fault_type, "device": s.root_cause_node, "port": s.root_cause_interface}
            for s in SCENARIOS.values()
        ],
    }


TOPOLOGY = topology()


def incidents(version="v3"):
    root = DEV_V4 if version == "v4" else DEV
    if not (root / "index.json").is_file():
        return {}
    pattern = r"inc_[0-9a-f]{32}" if version == "v4" else r"inc_\d{4}"
    return {
        p.name: p
        for p in list_incidents(root)
        if re.fullmatch(pattern, p.name)
        and p.parent == root
        and p.resolve() == root.resolve() / p.name
        and (p / "alert.json").is_file()
    }


def read_device(backend, name):
    info = backend.get_interface_status(name)
    if "error" in info:
        raise ValueError("Missing interface table")
    data = {
        "ports": [p for p in info["interfaces"] if p["ifname"].startswith("eth")],
        "time": info["collected_at"],
    }
    if name in OSPF_ROUTERS:
        data["neighbors"] = backend.get_ospf_neighbors(name)["neighbors"]
        interfaces = backend.get_ospf_interface(name)["interfaces"]
        for port in data["ports"]:
            match = next((i for i in interfaces if i["ifname"] == port["ifname"]), None)
            if match:
                port["ospf"] = match
    if name in BGP_ROUTERS:
        data["bgp"] = backend.get_bgp_summary(name)["peers"]
    if name in ROUTERS:
        data["routes"] = backend.get_routes(name)["routes"]
    if name in ACL_DEVICES:
        data["acl"] = backend.get_acl(name)["chains"]
    if name in HOSTS and isinstance(backend, ReplayBackend):
        data["probes"] = {
            dst: {
                "ping": backend.ping(name, dst),
                "trace": backend.traceroute(name, dst),
            }
            for dst in HOSTS
            if name != dst
        }
    return data


def read_logs(backend):
    # Page through the public tool, keeping the viewer separate from diagnostic sessions.
    first = backend.search_logs(limit=MAX_LOG_LIMIT)
    rows = first["entries"]
    for offset in range(MAX_LOG_LIMIT, first["total_matched"], MAX_LOG_LIMIT):
        rows.extend(backend.search_logs(limit=MAX_LOG_LIMIT, offset=offset)["entries"])
    return rows


def replay(path, noise):
    backend = ReplayBackend(path, noise)
    return {
        "devices": {n: read_device(backend, n) for n in DESIGN},
        "logs": read_logs(backend),
        "alert": backend.get_alert(),
        "fault": None,
    }


def live():
    # One backend per worker. No probes, active checks, or access to fault labels.
    def read(node):
        try:
            return read_device(LiveBackend(), node)
        except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError):
            return {"ports": [], "unavailable": True}

    with ThreadPoolExecutor(max_workers=6) as pool:
        devices = dict(zip(DESIGN, pool.map(read, DESIGN)))
    if all(d.get("unavailable") for d in devices.values()):
        raise RuntimeError("Lab unavailable")
    log_error = False
    try:
        backend = LiveBackend()
        count = backend.search_logs(limit=1)["total_matched"]
        logs = backend.search_logs(offset=max(0, count - MAX_LOG_LIMIT), limit=MAX_LOG_LIMIT)[
            "entries"
        ]
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError):
        logs, log_error = [], True
    return {"devices": devices, "logs": logs, "logError": log_error, "fault": None}


def _empty_node(name):
    data = {"ports": []}
    if name in OSPF_ROUTERS:
        data["neighbors"] = []
    if name in BGP_ROUTERS:
        data["bgp"] = [
            {
                "peer_ip": "172.16.0.2" if name == "r1" else "172.16.0.1",
                "state": "Established",
                "remote_as": 65100 if name == "r1" else 65001,
            }
        ]
    if name in ACL_DEVICES:
        data["acl"] = {c: {"policy": "ACCEPT", "rules": []} for c in ("INPUT", "OUTPUT", "FORWARD")}
    if name in ROUTERS:
        data["routes"] = []
    return data


def _baseline():
    devices = {n: _empty_node(n) for n in DESIGN}
    for link in TOPOLOGY["links"]:
        for side in ("a", "b"):
            n, iface = link[side].split(":")
            port = {"ifname": iface, "operstate": "UP", "mtu": link["mtu"], "flags": ["UP"]}
            if n in OSPF_ROUTERS and iface != "eth4":
                port["ospf"] = {
                    "cost": 10,
                    "hello_interval_ms": 10000,
                    "dead_interval_ms": 40000,
                    "area": "0.0.0.0",
                }
            devices[n]["ports"].append(port)
            if n in ROUTERS:
                devices[n]["routes"].append(
                    {
                        "prefix": link["subnet"],
                        "entries": [{"protocol": "connected", "nexthops": [{"interface": iface}]}],
                    }
                )
    for a, b in PAIRS:
        for n, peer in ((a, b), (b, a)):
            devices[n]["neighbors"].append(
                {"neighbor_id": DESIGN[peer]["loopback"].split("/")[0], "state": "Full"}
            )
    return devices


BASELINE = _baseline()


def simulation(fault=None):
    devices = copy.deepcopy(BASELINE)
    now = datetime.now(timezone.utc)
    logs = []

    def event(seconds, node, daemon, text, severity="info"):
        logs.append(
            {
                "timestamp": (now - timedelta(seconds=seconds)).isoformat(),
                "device": node,
                "daemon": daemon,
                "severity": severity,
                "message": text,
                "evidence_id": f"sim:{len(logs) + 1}",
            }
        )

    event(24, "sw1", "kernel", "Bridge br0 hoạt động • 3 cổng chuyển tiếp")
    event(19, "r4", "ospfd", "Láng giềng 10.255.0.5 chuyển sang trạng thái Full")
    event(12, "r1", "ospfd", "Hoàn tất tính toán SPF cho area 0.0.0.0")
    event(6, "isp", "bgpd", "Phiên eBGP với 172.16.0.1 đã thiết lập")
    if fault:
        s = SCENARIOS[fault]
        name = s.root_cause_node
        dev = devices[name]
        port = next((p for p in dev["ports"] if p["ifname"] == s.root_cause_interface), None)
        lost = []
        if fault.startswith("link_down"):
            endpoint = f"{name}:{s.root_cause_interface}"
            link = next(row for row in TOPOLOGY["links"] if endpoint in (row["a"], row["b"]))
            for side in ("a", "b"):
                node, key = link[side].split(":")
                found = next(p for p in devices[node]["ports"] if p["ifname"] == key)
                found.update(operstate="DOWN", flags=[] if node == name else ["NO-CARRIER"])
            if fault == "link_down_remote":
                lost = [("r2", "r1"), ("r2", "r3")]
            else:
                dev["routes"] = [r for r in dev["routes"] if r["prefix"] != link["subnet"]]
            event(0, name, "kernel", f"{s.root_cause_interface} • Mất liên kết", "warning")
        elif fault.startswith("ospf_"):
            if "cost" in fault:
                port["ospf"]["cost"] = s.params["bad_cost"]
                event(0, name, "ospfd", "Đổi chi phí eth2 lên 200 • Tính lại đường đi", "notice")
            elif "timer" in fault:
                port["ospf"].update(
                    hello_interval_ms=s.params["bad_hello"] * 1000,
                    dead_interval_ms=s.params["bad_dead"] * 1000,
                )
                lost = [("r4", "r5")]
                event(0, name, "ospfd", "Hello / Dead interval không khớp trên eth2", "warning")
            else:
                port["mtu"] = s.params["bad_mtu"]
                lost = [("r1", "r4")]
                event(0, name, "ospfd", "MTU không khớp trên eth1 • ExStart", "warning")
        elif fault.startswith("bgp_"):
            for n in BGP_ROUTERS:
                devices[n]["bgp"][0]["state"] = "Active"
            if "neighbor" in fault:
                dev["bgp"][0]["remote_as"] = s.params["bad_as"]
            else:
                dev["acl"]["INPUT"]["rules"] = [
                    {"target": "DROP", "prot": "tcp", "extra": f"{flag} 179"}
                    for flag in ("sport", "dport")
                ]
            event(0, name, "bgpd", "Phiên eBGP bị gián đoạn", "error")
        else:
            dev["acl"]["FORWARD"]["rules"] = [
                {
                    "target": "DROP",
                    "source": s.params["src_cidr"],
                    "destination": s.params["dst_cidr"],
                    "prot": "all",
                    "pkts": 5,
                }
            ]
            event(0, name, "kernel", "ACL FORWARD chặn lưu lượng H1 → H2", "warning")
        for a, b in lost:
            for n, peer in ((a, b), (b, a)):
                for row in devices[n]["neighbors"]:
                    if row["neighbor_id"] == DESIGN[peer]["loopback"].split("/")[0]:
                        row["state"] = "ExStart" if fault == "ospf_mtu_mismatch" else "Down"
    return {"devices": devices, "logs": logs, "fault": fault}
