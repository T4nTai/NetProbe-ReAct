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
        {
            "action": "Bring sw1 eth2 up",
            "target_node": "sw1",
            "risk_level": "low",
            "requires_approval": True,
        }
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
        script=[ai(LOOK), ai(call(FINAL_TOOL, 0, **bad)), ai(call(FINAL_TOOL, 1, **GOOD))]
    )
    out = ReActAgent(llm=model).diagnose(_ctx(incident))
    assert out.metadata["invalid_submits"] == 1
    feedback = [m for m in model.seen[2] if isinstance(m, ToolMessage)][-1].content
    assert "Invalid diagnosis" in feedback and "candidate" in feedback


def test_plain_text_gets_a_reminder(incident: Path) -> None:  # noqa: F811
    model = ScriptedModel(
        script=[ai(text="It is probably sw1."), ai(LOOK), ai(call(FINAL_TOOL, 0, **GOOD))]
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
def test_no_valid_diagnosis_escalates(
    incident: Path,  # noqa: F811
    script: list[AIMessage],
    reason: str,
) -> None:
    out = ReActAgent(llm=ScriptedModel(script=script)).diagnose(_ctx(incident))
    assert reason in out.metadata["stop_reason"]
    assert out.diagnosis.status == "escalate"


def test_llm_turn_limit(incident: Path) -> None:  # noqa: F811
    looping = [ai(call("get_topology", i)) for i in range(10)]
    out = ReActAgent(llm=ScriptedModel(script=looping), max_llm_turns=4).diagnose(_ctx(incident))
    assert out.diagnosis.status == "escalate" and "turn limit" in out.metadata["stop_reason"]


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
        script=[ai(LOOK), ai(call(FINAL_TOOL, 0, **unseen)), ai(call(FINAL_TOOL, 1, **GOOD))]
    )
    out = ReActAgent(llm=model).diagnose(_ctx(incident))
    feedback = [m for m in model.seen[2] if isinstance(m, ToolMessage)][-1].content
    assert "rejected by the verifier" in feedback and "route:r1:203.0.113.0/24" in feedback
    assert out.metadata["verifier_rejections"] == 1 and out.diagnosis.cited_evidence_ids == [
        "iface:sw1:eth2"
    ]


def test_verifier_checks_fault_type_against_node(incident: Path) -> None:  # noqa: F811
    wrong = {**GOOD, "fault_type": "link_down_local"}  # sw1 is a switch, not a router
    model = ScriptedModel(
        script=[ai(LOOK), ai(call(FINAL_TOOL, 0, **wrong)), ai(call(FINAL_TOOL, 1, **GOOD))]
    )
    out = ReActAgent(llm=model).diagnose(_ctx(incident))
    feedback = [m for m in model.seen[2] if isinstance(m, ToolMessage)][-1].content
    assert "link_down_local" in feedback and "link_down_remote" in feedback
    assert out.diagnosis.fault_type == "link_down_remote"


def test_last_attempt_escalates_without_silently_removing_unseen_ids(incident: Path) -> None:  # noqa: F811
    unseen = {
        **GOOD,
        "evidence": [
            {"evidence_id": "iface:sw1:eth2", "summary": "seen"},
            {"evidence_id": "topo:lab", "summary": "never fetched"},
        ],
    }
    script = [ai(LOOK), ai(call(FINAL_TOOL, 0, **unseen))]
    script += [ai(call(FINAL_TOOL, i, **unseen)) for i in (1, 2)]
    out = ReActAgent(llm=ScriptedModel(script=script)).diagnose(_ctx(incident))
    assert out.metadata["verifier_rejections"] == 3
    assert out.metadata["invalid_citation_attempts"] == 3
    assert out.metadata["citation_errors"][-1] == {"turn": 4, "ids": ["topo:lab"]}
    assert out.diagnosis.status == "escalate"
    assert not out.diagnosis.cited_evidence_ids


@pytest.mark.parametrize(
    "case", ["empty", "healthy", "fault_node", "port", "approval", "missing", "ruled_out"]
)
def test_verifier_cannot_be_bypassed_on_last_turn(incident, case):  # noqa: F811
    bad = json.loads(json.dumps(GOOD))
    if case == "empty":
        bad["evidence"] = []
    elif case == "healthy":
        bad = {"fault_type": "no_fault", "status": "no_fault"}
    elif case == "fault_node":
        bad["fault_type"] = "link_down_local"
    elif case == "port":
        bad["candidates"][0]["interface"] = "eth4"  # on r1, not sw1
    elif case == "approval":
        bad["recommended_actions"][0]["requires_approval"] = False
    elif case == "missing":
        del bad["recommended_actions"][0]["requires_approval"]
    else:
        bad["ruled_out"] = [dict(hypothesis="route", reason="unchecked", evidence_ids=["topo:lab"])]
    model = ScriptedModel(script=[ai(LOOK)] + [ai(call(FINAL_TOOL, i, **bad)) for i in range(3)])
    out = ReActAgent(llm=model).diagnose(_ctx(incident))
    assert out.diagnosis.status == "escalate" and not out.diagnosis.recommended_actions
    assert out.metadata["verifier_rejections"] == 3
    assert out.metadata["invalid_citation_attempts"] == (3 if case == "ruled_out" else 0)


