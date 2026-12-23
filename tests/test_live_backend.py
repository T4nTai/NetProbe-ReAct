"""Unit tests for LiveBackend read-only tools, input validation, and evidence_id tracking."""

from __future__ import annotations

import json
from typing import Any

import pytest

from datagen.collector import TelemetryError, collect_probes, collect_raw_logs, collect_snapshots
from datagen.lab_exec import CmdResult, LinkMonitorEvent
from tools.backend_base import MAX_LOG_LIMIT, extract_evidence_ids
from tools.live_backend import LiveBackend
from tools.network_tools import ToolSession


class FakeLabExecutor:
    """In-memory mock of LabExecutor for testing LiveBackend offline."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def exec(self, node: str, cmd: list[str] | str, timeout: int = 20, check: bool = False) -> CmdResult:
        self.calls.append((node, cmd))
        if cmd == ["ip", "-s", "-j", "link"]:
            payload = [
                {"ifname": "eth0", "operstate": "UP", "flags": ["UP"], "mtu": 1500},
                {
                    "ifname": "eth2",
                    "operstate": "DOWN",
                    "flags": ["BROADCAST", "MULTICAST"],
                    "mtu": 1500,
                    "master": "br0",
                    "stats64": {
                        "rx": {"packets": 10, "errors": 3},
                        "tx": {"packets": 12, "dropped": 2},
                    },
                },
            ]
            return CmdResult(0, json.dumps(payload), "")

        if cmd == ["iptables", "-L", "-n", "-v", "--line-numbers"]:
            out = (
                "Chain INPUT (policy ACCEPT 0 packets, 0 bytes)\n"
                "num   pkts bytes target     prot opt in     out     source               destination\n"
                "Chain FORWARD (policy ACCEPT 0 packets, 0 bytes)\n"
                "num   pkts bytes target     prot opt in     out     source               destination\n"
                "1       12  1008 DROP       0    --  *      *       10.1.2.0/24          10.1.4.0/24\n"
                "Chain OUTPUT (policy ACCEPT 0 packets, 0 bytes)\n"
            )
            return CmdResult(0, out, "")

        if cmd == ["cat", "/var/log/frr/frr.log"]:
            if node == "r1":
                lines = [
                    "2026/11/25 10:15:12.402 notifications: OSPF: AdjChg: Nbr 10.255.0.2 on eth1: Full -> Deleted",
                    "2026/11/25 10:15:14.100 informational: BGP: %ADJCHANGE: neighbor 172.16.0.2 Up",
                ]
                return CmdResult(0, "\n".join(lines) + "\n", "")
            return CmdResult(0, "", "")

        if isinstance(cmd, list) and cmd[0] == "ping":
            out = (
                "PING 10.1.4.10 (10.1.4.10): 56 data bytes\n"
                "5 packets transmitted, 5 packets received, 0% packet loss\n"
                "round-trip min/avg/max = 0.04/0.05/0.07 ms\n"
            )
            return CmdResult(0, out, "")

        if isinstance(cmd, list) and cmd[0] == "traceroute":
            out = (
                "traceroute to 10.1.4.10 (10.1.4.10), 10 hops max\n"
                " 1  10.1.2.1  0.050 ms\n"
                " 2  10.0.123.1  0.040 ms\n"
                " 3  10.0.14.2  0.038 ms\n"
                " 4  10.1.4.10  0.045 ms\n"
            )
            return CmdResult(0, out, "")

        return CmdResult(0, "", "")

    def vtysh(self, node: str, commands: list[str] | str, timeout: int = 15, check: bool = False) -> CmdResult:
        self.calls.append((node, ("vtysh", commands)))
        cmd = commands if isinstance(commands, str) else commands[0]
        if cmd == "show ip ospf neighbor json":
            return CmdResult(
                0,
                json.dumps(
                    {
                        "neighbors": {
                            "10.255.0.2": [
                                {
                                    "nbrPriority": 10,
                                    "nbrState": "Full/DROther",
                                    "deadTime": "36.100s",
                                    "routerDeadIntervalTimerDueMsec": 36100,
                                    "ifaceAddress": "10.0.123.2",
                                    "ifaceName": "eth1:10.0.123.1",
                                }
                            ]
                        }
                    }
                ),
                "",
            )
        if cmd == "show ip ospf interface json":
            return CmdResult(
                0,
                json.dumps(
                    {
                        "interfaces": {
                            "eth2": {
                                "ifUp": True,
                                "area": "0.0.0.0",
                                "cost": 200,
                                "mtuBytes": 1500,
                                "timerMsecs": 10000,
                                "timerDeadSecs": 40,
                            }
                        }
                    }
                ),
                "",
            )
        if cmd == "show bgp summary json":
            return CmdResult(
                0,
                json.dumps({
                    "ipv4Unicast": {
                        "as": 65001,
                        "routerId": "10.255.0.1",
                        "peers": {
                            "172.16.0.2": {
                                "remoteAs": 65100,
                                "state": "Established",
                                "pfxRcd": 2,
                                "msgRcvd": 99,
                                "msgSent": 101,
                                "peerUptime": "10:11:12",
                            }
                        },
                    }
                }),
                "",
            )
        if cmd == "show ip route json":
            return CmdResult(
                0,
                json.dumps(
                    {
                        "203.0.113.0/24": [{"protocol": "ospf", "selected": True, "installed": True, "metric": 20, "nexthops": [{"ip": "10.0.123.1", "interfaceName": "eth1", "active": True}]}],
                        "172.20.20.0/24": [{"protocol": "connected", "selected": True, "nexthops": [{"interfaceName": "eth0"}]}],
                    }
                ),
                "",
            )
        return CmdResult(0, "{}", "")


def test_all_10_tools_and_evidence_ids() -> None:
    fake = FakeLabExecutor()
    ev = [LinkMonitorEvent(device="sw1", timestamp="2026-11-25T10:15:10.000Z", message="4: eth2: state DOWN")]
    backend = LiveBackend(lab=fake, link_events=ev)

    assert backend.get_topology()["evidence_id"] == "topo:lab"

    ifaces = backend.get_interface_status("sw1")
    assert [i["ifname"] for i in ifaces["interfaces"]] == ["eth2"]
    assert ifaces["interfaces"][0]["evidence_id"] == "iface:sw1:eth2"
    assert ifaces["interfaces"][0]["rx_errors"] == 3
    assert ifaces["interfaces"][0]["tx_dropped"] == 2
    assert {"rx_packets", "tx_packets"}.isdisjoint(ifaces["interfaces"][0])

    nbrs = backend.get_ospf_neighbors("r1")
    assert nbrs["neighbors"][0]["evidence_id"] == "ospf_nbr:r1:10.255.0.2"

    ospf_if = backend.get_ospf_interface("r1")
    assert ospf_if["interfaces"][0]["evidence_id"] == "ospf_if:r1:eth2"
    assert ospf_if["interfaces"][0]["cost"] == 200

    bgp = backend.get_bgp_summary("r1")
    assert bgp["peers"][0]["evidence_id"] == "bgp:r1:172.16.0.2"
    assert bgp["peers"][0]["pfx_rcd"] == 2
    assert {"msg_rcvd", "msg_sent", "peer_uptime"}.isdisjoint(bgp["peers"][0])

    routes = backend.get_routes("r2", prefix="203.0.113.0/24")
    assert len(routes["routes"]) == 1
    assert routes["routes"][0]["evidence_id"] == "route:r2:203.0.113.0/24"

    acl = backend.get_acl("r1")
    assert acl["chains"]["FORWARD"]["rules"][0]["evidence_id"] == "acl:r1:FORWARD:1"
    assert acl["chains"]["FORWARD"]["rules"][0]["pkts"] == 12

    p = backend.ping("h1", "h2")
    assert p["evidence_id"] == "probe:ping:h1:h2"
    assert p["loss_pct"] == 0.0

    tr = backend.traceroute("h1", "10.1.4.10")
    assert tr["evidence_id"] == "probe:trace:h1:h2"
    assert tr["reached"] is True

    # Stable log IDs across repeated calls & filtering
    logs1 = backend.search_logs(device="r1", daemon="ospfd", query="AdjChg", limit=999)
    logs2 = backend.search_logs(device="r1", daemon="ospfd", query="AdjChg", limit=10)
    assert logs1["limit"] == MAX_LOG_LIMIT
    assert logs1["returned"] == 1
    assert logs1["entries"][0]["evidence_id"] == logs2["entries"][0]["evidence_id"]

    sw_logs = backend.search_logs(device="sw1")
    assert sw_logs["returned"] == 1
    assert sw_logs["entries"][0]["source"] == "ip_monitor"

    # Observed evidence IDs accumulated across all calls
    assert {"topo:lab", "iface:sw1:eth2", "acl:r1:FORWARD:1", "probe:ping:h1:h2"}.issubset(
        backend.observed_evidence_ids
    )
    assert len(extract_evidence_ids(acl)) >= 4


def test_read_only_validation_rejects_bad_inputs() -> None:
    backend = LiveBackend(lab=FakeLabExecutor())
    assert "error" in backend.get_interface_status("r1; rm -rf /")
    assert "error" in backend.get_ospf_neighbors("isp")
    assert "error" in backend.get_bgp_summary("r2")
    assert "error" in backend.get_routes("sw1")
    assert "error" in backend.get_acl("h1")
    assert "error" in backend.ping("h1", "10.1.4.10; id")
    assert "error" in backend.search_logs(device="unknown_box")
    assert "error" in backend.search_logs(daemon="sshd")


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        (name, {"device": "r1"})
        for name in (
            "get_interface_status", "get_ospf_neighbors", "get_ospf_interface",
            "get_bgp_summary", "get_routes", "get_acl", "search_logs",
        )
    ] + [(name, {"src": "h1", "dst": "h2"}) for name in ("ping", "traceroute")],
)
def test_telemetry_failure_returns_error_without_evidence(
    tool: str, arguments: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = FakeLabExecutor()

    def failure(*args: Any, **kwargs: Any) -> CmdResult:
        return CmdResult(125, "{}", "container unavailable")

    monkeypatch.setattr(lab, "exec", failure)
    monkeypatch.setattr(lab, "vtysh", failure)
    session = ToolSession(LiveBackend(lab=lab))

    result = session.call(tool, **arguments)
    assert "container unavailable" in result["error"]
    assert "exited with 125" in result["error"]
    assert not session.call_log[0].ok
    assert not session.observed_evidence_ids
    assert not session.backend.observed_evidence_ids


def test_successful_empty_snapshot_and_complete_packet_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = FakeLabExecutor()
    monkeypatch.setattr(lab, "vtysh", lambda *args, **kwargs: CmdResult(0, "{}", ""))
    monkeypatch.setattr(
        lab, "exec",
        lambda *args, **kwargs: CmdResult(1, "5 packets transmitted, 0 received, 100% packet loss", ""),
    )
    session = ToolSession(LiveBackend(lab=lab))
    assert session.call("get_bgp_summary", device="r1")["peer_count"] == 0
    assert session.call("ping", src="h1", dst="h2")["loss_pct"] == 100
    assert all(record.ok for record in session.call_log)


@pytest.mark.parametrize(
    ("collector", "response", "message"),
    [
        (collect_snapshots, CmdResult(0, "not JSON", ""), "invalid JSON"),
        (collect_probes, CmdResult(1, "", "cannot start ping"), "no packet statistics"),
        (collect_raw_logs, CmdResult(1, "", "log unavailable"), "log unavailable"),
    ],
)
def test_dataset_collectors_reject_unavailable_telemetry(
    collector: Any, response: CmdResult, message: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab = FakeLabExecutor()
    monkeypatch.setattr(lab, "exec", lambda *args, **kwargs: response)
    args = (lab, []) if collector is collect_raw_logs else (lab,)
    with pytest.raises(TelemetryError, match=message):
        collector(*args)
