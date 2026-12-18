"""Automated Data Contract & anti-leakage QA validator for generated incidents."""

from __future__ import annotations

import json
import re
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

from datagen.alert_gen import ALERT_GENERATOR_VERSION, generate_alert
from datagen.collector import extract_snapshot_evidence_ids
from datagen.lab_exec import ACL_DEVICES, ALL_NODES, BGP_ROUTERS, OSPF_ROUTERS, ROUTERS
from datagen.noise_gen import LEGACY_TARGETS, NOISE_GENERATOR_VERSION, NOISE_TARGETS, _parse_iso
from tools.schemas import Label
from tools.telemetry_validation import validate_log, validate_public

ALLOWED_LOG_SOURCES = frozenset({"frr", "ip_monitor"})
FRR_XREF_TAG_RE = re.compile(r"^\[[A-Z0-9]{5}-[A-Z0-9]{5}\]")


def is_opaque_id(incident_id: str, split: str) -> bool:
    prefix = "smoke" if split == "smoke" else "inc"
    return re.fullmatch(rf"{prefix}_[0-9a-f]{{32}}", incident_id) is not None


def validate_incident(inc_dir: Path) -> list[str]:
    """Return list of QA error messages for an incident directory (empty list = PASS)."""
    try:
        return _validate_incident(inc_dir)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        return [f"Invalid incident: {exc}"]


