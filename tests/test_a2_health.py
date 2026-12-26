"""Regression tests for A2 health claims, independent of ground truth labels."""

import json

import pytest

from agent.graph import ReActAgent
from agent.prompts import FINAL_TOOL
from tests.test_a2_agent import ScriptedModel, _ctx, ai, call
from tests.test_replay_backend import incident  # noqa: F401

PING = "probe:ping:h1:h2"
TRACE = "probe:trace:h1:h2"
ping = call("ping", src="h1", dst="h2")
trace = call("traceroute", src="h1", dst="h2")


def healthy(*ids, acl=None):
    return ai(
        call(
            FINAL_TOOL,
            status="no_fault",
            fault_type="no_fault",
            evidence=[{"evidence_id": eid, "summary": "checked path"} for eid in ids],
            ruled_out=[]
            if acl is None
            else [
                {
                    "hypothesis": "acl_block_traffic",
                    "reason": "inspected path",
                    "evidence_ids": [acl],
                }
            ],
        )
    )


@pytest.fixture()
def ctx(incident):  # noqa: F811
    context = _ctx(incident)
    context.alert = {"symptom_type": "degraded_or_alarm"}
    path = incident / "probes.json"
    probes = json.loads(path.read_bytes())
    probes["ping"]["h1->h2"].update(transmitted=5, received=5, loss_pct=0)
    path.write_text(json.dumps(probes), encoding="utf-8")
    return context


def run(ctx, *script, attempts=1):
    return ReActAgent(
        llm=ScriptedModel(script=list(script)), max_submit_attempts=attempts
    ).diagnose(ctx)


def test_trace_then_repair_with_real_ping(ctx):
    out = run(ctx, ai(trace), healthy(TRACE), ai(ping), healthy(PING), attempts=2)
    assert out.diagnosis.status == "no_fault"
    assert out.metadata["zero_loss_ping_ids"] == [PING]
    assert out.metadata["no_fault_rejections"] == 1
    assert ctx.session.tool_calls == 2


def test_trace_only_ends_when_out_of_budget(ctx):
    ctx.session.max_calls = 1
    out = run(ctx, ai(trace), healthy(TRACE), attempts=3)
    assert out.diagnosis.status == "escalate"
    assert "budget exhausted" in out.metadata["stop_reason"]
    assert out.metadata["llm_turns"] == 2
    assert out.metadata["refused_calls"] == 0


def test_must_cite_primary_ping_from_this_session(ctx):
    out = run(ctx, ai(ping, trace), healthy(TRACE))
    assert out.diagnosis.status == "escalate"
    assert out.metadata["no_fault_rejections"] == 1


def test_missing_ping_not_supported_by_invented_id(ctx):
    out = run(ctx, ai(trace), healthy(PING))
    assert out.diagnosis.status == "escalate"
    assert out.metadata["invalid_citation_attempts"] == 1


@pytest.mark.parametrize("loss,received", [(20, 4), (100, 0), (0, 3), (100, 5)])
def test_bad_probe_cannot_be_hidden_behind_clean_ping(ctx, monkeypatch, loss, received):
    backend = ctx.session.backend
    original = backend.ping

    def probe(src, dst):
        data = original(src, dst)
        if dst == "h3":
            data.update(loss_pct=loss, received=received)
        return data

    monkeypatch.setattr(backend, "ping", probe)
    out = run(ctx, ai(call("ping", 1, src="h1", dst="h3"), ping), healthy(PING))
    assert out.diagnosis.status == "escalate"
    assert out.metadata["zero_loss_ping_ids"] == [PING]


def test_failed_collection_cannot_certify_health(ctx, monkeypatch):
    monkeypatch.setattr(ctx.session.backend, "ping", lambda **kwargs: {"error": "offline"})
    out = run(ctx, ai(trace, ping), healthy(TRACE))
    assert out.diagnosis.status == "escalate"
    assert out.metadata["zero_loss_ping_ids"] == []


def test_failed_trace_blocks_healthy(ctx, monkeypatch):
    monkeypatch.setattr(
        ctx.session.backend, "traceroute", lambda **kwargs: {"evidence_id": TRACE, "reached": False}
    )
    assert run(ctx, ai(ping, trace), healthy(PING)).diagnosis.status == "escalate"


def test_cannot_exclude_acl_with_trace_or_ping(ctx):
    out = run(ctx, ai(ping, trace), healthy(PING, acl=TRACE))
    assert out.diagnosis.status == "escalate"


def test_acl_exclusion_needs_an_observed_acl(ctx, monkeypatch):
    policy = "acl:r1:FORWARD:policy"
    monkeypatch.setattr(
        ctx.session.backend,
        "get_acl",
        lambda **kwargs: {
            "chains": {"FORWARD": {"evidence_id": policy, "policy": "ACCEPT", "rules": []}}
        },
    )
    out = run(ctx, ai(ping, call("get_acl", device="r1")), healthy(PING, acl=policy))
    assert out.diagnosis.status == "no_fault"


def test_drop_rule_blocks_healthy(ctx):
    out = run(ctx, ai(ping, call("get_acl", device="r1")), healthy(PING))
    assert out.diagnosis.status == "escalate"


def test_same_agent_cannot_reuse_previous_measurements(ctx, incident):  # noqa: F811
    agent = ReActAgent(
        llm=ScriptedModel(script=[ai(ping), healthy(PING), ai(trace), healthy(TRACE)]),
        max_submit_attempts=1,
    )
    assert agent.diagnose(ctx).diagnosis.status == "no_fault"
    assert agent.diagnose(_ctx(incident)).diagnosis.status == "escalate"


def test_submission_cannot_use_ping_from_same_turn(ctx):
    mixed = ai(ping, healthy(PING).tool_calls[0])
    out = run(ctx, mixed, healthy(PING), attempts=2)
    assert out.diagnosis.status == "escalate"
    assert out.metadata["zero_loss_ping_ids"] == []
    assert ctx.session.tool_calls == 0


def test_clean_probe_does_not_authorize_unrelated_acl_claim(ctx):
    out = run(ctx, ai(ping), healthy(PING, acl=PING), healthy(PING), attempts=2)
    assert out.diagnosis.status == "no_fault"
    assert out.metadata["no_fault_rejections"] == 1
    assert not out.diagnosis.ruled_out


def test_refused_probe_is_not_a_measurement(ctx):
    ctx.session.max_calls = 1
    out = run(ctx, ai(trace, ping), healthy(TRACE))
    assert out.diagnosis.status == "escalate"
    assert out.metadata["refused_calls"] == 1
    assert out.metadata["tool_calls"] == 1
    assert out.metadata["zero_loss_ping_ids"] == []


def test_measured_loss_allows_corrected_fault_at_budget_limit(ctx, monkeypatch):
    from tests.test_a2_agent import GOOD, LOOK

    ctx.session.max_calls = 2
    monkeypatch.setattr(
        ctx.session.backend,
        "ping",
        lambda **kwargs: {
            "src": "h1",
            "dst": "h2",
            "evidence_id": PING,
            "transmitted": 5,
            "received": 0,
            "loss_pct": 100.0,
        },
    )
    out = run(ctx, ai(ping, LOOK), healthy(PING), ai(call(FINAL_TOOL, 1, **GOOD)), attempts=2)
    assert out.diagnosis.status == "diagnosed"
    assert out.metadata["no_fault_rejections"] == 1
    assert ctx.session.tool_calls == 2
