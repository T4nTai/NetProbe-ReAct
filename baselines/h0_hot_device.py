"""H0 — Hot Device baseline.

Blames the device with the most anomalous log lines, the way an operator scanning a log
dashboard would. It is deliberately naive and is expected to fail on:

* remote faults (``link_down_remote``): the neighbours r1/r3 log as much as or more than sw1;
* silent faults (``ospf_cost_misconfig``, ``acl_block_traffic``): no anomalous logs at all.

Procedure (8 tool calls, within the shared 15-call budget):

1. For each logging device (r1..r5, isp, sw1): ``search_logs(device, query=ANOMALY_REGEX)`` and
   read ``total_matched``.
2. No anomalous line anywhere -> ``no_fault``.
3. Otherwise rank devices by count (top-3 = candidates), fetch the top device's anomalous lines
   and map them to a fault type with fixed keyword rules (``FAULT_RULES``).

The keyword rules were written from real fault logs of the **dev** split only.
"""

from __future__ import annotations

import re
from typing import Any

from baselines.base import DiagnosisSystem, IncidentContext, SystemOutput
from tools.schemas import Diagnosis

LOG_DEVICES: tuple[str, ...] = ("r1", "r2", "r3", "r4", "r5", "isp", "sw1")

# Lines that look like trouble: adjacency/session loss, link down, protocol errors.
ANOMALY_REGEX = (
    r"deleted|\bdown\b|mismatch|notification|unknown neighbor|failed|hold timer|"
    r"not connected|not up|error|no-carrier"
)

# Ordered (first match wins) keyword rules: regex on the top device's anomalous lines -> type.
FAULT_RULES: tuple[tuple[str, str], ...] = (
    (
        r"bad peer as|open message error|administrative shutdown|admin\. shutdown|"
        r"configuration change",
        "bgp_neighbor_misconfig",
    ),
    (r"hold timer expired|socket not connected|can't get remote address", "bgp_tcp_blocked"),
    (r"deadinterval mismatch|hellointerval mismatch|hello.*mismatch", "ospf_timer_mismatch"),
    (r"unknown neighbor|exstart|\bmtu mismatch", "ospf_mtu_mismatch"),
)
LINK_DOWN_REGEX = r"state down|no-carrier"
MAX_EVIDENCE = 5


def classify_fault(device: str, entries: list[dict[str, Any]]) -> str:
    """Map the top device's anomalous log lines to a fault type with fixed rules."""
    text = "\n".join(e.get("message", "") for e in entries).lower()
    for pattern, fault_type in FAULT_RULES:
        if re.search(pattern, text):
            return fault_type
    kernel_down = any(
        e.get("daemon") == "kernel" and re.search(LINK_DOWN_REGEX, e.get("message", "").lower())
        for e in entries
    )
    if kernel_down:
        return "link_down_remote" if device == "sw1" else "link_down_local"
    if any(e.get("daemon") == "bgpd" for e in entries):
        return "bgp_neighbor_misconfig"
    return "link_down_local"


class HotDeviceBaseline(DiagnosisSystem):
    name = "H0"

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        session = ctx.session
        counts: dict[str, int] = {}
        for device in LOG_DEVICES:
            result = session.call("search_logs", device=device, query=ANOMALY_REGEX, limit=1)
            counts[device] = int(result.get("total_matched", 0)) if "error" not in result else 0

        ranked = sorted(
            ((d, c) for d, c in counts.items() if c > 0),
            key=lambda dc: (-dc[1], LOG_DEVICES.index(dc[0])),
        )
        if not ranked:
            return SystemOutput(
                Diagnosis(
                    status="no_fault",
                    fault_type="no_fault",
                    recommended_actions=[
                        {
                            "action": "No action required; keep monitoring the alert.",
                            "target_node": "none",
                            "risk_level": "low",
                        }
                    ],
                )
            )

        top_device = ranked[0][0]
        top_logs = session.call("search_logs", device=top_device, query=ANOMALY_REGEX, limit=50)
        entries = top_logs.get("entries", []) if "error" not in top_logs else []
        fault_type = classify_fault(top_device, entries)

        total = sum(c for _, c in ranked)
        candidates = [
            {
                "node": device,
                "confidence": round(count / total, 3),
                "reason": f"{count} anomalous log line(s) on {device}",
            }
            for device, count in ranked[:3]
        ]
        evidence = [
            {"evidence_id": e["evidence_id"], "summary": e.get("message", "")[:160]}
            for e in entries[:MAX_EVIDENCE]
        ]
        return SystemOutput(
            Diagnosis(
                status="diagnosed",
                fault_type=fault_type,
                candidates=candidates,
                evidence=evidence,
                recommended_actions=[
                    {
                        "action": (
                            f"Inspect {top_device} for {fault_type} and restore its baseline "
                            "configuration after change approval."
                        ),
                        "target_node": top_device,
                        "risk_level": "low",
                        "requires_approval": True,
                    }
                ],
            )
        )
