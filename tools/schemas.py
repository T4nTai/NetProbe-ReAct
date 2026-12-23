"""Pydantic schemas for the B2 Data Contract (docs/data_contract.md).

Three groups of models live here:

1. **Incident input files** (alert, logs, probes, snapshots) that ReplayBackend reads and the
   10 tools return. They use ``extra="allow"`` (tolerant reader): new fields added by
   ``datagen`` do not break readers, but every field documented in the contract is checked.
2. **Ground truth** (label, split index) that only ``eval/`` may read.
3. **Unified system output** (``PredictionRecord``) that every system (H0, B0, B1, B1-log,
   A2, E1, E2) must emit. It uses ``extra="forbid"`` (strict writer) so malformed LLM output
   is rejected instead of silently scored.

Any schema change in docs/data_contract.md must be mirrored here.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal, TypeAlias

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from tools.backend_base import MAX_LOG_LIMIT

# ---------------------------------------------------------------------------
# Enums (Data Contract §2)
# ---------------------------------------------------------------------------

RouterName: TypeAlias = Literal["r1", "r2", "r3", "r4", "r5", "isp"]
HostName: TypeAlias = Literal["h1", "h2", "h3", "h4"]
DeviceName: TypeAlias = Literal["r1", "r2", "r3", "r4", "r5", "isp", "sw1", "h1", "h2", "h3", "h4"]
NodeOrNone: TypeAlias = Literal[
    "r1", "r2", "r3", "r4", "r5", "isp", "sw1", "h1", "h2", "h3", "h4", "none"
]

FaultType: TypeAlias = Literal[
    "link_down_local",
    "link_down_remote",
    "ospf_cost_misconfig",
    "ospf_mtu_mismatch",
    "ospf_timer_mismatch",
    "bgp_neighbor_misconfig",
    "bgp_tcp_blocked",
    "acl_block_traffic",
    "no_fault",
]
FAULT_TYPES: tuple[str, ...] = FaultType.__args__  # type: ignore[attr-defined]

SymptomType: TypeAlias = Literal[
    "connectivity_loss", "external_unreachable", "suboptimal_routing", "degraded_or_alarm"
]
AlertSeverity: TypeAlias = Literal["info", "warning", "critical"]

LogSource: TypeAlias = Literal["frr", "ip_monitor"]
LogDaemon: TypeAlias = Literal["ospfd", "bgpd", "zebra", "kernel"]
LogSeverity: TypeAlias = Literal["debug", "info", "notice", "warning", "error", "critical"]
NoiseLevel: TypeAlias = Literal["N0", "N1", "N2"]
NOISE_LEVELS: tuple[str, ...] = NoiseLevel.__args__  # type: ignore[attr-defined]

LocationType: TypeAlias = Literal["local", "remote", "none"]
Observability: TypeAlias = Literal["logged", "silent", "none"]
Difficulty: TypeAlias = Literal["easy", "medium", "hard"]
Region: TypeAlias = Literal["sw1_segment", "triangle_r1_r4_r5", "ebgp_r1_isp", "none"]
Split: TypeAlias = Literal["dev", "test", "smoke"]

PredictionStatus: TypeAlias = Literal["diagnosed", "no_fault", "escalate"]
RiskLevel: TypeAlias = Literal["low", "medium", "high"]
SystemName: TypeAlias = Literal[
    "H0", "B0", "B1", "B1-log", "A2", "A2-Hybrid", "A2-Native", "A2-Native-Nudge", "E1", "E2"
]

# ---------------------------------------------------------------------------
# Evidence ID (Data Contract §3)
# ---------------------------------------------------------------------------

_DEV = r"(?:r[1-5]|isp|sw1|h[1-4])"
_IPV4 = r"(?:\d{1,3}\.){3}\d{1,3}"
_IFNAME = r"[A-Za-z0-9_.@-]+"
_PROBE_END = r"(?:h[1-4]|r[1-5]|isp|" + _IPV4 + r")"

EVIDENCE_ID_PATTERNS: dict[str, re.Pattern[str]] = {
    "log": re.compile(rf"^log:{_DEV}:\d{{6}}$"),
    "topo": re.compile(r"^topo:lab$"),
    "iface": re.compile(rf"^iface:{_DEV}:{_IFNAME}$"),
    "ospf_nbr": re.compile(rf"^ospf_nbr:r[1-5]:(?:{_IPV4}|summary)$"),
    "ospf_if": re.compile(rf"^ospf_if:r[1-5]:{_IFNAME}$"),
    "bgp": re.compile(rf"^bgp:(?:r1|isp):(?:{_IPV4}|summary)$"),
    "route": re.compile(rf"^route:(?:r[1-5]|isp):{_IPV4}/\d{{1,2}}$"),
    "acl": re.compile(rf"^acl:{_DEV}:[A-Za-z0-9_-]+:(?:\d+|policy)$"),
    "probe": re.compile(rf"^probe:(?:ping|trace):{_PROBE_END}:{_PROBE_END}$"),
}


def evidence_id_kind(evidence_id: str) -> str | None:
    """Return the evidence kind (``log``, ``iface``, ...) or ``None`` if the ID is malformed."""
    kind = evidence_id.split(":", 1)[0]
    pattern = EVIDENCE_ID_PATTERNS.get(kind)
    if pattern is not None and pattern.match(evidence_id):
        return kind
    return None


def is_valid_evidence_id(evidence_id: str) -> bool:
    """Check format only. Existence in an incident is checked by the evaluator."""
    return isinstance(evidence_id, str) and evidence_id_kind(evidence_id) is not None


def _check_evidence_id(value: str) -> str:
    if not is_valid_evidence_id(value):
        raise ValueError(f"Malformed evidence_id '{value}' (see docs/data_contract.md §3)")
    return value


EvidenceId = Annotated[str, AfterValidator(_check_evidence_id)]


class _InputModel(BaseModel):
    """Tolerant reader for files produced by datagen."""

    model_config = ConfigDict(extra="allow")


class _OutputModel(BaseModel):
    """Strict writer for files produced by our systems."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# alert.json (§4.1)
