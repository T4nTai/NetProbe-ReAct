"""Deterministic, regex-resistant background log noise generator for N0/N1/N2 levels.

Design requirements (v2):
- Uses ONLY the exact same `source` values (`frr`, `ip_monitor`) and `daemon` values
  (`ospfd`, `bgpd`, `zebra`, `kernel`) as real captured logs (no `syslog` / `systemd`).
- Every `frr` noise entry carries a realistic FRR 10 xref tag `[XXXXX-XXXXX]` so noise
  cannot be trivially stripped by regex.
- Includes ~8% benign "self-recovered / red herring" events on non-root-cause devices so
  naive keyword/hot-device heuristics cannot shortcut root-cause verification.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any

from datagen.collector import RawLogEntry

NOISE_TARGETS: dict[str, int] = {
    "N0": 50,
    "N1": 500,
    "N2": 5000,
}

NOISE_DEVICES = ("r1", "r2", "r3", "r4", "r5", "isp", "sw1")
OSPF_NOISE_DEVICES = ("r1", "r2", "r3", "r4", "r5")
BGP_NOISE_DEVICES = ("r1", "isp")

# FRR xref ID alphabet (base32 excluding I, O, U)
FRR_XREF_ALPHABET = "0123456789ABCDEFGHJKLMNPQRSTVWXYZ"

ROUTER_NEIGHBOR_IPS: dict[str, list[str]] = {
    "r1": ["10.0.123.2", "10.0.123.3", "10.0.14.2", "10.0.15.2"],
    "r2": ["10.0.123.1", "10.0.123.3"],
    "r3": ["10.0.123.1", "10.0.123.2"],
    "r4": ["10.0.14.1", "10.0.45.2"],
    "r5": ["10.0.15.1", "10.0.45.1"],
    "isp": ["172.16.0.1"],
}

ROUTER_IFACES: dict[str, list[str]] = {
    "r1": ["eth1", "eth2", "eth3", "eth4"],
    "r2": ["eth1", "eth2"],
    "r3": ["eth1"],
    "r4": ["eth1", "eth2", "eth3"],
    "r5": ["eth1", "eth2", "eth3"],
    "isp": ["eth1", "eth2"],
    "sw1": ["eth1", "eth2", "eth3"],
}

# Routine FRR daemon logs (all formatted with FRR 10 [XXXXX-XXXXX] prefix)
OSPF_ROUTINE_TEMPLATES: list[tuple[str, str]] = [
    ("info", "SPF calculation completed in {ms}ms for area 0.0.0.0 (no topology change)"),
    ("debug", "Periodic LSA refresh check completed on area 0.0.0.0 (seq=0x8000{hex4})"),
    ("info", "LSDB checksum verified: total LSAs={lsa_cnt}, area 0.0.0.0 stable"),
    ("debug", "Hello packet processed on {iface} from {peer_ip}, area 0.0.0.0 timers matched"),
    ("info", "ospf_lsa_refresh_walker: refreshed {lsa_cnt} self-originated LSAs"),
]

ZEBRA_ROUTINE_TEMPLATES: list[tuple[str, str]] = [
    ("info", "RIB synchronization cycle completed: {rt_cnt} IPv4 routes in sync"),
    ("debug", "Netlink socket stats poll completed (rx_buf={buf}KB, drops=0)"),
    ("info", "zebra_dplane: dataplane context queue healthy (pending=0, processed={pkts})"),
    ("debug", "interface {iface} link-params verified: mtu 1500, flags UP,LOWER_UP"),
]

BGP_ROUTINE_TEMPLATES: list[tuple[str, str]] = [
    ("debug", "Keepalive timer tick processed for IPv4 unicast table (version={ver})"),
    ("info", "BGP bestpath scan completed: {pfx_cnt} prefixes evaluated, 0 changes"),
    ("debug", "bgp_keepalive_send: sent KEEPALIVE to peer {bgp_peer} (holdtime=15s)"),
]

IP_MONITOR_ROUTINE_TEMPLATES: list[tuple[str, str]] = [
    ("notice", "{idx}: {iface}@if{iflink}: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc noqueue state UP"),
    ("notice", "{idx}: {iface}@if{iflink}: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 master br0 state UP"),
]

# Self-recovered "red herring" logs (used ONLY on non-root-cause devices so naive regex/H0 fails)
OSPF_RED_HERRING_TEMPLATES: list[tuple[str, str]] = [
    ("notice", "AdjChg: Nbr {peer_ip} on {iface}: brief hello delay ({ms}ms), adjacency remains Full"),
    ("warning", "ospf_read: transient checksum/retransmit spike on {iface} from {peer_ip}, recovered automatically"),
    ("notice", "nsm_change_state: transient 2-Way check on {iface} ({peer_ip}), re-verified Full immediately"),
]

BGP_RED_HERRING_TEMPLATES: list[tuple[str, str]] = [
    ("warning", "%BGP-KEEPALIVE-DELAY: peer {bgp_peer} keepalive jitter ({jitter}s), session remains Established"),
    ("notice", "bgp_fsm: transient TCP window stall toward {bgp_peer} cleared, state Established"),
]

IP_MONITOR_RED_HERRING_TEMPLATES: list[tuple[str, str]] = [
    ("warning", "{idx}: {iface}@if{iflink}: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 state UP (transient carrier check ok)"),
]


def _make_frr_tag(rng: random.Random) -> str:
    p1 = "".join(rng.choices(FRR_XREF_ALPHABET, k=5))
    p2 = "".join(rng.choices(FRR_XREF_ALPHABET, k=5))
    return f"[{p1}-{p2}]"


def _parse_iso(ts: str) -> datetime:
    cleaned = ts.rstrip("Z")
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _format_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _make_noise_entry(
    rng: random.Random,
    start_dt: datetime,
    span_sec: float,
    root_cause_node: str,
) -> dict[str, Any]:
    dev = rng.choice(NOISE_DEVICES)
    iface = rng.choice(ROUTER_IFACES[dev])
    peer_ip = rng.choice(ROUTER_NEIGHBOR_IPS.get(dev, ["10.0.123.1"]))
    bgp_peer = "172.16.0.2" if dev == "r1" else "172.16.0.1"
    offset = rng.uniform(0.0, max(span_sec, 10.0))
    ts = _format_iso(start_dt + timedelta(seconds=offset))

    fmt_kwargs = {
        "ms": rng.randint(2, 48),
        "hex4": f"{rng.randint(0, 65535):04x}",
        "lsa_cnt": rng.randint(6, 14),
        "rt_cnt": rng.randint(8, 16),
        "buf": rng.randint(64, 256),
        "pkts": rng.randint(120, 9500),
        "ver": rng.randint(1, 40),
        "pfx_cnt": rng.randint(2, 8),
        "iface": iface,
        "peer_ip": peer_ip,
        "bgp_peer": bgp_peer,
        "idx": rng.randint(2, 6),
        "iflink": rng.randint(10, 40),
        "jitter": f"{rng.uniform(1.5, 3.8):.1f}",
    }

    # ~8% self-recovered red-herring entries ONLY on non-root-cause devices
    use_red_herring = (dev != root_cause_node) and (rng.random() < 0.08)

    if dev == "sw1":
        src, daemon = "ip_monitor", "kernel"
        if use_red_herring:
            sev, tmpl = rng.choice(IP_MONITOR_RED_HERRING_TEMPLATES)
        else:
            sev, tmpl = IP_MONITOR_ROUTINE_TEMPLATES[1]
        msg = tmpl.format(**fmt_kwargs)
    elif rng.random() < 0.12:
        # Routine kernel/ip_monitor event on routers
        src, daemon = "ip_monitor", "kernel"
        if use_red_herring:
            sev, tmpl = rng.choice(IP_MONITOR_RED_HERRING_TEMPLATES)
        else:
            sev, tmpl = IP_MONITOR_ROUTINE_TEMPLATES[0]
        msg = tmpl.format(**fmt_kwargs)
    elif dev in BGP_NOISE_DEVICES and (dev == "isp" or rng.random() < 0.30):
        src, daemon = "frr", "bgpd"
        if use_red_herring:
            sev, tmpl = rng.choice(BGP_RED_HERRING_TEMPLATES)
        else:
            sev, tmpl = rng.choice(BGP_ROUTINE_TEMPLATES)
        msg = f"{_make_frr_tag(rng)} {tmpl.format(**fmt_kwargs)}"
    elif dev in OSPF_NOISE_DEVICES and rng.random() < 0.65:
        src, daemon = "frr", "ospfd"
        if use_red_herring:
            sev, tmpl = rng.choice(OSPF_RED_HERRING_TEMPLATES)
        else:
            sev, tmpl = rng.choice(OSPF_ROUTINE_TEMPLATES)
        msg = f"{_make_frr_tag(rng)} {tmpl.format(**fmt_kwargs)}"
    else:
        src, daemon = "frr", "zebra"
        sev, tmpl = rng.choice(ZEBRA_ROUTINE_TEMPLATES)
        msg = f"{_make_frr_tag(rng)} {tmpl.format(**fmt_kwargs)}"

    return {
        "timestamp": ts,
        "device": dev,
        "source": src,
        "daemon": daemon,
        "severity": sev,
        "message": msg,
    }


def build_noise_levels(
    raw_logs: list[RawLogEntry],
    window_start: str,
    window_end: str,
    seed: int,
    root_cause_node: str = "none",
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[str]]]:
    """Build N0, N1, N2 JSONL log lists with consistent, regex-resistant evidence_ids."""
    rng = random.Random(seed)
    start_dt = _parse_iso(window_start)
    end_dt = _parse_iso(window_end)
    span_sec = max((end_dt - start_dt).total_seconds(), 60.0)

    used_seq: dict[str, set[int]] = {d: set() for d in NOISE_DEVICES}

    def alloc_id(device: str) -> str:
        pool = used_seq.setdefault(device, set())
        while True:
            num = rng.randint(100000, 999999)
            if num not in pool:
                pool.add(num)
                return f"log:{device}:{num:06d}"

    real_records: list[dict[str, Any]] = []
    real_log_ids_by_device: dict[str, list[str]] = {}
    for entry in raw_logs:
        eid = alloc_id(entry.device)
        real_records.append(
            {
                "evidence_id": eid,
                "timestamp": entry.timestamp,
                "device": entry.device,
                "source": entry.source,
                "daemon": entry.daemon,
                "severity": entry.severity,
                "message": entry.message,
            }
        )
        real_log_ids_by_device.setdefault(entry.device, []).append(eid)

    max_target = max(NOISE_TARGETS.values())
    needed_max_noise = max(0, max_target - len(real_records))
    noise_pool: list[dict[str, Any]] = []
    for _ in range(needed_max_noise):
        rec = _make_noise_entry(rng, start_dt, span_sec, root_cause_node=root_cause_node)
        rec["evidence_id"] = alloc_id(rec["device"])
        noise_pool.append(rec)

    levels: dict[str, list[dict[str, Any]]] = {}
    for level_name, target_total in NOISE_TARGETS.items():
        n_noise = max(0, target_total - len(real_records))
        combined = list(real_records) + noise_pool[:n_noise]
        combined.sort(key=lambda r: (r["timestamp"], r["evidence_id"]))
        levels[level_name] = combined

    return levels, real_log_ids_by_device
