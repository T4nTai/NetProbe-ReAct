"""B1 / B1-log — single-shot LLM baselines.

The LLM gets everything at once in ONE prompt and answers in ONE call (plus at most one repair
call if its JSON is invalid). No ReAct loop, no tool choice.

* **B1**: alert + topology/design baseline + every snapshot (interfaces, OSPF, BGP, routes, ACL)
  + every host-to-host ping/traceroute.
* **B1-log**: the same plus the incident logs at the run's noise level.

Data is read through the backend's read-only tool methods (never ``label.json``), so B1 sees
exactly what the tools would return. Those direct reads are not agent tool calls:
``tool_calls`` stays 0 and every evidence ID put in the prompt is reported as observed.

Context policy for B1-log (proposal: N2 ~ 5000 lines may not fit): logs are added until
``LLM_MAX_PROMPT_TOKENS`` (default 60000) is reached, in this priority order:

1. higher severity first (critical > error > warning > notice > info > debug), as in log triage;
2. then closest in time to the middle of the incident window ``[window_start, alert timestamp]``.

Timing is used only by the log selector. The prompt shows offsets relative to the alert and
omits the original ID and capture dates. The runner records log counts in the metadata file.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from agent.llm import ChatClient, DeepSeekClient, LLMResponse, count_tokens
from baselines.base import DiagnosisSystem, IncidentContext, SystemOutput
from datagen.alert_gen import diagnostic_alert
from tools.backend_base import ToolBackend, extract_evidence_ids
from tools.replay_backend import ReplayBackend
from tools.schemas import FAULT_TYPES, Diagnosis

DEVICES = ("r1", "r2", "r3", "r4", "r5", "isp", "sw1", "h1", "h2", "h3", "h4")
OSPF_ROUTERS = ("r1", "r2", "r3", "r4", "r5")
ROUTERS = ("r1", "r2", "r3", "r4", "r5", "isp")
ACL_DEVICES = ("r1", "r2", "r3", "r4", "r5", "isp", "sw1")
HOSTS = ("h1", "h2", "h3", "h4")
LOG_PAGE = 50
PROMPT_MARGIN_TOKENS = 1500
SEVERITY_RANK = {"critical": 0, "error": 1, "warning": 2, "notice": 3, "info": 4, "debug": 5}

FAULT_DESCRIPTIONS = {
    "link_down_local": "an interface on the faulty router itself is administratively down",
    "link_down_remote": "a port on switch sw1 is down; routers r1/r2/r3 keep their interface UP "
    "but lose carrier/OSPF adjacencies (root cause node = sw1)",
    "ospf_cost_misconfig": "an OSPF interface cost differs from 10 causing a detour (no logs)",
    "ospf_mtu_mismatch": "an interface MTU differs from 1500 so OSPF is stuck in ExStart/Exchange",
    "ospf_timer_mismatch": "OSPF hello/dead timers differ from 10/40 s on one end of a link",
    "bgp_neighbor_misconfig": "eBGP neighbor misconfigured on r1 or isp (wrong remote-as or "
    "administrative shutdown)",
    "bgp_tcp_blocked": "an iptables rule on r1 or isp blocks TCP port 179 so eBGP goes down",
    "acl_block_traffic": "an iptables DROP/REJECT rule blocks host-to-host traffic (no logs)",
    "no_fault": "the network is healthy; the alert is a false alarm",
}

SYSTEM_PROMPT = """You are a network operations engineer diagnosing ONE incident in a lab \
network (FRRouting routers r1-r5 in OSPF area 0 / AS 65001, eBGP r1<->isp AS 65100, Linux \
bridge switch sw1 joining r1/r2/r3, hosts h1-h4).

You receive the alert and ALL telemetry collected at incident time. Every record carries an \
`evidence_id`. The design baseline is in the TOPOLOGY section (evidence_id topo:lab): any \
deviation from its design_invariants is a misconfiguration.

Exactly one of these fault types is present (or none):
{fault_list}

Rules:
- Pick the single most likely root cause. The root-cause node is the device whose own \
configuration or port is wrong, not a neighbour that only shows symptoms.
- Cite only evidence_id values that appear verbatim in the data. Never invent IDs.
- candidates: up to 3 nodes, sorted by confidence (0..1, highest first). Node names: \
r1 r2 r3 r4 r5 isp sw1 h1 h2 h3 h4.
- status: "diagnosed" with a real fault_type and at least one candidate; or "no_fault" with \
fault_type "no_fault" and no candidates; or "escalate" if evidence is contradictory.
- recommended_actions must be minimal, targeted and require approval. Never propose reboots, \
flushing all firewall rules, or disabling OSPF/BGP.

