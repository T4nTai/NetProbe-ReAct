"""The 10 read-only network tools exposed to agents and baselines (Data Contract §5).

``ToolSession`` wraps a ``ToolBackend`` (Replay or Live) for ONE diagnosis session and adds
what every system must share so comparisons stay fair:

* **Argument validation** with the Pydantic models of ``tools/schemas.py`` (device names are
  lower-cased first, so ``"R1"`` works). Invalid arguments return an ``{"error": ...}`` result
  the LLM can read and correct; they never raise.
* **Hard budget** of ``MAX_TOOL_CALLS`` (15) per incident. Every attempted call counts,
  including invalid ones, so a model cannot loop on bad arguments for free. Calls beyond the
  budget are refused and not executed.
* **Call log** (tool, arguments, latency, error, evidence IDs returned) and the set of
  observed evidence IDs, from which ``runtime_metrics()`` builds the ``RuntimeMetrics`` block
  of ``prediction.json`` (used by the evaluator's hallucination check).

Adapters:

* ``as_langchain_tools(session)`` → LangChain ``StructuredTool`` list (for LangGraph A2 / E1).
* ``openai_tool_specs()`` + ``session.call(name, **args)`` → plain OpenAI/DeepSeek
  function-calling without LangChain.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, ValidationError

from tools.backend_base import ToolBackend, extract_evidence_ids
from tools.env import load_env
from tools.schemas import (
    AclDeviceArgs,
    BgpDeviceArgs,
    DeviceArgs,
    GetRoutesArgs,
    OspfDeviceArgs,
    ProbeArgs,
    RuntimeMetrics,
    SearchLogsArgs,
)

if TYPE_CHECKING:
    from langchain_core.tools import StructuredTool

load_env()  # before reading MAX_TOOL_CALLS, which is fixed at import time
MAX_TOOL_CALLS = int(os.getenv("MAX_TOOL_CALLS", "15"))
_NORMALIZED_KEYS = ("device", "src", "dst", "daemon", "severity")


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    args_model: type[BaseModel]
    description: str


_CITE = " Cite the returned evidence_id values in your final answer."

TOOL_SPECS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec(
            "search_logs",
            SearchLogsArgs,
            "Search routing/link logs (FRR ospfd/bgpd/zebra and kernel link events) with filters "
            "on device, daemon, severity and a case-insensitive regex `query`. Logs contain a lot "
            "of benign background noise: filter narrowly and page with limit (max 50) and offset. "
            "Returns total_matched and entries[] (each with evidence_id log:<device>:<seq>)."
            + _CITE,
        ),
        ToolSpec(
            "get_topology",
            NoArgs,
            "Return the lab design baseline: nodes, links, IP plan and design invariants "
            "(OSPF cost 10, hello/dead 10/40, MTU 1500, eBGP AS 65001<->65100, ACL policy "
            "ACCEPT). evidence_id topo:lab." + _CITE,
        ),
        ToolSpec(
            "get_interface_status",
            DeviceArgs,
            "Interface state of one device (any router, sw1 or a host): operstate, flags "
            "(UP / NO-CARRIER), MTU, master bridge, error and drop counters. "
            "evidence_id iface:<device>:<ifname>." + _CITE,
        ),
        ToolSpec(
            "get_ospf_neighbors",
            OspfDeviceArgs,
            "OSPF neighbor table of an OSPF router (r1..r5): neighbor router-id, state "
            "(Full / ExStart / Init ...), interface, dead timer. evidence_id "
            "ospf_nbr:<device>:<neighbor_id> and ospf_nbr:<device>:summary." + _CITE,
        ),
        ToolSpec(
            "get_ospf_interface",
            OspfDeviceArgs,
            "OSPF interface parameters of an OSPF router (r1..r5): area, cost, MTU, hello/dead "
            "intervals (ms), network type, passive, neighbor counts. evidence_id "
            "ospf_if:<device>:<ifname>." + _CITE,
        ),
        ToolSpec(
            "get_bgp_summary",
            BgpDeviceArgs,
            "eBGP summary of a BGP router (r1 or isp): local AS, peers with remote AS, state, "
            "prefixes received/sent. evidence_id bgp:<device>:<peer_ip> "
            "and bgp:<device>:summary." + _CITE,
        ),
        ToolSpec(
            "get_routes",
            GetRoutesArgs,
            "IPv4 routing table of a router (r1..r5, isp), optionally filtered by `prefix`: "
            "protocol, distance, metric, next hops. evidence_id route:<device>:<prefix>." + _CITE,
        ),
        ToolSpec(
            "get_acl",
            AclDeviceArgs,
            "iptables filter rules of a router or sw1: chain policies and rules with packet/byte "
            "hit counters (a DROP rule with pkts > 0 is actively dropping traffic). evidence_id "
            "acl:<device>:<chain>:<rule_num|policy>." + _CITE,
        ),
        ToolSpec(
            "ping",
            ProbeArgs,
            "ICMP ping (5 packets) between two hosts (h1..h4): transmitted, received, loss_pct, "
            "avg_rtt_ms. In replay mode only host-to-host results captured at incident time "
            "exist. evidence_id probe:ping:<src>:<dst>." + _CITE,
        ),
        ToolSpec(
            "traceroute",
            ProbeArgs,
            "Numeric traceroute between two hosts (h1..h4): hops[] and whether the destination "
            "was reached; compare with expected shortest paths to spot detours or blackholes. "
            "In replay mode only host-to-host results exist. evidence_id "
            "probe:trace:<src>:<dst>." + _CITE,
        ),
    )
}
TOOL_NAMES: tuple[str, ...] = tuple(TOOL_SPECS)


@dataclass
class ToolCallRecord:
    index: int
    tool: str
    args: dict[str, Any]
    ok: bool
    error: str | None
    latency_ms: float
    evidence_ids: list[str] = field(default_factory=list)


class ToolSession:
    """One diagnosis session over one incident: validation, budget, call log, observed IDs."""

    def __init__(self, backend: ToolBackend, max_calls: int = MAX_TOOL_CALLS) -> None:
        if max_calls < 1:
            raise ValueError("max_calls must be >= 1")
        self.backend = backend
        self.max_calls = max_calls
        self.call_log: list[ToolCallRecord] = []
        self.observed_evidence_ids: set[str] = set()
        self.refused_calls = 0
        self._lock = Lock()
        self._started = time.perf_counter()

    # ------------------------------------------------------------------ state

    @property
    def tool_calls(self) -> int:
        """Reserved calls, including in-flight calls and invalid arguments."""
        with self._lock:
            return len(self.call_log)

    @property
    def remaining_calls(self) -> int:
        return self.max_calls - self.tool_calls

    @property
    def budget_exhausted(self) -> bool:
        return self.remaining_calls <= 0

    def elapsed_sec(self) -> float:
        return time.perf_counter() - self._started

    # ------------------------------------------------------------------ calling

    def call(self, tool: str, **kwargs: Any) -> dict[str, Any]:
        """Run one tool. Always returns a dict; failures come back as ``{"error": ...}``."""
        return self.call_raw(tool, kwargs)

    def call_raw(self, tool: str, arguments: Any) -> dict[str, Any]:
        """Validate raw model arguments after reserving a slot, even for non-object input."""
        log_args = dict(arguments) if isinstance(arguments, dict) else {"input": arguments}
        # Reserve the slot before validation or backend work. Backend calls run outside
        # the lock; their records keep submission order even when results finish out of order.
        with self._lock:
            if len(self.call_log) >= self.max_calls:
                self.refused_calls += 1
                return {
                    "error": (
                        f"Tool-call budget exhausted ({self.max_calls}/{self.max_calls}). "
                        "No more tools can be run: give your final diagnosis now."
                    ),
                    "budget_exhausted": True,
                }
            record = ToolCallRecord(
                index=len(self.call_log) + 1,
                tool=tool,
                args=log_args,
                ok=False,
                error="Call in progress",
                latency_ms=0.0,
            )
            self.call_log.append(record)

        if not isinstance(arguments, dict):
            return self._record(
                record, log_args, {"error": f"Invalid arguments for {tool}: expected a JSON object"}
            )
        spec = TOOL_SPECS.get(tool)
        if spec is None:
            return self._record(
                record, log_args, {"error": f"Unknown tool '{tool}'. Available: {list(TOOL_NAMES)}"}
            )

        cleaned = {
            k: (v.strip().lower() if k in _NORMALIZED_KEYS and isinstance(v, str) else v)
            for k, v in arguments.items()
            if v is not None
        }
        try:
            args = spec.args_model.model_validate(cleaned).model_dump(exclude_none=True)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'args'}: {e['msg']}" for e in exc.errors()
            )
            return self._record(
                record, log_args, {"error": f"Invalid arguments for {tool}: {problems}"}
            )

        start = time.perf_counter()
        try:
            result = getattr(self.backend, tool)(**args)
        except Exception as exc:  # noqa: BLE001 - backend failures must not crash the agent
            result = {"error": f"{tool} failed in backend: {type(exc).__name__}: {exc}"}
        return self._record(record, args, result, (time.perf_counter() - start) * 1000)

    def _record(
        self,
        record: ToolCallRecord,
        args: dict[str, Any],
        result: dict[str, Any],
        latency_ms: float = 0.0,
    ) -> dict[str, Any]:
        error = result.get("error") if isinstance(result, dict) else None
        ids = sorted(extract_evidence_ids(result)) if error is None else []
        with self._lock:
            self.observed_evidence_ids.update(ids)
            record.args = dict(args)
            record.ok = error is None
            record.error = error
            record.latency_ms = round(latency_ms, 3)
            record.evidence_ids = ids
            remaining = self.max_calls - len(self.call_log)
        if isinstance(result, dict):
            result = {**result, "remaining_tool_calls": remaining}
        return result

    # ------------------------------------------------------------------ reporting

    def runtime_metrics(
        self,
        latency_sec: float | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> RuntimeMetrics:
        """Build the ``runtime_metrics`` block of prediction.json for this session."""
        with self._lock:
            return RuntimeMetrics(
                tool_calls=len(self.call_log),
                refused_calls=self.refused_calls,
                latency_sec=round(self.elapsed_sec() if latency_sec is None else latency_sec, 3),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
                observed_evidence_ids=sorted(self.observed_evidence_ids),
            )

    def call_log_dicts(self) -> list[dict[str, Any]]:
        with self._lock:
            return [asdict(r) for r in self.call_log]


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------


def openai_tool_specs() -> list[dict[str, Any]]:
    """Tool definitions in OpenAI/DeepSeek function-calling format."""
    specs = []
    for spec in TOOL_SPECS.values():
        schema = spec.args_model.model_json_schema()
        schema.pop("title", None)
        specs.append(
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": schema,
                },
            }
        )
    return specs


def as_langchain_tools(session: ToolSession) -> list[StructuredTool]:
    """LangChain tools bound to ``session``; each returns the tool result as a JSON string."""
    from langchain_core.tools import StructuredTool

    class SessionTool(StructuredTool):
        def _to_args_and_kwargs(
            self,
            tool_input: Any,
            tool_call_id: str | None = None,
        ) -> tuple[tuple[Any, ...], dict[str, Any]]:
            # Keep args_schema for model-facing definitions, and send the entire input
            # through the session so normalization and failed validation consume a slot.
            return (tool_input,), {}

    def make(name: str):  # noqa: ANN202
        def run(tool_input: Any) -> str:
            return json.dumps(session.call_raw(name, tool_input), ensure_ascii=False)

        return run

    return [
        SessionTool.from_function(
            func=make(spec.name),
            name=spec.name,
            description=spec.description,
            args_schema=spec.args_model,
        )
        for spec in TOOL_SPECS.values()
    ]


def make_session(
    mode: str,
    incident_dir: str | Path | None = None,
    noise_level: str = "N1",
    max_calls: int = MAX_TOOL_CALLS,
) -> ToolSession:
    """Create a session on a Replay (``incident_dir`` required) or Live backend."""
    if mode == "replay":
        if incident_dir is None:
            raise ValueError("replay mode needs incident_dir")
        from tools.replay_backend import ReplayBackend

        return ToolSession(ReplayBackend(incident_dir, noise_level=noise_level), max_calls)
    if mode == "live":
        from tools.live_backend import LiveBackend

        return ToolSession(LiveBackend(), max_calls)
    raise ValueError(f"mode must be 'replay' or 'live', got '{mode}'")
