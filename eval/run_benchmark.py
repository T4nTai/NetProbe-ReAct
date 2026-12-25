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
* ``--workers N`` diagnoses N incidents at a time (thread pool); results are identical to a
  sequential run because every incident has its own tool session and output files.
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
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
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
from tools.network_tools import make_session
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
    session = make_session("replay", incident_dir, noise_level)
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
    if output.visible_evidence_ids is not None:
        if not output.visible_evidence_ids.issubset(session.observed_evidence_ids):
            raise ValueError("Model-visible IDs cannot exceed the tool session")
        metrics.observed_evidence_ids = sorted(output.visible_evidence_ids)
    metrics.invalid_citation_attempts = output.metadata.get("invalid_citation_attempts")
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
    workers: int = 1,
) -> RunSummary:
    if workers < 1:
        raise ValueError("workers must be >= 1")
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
    run_dirs = {}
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
                agent_version=getattr(type(system), "agent_version", None),
            )
            if manifest.agent_version:
                previous = run_dir / RUN_MANIFEST_FILENAME
                if previous.is_file():
                    old = BenchmarkRun.model_validate_json(previous.read_bytes())
                    if (
                        old.agent_version != manifest.agent_version
                        or set(old.incident_ids) != set(manifest.incident_ids)
                        or (old.split, old.system, old.noise_level, old.run_id)
                        != (split, system.name, noise, run_id)
                    ):
                        raise ValueError(
                            f"Different {system.name} run in {run_dir}. Use a fresh --out."
                        )
                elif any(run_dir.glob("*.json")):
                    raise ValueError(
                        f"Unversioned {system.name} predictions in {run_dir}. Use a fresh --out."
                    )
            _write_atomic(
                run_dir / RUN_MANIFEST_FILENAME, manifest.model_dump_json(indent=2) + "\n"
            )
            run_dirs[noise, run_id] = run_dir

    tasks = [
        (noise, run_id, run_dir, inc_dir)
        for (noise, run_id), run_dir in run_dirs.items()
        for inc_dir in incidents
    ]
    summary = RunSummary()
    lock = threading.Lock()
    stop = threading.Event()
    done = 0

    def process(noise: str, run_id: int, run_dir: Path, inc_dir: Path) -> None:
        nonlocal done
        if stop.is_set():
            return
        pred_path = run_dir / f"{inc_dir.name}.json"
        error_path = run_dir / f"{inc_dir.name}.error.txt"
        if resume and _is_valid_prediction(pred_path, system.name, noise, run_id):
            with lock:
                summary.skipped += 1
                done += 1
            return
        try:
            record, calls, metadata = run_incident(system, inc_dir, noise, run_id)
        except FatalSystemError:
            raise
        except Exception:  # noqa: BLE001 - one crash must not stop the whole run
            _write_atomic(error_path, traceback.format_exc())
            pred_path.unlink(missing_ok=True)
            with lock:
                summary.failed.append(f"{noise}/run{run_id}/{inc_dir.name}")
                done += 1
                if verbose:
                    print(
                        f"  [{done}/{len(tasks)}] [FAIL] {noise} run{run_id} "
                        f"{inc_dir.name} -> {error_path}"
                    )
            return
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
        with lock:
            summary.written += 1
            done += 1
            if verbose:
                p = record.prediction
                print(
                    f"  [{done}/{len(tasks)}] {noise} run{run_id} {inc_dir.name}: "
                    f"{p.fault_type:22s} top1={p.top1_node:4s} "
                    f"tools={record.runtime_metrics.tool_calls}"
                )

    if workers == 1:
        for task in tasks:
            process(*task)
        return summary

    # Parallel: each incident has its own ToolSession and output files, so workers never share
    # state. The first fatal error (bad key, no credit...) stops the run: queued incidents are
    # cancelled, finished ones are kept, existing predictions are never deleted.
    first_error: BaseException | None = None
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="bench")
    futures = [pool.submit(process, *task) for task in tasks]
    try:
        for future in as_completed(futures):
            try:
                future.result()
            except BaseException as exc:  # noqa: BLE001 - re-raised after shutdown
                if first_error is None:
                    first_error = exc
                    stop.set()
                    for f in futures:
                        f.cancel()
    except KeyboardInterrupt as exc:
        first_error = first_error or exc
        stop.set()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    if first_error is not None:
        raise first_error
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
        "--workers",
        type=int,
        default=1,
        help="Incidents diagnosed in parallel (default 1). The official DeepSeek API handles "
        "several; the free Bee gateway allows only 1 concurrent request per model.",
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

    system = get_system(args.system)
    t0 = time.perf_counter()
    try:
        summary = run_benchmark(
            system,
            split_dir,
            args.out,
            args.noise,
            runs=args.runs,
            resume=args.resume,
            incident_ids=args.incidents,
            verbose=not args.quiet,
            workers=args.workers,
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
