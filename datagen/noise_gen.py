"""Fixed-size nested logs. Background events use topology and private RNGs only."""

from __future__ import annotations

import hashlib
import random
import re
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any

from datagen.collector import RawLogEntry

NOISE_GENERATOR_VERSION = 4

LEGACY_TARGETS = {"N0": 50, "N1": 500, "N2": 5000}
NOISE_TARGETS: dict[str, int] = {
    "N0": 200,
    "N1": 500,
    "N2": 5000,
}

NOISE_DEVICES = ("r1", "r2", "r3", "r4", "r5", "isp", "sw1")
OSPF_NOISE_DEVICES = ("r1", "r2", "r3", "r4", "r5")
BGP_NOISE_DEVICES = ("r1", "isp")

# (local device, interface, local address, neighbor router ID, neighbor address)
OSPF_LINKS = [
    (f"r{i}", "eth1", f"10.0.123.{i}", f"10.255.0.{j}", f"10.0.123.{j}")
    for i in (1, 2, 3)
    for j in (1, 2, 3)
    if i != j
]
for a, b, left, right in [(1, 4, "eth2", "eth1"), (1, 5, "eth3", "eth1"), (4, 5, "eth2", "eth2")]:
    subnet = f"10.0.{a}{b}"
    OSPF_LINKS.extend(
        [
            (f"r{a}", left, f"{subnet}.1", f"10.255.0.{b}", f"{subnet}.2"),
            (f"r{b}", right, f"{subnet}.2", f"10.255.0.{a}", f"{subnet}.1"),
        ]
    )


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
    (
        "notice",
        "{idx}: {iface}@if{iflink}: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 "
        "qdisc noqueue state UP",
    ),
    (
        "notice",
        "{idx}: {iface}@if{iflink}: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 master br0 state UP",
    ),
]

# Self-recovered events sampled on every device without consulting fault labels.
OSPF_RED_HERRING_TEMPLATES: list[tuple[str, str]] = [
    (
        "notice",
        "AdjChg: Nbr {peer_ip} on {iface}: brief hello delay ({ms}ms), adjacency remains Full",
    ),
    (
        "warning",
        "ospf_read: transient checksum/retransmit spike on {iface} from "
        "{peer_ip}, recovered automatically",
    ),
    (
        "notice",
        "nsm_change_state: transient 2-Way check on {iface} ({peer_ip}), "
        "re-verified Full immediately",
    ),
]

BGP_RED_HERRING_TEMPLATES: list[tuple[str, str]] = [
    (
        "warning",
        "%BGP-KEEPALIVE-DELAY: peer {bgp_peer} keepalive jitter ({jitter}s), "
        "session remains Established",
    ),
    ("notice", "bgp_fsm: transient TCP window stall toward {bgp_peer} cleared, state Established"),
]

IP_MONITOR_RED_HERRING_TEMPLATES: list[tuple[str, str]] = [
    (
        "warning",
        "{idx}: {iface}@if{iflink}: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 "
        "state UP (transient carrier check ok)",
    ),
]


def _frr_message(template: str, values: dict[str, Any]) -> str:
    # FRR identifies a logging site, not an individual invocation.
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    tag = "".join(alphabet[b % 32] for b in hashlib.sha256(template.encode()).digest()[:10])
    return f"[{tag[:5]}-{tag[5:]}] {template.format(**values)}"


def _normalize_message(source: str, message: str) -> str:
    message = " ".join(message.split())
    if source == "ip_monitor":
        # The namespace, veth index and Containerlab alias are deployment artifacts.
        if message.startswith("altname "):
            return "link attributes updated"
        message = re.sub(r"^\d+: ", "", message)
        message = re.sub(r"@if\d+", "", message)
        message = message.replace(" qdisc noqueue", "").removesuffix(" group default")
    return message


