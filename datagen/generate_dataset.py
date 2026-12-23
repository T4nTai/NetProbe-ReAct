"""CLI for generating network RCA incidents with label-independent background logs."""

from __future__ import annotations

import argparse
import json
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from datagen.alert_gen import ALERT_GENERATOR_VERSION, generate_alert
from datagen.collector import (
    collect_probes,
    collect_raw_logs,
    collect_snapshots,
    extract_snapshot_evidence_ids,
)
from datagen.injectors.base import ScenarioSpec
from datagen.injectors.faults import make_injector
from datagen.lab_exec import LabExecutor, LinkMonitorSession, utc_now_iso
from datagen.noise_gen import NOISE_GENERATOR_VERSION, build_noise_levels
from datagen.qa import (
    BGP_TYPES,
    _config_signature,
    is_opaque_id,
    scenario_label,
    validate_catalog,
    validate_incident,
    validate_split_disjointness,
)
from datagen.scenarios import build_disjoint_dev_test_catalog, v5_smoke_scenarios
from datagen.v5_design import VERSION, scenario_digest


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _plan(root: Path, split: str, specs: list[ScenarioSpec]) -> list[tuple[str, ScenarioSpec]]:
    """Recover published IDs even if interrupted before index.json was written.

    Sort random IDs before capture so directory order, timestamps and index order
    do not follow the fault-grouped catalog. Only datagen reads the saved mapping.
    """
    prefix = "smoke" if split == "smoke" else "inc"
    catalog = {s.scenario_key: s for s in specs}
    if len(catalog) != len(specs):
        raise ValueError(f"Duplicate scenario keys in {split}")
    saved: dict[str, str] = {}
    for directory in root.glob(f"{prefix}_*"):
        if not directory.is_dir():
            continue
        if not is_opaque_id(directory.name, split):
            raise ValueError(f"Legacy incident in {root}. Use --out with a fresh directory.")
        label = json.loads((directory / "label.json").read_text(encoding="utf-8"))
        key = label.get("scenario_key")
        if (
            key not in catalog
            or key in saved
            or label.get("split") != split
            or label.get("incident_id") != directory.name
        ):
            raise ValueError(f"Ambiguous scenario mapping in {directory}. Use a fresh --out.")
        saved[key] = directory.name

    used = set(saved.values())
    for key in catalog:
        if key not in saved:
            incident_id = f"{prefix}_{secrets.token_hex(16)}"
            if incident_id in used:
                raise ValueError("Random incident ID collision. Retry generation.")
            saved[key] = incident_id
            used.add(incident_id)
    return sorted((saved[key], spec) for key, spec in catalog.items())


