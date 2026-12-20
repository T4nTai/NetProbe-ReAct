"""Tests for parallel benchmark runs (eval/run_benchmark.py --workers)."""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

import pytest

from baselines.base import (
    DiagnosisSystem,
    FatalSystemError,
    IncidentContext,
    SystemOutput,
    get_system,
)
from eval.run_benchmark import run_benchmark
from tests.test_replay_backend import incident  # noqa: F401  (pytest fixture)
from tools.schemas import Diagnosis

DEV_DIR = Path(__file__).resolve().parent.parent / "data" / "dev"
N_INCIDENTS = 8


@pytest.fixture()
def split(incident: Path) -> Path:  # noqa: F811
    """A split with N_INCIDENTS copies of the synthetic incident."""
    split_dir = incident.parent
    ids = [f"inc_{i:02x}{'a' * 30}" for i in range(N_INCIDENTS)]
    for inc_id in ids:
        shutil.copytree(incident, split_dir / inc_id)
    shutil.rmtree(incident)
    (split_dir / "index.json").write_text(
        json.dumps({"split": "dev", "count": len(ids), "incident_ids": ids}), encoding="utf-8"
    )
    return split_dir


class Probe(DiagnosisSystem):
    """Records concurrency; can sleep, crash on chosen calls or raise a fatal error."""

    name = "B0"

    def __init__(self, sleep: float = 0.0, crash_on: int = -1, fatal_on: int = -1) -> None:
        self.sleep, self.crash_on, self.fatal_on = sleep, crash_on, fatal_on
        self.lock = threading.Lock()
        self.calls = self.active = self.max_active = 0

    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        with self.lock:
            self.calls += 1
            n = self.calls
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            time.sleep(self.sleep)
            if n == self.fatal_on:
                raise FatalSystemError("HTTP 402 insufficient balance")
            if n == self.crash_on:
                raise RuntimeError("boom")
            ctx.session.call("get_topology")
            return SystemOutput(Diagnosis(status="no_fault", fault_type="no_fault"))
        finally:
            with self.lock:
                self.active -= 1


def _predictions(root: Path) -> dict[str, dict]:
    out = {}
    for path in sorted(root.rglob("inc_*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        record["runtime_metrics"].pop("latency_sec")
        out[str(path.relative_to(root))] = record
    return out


def test_workers_run_incidents_concurrently(split: Path, tmp_path: Path) -> None:
    system = Probe(sleep=0.3)
    start = time.perf_counter()
    summary = run_benchmark(system, split, tmp_path, ["N1"], verbose=False, workers=4)
    elapsed = time.perf_counter() - start
    assert summary.written == N_INCIDENTS and not summary.failed
    assert system.max_active > 1
    assert elapsed < N_INCIDENTS * 0.3  # sequential would take at least 2.4 s


def test_parallel_output_equals_sequential(split: Path, tmp_path: Path) -> None:
    seq = run_benchmark(get_system("B0"), split, tmp_path / "seq", ["N0", "N2"], verbose=False)
    par = run_benchmark(
        get_system("B0"), split, tmp_path / "par", ["N0", "N2"], verbose=False, workers=4
    )
    assert seq.written == par.written == 2 * N_INCIDENTS
    assert _predictions(tmp_path / "seq") == _predictions(tmp_path / "par")


def test_one_crash_does_not_stop_others(split: Path, tmp_path: Path) -> None:
    summary = run_benchmark(Probe(crash_on=3), split, tmp_path, ["N1"], verbose=False, workers=3)
    assert summary.written == N_INCIDENTS - 1
    assert len(summary.failed) == 1
    assert len(list(tmp_path.rglob("*.error.txt"))) == 1


def test_fatal_error_stops_run_and_keeps_old_results(split: Path, tmp_path: Path) -> None:
    run_benchmark(Probe(), split, tmp_path, ["N1"], verbose=False)
    before = {p: p.read_bytes() for p in tmp_path.rglob("inc_*.json")}
    assert len(before) == N_INCIDENTS

    system = Probe(sleep=0.05, fatal_on=2)
    with pytest.raises(FatalSystemError, match="402"):
        run_benchmark(system, split, tmp_path, ["N1"], verbose=False, workers=2)
    assert system.calls < N_INCIDENTS  # queued incidents were cancelled
    after = {p: p.read_bytes() for p in tmp_path.rglob("inc_*.json")}
    assert set(after) == set(before)  # nothing deleted
    assert not list(tmp_path.rglob("*.error.txt"))


def test_resume_in_parallel(split: Path, tmp_path: Path) -> None:
    run_benchmark(Probe(), split, tmp_path, ["N1"], verbose=False, workers=4)
    system = Probe()
    again = run_benchmark(system, split, tmp_path, ["N1"], verbose=False, workers=4, resume=True)
    assert again.skipped == N_INCIDENTS and again.written == 0 and system.calls == 0


def test_invalid_worker_count(split: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="workers"):
        run_benchmark(Probe(), split, tmp_path, ["N1"], verbose=False, workers=0)


@pytest.mark.skipif(not (DEV_DIR / "index.json").is_file(), reason="data/dev not extracted")
def test_real_dev_parallel_matches_sequential(tmp_path: Path) -> None:
    for name, workers in (("seq", 1), ("par", 8)):
        summary = run_benchmark(
            get_system("E2"), DEV_DIR, tmp_path / name, ["N1"], verbose=False, workers=workers
        )
        assert summary.written == 36 and not summary.failed
    assert _predictions(tmp_path / "seq") == _predictions(tmp_path / "par")
