"""Replay read-only tool backend: answers the 10 tools from a saved incident directory.

Used for every offline evaluation run. It mirrors ``LiveBackend`` exactly (same method
signatures, same output shapes, same input validation and error messages) so that agents
and baselines behave identically in Replay and Live mode.

Anti-leakage (docs/data_contract.md §1): this backend never opens ``label.json`` or
``labels_index.json``. Every file read goes through ``_resolve_safe`` which refuses those
names and anything outside the incident directory.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path
from typing import Any

from tools.backend_base import (
    BASELINE_TOPOLOGY,
    HOST_IP_MAP,
    IP_TO_HOST_MAP,
    MAX_LOG_LIMIT,
    ROUTER_LOOPBACK_MAP,
    VALID_ACL_DEVICES,
    VALID_BGP_ROUTERS,
    VALID_DEVICES,
    VALID_HOSTS,
    VALID_OSPF_ROUTERS,
    VALID_ROUTERS,
    ToolBackend,
    extract_evidence_ids,
)
from tools.telemetry_validation import validate_log, validate_public

# Must match tools/live_backend.py (kept local so Replay does not import docker tooling).
VALID_DAEMONS: frozenset[str] = frozenset({"ospfd", "bgpd", "zebra", "kernel", "systemd"})
VALID_SEVERITIES: frozenset[str] = frozenset(
    {"debug", "info", "notice", "warning", "error", "critical"}
)
VALID_NOISE_LEVELS: tuple[str, ...] = ("N0", "N1", "N2")
IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
MAX_QUERY_LEN = 200

# Ground-truth files that agents, tools and baselines must never read.
FORBIDDEN_FILENAMES: frozenset[str] = frozenset({"label.json", "labels_index.json"})


class LeakageError(PermissionError):
    """Raised when code tries to read ground-truth files through the replay backend."""


def _normalize_device(device: str) -> str:
    return device.strip().lower()


def list_incidents(split_dir: str | Path) -> list[Path]:
    """Return incident directories of a split using only the agent-safe ``index.json``.

    Falls back to listing ``inc_*`` directories when ``index.json`` is missing.
    """
    split_dir = Path(split_dir)
    index_path = split_dir / "index.json"
    if index_path.is_file():
        index = json.loads(index_path.read_text(encoding="utf-8"))
        ids = index.get("incident_ids")
        if not isinstance(ids, list):
            raise ValueError(f"{index_path} has no 'incident_ids' list (dataset older than v2?)")
        return [split_dir / str(inc_id) for inc_id in ids]
    return sorted(p for p in split_dir.iterdir() if p.is_dir() and p.name.startswith("inc_"))


class ReplayBackend(ToolBackend):
    """Read-only backend replaying probes, snapshots and logs captured at incident time."""

    def __init__(self, incident_dir: str | Path, noise_level: str = "N1") -> None:
        if noise_level not in VALID_NOISE_LEVELS:
            raise ValueError(
                f"noise_level must be one of {VALID_NOISE_LEVELS}, got '{noise_level}'"
            )
        self.incident_dir = Path(incident_dir).resolve()
        if not (self.incident_dir / "alert.json").is_file():
            raise FileNotFoundError(
                f"Not an incident directory (missing alert.json): {self.incident_dir}"
            )
        self.noise_level = noise_level
        self.observed_evidence_ids: set[str] = set()
        self._json_cache: dict[str, Any] = {}
        self._logs: list[dict[str, Any]] | None = None

    # ------------------------------------------------------------------ helpers

    @property
    def incident_id(self) -> str:
        return self.incident_dir.name

    def _resolve_safe(self, relative: str) -> Path:
        path = (self.incident_dir / relative).resolve()
        if path.name in FORBIDDEN_FILENAMES:
            raise LeakageError(f"Access to ground-truth file '{path.name}' is forbidden")
        if not path.is_relative_to(self.incident_dir):
            raise LeakageError(f"Path escapes the incident directory: {relative}")
        return path

    def _read_json(self, relative: str) -> Any | None:
        """Read a JSON file once (cached). Returns ``None`` if the file does not exist."""
        if relative not in self._json_cache:
            path = self._resolve_safe(relative)
            if not path.is_file():
                return None
            payload = json.loads(path.read_text(encoding="utf-8"))
            validate_public(relative, payload)
            self._json_cache[relative] = payload
        return self._json_cache[relative]

    def _load_logs(self) -> list[dict[str, Any]]:
        if self._logs is None:
            path = self._resolve_safe(f"logs/{self.noise_level}.jsonl")
            records: list[dict[str, Any]] = []
            if path.is_file():
                with path.open(encoding="utf-8") as fh:
                    for line in fh:
                        if line.strip():
                            record = json.loads(line)
                            validate_log(record)
                            records.append(record)
            records.sort(key=lambda r: (r.get("timestamp", ""), r.get("evidence_id", "")))
            self._logs = records
        return self._logs

    def _snapshot(self, category: str, device: str) -> dict[str, Any]:
        data = self._read_json(f"snapshots/{category}/{device}.json")
        if data is None:
            return self._error(
                f"No '{category}' snapshot was captured for device '{device}' in this incident.",
                device=device,
            )
        # Deep copy so callers (and prefix filtering) never mutate the cache.
        return copy.deepcopy(data)

    def _track(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.observed_evidence_ids.update(extract_evidence_ids(payload))
        return payload

    def _error(self, message: str, **extra: Any) -> dict[str, Any]:
        out: dict[str, Any] = {"error": message}
        out.update(extra)
        return out

    def get_alert(self) -> dict[str, Any]:
        """Return alert.json — the task input given to every system (not one of the 10 tools)."""
        alert = self._read_json("alert.json")
        return copy.deepcopy(alert)

    # ------------------------------------------------------------------ tool 1

    def search_logs(
        self,
        device: str | None = None,
        daemon: str | None = None,
        query: str | None = None,
        severity: str | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> dict[str, Any]:
        dev_filter: str | None = None
        if device is not None and device.strip():
            dev_filter = _normalize_device(device)
            if dev_filter not in VALID_DEVICES:
                return self._error(f"Unknown device '{device}'. Valid: {sorted(VALID_DEVICES)}")

        daemon_filter: str | None = None
        if daemon is not None and daemon.strip():
            daemon_filter = daemon.strip().lower()
            if daemon_filter not in VALID_DAEMONS:
                return self._error(f"Unknown daemon '{daemon}'. Valid: {sorted(VALID_DAEMONS)}")

        sev_filter: str | None = None
        if severity is not None and severity.strip():
            sev_filter = severity.strip().lower()
            if sev_filter not in VALID_SEVERITIES:
                return self._error(
                    f"Unknown severity '{severity}'. Valid: {sorted(VALID_SEVERITIES)}"
                )

        try:
            safe_limit = max(1, min(int(limit), MAX_LOG_LIMIT))
            safe_offset = max(0, int(offset))
        except (TypeError, ValueError):
            return self._error(
                f"limit/offset must be integers (got limit={limit!r}, offset={offset!r})"
            )

        pattern: re.Pattern[str] | None = None
        if query is not None and query.strip():
            q = query.strip()
            if len(q) > MAX_QUERY_LEN:
                return self._error(f"query is too long ({len(q)} chars, max {MAX_QUERY_LEN})")
            try:
                pattern = re.compile(q, flags=re.IGNORECASE)
            except re.error:
                pattern = re.compile(re.escape(q), flags=re.IGNORECASE)

        matched: list[dict[str, Any]] = []
        for rec in self._load_logs():
            if dev_filter and rec.get("device") != dev_filter:
                continue
            if daemon_filter and rec.get("daemon") != daemon_filter:
                continue
            if sev_filter and rec.get("severity") != sev_filter:
                continue
            if pattern and not pattern.search(rec.get("message", "")):
                continue
            matched.append(rec)

        page = [dict(rec) for rec in matched[safe_offset : safe_offset + safe_limit]]
        return self._track(
            {
                "mode": "replay",
                "total_matched": len(matched),
                "returned": len(page),
                "offset": safe_offset,
                "limit": safe_limit,
                "entries": page,
            }
        )

    # ------------------------------------------------------------------ tool 2

    def get_topology(self) -> dict[str, Any]:
        payload = copy.deepcopy(BASELINE_TOPOLOGY)
        payload["topology_file_exists"] = (self.incident_dir / "topology.clab.yml").is_file()
        return self._track(payload)

    # ------------------------------------------------------------------ tools 3-8

    def get_interface_status(self, device: str) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_DEVICES:
            return self._error(f"Unknown device '{device}'. Valid: {sorted(VALID_DEVICES)}")
        return self._track(self._snapshot("interfaces", dev))

    def get_ospf_neighbors(self, device: str) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_OSPF_ROUTERS:
            return self._error(
                f"Device '{device}' does not run OSPF. OSPF routers: {sorted(VALID_OSPF_ROUTERS)}",
                device=dev,
            )
        return self._track(self._snapshot("ospf_neighbors", dev))

    def get_ospf_interface(self, device: str) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_OSPF_ROUTERS:
            return self._error(
                f"Device '{device}' does not run OSPF. OSPF routers: {sorted(VALID_OSPF_ROUTERS)}",
                device=dev,
            )
        return self._track(self._snapshot("ospf_interface", dev))

    def get_bgp_summary(self, device: str) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_BGP_ROUTERS:
            return self._error(
                f"Device '{device}' does not run BGP. BGP routers: {sorted(VALID_BGP_ROUTERS)}",
                device=dev,
            )
        return self._track(self._snapshot("bgp_summary", dev))

    def get_routes(self, device: str, prefix: str | None = None) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_ROUTERS:
            return self._error(
                f"Device '{device}' is not a router. Routers: {sorted(VALID_ROUTERS)}",
                device=dev,
            )
        data = self._snapshot("routes", dev)
        if "error" in data:
            return data
        if prefix is not None and prefix.strip():
            pfx = prefix.strip()
            # Same matching rule as LiveBackend: exact prefix or substring.
            data["routes"] = [r for r in data["routes"] if r["prefix"] == pfx or pfx in r["prefix"]]
            data["filter_prefix"] = pfx
        return self._track(data)

    def get_acl(self, device: str) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_ACL_DEVICES:
            return self._error(
                f"ACL inspection not supported on '{device}'. Valid: {sorted(VALID_ACL_DEVICES)}",
                device=dev,
            )
        return self._track(self._snapshot("acl", dev))

    # ------------------------------------------------------------------ tools 9-10

    def _resolve_probe(self, kind: str, src: str, dst: str) -> dict[str, Any]:
        """Look up a captured host-to-host probe. ``kind`` is ``ping`` or ``traceroute``."""
        src_norm = _normalize_device(src)
        dst_norm = _normalize_device(dst)

        if src_norm not in VALID_HOSTS and src_norm not in VALID_ROUTERS:
            return self._error(
                f"Invalid ping/traceroute source '{src}'. "
                f"Allowed: {sorted(VALID_HOSTS | VALID_ROUTERS)}"
            )
        if dst_norm in HOST_IP_MAP:
            dst_host = dst_norm
        elif IPV4_RE.match(dst_norm) and dst_norm in IP_TO_HOST_MAP:
            dst_host = IP_TO_HOST_MAP[dst_norm]
        elif dst_norm in ROUTER_LOOPBACK_MAP or IPV4_RE.match(dst_norm):
            return self._error(
                f"Replay mode only has host-to-host probes captured at incident time; "
                f"destination '{dst}' must be a host {sorted(VALID_HOSTS)} or its IP."
            )
        else:
            return self._error(
                f"Invalid destination '{dst}'. "
                "Provide a host (h1..h4), router (r1..r5, isp), or IPv4 address."
            )
        if src_norm not in VALID_HOSTS:
            return self._error(
                f"Replay mode only has host-to-host probes captured at incident time; "
                f"source '{src}' must be a host {sorted(VALID_HOSTS)}."
            )
        if src_norm == dst_host:
            return self._error(f"Source and destination are the same host '{src_norm}'.")

        probes = self._read_json("probes.json") or {}
        record = probes.get(kind, {}).get(f"{src_norm}->{dst_host}")
        if record is None:
            return self._error(f"No {kind} result for {src_norm} -> {dst_host} in this incident.")
        return self._track(copy.deepcopy(record))

    def ping(self, src: str, dst: str) -> dict[str, Any]:
        return self._resolve_probe("ping", src, dst)

    def traceroute(self, src: str, dst: str) -> dict[str, Any]:
        return self._resolve_probe("traceroute", src, dst)


# ---------------------------------------------------------------------- CLI


def _run_self_test(backend: ReplayBackend) -> int:
    checks: list[tuple[str, dict[str, Any]]] = [
        ("get_topology", backend.get_topology()),
        ("get_interface_status(sw1)", backend.get_interface_status("sw1")),
        ("get_ospf_neighbors(r1)", backend.get_ospf_neighbors("r1")),
        ("get_ospf_interface(r1)", backend.get_ospf_interface("r1")),
        ("get_bgp_summary(r1)", backend.get_bgp_summary("r1")),
        ("get_routes(r2, 203.0.113.0/24)", backend.get_routes("r2", prefix="203.0.113.0/24")),
        ("get_acl(r1)", backend.get_acl("r1")),
        ("ping(h1, h4)", backend.ping("h1", "h4")),
        ("traceroute(h1, h2)", backend.traceroute("h1", "h2")),
        ("search_logs(limit=5)", backend.search_logs(limit=5)),
    ]
    failed = 0
    for name, out in checks:
        if "error" in out:
            print(f"[FAIL] {name}: {out['error']}")
            failed += 1
        else:
            eids = extract_evidence_ids(out)
            print(f"[PASS] {name:32s} | evidence_ids={len(eids):3d} | sample={sorted(eids)[:3]}")
    print(
        f"\nReplayBackend self-test ({backend.incident_id}, {backend.noise_level}): "
        f"{len(checks) - failed}/{len(checks)} passed | "
        f"observed IDs={len(backend.observed_evidence_ids)}"
    )
    return 0 if failed == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Replay read-only tool backend CLI.")
    parser.add_argument(
        "incident_dir", type=Path, help="Path to an incident, e.g. data/dev/inc_0001"
    )
    parser.add_argument(
        "--noise", default="N1", choices=VALID_NOISE_LEVELS, help="Log noise level."
    )
    parser.add_argument("--self-test", action="store_true", help="Run all 10 tools once.")
    parser.add_argument("--tool", type=str, help="Run a single tool by name.")
    parser.add_argument(
        "--args", type=str, default="{}", help="JSON dict of keyword arguments for --tool."
    )
    args = parser.parse_args()

    backend = ReplayBackend(args.incident_dir, noise_level=args.noise)
    if args.self_test:
        return _run_self_test(backend)
    if args.tool:
        fn = getattr(backend, args.tool, None)
        if (
            fn is None
            or args.tool.startswith("_")
            or args.tool not in ToolBackend.__abstractmethods__
        ):
            print(f"Unknown tool: {args.tool}", file=sys.stderr)
            return 2
        print(json.dumps(fn(**json.loads(args.args)), indent=2, ensure_ascii=False))
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
