"""Exercise hybrid routing and submission without external services."""

import json
from copy import deepcopy

import pytest

from agent.a2_hybrid import A2Hybrid
from agent.a2_native_tools import SUBMIT
from agent.a2_react import A2
from baselines.base import get_system
from eval.run_benchmark import run_incident
from tests.test_a2_react import ASK, FINAL, Fake

pytest_plugins = ["tests.test_replay_backend"]


def calls(*items):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": f"c{i}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            for i, (name, args) in enumerate(items)
        ],
    }


class Script:
    model = "script"

    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def native(self, messages, tools):
        self.requests.append((messages, tools))
        return next(self.responses), 10, 2


QUERY = calls(("get_topology", {}), ("get_interface_status", {"device": "sw1"}))
SUBMISSION = calls((SUBMIT, FINAL))
IDLE = {"role": "assistant", "content": "checking"}


def test_registry_and_native(incident):
    assert isinstance(get_system("A2"), A2)
    assert isinstance(get_system("A2-Hybrid"), A2Hybrid)
    script = Script(IDLE, QUERY, SUBMISSION)
    record, trace, meta = run_incident(A2Hybrid(script), incident, "N2", 1)
    assert record.prediction.top1_node == "sw1" and record.system == "A2-Hybrid"
    assert len(trace) == 2 and meta["nudges"] == 1 and record.runtime_metrics.total_tokens == 36
    messages, tools = script.requests[-1]
    assert len(tools) == 11 and tools[-1]["function"]["name"] == SUBMIT
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["c0", "c1"]
    for key in ("inc_", "label.json", "SECRET", "collected_at", "window_start", "2026-11-25"):
        assert key not in json.dumps(script.requests)


@pytest.mark.parametrize("kind", ["port", "evidence", "ruled_out", "approval", "mixed"])
def test_repair(incident, kind):
    bad = deepcopy(FINAL)
    if kind == "port":
        bad["candidates"][0]["interface"] = "eth99"
    elif kind == "approval":
        bad["recommended_actions"] = [
            dict(action="change", target_node="sw1", risk_level="low", requires_approval=False)
        ]
    elif kind == "ruled_out":
        bad["ruled_out"][0]["evidence_ids"] = ["iface:r1:eth2"]
    elif kind == "evidence":
        bad["evidence"][0]["evidence_id"] = "iface:r1:eth2"
    extra = [("get_topology", {})] if kind == "mixed" else []
    invalid = calls((SUBMIT, bad), *extra)
    for last, status in [(SUBMISSION, "diagnosed"), (invalid, "escalate")]:
        script = Script(QUERY, invalid, last)
        record, trace, meta = run_incident(A2Hybrid(script), incident, "N0", 1)
        assert record.prediction.status == status and meta["repair_attempts"] == 1
        assert len(trace) == 2


def test_budget(incident):
    batch = calls(*[("get_interface_status", 42)] * 6)
    script = Script(*([batch] * 4), calls((SUBMIT, dict(status="escalate", fault_type="no_fault"))))
    record, trace, _ = run_incident(A2Hybrid(script), incident, "N1", 1)
    assert record.runtime_metrics.tool_calls == len(trace) == 15
    assert all(not item["ok"] for item in trace)
    messages, tools = script.requests[-1]
    assert len(tools) == 1 and sum(m["role"] == "tool" for m in messages) == 24


def test_variants_and_json(incident):
    for name, turns in [("A2-Native", 1), ("A2-Native-Nudge", 3), ("A2-Hybrid", 3)]:
        script = Script(IDLE, IDLE, IDLE)
        system = A2Hybrid(script, variant=name)
        record, _, meta = run_incident(system, incident, "N0", 1)
        assert record.prediction.status == "escalate" and meta["llm_calls"] == turns
        assert ("2-3 plausible" in system.prompt) == (name == "A2-Hybrid")
    record, _, meta = run_incident(A2Hybrid(Fake(ASK, FINAL), native=False), incident, "N0", 1)
    assert record.prediction.top1_node == "sw1" and meta["transport"] == "json"
