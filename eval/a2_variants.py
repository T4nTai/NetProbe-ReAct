"""Paired, in-memory perturbations of public dev v4 telemetry, with no label access."""

from __future__ import annotations

import re
from pathlib import Path

from agent.a2_prompt import system_prompt
from agent.a2_react import A2
from baselines.base import DiagnosisSystem
from eval.a2_study import OUT, dev_cases, execute, options
from eval.run_benchmark import run_incident
from tools.replay_backend import ReplayBackend
from tools.telemetry_validation import validate_public

ROOT = OUT / "variants"
OSPF = ("r1", "r2", "r3", "r4", "r5")
BGP = ("r1", "isp")
PHYSICAL = {"move_bgp": 8, "asn": 3, "mtu": 4, "cost": 4, "timers": 4}
LOGS = ("reverse", "extra_noise")


def ports(b, node):
    return [
        p
        for p in b.get_ospf_interface(node)["interfaces"]
        if p["ifname"].startswith("eth") and p["if_up"] and not p["passive"]
    ]


def signal(b):
    """Select a supported transformation from public measurements alone."""
    found = []
    for node in OSPF:
        for p in ports(b, node):
            for key, normal, kind in (
                ("mtu_bytes", 1500, "mtu"),
                ("cost", 10, "cost"),
                ("hello_interval_ms", 10000, "timers"),
            ):
                if p[key] != normal:
                    found.append((kind, node, p["ifname"]))
    for node in BGP:
        peer = b.get_bgp_summary(node)["peers"][0]
        if peer["remote_as"] != {"r1": 65100, "isp": 65001}[node]:
            found.append(("asn", node, None))
        if "admin" in peer["state"].lower():
            found.append(("shutdown", node, None))
        if any(
            r["prot"] == "tcp"
            and r["target"] in ("DROP", "REJECT")
            and re.search(r"\b[sd]pt:179\b", r["extra"])
            for c in b.get_acl(node)["chains"].values()
            for r in c["rules"]
        ):
            found.append(("tcp", node, None))
    if len(found) > 1:
        raise ValueError("Ambiguous source measurement")
    return found[0] if found else None


def patched(b, variant):
    """Construct validated overlays. All reads here return deep copies."""
    if variant in (*LOGS, "control"):
        return {}
    kind, node, iface = signal(b)
    patches = {}
    if variant == "move_bgp":
        if node != "isp" or kind not in ("tcp", "asn", "shutdown"):
            raise ValueError("Expected an isolated ISP fault")
        bgp = {d: b.get_bgp_summary(d) for d in BGP}
        left, right = [bgp[d]["peers"][0] for d in BGP]
        if any(p["pfx_rcd"] or p["pfx_snt"] or p["state"] == "Established" for p in (left, right)):
            raise ValueError("Unexpected active BGP session")
        left["state"], right["state"] = right["state"], left["state"]
        if kind == "asn":
            left["remote_as"], right["remote_as"] = right["remote_as"], 65001
        for d in BGP:
            patches[f"snapshots/bgp_summary/{d}.json"] = bgp[d]
        if kind == "tcp":
            a, both = b.get_acl("r1"), b.get_acl("isp")
            for chain, source in both["chains"].items():
                dest = a["chains"][chain]
                if dest["rules"]:
                    raise ValueError("Destination already filtered")
                dest["rules"], source["rules"] = source["rules"], []
                for rule in dest["rules"]:
                    if rule["source"] != "0.0.0.0/0" or rule["destination"] != "0.0.0.0/0":
                        raise ValueError("Only address-independent filters can move")
                    rule["evidence_id"] = f"acl:r1:{chain}:{rule['num']}"
            patches["snapshots/acl/r1.json"] = a
            patches["snapshots/acl/isp.json"] = both
    elif kind != variant:
        raise ValueError("Incompatible variant")
    elif variant == "asn":
        data = b.get_bgp_summary(node)
        peer = data["peers"][0]
        peer["remote_as"] += 7
        patches[f"snapshots/bgp_summary/{node}.json"] = data
    else:
        ospf = b.get_ospf_interface(node)
        p = next(p for p in ospf["interfaces"] if p["ifname"] == iface)
        if variant == "mtu":
            links = b.get_interface_status(node)
            link = next(i for i in links["interfaces"] if i["ifname"] == iface)
            if link["mtu"] != p["mtu_bytes"] or not 1300 <= link["mtu"] < 1500:
                raise ValueError("Inconsistent original MTU")
            p["mtu_bytes"] = link["mtu"] = link["mtu"] - 17
            patches[f"snapshots/interfaces/{node}.json"] = links
        elif variant == "cost":
            # Raising a cost above every installed OSPF path retains the existing detour.
            if any(
                e["protocol"] == "ospf" and e["metric"] >= p["cost"]
                for d in OSPF
                for r in b.get_routes(d)["routes"]
                for e in r["entries"]
            ):
                raise ValueError("Path metrics need lab recomputation")
            p["cost"] += 37
        elif variant == "timers":
            # Extend both timers, preserving the 1:4 ratio and the mismatch.
            p["hello_interval_ms"] += 1000
            p["dead_interval_ms"] += 4000
            if (
                p["hello_interval_ms"] == 10000
                or p["dead_interval_ms"] != 4 * p["hello_interval_ms"]
            ):
                raise ValueError("Inconsistent timers")
        else:
            raise ValueError("Unknown overlay")
        patches[f"snapshots/ospf_interface/{node}.json"] = ospf
    return {k: validate_public(k, v) for k, v in patches.items()}


