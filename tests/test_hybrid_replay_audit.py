"""Offline audit of an existing dev v5 Hybrid run, no model requests or labels."""

import io
import json
from pathlib import Path

import pytest

from agent.a2_hybrid import validate_submission
from agent.a2_prompt import check_observation, compact
from datagen.alert_gen import diagnostic_alert
from eval.hybrid_dev import DENY, DEV, MATRIX, OUT
from tools.network_tools import extract_evidence_ids, make_session
from tools.replay_backend import FORBIDDEN_FILENAMES, list_incidents
from tools.schemas import PredictionRecord


def test_saved_replay(monkeypatch):
    root = OUT / "predictions/dev/A2-Hybrid"
    if not root.exists():
        pytest.skip("Requires local Hybrid predictions")
    cases = list_incidents(DEV)
    assert len(cases) == 36
    paths = [
        (case, noise, run, root / noise / f"run{run}" / (case.name + ".json"))
        for noise, run in MATRIX
        for case in cases
    ]
    if not all(p.is_file() for *_, p in paths):
        pytest.skip("Wait for all 180 dev predictions before the replay audit")

    def guard(fn):
        def guarded(file, *args, **kwargs):
            if isinstance(file, (str, Path)):
                assert Path(file).name not in FORBIDDEN_FILENAMES
            return fn(file, *args, **kwargs)

        return guarded

    monkeypatch.setattr(io, "open", guard(io.open))
    monkeypatch.setattr("builtins.open", guard(open))
    total = 0
    for case, noise, run, p in paths:
        record = PredictionRecord.model_validate_json(p.read_bytes())
        assert (record.incident_id, record.noise_level, record.run_id) == (case.name, noise, run)
        assert record.system == "A2-Hybrid"
        session = make_session("replay", case, noise, max_calls=15)
        assert not DENY.search(compact(diagnostic_alert(session.backend.get_alert())))
        entries = p.with_suffix(".calls.jsonl").read_bytes().splitlines()
        assert len(entries) == record.runtime_metrics.tool_calls <= 15
        for i, line in enumerate(entries, 1):
            entry = json.loads(line)
            assert entry["index"] == i
            tool = entry["tool"]
            raw = session.call_raw(tool, entry["args"])
            visible = check_observation(tool, raw)
            assert not DENY.search(compact(visible))
            assert entry["ok"] == ("error" not in raw)
            assert set(entry["evidence_ids"]) == extract_evidence_ids(visible)
        assert set(record.runtime_metrics.observed_evidence_ids) == session.observed_evidence_ids
        validate_submission(record.prediction.model_dump(), session.observed_evidence_ids)
        total += len(entries)
    print(f"Verified {len(paths)} predictions and {total} network calls")
