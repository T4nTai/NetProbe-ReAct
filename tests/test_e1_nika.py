"""Tests for E1 (NIKA-ReAct re-implementation) with a scripted fake chat model."""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from agent.e1_nika import (
    NIKA_DIAGNOSIS_PROMPT,
    NIKA_TRUNCATION_NUDGE,
    NikaReActAgent,
    SubmitArgs,
    check_submission,
    to_diagnosis,
)
from agent.prompts import build_system_prompt, lab_context
from baselines.base import FatalSystemError, get_system
from eval.run_benchmark import run_benchmark
from tests.test_a2_agent import ScriptedModel, _ctx, ai, call
from tests.test_replay_backend import incident  # noqa: F401  (pytest fixture)
from tools.schemas import PredictionRecord

SUBMIT_FAULT = {
    "is_anomaly": True,
    "root_causes": [
        {"resource_id": "sw1", "fault_type": "link_down_remote"},
        {"resource_id": "r2", "fault_type": "link_down_remote"},
    ],
}
REPORT = "sw1 port eth2 is down; r2 lost carrier. Root cause: sw1 link_down_remote."


def _phases(model: ScriptedModel) -> tuple[list, list]:
    """Split the conversations the model saw into the diagnosis and submission phases."""
    diag = [m for m in model.seen if NIKA_DIAGNOSIS_PROMPT in str(m[0].content)]
    sub = [m for m in model.seen if NIKA_DIAGNOSIS_PROMPT not in str(m[0].content)]
    return diag, sub


@pytest.mark.parametrize(
    ("args", "ok", "fragment"),
    [
        (SUBMIT_FAULT, True, "success"),
        ({"is_anomaly": False, "root_causes": []}, True, "success"),
        ({"is_anomaly": False}, True, "success"),
        (
            {"is_anomaly": False, "root_causes": SUBMIT_FAULT["root_causes"]},
            False,
            "requires root_causes=[]",
        ),
        ({"is_anomaly": True, "root_causes": []}, False, "at least one"),
        (
            {
                "is_anomaly": True,
                "root_causes": [{"resource_id": "r9", "fault_type": "link_down_local"}],
            },
            False,
            "unknown",
        ),
        (
            {"is_anomaly": True, "root_causes": [{"resource_id": "r1", "fault_type": "no_fault"}]},
            False,
            "unknown",
        ),
        (
            {"is_anomaly": True, "root_causes": [SUBMIT_FAULT["root_causes"][0]] * 2},
            False,
            "duplicate",
        ),
        ({"root_causes": []}, False, "invalid arguments"),
    ],
)
def test_submit_rules_follow_nika(args: dict, ok: bool, fragment: str) -> None:
    sub, message = check_submission(args)
    assert (sub is not None) is ok
    assert fragment in message


def test_submission_maps_to_diagnosis() -> None:
    diag = to_diagnosis(SubmitArgs.model_validate(SUBMIT_FAULT))
    assert diag.fault_type == "link_down_remote" and diag.top3_nodes == ["sw1", "r2"]
    assert [c.confidence for c in diag.candidates] == [1.0, 0.5]
    assert diag.evidence == [] and diag.recommended_actions == []  # NIKA submits neither
    healthy = to_diagnosis(SubmitArgs(is_anomaly=False))
    assert (healthy.status, healthy.fault_type, healthy.top1_node) == (
        "no_fault",
        "no_fault",
        "none",
    )


def test_prompts_share_lab_context_with_a2() -> None:
    assert lab_context() in build_system_prompt(15)  # A2 and E1 differ only in strategy


