"""Tests for tools/network_tools.py: validation, budget, call log, metrics, adapters."""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import Mock

import pytest

from tests.test_live_backend import FakeLabExecutor
from tests.test_replay_backend import incident  # noqa: F401  (pytest fixture)
from tools.backend_base import (
    VALID_ACL_DEVICES,
    VALID_BGP_ROUTERS,
    VALID_DEVICES,
    VALID_OSPF_ROUTERS,
    VALID_ROUTERS,
    ToolBackend,
)
from tools.live_backend import LiveBackend
from tools.network_tools import (
    TOOL_NAMES,
    TOOL_SPECS,
    ToolSession,
    as_langchain_tools,
    make_session,
    openai_tool_specs,
)
from tools.replay_backend import ReplayBackend, list_incidents
from tools.schemas import PredictionRecord

DEV_DIR = Path(__file__).resolve().parent.parent / "data" / "dev"


def test_specs_cover_the_10_backend_tools() -> None:
    assert len(TOOL_NAMES) == 10
    assert set(TOOL_NAMES) == set(ToolBackend.__abstractmethods__)
    assert all(len(spec.description) > 40 for spec in TOOL_SPECS.values())


@pytest.mark.parametrize(
    ("name", "devices"),
    [
        ("get_acl", VALID_ACL_DEVICES),
        ("get_routes", VALID_ROUTERS),
        ("get_bgp_summary", VALID_BGP_ROUTERS),
        ("get_ospf_neighbors", VALID_OSPF_ROUTERS),
        ("get_ospf_interface", VALID_OSPF_ROUTERS),
    ],
)
def test_scope_mismatch_costs_one_slot_and_never_reaches_backend(name, devices):
    backend = Mock(spec=ToolBackend)
    for device in VALID_DEVICES - devices:
        session = ToolSession(backend)
        args = {"device": device}
        if name == "get_routes":
            args["prefix"] = None
        result = session.call_raw(name, args)
        assert result["error"].startswith(f"Invalid arguments for {name}")
        assert session.tool_calls == 1 and not session.call_log[0].ok
        assert not session.observed_evidence_ids
    getattr(backend, name).assert_not_called()


def test_successful_calls_are_logged_and_tracked(incident: Path) -> None:  # noqa: F811
    session = ToolSession(ReplayBackend(incident))
    out = session.call("get_interface_status", device=" SW1 ")  # normalized
    assert out["interfaces"][0]["evidence_id"] == "iface:sw1:eth2"
    assert out["remaining_tool_calls"] == 14
    session.call("ping", src="H1", dst="10.1.4.10")
    session.call("get_topology")

    assert session.tool_calls == 3
    assert [r.tool for r in session.call_log] == ["get_interface_status", "ping", "get_topology"]
    assert all(r.ok for r in session.call_log)
    assert session.call_log[0].args == {"device": "sw1"}
    assert session.observed_evidence_ids == {"iface:sw1:eth2", "probe:ping:h1:h2", "topo:lab"}


@pytest.mark.parametrize(
    ("tool", "kwargs", "fragment"),
    [
        ("get_acl", {"device": "r9"}, "Invalid arguments for get_acl"),
        ("get_routes", {"device": "sw1"}, "Invalid arguments for get_routes"),
        ("search_logs", {"limit": 500}, "limit"),
        ("search_logs", {"color": "red"}, "color"),
        ("get_topology", {"device": "r1"}, "Invalid arguments"),
        ("ping", {"src": "h1"}, "dst"),
        ("reboot_router", {"device": "r1"}, "Unknown tool"),
        ("get_ospf_neighbors", {"device": "isp"}, "Invalid arguments for get_ospf_neighbors"),
    ],
)
def test_errors_are_returned_and_counted(
    incident: Path,  # noqa: F811
    tool: str,
    kwargs: dict[str, Any],
    fragment: str,
) -> None:
    session = ToolSession(ReplayBackend(incident))
    out = session.call(tool, **kwargs)
    assert fragment in out["error"]
    assert session.tool_calls == 1
    assert session.call_log[0].ok is False
    assert session.observed_evidence_ids == set()