def _parse_iso(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Log timestamps must include a timezone")
    return dt.astimezone(timezone.utc)


def _format_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _make_noise_entry(
    rng: random.Random,
    start_dt: datetime,
    span_sec: float,
) -> dict[str, Any]:
    dev = rng.choice(NOISE_DEVICES)
    iface = rng.choice(ROUTER_IFACES[dev])
    peer_ip = ""
    if dev in OSPF_NOISE_DEVICES:
        _, iface, _, rid, peer_ip = rng.choice([link for link in OSPF_LINKS if link[0] == dev])
    bgp_peer = "172.16.0.2" if dev == "r1" else "172.16.0.1"
    offset = rng.uniform(0.0, span_sec)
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

    use_red_herring = rng.random() < 0.08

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
        msg = _frr_message(tmpl, fmt_kwargs)
    elif dev in OSPF_NOISE_DEVICES and rng.random() < 0.65:
        src, daemon = "frr", "ospfd"
        if rng.random() < 0.04:
            # Normal database exchange also occurs during real convergence.
            sev = "info"
            msg = rng.choice(
                [
                    f"[QY7PX-A76VE] Packet[DD]: Neighbor {rid} Negotiation done (Slave).",
                    f"[S5PCG-77H23] Packet[DD]: Neighbor {rid} Negotiation done (Master).",
                    f"[HCD35-SD5XN] Packet[DD] [Slave]: Neighbor {rid} packet duplicated.",
                ]
            )
        else:
            pool = OSPF_RED_HERRING_TEMPLATES if use_red_herring else OSPF_ROUTINE_TEMPLATES
            sev, tmpl = rng.choice(pool)
            msg = _frr_message(tmpl, fmt_kwargs)
    else:
        src, daemon = "frr", "zebra"
        sev, tmpl = rng.choice(ZEBRA_ROUTINE_TEMPLATES)
        msg = _frr_message(tmpl, fmt_kwargs)

    if src == "ip_monitor" and not use_red_herring and rng.random() < 0.1:
        msg = "link attributes updated"
    return {
        "timestamp": ts,
        "device": dev,
        "source": src,
        "daemon": daemon,
        "severity": sev,
        "message": _normalize_message(src, msg),
    }


def _recovered_pair(rng: random.Random, start: datetime, span: float) -> list[RawLogEntry]:
    """A brief interruption and its recovery. Keep both lines at every included level."""
    delay = min(rng.uniform(1, 12), span / 2)
    when = start + timedelta(seconds=rng.uniform(0, span - delay))
    kind = rng.choice(("ospfd", "bgpd", "kernel"))
    if kind == "ospfd":
        dev, iface, local, rid, peer = rng.choice(OSPF_LINKS)
        prefix = f"[Y05P2-YJVXY] AdjChg: Nbr {rid}, NbrIP {peer} (default) on {iface}:{local}: "
        down = prefix + "Full -> Deleted (KillNbr)"
        up = prefix + "Loading -> Full (LoadingDone)"
        severity = recovered = "notice"
    elif kind == "bgpd":
        dev = rng.choice(BGP_NOISE_DEVICES)
        peer = "172.16.0.2(isp)" if dev == "r1" else "172.16.0.1(r1)"
        prefix = f"[PXVXG-TFNNT] %ADJCHANGE: neighbor {peer} in vrf default "
        down, up = prefix + "Down Waiting for peer OPEN", prefix + "Up"
        severity = recovered = "info"
    else:
        dev = rng.choice(NOISE_DEVICES)
        iface = rng.choice(ROUTER_IFACES[dev])
        bridge = " master br0" if dev == "sw1" else ""
        down = f"{iface}: <BROADCAST,MULTICAST> mtu 1500{bridge} state DOWN"
        up = f"{iface}: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500{bridge} state UP"
        severity, recovered = "warning", "notice"
    source = "ip_monitor" if kind == "kernel" else "frr"
    return [
        RawLogEntry(_format_iso(when), dev, source, kind, severity, down),
        RawLogEntry(_format_iso(when + timedelta(seconds=delay)), dev, source, kind, recovered, up),
    ]


def build_noise_levels(
    raw_logs: list[RawLogEntry],
    window_start: str,
    window_end: str,
    seed: int,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[str]]]:
    """Never drop captured evidence or disclose overflow via the public row count."""
    start, end = _parse_iso(window_start), _parse_iso(window_end)
    span = (end - start).total_seconds()
    if span <= 0:
        raise ValueError("Empty or reversed log window")
    if len(raw_logs) > NOISE_TARGETS["N0"]:
        raise ValueError(f"{len(raw_logs)} captured logs exceed fixed N0 capacity")

    # Keep message sampling independent of evidence ID allocation and capture volume.
    rng = random.Random(seed)
    pairs = random.Random(f"episodes:{seed}")
    ids = random.Random(f"ids:{seed}").sample(range(100000, 1000000), NOISE_TARGETS["N2"])
    records: list[dict[str, Any]] = []
    captured: dict[str, list[str]] = {}

    def add(record: dict[str, Any]) -> str:
        eid = f"log:{record['device']}:{ids[len(records)]}"
        record["evidence_id"] = eid
        records.append(record)
        return eid

    def add_event(event: RawLogEntry) -> str:
        ts = _parse_iso(event.timestamp)
        if not start <= ts <= end:
            raise ValueError(f"Log outside incident window on {event.device}")
        record = asdict(event)
        record["timestamp"] = _format_iso(ts)
        record["message"] = _normalize_message(event.source, event.message)
        return add(record)

    for event in raw_logs:
        captured.setdefault(event.device, []).append(add_event(event))

    levels = {}
    for level, target in NOISE_TARGETS.items():
        count = min((target - len(records)) // 2, pairs.randint(0, 2 if level != "N2" else 6))
        for _ in range(count):
            for event in _recovered_pair(pairs, start, span):
                add_event(event)
        while len(records) < target:
            add(_make_noise_entry(rng, start, span))
        levels[level] = sorted(records, key=lambda r: (r["timestamp"], r["evidence_id"]))
    return levels, captured