Answer with ONE JSON object and nothing else:
{{"status": "...", "fault_type": "...",
 "candidates": [{{"node": "...", "confidence": 0.9, "reason": "..."}}],
 "evidence": [{{"evidence_id": "...", "summary": "..."}}],
 "ruled_out": [{{"hypothesis": "...", "reason": "...", "evidence_ids": ["..."]}}],
 "recommended_actions": [{{"action": "...", "target_node": "...", "risk_level": "low", \
"requires_approval": true}}]}}"""


def build_system_prompt() -> str:
    fault_list = "\n".join(f"- {ft}: {FAULT_DESCRIPTIONS[ft]}" for ft in FAULT_TYPES)
    return SYSTEM_PROMPT.format(fault_list=fault_list)


def _compact(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _strip(data: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k not in keys}


def _parse_ts(ts: str) -> datetime | None:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def collect_snapshot_sections(backend: ToolBackend) -> list[tuple[str, Any]]:
    """All non-log telemetry, read through the read-only tool methods."""
    sections: list[tuple[str, Any]] = [
        ("TOPOLOGY", _strip(backend.get_topology(), "topology_file_exists"))
    ]

    def per_device(
        title: str, devices: tuple[str, ...], fetch: Any, drop: tuple[str, ...] = ()
    ) -> None:
        payload = {}
        for dev in devices:
            res = fetch(dev)
            if "error" not in res:
                payload[dev] = _strip(res, "device", "collected_at", "mode", *drop)
        sections.append((title, payload))

    per_device("INTERFACES", DEVICES, backend.get_interface_status)
    per_device("OSPF_NEIGHBORS", OSPF_ROUTERS, backend.get_ospf_neighbors)
    per_device("OSPF_INTERFACES", OSPF_ROUTERS, backend.get_ospf_interface)
    per_device("BGP_SUMMARY", ("r1", "isp"), backend.get_bgp_summary)
    per_device("ROUTES", ROUTERS, backend.get_routes)
    per_device("ACL", ACL_DEVICES, backend.get_acl)

    pings, traces = {}, {}
    for src in HOSTS:
        for dst in HOSTS:
            if src == dst:
                continue
            ping = backend.ping(src, dst)
            if "error" not in ping:
                pings[f"{src}->{dst}"] = _strip(ping, "raw", "src", "dst")
            trace = backend.traceroute(src, dst)
            if "error" not in trace:
                traces[f"{src}->{dst}"] = _strip(trace, "raw", "src", "dst")
    sections.append(("PING", pings))
    sections.append(("TRACEROUTE", traces))
    return sections


def collect_logs(backend: ToolBackend) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = backend.search_logs(limit=LOG_PAGE, offset=offset)
        if "error" in page:
            break
        entries.extend(page.get("entries", []))
        offset += page.get("returned", 0)
        if page.get("returned", 0) == 0 or offset >= page.get("total_matched", 0):
            break
    return entries


def _log_line(e: dict[str, Any], reference: datetime | None) -> str:
    ts = _parse_ts(e.get("timestamp", ""))
    offset = f"{(ts - reference).total_seconds():+.3f}s" if ts and reference else "unknown"
    return (
        f"{e.get('evidence_id')} {offset} {e.get('device')} {e.get('daemon')} "
        f"{e.get('severity')} {e.get('message')}"
    )


def select_logs(
    entries: list[dict[str, Any]], alert: dict[str, Any], token_budget: int
) -> tuple[list[dict[str, Any]], int]:
    """Keep the highest-priority lines that fit the budget; return them in chronological order."""
    alert_ts = _parse_ts(alert.get("timestamp", ""))
    start_ts = _parse_ts(alert.get("window_start", ""))
    anchor = start_ts + (alert_ts - start_ts) / 2 if alert_ts and start_ts else alert_ts

    def priority(e: dict[str, Any]) -> tuple[int, float]:
        ts = _parse_ts(e.get("timestamp", ""))
        distance = abs((ts - anchor).total_seconds()) if ts and anchor else 0.0
        return SEVERITY_RANK.get(str(e.get("severity", "")).lower(), len(SEVERITY_RANK)), distance

    kept: list[dict[str, Any]] = []
    used = 0
    for e in sorted(entries, key=priority):
        cost = count_tokens(_log_line(e, alert_ts)) + 1
        if used + cost > token_budget:
            continue
        kept.append(e)
        used += cost
    kept.sort(key=lambda e: (e.get("timestamp", ""), e.get("evidence_id", "")))
    return kept, len(entries) - len(kept)


def _extract_json(text: str) -> Any:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{") :]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in the model output")
    return json.loads(text[start : end + 1])


class SingleShotBaseline(DiagnosisSystem):
    """B1 (snapshots only) or B1-log (snapshots + logs) in a single LLM call."""

    def __init__(self, include_logs: bool, client: ChatClient | None = None) -> None:
        self.include_logs = include_logs
        self.name = "B1-log" if include_logs else "B1"
        self._client = client
        self.max_prompt_tokens = int(os.getenv("LLM_MAX_PROMPT_TOKENS", "60000"))

    @property
    def client(self) -> ChatClient:
        if self._client is None:
            self._client = DeepSeekClient.from_env()
        return self._client

    def prepare(self) -> None:
        _ = self.client  # raises FatalSystemError when the API key is missing

    def build_messages(
        self, ctx: IncidentContext
    ) -> tuple[list[dict[str, str]], set[str], dict[str, Any]]:
        backend = ctx.session.backend
        system = build_system_prompt()
        parts = [f"## ALERT\n{_compact(diagnostic_alert(ctx.alert))}"]
        observed: set[str] = set()
        for title, payload in collect_snapshot_sections(backend):
            observed |= extract_evidence_ids(payload)
            parts.append(f"## {title}\n{_compact(payload)}")
        meta: dict[str, Any] = {"system": self.name, "noise_level": ctx.noise_level}

        if self.include_logs:
            # The runner strips capture times from ctx.alert. Read them only for local
            # ranking and relative offsets, never serialize the raw Replay alert.
            timing = backend.get_alert() if isinstance(backend, ReplayBackend) else ctx.alert
            reference = _parse_ts(timing.get("timestamp", ""))
            entries = collect_logs(backend)
            base_tokens = count_tokens(system) + count_tokens("\n\n".join(parts))
            budget = max(0, self.max_prompt_tokens - base_tokens - PROMPT_MARGIN_TOKENS)
            kept, dropped = select_logs(entries, timing, budget)
            observed |= {e["evidence_id"] for e in kept if e.get("evidence_id")}
            header = (
                f"## LOGS ({len(kept)} of {len(entries)} lines"
                + (
                    f"; {dropped} lower-severity lines far from the incident window were omitted"
                    if dropped
                    else ""
                )
                + "; format: evidence_id offset_from_alert device daemon severity message)"
            )
            parts.append(header + "\n" + "\n".join(_log_line(e, reference) for e in kept))
            meta.update(
                log_lines_total=len(entries), log_lines_kept=len(kept), log_lines_dropped=dropped
            )

        user = "\n\n".join(parts)
        meta["prompt_tokens_estimate"] = count_tokens(system) + count_tokens(user)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        return messages, observed, meta

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        messages, observed, meta = self.build_messages(ctx)
        prompt_tokens = completion_tokens = 0

        def ask(msgs: list[dict[str, str]]) -> LLMResponse:
            nonlocal prompt_tokens, completion_tokens
            resp = self.client.complete(msgs, json_mode=True)
            prompt_tokens += resp.prompt_tokens
            completion_tokens += resp.completion_tokens
            return resp

        resp = ask(messages)
        try:
            diagnosis = Diagnosis.model_validate(_extract_json(resp.content))
            meta["repair_attempts"] = 0
        except (ValueError, ValidationError) as first_error:
            # One repair round: show the model its own output and the validation error.
            repair = [
                *messages,
                {"role": "assistant", "content": resp.content},
                {
                    "role": "user",
                    "content": f"Your answer is invalid: {str(first_error)[:800]}\n"
                    "Return the corrected JSON object only.",
                },
            ]
            resp = ask(repair)
            meta["repair_attempts"] = 1
            try:
                diagnosis = Diagnosis.model_validate(_extract_json(resp.content))
            except (ValueError, ValidationError) as exc:
                raise RuntimeError(
                    f"{self.name}: invalid diagnosis after one repair: {exc}\n"
                    f"Model output: {resp.content[:2000]}"
                ) from exc

        return SystemOutput(
            diagnosis,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            extra_observed_ids=observed,
            metadata=meta,
        )
