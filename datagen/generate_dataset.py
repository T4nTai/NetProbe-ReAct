"""CLI for generating synthetic network RCA incidents on the live Containerlab lab (v2)."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from datagen.alert_gen import generate_alert
from datagen.collector import (
    collect_probes,
    collect_raw_logs,
    collect_snapshots,
    extract_snapshot_evidence_ids,
)
from datagen.injectors.base import ScenarioSpec
from datagen.injectors.faults import make_injector
from datagen.lab_exec import LabExecutor, LinkMonitorSession, utc_now_iso
from datagen.noise_gen import build_noise_levels
from datagen.qa import validate_incident, validate_split_disjointness
from datagen.scenarios import build_disjoint_dev_test_catalog, get_smoke_scenarios


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def generate_one_incident(
    lab: LabExecutor,
    spec: ScenarioSpec,
    incident_id: str,
    split: str,
    out_dir: Path,
    topology_src: Path,
) -> list[str]:
    """Run full inject -> capture -> save -> QA -> revert lifecycle for one incident."""
    t0 = time.monotonic()
    print(f"\n[{incident_id}] ({split}) {spec.scenario_key} [{spec.fault_type} @ {spec.root_cause_node}]")

    # 1. Ensure lab starts completely healthy
    ok, reason = lab.check_healthy()
    if not ok:
        print(f"  [!] Lab not healthy before injection ({reason}). Running hard reset...")
        lab.hard_reset_lab()

    lab.flush_all_acls()
    lab.clear_frr_logs()

    injector = make_injector(spec)
    window_start_dt = datetime.now(timezone.utc) - timedelta(seconds=15)
    window_start = window_start_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    monitor = LinkMonitorSession(prefix=lab.prefix)
    monitor.start()

    try:
        # 2. Inject fault and wait for observable effect
        fault_params = injector.inject(lab)
        effect_ok = injector.wait_for_effect(lab)
        if not effect_ok:
            print(f"  [WARN] wait_for_effect returned False for {spec.scenario_key}; proceeding to collect anyway.")

        # 3. Collect probes FIRST (so iptables counters increment naturally), then snapshots & logs
        probes = collect_probes(lab)
        snapshots = collect_snapshots(lab)
        monitor_events = monitor.stop()
        raw_logs = collect_raw_logs(lab, monitor_events)

        alert_ts = utc_now_iso()
        window_end_dt = datetime.now(timezone.utc) + timedelta(seconds=15)
        window_end = window_end_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        # 4. Build N0 / N1 / N2 logs with consistent, regex-resistant evidence IDs
        noise_levels, real_log_ids_by_device = build_noise_levels(
            raw_logs=raw_logs,
            window_start=window_start,
            window_end=window_end,
            seed=spec.variant_seed,
            root_cause_node=spec.root_cause_node,
        )

        # 5. Build alert.json & label.json
        alert = generate_alert(
            incident_id=incident_id,
            spec=spec,
            probes=probes,
            window_start=window_start,
            window_end=window_end,
            alert_timestamp=alert_ts,
        )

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
                "location_type": spec.location_type,
                "observability": spec.observability,
                "difficulty": spec.difficulty,
                "region": spec.region,
                "real_log_count": len(raw_logs),
            },
            "ground_truth_evidence": gt_evidence,
            "remediation_rubric": rubric,
        }

        # 6. Persist incident directory cleanly
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        _write_json(out_dir / "alert.json", alert)
        _write_json(out_dir / "label.json", label)
        _write_json(out_dir / "probes.json", probes)
        shutil.copy2(topology_src, out_dir / "topology.clab.yml")

        for level_name, records in noise_levels.items():
            _write_jsonl(out_dir / "logs" / f"{level_name}.jsonl", records)

        for cat, dev_map in snapshots.items():
            for dev, payload in dev_map.items():
                _write_json(out_dir / "snapshots" / cat / f"{dev}.json", payload)

    finally:
        try:
            monitor.stop()
        except Exception:
            pass
        try:
            injector.revert(lab)
            lab.flush_all_acls()
        except Exception as exc:
            print(f"  [!] Revert error: {exc}")

    # 7. Validate generated incident immediately
    errs = validate_incident(out_dir)

    # 8. Wait for soft recovery (fallback to hard reset if needed)
    if spec.fault_type != "no_fault":
        if not lab.wait_healthy(timeout=45, poll=2.0):
            print("  [!] Soft revert did not converge in 45s. Triggering hard reset...")
            lab.hard_reset_lab()

    elapsed = time.monotonic() - t0
    status_str = "PASS" if not errs else f"FAIL ({len(errs)} errors)"
    print(
        f"  -> {status_str} | real_logs={len(raw_logs)} | symptom={alert['symptom_type']} | elapsed={elapsed:.1f}s"
    )
    for e in errs:
        print(f"     - {e}")
    return errs


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate B2 Network RCA dataset on Containerlab (v2).")
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("--smoke", action="store_true", help="Generate 9 smoke incidents (1 per fault type).")
    mode_group.add_argument("--full", action="store_true", help="Generate full 117-incident disjoint dev/test dataset.")
    parser.add_argument("--out", type=Path, default=None, help="Override output root directory.")
    parser.add_argument("--resume", action="store_true", help="Skip incidents that already pass QA.")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    topology_src = repo_root / "lab" / "topology.clab.yml"
    lab = LabExecutor(repo_root=repo_root)

    if args.smoke:
        out_root = args.out or (repo_root / "data" / "tmp" / "smoke")
        scenarios = get_smoke_scenarios()
        failures = 0
        for idx, spec in enumerate(scenarios, start=1):
            inc_id = f"smoke_{idx:04d}"
            inc_dir = out_root / inc_id
            if args.resume and inc_dir.exists() and not validate_incident(inc_dir):
                print(f"[{inc_id}] Already valid, skipping (--resume).")
                continue
            errs = generate_one_incident(lab, spec, inc_id, "smoke", inc_dir, topology_src)
            if errs:
                failures += 1
        print(f"\n=== SMOKE COMPLETE: {len(scenarios) - failures}/{len(scenarios)} passed ({out_root}) ===")
        return 0 if failures == 0 else 1

    # Full dataset generation (36 disjoint dev / 81 disjoint test)
    data_root = args.out or (repo_root / "data")
    dev_specs, test_specs = build_disjoint_dev_test_catalog()
    print(f"Full dataset plan (disjoint v2): {len(dev_specs)} dev + {len(test_specs)} test = {len(dev_specs) + len(test_specs)} incidents")

    inc_counter = 0
    failures = 0
    for split_name, specs in (("dev", dev_specs), ("test", test_specs)):
        split_dir = data_root / split_name
        split_dir.mkdir(parents=True, exist_ok=True)
        incident_ids: list[str] = []
        eval_entries: list[dict[str, Any]] = []

        for spec in specs:
            inc_counter += 1
            inc_id = f"inc_{inc_counter:04d}"
            inc_dir = split_dir / inc_id
            if args.resume and inc_dir.exists() and not validate_incident(inc_dir):
                print(f"[{inc_id}] ({split_name}) Already valid, skipping (--resume).")
            else:
                errs = generate_one_incident(lab, spec, inc_id, split_name, inc_dir, topology_src)
                if errs:
                    failures += 1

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

    disjoint_errs = validate_split_disjointness(data_root / "dev", data_root / "test")
    if disjoint_errs:
        print("\n[FAIL] Dev/Test disjointness violations:")
        for e in disjoint_errs:
            print(f"  - {e}")
        failures += len(disjoint_errs)
    else:
        print("\n[PASS] Dev/Test split verified 100% config-disjoint (0 overlapping scenarios).")

    print(f"\n=== FULL DATASET COMPLETE: {inc_counter - failures}/{inc_counter} passed ===")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
