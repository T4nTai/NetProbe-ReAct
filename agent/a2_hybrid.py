"""Isolated A2 experiment. One graph and one budget per incident."""

from __future__ import annotations

import json
import os
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from agent.a2_hybrid_prompt import hybrid_prompt
from agent.a2_native_tools import SUBMIT, NativeClient, bound_tools
from agent.a2_prompt import BATCH, check_observation, compact
from agent.a2_react import MAX_CHECKS, CitationError, Request, validate_final
from agent.llm import count_tokens
from baselines.base import DiagnosisSystem, FatalSystemError, IncidentContext, SystemOutput
from datagen.alert_gen import diagnostic_alert
from tools.backend_base import BASELINE_TOPOLOGY
from tools.schemas import Diagnosis

MAX_ROUNDS = 25
PORTS = {link[end] for link in BASELINE_TOPOLOGY["links"] for end in ("a", "b")}
VARIANTS = {"A2-Native": (0, False), "A2-Native-Nudge": (2, False), "A2-Hybrid": (2, True)}


class State(TypedDict):
    messages: list[dict]
    calls: list[dict]
    final: Diagnosis | None
    errors: list[str]
    nudges: int
    usage: list[tuple[int, int]]
    stop: str


def validate_submission(obj: Any, observed: set[str]) -> Diagnosis:
    answer = validate_final(obj, observed)
    if len(answer.candidates) > 3:
        raise ValueError("Supply at most three candidates.")
    for c in answer.candidates:
        if c.interface is not None and f"{c.node}:{c.interface}" not in PORTS:
            raise ValueError("Use a local data port on the candidate, or null if unknown.")
    return answer


def escalate(reason: str) -> dict:
    return {"final": Diagnosis(status="escalate", fault_type="no_fault"), "stop": reason}


def arguments(call: dict) -> Any:
    try:
        return json.loads(call["function"]["arguments"])
    except (ValueError, TypeError):
        # ToolSession reserves a check before rejecting non-object input.
        return None


def feedback(call: dict, payload: Any) -> dict:
    return {"role": "tool", "tool_call_id": call["id"], "content": compact(payload)}