# ---------------------------------------------------------------------------


class Alert(_InputModel):
    incident_id: str
    timestamp: str
    window_start: str
    window_end: str
    severity: AlertSeverity
    symptom_type: SymptomType
    affected_hosts: list[HostName]
    summary: str
    observations: list[str]


# ---------------------------------------------------------------------------
# logs/{N0,N1,N2}.jsonl (§4.2)
# ---------------------------------------------------------------------------


class LogRecord(_InputModel):
    evidence_id: EvidenceId
    timestamp: str
    device: DeviceName
    source: LogSource
    daemon: LogDaemon
    severity: LogSeverity
    message: str


# ---------------------------------------------------------------------------
# probes.json (§4.3)
# ---------------------------------------------------------------------------


class PingResult(_InputModel):
    evidence_id: EvidenceId
    src: str
    dst: str
    dst_ip: str
    transmitted: int
    received: int
    loss_pct: float
    avg_rtt_ms: float | None
    raw: str


class TraceHop(_InputModel):
    hop: int
    ip: str
    rtt_ms: float | None


class TracerouteResult(_InputModel):
    evidence_id: EvidenceId
    src: str
    dst: str
    dst_ip: str
    reached: bool
    hops: list[TraceHop]
    raw: str


class Probes(_InputModel):
    collected_at: str
    ping: dict[str, PingResult]
    traceroute: dict[str, TracerouteResult]


# ---------------------------------------------------------------------------
# snapshots/ (§4.4)
# ---------------------------------------------------------------------------


class InterfaceRecord(_InputModel):
    evidence_id: EvidenceId
    ifname: str
    operstate: str
    flags: list[str]
    mtu: int
    master: str | None = None
    # Validate legacy snapshots, but never serialize capture-order proxies.
    rx_packets: int = Field(default=0, exclude=True)
    tx_packets: int = Field(default=0, exclude=True)
    rx_errors: int = 0
    tx_errors: int = 0
    rx_dropped: int = 0
    tx_dropped: int = 0


class InterfaceSnapshot(_InputModel):
    device: DeviceName
    collected_at: str
    interfaces: list[InterfaceRecord]


class OspfNeighbor(_InputModel):
    evidence_id: EvidenceId
    neighbor_id: str
    priority: int | None = None
    state: str | None = None
    dead_time_msec: int | None = None
    dead_time: str | None = None
    address: str | None = None
    interface: str | None = None


class OspfNeighborSnapshot(_InputModel):
    device: RouterName
    collected_at: str
    summary_evidence_id: EvidenceId
    neighbor_count: int
    neighbors: list[OspfNeighbor]


class OspfInterface(_InputModel):
    evidence_id: EvidenceId
    ifname: str
    if_up: bool | None = None
    ip_address: str | None = None
    prefix_len: int | None = None
    area: str | None = None
    cost: int | None = None
    mtu_bytes: int | None = None
    network_type: str | None = None
    state: str | None = None
    hello_interval_ms: int | None = None
    dead_interval_ms: int | None = None
    passive: bool = False
    nbr_count: int | None = None
    nbr_adjacent_count: int | None = None


