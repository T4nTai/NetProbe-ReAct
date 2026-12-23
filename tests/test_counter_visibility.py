"""Capture-order proxies must not reach diagnostic tools, including legacy Replay."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.a2_react import A2
from agent.llm import LLMResponse
from baselines.b1_single_shot import SingleShotBaseline
from demo.lab_snapshot import read_device
from eval.run_benchmark import run_incident
from tests.test_live_backend import FakeLabExecutor
from tools.live_backend import LiveBackend
from tools.network_tools import ToolSession, as_langchain_tools
from tools.replay_backend import ReplayBackend

pytest_plugins = ["tests.test_replay_backend"]

LEGACY = {
    "interfaces": ("interfaces", {"rx_packets": 987654321, "tx_packets": 987654322}),
    "bgp_summary": (
        "peers",
        {"msg_rcvd": 987654323, "msg_sent": 987654324, "peer_uptime": "10:11:12"},
    ),
}


@pytest.fixture
def legacy(incident: Path) -> Path:
    for category, (rows, counters) in LEGACY.items():
        path = incident / "snapshots" / category / "r1.json"
        data = json.loads(path.read_bytes())
        for row in data[rows]:
            assert row.keys().isdisjoint(counters)
            row.update(counters)
        path.write_text(json.dumps(data), encoding="utf-8")
    return incident


def assert_filtered(text: str) -> None:
    for _, counters in LEGACY.values():
        for k, v in counters.items():
            assert k not in text and str(v) not in text


def test_legacy_replay_matches_live_and_preserves_evidence(legacy: Path):
    replay = ReplayBackend(legacy)
    live = LiveBackend(lab=FakeLabExecutor())
    for method in ("get_interface_status", "get_bgp_summary", "get_acl"):
        actual = getattr(replay, method)("r1")
        expected = getattr(live, method)("r1")
        assert_filtered(json.dumps(actual))
        assert_filtered(json.dumps(expected))
        assert actual == {**expected, "collected_at": actual["collected_at"]}
    assert replay.observed_evidence_ids == live.observed_evidence_ids
    assert_filtered(json.dumps(read_device(replay, "r1")))
    assert replay.get_acl("r1")["chains"]["FORWARD"]["rules"][0]["pkts"] == 12
    for category, (_, counters) in LEGACY.items():
        path = legacy / "snapshots" / category / "r1.json"
        assert all(key in path.read_text(encoding="utf-8") for key in counters)


def test_filter_before_session_and_langchain(legacy: Path):
    session = ToolSession(ReplayBackend(legacy))
    proxy = {t.name: t for t in as_langchain_tools(session)}
    for method in ("get_interface_status", "get_bgp_summary"):
        direct = session.call(method, device="r1")
        adapter = json.loads(proxy[method].invoke({"device": "r1"}))
        assert "error" not in direct and "error" not in adapter
        assert_filtered(json.dumps([direct, adapter]))
    assert session.tool_calls == 4
    assert {"iface:r1:eth2", "bgp:r1:172.16.0.2"} <= session.observed_evidence_ids


def test_legacy_input_still_validated_before_filtering(legacy: Path):
    path = legacy / "snapshots/bgp_summary/r1.json"
    data = json.loads(path.read_bytes())
    data["peers"][0]["peer_uptime"] = "scenario_key"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="Private marker"):
        ReplayBackend(legacy).get_bgp_summary("r1")


@pytest.mark.parametrize("name", ["B1", "B1-log", "A2"])
def test_model_input_has_no_counter_fields(legacy: Path, name: str):
    class Client:
        model = "offline"
        calls = 0

        def complete(self, messages, json_mode=True):
            self.calls += 1
            text = "\n".join(m["content"] for m in messages)
            assert_filtered(text)
            if name == "A2" and self.calls == 1:
                return LLMResponse(
                    json.dumps(
                        {
                            "checks": [
                                {"tool": tool, "args": {"device": "r1"}}
                                for tool in ("get_interface_status", "get_bgp_summary", "get_acl")
                            ]
                        }
                    )
                )
            if name == "B1-log":
                assert "## LOGS" in text and "## ALERT" not in text
                assert not any(k in text for k in ("iface:", "bgp:", "acl:", "probe:"))
            else:
                assert "iface:r1:eth2" in text and "bgp:r1:172.16.0.2" in text
                assert "acl:r1:FORWARD:1" in text
            return LLMResponse('{"status":"escalate","fault_type":"no_fault"}')

    client = Client()
    system = A2(client) if name == "A2" else SingleShotBaseline(name == "B1-log", client)
    run_incident(system, legacy, "N1", 1)
    assert client.calls == (2 if name == "A2" else 1)
