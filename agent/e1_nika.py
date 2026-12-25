"""E1 — NIKA-ReAct, re-implemented on this project's data (external baseline).

Reference: the LangGraph ReAct baseline of NIKA (arXiv 2512.16381, "A Network Arena for
Benchmarking AI Agents on Network Troubleshooting"), code at https://github.com/sands-lab/nika
(MIT licence), files ``src/agent/byo/langgraph/react_agent.py``, ``phases/diagnosis.py``,
``phases/submission.py``, ``middleware.py`` and ``src/agent/utils/template.py`` (main @ bb45920,
read 2026-12-19).

What is kept from NIKA:

* **Two phases.** A diagnosis phase (free ReAct loop over the tools, NIKA's diagnosis system
  prompt, ending with a free-text report) and a separate submission phase that only sees that
  report plus a frozen context (fault ontology + resource list) and must call
  ``submit(is_anomaly, root_causes=[{resource_id, fault_type}])``.
* NIKA's prompts, its ``max_steps`` of 20 LLM calls per phase, its re-prompt when a turn ends
  without a tool call because the output was cut off or empty (max 2), and its submit rules
  (healthy = ``is_anomaly=false`` with no causes, IDs must come from the context, duplicates
  rejected, at most 5 rejected submits).
* No mitigation and no evidence citations: NIKA's submission has neither.

What follows this project's fairness protocol (proposal §4.3) instead of NIKA's defaults:

* Same model, temperature 0, the same 10 read-only tools, the same 15-call tool budget and the
  same lab context block (design baseline + fault types) as A2. NIKA's MCP tools, its
  100-request budget and its 10,000-character tool-output truncation are not reproduced.
* NIKA's first user turn is built outside the agent code and is not public; the alert is used.
* NIKA's detection / localization / RCA are scoring levels on the submission, not agent stages;
  ``eval/evaluator.py`` already reports them.

The set-based submission is mapped onto ``Diagnosis``: ``fault_type`` of the first root cause,
candidates in submission order with confidence 1, 1/2, 1/3. Consequently E1 has no evidence
recall and no remediation by design.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

from agent.llm import LLMConfig, as_fatal_error, make_chat_model
from agent.prompts import FAULT_DESCRIPTIONS, lab_context
from baselines.base import DiagnosisSystem, IncidentContext, SystemOutput
from baselines.observations import alert_timing, parse_timestamp, public_observation
from datagen.alert_gen import diagnostic_alert
from tools.network_tools import as_langchain_tools
from tools.schemas import Diagnosis

# --- NIKA prompts (src/agent/utils/template.py, MIT licence) -------------------------------

NIKA_DIAGNOSIS_PROMPT = """You are a network troubleshooting expert.
Focus on (1) detecting if there is an anomaly, (2) localizing the faulty devices, and \
(3) identifying the root cause.
Basic requirements:
- Use the provided MCP tools to gather necessary information.
- Do not provide mitigation unless explicitly required.
- Rely only on the MCP tools available to you; do not execute arbitrary shell commands."""

NIKA_SUBMIT_PROMPT = """You are an expert network engineer. Your task is to submit the final \
diagnosis for this network problem.
Call submit() with is_anomaly and root_causes as [{resource_id, fault_type}, ...] chosen from \
that supplied context.
For a healthy case submit is_anomaly=false with root_causes=[].
If submit is rejected, fix the arguments and call submit again. After a final rejection \
(consecutive reject limit), stop.
Do not replace submit() with plain-text JSON. After one successful submit, stop.
Rely only on the MCP tools available to you; do not execute arbitrary shell commands."""

NIKA_TRUNCATION_NUDGE = (
    "Your previous response ended (or was cut off at the output token limit) before it produced "
    "a tool call or a final answer. Reason more briefly, then either call the next tool or give "
    "your final answer."
)

MAX_STEPS = 20  # NIKA default: LLM calls per phase
MAX_TRUNCATION_RETRIES = 2  # NIKA middleware.py
SUBMIT_REJECT_LIMIT = 5  # NIKA agent.submit_reject_limit fallback
RESOURCES = ("r1", "r2", "r3", "r4", "r5", "isp", "sw1", "h1", "h2", "h3", "h4")
FAULT_ONTOLOGY = {ft: d for ft, d in FAULT_DESCRIPTIONS.items() if ft != "no_fault"}


class RootCause(BaseModel):
    resource_id: str = Field(description="Exact resource id from the supplied context.")
    fault_type: str = Field(description="Exact fault type id from the supplied ontology.")


class SubmitArgs(BaseModel):
    is_anomaly: bool = Field(description="True if the network has a fault.")
    root_causes: list[RootCause] | None = Field(
        default=None, description="Faulty (resource_id, fault_type) pairs; [] when healthy."
    )


class _State(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


@dataclass
class _Run:
    llm_calls: dict[str, int] = field(default_factory=lambda: {"diagnosis": 0, "submission": 0})
    truncation_retries: int = 0
    submit_rejects: int = 0
    submission: SubmitArgs | None = None
    report: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    transcript: list[dict[str, Any]] = field(default_factory=list)


def check_submission(args: dict[str, Any]) -> tuple[SubmitArgs | None, str]:
    """Validate a submit() call with NIKA's rules. Returns (submission, message)."""
    try:
        sub = SubmitArgs.model_validate(args)
    except Exception as exc:  # noqa: BLE001 - any schema problem is a rejection
        return None, f"Submission rejected: invalid arguments ({exc})"
    causes = sub.root_causes or []
    if not sub.is_anomaly and causes:
        return None, "Submission rejected: is_anomaly=false requires root_causes=[]."
    if sub.is_anomaly and not causes:
        return None, "Submission rejected: is_anomaly=true requires at least one root cause."
    pairs = [(c.resource_id, c.fault_type) for c in causes]
    unknown = [r for r, _ in pairs if r not in RESOURCES] + [
        f for _, f in pairs if f not in FAULT_ONTOLOGY
    ]
    if unknown:
        return (
            None,
            f"Submission rejected: unknown resource or fault type ids: {sorted(set(unknown))}",
        )
    if len(set(pairs)) != len(pairs):
        return None, "Submission rejected: duplicate root-cause pairs."
    return sub, "Submission success."


