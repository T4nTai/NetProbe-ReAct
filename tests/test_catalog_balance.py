"""Offline regression tests for the location-balanced scenario catalog."""

from __future__ import annotations

import json
import sys
from collections import Counter
from dataclasses import replace
from unittest.mock import Mock

import pytest

from datagen import generate_dataset as generation
from datagen.collector import _collect_acl
from datagen.injectors.faults import make_injector
from datagen.lab_exec import CmdResult
from datagen.qa import (
    BGP_TYPES,
    _config_signature,
    _matches_bgp_rules,
    location_counts,
    scenario_label,
    unseen_location_cases,
    validate_catalog,
    validate_split_disjointness,
)
from datagen.scenarios import build_disjoint_dev_test_catalog


def test_balance_and_holdout_slice(capsys):
    dev, test = build_disjoint_dev_test_catalog()
    assert not validate_catalog(dev, test, report=True)
    output = capsys.readouterr().out
    assert "[WARN]" not in output
    for cases, expected in (
        (dev, ({"isp": 2, "r1": 2}, {"isp": 2, "r1": 2})),
        (test, ({"isp": 4, "r1": 5}, {"isp": 5, "r1": 4})),
    ):
        counts = location_counts([scenario_label(s) for s in cases])
        assert tuple(counts[ft] for ft in BGP_TYPES) == expected
        for ft, nodes in counts.items():
            if ft not in ("no_fault", "link_down_remote"):
                assert len(nodes) > 1
    unseen = unseen_location_cases(dev, test)
    assert len(unseen) == 21
    assert not any(s.fault_type in (*BGP_TYPES, "no_fault") for s in unseen)
    assert not {(s.fault_type, s.root_cause_node) for s in unseen}.intersection(
        (s.fault_type, s.root_cause_node) for s in dev
    )


@pytest.mark.parametrize("ft", BGP_TYPES)
def test_bgp_groups_are_paired_and_have_unique_injections(ft):
    commands = set()
    for cases, sizes in zip(build_disjoint_dev_test_catalog(), ([2, 2], [1, 2, 2, 2, 2])):
        groups = Counter()
        for spec in cases:
            if spec.fault_type != ft:
                continue
            lab = Mock()
            params = make_injector(spec).inject(lab)
            planned = scenario_label(spec)
            actual = {**planned, "fault_params": params}
            assert _config_signature(actual) == _config_signature(planned)
            groups[_config_signature(actual)] += 1
            commands.add(str(lab.method_calls))
        assert sorted(groups.values()) == sizes
    assert len(commands) == 13


@pytest.mark.parametrize("ft", BGP_TYPES)
def test_group_overlap_across_opposite_endpoints_and_duplicate_injection(ft):
    dev, test = build_disjoint_dev_test_catalog()
    first = next(s for s in dev if s.fault_type == ft and s.root_cause_node == "isp")
    index = next(i for i, s in enumerate(test) if s.fault_type == ft and s.root_cause_node == "r1")
    test[index] = replace(test[index], params=first.params)
    assert any("Config overlap" in e for e in validate_catalog(dev, test))
    test[index] = replace(test[index], params=test[index + 2].params)
    assert any("Duplicate BGP" in e for e in validate_catalog(dev, test))