def _validate_incident(inc_dir: Path) -> list[str]:
    errors: list[str] = []

    required_files = [
        inc_dir / "alert.json",
        inc_dir / "label.json",
        inc_dir / "probes.json",
        inc_dir / "topology.clab.yml",
        inc_dir / "logs" / "N0.jsonl",
        inc_dir / "logs" / "N1.jsonl",
        inc_dir / "logs" / "N2.jsonl",
    ]
    for f in required_files:
        if not f.is_file() or f.stat().st_size == 0:
            errors.append(f"Missing or empty file: {f.relative_to(inc_dir)}")
    if errors:
        return errors

    alert = json.loads((inc_dir / "alert.json").read_text(encoding="utf-8"))
    label = json.loads((inc_dir / "label.json").read_text(encoding="utf-8"))
    probes = json.loads((inc_dir / "probes.json").read_text(encoding="utf-8"))

    Label.model_validate(label, strict=True)
    validate_public("alert.json", alert)
    validate_public("probes.json", probes)
    metadata = label["metadata"]
    legacy = (
        re.fullmatch(r"(?:inc|smoke)_\d{4}", inc_dir.name) is not None
        and metadata.get("noise_generator_version") in (None, 2, 3)
        and metadata.get("alert_generator_version") is None
    )
    if not legacy:
        if metadata.get("noise_generator_version") != NOISE_GENERATOR_VERSION:
            errors.append("Unknown or missing noise generator version")
        seed = metadata.get("noise_seed")
        if type(seed) is not int or not 0 <= seed < 2**64:
            errors.append("Invalid or missing noise seed")
        count = metadata.get("real_log_count")
        if type(count) is not int or not 0 <= count <= NOISE_TARGETS["N0"]:
            errors.append("Captured log count outside N0 capacity")

    # 2. Validate probes completeness (12 pairs)
    if len(probes.get("ping", {})) != 12:
        errors.append(f"Expected 12 ping pairs, got {len(probes.get('ping', {}))}")
    if len(probes.get("traceroute", {})) != 12:
        errors.append(f"Expected 12 traceroute pairs, got {len(probes.get('traceroute', {}))}")

    # 3. Load and verify all snapshot files
    snap_root = inc_dir / "snapshots"
    snapshots: dict[str, dict[str, dict[str, Any]]] = {
        "interfaces": {},
        "ospf_neighbors": {},
        "ospf_interface": {},
        "bgp_summary": {},
        "routes": {},
        "acl": {},
    }
    expected_snaps = {
        "interfaces": ALL_NODES,
        "ospf_neighbors": OSPF_ROUTERS,
        "ospf_interface": OSPF_ROUTERS,
        "bgp_summary": BGP_ROUTERS,
        "routes": ROUTERS,
        "acl": ACL_DEVICES,
    }
    for cat, devices in expected_snaps.items():
        for dev in devices:
            p = snap_root / cat / f"{dev}.json"
            if not p.is_file():
                errors.append(f"Missing snapshot: snapshots/{cat}/{dev}.json")
            else:
                payload = json.loads(p.read_text(encoding="utf-8"))
                validate_public(f"snapshots/{cat}/{dev}.json", payload)
                if payload["device"] != dev:
                    errors.append(f"Wrong device in {cat}/{dev}.json")
                snapshots[cat][dev] = payload

    # 3b. Enforce baseline MTU=1500 on all data interfaces (except injected MTU mismatch target)
    mtu_target = (
        (label.get("root_cause_node"), label.get("root_cause_interface"))
        if label.get("fault_type") == "ospf_mtu_mismatch"
        else (None, None)
    )
    for dev, dev_data in snapshots["interfaces"].items():
        for iface in dev_data.get("interfaces", []):
            ifname = iface.get("ifname", "")
            if not ifname.startswith("eth"):
                continue
            mtu = iface.get("mtu")
            if (dev, ifname) == mtu_target:
                if mtu == 1500:
                    errors.append(f"ospf_mtu_mismatch target {dev}:{ifname} still has MTU=1500")
            elif mtu != 1500:
                errors.append(f"Non-baseline MTU on {dev}:{ifname}: got {mtu}, expected 1500")

    # 3c. Enforce FRR 10 OSPF fields are populated (not None)
    for dev, dev_data in snapshots["ospf_interface"].items():
        for iface in dev_data.get("interfaces", []):
            ifname = iface.get("ifname", "")
            if not ifname.startswith("eth") or iface.get("passive"):
                continue
            if iface.get("hello_interval_ms") is None:
                errors.append(f"ospf_interface {dev}:{ifname} has hello_interval_ms=None")
            if iface.get("dead_interval_ms") is None:
                errors.append(f"ospf_interface {dev}:{ifname} has dead_interval_ms=None")

    for dev, dev_data in snapshots["ospf_neighbors"].items():
        for nbr in dev_data.get("neighbors", []):
            nid = nbr.get("neighbor_id")
            if nbr.get("priority") is None:
                errors.append(f"ospf_neighbors {dev}:{nid} has priority=None")
            if not nbr.get("state"):
                errors.append(f"ospf_neighbors {dev}:{nid} has empty state")
            if nbr.get("dead_time_msec") is None:
                errors.append(f"ospf_neighbors {dev}:{nid} has dead_time_msec=None")

    # v3 padded to a minimum and could extend a short window to 60 seconds.
    start, end = _parse_iso(alert["window_start"]), _parse_iso(alert["window_end"])
    if start >= end:
        errors.append("Invalid log window")
    if legacy:
        end = max(end, start + timedelta(seconds=60))
    previous = {}
    log_ids_by_level: dict[str, set[str]] = {}
    targets = LEGACY_TARGETS if legacy else NOISE_TARGETS
    for level, target in targets.items():
        lp = inc_dir / "logs" / f"{level}.jsonl"
        records = {}
        last = None
        with lp.open(encoding="utf-8") as fh:
            for line_number, line in enumerate(fh, 1):
                try:
                    rec = json.loads(line)
                    validate_log(rec)
                    stamp = _parse_iso(rec["timestamp"])
                except ValueError as exc:
                    return [f"logs/{level}.jsonl:{line_number}: {exc}"]
                eid = rec["evidence_id"]
                if eid in records:
                    return [f"Duplicate log evidence_id in {level}: {eid}"]
                if not start <= stamp <= end:
                    return [f"Log outside alert window in {level}: {eid}"]
                if not legacy and last is not None and (stamp, eid) < last:
                    return [f"Unsorted records in {level}"]
                last = (stamp, eid)
                if rec["source"] == "frr" and not FRR_XREF_TAG_RE.match(rec["message"]):
                    return [f"Missing FRR tag in {level}: {eid}"]
                records[eid] = rec
        if len(records) < target or (not legacy and len(records) != target):
            errors.append(f"Wrong log count in {level}: {len(records)} (target {target})")
        if any(records.get(key) != row for key, row in previous.items()):
            errors.append(f"Missing or changed log evidence in {level}")
        previous = records
        log_ids_by_level[level] = set(records)

    # 5. Verify ground_truth_evidence IDs actually exist in the incident
    universe = extract_snapshot_evidence_ids(probes, snapshots) | log_ids_by_level["N0"]
    gt = label.get("ground_truth_evidence", {})
    req_groups = gt.get("required_groups", [])
    if not req_groups:
        errors.append("ground_truth_evidence.required_groups is empty")
    for g in req_groups:
        for eid in g:
            if eid not in universe:
                errors.append(f"Required evidence_id missing from incident data: {eid}")

    # 6. Anti-leakage check on alert.json
    if alert.get("incident_id") != inc_dir.name or label.get("incident_id") != inc_dir.name:
        errors.append("Incident ID differs between directory, alert and label")
    # Archived v3 incidents predate the alert generator version and opaque IDs.
    version = label.get("metadata", {}).get("alert_generator_version")
    opaque = is_opaque_id(inc_dir.name, label.get("split", ""))
    if not legacy:
        if not opaque:
            errors.append("Expected an opaque incident ID")
        if version != ALERT_GENERATOR_VERSION:
            errors.append("Unknown or missing alert generator version")
        try:
            expected = generate_alert(inc_dir.name, probes, alert["timestamp"])
            if alert != expected:
                errors.append("Alert does not match measured probe symptoms")
        except (KeyError, ValueError, TypeError, AttributeError):
            errors.append("Cannot verify alert against probe data")
    alert_text = json.dumps(alert).lower()
    if label["fault_type"] != "no_fault" and label["fault_type"] in alert_text:
        errors.append(f"Alert text leaks fault_type '{label['fault_type']}'")
    if label["fault_type"] == "link_down_remote" and "sw1" in alert_text:
        errors.append("Alert text leaks remote root-cause node 'sw1'")
    if label["fault_type"] == "no_fault" and "no_fault" in alert_text:
        errors.append("Alert text leaks 'no_fault'")

    # 7. Fault-specific sanity checks
    if label["fault_type"] == "acl_block_traffic":
        dev = label["root_cause_node"]
        fwd_rules = (
            snapshots["acl"].get(dev, {}).get("chains", {}).get("FORWARD", {}).get("rules", [])
        )
        if not fwd_rules or fwd_rules[0].get("pkts", 0) <= 0:
            errors.append(f"acl_block_traffic on {dev} has no hit packets (pkts=0) in FORWARD rule")
    elif label["fault_type"] == "bgp_tcp_blocked":
        dev = label["root_cause_node"]
        chain = str(label.get("fault_params", {}).get("chain", "INPUT")).upper()
        rules = snapshots["acl"].get(dev, {}).get("chains", {}).get(chain, {}).get("rules", [])
        if not rules:
            errors.append(f"bgp_tcp_blocked on {dev} missing {chain} DROP/REJECT rules in snapshot")
    elif label["fault_type"] == "no_fault":
        for k, pdata in probes["ping"].items():
            if pdata.get("loss_pct", 100.0) > 0.0:
                errors.append(f"no_fault incident has packet loss on {k}: {pdata['loss_pct']}%")

    return errors