def _can_resume(incident_dir: Path, spec: ScenarioSpec, split: str) -> bool:
    if not incident_dir.is_dir():
        return False
    try:
        label = json.loads((incident_dir / "label.json").read_text(encoding="utf-8"))
        return (
            label.get("incident_id") == incident_dir.name
            and label.get("split") == split
            and label.get("scenario_key") == spec.scenario_key
            and label.get("fault_type") == spec.fault_type
            and label.get("root_cause_node") == spec.root_cause_node
            and label.get("root_cause_interface") == spec.root_cause_interface
            and label["metadata"].get("dataset_version") == VERSION
            and label["metadata"].get("scenario_sha256") == scenario_digest(spec)
            and (
                spec.fault_type not in BGP_TYPES
                or _config_signature(label) == _config_signature(scenario_label(spec))
            )
            and label["metadata"].get("noise_generator_version") == NOISE_GENERATOR_VERSION
            and label["metadata"].get("alert_generator_version") == ALERT_GENERATOR_VERSION
            and not validate_incident(incident_dir)
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def _prepare_capture(lab: LabExecutor) -> None:
    lab.flush_all_acls()
    ok, reason = lab.check_healthy()
    if not ok:
        raise RuntimeError(f"Unhealthy lab: {reason}")
    lab.clear_frr_logs()


def _reset_and_verify(lab: LabExecutor) -> None:
    # If the clean baseline cannot be confirmed, abort the entire run.
    lab.hard_reset_lab()
    _prepare_capture(lab)


def generate_one_incident(
    lab: LabExecutor,
    spec: ScenarioSpec,
    incident_id: str,
    split: str,
    out_dir: Path,
    topology_src: Path,
) -> list[str]:
    """Capture a confirmed incident and publish it after recovery and QA."""
    t0 = time.monotonic()
    print(
        f"\n[{incident_id}] ({split}) {spec.scenario_key} "
        f"[{spec.fault_type} @ {spec.root_cause_node}]"
    )

    # 1. Ensure lab starts completely healthy
    try:
        _prepare_capture(lab)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"  [!] Preflight failed ({exc}). Resetting and verifying lab...")
        _reset_and_verify(lab)

    injector = make_injector(spec)

    monitor = LinkMonitorSession(prefix=lab.prefix)
    monitor_stopped = False
    injection_started = False
    capture_error = None

    try:
        monitor.start()
        # 2. Inject fault and wait for observable effect
        injection_started = True
        fault_params = injector.inject(lab)
        if not injector.wait_for_effect(lab):
            raise RuntimeError(f"Fault effect could not be confirmed for {spec.scenario_key}")

        # 3. Collect probes FIRST (so iptables counters increment naturally), then snapshots & logs
        probes = collect_probes(lab)
        snapshots = collect_snapshots(lab)
        monitor_events = monitor.stop()
        monitor_stopped = True
        raw_logs = collect_raw_logs(lab, monitor_events)

        alert = generate_alert(incident_id, probes, utc_now_iso())

        # 4. Build N0 / N1 / N2 logs with consistent, regex-resistant evidence IDs
        # Sequential catalog seeds would still fingerprint the original scenario order.
        noise_seed = secrets.randbits(64)
        noise_levels, real_log_ids_by_device = build_noise_levels(
            raw_logs=raw_logs,
            window_start=alert["window_start"],
            window_end=alert["window_end"],
            seed=noise_seed,
        )

        # 5. Build the evaluator-only label.
        available_ids = extract_snapshot_evidence_ids(probes, snapshots) | {
            r["evidence_id"] for r in noise_levels["N0"]
        }
        gt_evidence = injector.build_ground_truth_evidence(available_ids, real_log_ids_by_device)
        rubric = injector.build_remediation_rubric()

        label = {
            "incident_id": incident_id,
            "scenario_key": spec.scenario_key,
            "split": split,
            "fault_type": spec.fault_type,
            "root_cause_node": spec.root_cause_node,
            "root_cause_interface": spec.root_cause_interface,
            "fault_params": fault_params,
            "metadata": {
                "dataset_version": VERSION,
                "scenario_sha256": scenario_digest(spec),
                "location_type": spec.location_type,
                "observability": spec.observability,
                "difficulty": spec.difficulty,
                "region": spec.region,
                "real_log_count": len(raw_logs),
                "noise_generator_version": NOISE_GENERATOR_VERSION,
                "noise_seed": noise_seed,
                "alert_generator_version": ALERT_GENERATOR_VERSION,
            },
            "ground_truth_evidence": gt_evidence,
            "remediation_rubric": rubric,
        }

    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        capture_error = f"{type(exc).__name__}: {exc}"
    finally:
        if not monitor_stopped:
            try:
                monitor.stop()
            except Exception as exc:
                capture_error = capture_error or f"Link monitor cleanup failed: {exc}"
        if injection_started:
            try:
                injector.revert(lab)
                lab.flush_all_acls()
                if spec.fault_type == "no_fault":
                    healthy, _ = lab.check_healthy()
                else:
                    healthy = lab.wait_healthy(timeout=45, poll=2.0)
                if not healthy:
                    raise RuntimeError("Lab health check failed after revert")
            except Exception as exc:
                capture_error = capture_error or f"Lab recovery failed: {exc}"
                print(f"  [!] Recovery failed ({exc}). Resetting and verifying lab...")
                _reset_and_verify(lab)

    if capture_error is not None:
        print(f"  -> FAIL | {capture_error}")
        return [capture_error]

    out_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=f".{incident_id}-", dir=out_dir.parent) as temp:
        staged = Path(temp) / incident_id
        _write_json(staged / "alert.json", alert)
        _write_json(staged / "label.json", label)
        _write_json(staged / "probes.json", probes)
        shutil.copy2(topology_src, staged / "topology.clab.yml")
        for level_name, records in noise_levels.items():
            _write_jsonl(staged / "logs" / f"{level_name}.jsonl", records)
        for category, devices in snapshots.items():
            for device, payload in devices.items():
                _write_json(staged / "snapshots" / category / f"{device}.json", payload)
        errs = validate_incident(staged)
        if not errs:
            previous = out_dir.parent / f"{Path(temp).name}.previous"
            if out_dir.exists():
                out_dir.rename(previous)
            try:
                staged.rename(out_dir)
            except OSError:
                if previous.exists():
                    previous.rename(out_dir)
                raise
            if previous.exists():
                shutil.rmtree(previous)

    elapsed = time.monotonic() - t0
    status_str = "PASS" if not errs else f"FAIL ({len(errs)} errors)"
    print(
        f"  -> {status_str} | real_logs={len(raw_logs)} "
        f"| symptom={alert['symptom_type']} | elapsed={elapsed:.1f}s"
    )
    for e in errs:
        print(f"     - {e}")
    return errs


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate B2 Network RCA dataset on Containerlab.")
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument(
        "--smoke", action="store_true", help="Generate 9 smoke incidents (1 per fault type)."
    )
    mode_group.add_argument(
        "--full", action="store_true", help="Generate full 117-incident disjoint dev/test dataset."
    )
    parser.add_argument("--out", type=Path, default=None, help="Override output root directory.")
    parser.add_argument(
        "--resume", action="store_true", help="Skip incidents that already pass QA."
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    topology_src = repo_root / "lab" / "topology.clab.yml"
    lab = LabExecutor(repo_root=repo_root)

    dev_specs, test_specs = build_disjoint_dev_test_catalog()
    errors = validate_catalog(dev_specs, test_specs)
    if errors:
        parser.error("\n".join(errors))
    data_root = args.out or (repo_root / "data" / f"v{VERSION}")
    if args.smoke:
        smoke = args.out or (repo_root / "data" / "tmp" / f"smoke-v{VERSION}")
        splits = [("smoke", smoke, v5_smoke_scenarios(dev_specs))]
    else:
        splits = [("dev", data_root / "dev", dev_specs), ("test", data_root / "test", test_specs)]

    # Check all destinations before touching the lab or replacing an index.
    try:
        plans = [(name, root, _plan(root, name, specs)) for name, root, specs in splits]
        ids = [incident_id for _, _, plan in plans for incident_id, _ in plan]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate incident ID across splits")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    inc_counter = 0
    failures = 0
    for split_name, split_dir, plan in plans:
        split_dir.mkdir(parents=True, exist_ok=True)
        incident_ids: list[str] = []
        eval_entries: list[dict[str, Any]] = []

        for inc_id, spec in plan:
            inc_counter += 1
            inc_dir = split_dir / inc_id
            if args.resume and _can_resume(inc_dir, spec, split_name):
                print(f"[{inc_id}] ({split_name}) Already valid, skipping (--resume).")
            else:
                errs = generate_one_incident(lab, spec, inc_id, split_name, inc_dir, topology_src)
                if errs:
                    failures += 1
                    continue

            incident_ids.append(inc_id)
            eval_entries.append(
                {
                    "incident_id": inc_id,
                    "scenario_key": spec.scenario_key,
                    "fault_type": spec.fault_type,
                    "root_cause_node": spec.root_cause_node,
                    "root_cause_interface": spec.root_cause_interface,
                    "location_type": spec.location_type,
                    "observability": spec.observability,
                    "difficulty": spec.difficulty,
                    "region": spec.region,
                }
            )

        # Agent-safe index.json: ONLY incident IDs (zero label leakage)
        _write_json(
            split_dir / "index.json",
            {
                "split": split_name,
                "count": len(incident_ids),
                "incident_ids": incident_ids,
            },
        )
        # Evaluator-only metadata index (FORBIDDEN for agent/baselines)
        _write_json(
            split_dir / "labels_index.json",
            {
                "split": split_name,
                "count": len(eval_entries),
                "incidents": eval_entries,
            },
        )

    if args.smoke:
        print(f"\n=== SMOKE COMPLETE: {inc_counter - failures}/{inc_counter} passed ===")
        return 0 if failures == 0 else 1

    disjoint_errs = (
        validate_split_disjointness(data_root / "dev", data_root / "test") if not failures else []
    )
    if disjoint_errs:
        print("\n[FAIL] Dev/Test disjointness violations:")
        for e in disjoint_errs:
            print(f"  - {e}")
    elif not failures:
        print("\n[PASS] Dev/Test split verified 100% config-disjoint (0 overlapping scenarios).")

    print(f"\n=== FULL DATASET COMPLETE: {inc_counter - failures}/{inc_counter} passed ===")
    return 0 if not failures and not disjoint_errs else 1


if __name__ == "__main__":
    sys.exit(main())
