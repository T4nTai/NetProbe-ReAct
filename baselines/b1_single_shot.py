"""B1 / B1-log — single-shot LLM baselines with a fixed, limited input.

The LLM gets one prompt and answers in ONE call (plus at most one repair call if its JSON is
invalid). No ReAct loop, no tool choice: the data is a FIXED sample that does not depend on the
incident, read through the same ``ToolSession`` as A2, so every read counts as a tool call.

* **B1** (<= 15 calls): alert + topology/design baseline + the six tables of r1 (interfaces,
  OSPF neighbours, OSPF interfaces, BGP, routes, ACL) + ping and traceroute h1 -> h4 + a log
  sample.
* **B1-log** (<= 6 calls): only the log sample. The alert is left out because it can carry
  probe results.

Log sample: up to ``LOG_PAGES`` pages of ``LOG_PAGE`` lines (300 lines). With more pages than
that, the first page plus five pages evenly spaced to the end of the log are read. If the
sample still exceeds ``LLM_MAX_PROMPT_TOKENS`` (default 60000), lines are kept by priority:

1. higher severity first (critical > error > warning > notice > info > debug), as in log triage;
2. then closest in time to the middle of the incident window ``[window_start, alert timestamp]``.

Timing is used only by the log selector. The prompt shows offsets relative to the alert and
omits the original ID and capture dates. The runner records log counts in the metadata file.
Data is read through the tools only (never ``label.json``).
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from agent.llm import ChatClient, DeepSeekClient, LLMResponse, count_tokens
from baselines.base import DiagnosisSystem, IncidentContext, SystemOutput
from baselines.observations import alert_timing, offset_seconds, parse_timestamp, public_observation
from datagen.alert_gen import diagnostic_alert
from tools.backend_base import extract_evidence_ids
from tools.network_tools import ToolSession
from tools.schemas import FAULT_TYPES, Diagnosis

DEVICES = ("r1", "r2", "r3", "r4", "r5", "isp", "sw1", "h1", "h2", "h3", "h4")
OSPF_ROUTERS = ("r1", "r2", "r3", "r4", "r5")
ROUTERS = ("r1", "r2", "r3", "r4", "r5", "isp")
ACL_DEVICES = ("r1", "r2", "r3", "r4", "r5", "isp", "sw1")
HOSTS = ("h1", "h2", "h3", "h4")
LOG_PAGE = 50
LOG_PAGES = 6  # 6 x 50 = 300 sampled log lines
SAMPLE_DEVICE = "r1"
SAMPLE_PROBE = ("h1", "h4")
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

You receive a FIXED, LIMITED sample of the telemetry collected at incident time; it is the \
same for every incident and may not cover the faulty device. Use only the supplied data. If \
only LOGS are provided, no other measurements are available. Missing measurements do not \
imply a healthy network. Every record carries an `evidence_id`. When a TOPOLOGY section \
(evidence_id topo:lab) is provided, any deviation from its design_invariants is a \
misconfiguration.

Exactly one of these fault types is present (or none):
{fault_list}

Rules:
- Pick the single most likely root cause. The root-cause node is the device whose own \
configuration or port is wrong, not a neighbour that only shows symptoms.
- Cite only evidence_id values that appear verbatim in the data. Never invent IDs.
- candidates: up to 3 nodes, sorted by confidence (0..1, highest first). Node names: \
r1 r2 r3 r4 r5 isp sw1 h1 h2 h3 h4.
- Include the local interface when supported by observations. For BGP faults use the local
  peering port on the root-cause device, including TCP/179 blocks. Use null when unknown.
- status: "diagnosed" with a real fault_type and at least one candidate; or "no_fault" with \
fault_type "no_fault" and no candidates; or "escalate" if evidence is contradictory.
- recommended_actions must be minimal, targeted and require approval. Never propose reboots, \
flushing all firewall rules, or disabling OSPF/BGP.

Answer with ONE JSON object and nothing else:
{{"status": "...", "fault_type": "...",
 "candidates": [{{"node": "...", "interface": null, "confidence": 0.9, "reason": "..."}}],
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


def _read(session: ToolSession, tool: str, **args: Any) -> dict[str, Any]:
    result = session.call(tool, **args)
    if "error" in result:
        raise RuntimeError(f"Cannot collect {tool}({args}): {result['error']}")
    return _strip(result, "remaining_tool_calls")


def collect_snapshot_sections(session: ToolSession) -> list[tuple[str, Any]]:
    """Nine fixed reads, independent of the incident: topology, r1's six tables, h1->h4 probes."""
    sections: list[tuple[str, Any]] = [
        ("TOPOLOGY", _strip(_read(session, "get_topology"), "topology_file_exists"))
    ]
    for title, tool in (
        ("INTERFACES", "get_interface_status"),
        ("OSPF_NEIGHBORS", "get_ospf_neighbors"),
        ("OSPF_INTERFACES", "get_ospf_interface"),
        ("BGP_SUMMARY", "get_bgp_summary"),
        ("ROUTES", "get_routes"),
        ("ACL", "get_acl"),
    ):
        res = _read(session, tool, device=SAMPLE_DEVICE)
        sections.append((title, {SAMPLE_DEVICE: _strip(res, "device", "collected_at", "mode")}))
    src, dst = SAMPLE_PROBE
    for tool in ("ping", "traceroute"):
        res = _read(session, tool, src=src, dst=dst)
        sections.append((tool.upper(), {f"{src}->{dst}": _strip(res, "raw", "src", "dst")}))
    return sections