class VariantReplay(ReplayBackend):
    def __init__(self, case, variant):
        super().__init__(case, "N1")
        self.variant = variant
        self._json_cache.update(patched(ReplayBackend(case, "N1"), variant))

    def _load_logs(self):
        if self.variant not in LOGS:
            return []
        if self._logs is None:
            original = super()._load_logs()
            if self.variant == "reverse":
                self._logs = list(reversed(original))
            else:
                # N1 is an exact subset of N2. Add only genuine additional background
                # records from this incident, spread throughout the same time window.
                by_id = {r["evidence_id"]: r for r in original}
                extended = ReplayBackend(self.incident_dir, "N2")._load_logs()
                if [r for r in extended if r["evidence_id"] in by_id] != original:
                    raise ValueError("N2 changed the original N1 records")
                extra = [r for r in extended if r["evidence_id"] not in by_id][::9]
                if len(extra) != 500:
                    raise ValueError("Incorrect added noise count")
                self._logs = sorted(
                    original + extra, key=lambda r: (r["timestamp"], r["evidence_id"])
                )
        return self._logs


def variant_plan(cases):
    groups = {"control": [], **{k: [] for k in PHYSICAL}, **{k: cases for k in LOGS}}
    for case in cases:
        info = signal(ReplayBackend(case))
        if not info:
            continue
        kind, node, iface = info
        groups["control"].append(case)
        changes = ["move_bgp"] if node == "isp" else []
        if kind in PHYSICAL:
            changes.append(kind)
        for change in changes:
            overlay = VariantReplay(case, change)
            expected = (kind, "r1" if change == "move_bgp" else node, iface)
            if signal(overlay) != expected:
                raise ValueError("Unexpected fault after overlay")
            groups[change].append(case)
    if {k: len(groups[k]) for k in PHYSICAL} != PHYSICAL or len(groups["control"]) != 20:
        raise ValueError("Unexpected v4 cohort sizes")
    return {(arm, "N1", 1): members for arm, members in groups.items()}


def diagnose_variant(client, key, case):
    class PairedSystem(DiagnosisSystem):
        name = "A2"

        def diagnose(self, ctx):
            # The original runner creates exactly one session. Swap the backend before
            # the first check, retaining that session for budgeting, logging and scoring.
            ctx.session.backend = VariantReplay(case, key[0])
            agent = A2(client)
            agent.max_prompt_tokens = 60000
            return agent.diagnose(ctx)

    return run_incident(PairedSystem(), case, "N1", 1)


if __name__ == "__main__":
    plan = variant_plan(dev_cases())
    execute(
        ROOT,
        plan,
        {a: system_prompt() for a, _, _ in plan},
        options(),
        diagnose_variant,
        [Path("eval/a2_variants.py")],
    )
