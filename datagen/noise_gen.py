"""Deterministic background log noise generator for N0 (~50), N1 (~500), N2 (~5000) levels."""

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

# Strictly benign background telemetry/daemon messages (never mimic root-cause fault keywords)
ROUTER_NOISE_TEMPLATES: list[tuple[str, str, str, str]] = [
    ("frr", "ospfd", "info", "SPF calculation completed in {ms}ms for area 0.0.0.0 (no topology change)"),
    ("frr", "ospfd", "debug", "Periodic LSA refresh check completed on area 0.0.0.0 (seq=0x8000{hex4})"),
    ("frr", "ospfd", "info", "LSDB checksum verified: total LSAs={lsa_cnt}, area 0.0.0.0 stable"),
    ("frr", "zebra", "info", "RIB synchronization cycle completed: {rt_cnt} IPv4 routes in sync"),
    ("frr", "zebra", "debug", "Netlink socket stats poll completed (rx_buf={buf}KB, drops=0)"),
    ("syslog", "systemd", "info", "Started periodic telemetry health probe (status=ok, duration={ms}ms)"),
    ("syslog", "kernel", "info", "eth{ifn}: rx_bytes={bytes_val} tx_bytes={bytes_val2} crc_err=0"),
    ("syslog", "systemd", "info", "chronyd: System clock synchronized within 0.{ms}ms offset"),
    ("syslog", "kernel", "debug", "neigh: ARP cache gc completed, {arp_cnt} reachable entries retained"),
    ("syslog", "systemd", "info", "snmpd: Counter poll completed for IF-MIB (ifCount={if_cnt})"),
]

BGP_NOISE_TEMPLATES: list[tuple[str, str, str, str]] = [
    ("frr", "bgpd", "debug", "Keepalive timer tick processed for IPv4 unicast table (version={ver})"),
    ("frr", "bgpd", "info", "BGP bestpath scan completed: {pfx_cnt} prefixes evaluated, 0 changes"),
]

SW1_NOISE_TEMPLATES: list[tuple[str, str, str, str]] = [
    ("syslog", "kernel", "info", "br0: FDB ageing sweep completed ({mac_cnt} dynamic entries active)"),
    ("syslog", "kernel", "debug", "br0: port stats poll ok (eth1/eth2/eth3 rx_err=0 tx_err=0)"),
    ("syslog", "systemd", "info", "lldpd: periodic neighbor refresh cycle completed on br0"),
]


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
) -> dict[str, Any]:
    dev = rng.choice(NOISE_DEVICES)
    if dev == "sw1":
        src, daemon, sev, tmpl = rng.choice(SW1_NOISE_TEMPLATES)
    elif dev in ("r1", "isp") and rng.random() < 0.25:
        src, daemon, sev, tmpl = rng.choice(BGP_NOISE_TEMPLATES)
    else:
        src, daemon, sev, tmpl = rng.choice(ROUTER_NOISE_TEMPLATES)

    offset = rng.uniform(0.0, max(span_sec, 10.0))
    ts = _format_iso(start_dt + timedelta(seconds=offset))
    msg = tmpl.format(
        ms=rng.randint(1, 18),
        hex4=f"{rng.randint(0, 65535):04x}",
        lsa_cnt=rng.randint(6, 14),
        rt_cnt=rng.randint(8, 16),
        buf=rng.randint(64, 256),
        ifn=rng.randint(1, 3),
        bytes_val=rng.randint(12000, 980000),
        bytes_val2=rng.randint(12000, 980000),
        arp_cnt=rng.randint(2, 8),
        if_cnt=rng.randint(3, 5),
        ver=rng.randint(1, 40),
        pfx_cnt=rng.randint(2, 8),
        mac_cnt=rng.randint(3, 9),
    )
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
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[str]]]:
    """Build N0, N1, N2 JSONL log lists with consistent, non-leaking evidence_ids.

    Real log entries receive deterministic 6-digit random IDs from the same pool as noise entries,
    ensuring:
    1. Every real log keeps the EXACT SAME evidence_id across N0, N1, and N2.
    2. Noise entries cannot be distinguished from real logs by ID format or sequence number.
    """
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

    # Generate cumulative noise pool up to max(N2) so N0 ⊂ N1 ⊂ N2
    max_target = max(NOISE_TARGETS.values())
    needed_max_noise = max(0, max_target - len(real_records))
    noise_pool: list[dict[str, Any]] = []
    for _ in range(needed_max_noise):
        rec = _make_noise_entry(rng, start_dt, span_sec)
        rec["evidence_id"] = alloc_id(rec["device"])
        noise_pool.append(rec)

    levels: dict[str, list[dict[str, Any]]] = {}
    for level_name, target_total in NOISE_TARGETS.items():
        n_noise = max(0, target_total - len(real_records))
        combined = list(real_records) + noise_pool[:n_noise]
        combined.sort(key=lambda r: (r["timestamp"], r["evidence_id"]))
        levels[level_name] = combined

    return levels, real_log_ids_by_device
