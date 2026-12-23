"""Optional, local-only smoke fault controls for a dedicated Ubuntu lab."""

import threading

from datagen.collector import _collect_ospf_interface
from datagen.injectors.faults import make_injector
from datagen.lab_exec import LabExecutor
from datagen.scenarios import get_smoke_scenarios

CASES = {s.fault_type: s for s in get_smoke_scenarios() if s.fault_type != "no_fault"}


class Control:
    def __init__(self, lab=None):
        self.lab = lab or LabExecutor()
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.job = None
        self.state = {"phase": "idle"}

    def status(self):
        with self.lock:
            return dict(self.state)

    def request(self, action):
        with self.lock:
            if action == "restore":
                if self.state["phase"] == "active":
                    self.state["phase"] = "restoring"
                self.stop.set()
                return
            if action not in CASES or self.state["phase"] not in ("idle", "done", "rejected"):
                raise ValueError("Unavailable scenario")
            self.state = {"phase": "checking", "fault": action}
            self.stop.clear()
            self.job = threading.Thread(target=self._run, args=(CASES[action],), daemon=False)
            self.job.start()

    def _phase(self, phase):
        with self.lock:
            self.state = {"phase": phase, "fault": self.state["fault"]}

    def _run(self, spec):
        lab = self.lab
        injector = make_injector(spec)
        try:
            if not lab.check_healthy()[0]:
                self._phase("rejected")
                return
            # Refuse to overwrite non-default state on the injection target.
            dev = spec.root_cause_node
            if spec.fault_type in ("acl_block_traffic", "bgp_tcp_blocked"):
                rules = lab.exec(dev, ["iptables", "-S"], check=True).stdout.splitlines()
                if set(rules) != {"-P INPUT ACCEPT", "-P OUTPUT ACCEPT", "-P FORWARD ACCEPT"}:
                    self._phase("rejected")
                    return
            elif spec.root_cause_interface:
                link = lab.exec(dev, ["ip", "link", "show", spec.root_cause_interface], check=True)
                if "mtu 1500 " not in link.stdout or "state UP" not in link.stdout:
                    self._phase("rejected")
                    return
            if spec.fault_type.startswith("ospf_"):
                # FRR may omit default timers from show running-config.
                if not self._baseline_ospf(spec):
                    self._phase("rejected")
                    return
        except Exception:
            self._phase("rejected")
            return
        if self.stop.is_set():
            self._phase("done")
            return
        failed = False
        try:
            injector.inject(lab)
            # The dashboard owns the fault across tabs and reconnects. A manual
            # restore or a graceful server shutdown releases this worker.
            with self.lock:
                if not self.stop.is_set():
                    self.state["phase"] = "active"
            self.stop.wait()
        except Exception:
            failed = True
        finally:
            self._phase("restoring")
            try:
                # Never flush unrelated ACLs from a web request.
                if spec.fault_type == "acl_block_traffic":
                    params = spec.params
                    lab.exec(
                        dev,
                        [
                            "iptables",
                            "-D",
                            "FORWARD",
                            "-s",
                            params["src_cidr"],
                            "-d",
                            params["dst_cidr"],
                            "-j",
                            "DROP",
                        ],
                        check=True,
                    )
                elif spec.fault_type == "bgp_tcp_blocked":
                    for flag in ("--dport", "--sport"):
                        rule = ["INPUT", "-p", "tcp", flag, "179", "-j", "DROP"]
                        if lab.exec(dev, ["iptables", "-C", *rule]).returncode == 0:
                            lab.exec(dev, ["iptables", "-D", *rule], check=True)
                    if any(
                        line.startswith("-A ")
                        for line in lab.exec(
                            dev, ["iptables", "-S"], check=True
                        ).stdout.splitlines()
                    ):
                        raise RuntimeError("Unexpected ACL after recovery")
                else:
                    injector.revert(lab)
                if not lab.wait_healthy(timeout=75):
                    raise RuntimeError("Lab did not recover")
                if spec.fault_type.startswith("ospf_") and not self._baseline_ospf(spec):
                    raise RuntimeError("OSPF settings did not recover")
                self._phase("rejected" if failed else "done")
            except Exception:
                self._phase("failed")

    def _baseline_ospf(self, spec):
        data = _collect_ospf_interface(self.lab, spec.root_cause_node, "")
        return any(
            row["ifname"] == spec.root_cause_interface
            and row["if_up"]
            and row["mtu_bytes"] == 1500
            and row["cost"] == 10
            and row["hello_interval_ms"] == 10000
            and row["dead_interval_ms"] == 40000
            for row in data["interfaces"]
        )
