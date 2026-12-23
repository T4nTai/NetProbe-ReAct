"""B1 / B1-log — single-shot LLM baselines.

The LLM gets everything at once in ONE prompt and answers in ONE call (plus at most one repair
call if its JSON is invalid). No ReAct loop, no tool choice.

* **B1**: alert + topology/design baseline + every snapshot (interfaces, OSPF, BGP, routes, ACL)
  + every host-to-host ping/traceroute + logs at the run's noise level.
* **B1-log**: only the logs, with the same static lab context and diagnosis schema.
  Alert observations can contain probe measurements and are excluded.

Full-input runs count backend reads separately. The comparison arm samples a fixed subset
through ToolSession within 15 calls. Only evidence actually shown in the prompt counts.

Context policy for both systems (N2 ~ 5000 lines may not fit): logs are added until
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
from tools.backend_base import extract_evidence_ids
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

CANDIDATE_RULE = """Include "interface" in every candidate. Give the bare local port name
on that candidate node when the observations identify it, including via a unique link in the
provided topology. For link and OSPF faults use the affected local port. For BGP faults use
the local peering port. Check the link direction. Never copy a neighbor's port, guess a port,
or leave the port only in the reason. Use JSON null for unknown or device-wide causes
(including forwarding ACLs). The example port is a placeholder."""
CANDIDATE_EXAMPLE = '{"node":"...","interface":"ethN","confidence":0.9,"reason":"..."}'

SYSTEM_PROMPT = """You are a network operations engineer diagnosing ONE incident in a lab \
network (FRRouting routers r1-r5 in OSPF area 0 / AS 65001, eBGP r1<->isp AS 65100, Linux \
bridge switch sw1 joining r1/r2/r3, hosts h1-h4).

Use only the supplied incident data. If only LOGS are provided, no other measurements \
are available. Missing measurements do not imply a healthy network. When TOPOLOGY is \
provided, use its design_invariants as the baseline.

Exactly one of these fault types is present (or none):
{fault_list}

Rules:
- Pick the single most likely root cause. The root-cause node is the device whose own \
configuration or port is wrong, not a neighbour that only shows symptoms.
- Cite only evidence_id values that appear verbatim in the data. Never invent IDs.
- candidates: up to 3 nodes, sorted by confidence (0..1, highest first). Node names: \
r1 r2 r3 r4 r5 isp sw1 h1 h2 h3 h4.
- {candidate_rule}
- status: "diagnosed" with a real fault_type and at least one candidate; or "no_fault" with \
fault_type "no_fault" and no candidates; or "escalate" if evidence is insufficient or contradictory.
- recommended_actions must be minimal, targeted and require approval. Never propose reboots, \
flushing all firewall rules, or disabling OSPF/BGP.