def test_skew_is_reported_and_stops_capture(tmp_path, monkeypatch, capsys):
    dev, test = build_disjoint_dev_test_catalog()
    dev = [
        replace(s, root_cause_node="isp", root_cause_interface="eth1")
        if s.fault_type == "bgp_tcp_blocked"
        else s
        for s in dev
    ]
    assert any("unbalanced" in e for e in validate_catalog(dev, test, report=True))
    assert "[WARN] dev/bgp_tcp_blocked" in capsys.readouterr().out
    monkeypatch.setattr(generation, "build_disjoint_dev_test_catalog", lambda: (dev, test))
    monkeypatch.setattr(sys, "argv", ["generate_dataset", "--full", "--out", str(tmp_path)])
    capture = Mock()
    monkeypatch.setattr(generation, "generate_one_incident", capture)
    with pytest.raises(SystemExit, match="2"):
        generation.main()
    capture.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_peer_filter_direction_and_snapshot_verification():
    for cases in build_disjoint_dev_test_catalog():
        for spec in cases:
            if spec.fault_type != "bgp_tcp_blocked":
                continue
            lab = Mock()
            params = make_injector(spec).inject(lab)
            node = spec.root_cause_node
            peer = {"isp": "172.16.0.1", "r1": "172.16.0.2"}[node]
            chain, target, scope = params["chain"], params["action"], params["scope"]
            local = {"isp": "172.16.0.2", "r1": "172.16.0.1"}[node]
            src = peer if scope != "any" and chain == "INPUT" else "0.0.0.0/0"
            dst = peer if scope != "any" and chain == "OUTPUT" else "0.0.0.0/0"
            if scope == "pair":
                src, dst = (peer, local) if chain == "INPUT" else (local, peer)
            address = (["-s", src] if src != "0.0.0.0/0" else []) + (
                ["-d", dst] if dst != "0.0.0.0/0" else []
            )
            assert lab.exec.call_count == 2
            for call, port in zip(lab.exec.call_args_list, ("--dport", "--sport")):
                assert call.args == (
                    node,
                    ["iptables", "-I", chain, *address, "-p", "tcp", port, "179", "-j", target],
                )
                assert call.kwargs["check"]
            lines = [f"Chain {c} (policy ACCEPT)" for c in ("INPUT", "OUTPUT", "FORWARD")]
            idx = lines.index(f"Chain {chain} (policy ACCEPT)") + 1
            lines[idx:idx] = [
                f"{n} 1 40 {target} tcp -- * * {src} {dst} tcp {p}:179"
                for n, p in enumerate(("spt", "dpt"), 1)
            ]
            lab.exec.return_value = CmdResult(0, "\n".join(lines), "")
            rules = _collect_acl(lab, node, "ts")["chains"][chain]["rules"]
            assert _matches_bgp_rules(node, chain, target, scope, rules)
            for other in {"any", "peer", "pair"} - {scope}:
                assert not _matches_bgp_rules(node, chain, target, other, rules)
            rules[0]["extra"] = "tcp spt:1790"
            assert not _matches_bgp_rules(node, chain, target, scope, rules)


def test_saved_bgp_labels_and_incident_id_collisions(tmp_path):
    # Only private test fixtures are written, with no telemetry or lab execution.
    dev, test = build_disjoint_dev_test_catalog()
    for split, cases in (("dev", dev), ("test", test)):
        for s in cases:
            case = tmp_path / split / s.scenario_key
            case.mkdir(parents=True)
            label = dict(scenario_label(s), incident_id=case.name)
            if s.fault_type in BGP_TYPES:
                label["fault_params"] = make_injector(s).inject(Mock())
            (case / "label.json").write_text(json.dumps(label), encoding="utf-8")

    def check():
        return validate_split_disjointness(tmp_path / "dev", tmp_path / "test")

    assert not check()
    s = next(s for s in test if s.params.get("mode") == "wrong_as")
    path = tmp_path / "test" / s.scenario_key / "label.json"
    label = json.loads(path.read_bytes())
    label["fault_params"]["injected_remote_as"] = 65099
    path.write_text(json.dumps(label), encoding="utf-8")
    assert any("Config overlap" in e for e in check())
    duplicate = tmp_path / "test" / dev[0].scenario_key
    duplicate.mkdir()
    label["incident_id"] = duplicate.name
    (duplicate / "label.json").write_text(json.dumps(label), encoding="utf-8")
    assert any("Incident ID overlap" in e for e in check())


def test_resume_rejects_changed_bgp_parameters(tmp_path, monkeypatch):
    dev, _ = build_disjoint_dev_test_catalog()
    spec = next(s for s in dev if s.fault_type == "bgp_tcp_blocked")
    label = dict(
        scenario_label(spec),
        split="dev",
        incident_id=tmp_path.name,
        fault_params=make_injector(spec).inject(Mock()),
        metadata={
            "dataset_version": generation.VERSION,
            "scenario_sha256": generation.scenario_digest(spec),
            "alert_generator_version": generation.ALERT_GENERATOR_VERSION,
            "noise_generator_version": generation.NOISE_GENERATOR_VERSION,
        },
    )
    (tmp_path / "label.json").write_text(json.dumps(label), encoding="utf-8")
    monkeypatch.setattr(generation, "validate_incident", lambda _: [])
    assert generation._can_resume(tmp_path, spec, "dev")
    changed = replace(spec, params={**spec.params, "scope": "peer"})
    assert not generation._can_resume(tmp_path, changed, "dev")
