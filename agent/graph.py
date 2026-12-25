"""A2 — the proposed ReAct agent (LangGraph + DeepSeek).

Loop: the LLM thinks and calls tools (Thought -> Action), the tool results come back as
observations, and the loop repeats until the LLM calls ``submit_diagnosis`` with a JSON object
that matches ``tools.schemas.Diagnosis``.

Graph::

    START -> agent --(tool calls)--> act --(diagnosis accepted)--> END
               ^  \\--(plain text)--> nudge          |
               |__________________________________/ (otherwise back to agent)

Guards (all counted in the run metadata):

* the shared ``ToolSession`` caps network tool calls at ``MAX_TOOL_CALLS`` (15);
* at most ``max_llm_turns`` LLM calls, ``max_nudges`` reminders to use a tool, and
  ``max_submit_attempts`` invalid final answers (each one is returned to the model with the
  validation error so it can fix it);
* a verifier checks every valid answer before accepting it: each cited evidence ID must have
  appeared in this session's tool results, and the fault type must fit the root-cause node
  (``link_down_remote`` only on sw1, ``link_down_local`` only on a router). Failures go back to
  the model like schema errors. Unresolved cases escalate, with no guessed diagnosis.
  A submission must be the only call in its turn.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import ValidationError

from agent.llm import LLMConfig, as_fatal_error, make_chat_model
from agent.prompts import (
    FINAL_TOOL,
    NUDGE_NO_TOOL,
    build_system_prompt,
    build_user_prompt,
)
from baselines.base import DiagnosisSystem, IncidentContext, SystemOutput
from datagen.alert_gen import diagnostic_alert
from tools.backend_base import BASELINE_TOPOLOGY, VALID_ROUTERS, extract_evidence_ids
from tools.network_tools import as_langchain_tools
from tools.schemas import Diagnosis, is_valid_evidence_id

TRANSCRIPT_TEXT_LIMIT = 800
PORTS = {link[end] for link in BASELINE_TOPOLOGY["links"] for end in ("a", "b")}
_PRIVATE = frozenset(
    {
        "incident_id",
        "timestamp",
        "collected_at",
        "window_start",
        "window_end",
        "mode",
        "topology_file_exists",
        "noise_seed",
        "real_log_count",
        "scenario_key",
        "raw",
        "rx_packets",
        "tx_packets",
        "msg_rcvd",
        "msg_sent",
        "peer_uptime",
        "ground_truth",
        "root_cause_node",
        "root_cause_interface",
        "label",
        "labels",
        "metadata",
        "fault_type",
        "noise_level",
        "noise_generator_version",
        "alert_generator_version",
        "fault_params",
        "remediation_rubric",
        "labels_index",
        "source_path",
        "path_on_disk",
    }
)


def public_observation(value: Any) -> Any:
    """Expose network observations without capture metadata, raw dumps or backend errors."""
    if isinstance(value, list):
        return [public_observation(item) for item in value]
    if not isinstance(value, dict):
        return value
    if "error" in value:
        if value.get("budget_exhausted"):
            return {"error": "Tool budget exhausted. Submit now."}
        message = str(value["error"])
        for prefix in ("Invalid arguments", "Unknown tool"):
            if message.startswith(prefix):
                return {"error": prefix + ". Check the tool schema."}
        return {"error": "Check failed. Verify arguments or try another tool."}
    return {k: public_observation(v) for k, v in value.items() if k not in _PRIVATE}


def invalid_citations(args: dict[str, Any], observed: set[str]) -> list[str]:
    """Audit citations before validation, including malformed or mixed submissions."""

    def rows(key: str):
        value = args.get(key)
        return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []

    ids = [e["evidence_id"] for e in rows("evidence") if "evidence_id" in e]
    for hypothesis in rows("ruled_out"):
        values = hypothesis.get("evidence_ids", [])
        ids.extend(values if isinstance(values, list) else [values])
    return sorted({str(i)[:160] for i in ids if not is_valid_evidence_id(i) or i not in observed})


def fault_node_problems(diagnosis: Diagnosis) -> list[str]:
    """Fault types whose definition fixes the kind of root-cause node."""
    if diagnosis.status != "diagnosed":
        return []
    top1 = diagnosis.top1_node
    if diagnosis.fault_type == "link_down_remote" and top1 != "sw1":
        return [
            f"link_down_remote means a port of sw1 is down (root-cause node sw1), but your top "
            f"candidate is {top1}. A router interface that is administratively down is "
            "link_down_local on that router."
        ]
    if diagnosis.fault_type == "link_down_local" and top1 not in VALID_ROUTERS:
        return [
            f"link_down_local is an interface of a router that is administratively down, but "
            f"your top candidate is {top1}. A down port of sw1 is link_down_remote."
        ]
    return []


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


@dataclass
class _Run:
    """Mutable bookkeeping for one incident."""

    diagnosis: Diagnosis | None = None
    llm_turns: int = 0
    nudges: int = 0
    invalid_submits: int = 0
    verifier_rejections: int = 0
    visible: set[str] = field(default_factory=set)
    citation_errors: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    stop_reason: str = ""
    transcript: list[dict[str, Any]] = field(default_factory=list)


def _submit_tool() -> StructuredTool:
    def submit_diagnosis(**_: Any) -> str:  # never executed: the graph validates the call itself
        return "accepted"

    return StructuredTool.from_function(
        func=submit_diagnosis,
        name=FINAL_TOOL,
        description=(
            "Submit the final diagnosis and end the investigation. Call it exactly once, alone, "
            "after gathering evidence."
        ),
        args_schema=Diagnosis,
    )


class ReActAgent(DiagnosisSystem):
    """A2: LangGraph ReAct agent over the 10 read-only tools."""

    name = "A2"
    agent_version = "react-verified-v1"

    def __init__(
        self,
        llm: Any | None = None,
        max_llm_turns: int = 25,
        max_nudges: int = 2,
        max_submit_attempts: int = 3,
    ) -> None:
        self._llm = llm
        self.max_llm_turns = max_llm_turns
        self.max_nudges = max_nudges
        self.max_submit_attempts = max_submit_attempts

    @property
    def llm(self) -> Any:
        if self._llm is None:
            self._llm = make_chat_model(LLMConfig.from_env())
        return self._llm

    def prepare(self) -> None:
        _ = self.llm  # raises FatalSystemError when the API key is missing

    # ------------------------------------------------------------------ graph

    def _build_graph(self, ctx: IncidentContext, run: _Run) -> Any:
        session = ctx.session
        net_tools = {t.name: t for t in as_langchain_tools(session)}
        model = self.llm.bind_tools([*net_tools.values(), _submit_tool()])
        model_name = getattr(self.llm, "model_name", "") or getattr(self.llm, "model", "")

        def agent(state: AgentState) -> dict[str, Any]:
            run.llm_turns += 1
            try:
                reply = model.invoke(state["messages"])
            except Exception as exc:
                fatal = as_fatal_error(exc, model_name)
                if fatal:
                    raise fatal from exc
                raise
            usage = getattr(reply, "usage_metadata", None) or {}
            run.prompt_tokens += usage.get("input_tokens", 0) or 0
            run.completion_tokens += usage.get("output_tokens", 0) or 0
            run.transcript.append(
                {
                    "turn": run.llm_turns,
                    "thought": str(reply.content)[:TRANSCRIPT_TEXT_LIMIT],
                    "tool_calls": [
                        {"name": c["name"], "args": c["args"]} for c in reply.tool_calls
                    ],
                }
            )
            return {"messages": [reply]}

        def act(state: AgentState) -> dict[str, Any]:
            last = state["messages"][-1]
            assert isinstance(last, AIMessage)
            calls = last.tool_calls
            submissions = [c for c in calls if c["name"] == FINAL_TOOL]
            malformed = last.invalid_tool_calls
            if submissions or any(c["name"] == FINAL_TOOL for c in malformed):
                # Never use a result requested in this same turn to validate the answer.
                invalid = []
                for call in submissions:
                    bad = invalid_citations(call["args"], run.visible)
                    if bad:
                        run.citation_errors.append({"turn": run.llm_turns, "ids": bad})
                    invalid.extend(bad)
                if len(calls) != 1 or malformed:
                    run.invalid_submits += 1
                    run.verifier_rejections += 1
                    return {
                        "messages": [
                            ToolMessage(
                                "Batch rejected. Submit alone with valid JSON. No checks were run.",
                                tool_call_id=c["id"] or "",
                            )
                            for c in [*calls, *malformed]
                        ]
                    }
                return {"messages": [self._handle_submit(submissions[0], run, invalid)]}

            results: list[ToolMessage] = []
            for call in calls:
                if call["name"] in net_tools:
                    out = net_tools[call["name"]].invoke({**call, "type": "tool_call"})
                    payload = json.loads(out.content)
                else:
                    payload = session.call_raw(call["name"], call["args"])
                visible = public_observation(payload)
                run.visible.update(extract_evidence_ids(visible) & session.observed_evidence_ids)
                results.append(
                    ToolMessage(json.dumps(visible, ensure_ascii=False), tool_call_id=call["id"])
                )
            # LangChain separates malformed JSON from valid calls. Account for each
            # failed check and answer every tool ID before the next model turn.
            for broken in malformed:
                payload = session.call_raw(broken["name"] or "unknown", None)
                results.append(
                    ToolMessage(
                        json.dumps(public_observation(payload)), tool_call_id=broken["id"] or ""
                    )
                )
            return {"messages": results}

        def nudge(state: AgentState) -> dict[str, Any]:
            run.nudges += 1
            return {"messages": [HumanMessage(NUDGE_NO_TOOL)]}

        def after_agent(state: AgentState) -> str:
            last = state["messages"][-1]
            if isinstance(last, AIMessage) and (last.tool_calls or last.invalid_tool_calls):
                return "act"
            if run.nudges >= self.max_nudges or run.llm_turns >= self.max_llm_turns:
                run.stop_reason = "no tool call after reminders"
                return END
            return "nudge"

        def after_act(state: AgentState) -> str:
            if run.diagnosis is not None:
                run.stop_reason = "submitted"
                return END
            if run.invalid_submits >= self.max_submit_attempts:
                run.stop_reason = "too many invalid diagnoses"
                return END
            if run.llm_turns >= self.max_llm_turns:
                run.stop_reason = "LLM turn limit reached"
                return END
            return "agent"

        graph = StateGraph(AgentState)
        graph.add_node("agent", agent)
        graph.add_node("act", act)
        graph.add_node("nudge", nudge)
        graph.add_edge(START, "agent")
        graph.add_conditional_edges("agent", after_agent, ["act", "nudge", END])
        graph.add_conditional_edges("act", after_act, ["agent", END])
        graph.add_edge("nudge", "agent")
        return graph.compile()

    def _handle_submit(self, call: dict[str, Any], run: _Run, invalid: list[str]) -> ToolMessage:
        if run.diagnosis is not None:
            return ToolMessage("Diagnosis already accepted.", tool_call_id=call["id"])
        try:
            diagnosis = Diagnosis.model_validate(call.get("args") or {})
        except ValidationError as exc:
            run.invalid_submits += 1
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'diagnosis'}: {e['msg']}"
                for e in exc.errors()
            )
            return ToolMessage(
                f"Invalid diagnosis, fix it and call {FINAL_TOOL} again: {problems}",
                tool_call_id=call["id"],
            )

        problems = fault_node_problems(diagnosis)
        if invalid:
            problems.append(f"Invalid or unseen evidence IDs: {invalid}. Use exact observed IDs.")
        if diagnosis.status != "escalate" and not diagnosis.evidence:
            problems.append("Gather and cite primary evidence or escalate.")
        if diagnosis.status == "no_fault" and diagnosis.candidates:
            problems.append("A healthy network has no candidates.")
        if len(diagnosis.candidates) > 3:
            problems.append("Submit at most three candidates.")
        for candidate in diagnosis.candidates:
            if candidate.node == "none":
                problems.append("A candidate must be an actual device.")
            if candidate.interface is not None and (
                f"{candidate.node}:{candidate.interface}" not in PORTS
            ):
                problems.append("Choose a local port on the candidate device or use null.")
        if any(
            action.get("requires_approval") is not True
            for action in call["args"].get("recommended_actions", [])
        ):
            problems.append("Every recommended action requires explicit requires_approval=true.")
        if problems:
            run.invalid_submits += 1
            run.verifier_rejections += 1
            return ToolMessage(
                "Diagnosis rejected by the verifier. " + " ".join(problems), tool_call_id=call["id"]
            )
        run.diagnosis = diagnosis
        return ToolMessage("Diagnosis accepted.", tool_call_id=call["id"])

    # ------------------------------------------------------------------ run

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        run = _Run()
        graph = self._build_graph(ctx, run)
        messages = [
            SystemMessage(build_system_prompt(ctx.session.max_calls)),
            HumanMessage(build_user_prompt(public_observation(diagnostic_alert(ctx.alert)))),
        ]
        graph.invoke(
            {"messages": messages},
            config={"recursion_limit": 3 * self.max_llm_turns + 10},
        )
        metadata = {
            "system": self.name,
            "noise_level": ctx.noise_level,
            "stop_reason": run.stop_reason,
            "llm_turns": run.llm_turns,
            "nudges": run.nudges,
            "invalid_submits": run.invalid_submits,
            "verifier_rejections": run.verifier_rejections,
            "agent_version": self.agent_version,
            "invalid_citation_attempts": len(run.citation_errors),
            "citation_errors": run.citation_errors,
            "tool_calls": ctx.session.tool_calls,
            "transcript": run.transcript,
        }
        if run.diagnosis is None:
            # Placeholder required by Diagnosis. The evaluator uses status first.
            run.diagnosis = Diagnosis(status="escalate", fault_type="no_fault")
        return SystemOutput(
            run.diagnosis,
            prompt_tokens=run.prompt_tokens,
            completion_tokens=run.completion_tokens,
            metadata=metadata,
            visible_evidence_ids=run.visible,
        )
