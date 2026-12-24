"""Tests for the A2 LangGraph ReAct agent with a scripted fake chat model (no API calls)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agent.graph import ReActAgent
from agent.prompts import FINAL_TOOL
from baselines.base import FatalSystemError, IncidentContext, get_system
from eval.run_benchmark import run_benchmark
from tests.test_replay_backend import incident  # noqa: F401  (pytest fixture)
from tools.network_tools import ToolSession
from tools.replay_backend import ReplayBackend
from tools.schemas import PredictionRecord

GOOD = {
    "status": "diagnosed",
    "fault_type": "link_down_remote",
    "candidates": [{"node": "sw1", "confidence": 0.9, "reason": "port eth2 down"}],
    "evidence": [{"evidence_id": "iface:sw1:eth2", "summary": "sw1:eth2 DOWN"}],
    "recommended_actions": [
        {"action": "Bring sw1 eth2 up", "target_node": "sw1", "risk_level": "low"}
    ],
}


def call(name: str, i: int = 0, **args: Any) -> dict[str, Any]:
    return {"name": name, "args": args, "id": f"call_{name}_{i}", "type": "tool_call"}


LOOK = call("get_interface_status", 90, device="sw1")  # makes iface:sw1:eth2 observed


def ai(*calls: dict[str, Any], text: str = "") -> AIMessage:
    return AIMessage(
        content=text,
        tool_calls=list(calls),
        usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
    )


class ScriptedModel(BaseChatModel):
    """Returns the scripted replies in order and records what it received."""

    script: list[AIMessage]
    seen: list[list[BaseMessage]] = []
    bound: list[str] = []
    error: Exception | None = None

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: list[Any], **_: Any) -> ScriptedModel:
        self.bound = [t.name for t in tools]
        return self

    def _generate(self, messages: list[BaseMessage], stop: Any = None, **_: Any) -> ChatResult:
        if self.error:
            raise self.error
        self.seen.append(list(messages))
        reply = self.script.pop(0) if self.script else ai(text="I am done thinking.")
        return ChatResult(generations=[ChatGeneration(message=reply)])


def _ctx(inc_dir: Path) -> IncidentContext:
    session = ToolSession(ReplayBackend(inc_dir, "N1"))
    return IncidentContext(inc_dir.name, "N1", session.backend.get_alert(), session, inc_dir)


def test_happy_path_tools_then_submit(incident: Path) -> None:  # noqa: F811
    model = ScriptedModel(
        script=[
            ai(
                call("get_interface_status", 0, device="sw1"),
                call("get_ospf_neighbors", 1, device="R1"),
                text="Check sw1 ports and r1 adjacencies.",
            ),
            ai(call(FINAL_TOOL, 2, **GOOD)),
        ]
    )
    ctx = _ctx(incident)
    out = ReActAgent(llm=model).diagnose(ctx)

    assert out.diagnosis.fault_type == "link_down_remote" and out.diagnosis.top1_node == "sw1"
    assert ctx.session.tool_calls == 2  # submit_diagnosis is not a network tool call
    assert {"iface:sw1:eth2", "ospf_nbr:r1:10.255.0.2"} <= ctx.session.observed_evidence_ids
    assert (out.prompt_tokens, out.completion_tokens) == (200, 20)
    assert out.metadata["stop_reason"] == "submitted"
    assert out.metadata["transcript"][0]["thought"] == "Check sw1 ports and r1 adjacencies."
    assert len(model.bound) == 11 and FINAL_TOOL in model.bound

    # The second LLM turn saw both tool results, answered under their call ids.
    tool_msgs = [m for m in model.seen[1] if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in tool_msgs] == [
        "call_get_interface_status_0",
        "call_get_ospf_neighbors_1",
    ]
    assert "iface:sw1:eth2" in tool_msgs[0].content
    system_prompt = model.seen[0][0].content
    assert "MTU 1500" in system_prompt and "at most 15 tool calls" in system_prompt


def test_invalid_submission_is_returned_for_repair(incident: Path) -> None:  # noqa: F811
    bad = {**GOOD, "candidates": []}  # diagnosed without a candidate
    model = ScriptedModel(
        script=[ai(LOOK, call(FINAL_TOOL, 0, **bad)), ai(call(FINAL_TOOL, 1, **GOOD))]
    )
    out = ReActAgent(llm=model).diagnose(_ctx(incident))
    assert out.metadata["invalid_submits"] == 1
    feedback = [m for m in model.seen[1] if isinstance(m, ToolMessage)][-1].content
    assert "Invalid diagnosis" in feedback and "candidate" in feedback


def test_plain_text_gets_a_reminder(incident: Path) -> None:  # noqa: F811
    model = ScriptedModel(
        script=[ai(text="It is probably sw1."), ai(LOOK, call(FINAL_TOOL, 0, **GOOD))]
    )
    out = ReActAgent(llm=model).diagnose(_ctx(incident))
    assert out.metadata["nudges"] == 1
    assert "Do not answer in plain text" in model.seen[1][-1].content


@pytest.mark.parametrize(
    ("script", "reason"),
    [
        ([], "no tool call after reminders"),  # never calls a tool
        ([ai(call(FINAL_TOOL, i, status="diagnosed")) for i in range(3)], "too many invalid"),
    ],
)
def test_no_valid_diagnosis_raises_instead_of_free_no_fault(
    incident: Path,  # noqa: F811
    script: list[AIMessage],
    reason: str,
) -> None:
    with pytest.raises(RuntimeError, match=reason):
        ReActAgent(llm=ScriptedModel(script=script)).diagnose(_ctx(incident))


def test_llm_turn_limit(incident: Path) -> None:  # noqa: F811
    looping = [ai(call("get_topology", i)) for i in range(10)]
    with pytest.raises(RuntimeError, match="turn limit"):
        ReActAgent(llm=ScriptedModel(script=looping), max_llm_turns=4).diagnose(_ctx(incident))


def test_tool_budget_is_enforced(incident: Path) -> None:  # noqa: F811
    greedy = ai(LOOK, *[call("get_acl", i, device="r1") for i in range(19)])
    model = ScriptedModel(script=[greedy, ai(call(FINAL_TOOL, 99, **GOOD))])
    ctx = _ctx(incident)
    out = ReActAgent(llm=model).diagnose(ctx)
    assert ctx.session.tool_calls == 15 and ctx.session.refused_calls == 5
    refused = [m for m in model.seen[1] if isinstance(m, ToolMessage)][-1].content
    assert "budget exhausted" in refused
    assert out.diagnosis.top1_node == "sw1"


def test_bad_tool_arguments_come_back_as_errors(incident: Path) -> None:  # noqa: F811
    model = ScriptedModel(
        script=[
            ai(call("get_acl", 0, device="r9"), call("reboot", 1), LOOK),
            ai(call(FINAL_TOOL, 2, **GOOD)),
        ]
    )
    ctx = _ctx(incident)
    ReActAgent(llm=model).diagnose(ctx)
    results = [json.loads(m.content) for m in model.seen[1] if isinstance(m, ToolMessage)]
    assert "Invalid arguments" in results[0]["error"] and "Unknown tool" in results[1]["error"]
    assert ctx.session.tool_calls == 3  # the two bad calls still consume budget


def test_fatal_api_error_stops(incident: Path) -> None:  # noqa: F811
    class Rejected(Exception):
        status_code = 401

    model = ScriptedModel(script=[], error=Rejected("invalid api key"))
    with pytest.raises(FatalSystemError, match="401"):
        ReActAgent(llm=model).diagnose(_ctx(incident))


def test_registry_and_runner(incident: Path, tmp_path: Path) -> None:  # noqa: F811
    assert get_system("A2").name == "A2"
    topo_answer = {**GOOD, "evidence": [{"evidence_id": "topo:lab", "summary": "design"}]}
    model = ScriptedModel(
        script=[ai(call("get_topology", 0)), ai(call(FINAL_TOOL, 1, **topo_answer))]
    )
    summary = run_benchmark(ReActAgent(llm=model), incident.parent, tmp_path, ["N1"], verbose=False)
    assert summary.written == 1 and not summary.failed
    run_dir = tmp_path / "dev" / "A2" / "N1" / "run1"
    record = PredictionRecord.model_validate_json(
        (run_dir / "inc_0001.json").read_text(encoding="utf-8")
    )
    assert record.runtime_metrics.tool_calls == 1
    assert record.runtime_metrics.total_tokens == 220
    assert record.runtime_metrics.observed_evidence_ids == ["topo:lab"]
    meta = json.loads((run_dir / "inc_0001.meta.jsonl").read_text(encoding="utf-8"))
    assert (
        meta["llm_turns"] == 2 and meta["transcript"][0]["tool_calls"][0]["name"] == "get_topology"
    )


# ---------------------------------------------------------------- verifier


def test_verifier_rejects_unseen_evidence_then_accepts_fix(incident: Path) -> None:  # noqa: F811
    unseen = {**GOOD, "evidence": [{"evidence_id": "route:r1:203.0.113.0/24", "summary": "x"}]}
    model = ScriptedModel(
        script=[ai(LOOK, call(FINAL_TOOL, 0, **unseen)), ai(call(FINAL_TOOL, 1, **GOOD))]
    )
    out = ReActAgent(llm=model).diagnose(_ctx(incident))
    feedback = [m for m in model.seen[1] if isinstance(m, ToolMessage)][-1].content
    assert "rejected by the verifier" in feedback and "route:r1:203.0.113.0/24" in feedback
    assert out.metadata["verifier_rejections"] == 1 and out.diagnosis.cited_evidence_ids == [
        "iface:sw1:eth2"
    ]


def test_verifier_checks_fault_type_against_node(incident: Path) -> None:  # noqa: F811
    wrong = {**GOOD, "fault_type": "link_down_local"}  # sw1 is a switch, not a router
    model = ScriptedModel(
        script=[ai(LOOK, call(FINAL_TOOL, 0, **wrong)), ai(call(FINAL_TOOL, 1, **GOOD))]
    )
    out = ReActAgent(llm=model).diagnose(_ctx(incident))
    feedback = [m for m in model.seen[1] if isinstance(m, ToolMessage)][-1].content
    assert "link_down_local" in feedback and "link_down_remote" in feedback
    assert out.diagnosis.fault_type == "link_down_remote"


def test_last_attempt_drops_unseen_ids_instead_of_failing(incident: Path) -> None:  # noqa: F811
    unseen = {
        **GOOD,
        "evidence": [
            {"evidence_id": "iface:sw1:eth2", "summary": "seen"},
            {"evidence_id": "topo:lab", "summary": "never fetched"},
        ],
    }
    script = [ai(LOOK, call(FINAL_TOOL, 0, **unseen))]
    script += [ai(call(FINAL_TOOL, i, **unseen)) for i in (1, 2)]
    out = ReActAgent(llm=ScriptedModel(script=script)).diagnose(_ctx(incident))
    assert out.metadata["verifier_rejections"] == 2
    assert out.metadata["dropped_evidence_ids"] == ["topo:lab"]
    assert out.diagnosis.cited_evidence_ids == ["iface:sw1:eth2"]
