"""Transport and public-only experimental protocol checks."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.a2_hybrid import A2Hybrid
from agent.a2_native_tools import SUBMIT, bound_tools
from agent.llm import LLMConfig
from eval import hybrid_dev as dev
from eval.run_benchmark import run_incident
from tests.test_a2_hybrid import QUERY, SUBMISSION, Script, calls

pytest_plugins = ["tests.test_replay_backend"]


def test_native_wire():
    api = Mock()
    client = object.__new__(dev.Guard)
    client.config = LLMConfig("unit-test-placeholder", model=dev.MODEL, max_output_tokens=2048)
    client._client = api
    call = SimpleNamespace(id="xyz", function=SimpleNamespace(name="get_topology", arguments="{}"))
    msg = SimpleNamespace(content=None, tool_calls=[call])
    api.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=msg)],
        usage=SimpleNamespace(prompt_tokens=9, completion_tokens=4),
    )
    tools = bound_tools()
    response, p, c = client.native([{"role": "user", "content": "test"}], tools)
    assert response["tool_calls"][0]["id"] == "xyz"
    assert response["tool_calls"][0]["function"]["arguments"] == "{}"
    assert p == 9 and c == 4
    opts = api.chat.completions.create.call_args.kwargs
    assert opts["tools"] == tools and opts["temperature"] == 0 and opts["max_tokens"] == 2048
    assert opts["extra_body"] == {"thinking": {"type": "disabled"}}
    assert opts["tool_choice"] == "auto" and "response_format" not in opts
    assert tools[-1]["function"]["name"] == SUBMIT
    assert "interface" in json.dumps(tools[-1])
    for text in ("ground_truth", "root_cause_node", "collected_at", "label.json", r"C:\Users\demo"):
        with pytest.raises(ValueError, match="Privacy"):
            client.native([{"role": "tool", "content": text}], tools)
    assert api.chat.completions.create.call_count == 1


def test_duplicate_ids_and_bad_arguments(incident):
    repeated = calls(("get_topology", {}), ("get_topology", {}))
    repeated["tool_calls"][1]["id"] = "c0"
    malformed = calls(("get_topology", {}))
    malformed["tool_calls"][0]["function"]["arguments"] = "{"
    script = Script(repeated, malformed, QUERY, SUBMISSION)
    record, trace, meta = run_incident(A2Hybrid(script), incident, "N1", 1)
    assert len(trace) == 3 and not trace[0]["ok"]
    assert meta["repair_attempts"] == 1 and record.prediction.status == "diagnosed"
    assert "unique" in json.dumps(script.requests[1])


def test_context_limit(incident):
    script = Script()
    system = A2Hybrid(script)
    system.max_prompt_tokens = 1
    record, trace, meta = run_incident(system, incident, "N1", 1)
    assert not trace and not script.requests
    assert meta["stop_reason"] == "context_limit" and record.prediction.status == "escalate"


def test_matrix(tmp_path, monkeypatch):
    cases = [tmp_path / f"case_{i}" for i in range(36)]
    monkeypatch.setattr(dev, "OUT", tmp_path)
    monkeypatch.setattr(dev, "list_incidents", lambda p: cases)
    monkeypatch.setattr(dev, "freeze", lambda: {"split": "dev"})
    pending = dev.plan("A2-Hybrid")
    assert len(set(pending)) == 180
    assert {path.parts[-5] for *_, path in pending} == {"dev"}
    assert len(list(tmp_path.rglob("_run.json"))) == 5
    monkeypatch.setattr(dev, "freeze", lambda: {"split": "unexpected"})
    with pytest.raises(ValueError, match="Experiment changed"):
        dev.plan("A2-Hybrid")
