"""Symptom-only alert generator (strictly no root-cause node or fault-type leakage)."""

from __future__ import annotations

from typing import Any

from datagen.injectors.base import ScenarioSpec
from datagen.lab_exec import EXPECTED_HOP_IPS, HOST_IPS

NO_FAULT_TEMPLATES: list[tuple[str, list[str]]] = [
    # Dev templates (0..3)
    (
        "Monitoring system raised a transient reachability warning between h1 (10.1.2.10) and h2 (10.1.4.10). Please verify whether an active network fault exists.",
        ["Transient probe jitter alert reported on path h1 -> h2; requires active verification"],
    ),
    (
        "Automated synthetic monitor flagged a brief latency spike toward external host h4 (203.0.113.10) from h1 (10.1.2.10). Please investigate.",
        ["Transient external latency warning reported for destination 203.0.113.10"],
    ),
    (
        "Operations ticket opened: intermittent slowness reported between h2 (10.1.4.10) and h3 (10.1.5.10). Confirm current network health.",
        ["User ticket: brief slowness between 10.1.4.0/24 and 10.1.5.0/24"],
    ),
    (
        "SNMP threshold alert triggered for routing control-plane activity across AS 65001. Verify whether any routing or connectivity issue is present.",
        ["Control-plane activity threshold warning reported; no confirmed outage yet"],
    ),
    # Test templates (4..12 — strictly disjoint from dev)
    (
        "Synthetic check reported a single missed ping sample from h3 (10.1.5.10) to h1 (10.1.2.10). Please check if a persistent fault exists.",
        ["Single-sample probe timeout alert between h3 and h1; verify current status"],
    ),
    (
        "NOC dashboard showed a brief OSPF SPF recalculation counter increment in AS 65001. Verify routing convergence and host reachability.",
        ["OSPF SPF recalculation counter ticked upward; confirm no adjacency loss"],
    ),
    (
        "External gateway monitor logged a short RTT fluctuation from h2 (10.1.4.10) to h4 (203.0.113.10). Check BGP and forwarding paths.",
        ["Brief RTT fluctuation alert on h2 -> h4 external probe"],
    ),
    (
        "Helpdesk received a report of temporary web timeout from subnet 10.1.2.0/24 toward 10.1.5.0/24. Investigate whether traffic is currently impacted.",
        ["User report: temporary timeout from h1 (10.1.2.10) toward h3 (10.1.5.10)"],
    ),
    (
        "Automated link-flap watchdog emitted an informational alert on the 10.0.123.0/24 broadcast segment. Confirm all links and adjacencies are healthy.",
        ["Watchdog informational notice on 10.0.123.0/24; verify interface and OSPF state"],
    ),
    (
        "Border monitoring flagged a momentary BGP keepalive delay on the AS 65001 <-> AS 65100 peering link. Verify eBGP session health.",
        ["Momentary eBGP keepalive jitter warning between AS 65001 and AS 65100"],
    ),
    (
        "Scheduled post-maintenance health verification requested across all subnets (10.1.2.0/24, 10.1.4.0/24, 10.1.5.0/24, 203.0.113.0/24).",
        ["Post-maintenance check: verify end-to-end connectivity and expected shortest paths"],
    ),
    (
        "NetFlow anomaly detector flagged a brief drop in flow volume from h3 (10.1.5.10) to h4 (203.0.113.10). Confirm whether a forwarding fault exists.",
        ["Flow-volume dip alert for traffic from 10.1.5.0/24 to 203.0.113.0/24"],
    ),
    (
        "Core path monitor warned of a possible transient route change between h2 (10.1.4.10) and h1 (10.1.2.10). Validate active forwarding path.",
        ["Transient path-change warning on h2 -> h1; verify current traceroute hops"],
    ),
]


