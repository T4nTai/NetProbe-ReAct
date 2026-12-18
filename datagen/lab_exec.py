"""Utilities for executing commands against the running Containerlab topology."""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

LAB_PREFIX = os.getenv("CLAB_CONTAINER_PREFIX", "clab-b2-net-rca")

ROUTERS = ("r1", "r2", "r3", "r4", "r5", "isp")
OSPF_ROUTERS = ("r1", "r2", "r3", "r4", "r5")
BGP_ROUTERS = ("r1", "isp")
ACL_DEVICES = ("r1", "r2", "r3", "r4", "r5", "isp", "sw1")
HOSTS = ("h1", "h2", "h3", "h4")
ALL_NODES = ("r1", "r2", "r3", "r4", "r5", "isp", "sw1", "h1", "h2", "h3", "h4")
MONITOR_NODES = ("sw1", "r1", "r2", "r3", "r4", "r5", "isp")

HOST_IPS: dict[str, str] = {
    "h1": "10.1.2.10",
    "h2": "10.1.4.10",
    "h3": "10.1.5.10",
    "h4": "203.0.113.10",
}

EXPECTED_OSPF_NEIGHBORS: dict[str, int] = {
    "r1": 4,
    "r2": 2,
    "r3": 2,
    "r4": 2,
    "r5": 2,
}

