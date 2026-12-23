"""Offline review of the v5 plan. No Docker, model calls or incident capture."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from datagen.injectors.base import FAULT_TYPES
from datagen.injectors.faults import make_injector
from datagen.qa import _check_saved_design, check_history_dev, validate_catalog
from datagen.scenarios import build_disjoint_dev_test_catalog, v5_smoke_scenarios
from datagen.v5_design import VERSION, catalog_digest, scenario_digest


def test_v5_design_and_smoke_are_frozen():
    dev, test = build_disjoint_dev_test_catalog()
    assert (
        catalog_digest(dev, test)
        == "84b09f2d8241536f0ef36875115c801ff851dd365b23ac9abc089c9c7c0b3875"
    )
    smoke = v5_smoke_scenarios(dev)
    assert sorted(s.fault_type for s in smoke) == sorted(FAULT_TYPES)
    for s in smoke:
        assert replace(s, scenario_key=s.scenario_key.removeprefix("smoke_")) in dev
    assert any(s.params.get("scope") == "pair" for s in smoke)
    assert any(s.params.get("src_cidr", "").endswith("/32") for s in smoke)


def test_distinct_commands_and_saved_label_consistency():
    seen = set()
    labels = {"dev": {}, "test": {}}
    seed = 0
    for split, cases, count in zip(("dev", "test"), build_disjoint_dev_test_catalog(), (30, 64)):
        commands = set()
        for s in cases:
            lab = Mock()
            params = make_injector(s).inject(lab)
            if s.fault_type == "no_fault":
                assert not lab.method_calls
            else:
                assert lab.method_calls
                commands.add(str(lab.method_calls))
            seed += 1
            labels[split][s.scenario_key] = {
                "split": split,
                "scenario_key": s.scenario_key,
                "fault_type": s.fault_type,
                "root_cause_node": s.root_cause_node,
                "root_cause_interface": s.root_cause_interface,
                "fault_params": params,
                "metadata": {
                    "dataset_version": VERSION,
                    "scenario_sha256": scenario_digest(s),
                    "noise_seed": seed,
                },
            }
        assert len(commands) == count
        assert commands.isdisjoint(seen)
        seen.update(commands)
    assert not _check_saved_design(**labels)
    acl = next(x for x in labels["test"].values() if x["fault_type"] == "acl_block_traffic")
    acl["metadata"]["noise_seed"] = 1
    acl["fault_params"]["src_cidr"] = "0.0.0.0/0"
    first = next(iter(labels["dev"].values()))
    first["metadata"]["scenario_sha256"] = "0" * 64
    labels["test"].popitem()
    errors = _check_saved_design(**labels)
    for reason in ("reused noise", "unexpected injection", "does not match", "missing 1"):
        assert any(reason in e for e in errors)


def test_reversed_link_and_mismatched_probes_rejected():
    dev, test = build_disjoint_dev_test_catalog()
    test[0] = replace(
        test[0],
        root_cause_node="r5",
        root_cause_interface="eth1",
        params={"peer_node": "r1", "peer_iface": "eth3"},
    )
    cost = next(s for s in dev if s.fault_type == "ospf_cost_misconfig")
    i = next(i for i, s in enumerate(test) if s.fault_type == cost.fault_type)
    test[i] = replace(test[i], params={**test[i].params, "bad_cost": cost.params["bad_cost"]})
    i = next(i for i, s in enumerate(test) if s.fault_type == "acl_block_traffic")
    test[i] = replace(test[i], params={**test[i].params, "src_cidr": "192.0.2.0/24"})
    errors = validate_catalog(dev, test)
    for reason in ("reversed local link", "repeated development parameters", "ACL does not match"):
        assert any(reason in e for e in errors)


@pytest.mark.parametrize("directory", ["data/dev", "data/v4/dev"])
def test_historical_development_groups(directory):
    _, test = build_disjoint_dev_test_catalog()
    assert check_history_dev(Path("data/test"), test)
    root = Path(directory)
    if not (root / "index.json").exists():
        pytest.skip("Historical development data not extracted")
    assert not check_history_dev(root, test)
    neighbor = next(s for s in test if s.fault_type == "bgp_neighbor_misconfig")
    legacy = replace(neighbor, params={"mode": "neighbor_shutdown"})
    assert any("historical dev overlap" in e for e in check_history_dev(root, [legacy]))