def generate_alert(
    incident_id: str,
    spec: ScenarioSpec,
    probes: dict[str, Any],
    window_start: str,
    window_end: str,
    alert_timestamp: str,
) -> dict[str, Any]:
    """Generate symptom-only alert.json from probe observations without leaking root cause."""
    ping_map = probes.get("ping", {})
    trace_map = probes.get("traceroute", {})

    failed_pairs: list[tuple[str, str, float]] = []
    detour_pairs: list[tuple[str, str, int, int]] = []

    for key, pdata in sorted(ping_map.items()):
        loss = float(pdata.get("loss_pct", 0.0))
        if loss > 0.0:
            failed_pairs.append((pdata["src"], pdata["dst"], loss))

    for (src, dst), expected_hops in EXPECTED_HOP_IPS.items():
        key = f"{src}->{dst}"
        tdata = trace_map.get(key)
        if not tdata or not tdata.get("reached"):
            continue
        actual_hops = tdata.get("hops", [])
        if len(actual_hops) > len(expected_hops):
            detour_pairs.append((src, dst, len(actual_hops), len(expected_hops)))

    # Case 1: Connectivity loss observed in probes
    if failed_pairs:
        internal_fails = [(s, d, l) for s, d, l in failed_pairs if s != "h4" and d != "h4"]
        external_fails = [(s, d, l) for s, d, l in failed_pairs if s == "h4" or d == "h4"]

        if external_fails and not internal_fails:
            affected = sorted({s for s, d, _ in external_fails if s != "h4"} | {d for s, d, _ in external_fails if d != "h4"})
            obs = [
                f"ICMP ping from {s} ({HOST_IPS[s]}) to {d} ({HOST_IPS[d]}): {l:.0f}% packet loss"
                for s, d, l in external_fails[:4]
            ]
            return {
                "incident_id": incident_id,
                "timestamp": alert_timestamp,
                "window_start": window_start,
                "window_end": window_end,
                "severity": "critical",
                "symptom_type": "external_unreachable",
                "affected_hosts": affected or ["h4"],
                "summary": (
                    f"Internal hosts ({', '.join(affected)}) lost connectivity to external host h4 ({HOST_IPS['h4']}), "
                    "while internal reachability between h1, h2, and h3 remains intact."
                ),
                "observations": obs,
            }

        affected = sorted({s for s, _, _ in failed_pairs} | {d for _, d, _ in failed_pairs})
        obs = [
            f"ICMP ping from {s} ({HOST_IPS[s]}) to {d} ({HOST_IPS[d]}): {l:.0f}% packet loss"
            for s, d, l in failed_pairs[:5]
        ]
        # Describe primary isolated host(s) cleanly
        src_counts: dict[str, int] = {}
        for s, _, _ in failed_pairs:
            src_counts[s] = src_counts.get(s, 0) + 1
        worst_host = max(src_counts, key=lambda h: src_counts[h])
        dst_list = sorted({d for s, d, _ in failed_pairs if s == worst_host})
        return {
            "incident_id": incident_id,
            "timestamp": alert_timestamp,
            "window_start": window_start,
            "window_end": window_end,
            "severity": "critical",
            "symptom_type": "connectivity_loss",
            "affected_hosts": affected,
            "summary": (
                f"Connectivity loss detected: host {worst_host} ({HOST_IPS[worst_host]}) "
                f"cannot reach {', '.join(f'{d} ({HOST_IPS[d]})' for d in dst_list)}."
            ),
            "observations": obs,
        }

    # Case 2: All pings pass, but path detour / suboptimal routing detected in traceroute
    if detour_pairs:
        affected = sorted({s for s, _, _, _ in detour_pairs} | {d for _, d, _, _ in detour_pairs})
        obs = [
            f"Traceroute from {s} ({HOST_IPS[s]}) to {d} ({HOST_IPS[d]}) took {act} hops (baseline expected {exp} hops)"
            for s, d, act, exp in detour_pairs[:4]
        ]
        return {
            "incident_id": incident_id,
            "timestamp": alert_timestamp,
            "window_start": window_start,
            "window_end": window_end,
            "severity": "warning",
            "symptom_type": "suboptimal_routing",
            "affected_hosts": affected,
            "summary": (
                f"Suboptimal path / routing detour detected between hosts ({', '.join(affected)}). "
                "Ping connectivity succeeds, but traffic is traversing an unexpected extra hop."
            ),
            "observations": obs,
        }

    # Case 3: Fault on redundant link (e.g., triangle link down/MTU/timer) or r3-only isolation
    # where host-to-host pings converged over backup path or r3 has no attached host
    if spec.fault_type != "no_fault":
        if spec.region == "sw1_segment":
            summary = (
                "Routing health monitor detected an OSPF adjacency drop on the 10.0.123.0/24 segment "
                "and loss of reachability to router loopback 10.255.0.3."
            )
            obs = [
                "OSPF peer count decreased on broadcast segment 10.0.123.0/24",
                "Loopback monitoring probe to 10.255.0.3 reported unreachable",
            ]
        else:
            summary = (
                "Routing health monitor detected loss of redundancy / OSPF adjacency degradation "
                "inside AS 65001 (core triangle region). Host pings still succeed via backup path."
            )
            obs = [
                "OSPF adjacency state anomaly detected in AS 65001 core",
                "Redundancy degraded: verify interface state, OSPF parameters, and routing tables",
            ]
        return {
            "incident_id": incident_id,
            "timestamp": alert_timestamp,
            "window_start": window_start,
            "window_end": window_end,
            "severity": "warning",
            "symptom_type": "degraded_or_alarm",
            "affected_hosts": [],
            "summary": summary,
            "observations": obs,
        }

    # Case 4: no_fault (neutral monitoring check — does not reveal no_fault)
    tmpl_idx = int(spec.params.get("alarm_template", 0)) % len(NO_FAULT_TEMPLATES)
    summary, obs = NO_FAULT_TEMPLATES[tmpl_idx]
    return {
        "incident_id": incident_id,
        "timestamp": alert_timestamp,
        "window_start": window_start,
        "window_end": window_end,
        "severity": "warning",
        "symptom_type": "degraded_or_alarm",
        "affected_hosts": [],
        "summary": summary,
        "observations": obs,
    }