Answer with ONE JSON object and nothing else:
{{"status": "...", "fault_type": "...",
 "candidates": [{candidate_example}],
 "evidence": [{{"evidence_id": "...", "summary": "..."}}],
 "ruled_out": [{{"hypothesis": "...", "reason": "...", "evidence_ids": ["..."]}}],
 "recommended_actions": [{{"action": "...", "target_node": "...", "risk_level": "low", \
"requires_approval": true}}]}}"""


def build_system_prompt() -> str:
    fault_list = "\n".join(f"- {ft}: {FAULT_DESCRIPTIONS[ft]}" for ft in FAULT_TYPES)
    return SYSTEM_PROMPT.format(
        fault_list=fault_list, candidate_rule=CANDIDATE_RULE, candidate_example=CANDIDATE_EXAMPLE
    )


def _compact(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _strip(data: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k not in keys}


def _parse_ts(ts: str) -> datetime | None:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


class _Reader:
    """One fixed read plan per prompt. The comparison plan only uses ToolSession."""

    def __init__(self, ctx: IncidentContext, budgeted: bool):
        self.session = ctx.session
        self.budgeted = budgeted
        self.preload_calls = 0

    def read(self, tool: str, **args: Any) -> dict[str, Any]:
        if self.budgeted:
            result = self.session.call(tool, **args)
        else:
            self.preload_calls += 1
            result = getattr(self.session.backend, tool)(**args)
        if "error" in result:
            raise RuntimeError(f"Cannot collect {tool}: {result['error']}")
        return _strip(result, "remaining_tool_calls")


def collect_snapshot_sections(reader: _Reader) -> list[tuple[str, Any]]:
    """Default: full dump. Comparison: nine fixed queries, independent of incident and label."""
    sections: list[tuple[str, Any]] = [
        ("TOPOLOGY", _strip(reader.read("get_topology"), "topology_file_exists"))
    ]
    for title, tool, devices in (
        ("INTERFACES", "get_interface_status", DEVICES),
        ("OSPF_NEIGHBORS", "get_ospf_neighbors", OSPF_ROUTERS),
        ("OSPF_INTERFACES", "get_ospf_interface", OSPF_ROUTERS),
        ("BGP_SUMMARY", "get_bgp_summary", ("r1", "isp")),
        ("ROUTES", "get_routes", ROUTERS),
        ("ACL", "get_acl", ACL_DEVICES),
    ):
        payload = {}
        for dev in ("r1",) if reader.budgeted else devices:
            res = reader.read(tool, device=dev)
            payload[dev] = _strip(res, "device", "collected_at", "mode")
        sections.append((title, payload))

    pairs = [(src, dst) for src in HOSTS for dst in HOSTS if src != dst]
    if reader.budgeted:
        pairs = [("h1", "h4")]
    for tool in ("ping", "traceroute"):
        probes = {}
        for src, dst in pairs:
            result = reader.read(tool, src=src, dst=dst)
            probes[f"{src}->{dst}"] = _strip(result, "raw", "src", "dst")
        sections.append((tool.upper(), probes))
    return sections


def collect_logs(reader: _Reader) -> tuple[list[dict[str, Any]], int]:
    """Sample up to six evenly spaced pages in comparison mode, identically for both arms."""

    def page(offset: int) -> tuple[list[dict[str, Any]], int]:
        response = reader.read("search_logs", limit=LOG_PAGE, offset=offset)
        rows, total = response["entries"], response["total_matched"]
        if (
            not rows
            or len(rows) != response["returned"]
            or len(rows) != min(LOG_PAGE, total - offset)
        ):
            raise RuntimeError(f"Missing or incomplete logs at offset {offset}")
        return rows, total

    first, total = page(0)
    entries = list(first)
    num_pages = (total + LOG_PAGE - 1) // LOG_PAGE
    if reader.budgeted and num_pages > 6:
        offsets = [round(i * (total - LOG_PAGE) / 5) for i in range(1, 6)]
    else:
        offsets = range(LOG_PAGE, total, LOG_PAGE)
    for offset in offsets:
        rows, matched = page(offset)
        if matched != total:
            raise RuntimeError("Log count changed during collection")
        entries.extend(rows)
    return entries, total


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
    """B1 (all telemetry) or B1-log (logs only) in a single LLM call."""

    protocol = "single-shot-v2"
    context = ""

    def __init__(
        self, logs_only: bool, client: ChatClient | None = None, *, budgeted: bool = False
    ) -> None:
        self.logs_only = logs_only
        self.budgeted = budgeted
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
        backend = ctx.session.backend
        system = self.context + build_system_prompt()
        reader = _Reader(ctx, self.budgeted)
        parts = []
        observed: set[str] = set()
        if not self.logs_only:
            parts.append(f"## ALERT\n{_compact(diagnostic_alert(ctx.alert))}")
            for title, payload in collect_snapshot_sections(reader):
                observed |= extract_evidence_ids(payload)
                parts.append(f"## {title}\n{_compact(payload)}")

        # Only relative offsets reach the model. Never serialize the raw Replay alert.
        timing = backend.get_alert() if isinstance(backend, ReplayBackend) else ctx.alert
        reference = _parse_ts(timing.get("timestamp", ""))
        entries, total = collect_logs(reader)
        base_tokens = count_tokens(system) + count_tokens("\n\n".join(parts))
        budget = max(0, self.max_prompt_tokens - base_tokens - PROMPT_MARGIN_TOKENS)
        kept, dropped = select_logs(entries, timing, budget)
        if entries and not kept:
            raise ValueError(f"{self.name}: LLM_MAX_PROMPT_TOKENS leaves no room for logs")
        observed |= {e["evidence_id"] for e in kept if e.get("evidence_id")}
        header = (
            f"## LOGS ({len(kept)} of {total} lines"
            + (f"; {total - len(entries)} outside sampled pages" if total > len(entries) else "")
            + (f"; {dropped} lines omitted for context limit" if dropped else "")
            + "; format: evidence_id offset_from_alert device daemon severity message)"
        )
        parts.append(header + "\n" + "\n".join(_log_line(e, reference) for e in kept))

        user = "\n\n".join(parts)
        estimate = count_tokens(system) + count_tokens(user)
        if estimate > self.max_prompt_tokens:
            raise ValueError(f"{self.name}: prompt exceeds LLM_MAX_PROMPT_TOKENS")
        meta = {
            "system": self.name,
            "noise_level": ctx.noise_level,
            "input_version": 2,
            "input_mode": "logs_only" if self.logs_only else "sampled" if self.budgeted else "full",
            "budgeted": self.budgeted,
            "preload_calls": reader.preload_calls,
            "log_lines_total": total,
            "log_lines_read": len(entries),
            "log_lines_unsampled": total - len(entries),
            "log_lines_kept": len(kept),
            "log_lines_dropped": dropped,
            "prompt_tokens_estimate": estimate,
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
            extra_observed_ids=observed,
            prompt_only=True,
            preload_calls=meta["preload_calls"],
            metadata=meta,
        )
