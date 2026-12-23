"""Exercise the actual LangGraph workflow without network access or credentials."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.a2_prompt import check_observation, investigation_tools
from agent.a2_react import A2
from agent.llm import LLMResponse
from baselines.base import FatalSystemError, IncidentContext, get_system
from eval.run_benchmark import run_benchmark, run_incident
from tools.backend_base import (
    VALID_ACL_DEVICES,
    VALID_BGP_ROUTERS,
    VALID_HOSTS,
    VALID_OSPF_ROUTERS,
    VALID_ROUTERS,
)
from tools.network_tools import ToolSession
from tools.replay_backend import ReplayBackend
from tools.schemas import PredictionRecord

pytest_plugins = ["tests.test_replay_backend"]


class Fake:
    model = "script"

    def __init__(self, *answers):
        self.answers = iter(answers)
        self.requests = []

    def complete(self, messages, json_mode=True):
        assert json_mode
        self.requests.append(messages)
        value = next(self.answers)
        if isinstance(value, Exception):
            raise value
        return LLMResponse(value if isinstance(value, str) else json.dumps(value), 10, 2)


TOPO = {"tool": "get_topology"}
IFACE = {"tool": "get_interface_status", "args": {"device": "SW1"}}
LOGS = {"tool": "search_logs", "args": {"limit": 3}}
FINAL = {
    "status": "diagnosed",
    "fault_type": "link_down_remote",
    "candidates": [{"node": "sw1", "confidence": 0.9, "reason": "port down"}],
    "evidence": [{"evidence_id": "iface:sw1:eth2", "summary": "port down"}],
    "ruled_out": [{"hypothesis": "other link", "reason": "layout", "evidence_ids": ["topo:lab"]}],
}
ASK = {"checks": [TOPO, IFACE]}
HEALTHY = {
    "status": "no_fault",
    "fault_type": "no_fault",
    "evidence": [{"evidence_id": "probe:ping:h1:h2", "summary": "reachable"}],
}


def test_runner(incident: Path, tmp_path: Path):
    assert isinstance(get_system("A2"), A2)
    fake = Fake({"checks": [TOPO, LOGS]}, {"checks": [IFACE]}, FINAL)
    folder = tmp_path / "out"
    run = run_benchmark(A2(fake), incident.parent, folder, ["N1"])
    assert run.written == 1
    dest = folder / "dev/A2/N1/run1"
    record = PredictionRecord.model_validate_json((dest / "inc_0001.json").read_bytes())
    assert record.prediction.top1_node == "sw1"
    assert record.runtime_metrics.tool_calls == 3 and record.runtime_metrics.total_tokens == 36
    assert "iface:sw1:eth2" in record.runtime_metrics.observed_evidence_ids
    assert (dest / "_run.json").is_file()
    assert len((dest / "inc_0001.calls.jsonl").read_text().splitlines()) == 3
    assert json.loads((dest / "inc_0001.meta.jsonl").read_bytes())["llm_calls"] == 3
    text = json.dumps(fake.requests)
    for key in ("inc_", "label.json", "SECRET", "collected_at", "2026-11-25", "window_start"):
        assert key not in text
    assert "iface:sw1:eth2" in text
    assert run_benchmark(A2(fake), incident.parent, folder, ["N1"], resume=True).skipped == 1


@pytest.mark.parametrize(
    "bad",
    [
        "{oops",
        {**FINAL, "evidence": []},
        {**FINAL, "evidence": [{"evidence_id": "iface:r1:eth1", "summary": "unseen"}]},
        {
            **FINAL,
            "ruled_out": [{"hypothesis": "x", "reason": "x", "evidence_ids": ["log:r1:000002"]}],
        },
        {
            **FINAL,
            "recommended_actions": [
                {
                    "target_node": "sw1",
                    "action": "x",
                    "risk_level": "low",
                    "requires_approval": False,
                }
            ],
        },
    ],
)
def test_repair(incident: Path, bad):
    record, calls, meta = run_incident(A2(Fake(ASK, bad, FINAL)), incident, "N1", 1)
    assert record.prediction.top1_node == "sw1" and len(calls) == 2
    assert meta["repair_attempts"] == 1
    assert record.runtime_metrics.total_tokens == 36


def test_separate_sessions(incident: Path):
    agent = A2(Fake(ASK, FINAL, FINAL, FINAL))
    run_incident(agent, incident, "N1", 1)
    record, calls, meta = run_incident(agent, incident, "N2", 2)
    assert not record.runtime_metrics.observed_evidence_ids and not calls
    assert record.prediction.status == "escalate" and meta["stop_reason"] == "invalid_reply"
    assert meta["validation_errors"] == ["citation", "citation"]


def test_excess_checks_and_targeted_repair(incident: Path):
    batch = {"checks": [TOPO, IFACE, LOGS, {"tool": "unknown"}, {"tool": "not_executed"}]}
    bad = {**FINAL, "evidence": [{"evidence_id": "iface:r1:eth1", "summary": "unseen"}]}
    fake = Fake(batch, bad, FINAL)
    rec, calls, meta = run_incident(A2(fake), incident, "N1", 1)
    assert len(calls) == 4 and calls[-1]["tool"] == "unknown"
    assert '"skipped_after_limit":1' in fake.requests[1][-1]["content"]
    assert "iface:r1:eth1" in fake.requests[2][-1]["content"]
    assert meta["validation_errors"] == ["citation"]
    assert rec.prediction.top1_node == "sw1"


def test_investigation_tools_match_lab_capabilities():
    fields = {s["name"]: s["parameters"]["properties"] for s in investigation_tools()}
    for tool, devices in {
        "get_acl": VALID_ACL_DEVICES,
        "get_ospf_interface": VALID_OSPF_ROUTERS,
        "get_ospf_neighbors": VALID_OSPF_ROUTERS,
        "get_bgp_summary": VALID_BGP_ROUTERS,
        "get_routes": VALID_ROUTERS,
    }.items():
        assert set(fields[tool]["device"]["enum"]) == devices
    for tool in ("ping", "traceroute"):
        for arg in ("src", "dst"):
            assert set(fields[tool][arg]["enum"]) == VALID_HOSTS
    error = check_observation("get_acl", {"error": "private backend details"})
    assert "private" not in str(error)
    assert set(error["allowed_arguments"]["device"]) == VALID_ACL_DEVICES


def test_invalid_device_is_charged_and_port_survives_validation(incident):
    ask = {"checks": [{"tool": "get_acl", "args": {"device": "h1"}}, TOPO, IFACE]}
    answer = {**FINAL, "candidates": [{**FINAL["candidates"][0], "interface": "eth2"}]}
    client = Fake(ask, answer)
    record, calls, _ = run_incident(A2(client), incident, "N1", 1)
    assert [c["ok"] for c in calls] == [False, True, True]
    assert record.runtime_metrics.tool_calls == 3
    assert record.prediction.candidates[0].interface == "eth2"
    assert "allowed_arguments" in client.requests[-1][-1]["content"]


@pytest.mark.parametrize("cap", [1, 15, 20])
def test_budget_and_invalid_args(incident: Path, cap):
    ask = {"checks": [{"tool": "get_routes", "args": ["bad"]}]}
    session = ToolSession(ReplayBackend(incident), max_calls=cap)
    ctx = IncidentContext(incident.name, "N1", session.backend.get_alert(), session)
    out = A2(Fake(*([ask] * 17))).diagnose(ctx)
    assert session.tool_calls == min(cap, 15) and not session.refused_calls
    assert all(not call.ok for call in session.call_log)
    assert out.metadata["llm_calls"] == min(cap, 15) + 2
    assert out.diagnosis.status == "escalate"


def test_partial_batch_and_no_fault(incident: Path):
    session = ToolSession(ReplayBackend(incident), max_calls=2)
    ctx = IncidentContext(incident.name, "N1", session.backend.get_alert(), session)
    ping = {"tool": "ping", "args": {"src": "h1", "dst": "h2"}}
    fake = Fake({"checks": [{"tool": "unknown"}, ping, IFACE]}, HEALTHY)
    out = A2(fake).diagnose(ctx)
    assert [c.tool for c in session.call_log] == ["unknown", "ping"]
    assert "Budget exhausted" in fake.requests[-1][-1]["content"]
    assert out.diagnosis.status == "no_fault" and not out.diagnosis.candidates


def test_context_limit_and_fatal_error(incident: Path):
    agent = A2(Fake(FatalSystemError("bad config")))
    agent.max_prompt_tokens = 1
    rec, calls, meta = run_incident(agent, incident, "N1", 1)
    assert not calls and meta["stop_reason"] == "context_limit"
    assert rec.prediction.status == "escalate"
    agent.max_prompt_tokens = 60000
    with pytest.raises(FatalSystemError):
        run_incident(agent, incident, "N1", 1)