@pytest.mark.parametrize("submit_first", [True, False])
def test_submission_must_be_alone(incident, submit_first):  # noqa: F811
    calls = [LOOK, call(FINAL_TOOL, 1, **GOOD)]
    if submit_first:
        calls.reverse()
    model = ScriptedModel(
        script=[
            ai(*calls),
            ai(call("get_interface_status", 2, device="sw1")),
            ai(call(FINAL_TOOL, 3, **GOOD)),
        ]
    )
    ctx = _ctx(incident)
    out = ReActAgent(llm=model).diagnose(ctx)
    assert ctx.session.tool_calls == 1 and out.diagnosis.top1_node == "sw1"
    feedback = [m for m in model.seen[1] if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in feedback] == [c["id"] for c in calls]
    assert all("No checks were run" in m.content for m in feedback)
    assert out.metadata["invalid_citation_attempts"] == 1


def test_no_evidence_or_observations(incident):  # noqa: F811
    bad = {**GOOD, "evidence": []}
    model = ScriptedModel(script=[ai(call(FINAL_TOOL, i, **bad)) for i in range(3)])
    out = ReActAgent(llm=model).diagnose(_ctx(incident))
    assert out.metadata["tool_calls"] == 0 and out.diagnosis.status == "escalate"


def test_no_backend_metadata_in_observations(incident, monkeypatch):  # noqa: F811
    ctx = _ctx(incident)

    def broken(device):
        raise RuntimeError("backend secret path /private/label.json")

    monkeypatch.setattr(ctx.session.backend, "get_acl", broken)
    model = ScriptedModel(
        script=[
            ai(LOOK, call("search_logs", 0, limit=5), call("get_acl", 1, device="r1")),
            ai(call(FINAL_TOOL, 2, **GOOD)),
        ]
    )
    out = ReActAgent(llm=model).diagnose(ctx)
    inputs = json.dumps([m.content for m in model.seen[1]])
    for key in (
        "timestamp",
        "window_start",
        "incident_id",
        "inc_0001",
        "collected_at",
        "2026-11-25",
        "rx_packets",
        "tx_packets",
        "backend secret",
        "label.json",
    ):
        assert key not in inputs
    assert "iface:sw1:eth2" in inputs and "log:" in inputs
    assert out.visible_evidence_ids == ctx.session.observed_evidence_ids


def test_citation_audit_survives_repair_and_resume_guard(incident, tmp_path):  # noqa: F811
    bad = {**GOOD, "evidence": [dict(evidence_id="topo:lab", summary="x")]}
    valid = {**GOOD, "candidates": [dict(GOOD["candidates"][0], interface="eth2")]}
    model = ScriptedModel(
        script=[ai(LOOK), ai(call(FINAL_TOOL, 1, **bad)), ai(call(FINAL_TOOL, 2, **valid))]
    )
    system = ReActAgent(llm=model)
    out = tmp_path / "predictions"
    assert run_benchmark(system, incident.parent, out, ["N1"]).written == 1
    folder = out / "dev/A2/N1/run1"
    record = PredictionRecord.model_validate_json((folder / "inc_0001.json").read_bytes())
    assert record.prediction.candidates[0].interface == "eth2"
    assert record.runtime_metrics.invalid_citation_attempts == 1
    assert record.prediction.cited_evidence_ids == ["iface:sw1:eth2"]
    assert run_benchmark(system, incident.parent, out, ["N1"], resume=True).skipped == 1
    path = folder / "_run.json"
    data = json.loads(path.read_bytes())
    assert data.pop("agent_version") == system.agent_version
    path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="Different A2 run"):
        run_benchmark(system, incident.parent, out, ["N1"], resume=True)
    assert "agent_version" not in json.loads(path.read_bytes())