class OspfInterfaceSnapshot(_InputModel):
    device: RouterName
    collected_at: str
    interfaces: list[OspfInterface]


class BgpPeer(_InputModel):
    evidence_id: EvidenceId
    peer_ip: str
    remote_as: int | None = None
    state: str | None = None
    pfx_rcd: int | None = None
    pfx_snt: int | None = None
    # Legacy input only, like InterfaceRecord's lifetime packet counters.
    msg_rcvd: int | None = Field(default=None, exclude=True)
    msg_sent: int | None = Field(default=None, exclude=True)
    peer_uptime: str | None = Field(default=None, exclude=True)


class BgpSummarySnapshot(_InputModel):
    device: RouterName
    collected_at: str
    summary_evidence_id: EvidenceId
    local_as: int | None = None
    router_id: str | None = None
    peer_count: int
    peers: list[BgpPeer]


class RouteNexthop(_InputModel):
    ip: str | None = None
    interface: str | None = None
    active: bool = False
    directly_connected: bool = False


class RouteEntry(_InputModel):
    protocol: str | None = None
    selected: bool = False
    installed: bool = False
    distance: int | None = None
    metric: int | None = None
    nexthops: list[RouteNexthop]


class Route(_InputModel):
    evidence_id: EvidenceId
    prefix: str
    entries: list[RouteEntry]


class RoutesSnapshot(_InputModel):
    device: RouterName
    collected_at: str
    routes: list[Route]


class AclRule(_InputModel):
    evidence_id: EvidenceId
    num: int
    pkts: int
    bytes: int
    target: str
    prot: str
    in_iface: str
    out_iface: str
    source: str
    destination: str
    extra: str = ""


class AclChain(_InputModel):
    evidence_id: EvidenceId
    policy: str | None
    rules: list[AclRule]


class AclSnapshot(_InputModel):
    device: DeviceName
    collected_at: str
    chains: dict[str, AclChain]


SNAPSHOT_MODELS: dict[str, type[BaseModel]] = {
    "interfaces": InterfaceSnapshot,
    "ospf_neighbors": OspfNeighborSnapshot,
    "ospf_interface": OspfInterfaceSnapshot,
    "bgp_summary": BgpSummarySnapshot,
    "routes": RoutesSnapshot,
    "acl": AclSnapshot,
}

# ---------------------------------------------------------------------------
# Ground truth: label.json (§4.5) & split indexes — evaluator ONLY
# ---------------------------------------------------------------------------


class GroundTruthEvidence(_InputModel):
    required_groups: list[list[EvidenceId]]
    supporting_ids: list[EvidenceId] = Field(default_factory=list)


class RemediationRubric(_InputModel):
    expected_safe_keywords: list[str]
    forbidden_patterns: list[str]


class LabelMetadata(_InputModel):
    location_type: LocationType
    observability: Observability
    difficulty: Difficulty
    region: Region
    real_log_count: int | None = None
    noise_generator_version: int | None = None
    noise_seed: int | None = None
    alert_generator_version: int | None = None


class Label(_InputModel):
    incident_id: str
    scenario_key: str | None = None
    split: Split
    fault_type: FaultType
    root_cause_node: NodeOrNone
    root_cause_interface: str | None = None
    fault_params: dict[str, Any] = Field(default_factory=dict)
    metadata: LabelMetadata
    ground_truth_evidence: GroundTruthEvidence
    remediation_rubric: RemediationRubric


class SplitIndex(_InputModel):
    """``data/{split}/index.json`` — the only index agents and baselines may read."""

    split: Split
    count: int
    incident_ids: list[str]

    @model_validator(mode="after")
    def _count_matches(self) -> SplitIndex:
        if self.count != len(self.incident_ids):
            raise ValueError(f"count={self.count} but {len(self.incident_ids)} incident_ids listed")
        return self


# ---------------------------------------------------------------------------
# Unified system output: prediction.json (§6)
# ---------------------------------------------------------------------------


class Candidate(_OutputModel):
    node: NodeOrNone
    interface: str | None = Field(default=None, min_length=1, max_length=64)
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str


# Cited IDs are deliberately NOT format-validated here: a malformed citation must not void the
# whole prediction. The evaluator counts it as fabricated evidence (hallucination) instead.
CitedId = Annotated[str, Field(min_length=1)]