def _config_signature(label: dict[str, Any]) -> tuple[Any, ...]:
    """Canonical config signature to ensure zero overlap between dev and test splits."""
    ftype = label.get("fault_type")
    node = label.get("root_cause_node")
    iface = label.get("root_cause_interface")
    if ftype == "no_fault":
        # Independent healthy captures are distinguished by their private scenario key.
        return (ftype, label.get("scenario_key"))
    if ftype in ("acl_block_traffic", "bgp_neighbor_misconfig", "bgp_tcp_blocked"):
        # Stronger guarantee: even the root-cause node itself is disjoint between dev and test
        return (ftype, node)
    return (ftype, node, iface)


def validate_index_no_leakage(split_dir: Path) -> list[str]:
    """Ensure split/index.json does not leak ground-truth labels."""
    idx_path = split_dir / "index.json"
    if not idx_path.is_file():
        return []
    index = json.loads(idx_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    if not isinstance(index, dict) or set(index) != {"split", "count", "incident_ids"}:
        return [f"{idx_path} must contain only split, count and incident_ids"]
    ids = index["incident_ids"]
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        return [f"{idx_path} has invalid incident_ids"]
    if len(set(ids)) != len(ids) or len(ids) != index["count"]:
        errors.append(f"{idx_path} has duplicate IDs or incorrect count")
    if any(is_opaque_id(i, index["split"]) for i in ids):
        if ids != sorted(ids) or not all(is_opaque_id(i, index["split"]) for i in ids):
            errors.append(f"{idx_path} must list only opaque IDs sorted by ID")
    elif any(not re.fullmatch(r"(?:inc|smoke)_\d{4}", i) for i in ids):
        errors.append(f"{idx_path} contains nonstandard incident IDs")
    return errors


def validate_split_disjointness(dev_dir: Path, test_dir: Path) -> list[str]:
    """Verify ZERO config-signature overlap between dev and test splits."""
    if not dev_dir.is_dir() or not test_dir.is_dir():
        return []

    dev_sigs: dict[tuple[Any, ...], str] = {}
    for p in sorted(dev_dir.iterdir()):
        lp = p / "label.json"
        if p.is_dir() and lp.is_file():
            lbl = json.loads(lp.read_text(encoding="utf-8"))
            dev_sigs[_config_signature(lbl)] = p.name

    errors: list[str] = []
    for p in sorted(test_dir.iterdir()):
        lp = p / "label.json"
        if p.is_dir() and lp.is_file():
            lbl = json.loads(lp.read_text(encoding="utf-8"))
            sig = _config_signature(lbl)
            if sig in dev_sigs:
                errors.append(
                    f"Config overlap between dev/{dev_sigs[sig]} and test/{p.name}: {sig}"
                )
    return errors


def validate_directory(root: Path) -> bool:
    inc_dirs = sorted(p for p in root.iterdir() if p.is_dir() and (p / "label.json").is_file())
    if not inc_dirs:
        print(f"[WARN] No incident directories found under {root}")
        return False

    total_errors = 0
    idx_errs = validate_index_no_leakage(root)
    for e in idx_errs:
        total_errors += 1
        print(f"[FAIL] {e}")

    for inc_dir in inc_dirs:
        errs = validate_incident(inc_dir)
        if errs:
            total_errors += len(errs)
            print(f"[FAIL] {inc_dir.name}:")
            for e in errs:
                print(f"   - {e}")
        else:
            lbl = json.loads((inc_dir / "label.json").read_text(encoding="utf-8"))
            print(
                f"[PASS] {inc_dir.name} | {lbl['fault_type']:22s} | rc={lbl['root_cause_node']:4s} "
                f"| obs={lbl['metadata']['observability']:6s} "
                f"| loc={lbl['metadata']['location_type']}"
            )

    print(
        f"\nQA Summary for {root}: {len(inc_dirs)} incidents checked, {total_errors} total errors."
    )
    return total_errors == 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--check-disjoint":
        data_root = Path(sys.argv[2])
        errs = validate_split_disjointness(data_root / "dev", data_root / "test")
        errs += validate_index_no_leakage(data_root / "dev")
        errs += validate_index_no_leakage(data_root / "test")
        if errs:
            for e in errs:
                print(f"[FAIL] {e}")
            sys.exit(1)
        print("[PASS] No config overlap. Public indexes passed structural checks.")
        sys.exit(0)

    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/tmp/smoke")
    ok = validate_directory(target)
    sys.exit(0 if ok else 1)