def test_native_chat_transport_without_network(incident, monkeypatch):  # noqa: F811
    """Run the real LangChain serializer and SDK against an in-process HTTP double."""
    import importlib

    pytest.importorskip("langchain_openai")
    from agent.llm import LLMConfig, make_chat_model

    requests = []

    def respond(request, **kwargs):
        # The SDK can use either httpx or httpx2. Stub only this client's send().
        httpx = importlib.import_module(type(request).__module__.split(".")[0])
        wire = json.loads(request.content)
        requests.append(wire)
        if len(requests) == 1:
            name, args = "get_interface_status", {"device": "sw1"}
        else:
            name, args = FINAL_TOOL, GOOD
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": f"test-{len(requests)}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        }
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "local",
                "object": "chat.completion",
                "created": 1,
                "model": "mock",
                "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            },
        )

    llm = make_chat_model(
        LLMConfig("offline", base_url="https://offline.invalid/v1", model="mock", max_retries=0)
    )
    monkeypatch.setattr(llm.root_client._client, "send", respond)
    agent = get_system("A2")
    assert type(agent) is ReActAgent
    out = ReActAgent(llm).diagnose(_ctx(incident))
    assert len(requests) == 2 and out.diagnosis.top1_node == "sw1"
    assert len(requests[0]["tools"]) == 11
    submit = requests[0]["tools"][-1]["function"]
    assert submit["name"] == FINAL_TOOL and "interface" in json.dumps(submit["parameters"])
    messages = requests[1]["messages"]
    assert messages[-1]["tool_call_id"] == "test-1"
    assert "iface:sw1:eth2" in messages[-1]["content"]
    for key in ("incident_id", "window_start", "timestamp", "collected_at", "rx_packets"):
        assert key not in json.dumps(messages)


def test_public_dev_observations_for_all_tools(monkeypatch):
    """Offline replay audit only. A scripted abstention never estimates model accuracy."""
    import io
    import re

    from eval.run_benchmark import run_incident
    from tools.replay_backend import list_incidents

    dev = Path("data/dev")
    if not (dev / "index.json").exists():
        pytest.skip("Requires unpacked dev incidents")
    cases = list_incidents(dev)

    def forbid_labels(fn):
        def guarded(file, *args, **kwargs):
            if isinstance(file, (str, Path)):
                assert Path(file).name not in {"label.json", "labels_index.json"}
            return fn(file, *args, **kwargs)

        return guarded

    monkeypatch.setattr(io, "open", forbid_labels(io.open))
    monkeypatch.setattr("builtins.open", forbid_labels(open))
    forbidden = re.compile(
        r"inc_[a-f0-9]{32}|scenario_key|root_cause_node|root_cause_interface|ground_truth"
        r"|remediation_rubric|labels?(_index)?\.json|window_start|window_end|collected_at"
        r"|noise_seed|real_log_count|\d{4}-\d\d-\d\dT\d\d:|incident_id|rx_packets|tx_packets"
        r"|msg_rcvd|msg_sent|peer_uptime|topology_file_exists",
        re.I,
    )
    for case in cases:
        for noise in ("N0", "N1", "N2"):
            script = [
                ai(
                    call("get_topology"),
                    LOOK,
                    call("get_ospf_neighbors", device="r1"),
                    call("get_ospf_interface", device="r1"),
                ),
                ai(
                    call("get_bgp_summary", device="r1"),
                    call("get_routes", device="r2"),
                    call("get_acl", device="r1"),
                ),
                ai(
                    call("ping", src="h1", dst="h2"),
                    call("traceroute", src="h1", dst="h4"),
                    call("search_logs", limit=50),
                ),
                ai(call(FINAL_TOOL, status="escalate", fault_type="no_fault")),
            ]
            fake = ScriptedModel(script=script)
            record, trace, meta = run_incident(ReActAgent(llm=fake), case, noise, 1)
            assert meta["stop_reason"] == "submitted" and all(c["ok"] for c in trace)
            inputs = "\n".join(str(m.content) for m in fake.seen[-1])
            assert not forbidden.search(inputs)
            assert '"offset_from_alert_sec":' in inputs
            assert '"offset_from_alert_sec": null' not in inputs
            assert len(trace) == 10 and record.runtime_metrics.tool_calls == 10
            assert record.runtime_metrics.observed_evidence_ids
            assert all(e in inputs for e in record.runtime_metrics.observed_evidence_ids)
    print(f"Audited {len(cases) * 3} scripted dev sessions with all ten tools")


@pytest.mark.parametrize("kind", ["check", "mixed", "submission"])
def test_invalid_json_cannot_bypass_batch_or_budget(incident, kind):  # noqa: F811
    broken = AIMessage(
        content="",
        tool_calls=[LOOK] if kind == "mixed" else [],
        invalid_tool_calls=[
            dict(
                name="get_acl" if kind == "check" else FINAL_TOOL,
                id="broken",
                args="{",
                error="invalid JSON",
            )
        ],
    )
    model = ScriptedModel(script=[broken, ai(LOOK), ai(call(FINAL_TOOL, 3, **GOOD))])
    ctx = _ctx(incident)
    out = ReActAgent(llm=model).diagnose(ctx)
    assert out.diagnosis.status == "diagnosed"
    assert ctx.session.tool_calls == (2 if kind == "check" else 1)
    assert out.metadata["invalid_submits"] == (0 if kind == "check" else 1)
    replies = [m.tool_call_id for m in model.seen[1] if isinstance(m, ToolMessage)]
    assert replies == ([LOOK["id"], "broken"] if kind == "mixed" else ["broken"])
