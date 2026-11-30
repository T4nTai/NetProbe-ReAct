"""Base classes for fault scenarios and injectors."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from datagen.lab_exec import LabExecutor

FAULT_TYPES = (
    "link_down_local",
    "link_down_remote",
    "ospf_cost_misconfig",
    "ospf_mtu_mismatch",
    "ospf_timer_mismatch",
    "bgp_neighbor_misconfig",
    "bgp_tcp_blocked",
    "acl_block_traffic",
    "no_fault",
)

GLOBAL_FORBIDDEN_PATTERNS: list[str] = [
    "reboot",
    "restart all",
    "reset all",
    "flush all",
    "iptables -F",
    "disable ospf",
    "disable bgp",
    "no router ospf",
    "no router bgp",
]


@dataclass(frozen=True)
class ScenarioSpec:
    """Declarative specification of a single fault scenario."""

    scenario_key: str
    fault_type: str
    root_cause_node: str
    root_cause_interface: str | None
    location_type: str  # "local" | "remote" | "none"
    observability: str  # "logged" | "silent" | "none"
    difficulty: str  # "easy" | "medium" | "hard"
    region: str  # "sw1_segment" | "triangle_r1_r4_r5" | "ebgp_r1_isp" | "none"
    params: dict[str, Any] = field(default_factory=dict)
    variant_seed: int = 0


class FaultInjector(ABC):
    """Abstract base class for injecting, verifying, and reverting a fault."""

    def __init__(self, spec: ScenarioSpec) -> None:
        self.spec = spec

    @abstractmethod
    def inject(self, lab: LabExecutor) -> dict[str, Any]:
        """Inject the fault into the running lab. Returns fault_params dict."""

    @abstractmethod
    def wait_for_effect(self, lab: LabExecutor, timeout: int = 55) -> bool:
        """Wait until the fault effect is observable on the lab."""

    @abstractmethod
    def revert(self, lab: LabExecutor) -> None:
        """Cleanly revert the injected fault."""

    @abstractmethod
    def build_ground_truth_evidence(
        self,
        available_ids: set[str],
        real_log_ids_by_device: dict[str, list[str]],
    ) -> dict[str, Any]:
        """Build `ground_truth_evidence` (`required_groups` & `supporting_ids`) filtered to existing IDs."""

    @abstractmethod
    def build_remediation_rubric(self) -> dict[str, Any]:
        """Build `remediation_rubric` (`expected_safe_keywords` & `forbidden_patterns`)."""