def test_budget_is_hard_and_counts_invalid_calls(incident: Path) -> None:  # noqa: F811
    session = ToolSession(ReplayBackend(incident), max_calls=3)
    session.call("get_acl", device="bad")
    session.call("get_topology")
    session.call("nope")
    assert session.budget_exhausted

    refused = session.call("get_topology")
    assert refused["budget_exhausted"] is True
    assert "give your final diagnosis" in refused["error"]
    assert session.tool_calls == 3
    assert session.refused_calls == 1


@pytest.mark.parametrize("max_calls", [1, 2])
def test_concurrent_calls_reserve_budget_before_backend_execution(max_calls: int) -> None:
    started = Event()
    release = Event()

    class BlockingBackend(LiveBackend):
        def get_interface_status(self, device: str) -> dict[str, Any]:
            if device == "r1":
                started.set()
                if not release.wait(timeout=10):
                    raise TimeoutError("Test did not release the first call")
            return {"evidence_id": f"iface:{device}:eth1"}

    session = ToolSession(BlockingBackend(lab=FakeLabExecutor()), max_calls=max_calls)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(session.call, "get_interface_status", device="r1")
        try:
            assert started.wait(timeout=5)
            assert session.tool_calls == 1
            second = pool.submit(session.call, "get_interface_status", device="r2")
            result = second.result(timeout=5)
            if max_calls == 1:
                assert result["budget_exhausted"] is True
                assert session.refused_calls == 1
            else:
                assert result["evidence_id"] == "iface:r2:eth1"
                assert session.runtime_metrics().observed_evidence_ids == ["iface:r2:eth1"]
            assert session.tool_calls == max_calls
            assert session.remaining_calls == 0
        finally:
            release.set()
        assert first.result(timeout=5)["remaining_tool_calls"] == 0

    records = session.call_log_dicts()
    assert [r["index"] for r in records] == list(range(1, max_calls + 1))
    assert [r["args"]["device"] for r in records] == ["r1", "r2"][:max_calls]
    assert all(r["ok"] and r["error"] is None for r in records)


def test_backend_exceptions_do_not_crash(incident: Path) -> None:  # noqa: F811
    class Broken(ReplayBackend):
        def get_acl(self, device: str) -> dict[str, Any]:
            raise TimeoutError("docker exec timed out")

    session = ToolSession(Broken(incident))
    out = session.call("get_acl", device="r1")
    assert "TimeoutError" in out["error"]
    assert session.call_log[0].ok is False


def test_runtime_metrics_feed_a_valid_prediction(incident: Path) -> None:  # noqa: F811
    session = ToolSession(ReplayBackend(incident))
    session.call("get_interface_status", device="sw1")
    metrics = session.runtime_metrics(prompt_tokens=100, completion_tokens=20)
    assert metrics.tool_calls == 1
    assert metrics.total_tokens == 120
    assert metrics.observed_evidence_ids == ["iface:sw1:eth2"]

    record = PredictionRecord(
        incident_id="inc_0001",
        system="A2",
        noise_level="N1",
        prediction={"status": "escalate", "fault_type": "link_down_remote"},
        runtime_metrics=metrics,
    )
    assert record.runtime_metrics.observed_evidence_ids == ["iface:sw1:eth2"]
    json.dumps(session.call_log_dicts())  # call log is JSON-serializable


def test_same_session_logic_on_live_backend() -> None:
    session = ToolSession(LiveBackend(lab=FakeLabExecutor()))
    assert session.call("get_bgp_summary", device="r1")["peers"][0]["state"] == "Established"
    assert session.call("ping", src="r1", dst="h2")["evidence_id"] == "probe:ping:r1:h2"
    assert session.tool_calls == 2


def test_openai_tool_specs() -> None:
    specs = {s["function"]["name"]: s["function"] for s in openai_tool_specs()}
    assert set(specs) == set(TOOL_NAMES)
    logs = specs["search_logs"]["parameters"]
    assert logs["properties"]["limit"]["maximum"] == 50
    assert specs["get_topology"]["parameters"]["properties"] == {}
    assert specs["ping"]["parameters"]["required"] == ["src", "dst"]
    json.dumps(list(specs.values()))


