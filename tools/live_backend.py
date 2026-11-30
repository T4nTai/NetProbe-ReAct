"""Live read-only tool backend executing commands directly against Containerlab via `docker exec`."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from datagen.collector import (
    _collect_acl,
    _collect_bgp_summary,
    _collect_interfaces,
    _collect_ospf_interface,
    _collect_ospf_neighbors,
    _collect_routes,
    _parse_frr_log_line,
    _parse_ping,
    _parse_traceroute,
)
from datagen.lab_exec import LAB_PREFIX, ROUTERS, LabExecutor, LinkMonitorEvent, utc_now_iso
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

VALID_DAEMONS: frozenset[str] = frozenset({"ospfd", "bgpd", "zebra", "kernel", "systemd"})
VALID_SEVERITIES: frozenset[str] = frozenset({"debug", "info", "notice", "warning", "error", "critical"})
IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")


def _normalize_device(device: str) -> str:
    return device.strip().lower()


def _stable_live_log_id(device: str, timestamp: str, message: str, occurrence: int = 0) -> str:
    """Deterministic 6-digit evidence_id so repeated live log searches keep identical IDs."""
    raw = f"{device}|{timestamp}|{message}|{occurrence}".encode("utf-8")
    digest = int(hashlib.sha1(raw).hexdigest()[:8], 16)
    num = 100000 + (digest % 900000)
    return f"log:{device}:{num:06d}"


class LiveBackend(ToolBackend):
    """Read-only backend executing live telemetry commands via `docker exec` for real-time demo."""

    def __init__(
        self,
        prefix: str = LAB_PREFIX,
        repo_root: Path | None = None,
        lab: LabExecutor | None = None,
        link_events: list[LinkMonitorEvent] | None = None,
    ) -> None:
        self.repo_root = repo_root or Path(__file__).resolve().parent.parent
        self.lab = lab or LabExecutor(prefix=prefix, repo_root=self.repo_root)
        # Optional live link-monitor event buffer supplied by a demo harness
        self._link_events: list[LinkMonitorEvent] = link_events if link_events is not None else []
        self.observed_evidence_ids: set[str] = set()

    def _track(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.observed_evidence_ids.update(extract_evidence_ids(payload))
        return payload

    def _error(self, message: str, **extra: Any) -> dict[str, Any]:
        out: dict[str, Any] = {"error": message}
        out.update(extra)
        return out

    def _resolve_probe_endpoints(self, src: str, dst: str) -> tuple[str, str, str] | dict[str, Any]:
        """Validate src/dst strictly against known lab nodes or IPv4 addresses (no shell injection)."""
        src_norm = _normalize_device(src)
        dst_norm = _normalize_device(dst)

        if src_norm not in VALID_HOSTS and src_norm not in VALID_ROUTERS:
            return self._error(
                f"Invalid ping/traceroute source '{src}'. Allowed: {sorted(VALID_HOSTS | VALID_ROUTERS)}"
            )

        if dst_norm in HOST_IP_MAP:
            dst_label, dst_ip = dst_norm, HOST_IP_MAP[dst_norm]
        elif dst_norm in ROUTER_LOOPBACK_MAP:
            dst_label, dst_ip = dst_norm, ROUTER_LOOPBACK_MAP[dst_norm]
        elif IPV4_RE.match(dst_norm):
            dst_label = IP_TO_HOST_MAP.get(dst_norm, dst_norm)
            dst_ip = dst_norm
        else:
            return self._error(
                f"Invalid destination '{dst}'. Provide a host (h1..h4), router (r1..r5, isp), or IPv4 address."
            )
        return src_norm, dst_label, dst_ip

    # --- Tool 1: search_logs ---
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
                return self._error(f"Unknown severity '{severity}'. Valid: {sorted(VALID_SEVERITIES)}")

        safe_limit = max(1, min(int(limit), MAX_LOG_LIMIT))
        safe_offset = max(0, int(offset))

        target_routers = [dev_filter] if dev_filter in VALID_ROUTERS else (
            [] if dev_filter is not None else list(ROUTERS)
        )

        entries: list[dict[str, Any]] = []
        seen_keys: dict[tuple[str, str, str], int] = {}

        for r in target_routers:
            # Read-only argv exec (no shell interpolation)
            res = self.lab.exec(r, ["cat", "/var/log/frr/frr.log"], timeout=10)
            if res.returncode != 0:
                continue
            for line in res.stdout.splitlines():
                parsed = _parse_frr_log_line(r, line)
                if parsed is None:
                    continue
                key = (parsed.device, parsed.timestamp, parsed.message)
                occ = seen_keys.get(key, 0)
                seen_keys[key] = occ + 1
                entries.append(
                    {
                        "evidence_id": _stable_live_log_id(parsed.device, parsed.timestamp, parsed.message, occ),
                        "timestamp": parsed.timestamp,
                        "device": parsed.device,
                        "source": parsed.source,
                        "daemon": parsed.daemon,
                        "severity": parsed.severity,
                        "message": parsed.message,
                    }
                )

        # Include live link-monitor events (if attached by demo runner)
        for ev in self._link_events:
            if "eth0" in ev.message:
                continue
            if dev_filter is not None and ev.device != dev_filter:
                continue
            sev = "warning" if ("DOWN" in ev.message or "NO-CARRIER" in ev.message) else "notice"
            key = (ev.device, ev.timestamp, ev.message)
            occ = seen_keys.get(key, 0)
            seen_keys[key] = occ + 1
            entries.append(
                {
                    "evidence_id": _stable_live_log_id(ev.device, ev.timestamp, ev.message, occ),
                    "timestamp": ev.timestamp,
                    "device": ev.device,
                    "source": "ip_monitor",
                    "daemon": "kernel",
                    "severity": sev,
                    "message": ev.message,
                }
            )

        entries.sort(key=lambda e: (e["timestamp"], e["evidence_id"]))

        # Apply daemon / severity / query filters
        pattern: re.Pattern[str] | None = None
        if query is not None and query.strip():
            try:
                pattern = re.compile(query.strip(), flags=re.IGNORECASE)
            except re.error:
                pattern = re.compile(re.escape(query.strip()), flags=re.IGNORECASE)

        matched: list[dict[str, Any]] = []
        for rec in entries:
            if daemon_filter and rec["daemon"] != daemon_filter:
                continue
            if sev_filter and rec["severity"] != sev_filter:
                continue
            if pattern and not pattern.search(rec["message"]):
                continue
            matched.append(rec)

        page = matched[safe_offset : safe_offset + safe_limit]
        return self._track(
            {
                "mode": "live",
                "total_matched": len(matched),
                "returned": len(page),
                "offset": safe_offset,
                "limit": safe_limit,
                "entries": page,
            }
        )

    # --- Tool 2: get_topology ---
    def get_topology(self) -> dict[str, Any]:
        payload = copy.deepcopy(BASELINE_TOPOLOGY)
        topo_file = self.repo_root / "lab" / "topology.clab.yml"
        payload["topology_file_exists"] = topo_file.is_file()
        return self._track(payload)

    # --- Tool 3: get_interface_status ---
    def get_interface_status(self, device: str) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_DEVICES:
            return self._error(f"Unknown device '{device}'. Valid: {sorted(VALID_DEVICES)}")
        data = _collect_interfaces(self.lab, dev, utc_now_iso())
        return self._track(data)

    # --- Tool 4: get_ospf_neighbors ---
    def get_ospf_neighbors(self, device: str) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_OSPF_ROUTERS:
            return self._error(
                f"Device '{device}' does not run OSPF. OSPF routers: {sorted(VALID_OSPF_ROUTERS)}",
                device=dev,
            )
        data = _collect_ospf_neighbors(self.lab, dev, utc_now_iso())
        return self._track(data)

    # --- Tool 5: get_ospf_interface ---
    def get_ospf_interface(self, device: str) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_OSPF_ROUTERS:
            return self._error(
                f"Device '{device}' does not run OSPF. OSPF routers: {sorted(VALID_OSPF_ROUTERS)}",
                device=dev,
            )
        data = _collect_ospf_interface(self.lab, dev, utc_now_iso())
        return self._track(data)

    # --- Tool 6: get_bgp_summary ---
    def get_bgp_summary(self, device: str) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_BGP_ROUTERS:
            return self._error(
                f"Device '{device}' does not run BGP. BGP routers: {sorted(VALID_BGP_ROUTERS)}",
                device=dev,
            )
        data = _collect_bgp_summary(self.lab, dev, utc_now_iso())
        return self._track(data)

    # --- Tool 7: get_routes ---
    def get_routes(self, device: str, prefix: str | None = None) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_ROUTERS:
            return self._error(
                f"Device '{device}' is not a router. Routers: {sorted(VALID_ROUTERS)}",
                device=dev,
            )
        data = _collect_routes(self.lab, dev, utc_now_iso())
        if prefix is not None and prefix.strip():
            pfx = prefix.strip()
            filtered = [r for r in data["routes"] if r["prefix"] == pfx or pfx in r["prefix"]]
            data["routes"] = filtered
            data["filter_prefix"] = pfx
        return self._track(data)

    # --- Tool 8: get_acl ---
    def get_acl(self, device: str) -> dict[str, Any]:
        dev = _normalize_device(device)
        if dev not in VALID_ACL_DEVICES:
            return self._error(
                f"ACL inspection not supported on '{device}'. Valid: {sorted(VALID_ACL_DEVICES)}",
                device=dev,
            )
        data = _collect_acl(self.lab, dev, utc_now_iso())
        return self._track(data)

    # --- Tool 9: ping ---
    def ping(self, src: str, dst: str) -> dict[str, Any]:
        resolved = self._resolve_probe_endpoints(src, dst)
        if isinstance(resolved, dict):
            return resolved
        src_node, dst_label, dst_ip = resolved
        res = self.lab.exec(src_node, ["ping", "-c", "5", "-i", "0.2", "-W", "1", dst_ip], timeout=12)
        data = _parse_ping(src_node, dst_label, dst_ip, res.stdout or res.stderr)
        return self._track(data)

    # --- Tool 10: traceroute ---
    def traceroute(self, src: str, dst: str) -> dict[str, Any]:
        resolved = self._resolve_probe_endpoints(src, dst)
        if isinstance(resolved, dict):
            return resolved
        src_node, dst_label, dst_ip = resolved
        res = self.lab.exec(src_node, ["traceroute", "-n", "-w", "1", "-q", "1", "-m", "10", dst_ip], timeout=15)
        data = _parse_traceroute(src_node, dst_label, dst_ip, res.stdout or res.stderr)
        return self._track(data)


def _run_self_test() -> int:
    """Exercise all 10 read-only tools directly against the live Containerlab lab."""
    backend = LiveBackend()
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
        eids = extract_evidence_ids(out)
        if "error" in out:
            print(f"[FAIL] {name}: {out['error']}")
            failed += 1
        else:
            sample = sorted(eids)[:3]
            print(f"[PASS] {name:32s} | evidence_ids={len(eids):2d} | sample={sample}")

    # Quick sanity check on key live values
    ping_out = checks[7][1]
    if ping_out.get("loss_pct", 100.0) != 0.0:
        print(f"[WARN] Live ping h1->h4 loss_pct={ping_out.get('loss_pct')}%")
    print(f"\nLiveBackend self-test: {len(checks) - failed}/{len(checks)} passed | total unique observed IDs={len(backend.observed_evidence_ids)}")
    return 0 if failed == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Live read-only tool backend CLI.")
    parser.add_argument("--self-test", action="store_true", help="Run all 10 tools live against Containerlab.")
    parser.add_argument("--tool", type=str, help="Run a single tool by name.")
    parser.add_argument("--args", type=str, default="{}", help="JSON dict of keyword arguments for --tool.")
    args = parser.parse_args()

    if args.self_test:
        return _run_self_test()

    if args.tool:
        backend = LiveBackend()
        fn = getattr(backend, args.tool, None)
        if fn is None or args.tool.startswith("_"):
            print(f"Unknown tool: {args.tool}", file=sys.stderr)
            return 2
        kwargs = json.loads(args.args)
        print(json.dumps(fn(**kwargs), indent=2, ensure_ascii=False))
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
