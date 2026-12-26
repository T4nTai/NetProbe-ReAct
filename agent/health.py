"""Evidence required for A2 to conclude no_fault within the current tool session."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from tools.schemas import Diagnosis

_ACL = re.compile(r"(?<![a-z])(?:acls?|firewalls?|iptables|packet[ -]filter)(?![a-z])", re.I)


@dataclass
class HealthChecks:
    clean_pings: set[str] = field(default_factory=set)
    acl_ids: set[str] = field(default_factory=set)
    conflicts: set[str] = field(default_factory=set)
    rejections: int = 0

    def observe(self, tool: str, payload: dict[str, Any], ids: set[str]) -> None:
        """Use only successful, public tool responses. Keep contradictory observations."""
        if "error" in payload:
            return
        if tool == "ping":
            src, dst = payload.get("src"), payload.get("dst")
            eid = f"probe:ping:{src}:{dst}"
            sent, received = payload.get("transmitted"), payload.get("received")
            loss = payload.get("loss_pct")
            if (
                src
                and dst
                and src != dst
                and eid in ids
                and payload.get("evidence_id") == eid
                and type(sent) is int
                and sent > 0
                and type(received) is int
                and received == sent
                and type(loss) in (int, float)
                and loss == 0
            ):
                self.clean_pings.add(eid)
            else:
                self.conflicts.add("ping loss or inconsistent packet counts")
        elif tool == "traceroute" and payload.get("reached") is False:
            self.conflicts.add("unreachable trace destination")
        elif tool == "get_acl":
            self.acl_ids.update(eid for eid in ids if eid.startswith("acl:"))
            for chain in payload.get("chains", {}).values():
                if chain.get("policy") in {"DROP", "REJECT"} or any(
                    rule.get("target") in {"DROP", "REJECT"} for rule in chain.get("rules", [])
                ):
                    self.conflicts.add("observed DROP/REJECT policy or rule")

    def problems(self, diagnosis: Diagnosis) -> list[str]:
        """Validate claims, without converting an uncertain result into a fault prediction."""
        if self.conflicts:
            return [
                "no_fault conflicts with "
                + ", ".join(sorted(self.conflicts))
                + ". Investigate or escalate."
            ]
        issues = []
        if not self.clean_pings:
            issues.append("Measure the relevant host path with ping before no_fault or escalate.")
        elif self.clean_pings.isdisjoint(diagnosis.cited_evidence_ids):
            issues.append("Cite a measured zero-loss ping in primary evidence for no_fault.")
        for item in diagnosis.ruled_out:
            if _ACL.search(f"{item.hypothesis} {item.reason}") and self.acl_ids.isdisjoint(
                item.evidence_ids
            ):
                issues.append("Cite get_acl evidence for ACL exclusions or omit the claim.")
                break
        return issues
