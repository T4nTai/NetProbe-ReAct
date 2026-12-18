"""Build symptom alerts from host measurements without access to the scenario or label."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from datagen.lab_exec import EXPECTED_HOP_IPS, HOST_IPS

ALERT_GENERATOR_VERSION = 2
ALERT_WINDOW = timedelta(minutes=3)


def observation_window(alert_timestamp: str) -> tuple[str, str]:
    """Use the same lookback for every incident, independent of convergence time."""
    end = datetime.fromisoformat(alert_timestamp.replace("Z", "+00:00"))
    start = (end - ALERT_WINDOW).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return start, alert_timestamp


def _verification_request() -> dict[str, Any]:
    """The same request covers healthy networks and faults invisible to host probes."""
    return {
        "severity": "warning",
        "symptom_type": "degraded_or_alarm",
        "affected_hosts": [],
        "summary": "Verify current network health, including reachability and routing redundancy.",
        "observations": [],
    }


def diagnostic_alert(alert: dict[str, Any]) -> dict[str, Any]:
    """Hide capture order, wait duration, routing IDs and label-specific legacy text."""
    fields = (
        "severity",
        "symptom_type",
        "affected_hosts",
        "summary",
        "observations",
    )
    result = {key: alert[key] for key in fields if key in alert}
    if result.get("symptom_type") == "degraded_or_alarm":
        result.update(_verification_request())
    return result


def generate_alert(
    incident_id: str,
    probes: dict[str, Any],
    alert_timestamp: str,
) -> dict[str, Any]:
    """Only measured packet loss or routing detours justify a specific symptom."""
    window_start, window_end = observation_window(alert_timestamp)
    header = {
        "incident_id": incident_id,
        "timestamp": alert_timestamp,
        "window_start": window_start,
        "window_end": window_end,
    }
    losses = sorted(
        (p["src"], p["dst"], float(p["loss_pct"]))
        for p in probes["ping"].values()
        if float(p["loss_pct"]) > 0
    )
    if losses:
        external = all("h4" in (s, d) for s, d, _ in losses)
        hosts = sorted({host for s, d, _ in losses for host in (s, d)})
        observations = [
            f"ICMP ping from {s} ({HOST_IPS[s]}) to {d} ({HOST_IPS[d]}): {loss:g}% packet loss"
            for s, d, loss in losses[:5]
        ]
        summary = (
            "Packet loss observed on paths to or from external host h4."
            if external
            else "Packet loss observed between monitored hosts."
        )
        return {
            **header,
            "severity": "critical",
            "symptom_type": "external_unreachable" if external else "connectivity_loss",
            "affected_hosts": hosts,
            "summary": summary,
            "observations": observations,
        }

    detours = []
    for (src, dst), expected in EXPECTED_HOP_IPS.items():
        trace = probes["traceroute"].get(f"{src}->{dst}")
        if trace and trace["reached"] and len(trace["hops"]) > len(expected):
            detours.append((src, dst, len(trace["hops"]), len(expected)))
    if detours:
        return {
            **header,
            "severity": "warning",
            "symptom_type": "suboptimal_routing",
            "affected_hosts": sorted({h for s, d, _, _ in detours for h in (s, d)}),
            "summary": "Traceroute observed longer paths than expected.",
            "observations": [
                f"Traceroute from {s} to {d} took {actual} hops (expected {expected})."
                for s, d, actual, expected in detours[:4]
            ],
        }

    return {**header, **_verification_request()}