def test_two_phases_end_to_end(incident: Path) -> None:  # noqa: F811
    model = ScriptedModel(
        script=[
            ai(call("get_interface_status", 0, device="sw1"), text="Checking sw1."),
            ai(text=REPORT),  # plain text ends the diagnosis phase
            ai(call("submit", 1, **SUBMIT_FAULT)),
        ]
    )
    ctx = _ctx(incident)
    out = NikaReActAgent(llm=model).diagnose(ctx)

    assert out.diagnosis.fault_type == "link_down_remote" and out.diagnosis.top1_node == "sw1"
    assert ctx.session.tool_calls == 1
    assert out.metadata["llm_calls"] == {"diagnosis": 2, "submission": 1}
    assert out.metadata["report"] == REPORT
    assert (out.prompt_tokens, out.completion_tokens) == (300, 30)

    diag, sub = _phases(model)
    system = diag[0][0].content
    assert system.startswith(NIKA_DIAGNOSIS_PROMPT) and lab_context() in system
    assert "at most 15 tool calls" in system
    # The submission phase is a fresh conversation: report + frozen context, no network data.
    assert isinstance(sub[0][0], SystemMessage) and len(sub[0]) == 2
    user = sub[0][1].content
    assert user.startswith(f"Based on the diagnosis report: {REPORT}")
    assert '"fault_ontology"' in user and '"resources"' in user
    assert "iface:sw1:eth2" not in user
    assert model.bound == ["submit"]  # the last bind_tools call (submission phase)


def test_rejected_submit_is_retried(incident: Path) -> None:  # noqa: F811
    model = ScriptedModel(
        script=[
            ai(text=REPORT),
            ai(call("submit", 0, is_anomaly=True, root_causes=[])),
            ai(call("submit", 1, **SUBMIT_FAULT)),
        ]
    )
    out = NikaReActAgent(llm=model).diagnose(_ctx(incident))
    assert out.metadata["submit_rejects"] == 1
    feedback = [m for m in model.seen[-1] if isinstance(m, ToolMessage)][-1].content
    assert feedback.startswith("Submission rejected")


def test_reject_limit_means_no_submission(incident: Path) -> None:  # noqa: F811
    bad = [ai(call("submit", i, is_anomaly=True)) for i in range(5)]
    model = ScriptedModel(script=[ai(text=REPORT), *bad, ai(call("submit", 9, **SUBMIT_FAULT))])
    with pytest.raises(RuntimeError, match="no valid submission"):
        NikaReActAgent(llm=model).diagnose(_ctx(incident))


def test_empty_reply_gets_nika_truncation_nudge(incident: Path) -> None:  # noqa: F811
    model = ScriptedModel(
        script=[ai(text=""), ai(text=REPORT), ai(call("submit", 0, **SUBMIT_FAULT))]
    )
    out = NikaReActAgent(llm=model).diagnose(_ctx(incident))
    assert out.metadata["truncation_retries"] == 1
    assert isinstance(model.seen[1][-1], HumanMessage)
    assert model.seen[1][-1].content == NIKA_TRUNCATION_NUDGE


def test_max_steps_uses_latest_text_as_report(incident: Path) -> None:  # noqa: F811
    looping = [ai(call("get_topology", i), text=f"step {i}") for i in range(3)]
    model = ScriptedModel(script=[*looping, ai(call("submit", 9, **SUBMIT_FAULT))])
    out = NikaReActAgent(llm=model, max_steps=3).diagnose(_ctx(incident))
    assert out.metadata["report"] == "step 2"
    assert out.metadata["llm_calls"]["diagnosis"] == 3


def test_fatal_api_error(incident: Path) -> None:  # noqa: F811
    class Rejected(Exception):
        status_code = 402

    with pytest.raises(FatalSystemError):
        NikaReActAgent(llm=ScriptedModel(script=[], error=Rejected("no credit"))).diagnose(
            _ctx(incident)
        )


def test_registry_and_runner(incident: Path, tmp_path: Path) -> None:  # noqa: F811
    assert get_system("E1").name == "E1"
    model = ScriptedModel(script=[ai(text=REPORT), ai(call("submit", 0, **SUBMIT_FAULT))])
    summary = run_benchmark(
        NikaReActAgent(llm=model), incident.parent, tmp_path, ["N1"], verbose=False
    )
    assert summary.written == 1 and not summary.failed
    path = tmp_path / "dev" / "E1" / "N1" / "run1" / "inc_0001.json"
    record = PredictionRecord.model_validate_json(path.read_text(encoding="utf-8"))
    assert record.system == "E1" and record.prediction.top1_node == "sw1"
