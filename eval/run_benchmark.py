"""Run one system over a dataset split and write one prediction.json per incident.

Output layout (what ``eval/evaluator.py --pred`` reads)::

    <out>/<split>/<system>/<noise>/run<k>/<incident_id>.json        prediction (PredictionRecord)
    <out>/<split>/<system>/<noise>/run<k>/<incident_id>.calls.jsonl  tool-call log
    <out>/<split>/<system>/<noise>/run<k>/<incident_id>.error.txt    traceback if the system crashed
    <out>/<split>/<system>/<noise>/run<k>/<incident_id>.meta.jsonl   system-specific run details
    <out>/<split>/<system>/<noise>/run<k>/_run.json                  expected incident IDs

* Every incident gets a fresh ``ToolSession`` (15-call budget) on a ``ReplayBackend``.
* A crash on one incident is logged and skipped; the evaluator then scores it as ``missing``.
* A ``FatalSystemError`` (missing/invalid API key, no credit, unknown model) stops the run and keeps
  existing predictions; fix the cause and continue with ``--resume``.
* ``--resume`` skips incidents whose prediction file already exists and is valid (checkpointing).
* The ``test`` split is locked: it needs ``--allow-test`` (only for the official benchmark).

Usage::

    python -m eval.run_benchmark --system H0 --split dev --noise N0 N1 N2 --evaluate
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from baselines.base import (
    SYSTEM_FACTORIES,
    DiagnosisSystem,
    FatalSystemError,
    IncidentContext,
    get_system,
)
from datagen.alert_gen import diagnostic_alert
from eval.comparison import LIMIT, PROTOCOL, comparison_system
from tools.network_tools import MAX_TOOL_CALLS, make_session
from tools.replay_backend import list_incidents
from tools.schemas import NOISE_LEVELS, RUN_MANIFEST_FILENAME, BenchmarkRun, PredictionRecord


@dataclass
class RunSummary:
    written: int = 0
    skipped: int = 0
    failed: list[str] = field(default_factory=list)


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _is_valid_prediction(path: Path, system: str, noise: str, run_id: int) -> bool:
    try:
        record = PredictionRecord.model_validate_json(path.read_bytes())
    except (OSError, ValidationError, ValueError):
        return False
    return (record.incident_id, record.system, record.noise_level, record.run_id) == (
        path.stem,
        system,
        noise,
        run_id,
    )


def run_incident(
    system: DiagnosisSystem,
    incident_dir: Path,
    noise_level: str,
    run_id: int,
) -> tuple[PredictionRecord, list[dict], dict]:
    """Diagnose one incident and build its prediction record (raises if the system crashes).

    Returns the record, the tool-call log and the system's free-form metadata.
    """
    # The Live UI also uses a lightweight adapter implementing just name/diagnose.
    comparison = getattr(system, "protocol", None) == PROTOCOL
    cap = LIMIT if comparison else min(MAX_TOOL_CALLS, LIMIT)
    session = make_session("replay", incident_dir, noise_level, max_calls=cap)
    ctx = IncidentContext(
        # The original ID is a routing key only. Legacy IDs encode the fault group.
        incident_id=f"inc_{secrets.token_hex(16)}",
        noise_level=noise_level,
        alert=diagnostic_alert(session.backend.get_alert()),
        session=session,
    )
    start = time.perf_counter()
    output = system.diagnose(ctx)
    latency = time.perf_counter() - start

    metrics = session.runtime_metrics(
        latency_sec=latency,
        prompt_tokens=output.prompt_tokens,
        completion_tokens=output.completion_tokens,
    )
    metrics.preload_calls = output.preload_calls
    if comparison and metrics.preload_calls:
        raise ValueError("Direct telemetry reads are forbidden in the capped comparison")
    if comparison and not output.extra_observed_ids.issubset(session.observed_evidence_ids):
        raise ValueError("Comparison evidence outside the tool session")
    if output.prompt_only:
        metrics.observed_evidence_ids = sorted(output.extra_observed_ids)
    elif output.extra_observed_ids:
        metrics.observed_evidence_ids = sorted(
            set(metrics.observed_evidence_ids) | output.extra_observed_ids
        )
    record = PredictionRecord(
        incident_id=incident_dir.name,
        system=system.name,
        noise_level=noise_level,
        run_id=run_id,
        prediction=output.diagnosis,
        runtime_metrics=metrics,
    )
    return record, session.call_log_dicts(), output.metadata


def run_benchmark(
    system: DiagnosisSystem,
    split_dir: Path,
    out_dir: Path,
    noise_levels: list[str],
    runs: int = 1,
    resume: bool = False,
    incident_ids: list[str] | None = None,
    verbose: bool = True,
) -> RunSummary:
    split = split_dir.name
    incidents = list_incidents(split_dir)
    if incident_ids is not None:
        wanted = set(incident_ids)
        unknown = wanted.difference(path.name for path in incidents)
        if unknown:
            raise ValueError(f"Unknown incident IDs: {', '.join(sorted(unknown))}")
        incidents = [p for p in incidents if p.name in wanted]
    if not incidents:
        raise ValueError(f"No incidents selected in {split_dir}")
    # Numeric legacy IDs are grouped by fault. Hide their positions as well as the IDs.
    if any(path.name.rpartition("_")[2].isdecimal() for path in incidents):
        secrets.SystemRandom().shuffle(incidents)

    system.prepare()  # before touching any output file
    protocol = system.protocol if isinstance(system, DiagnosisSystem) else None
    model = system.benchmark_model if isinstance(system, DiagnosisSystem) else None
    run_dirs = {}
    manifests = {}
    for noise in dict.fromkeys(noise_levels):
        for run_id in range(1, runs + 1):
            run_dir = out_dir / split / system.name / noise / f"run{run_id}"
            run_dir.mkdir(parents=True, exist_ok=True)
            manifest = BenchmarkRun(
                split=split,
                system=system.name,
                noise_level=noise,
                run_id=run_id,
                incident_ids=[path.name for path in incidents],
                protocol=protocol,
                model=model,
                temperature=0.0 if model else None,
            )
            manifest_path = run_dir / RUN_MANIFEST_FILENAME
            if manifest_path.exists():
                previous = BenchmarkRun.model_validate_json(manifest_path.read_bytes())
                if (previous.protocol, previous.model, previous.temperature) != (
                    manifest.protocol,
                    manifest.model,
                    manifest.temperature,
                ):
                    raise ValueError(f"Different protocol/model in {run_dir}. Choose a new --out.")
            elif any(run_dir.glob("*.json")):
                raise ValueError(f"Unversioned results in {run_dir}. Choose a new --out.")
            manifests[manifest_path] = manifest
            run_dirs[noise, run_id] = run_dir

    for path, manifest in manifests.items():
        _write_atomic(path, manifest.model_dump_json(indent=2) + "\n")
    summary = RunSummary()
    for (noise, run_id), run_dir in run_dirs.items():
        for inc_dir in incidents:
            pred_path = run_dir / f"{inc_dir.name}.json"
            error_path = run_dir / f"{inc_dir.name}.error.txt"
            if resume and _is_valid_prediction(pred_path, system.name, noise, run_id):
                summary.skipped += 1
                continue
            try:
                record, calls, metadata = run_incident(system, inc_dir, noise, run_id)
            except FatalSystemError:
                raise
            except Exception:  # noqa: BLE001 - one crash must not stop the whole run
                summary.failed.append(f"{noise}/run{run_id}/{inc_dir.name}")
                _write_atomic(error_path, traceback.format_exc())
                pred_path.unlink(missing_ok=True)
                if verbose:
                    print(f"  [FAIL] {noise} run{run_id} {inc_dir.name} -> {error_path}")
                continue
            _write_atomic(pred_path, record.model_dump_json(indent=2) + "\n")
            _write_atomic(
                run_dir / f"{inc_dir.name}.calls.jsonl",
                "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in calls),
            )
            meta_path = run_dir / f"{inc_dir.name}.meta.jsonl"
            if metadata:
                _write_atomic(meta_path, json.dumps(metadata, ensure_ascii=False) + "\n")
            else:
                meta_path.unlink(missing_ok=True)
            error_path.unlink(missing_ok=True)
            summary.written += 1
            if verbose:
                p = record.prediction
                print(
                    f"  {noise} run{run_id} {inc_dir.name}: {p.fault_type:22s} "
                    f"top1={p.top1_node:4s} tools={record.runtime_metrics.tool_calls}"
                )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a diagnosis system over a dataset split.")
    parser.add_argument("--system", required=True, choices=sorted(SYSTEM_FACTORIES))
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--split", default="dev", choices=("dev", "test", "smoke"))
    parser.add_argument("--noise", nargs="+", default=["N1"], choices=NOISE_LEVELS)
    parser.add_argument("--runs", type=int, default=1, help="Repeated runs (proposal: 3 at N1).")
    parser.add_argument("--out", type=Path, default=Path("results/predictions"))
    parser.add_argument("--incidents", nargs="*", help="Only these incident IDs (debugging).")
    parser.add_argument("--resume", action="store_true", help="Skip incidents already done.")
    parser.add_argument("--allow-test", action="store_true", help="Required to run on 'test'.")
    parser.add_argument("--evaluate", action="store_true", help="Score the results afterwards.")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument(
        "--comparison", action="store_true", help="Shared Replay comparison, 15 calls max"
    )
    args = parser.parse_args()

    if args.split == "test" and not args.allow_test:
        print(
            "The test split is locked. Tune on 'dev'; pass --allow-test only for the official "
            "benchmark.",
            file=sys.stderr,
        )
        return 2
    if args.runs < 1:
        print("--runs must be >= 1", file=sys.stderr)
        return 2

    split_dir = args.data / args.split
    if not (split_dir / "index.json").is_file():
        print(f"No dataset at {split_dir} (extract data/releases/*.zip first).", file=sys.stderr)
        return 1

    t0 = time.perf_counter()
    try:
        system = comparison_system(args.system) if args.comparison else get_system(args.system)
        summary = run_benchmark(
            system,
            split_dir,
            args.out,
            args.noise,
            runs=args.runs,
            resume=args.resume,
            incident_ids=args.incidents,
            verbose=not args.quiet,
        )
    except (ValueError, FatalSystemError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(
        f"\n{system.name} on {args.split}: {summary.written} written, {summary.skipped} skipped "
        f"(resume), {len(summary.failed)} failed in {time.perf_counter() - t0:.1f}s"
    )

    if args.evaluate:
        from eval.evaluator import GroundTruthStore, build_report, evaluate, format_table

        pred_root = args.out / args.split / system.name
        result = evaluate(sorted(pred_root.rglob("*.json")), GroundTruthStore(split_dir))
        print()
        print(format_table(build_report(result)))
    return 0 if not summary.failed else 1


if __name__ == "__main__":
    sys.exit(main())
