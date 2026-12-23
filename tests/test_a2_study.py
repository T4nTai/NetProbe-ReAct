"""No API access, no generated incidents and no changes to the official agents."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.a2_prompt import system_prompt
from agent.a2_react import A2
from baselines.base import FatalSystemError
from eval.a2_report import agreement, expected, paired, replay, score_all, strict
from eval.a2_study import (
    DEV,
    Guard,
    Preview,
    dev_cases,
    diagnose_standard,
    folder,
    freeze,
    prompts,
    standard_plan,
)
from eval.a2_variants import VariantReplay, diagnose_variant, signal, variant_plan
from eval.evaluator import GroundTruthStore
from tools.replay_backend import ReplayBackend
from tools.schemas import BenchmarkRun


def test_study_arms_keep_production_prompt_unchanged():
    full = system_prompt()
    arms = prompts()
    assert len(set(arms.values())) == 4
    assert arms["full"] == full == A2(Preview()).prompt
    assert "Compare both ends" in arms["no_topology_hints"]
    assert "Compare both ends" not in arms["no_hints"]
    assert "10000/40000" not in arms["no_topology_hints"]
    assert "65001" not in arms["no_topology_hints"]
    assert "causing a detour" not in arms["minimal"]
    for prompt in arms.values():
        schema = json.loads(prompt[prompt.index('{"fault_types":') :])
        assert len(schema["tools"]) == 10
        assert len(schema["fault_types"]) == 9
        assert "requires_approval" in prompt


@pytest.mark.parametrize(
    "blocked",
    [
        "label.json",
        "root_cause_node",
        "inc_" + "a" * 32,
        '"peer_uptime":100',
        '"rx_packets":15',
        "2026-12-18T15:01:33",
        "sk-" + "x" * 32,
    ],
)
def test_guard_rejects_sensitive_fields_before_client(blocked):
    client = Mock()
    guard = Guard(client, "test")
    with pytest.raises(FatalSystemError):
        guard.complete(
            [{"role": "system", "content": "test"}, {"role": "user", "content": blocked}]
        )
    client.complete.assert_not_called()


def test_immutable_run_config(tmp_path):
    case = tmp_path / "public"
    case.mkdir()
    (case / "alert.json").write_text("{}")
    (case / "probes.json").write_text("{}")
    plan = {("full", "N1", 1): [case]}
    root = tmp_path / "out"
    template = {"full": "fixed"}
    fingerprint = freeze(root, plan, template)
    assert freeze(root, plan, template) == fingerprint
    with pytest.raises(ValueError, match="Frozen"):
        freeze(root, plan, {"full": "changed"})
    (case / "alert.json").write_text('{"changed":true}')
    with pytest.raises(ValueError, match="Frozen"):
        freeze(root, plan, template)


def test_agreement_and_accuracy_account_for_abstentions():
    def score(case, run, correct=True, status="diagnosed"):
        return SimpleNamespace(
            incident_id=case,
            run_id=run,
            status=status,
            rca_correct=correct,
            pred_fault_type="no_fault" if status == "escalate" else "link_down_local",
            pred_top1="r1" if correct else "isp",
        )

    stable = [score("a", i) for i in (1, 2, 3)]
    flip = [score("b", i, i != 2) for i in (1, 2, 3)]
    skipped = [score("c", i, status="escalate") for i in (1, 2, 3)]
    assert not strict(skipped[0])
    assert agreement(stable + flip + skipped) == 1 / 3
    with pytest.raises(ValueError):
        agreement(stable[:-1])
    assert paired([stable[0], flip[0]], [flip[1], stable[1]]) == {
        "both_correct": 1,
        "lost": 1,
        "gained": 0,
        "both_wrong": 0,
    }


@pytest.fixture(scope="module")
def plan():
    if not (DEV / "index.json").is_file():
        pytest.skip("requires unpacked dev v4")
    return variant_plan(dev_cases())


def test_dev_only_run_counts_and_label_isolation(plan, monkeypatch):
    old = Path.read_text

    def checked(self, *args, **kwargs):
        assert self.name not in {"label.json", "labels_index.json"}
        return old(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", checked)
    cases = dev_cases()
    assert sum(map(len, standard_plan(cases).values())) == 432
    assert sum(map(len, plan.values())) == 115
    assert all(case.parent == DEV for members in plan.values() for case in members)
    full = system_prompt()
    for key, func in [
        (("full", "N0", 1), diagnose_standard),
        (("move_bgp", "N1", 1), diagnose_variant),
    ]:
        record, calls, meta = func(Guard(Preview(), full), key, plan["move_bgp", "N1", 1][0])
        assert len(calls) == record.runtime_metrics.tool_calls == 10
        assert all(call["ok"] for call in calls)
        assert meta["llm_calls"] == 4


def test_counterfactuals_are_paired_consistent_and_read_only(plan):
    truth = GroundTruthStore(DEV)
    for (arm, noise, _), cases in plan.items():
        if arm in {"reverse", "extra_noise", "control"}:
            continue
        for case in cases:
            src = ReplayBackend(case)
            original = signal(src)
            overlay = VariantReplay(case, arm)
            assert not overlay.search_logs()["entries"]
            kind, node, iface = signal(overlay)
            assert kind == original[0]
            assert signal(ReplayBackend(case)) == original
            label, ids = expected(truth, case, noise, arm)
            assert label.root_cause_node == node
            assert all(set(g) <= ids for g in label.ground_truth_evidence.required_groups)
            if arm == "move_bgp":
                assert original[1] == "isp" and node == "r1"
                assert truth.label(case.name).root_cause_node == "isp"
            elif arm == "asn":
                assert (
                    overlay.get_bgp_summary(node)["peers"][0]["remote_as"]
                    != src.get_bgp_summary(node)["peers"][0]["remote_as"]
                )
            else:

                def port(backend):
                    return next(
                        p
                        for p in backend.get_ospf_interface(node)["interfaces"]
                        if p["ifname"] == iface
                    )

                assert port(overlay) != port(src)
                if arm == "mtu":
                    link = next(
                        p
                        for p in overlay.get_interface_status(node)["interfaces"]
                        if p["ifname"] == iface
                    )
                    assert link["mtu"] == port(overlay)["mtu_bytes"]


def test_log_controls_keep_ids_and_do_not_modify_input(plan):
    case = plan["reverse", "N1", 1][0]
    logs = ReplayBackend(case)._load_logs()
    reverse = VariantReplay(case, "reverse")
    assert reverse.search_logs(limit=7, offset=3)["entries"] == logs[::-1][3:10]
    extra = VariantReplay(case, "extra_noise")._load_logs()
    assert len(extra) == 1000
    assert len({r["evidence_id"] for r in extra}) == 1000
    assert all(r in extra for r in logs)
    assert logs == ReplayBackend(case)._load_logs()


def test_report_accounts_for_missing_runs_and_refuses_changed_manifest(tmp_path, plan):
    cases = plan["control", "N1", 1][:2]
    key = ("full", "N1", 1)
    target = folder(tmp_path, key)
    target.mkdir(parents=True)
    manifest = BenchmarkRun(
        system="A2",
        split="dev",
        noise_level="N1",
        run_id=1,
        incident_ids=[case.name for case in cases],
    )
    (target / "_run.json").write_text(manifest.model_dump_json())
    truth = GroundTruthStore(DEV)
    rows = score_all(tmp_path, {key: cases}, "offline", truth)
    assert len(rows) == 2
    assert all(s.status == "missing" and not strict(s) for _, s, _ in rows)
    with pytest.raises(ValueError, match="Plan mismatch"):
        score_all(tmp_path, {key: cases[:1]}, "offline", truth)


def test_replay_rejects_unseen_evidence(tmp_path, plan):
    case = plan["reverse", "N1", 1][0]
    rec, calls, _ = diagnose_variant(Guard(Preview(), system_prompt()), ("reverse", "N1", 1), case)
    path = tmp_path / (case.name + ".json")
    log = path.with_suffix(".calls.jsonl")
    log.write_text("\n".join(map(json.dumps, calls)))
    assert replay(path, rec, "reverse", case)
    calls[0]["evidence_ids"].append("log:r1:999999")
    log.write_text("\n".join(map(json.dumps, calls)))
    with pytest.raises(ValueError, match="Tool history mismatch"):
        replay(path, rec, "reverse", case)
