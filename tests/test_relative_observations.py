"""Regression checks for the relative clock shared by all four LLM systems."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from langchain_core.messages import ToolMessage

from agent.e1_nika import NikaReActAgent
from agent.graph import ReActAgent
from agent.prompts import FINAL_TOOL, build_system_prompt
from baselines.b1_single_shot import SingleShotBaseline
from baselines.b1_single_shot import build_system_prompt as single_shot_prompt
from baselines.observations import offset_seconds, parse_timestamp, public_observation
from tests.test_a2_agent import ScriptedModel, _ctx, ai, call
from tests.test_replay_backend import incident  # noqa: F401


def test_relative_time_is_invariant_to_capture_date_and_zone():
    samples = []
    for shift in (0, 600):
        ref = datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(days=shift)
        when = (ref - timedelta(milliseconds=4123)).astimezone(timezone(timedelta(hours=7)))
        payload = {
            "entries": [
                {
                    "evidence_id": "log:r1:123456",
                    "message": "peer down",
                    "timestamp": when.isoformat(),
                    "offset_from_alert_sec": 999,
                    "noise_seed": shift,
                    "raw": "private",
                }
            ],
            "collected_at": ref.isoformat(),
        }
        visible = public_observation(payload, ref)
        assert "timestamp" in payload["entries"][0]
        assert visible == {
            "entries": [
                {
                    "evidence_id": "log:r1:123456",
                    "message": "peer down",
                    "offset_from_alert_sec": -4.123,
                }
            ]
        }
        samples.append(visible)
    assert samples[0] == samples[1]


@pytest.mark.parametrize("stamp", [None, 42, "invalid", "2026-01-02T00:00:00"])
def test_unknown_times_never_become_absolute_or_zero(stamp):
    assert offset_seconds(stamp, parse_timestamp("2026-01-02T00:00:00Z")) is None
    assert offset_seconds("2026-01-02T00:00:00Z", parse_timestamp(stamp)) is None


@pytest.mark.parametrize("system", ["A2", "E1", "B1", "B1-log"])
def test_same_log_clock_for_all_models(incident, system):  # noqa: F811
    ctx = _ctx(incident)
    # Only the runner's public alert reaches the model. The reference is local.
    ctx.alert = {"summary": "test alarm"}
    if system in ("B1", "B1-log"):
        messages, _, _ = SingleShotBaseline(system == "B1-log").build_messages(ctx)
        observed = messages[-1]["content"]
        assert "-17.598s r1 ospfd" in observed
    else:
        script = [ai(call("search_logs", device="r1", query="AdjChg", limit=50))]
        if system == "E1":
            script.extend([ai(text="Check links."), ai(call("submit", is_anomaly=False))])
            model = ScriptedModel(script=script)
            NikaReActAgent(llm=model).diagnose(ctx)
        else:
            script.append(ai(call(FINAL_TOOL, status="escalate", fault_type="no_fault")))
            model = ScriptedModel(script=script)
            ReActAgent(llm=model).diagnose(ctx)
        observed = next(m.content for m in model.seen[1] if isinstance(m, ToolMessage))
        entries = json.loads(observed)["entries"]
        assert any(row["offset_from_alert_sec"] == -17.598 for row in entries)
    assert all(k not in observed for k in ("2026-11-25", "timestamp", "inc_0001", "window_start"))


def test_peering_port_rule_without_fixed_answers():
    a2 = build_system_prompt(15)
    for prompt in (a2, single_shot_prompt()):
        assert "local peering port" in " ".join(prompt.split())
        assert "bgp_tcp_blocked" in prompt and "bgp_neighbor_misconfig" in prompt
        assert "r1:eth4" not in prompt and "isp:eth1" not in prompt


def test_gap_counter_and_leave_one_out():
    from eval.audit_log_timing import gap_counts, timing_control

    assert gap_counts([0, 0, 10, 110, 1110, 2111]) == [1, 2, 3, 4]
    assert timing_control([[1], [11]], ["a", "b"])["correct"] == 0
    assert timing_control([[1], [2], [10], [11]], ["a", "a", "b", "b"])["correct"] == 4
