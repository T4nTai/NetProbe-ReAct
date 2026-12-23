"""A2: adaptive read-only investigation with one LangGraph run per incident."""

from __future__ import annotations

import json
import os
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent.a2_prompt import BATCH, check_observation, compact, system_prompt
from agent.llm import ChatClient, DeepSeekClient, count_tokens
from baselines.base import DiagnosisSystem, FatalSystemError, IncidentContext, SystemOutput
from datagen.alert_gen import diagnostic_alert
from tools.schemas import Diagnosis, is_valid_evidence_id

MAX_CHECKS = 15


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str
    # ToolSession owns argument validation, including malformed arguments.
    args: Any = Field(default_factory=dict)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checks: list[Check] = Field(min_length=1)


class State(TypedDict):
    messages: list[dict[str, str]]
    pending: list[Check]
    final: Diagnosis | None
    errors: list[str]
    rounds: int
    inputs: int
    outputs: int
    stop: str


class CitationError(ValueError):
    """An ID was never observed or does not follow the evidence contract."""


def validate_final(obj: Any, observed: set[str]) -> Diagnosis:
    answer = Diagnosis.model_validate(obj)
    cited = set(answer.cited_evidence_ids)
    for hypothesis in answer.ruled_out:
        cited.update(hypothesis.evidence_ids)
    invalid = sorted(e for e in cited if e not in observed or not is_valid_evidence_id(e))
    if invalid:
        raise CitationError(
            f"Invalid IDs: {compact(invalid)[:512]}. Remove or correct them everywhere, "
            "including ruled_out. Use exact observed IDs only. Empty results have no ID."
        )
    if answer.status != "escalate" and not answer.evidence:
        raise ValueError("Gather and cite primary evidence or escalate.")
    if answer.status == "no_fault" and answer.candidates:
        raise ValueError("Use an empty candidates list for no_fault.")
    if any(c.node == "none" for c in answer.candidates):
        raise ValueError("Only device names are valid candidates.")
    if any(not a.requires_approval for a in answer.recommended_actions):
        raise ValueError("All actions require approval.")
    return answer


def _escalate(reason: str) -> dict[str, Any]:
    # Diagnosis requires a fault_type even for abstentions. Keep status and reason explicit.
    return {"final": Diagnosis(status="escalate", fault_type="no_fault"), "stop": reason}


class A2(DiagnosisSystem):
    name = "A2"

    def __init__(self, client: ChatClient | None = None):
        self._client = client
        self.max_prompt_tokens = int(os.getenv("LLM_MAX_PROMPT_TOKENS", "60000"))
        self.prompt = system_prompt()

    def prepare(self) -> None:
        if self.max_prompt_tokens <= 0:
            raise FatalSystemError("LLM_MAX_PROMPT_TOKENS must be positive")
        if self._client is None:
            self._client = DeepSeekClient.from_env()

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        self.prepare()
        client = self._client
        assert client is not None
        session = ctx.session
        cap = min(MAX_CHECKS, session.max_calls)
        initial = State(
            messages=[
                {"role": "system", "content": self.prompt},
                {"role": "user", "content": compact({"alert": diagnostic_alert(ctx.alert)})},
            ],
            pending=[],
            final=None,
            errors=[],
            rounds=0,
            inputs=0,
            outputs=0,
            stop="",
        )

        def decide(state: State) -> dict[str, Any]:
            left = max(0, cap - session.tool_calls)
            instruction = (
                f"Remaining checks: {left}. Choose checks or finish."
                if left
                else "Budget exhausted. Return the final diagnosis or escalate now."
            )
            messages = [*state["messages"]]
            last = messages[-1]
            messages[-1] = {"role": "user", "content": last["content"] + "\n" + instruction}
            if count_tokens(compact(messages)) > self.max_prompt_tokens:
                return _escalate("context_limit")
            reply = client.complete(messages, json_mode=True)
            update = {
                "inputs": state["inputs"] + reply.prompt_tokens,
                "outputs": state["outputs"] + reply.completion_tokens,
                "rounds": state["rounds"] + 1,
            }
            history = [*messages, {"role": "assistant", "content": reply.content}]
            try:
                obj = json.loads(reply.content)
                if isinstance(obj, dict) and "checks" in obj:
                    batch = Request.model_validate(obj)
                    if not left:
                        raise ValueError("No checks left. Return a diagnosis or escalate.")
                    return {**update, "pending": batch.checks, "messages": history}
                final = validate_final(obj, session.observed_evidence_ids)
                return {**update, "final": final, "stop": "model"}
            except ValueError as exc:
                if isinstance(exc, ValidationError):
                    error = exc.errors(include_input=False, include_url=False)[0]
                    hint = f"Invalid {error['loc']}: {error['msg']}"
                    code = "schema:" + error["type"]
                elif isinstance(exc, json.JSONDecodeError):
                    hint = "Malformed JSON."
                    code = "json"
                else:
                    hint = str(exc)
                    code = "citation" if isinstance(exc, CitationError) else "contract"
                update["errors"] = [*state["errors"], code]
                if state["errors"]:
                    return {**update, **_escalate("invalid_reply")}
                history.append({"role": "user", "content": hint + " Retry once in JSON."})
                return {**update, "messages": history}

        def observe(state: State) -> dict[str, Any]:
            results = []
            limit = min(BATCH, cap - session.tool_calls)
            for check in state["pending"][:limit]:
                result = session.call_raw(check.tool, check.args)
                results.append(
                    {"check": check.model_dump(), "result": check_observation(check.tool, result)}
                )
            payload: dict[str, Any] = {"observations": results}
            if len(state["pending"]) > limit:
                payload["skipped_after_limit"] = len(state["pending"]) - limit
            msg = {"role": "user", "content": compact(payload)}
            return {"messages": [*state["messages"], msg], "pending": []}

        def route(state: State) -> str:
            if state["final"] is not None:
                return END
            return "observe" if state["pending"] else "decide"

        graph = StateGraph(State)
        graph.add_node("decide", decide)
        graph.add_node("observe", observe)
        graph.add_edge(START, "decide")
        graph.add_conditional_edges("decide", route, ["decide", "observe", END])
        graph.add_edge("observe", "decide")
        # At most two nodes per check plus final answer and one repair.
        state = graph.compile().invoke(initial, config={"recursion_limit": 2 * cap + 6})
        return SystemOutput(
            state["final"],
            prompt_tokens=state["inputs"],
            completion_tokens=state["outputs"],
            metadata={
                "model": client.model,
                "llm_calls": state["rounds"],
                "repair_attempts": int(bool(state["errors"])),
                "validation_errors": state["errors"],
                "stop_reason": state["stop"],
                "tool_budget": cap,
            },
        )
