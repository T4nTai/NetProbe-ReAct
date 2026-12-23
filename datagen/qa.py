"""Automated Data Contract & anti-leakage QA validator for generated incidents."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Any

from datagen.alert_gen import ALERT_GENERATOR_VERSION, generate_alert
from datagen.collector import extract_snapshot_evidence_ids
from datagen.injectors.base import FAULT_TYPES, ScenarioSpec
from datagen.injectors.faults import BGP_PEER_INFO
from datagen.lab_exec import ACL_DEVICES, ALL_NODES, BGP_ROUTERS, OSPF_ROUTERS, ROUTERS
from datagen.noise_gen import LEGACY_TARGETS, NOISE_GENERATOR_VERSION, NOISE_TARGETS, _parse_iso
from datagen.scenarios import BGP_INTERFACES, build_disjoint_dev_test_catalog
from datagen.v5_design import OSPF_KEYS, VERSION, scenario_digest, validate_design
from tools.schemas import Label
from tools.telemetry_validation import validate_log, validate_public

ALLOWED_LOG_SOURCES = frozenset({"frr", "ip_monitor"})
BGP_TYPES = ("bgp_neighbor_misconfig", "bgp_tcp_blocked")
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
        _, chain, target, scope = _config_signature(label)
        rules = snapshots["acl"].get(dev, {}).get("chains", {}).get(chain, {}).get("rules", [])
        if not _matches_bgp_rules(dev, chain, target, scope, rules):
            errors.append(f"bgp_tcp_blocked on {dev} missing {chain} {target} {scope} TCP/179")
    elif label["fault_type"] == "no_fault":
        for k, pdata in probes["ping"].items():
            if pdata.get("loss_pct", 100.0) > 0.0:
                errors.append(f"no_fault incident has packet loss on {k}: {pdata['loss_pct']}%")

    return errors


def _matches_bgp_rules(
    node: str, chain: str, target: str, scope: str, rules: list[dict[str, Any]]
) -> bool:
    """Confirm both injected port directions and the actual IP filter in the snapshot."""
    if scope not in ("any", "peer", "pair") or chain not in ("INPUT", "OUTPUT"):
        return False
    peer = BGP_PEER_INFO[node]["peer_ip"]
    local = BGP_PEER_INFO[BGP_PEER_INFO[node]["peer_node"]]["peer_ip"]
    remote_match = peer if scope in ("peer", "pair") else "0.0.0.0/0"
    local_match = local if scope == "pair" else "0.0.0.0/0"
    source, dest = (remote_match, local_match) if chain == "INPUT" else (local_match, remote_match)
    if len(rules) != 2:
        return False
    ports = set()
    for rule in rules:
        if (
            rule["prot"] == "tcp"
            and rule["target"] == target
            and rule["source"].removesuffix("/32") == source
            and rule["destination"].removesuffix("/32") == dest
        ):
            matches = {"spt:179", "dpt:179"}.intersection(rule["extra"].split())
            if len(matches) != 1:
                return False
            ports.update(matches)
    return {"spt:179", "dpt:179"} <= ports


def scenario_label(spec: ScenarioSpec) -> dict[str, Any]:
    """Project a planned scenario onto the fields used by split QA."""
    return {
        "scenario_key": spec.scenario_key,
        "fault_type": spec.fault_type,
        "root_cause_node": spec.root_cause_node,
        "root_cause_interface": spec.root_cause_interface,
        "fault_params": spec.params,
    }


def _config_signature(label: dict[str, Any]) -> tuple[Any, ...]:
    """Group mirrored BGP faults together, including planned and captured parameter names."""
    ftype = label.get("fault_type")
    node = label.get("root_cause_node")
    iface = label.get("root_cause_interface")
    if ftype == "no_fault":
        # Independent healthy captures are distinguished by their private scenario key.
        return (ftype, label.get("scenario_key"))
    if ftype in BGP_TYPES:
        if node not in BGP_INTERFACES or iface != BGP_INTERFACES[node]:
            raise ValueError(f"Unexpected BGP endpoint {node}/{iface}")
        params = label["fault_params"]
        if ftype == "bgp_neighbor_misconfig":
            mode = params["mode"]
            if mode == "neighbor_shutdown":
                return (ftype, mode)
            asn = params.get("injected_remote_as", params.get("bad_as"))
            if mode != "wrong_as" or type(asn) is not int or not 1 <= asn < 2**32 - 1:
                raise ValueError("Invalid BGP mode or ASN")
            if asn == BGP_PEER_INFO[node]["peer_as"]:
                raise ValueError("Wrong ASN matches the actual peer")
            return (ftype, mode, asn)
        chain = params["chain"].upper()
        target = str(params.get("action", params.get("target"))).upper()
        scope = params.get("scope", "any")
        if chain not in ("INPUT", "OUTPUT") or target not in ("DROP", "REJECT"):
            raise ValueError("Invalid TCP/179 chain or target")
        if scope not in ("any", "peer", "pair"):
            raise ValueError("Invalid TCP/179 scope")
        return (ftype, chain, target, scope)
    if ftype == "acl_block_traffic":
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


def _check_groups(
    dev: dict[str, dict[str, Any]],
    test: dict[str, dict[str, Any]],
    *,
    legacy_bgp: bool = False,
) -> list[str]:
    errors = []
    dev_groups = {}
    for split, labels in (("dev", dev), ("test", test)):
        seen = set()
        for key, label in labels.items():
            try:
                group = _config_signature(label)
            except (KeyError, ValueError, TypeError, AttributeError) as exc:
                errors.append(f"{split}/{key}: invalid configuration: {exc}")
                continue
            if group[0] in BGP_TYPES:
                node = label["root_cause_node"]
                if legacy_bgp:
                    group = (group[0], node)
                elif (node, group) in seen:
                    errors.append(f"Duplicate BGP configuration in {split}/{key}: {node} {group}")
                seen.add((node, group))
            if split == "dev":
                dev_groups[group] = key
            elif group in dev_groups:
                errors.append(
                    f"Config overlap between dev/{dev_groups[group]} and test/{key}: {group}"
                )
    return errors


def location_counts(labels: list[dict[str, Any]]) -> dict[str, Counter[str]]:
    """Count nodes by fault type. Healthy captures have no faulty node."""
    counts: dict[str, Counter[str]] = {ft: Counter() for ft in FAULT_TYPES}
    for label in labels:
        counts[label["fault_type"]][label["root_cause_node"]] += 1
    return counts


def unseen_location_cases(dev: list[ScenarioSpec], test: list[ScenarioSpec]) -> list[ScenarioSpec]:
    """Test slice where a fault type was never seen on that node during development."""
    seen = {(s.fault_type, s.root_cause_node) for s in dev}
    return [
        s
        for s in test
        if s.fault_type != "no_fault" and (s.fault_type, s.root_cause_node) not in seen
    ]


def _check_balance(split: str, labels: list[dict[str, Any]], *, report: bool = False) -> list[str]:
    errors = []
    expected = 4 if split == "dev" else 9
    counts = location_counts(labels)
    for ft, nodes in counts.items():
        total = nodes.total()
        if total != expected:
            errors.append(f"{split}/{ft}: expected {expected} cases, found {total}")
        if not total or ft == "no_fault":
            continue
        if report:
            majority = max(nodes.values()) / total
            print(f"  {ft:26} {majority:6.1%}  {dict(sorted(nodes.items()))}")
            if len(nodes) == 1 and ft != "link_down_remote":
                print(f"[WARN] {split}/{ft}: only one node despite multiple possible locations")
        if ft in BGP_TYPES:
            if set(nodes) != set(BGP_ROUTERS) or max(nodes.values()) - min(nodes.values()) > 1:
                errors.append(f"{split}/{ft}: unbalanced BGP endpoints {dict(nodes)}")
    bgp = counts["bgp_neighbor_misconfig"] + counts["bgp_tcp_blocked"]
    if bgp["r1"] != bgp["isp"]:
        errors.append(f"{split}: unbalanced combined BGP endpoints {dict(bgp)}")
    return errors


def validate_catalog(
    dev: list[ScenarioSpec], test: list[ScenarioSpec], *, report: bool = False
) -> list[str]:
    """Run before capture. No lab, archived incidents or model are needed."""
    errors = []
    if len({s.scenario_key for s in dev + test}) != len(dev) + len(test):
        errors.append("Duplicate scenario keys across the catalog")
    groups = []
    for split, cases in (("dev", dev), ("test", test)):
        if report:
            print(f"{split} ({len(cases)}): majority-node accuracy given the fault type")
        labels = {s.scenario_key: scenario_label(s) for s in cases}
        groups.append(labels)
        errors.extend(_check_balance(split, list(labels.values()), report=report))
    errors.extend(_check_groups(*groups))
    errors.extend(validate_design(dev, test, report=report))
    if report:
        unseen = unseen_location_cases(dev, test)
        print(f"Test cases at unseen (fault, node) pairs: {len(unseen)}")
        print(dict(Counter(s.fault_type for s in unseen)))
    return errors


def check_history_dev(root: Path, test: list[ScenarioSpec]) -> list[str]:
    """Audit only published development labels, never historical test incidents."""
    if root.name != "dev" or root.resolve().name != "dev":
        return [f"Expected a dev directory: {root}"]
    try:
        index = json.loads((root / "index.json").read_text(encoding="utf-8"))
        ids = index["incident_ids"]
        if (
            index["split"] != "dev"
            or index["count"] != 36
            or len(ids) != len(set(ids))
            or len(ids) != 36
        ):
            raise ValueError("expected a complete v3/v4 dev index")
        historical = set()
        for case in ids:
            if not re.fullmatch(r"inc_(?:[0-9]{4}|[0-9a-f]{32})", case):
                raise ValueError("invalid dev ID")
            label = json.loads((root / case / "label.json").read_text(encoding="utf-8"))
            if label["split"] != "dev" or label["incident_id"] != case:
                raise ValueError("dev label identity mismatch")
            if label["fault_type"] != "no_fault":
                historical.add(_config_signature(label))
        return [
            f"{root}: historical dev overlap at {s.scenario_key}"
            for s in test
            if s.fault_type != "no_fault" and _config_signature(scenario_label(s)) in historical
        ]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return [f"{root}: cannot audit historical dev: {exc}"]


def _check_saved_design(dev: dict, test: dict) -> list[str]:
    """Compare private v5 labels with the complete planned split and injection values."""
    errors = []
    seeds = set()
    dev_specs, test_specs = build_disjoint_dev_test_catalog()
    for split, labels, specs in (("dev", dev, dev_specs), ("test", test, test_specs)):
        remaining = {s.scenario_key: s for s in specs}
        for case, label in labels.items():
            spec = remaining.pop(label.get("scenario_key"), None)
            if spec is None:
                errors.append(f"{split}/{case}: unexpected or repeated scenario")
                continue
            metadata = label.get("metadata", {})
            seed = metadata.get("noise_seed")
            if type(seed) is not int or not 0 <= seed < 2**64 or seed in seeds:
                errors.append(f"{split}/{case}: invalid or reused noise seed")
            else:
                seeds.add(seed)
            if (
                label.get("split") != split
                or metadata.get("dataset_version") != VERSION
                or metadata.get("scenario_sha256") != scenario_digest(spec)
                or label.get("fault_type") != spec.fault_type
                or label.get("root_cause_node") != spec.root_cause_node
                or label.get("root_cause_interface") != spec.root_cause_interface
            ):
                errors.append(f"{split}/{case}: does not match v{VERSION} design")
                continue
            params = label.get("fault_params", {})
            ft = spec.fault_type
            if ft == "no_fault":
                continue
            expected = {"target_device": spec.root_cause_node}
            if ft in BGP_TYPES:
                try:
                    if _config_signature(label) != _config_signature(scenario_label(spec)):
                        errors.append(f"{split}/{case}: unexpected BGP configuration")
                except (KeyError, ValueError, TypeError, AttributeError):
                    continue  # Malformed BGP is reported by _check_groups.
            elif ft == "acl_block_traffic":
                expected.update({k: spec.params[k] for k in ("src_cidr", "dst_cidr", "proto")})
            else:
                expected["target_interface"] = spec.root_cause_interface
                for k in OSPF_KEYS.get(ft, ()):
                    expected[k.replace("bad_", "injected_")] = spec.params[k]
            if any(params.get(k) != v for k, v in expected.items()):
                errors.append(f"{split}/{case}: unexpected injection parameters")
        if remaining:
            errors.append(f"{split}: missing {len(remaining)} planned scenarios")
    return errors


def validate_split_disjointness(dev_dir: Path, test_dir: Path) -> list[str]:
    """Verify saved configurations and incident IDs, including legacy node-disjoint BGP."""
    if not dev_dir.is_dir() or not test_dir.is_dir():
        return ["Missing dev or test directory"]

    def read_labels(root: Path) -> dict[str, dict[str, Any]]:
        return {
            p.parent.name: json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(root.glob("*/label.json"))
        }

    dev, test = read_labels(dev_dir), read_labels(test_dir)
    errors = []
    for split, labels in (("dev", dev), ("test", test)):
        if not labels:
            errors.append(f"No labels found in {split}")
        for key, label in labels.items():
            if label.get("incident_id") != key:
                errors.append(f"{split}/{key}: incident ID differs from directory")
    for key in sorted(dev.keys() & test.keys()):
        errors.append(f"Incident ID overlap between dev and test: {key}")

    # Released v3/v4 used endpoint isolation and repeated the same ACLs.
    # Only accept that policy for the complete historical BGP layout.
    scoped = any("scope" in x.get("fault_params", {}) for x in [*dev.values(), *test.values()])
    legacy = not scoped and all(
        Counter(x["root_cause_node"] for x in labels.values() if x["fault_type"] == ft) == {node: n}
        for labels, node, n in ((dev, "isp", 4), (test, "r1", 9))
        for ft in BGP_TYPES
    )
    if scoped:
        errors.extend(_check_balance("dev", list(dev.values())))
        errors.extend(_check_balance("test", list(test.values())))
    if any("dataset_version" in x.get("metadata", {}) for x in [*dev.values(), *test.values()]):
        errors.extend(_check_saved_design(dev, test))
    errors.extend(_check_groups(dev, test, legacy_bgp=legacy))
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
    if sys.argv[1:2] == ["--check-catalog"]:
        import argparse

        parser = argparse.ArgumentParser(description="Offline v5 catalog checks")
        parser.add_argument("--check-catalog", action="store_true")
        parser.add_argument("--history-dev", nargs="+", type=Path, default=[])
        args = parser.parse_args()
        dev, test = build_disjoint_dev_test_catalog()
        errs = validate_catalog(dev, test, report=True)
        for root in args.history_dev:
            issues = check_history_dev(root, test)
            errs.extend(issues)
            print(f"History {root}: {len(issues)} problems")
        for e in errs:
            print(f"[FAIL] {e}")
        if not errs:
            print("[PASS] Catalog balance and configuration isolation verified.")
        sys.exit(int(bool(errs)))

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

    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(f"data/tmp/smoke-v{VERSION}")
    ok = validate_directory(target)
    sys.exit(0 if ok else 1)