def to_diagnosis(sub: SubmitArgs) -> Diagnosis:
    """Map NIKA's set-based submission onto this project's output schema."""
    if not sub.is_anomaly:
        return Diagnosis(status="no_fault", fault_type="no_fault")
    causes = sub.root_causes or []
    nodes = list(dict.fromkeys(c.resource_id for c in causes))
    return Diagnosis(
        status="diagnosed",
        fault_type=causes[0].fault_type,
        candidates=[
            {"node": n, "confidence": round(1 / rank, 3), "reason": "NIKA submission root cause"}
            for rank, n in enumerate(nodes[:3], start=1)
        ],
    )


class NikaReActAgent(DiagnosisSystem):
    name = "E1"
    agent_version = "nika-relative-v1"

    def __init__(self, llm: Any | None = None, max_steps: int = MAX_STEPS) -> None:
        self._llm = llm
        self.max_steps = max_steps

    @property
    def llm(self) -> Any:
        if self._llm is None:
            self._llm = make_chat_model(LLMConfig.from_env())
        return self._llm

    def prepare(self) -> None:
        _ = self.llm

    # ------------------------------------------------------------------ shared loop

    def _loop(self, phase: str, tools: dict[str, StructuredTool], run: _Run, act: Any) -> Any:
        """A create_agent-style model <-> tools loop with NIKA's step limit and nudges."""
        model = self.llm.bind_tools(list(tools.values()))
        model_name = getattr(self.llm, "model_name", "") or getattr(self.llm, "model", "")

        def agent(state: _State) -> dict[str, Any]:
            run.llm_calls[phase] += 1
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
                    "phase": phase,
                    "step": run.llm_calls[phase],
                    "thought": str(reply.content)[:800],
                    "tool_calls": [
                        {"name": c["name"], "args": c["args"]} for c in reply.tool_calls
                    ],
                }
            )
            return {"messages": [reply]}

        def nudge(state: _State) -> dict[str, Any]:
            run.truncation_retries += 1
            return {"messages": [HumanMessage(NIKA_TRUNCATION_NUDGE)]}

        def after_agent(state: _State) -> str:
            last = state["messages"][-1]
            if isinstance(last, AIMessage) and last.tool_calls:
                return "act"
            finish = (getattr(last, "response_metadata", None) or {}).get("finish_reason")
            cut_off = finish == "length" or not str(last.content).strip()
            if (
                cut_off
                and run.truncation_retries < MAX_TRUNCATION_RETRIES
                and self._has_steps(run, phase)
            ):
                return "nudge"
            return END

        def after_act(state: _State) -> str:
            if phase == "submission" and (
                run.submission is not None or run.submit_rejects >= SUBMIT_REJECT_LIMIT
            ):
                return END
            return "agent" if self._has_steps(run, phase) else END

        graph = StateGraph(_State)
        graph.add_node("agent", agent)
        graph.add_node("act", act)
        graph.add_node("nudge", nudge)
        graph.add_edge(START, "agent")
        graph.add_conditional_edges("agent", after_agent, ["act", "nudge", END])
        graph.add_conditional_edges("act", after_act, ["agent", END])
        graph.add_edge("nudge", "agent")
        return graph.compile()

    def _has_steps(self, run: _Run, phase: str) -> bool:
        return run.llm_calls[phase] < self.max_steps

    # ------------------------------------------------------------------ phases

    def _diagnose_phase(self, ctx: IncidentContext, run: _Run) -> str:
        reference = parse_timestamp(alert_timing(ctx).get("timestamp"))
        net_tools = {t.name: t for t in as_langchain_tools(ctx.session)}

        def act(state: _State) -> dict[str, Any]:
            out = []
            for call in state["messages"][-1].tool_calls:
                tool = net_tools.get(call["name"])
                if tool is None:
                    payload = ctx.session.call_raw(call["name"], call["args"])
                else:
                    response = tool.invoke({**call, "type": "tool_call"})
                    payload = json.loads(response.content)
                visible = public_observation(payload, reference)
                out.append(
                    ToolMessage(json.dumps(visible, ensure_ascii=False), tool_call_id=call["id"])
                )
            return {"messages": out}

        system = (
            f"{NIKA_DIAGNOSIS_PROMPT}\n\n{lab_context()}\n\n"
            f"You have at most {ctx.session.max_calls} tool calls in total."
        )
        user = "Network alert:\n" + json.dumps(
            public_observation(diagnostic_alert(ctx.alert)), ensure_ascii=False, indent=1
        )
        final = self._loop("diagnosis", net_tools, run, act).invoke(
            {"messages": [SystemMessage(system), HumanMessage(user)]},
            config={"recursion_limit": self.max_steps * 5 + 10},
        )
        reports = [
            str(m.content).strip()
            for m in final["messages"]
            if isinstance(m, AIMessage) and str(m.content).strip()
        ]
        if reports:
            return reports[-1]
        return (
            f"ERROR: diagnosis phase reached max_steps ({self.max_steps}) "
            "without an assistant report"
        )

    def _submission_phase(self, report: str, run: _Run) -> None:
        def submit(**_: Any) -> str:  # validated in act()
            return "unused"

        submit_tool = StructuredTool.from_function(
            func=submit,
            name="submit",
            description="Submit the final diagnosis: is_anomaly and root_causes "
            "[{resource_id, fault_type}].",
            args_schema=SubmitArgs,
        )

        def act(state: _State) -> dict[str, Any]:
            out = []
            for call in state["messages"][-1].tool_calls:
                if call["name"] != "submit":
                    msg = f"Unknown tool '{call['name']}'. Only submit() is available."
                elif run.submission is not None:
                    msg = "Submission already accepted."
                else:
                    sub, msg = check_submission(call.get("args") or {})
                    if sub is None:
                        run.submit_rejects += 1
                        if run.submit_rejects >= SUBMIT_REJECT_LIMIT:
                            msg += " Reject limit reached; stop."
                    else:
                        run.submission = sub
                out.append(ToolMessage(msg, tool_call_id=call["id"]))
            return {"messages": out}

        context = {"fault_ontology": FAULT_ONTOLOGY, "resources": list(RESOURCES)}
        user = (
            f"Based on the diagnosis report: {report}\n"
            "Frozen submission context (do not query the network):\n"
            + json.dumps(context, ensure_ascii=False, indent=1)
            + "\nPlease provide the submission. Do not submit if no report is available."
        )
        self._loop("submission", {"submit": submit_tool}, run, act).invoke(
            {"messages": [SystemMessage(NIKA_SUBMIT_PROMPT), HumanMessage(user)]},
            config={"recursion_limit": self.max_steps * 5 + 10},
        )

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        run = _Run()
        run.report = self._diagnose_phase(ctx, run)
        self._submission_phase(run.report, run)
        metadata = {
            "system": self.name,
            "noise_level": ctx.noise_level,
            "llm_calls": run.llm_calls,
            "truncation_retries": run.truncation_retries,
            "submit_rejects": run.submit_rejects,
            "tool_calls": ctx.session.tool_calls,
            "report": run.report[:4000],
            "submission": run.submission.model_dump() if run.submission else None,
            "transcript": run.transcript,
        }
        if run.submission is None:
            # NIKA scores a missing submission as 0; here the runner records it as missing.
            raise RuntimeError(
                "E1 made no valid submission. "
                f"Run details: {json.dumps(metadata, ensure_ascii=False)[:4000]}"
            )
        return SystemOutput(
            to_diagnosis(run.submission),
            prompt_tokens=run.prompt_tokens,
            completion_tokens=run.completion_tokens,
            metadata=metadata,
        )
