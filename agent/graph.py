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
  validation error so it can fix it).

If the agent never produces a valid diagnosis it raises, so the runner records the incident as
missing and the evaluator scores it as wrong (never as a free "no_fault").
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
from tools.network_tools import as_langchain_tools
from tools.schemas import Diagnosis

TRANSCRIPT_TEXT_LIMIT = 800


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


@dataclass
class _Run:
    """Mutable bookkeeping for one incident."""

    diagnosis: Diagnosis | None = None
    llm_turns: int = 0
    nudges: int = 0
    invalid_submits: int = 0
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
            results: list[ToolMessage] = []
            for call in last.tool_calls:
                if call["name"] == FINAL_TOOL:
                    results.append(self._handle_submit(call, run))
                elif call["name"] in net_tools:
                    out = net_tools[call["name"]].invoke({**call, "type": "tool_call"})
                    results.append(out)
                else:
                    payload = session.call(call["name"], **(call.get("args") or {}))
                    results.append(
                        ToolMessage(
                            json.dumps(payload, ensure_ascii=False), tool_call_id=call["id"]
                        )
                    )
            return {"messages": results}

        def nudge(state: AgentState) -> dict[str, Any]:
            run.nudges += 1
            return {"messages": [HumanMessage(NUDGE_NO_TOOL)]}

        def after_agent(state: AgentState) -> str:
            last = state["messages"][-1]
            if isinstance(last, AIMessage) and last.tool_calls:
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

    def _handle_submit(self, call: dict[str, Any], run: _Run) -> ToolMessage:
        if run.diagnosis is not None:
            return ToolMessage("Diagnosis already accepted.", tool_call_id=call["id"])
        try:
            run.diagnosis = Diagnosis.model_validate(call.get("args") or {})
            return ToolMessage("Diagnosis accepted.", tool_call_id=call["id"])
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

    # ------------------------------------------------------------------ run

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        run = _Run()
        graph = self._build_graph(ctx, run)
        messages = [
            SystemMessage(build_system_prompt(ctx.session.max_calls)),
            HumanMessage(build_user_prompt(ctx.alert)),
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
            "tool_calls": ctx.session.tool_calls,
            "transcript": run.transcript,
        }
        if run.diagnosis is None:
            raise RuntimeError(
                f"A2 produced no valid diagnosis ({run.stop_reason}). "
                f"Run details: {json.dumps(metadata, ensure_ascii=False)[:4000]}"
            )
        return SystemOutput(
            run.diagnosis,
            prompt_tokens=run.prompt_tokens,
            completion_tokens=run.completion_tokens,
            metadata=metadata,
        )
