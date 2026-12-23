"""Dev-only controls for unusually high deterministic baseline accuracy.

All comparison targets come from model outputs. Ground truth is scored separately.
"""

from __future__ import annotations

import io
import json
import random
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

import pytest

from datagen.alert_gen import diagnostic_alert
from eval.comparison import comparison_system
from eval.run_benchmark import run_incident
from tools.replay_backend import list_incidents

DEV = Path("data/v5/dev")
pytestmark = pytest.mark.skipif(not (DEV / "index.json").exists(), reason="dev v5 not extracted")


def _load(path):
    return json.loads(path.read_bytes())


def _measurements(source: Path, target: Path):
    # Always use the same location and timestamp, even when the source changes.
    for p in [source / "probes.json", *sorted(source.glob("snapshots/*/*.json"))]:
        data = _load(p)
        data["collected_at"] = "2026-01-01T00:02:00.000Z"
        out = target / p.relative_to(source)
        out.parent.mkdir(exist_ok=True, parents=True)
        out.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("name", ["B0", "E2"])
def test_blind_replay_and_healthy_substitution(tmp_path, monkeypatch, name):
    system = comparison_system(name)
    system.prepare()
    original_open = io.open
    forbidden = []

    def guard(path, *args, **kwargs):
        if isinstance(path, (str, Path)):
            p = Path(path)
            if p.name in {"label.json", "labels_index.json"} or p.parent.name == "logs":
                forbidden.append(p.name)
                raise PermissionError(p.name)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(io, "open", guard)
    cases = list_incidents(DEV)
    random.Random(539).shuffle(cases)
    shadow = tmp_path / ("inc_" + "a" * 32)
    shadow.mkdir()
    (shadow / "topology.clab.yml").write_bytes((cases[0] / "topology.clab.yml").read_bytes())
    by_alert = defaultdict(list)
    originals = {}
    for case in cases:
        record, calls, _ = run_incident(system, case, "N1", 1)
        assert all(c["ok"] and c["tool"] != "search_logs" for c in calls)
        originals[case] = record.prediction
        alert = diagnostic_alert(_load(case / "alert.json"))
        by_alert[json.dumps(alert, sort_keys=True)].append(case)
    # Same normalized alert but different diagnoses. Count unordered pairs once.
    pairs = 0
    upper_bound = 0
    for group in by_alert.values():
        keys = [(originals[c].fault_type, originals[c].top1_node) for c in group]
        pairs += sum(a != b for a, b in combinations(keys, 2))
        upper_bound += max(Counter(keys).values())
    assert pairs > 0
    healthy = next(case for case in cases if originals[case].status == "no_fault")
    for case in cases:
        alert = diagnostic_alert(_load(case / "alert.json"))
        alert.update(
            incident_id=shadow.name,
            timestamp="2026-01-01T00:03:00.000Z",
            window_start="2026-01-01T00:00:00.000Z",
            window_end="2026-01-01T00:03:00.000Z",
        )
        (shadow / "alert.json").write_text(json.dumps(alert), encoding="utf-8")
        _measurements(case, shadow)
        actual, _, _ = run_incident(system, shadow, "N1", 1)
        assert actual.prediction == originals[case]
        # Keep even a severe alert unchanged, replace all measurements with healthy ones.
        _measurements(healthy, shadow)
        control, _, _ = run_incident(system, shadow, "N1", 1)
        assert control.prediction.status == "no_fault"
    assert not forbidden
    print(
        name,
        "unique alerts",
        len(by_alert),
        "different RCA pairs",
        pairs,
        "alert-only matches at most",
        upper_bound,
        "out of",
        len(cases),
    )