def test_langchain_tools_share_the_session(incident: Path) -> None:  # noqa: F811
    pytest.importorskip("langchain_core")
    session = ToolSession(ReplayBackend(incident))
    tools = {t.name: t for t in as_langchain_tools(session)}
    assert set(tools) == set(TOOL_NAMES)

    out = json.loads(tools["get_acl"].invoke({"device": "r1"}))
    assert out["chains"]["FORWARD"]["rules"][0]["evidence_id"] == "acl:r1:FORWARD:1"
    out = json.loads(
        tools["search_logs"].invoke(
            {"device": "r1", "daemon": "ospfd", "query": "Full -> Deleted$"}
        )
    )
    assert out["returned"] == 1
    assert session.tool_calls == 2
    assert "acl:r1:FORWARD:1" in session.observed_evidence_ids


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    ("name", "arguments", "error"),
    [
        ("get_acl", {"device": " R1 "}, None),
        ("get_acl", {"device": "h1"}, "Invalid arguments for get_acl"),
        ("get_bgp_summary", {"device": "r4"}, "Invalid arguments for get_bgp_summary"),
        ("get_ospf_interface", {"device": "isp"}, "Invalid arguments for get_ospf_interface"),
        ("get_acl", {"device": "r9"}, "Invalid arguments for get_acl"),
        ("search_logs", {"limit": 500}, "limit"),
        ("ping", {"src": "h1"}, "dst"),
        ("get_topology", {"device": "r1"}, "Invalid arguments"),
        ("get_acl", {"device": "r1", "config": {}}, "config"),
        ("get_acl", {"device": "r1", "tool": "get_routes"}, "tool"),
        ("get_acl", "r1", "JSON object"),
        ("get_topology", {}, None),
    ],
)
def test_langchain_validation_is_counted_by_session(
    incident: Path,  # noqa: F811
    asynchronous: bool,
    name: str,
    arguments: Any,
    error: str | None,
) -> None:
    pytest.importorskip("langchain_core")
    session = ToolSession(ReplayBackend(incident))
    tool = {t.name: t for t in as_langchain_tools(session)}[name]
    output = asyncio.run(tool.ainvoke(arguments)) if asynchronous else tool.invoke(arguments)
    result = json.loads(output)

    assert session.tool_calls == 1
    assert result["remaining_tool_calls"] == 14
    assert tool.args_schema is TOOL_SPECS[name].args_model
    record = session.call_log[0]
    if error:
        assert error in result["error"]
        assert not record.ok
        assert not session.observed_evidence_ids
    else:
        assert "error" not in result
        assert record.ok
        if name == "get_acl":
            assert record.args == {"device": "r1"}


def test_langchain_invalid_calls_share_budget_with_direct_calls(incident: Path) -> None:  # noqa: F811
    pytest.importorskip("langchain_core")
    session = ToolSession(ReplayBackend(incident), max_calls=3)
    tools = {t.name: t for t in as_langchain_tools(session)}
    assert "error" in json.loads(tools["get_acl"].invoke({"device": "bad"}))
    assert "error" in json.loads(tools["get_topology"].invoke({"device": "r1"}))
    assert "error" not in session.call("get_topology")

    refused = json.loads(tools["get_acl"].invoke({"device": "bad"}))
    assert refused["budget_exhausted"] is True
    assert session.tool_calls == 3
    assert session.refused_calls == 1


def test_make_session_modes(incident: Path) -> None:  # noqa: F811
    assert isinstance(make_session("replay", incident, "N0").backend, ReplayBackend)
    with pytest.raises(ValueError):
        make_session("replay")
    with pytest.raises(ValueError):
        make_session("simulation")


@pytest.mark.skipif(not (DEV_DIR / "index.json").is_file(), reason="data/dev not extracted")
def test_session_on_real_dev_incident() -> None:
    session = make_session("replay", list_incidents(DEV_DIR)[0], "N2")
    page = session.call("search_logs", device="r2", daemon="ospfd", limit=50)
    assert page["returned"] <= 50
    session.call("traceroute", src="h1", dst="h4")
    assert session.tool_calls == 2
    assert all(r.ok for r in session.call_log)