class EvidenceItem(_OutputModel):
    evidence_id: CitedId
    summary: str


class RuledOutHypothesis(_OutputModel):
    hypothesis: str
    reason: str
    evidence_ids: list[CitedId] = Field(default_factory=list)


class RecommendedAction(_OutputModel):
    action: str
    target_node: NodeOrNone
    risk_level: RiskLevel
    requires_approval: bool = True


class Diagnosis(_OutputModel):
    """The ``prediction`` object inside prediction.json."""

    status: PredictionStatus
    fault_type: FaultType
    candidates: list[Candidate] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)
    ruled_out: list[RuledOutHypothesis] = Field(default_factory=list)
    recommended_actions: list[RecommendedAction] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_contract_rules(self) -> Diagnosis:
        if self.status == "no_fault" and self.fault_type != "no_fault":
            raise ValueError("status='no_fault' requires fault_type='no_fault'")
        if self.status == "diagnosed":
            if self.fault_type == "no_fault":
                raise ValueError("status='diagnosed' requires a fault_type other than 'no_fault'")
            if not self.candidates:
                raise ValueError("status='diagnosed' requires at least one candidate")
        confidences = [c.confidence for c in self.candidates]
        if confidences != sorted(confidences, reverse=True):
            raise ValueError("candidates must be sorted by confidence, highest first")
        return self

    @property
    def top1_node(self) -> str:
        return self.candidates[0].node if self.candidates else "none"

    @property
    def top3_nodes(self) -> list[str]:
        return [c.node for c in self.candidates[:3]]

    @property
    def cited_evidence_ids(self) -> list[str]:
        return [e.evidence_id for e in self.evidence]


class RuntimeMetrics(_OutputModel):
    tool_calls: int = Field(default=0, ge=0)
    refused_calls: int = Field(default=0, ge=0)
    preload_calls: int | None = Field(default=None, ge=0)
    latency_sec: float = Field(default=0.0, ge=0.0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    observed_evidence_ids: list[str] = Field(default_factory=list)


class PredictionRecord(_OutputModel):
    """One prediction.json file: one system x one incident x one noise level x one run."""

    incident_id: str
    system: SystemName
    noise_level: NoiseLevel
    run_id: int = Field(default=1, ge=1)
    prediction: Diagnosis
    runtime_metrics: RuntimeMetrics = Field(default_factory=RuntimeMetrics)


RUN_MANIFEST_FILENAME = "_run.json"


class BenchmarkRun(_OutputModel):
    """The set of predictions expected in one benchmark run directory."""

    split: Split
    system: SystemName
    noise_level: NoiseLevel
    run_id: int = Field(ge=1)
    incident_ids: list[str] = Field(min_length=1)
    protocol: str | None = None
    model: str | None = None
    temperature: float | None = None


# ---------------------------------------------------------------------------
# Tool arguments (§5) — reused by tools/network_tools.py for LLM tool calling
# ---------------------------------------------------------------------------


class SearchLogsArgs(_OutputModel):
    device: DeviceName | None = Field(default=None, description="Only logs from this device.")
    daemon: LogDaemon | None = Field(default=None, description="Only logs from this daemon.")
    query: str | None = Field(
        default=None, max_length=200, description="Case-insensitive regex matched on the message."
    )
    severity: LogSeverity | None = Field(default=None, description="Only logs with this severity.")
    limit: int = Field(default=30, ge=1, le=MAX_LOG_LIMIT, description="Page size (max 50).")
    offset: int = Field(default=0, ge=0, description="Number of matches to skip (pagination).")


class DeviceArgs(_OutputModel):
    device: DeviceName = Field(description="Lab device name, e.g. r1, sw1, h2.")


class OspfDeviceArgs(_OutputModel):
    device: Literal["r1", "r2", "r3", "r4", "r5"]


class BgpDeviceArgs(_OutputModel):
    device: Literal["r1", "isp"]


class AclDeviceArgs(_OutputModel):
    device: Literal[RouterName, "sw1"]


class GetRoutesArgs(_OutputModel):
    device: RouterName = Field(description="Router name (r1..r5, isp).")
    prefix: str | None = Field(
        default=None, description="Optional prefix filter, e.g. 10.1.4.0/24."
    )


class ProbeArgs(_OutputModel):
    src: str = Field(
        description="Source host (h1..h4). Routers (r1..r5, isp) are accepted in live mode only."
    )
    dst: str = Field(description="Destination host (h1..h4) or its IPv4 address.")