def log_page_offsets(total: int) -> list[int]:
    """All pages if they fit in LOG_PAGES, else page 0 plus pages evenly spaced to the end."""
    pages = (total + LOG_PAGE - 1) // LOG_PAGE
    if pages <= LOG_PAGES:
        return list(range(0, total, LOG_PAGE))
    last = total - LOG_PAGE
    return [0] + [round(i * last / (LOG_PAGES - 1)) for i in range(1, LOG_PAGES)]


def collect_logs(session: ToolSession) -> tuple[list[dict[str, Any]], int]:
    """Read the fixed log sample; return (entries, total lines at this noise level)."""
    first = _read(session, "search_logs", limit=LOG_PAGE, offset=0)
    total = int(first.get("total_matched", 0))
    entries = list(first.get("entries", []))
    for offset in log_page_offsets(total)[1:]:
        page = _read(session, "search_logs", limit=LOG_PAGE, offset=offset)
        entries.extend(page.get("entries", []))
    return entries, total


def _log_line(e: dict[str, Any], reference: datetime | None) -> str:
    seconds = offset_seconds(e.get("timestamp"), reference)
    offset = f"{seconds:+.3f}s" if seconds is not None else "unknown"
    return (
        f"{e.get('evidence_id')} {offset} {e.get('device')} {e.get('daemon')} "
        f"{e.get('severity')} {e.get('message')}"
    )


def select_logs(
    entries: list[dict[str, Any]], alert: dict[str, Any], token_budget: int
) -> tuple[list[dict[str, Any]], int]:
    """Keep the highest-priority lines that fit the budget; return them in chronological order."""
    alert_ts = parse_timestamp(alert.get("timestamp", ""))
    start_ts = parse_timestamp(alert.get("window_start", ""))
    anchor = start_ts + (alert_ts - start_ts) / 2 if alert_ts and start_ts else alert_ts

    def priority(e: dict[str, Any]) -> tuple[int, float]:
        ts = parse_timestamp(e.get("timestamp", ""))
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
    """B1 (fixed telemetry sample + logs) or B1-log (log sample only) in a single LLM call."""

    agent_version = "single-shot-relative-v1"

    def __init__(self, logs_only: bool, client: ChatClient | None = None) -> None:
        self.logs_only = logs_only
        self.name = "B1-log" if logs_only else "B1"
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
        session = ctx.session
        system = build_system_prompt()
        parts: list[str] = []
        observed: set[str] = set()
        if not self.logs_only:
            parts.append(f"## ALERT\n{_compact(public_observation(diagnostic_alert(ctx.alert)))}")
            for title, payload in collect_snapshot_sections(session):
                payload = public_observation(payload)
                observed |= extract_evidence_ids(payload)
                parts.append(f"## {title}\n{_compact(payload)}")

        # The runner strips capture times from ctx.alert. Read them only for local ranking and
        # relative offsets, never serialize the raw Replay alert.
        timing = alert_timing(ctx)
        reference = parse_timestamp(timing.get("timestamp", ""))
        entries, total = collect_logs(session)
        base_tokens = count_tokens(system) + count_tokens("\n\n".join(parts))
        budget = max(0, self.max_prompt_tokens - base_tokens - PROMPT_MARGIN_TOKENS)
        kept, dropped = select_logs(entries, timing, budget)
        observed |= {e["evidence_id"] for e in kept if e.get("evidence_id")}
        header = (
            f"## LOGS ({len(kept)} of {total} lines"
            + (
                f"; a fixed sample of {len(entries)} lines, the rest were not read"
                if total > len(entries)
                else ""
            )
            + (f"; {dropped} lines omitted for the context limit" if dropped else "")
            + "; format: evidence_id offset_from_alert device daemon severity message)"
        )
        parts.append(header + "\n" + "\n".join(_log_line(e, reference) for e in kept))

        user = "\n\n".join(parts)
        meta: dict[str, Any] = {
            "system": self.name,
            "noise_level": ctx.noise_level,
            "input_mode": "logs_only" if self.logs_only else "sampled",
            "log_lines_total": total,
            "log_lines_read": len(entries),
            "log_lines_kept": len(kept),
            "log_lines_dropped": dropped,
            "prompt_tokens_estimate": count_tokens(system) + count_tokens(user),
        }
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
            visible_evidence_ids=observed,
            metadata=meta,
        )
