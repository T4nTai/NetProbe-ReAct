"""Telemetry collector capturing probes, snapshots, and raw logs per Data Contract."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from datagen.lab_exec import (
    ACL_DEVICES,
    ALL_NODES,
    BGP_ROUTERS,
    HOST_IPS,
    HOSTS,
    OSPF_ROUTERS,
    ROUTERS,
    CmdResult,
    LabExecutor,
    LinkMonitorEvent,
    utc_now_iso,
)


class TelemetryError(RuntimeError):
    """The lab did not provide usable telemetry."""


def _checked_stdout(
    result: CmdResult, device: str, command: str, *, success_codes: tuple[int, ...] = (0,)
) -> str:
    if result.returncode not in success_codes:
        detail = result.stderr.strip() or result.stdout.strip() or "no output"
        raise TelemetryError(f"{device}: {command} exited with {result.returncode}: {detail}")
    return result.stdout


def _read_json(result: CmdResult, device: str, command: str, expected_type: type) -> Any:
    output = _checked_stdout(result, device, command)
    try:
        data = json.loads(output)
    except json.JSONDecodeError as exc:
        raise TelemetryError(f"{device}: {command} returned invalid JSON") from exc
    if not isinstance(data, expected_type):
        raise TelemetryError(f"{device}: {command} expected JSON {expected_type.__name__}")
    return data


@dataclass
class RawLogEntry:
    timestamp: str
    device: str
    source: str  # "frr" | "ip_monitor" | "syslog"
    daemon: str  # "ospfd" | "bgpd" | "zebra" | "kernel" | "systemd"
    severity: str
    message: str


def _parse_ping(src: str, dst: str, dst_ip: str, raw: str) -> dict[str, Any]:
    avg_rtt: float | None = None

    m = re.search(
        r"(\d+)\s+packets transmitted,\s+(\d+)\s+(?:packets\s+)?received.*?([\d.]+)%\s+packet loss",
        raw,
    )
    if not m:
        raise TelemetryError(f"{src}: ping to {dst} returned no packet statistics")
    tx, rx, loss = int(m.group(1)), int(m.group(2)), float(m.group(3))

    m_rtt = re.search(r"(?:rtt|round-trip)\s+min/avg/max(?:/\w+)?\s*=\s*[\d.]+/([\d.]+)/", raw)
    if m_rtt:
        avg_rtt = float(m_rtt.group(1))

    return {
        "evidence_id": f"probe:ping:{src}:{dst}",
        "src": src,
        "dst": dst,
        "dst_ip": dst_ip,
        "transmitted": tx,
        "received": rx,
        "loss_pct": loss,
        "avg_rtt_ms": avg_rtt,
        "raw": raw.strip(),
    }


def _parse_traceroute(src: str, dst: str, dst_ip: str, raw: str) -> dict[str, Any]:
    hops: list[dict[str, Any]] = []
    hop_re = re.compile(r"^\s*(\d+)\s+(\S+)(?:\s+([\d.]+)\s*ms)?")
    for line in raw.splitlines():
        m = hop_re.match(line)
        if not m:
            continue
        hop_num = int(m.group(1))
        hop_ip = m.group(2)
        rtt = float(m.group(3)) if m.group(3) else None
        hops.append({"hop": hop_num, "ip": hop_ip, "rtt_ms": rtt})

    if not hops:
        raise TelemetryError(f"{src}: traceroute to {dst} returned no hop records")
    reached = any(h["ip"] == dst_ip for h in hops)
    return {
        "evidence_id": f"probe:trace:{src}:{dst}",
        "src": src,
        "dst": dst,
        "dst_ip": dst_ip,
        "reached": reached,
        "hops": hops,
        "raw": raw.strip(),
    }


def collect_ping(lab: LabExecutor, src: str, dst: str, dst_ip: str) -> dict[str, Any]:
    result = lab.exec(src, ["ping", "-c", "5", "-i", "0.2", "-W", "1", dst_ip], timeout=12)
    output = _checked_stdout(result, src, f"ping to {dst}", success_codes=(0, 1))
    return _parse_ping(src, dst, dst_ip, output)


def collect_traceroute(lab: LabExecutor, src: str, dst: str, dst_ip: str) -> dict[str, Any]:
    result = lab.exec(
        src, ["traceroute", "-n", "-w", "1", "-q", "1", "-m", "10", dst_ip], timeout=15
    )
    output = _checked_stdout(result, src, f"traceroute to {dst}")
    return _parse_traceroute(src, dst, dst_ip, output)


def collect_probes(lab: LabExecutor) -> dict[str, Any]:
    """Run ping (-c 5) and traceroute (-n) between all 12 host pairs in parallel."""
    pairs = [(s, d) for s in HOSTS for d in HOSTS if s != d]
    ping_results: dict[str, Any] = {}
    trace_results: dict[str, Any] = {}

    def run_pair(pair: tuple[str, str]) -> tuple[str, dict[str, Any], dict[str, Any]]:
        src, dst = pair
        dst_ip = HOST_IPS[dst]
        key = f"{src}->{dst}"
        return (
            key,
            collect_ping(lab, src, dst, dst_ip),
            collect_traceroute(lab, src, dst, dst_ip),
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        for key, p_data, t_data in pool.map(run_pair, pairs):
            ping_results[key] = p_data
            trace_results[key] = t_data

    return {
        "collected_at": utc_now_iso(),
        "ping": dict(sorted(ping_results.items())),
        "traceroute": dict(sorted(trace_results.items())),
    }


def _collect_interfaces(lab: LabExecutor, device: str, ts: str) -> dict[str, Any]:
    res = lab.exec(device, ["ip", "-s", "-j", "link"], timeout=10)
    raw_ifaces = _read_json(res, device, "ip -s -j link", list)
    if not raw_ifaces or any(
        not isinstance(item, dict) or not item.get("ifname") for item in raw_ifaces
    ):
        raise TelemetryError(f"{device}: ip link returned no usable interface list")
    parsed: list[dict[str, Any]] = []
    for item in raw_ifaces:
        ifname = item.get("ifname", "")
        if ifname == "eth0":  # Skip Containerlab management interface
            continue
        stats = item.get("stats64", item.get("stats", {}))
        rx = stats.get("rx", {})
        tx = stats.get("tx", {})
        parsed.append(
            {
                "evidence_id": f"iface:{device}:{ifname}",
                "ifname": ifname,
                "operstate": item.get("operstate", "UNKNOWN"),
                "flags": item.get("flags", []),
                "mtu": item.get("mtu", 1500),
                "master": item.get("master"),
                "rx_packets": rx.get("packets", 0),
                "tx_packets": tx.get("packets", 0),
                "rx_errors": rx.get("errors", 0),
                "tx_errors": tx.get("errors", 0),
                "rx_dropped": rx.get("dropped", 0),
                "tx_dropped": tx.get("dropped", 0),
            }
        )
    return {"device": device, "collected_at": ts, "interfaces": parsed}


def _collect_ospf_neighbors(lab: LabExecutor, device: str, ts: str) -> dict[str, Any]:
    res = lab.vtysh(device, "show ip ospf neighbor json", timeout=10)
    raw = _read_json(res, device, "show ip ospf neighbor json", dict)
    # FRR 10 may wrap under VRF ("default": {"neighbors": ...}) or top-level "neighbors"
    if "neighbors" in raw:
        neighbors_map = raw.get("neighbors", {})
    elif "default" in raw and isinstance(raw["default"], dict):
        neighbors_map = raw["default"].get("neighbors", {})
    elif not raw:
        neighbors_map = {}
    else:
        raise TelemetryError(f"{device}: OSPF neighbor JSON has no neighbor table")

    neighbors: list[dict[str, Any]] = []
    for nbr_id, entries in sorted(neighbors_map.items()):
        if not isinstance(entries, list):
            entries = [entries]
        for entry in entries:
            priority = entry.get("nbrPriority")
            if priority is None:
                priority = entry.get("priority")
            state = entry.get("nbrState") or entry.get("state") or entry.get("converged")
            dead_ms = entry.get("routerDeadIntervalTimerDueMsec")
            if dead_ms is None:
                dead_ms = entry.get("deadTimeMsecs")
            neighbors.append(
                {
                    "evidence_id": f"ospf_nbr:{device}:{nbr_id}",
                    "neighbor_id": nbr_id,
                    "priority": priority,
                    "state": state,
                    "dead_time_msec": dead_ms,
                    "dead_time": entry.get("deadTime"),
                    "address": entry.get("ifaceAddress"),
                    "interface": entry.get("ifaceName"),
                }
            )
    return {
        "device": device,
        "collected_at": ts,
        "summary_evidence_id": f"ospf_nbr:{device}:summary",
        "neighbor_count": len(neighbors),
        "neighbors": neighbors,
    }


def _collect_ospf_interface(lab: LabExecutor, device: str, ts: str) -> dict[str, Any]:
    res = lab.vtysh(device, "show ip ospf interface json", timeout=10)
    raw = _read_json(res, device, "show ip ospf interface json", dict)
    if raw and "interfaces" not in raw:
        raise TelemetryError(f"{device}: OSPF interface JSON has no interface table")
    ifaces_map = raw.get("interfaces", {})
    interfaces: list[dict[str, Any]] = []
    for ifname, info in sorted(ifaces_map.items()):
        if ifname == "eth0":
            continue
        hello_ms = info.get("timerMsecs")
        if hello_ms is None and info.get("timerHelloSecs") is not None:
            hello_ms = int(info["timerHelloSecs"]) * 1000
        dead_ms = info.get("timerDeadMsecs")
        if dead_ms is None and info.get("timerDeadSecs") is not None:
            dead_ms = int(info["timerDeadSecs"]) * 1000
        interfaces.append(
            {
                "evidence_id": f"ospf_if:{device}:{ifname}",
                "ifname": ifname,
                "if_up": info.get("ifUp"),
                "ip_address": info.get("ipAddress"),
                "prefix_len": info.get("ipAddressPrefixlen"),
                "area": info.get("area"),
                "cost": info.get("cost"),
                "mtu_bytes": info.get("mtuBytes"),
                "network_type": info.get("networkType"),
                "state": info.get("state"),
                "hello_interval_ms": hello_ms,
                "dead_interval_ms": dead_ms,
                "passive": info.get("timerPassiveIface", False),
                "nbr_count": info.get("nbrCount"),
                "nbr_adjacent_count": info.get("nbrAdjacentCount"),
            }
        )
    return {"device": device, "collected_at": ts, "interfaces": interfaces}


def _collect_bgp_summary(lab: LabExecutor, device: str, ts: str) -> dict[str, Any]:
    res = lab.vtysh(device, "show bgp summary json", timeout=10)
    raw = _read_json(res, device, "show bgp summary json", dict)
    if raw and "ipv4Unicast" not in raw:
        raise TelemetryError(f"{device}: BGP summary JSON has no IPv4 unicast table")
    v4 = raw.get("ipv4Unicast", {})
    peers_map = v4.get("peers", {})
    peers: list[dict[str, Any]] = []
    for peer_ip, pinfo in sorted(peers_map.items()):
        peers.append(
            {
                "evidence_id": f"bgp:{device}:{peer_ip}",
                "peer_ip": peer_ip,
                "remote_as": pinfo.get("remoteAs"),
                "state": pinfo.get("state"),
                "pfx_rcd": pinfo.get("pfxRcd"),
                "pfx_snt": pinfo.get("pfxSnt"),
                "msg_rcvd": pinfo.get("msgRcvd"),
                "msg_sent": pinfo.get("msgSent"),
                "peer_uptime": pinfo.get("peerUptime"),
            }
        )
    return {
        "device": device,
        "collected_at": ts,
        "summary_evidence_id": f"bgp:{device}:summary",
        "local_as": v4.get("as"),
        "router_id": v4.get("routerId"),
        "peer_count": len(peers),
        "peers": peers,
    }


def _collect_routes(lab: LabExecutor, device: str, ts: str) -> dict[str, Any]:
    res = lab.vtysh(device, "show ip route json", timeout=10)
    raw = _read_json(res, device, "show ip route json", dict)
    routes: list[dict[str, Any]] = []
    for prefix, entries in sorted(raw.items()):
        # Skip Containerlab management subnet 172.20.20.0/24 and default mgmt route via eth0
        filtered_entries: list[dict[str, Any]] = []
        for e in entries:
            nhs = e.get("nexthops", [])
            if any(nh.get("interfaceName") == "eth0" for nh in nhs):
                continue
            filtered_entries.append(
                {
                    "protocol": e.get("protocol"),
                    "selected": e.get("selected", False),
                    "installed": e.get("installed", False),
                    "distance": e.get("distance"),
                    "metric": e.get("metric"),
                    "nexthops": [
                        {
                            "ip": nh.get("ip"),
                            "interface": nh.get("interfaceName"),
                            "active": nh.get("active", False),
                            "directly_connected": nh.get("directlyConnected", False),
                        }
                        for nh in nhs
                    ],
                }
            )
        if not filtered_entries:
            continue
        routes.append(
            {
                "evidence_id": f"route:{device}:{prefix}",
                "prefix": prefix,
                "entries": filtered_entries,
            }
        )
    return {"device": device, "collected_at": ts, "routes": routes}


def _parse_iptables_count(val: str) -> int:
    val = val.strip().upper()
    mult = 1
    if val.endswith("K"):
        mult, val = 1000, val[:-1]
    elif val.endswith("M"):
        mult, val = 1_000_000, val[:-1]
    elif val.endswith("G"):
        mult, val = 1_000_000_000, val[:-1]
    try:
        return int(float(val) * mult)
    except ValueError:
        return 0


def _collect_acl(lab: LabExecutor, device: str, ts: str) -> dict[str, Any]:
    res = lab.exec(device, ["iptables", "-L", "-n", "-v", "--line-numbers"], timeout=10)
    output = _checked_stdout(res, device, "iptables -L")
    chains: dict[str, Any] = {}
    current_chain: str | None = None

    chain_re = re.compile(r"^Chain\s+(\S+)\s+\(policy\s+(\S+)")
    rule_re = re.compile(
        r"^\s*(\d+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)(?:\s+(.*))?$"
    )

    for line in output.splitlines():
        m_ch = chain_re.match(line)
        if m_ch:
            current_chain = m_ch.group(1)
            policy = m_ch.group(2)
            chains[current_chain] = {
                "evidence_id": f"acl:{device}:{current_chain}:policy",
                "policy": policy,
                "rules": [],
            }
            continue
        if current_chain is None or line.strip().startswith("num") or not line.strip():
            continue
        m_r = rule_re.match(line)
        if m_r:
            num = int(m_r.group(1))
            prot = m_r.group(5)
            if prot == "0":
                prot = "all"
            elif prot == "6":
                prot = "tcp"
            elif prot == "17":
                prot = "udp"
            elif prot == "1":
                prot = "icmp"
            chains[current_chain]["rules"].append(
                {
                    "evidence_id": f"acl:{device}:{current_chain}:{num}",
                    "num": num,
                    "pkts": _parse_iptables_count(m_r.group(2)),
                    "bytes": _parse_iptables_count(m_r.group(3)),
                    "target": m_r.group(4),
                    "prot": prot,
                    "in_iface": m_r.group(7),
                    "out_iface": m_r.group(8),
                    "source": m_r.group(9),
                    "destination": m_r.group(10),
                    "extra": (m_r.group(11) or "").strip(),
                }
            )
    if not {"INPUT", "FORWARD", "OUTPUT"} <= chains.keys():
        raise TelemetryError(f"{device}: iptables output is missing filter chain policies")
    return {"device": device, "collected_at": ts, "chains": chains}


def collect_snapshots(lab: LabExecutor) -> dict[str, dict[str, dict[str, Any]]]:
    """Collect all 6 snapshot categories across the appropriate lab devices."""
    ts = utc_now_iso()
    return {
        "interfaces": {dev: _collect_interfaces(lab, dev, ts) for dev in ALL_NODES},
        "ospf_neighbors": {dev: _collect_ospf_neighbors(lab, dev, ts) for dev in OSPF_ROUTERS},
        "ospf_interface": {dev: _collect_ospf_interface(lab, dev, ts) for dev in OSPF_ROUTERS},
        "bgp_summary": {dev: _collect_bgp_summary(lab, dev, ts) for dev in BGP_ROUTERS},
        "routes": {dev: _collect_routes(lab, dev, ts) for dev in ROUTERS},
        "acl": {dev: _collect_acl(lab, dev, ts) for dev in ACL_DEVICES},
    }


def _parse_frr_log_line(device: str, line: str) -> RawLogEntry | None:
    line = line.strip()
    if not line:
        return None
    # FRR severity before the daemon name is optional.
    m = re.match(
        r"^(\d{4})/(\d{2})/(\d{2})\s+(\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+"
        r"(?:(\w+):\s+)?(OSPF|BGP|ZEBRA|STATIC|MGMTD)[^:]*:\s*(.*)$",
        line,
        flags=re.IGNORECASE,
    )
    if m:
        ts = f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{m.group(4)}Z"
        raw_sev = (m.group(5) or "info").lower()
        sev_map = {
            "emergencies": "critical",
            "alerts": "critical",
            "critical": "critical",
            "errors": "error",
            "error": "error",
            "warnings": "warning",
            "warning": "warning",
            "notifications": "notice",
            "notice": "notice",
            "informational": "info",
            "info": "info",
            "debugging": "debug",
            "debug": "debug",
        }
        severity = sev_map.get(raw_sev, "info")
        raw_daemon = m.group(6).lower()
        daemon = (
            "ospfd"
            if "ospf" in raw_daemon
            else "bgpd"
            if "bgp" in raw_daemon
            else "zebra"
        )
        msg = m.group(7).strip()
        # Keep the original component in the message within the existing daemon schema.
        if raw_daemon in ("static", "mgmtd"):
            msg = f"{m.group(6)}: {msg}"
        return RawLogEntry(
            timestamp=ts,
            device=device,
            source="frr",
            daemon=daemon,
            severity=severity,
            message=msg,
        )

    # Fallback: preserve raw line with best-effort daemon detection
    low = line.lower()
    daemon = "ospfd" if "ospf" in low else "bgpd" if "bgp" in low else "zebra"
    return RawLogEntry(
        timestamp=utc_now_iso(),
        device=device,
        source="frr",
        daemon=daemon,
        severity="info",
        message=line,
    )


def read_frr_log(lab: LabExecutor, device: str) -> str:
    result = lab.exec(device, ["cat", "/var/log/frr/frr.log"], timeout=10)
    return _checked_stdout(result, device, "read FRR log")


def collect_raw_logs(
    lab: LabExecutor,
    monitor_events: list[LinkMonitorEvent],
) -> list[RawLogEntry]:
    """Collect real FRR logs from routers and merge with captured `ip monitor link` events."""
    entries: list[RawLogEntry] = []

    for r in ROUTERS:
        for line in read_frr_log(lab, r).splitlines():
            parsed = _parse_frr_log_line(r, line)
            if parsed is not None:
                entries.append(parsed)

    for ev in monitor_events:
        # Ignore Containerlab management interface eth0 events
        if "eth0" in ev.message:
            continue
        sev = "warning" if ("DOWN" in ev.message or "NO-CARRIER" in ev.message) else "notice"
        entries.append(
            RawLogEntry(
                timestamp=ev.timestamp,
                device=ev.device,
                source="ip_monitor",
                daemon="kernel",
                severity=sev,
                message=ev.message,
            )
        )

    entries.sort(key=lambda e: e.timestamp)
    return entries


def extract_snapshot_evidence_ids(
    probes: dict[str, Any],
    snapshots: dict[str, dict[str, dict[str, Any]]],
) -> set[str]:
    """Collect every valid evidence_id present across probes and snapshots."""
    ids: set[str] = {"topo:lab"}

    for group in ("ping", "traceroute"):
        for item in probes.get(group, {}).values():
            if "evidence_id" in item:
                ids.add(item["evidence_id"])

    for dev_data in snapshots.get("interfaces", {}).values():
        for iface in dev_data.get("interfaces", []):
            ids.add(iface["evidence_id"])

    for dev_data in snapshots.get("ospf_neighbors", {}).values():
        ids.add(dev_data["summary_evidence_id"])
        for nbr in dev_data.get("neighbors", []):
            ids.add(nbr["evidence_id"])

    for dev_data in snapshots.get("ospf_interface", {}).values():
        for iface in dev_data.get("interfaces", []):
            ids.add(iface["evidence_id"])

    for dev_data in snapshots.get("bgp_summary", {}).values():
        ids.add(dev_data["summary_evidence_id"])
        for peer in dev_data.get("peers", []):
            ids.add(peer["evidence_id"])

    for dev_data in snapshots.get("routes", {}).values():
        for rt in dev_data.get("routes", []):
            ids.add(rt["evidence_id"])

    for dev_data in snapshots.get("acl", {}).values():
        for ch in dev_data.get("chains", {}).values():
            ids.add(ch["evidence_id"])
            for rule in ch.get("rules", []):
                ids.add(rule["evidence_id"])

    return ids