class A2Hybrid(DiagnosisSystem):
    name = "A2-Hybrid"

    def __init__(self, client=None, *, variant: str = "A2-Hybrid", native: bool = True):
        self.name = variant
        self.nudge_limit, hypotheses = VARIANTS[variant]
        self.native = native
        self.client = client
        self.tools = bound_tools() if native else []
        self.prompt = hybrid_prompt(native, hypotheses)
        self.max_prompt_tokens = int(os.getenv("LLM_MAX_PROMPT_TOKENS", "60000"))

    def prepare(self):
        if self.max_prompt_tokens <= 0:
            raise FatalSystemError("LLM_MAX_PROMPT_TOKENS must be positive")
        if self.client is None:
            self.client = NativeClient.from_env()

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        self.prepare()
        session = ctx.session
        cap = min(MAX_CHECKS, session.max_calls)
        initial = State(
            messages=[
                {"role": "system", "content": self.prompt},
                {"role": "user", "content": compact({"alert": diagnostic_alert(ctx.alert)})},
            ],
            calls=[],
            final=None,
            errors=[],
            nudges=0,
            usage=[],
            stop="",
        )

        def decide(state: State) -> dict:
            if len(state["usage"]) >= MAX_ROUNDS:
                return escalate("round_limit")
            left = max(0, cap - session.tool_calls)
            instruction = (
                f"Remaining checks: {left}. Choose checks or finish."
                if left
                else "No checks left. Submit the diagnosis or escalate now."
            )
            messages = [*state["messages"], {"role": "user", "content": instruction}]
            tools = self.tools if left else self.tools[-1:]
            if count_tokens(compact([messages, tools])) > self.max_prompt_tokens:
                return escalate("context_limit")
            if self.native:
                reply, prompt, completion = self.client.native(messages, tools)
            else:
                result = self.client.complete(messages, json_mode=True)
                reply = {"role": "assistant", "content": result.content}
                prompt, completion = result.prompt_tokens, result.completion_tokens
            update = {"usage": [*state["usage"], (prompt, completion)]}
            history = [*messages, reply]
            calls = reply.get("tool_calls", [])
            if (self.native and not calls) or (not self.native and not reply["content"].strip()):
                if state["nudges"] >= self.nudge_limit:
                    return {**update, **escalate("no_action")}
                hint = "Use the supplied functions." if self.native else "Return JSON."
                history.append(
                    {"role": "user", "content": hint + " Continue investigating or finish."}
                )
                return {**update, "messages": history, "nudges": state["nudges"] + 1}

            try:
                if self.native:
                    ids = [c["id"] for c in calls]
                    if not all(ids) or len(set(ids)) != len(ids):
                        history = messages
                        calls = []
                        raise ValueError("Use unique, nonempty function call IDs.")
                    if any(c["function"]["name"] == SUBMIT for c in calls):
                        if len(calls) != 1:
                            raise ValueError("Submit alone. No checks in this batch were run.")
                        obj = arguments(calls[0])
                    else:
                        if not left:
                            raise ValueError("No checks left. Submit now.")
                        return {**update, "messages": history, "calls": calls}
                else:
                    obj = json.loads(reply["content"])
                    if isinstance(obj, dict) and "checks" in obj:
                        if not left:
                            raise ValueError("No checks left. Submit now.")
                        batch = Request.model_validate(obj)
                        return {
                            **update,
                            "messages": history,
                            "calls": [
                                {"function": {"name": c.tool, "arguments": compact(c.args)}}
                                for c in batch.checks
                            ],
                        }
                final = validate_submission(obj, session.observed_evidence_ids)
                return {**update, "final": final, "stop": "model"}
            except ValueError as exc:
                code = "citation" if isinstance(exc, CitationError) else "contract"
                hint = str(exc)
                if isinstance(exc, ValidationError):
                    err = exc.errors(include_input=False, include_url=False)[0]
                    code = "schema:" + err["type"]
                    hint = f"Invalid {err['loc']}: {err['msg']}"
                update["errors"] = [*state["errors"], code]
                if state["errors"]:
                    return {**update, **escalate("invalid_reply")}
                hint += " Correct this once."
                if calls:
                    history.extend(feedback(c, {"error": hint}) for c in calls)
                else:
                    history.append({"role": "user", "content": hint})
                return {**update, "messages": history}

        def observe(state: State) -> dict:
            history = list(state["messages"])
            observations = []
            limit = min(BATCH, cap - session.tool_calls)
            for index, call in enumerate(state["calls"]):
                tool = call["function"]["name"]
                args = arguments(call)
                if index < limit:
                    result = check_observation(tool, session.call_raw(tool, args))
                else:
                    result = {"skipped": "Batch or session limit. Check was not run."}
                if self.native:
                    history.append(feedback(call, result))
                else:
                    observations.append({"check": {"tool": tool, "args": args}, "result": result})
            if not self.native:
                history.append({"role": "user", "content": compact({"observations": observations})})
            return {"messages": history, "calls": []}

        def route(state: State) -> str:
            if state["final"] is not None:
                return END
            return "observe" if state["calls"] else "decide"

        graph = StateGraph(State)
        graph.add_node("decide", decide)
        graph.add_node("observe", observe)
        graph.add_edge(START, "decide")
        graph.add_conditional_edges("decide", route, ["decide", "observe", END])
        graph.add_edge("observe", "decide")
        state = graph.compile().invoke(initial, config={"recursion_limit": 2 * MAX_ROUNDS + 3})
        usage = state["usage"]
        return SystemOutput(
            state["final"],
            prompt_tokens=sum(p for p, _ in usage),
            completion_tokens=sum(c for _, c in usage),
            metadata={
                "model": self.client.model,
                "llm_calls": len(usage),
                "usage_by_response": usage,
                "transport": "native" if self.native else "json",
                "nudges": state["nudges"],
                "repair_attempts": int(bool(state["errors"])),
                "validation_errors": state["errors"],
                "stop_reason": state["stop"],
                "tool_budget": cap,
            },
        )