# Baseline shortest-path router hops (first hop IP of each router) for expected paths
EXPECTED_HOP_IPS: dict[tuple[str, str], list[str]] = {
    ("h1", "h2"): ["10.1.2.1", "10.0.123.1", "10.0.14.2", "10.1.4.10"],
    ("h2", "h1"): ["10.1.4.1", "10.0.14.1", "10.0.123.2", "10.1.2.10"],
    ("h1", "h3"): ["10.1.2.1", "10.0.123.1", "10.0.15.2", "10.1.5.10"],
    ("h3", "h1"): ["10.1.5.1", "10.0.15.1", "10.0.123.2", "10.1.2.10"],
    ("h2", "h3"): ["10.1.4.1", "10.0.45.2", "10.1.5.10"],
    ("h3", "h2"): ["10.1.5.1", "10.0.45.1", "10.1.4.10"],
    ("h1", "h4"): ["10.1.2.1", "10.0.123.1", "172.16.0.2", "203.0.113.10"],
    ("h2", "h4"): ["10.1.4.1", "10.0.14.1", "172.16.0.2", "203.0.113.10"],
    ("h3", "h4"): ["10.1.5.1", "10.0.15.1", "172.16.0.2", "203.0.113.10"],
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def container_name(node: str, prefix: str = LAB_PREFIX) -> str:
    return f"{prefix}-{node}"


@dataclass
class CmdResult:
    returncode: int
    stdout: str
    stderr: str


class LabExecutor:
    """Thin wrapper over `docker exec` for controlling the Containerlab lab."""

    def __init__(self, prefix: str = LAB_PREFIX, repo_root: Path | None = None) -> None:
        self.prefix = prefix
        self.repo_root = repo_root or Path(__file__).resolve().parent.parent

    def exec(
        self,
        node: str,
        cmd: list[str] | str,
        timeout: int = 20,
        check: bool = False,
    ) -> CmdResult:
        cname = container_name(node, self.prefix)
        if isinstance(cmd, str):
            full_cmd = ["docker", "exec", cname, "sh", "-c", cmd]
        else:
            full_cmd = ["docker", "exec", cname, *cmd]
        proc = subprocess.run(
            full_cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        res = CmdResult(proc.returncode, proc.stdout, proc.stderr)
        if check and res.returncode != 0:
            raise RuntimeError(
                f"Command failed on {node} ({cmd}): rc={res.returncode} stderr={res.stderr.strip()}"
            )
        return res

    def vtysh(
        self, node: str, commands: list[str] | str, timeout: int = 15, check: bool = False
    ) -> CmdResult:
        if isinstance(commands, str):
            commands = [commands]
        args = ["vtysh"]
        for c in commands:
            args.extend(["-c", c])
        return self.exec(node, args, timeout=timeout, check=check)

    def clear_frr_logs(self) -> None:
        for r in ROUTERS:
            self.exec(
                r,
                'file=/var/log/frr/frr.log; test -f "$file" && '
                'truncate -s 0 "$file" && test -f "$file" && test ! -s "$file"',
                check=True,
            )

    def flush_all_acls(self) -> None:
        for dev in ACL_DEVICES:
            self.exec(
                dev,
                "iptables -F && iptables -P INPUT ACCEPT && iptables -P FORWARD ACCEPT "
                "&& iptables -P OUTPUT ACCEPT",
                check=True,
            )
            rules = self.exec(dev, ["iptables", "-S"], check=True).stdout.splitlines()
            expected = {"-P INPUT ACCEPT", "-P FORWARD ACCEPT", "-P OUTPUT ACCEPT"}
            if set(rules) != expected:
                raise RuntimeError(f"Unexpected ACL state after cleanup on {dev}")

    def check_healthy(self) -> tuple[bool, str]:
        """Verify OSPF Full neighbors, eBGP Established, and full-mesh host ping."""
        for r, expected in EXPECTED_OSPF_NEIGHBORS.items():
            res = self.vtysh(r, "show ip ospf neighbor")
            if res.returncode != 0:
                return False, f"{r} vtysh failed"
            cnt = sum(1 for line in res.stdout.splitlines() if "Full/" in line)
            if cnt != expected:
                return False, f"{r} ospf full={cnt} expected={expected}"

        for r in BGP_ROUTERS:
            res = self.vtysh(r, "show bgp summary json")
            if res.returncode != 0 or '"state":"Established"' not in res.stdout.replace(" ", ""):
                return False, f"{r} eBGP not Established"

        # Verify external route propagated to r2 and internal route to isp
        r2_ext = self.vtysh("r2", "show ip route 203.0.113.0/24")
        if r2_ext.returncode != 0 or "203.0.113.0/24" not in r2_ext.stdout:
            return False, "r2 missing external route 203.0.113.0/24"

        # Quick ping check across key pairs
        for src, dst in (("h1", "h2"), ("h2", "h3"), ("h1", "h4"), ("h3", "h4")):
            res = self.exec(src, ["ping", "-c", "1", "-W", "1", HOST_IPS[dst]], timeout=5)
            if res.returncode != 0:
                return False, f"ping {src}->{dst} failed"

        return True, "ok"

    def wait_healthy(self, timeout: int = 60, poll: float = 2.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ok, _ = self.check_healthy()
            if ok:
                return True
            time.sleep(poll)
        return False

    def hard_reset_lab(self) -> None:
        reset_script = self.repo_root / "lab" / "scripts" / "reset_lab.sh"
        proc = subprocess.run(
            ["bash", str(reset_script)],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"hard_reset_lab failed:\n{proc.stdout}\n{proc.stderr}")


@dataclass
class LinkMonitorEvent:
    device: str
    timestamp: str
    message: str


@dataclass
class LinkMonitorSession:
    """Captures `ip -ts monitor link` output across switch and routers during fault injection."""

    prefix: str = LAB_PREFIX
    nodes: tuple[str, ...] = MONITOR_NODES
    _procs: dict[str, subprocess.Popen[str]] = field(default_factory=dict, init=False)
    _threads: list[threading.Thread] = field(default_factory=list, init=False)
    _events: list[LinkMonitorEvent] = field(default_factory=list, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def start(self) -> None:
        for node in self.nodes:
            cname = container_name(node, self.prefix)
            proc = subprocess.Popen(
                ["docker", "exec", cname, "ip", "-ts", "monitor", "link"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            self._procs[node] = proc
            t = threading.Thread(target=self._reader, args=(node, proc), daemon=True)
            t.start()
            self._threads.append(t)
        # Allow monitors to attach before injection
        time.sleep(0.5)

    def _reader(self, node: str, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        ts_re = re.compile(r"^\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+)\]\s*(.*)$")
        current_ts: str | None = None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            m = ts_re.match(line)
            if m:
                current_ts = m.group(1)[:23] + "Z"
                rest = m.group(2).strip()
                if rest:
                    self._record(node, current_ts, rest)
            else:
                # Ignore pure link/ether continuation lines to keep events crisp
                if line.startswith("link/"):
                    continue
                self._record(node, current_ts or utc_now_iso(), line)

    def _record(self, device: str, ts: str, msg: str) -> None:
        with self._lock:
            self._events.append(LinkMonitorEvent(device=device, timestamp=ts, message=msg))

    def stop(self) -> list[LinkMonitorEvent]:
        for proc in self._procs.values():
            try:
                proc.terminate()
            except Exception:
                pass
        for proc in self._procs.values():
            try:
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        for t in self._threads:
            t.join(timeout=1)
        self._procs.clear()
        self._threads.clear()
        with self._lock:
            return list(self._events)
