"""Offline checks for the common 15-call benchmark; never use a real provider."""

import json
from pathlib import Path

import pytest

from agent.llm import LLMConfig, LLMResponse
from baselines.b1_single_shot import CANDIDATE_EXAMPLE, CANDIDATE_RULE, SingleShotBaseline
from baselines.base import FatalSystemError
from eval.comparison import LAB_CONTEXT, LLMS, SYSTEMS, comparison_system
from eval.evaluator import GroundTruthStore, audit_comparison, build_report, evaluate
from eval.run_benchmark import run_benchmark, run_incident
from tests.test_evaluator import FAULT_LABEL

pytest_plugins = ["tests.test_replay_backend"]


class Offline:
    model = "mock-model"

    def __init__(self, **kwargs):
        self.config = LLMConfig("do-not-serialize", model=self.model, **kwargs)
        self.requests = []

    def complete(self, messages, json_mode=True):
        self.requests.append(messages)
        assert messages[0]["content"].startswith(LAB_CONTEXT)
        return LLMResponse('{"status":"escalate","fault_type":"no_fault"}')


@pytest.mark.parametrize("method", LLMS)
def test_all_comparison_prompts_request_local_interface(method, incident):
    client = Offline()
    system = comparison_system(method, client)
    run_incident(system, incident, "N1", 1)
    prompt = client.requests[0][0]["content"]
    assert system.protocol == "comparison-15-v2"
    assert CANDIDATE_RULE in prompt
    assert CANDIDATE_EXAMPLE in prompt
    assert json.loads(CANDIDATE_EXAMPLE)["interface"] == "ethN"


@pytest.mark.parametrize("noise,count", [("N0", 4), ("N1", 6), ("N2", 6)])
def test_matched_pages_and_budget(incident: Path, noise, count):
    log_ids = []
    for system, extra in [("B1", 9), ("B1-log", 0)]:
        client = Offline()
        record, calls, meta = run_incident(comparison_system(system, client), incident, noise, 1)
        metrics = record.runtime_metrics
        assert len(calls) == metrics.tool_calls == count + extra
        assert metrics.preload_calls == metrics.refused_calls == 0
        assert meta["log_lines_read"] == count * 50
        assert meta["log_lines_total"] == meta["log_lines_read"] + meta["log_lines_unsampled"]
        user = client.requests[0][1]["content"]
        assert ("## TOPOLOGY" in user) == bool(extra)
        assert "inc_0001" not in user and "window_start" not in user
        ids = set(metrics.observed_evidence_ids)
        assert ("topo:lab" in ids) == bool(extra)
        log_ids.append({i for i in ids if i.startswith("log:")})
    assert log_ids[0] == log_ids[1] and len(log_ids[0]) == count * 50


@pytest.mark.parametrize("logs_only,reads", [(True, 10), (False, 71)])
def test_full_input_counts_preloads(incident: Path, logs_only, reads):
    client = Offline()
    system = SingleShotBaseline(logs_only, client)
    system.context = LAB_CONTEXT
    record, calls, meta = run_incident(system, incident, "N1", 1)
    assert record.runtime_metrics.preload_calls == meta["preload_calls"] == reads
    assert not calls and record.runtime_metrics.tool_calls == 0


def test_ids_trimmed_by_prompt_are_not_observed(incident: Path, monkeypatch):
    monkeypatch.setenv("LLM_MAX_PROMPT_TOKENS", "4800")
    client = Offline()
    record, calls, meta = run_incident(comparison_system("B1-log", client), incident, "N2", 1)
    assert len(calls) == 6 and meta["log_lines_dropped"] > 0
    visible = {line.split()[0] for line in client.requests[0][1]["content"].splitlines()[1:]}
    assert set(record.runtime_metrics.observed_evidence_ids) == visible


@pytest.mark.parametrize("kwargs", [{"temperature": 0.8}, {"thinking": "enabled"}])
def test_llm_settings(kwargs):
    with pytest.raises(FatalSystemError):
        comparison_system("B1", Offline(**kwargs))


def test_comparison_matrix_and_protocol_isolation(incident: Path, tmp_path: Path):
    (incident / "label.json").write_text(json.dumps(FAULT_LABEL), encoding="utf-8")
    out = tmp_path / "matrix"
    for name in SYSTEMS:
        system = comparison_system(name, Offline())
        for noise, runs in [(["N0", "N2"], 1), (["N1"], 3 if name in LLMS else 1)]:
            summary = run_benchmark(system, incident.parent, out, noise, runs=runs, verbose=False)
            assert not summary.failed
    truth = GroundTruthStore(incident.parent)
    result = evaluate(out.rglob("*.json"), truth)
    assert len(result.runs) == len(result.scores) == 24
    assert not audit_comparison(result, truth.incident_ids())
    manifest = out / "dev/B1/N1/run1/_run.json"
    assert "do-not-serialize" not in manifest.read_text()
    before = manifest.read_bytes()
    with pytest.raises(ValueError, match="Different protocol"):
        run_benchmark(
            SingleShotBaseline(False, Offline()), incident.parent, out, ["N1"], resume=True
        )
    assert manifest.read_bytes() == before
    assert all(g["overall"]["above_15_total"] == 0 for g in build_report(result)["groups"])
    llm = next(r for r in result.runs if r.system == "A2")
    llm.model = "changed"
    assert any("models differ" in e for e in audit_comparison(result, truth.incident_ids()))
    result.runs.pop()
    assert any("Missing run" in e for e in audit_comparison(result, truth.incident_ids()))
    assert audit_comparison(result, {"inc_other"})
