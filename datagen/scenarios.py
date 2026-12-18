"""Disjoint dev (36) and test (81) scenarios across all nine fault types."""

from __future__ import annotations

from datagen.injectors.base import ScenarioSpec


def get_smoke_scenarios() -> list[ScenarioSpec]:
    """One representative scenario per fault type for end-to-end validation."""
    return [
        ScenarioSpec(
            scenario_key="smoke_link_down_local_r4_eth3",
            fault_type="link_down_local",
            root_cause_node="r4",
            root_cause_interface="eth3",
            location_type="local",
            observability="logged",
            difficulty="easy",
            region="triangle_r1_r4_r5",
            params={"peer_node": "h2", "peer_iface": "eth1"},
        ),
        ScenarioSpec(
            scenario_key="smoke_link_down_remote_sw1_eth2",
            fault_type="link_down_remote",
            root_cause_node="sw1",
            root_cause_interface="eth2",
            location_type="remote",
            observability="logged",
            difficulty="hard",
            region="sw1_segment",
            params={},
        ),
        ScenarioSpec(
            scenario_key="smoke_ospf_cost_r1_eth2",
            fault_type="ospf_cost_misconfig",
            root_cause_node="r1",
            root_cause_interface="eth2",
            location_type="local",
            observability="silent",
            difficulty="medium",
            region="triangle_r1_r4_r5",
            params={"bad_cost": 200, "probe_src": "h1", "probe_dst": "h2"},
        ),
        ScenarioSpec(
            scenario_key="smoke_ospf_mtu_r4_eth1",
            fault_type="ospf_mtu_mismatch",
            root_cause_node="r4",
            root_cause_interface="eth1",
            location_type="local",
            observability="logged",
            difficulty="medium",
            region="triangle_r1_r4_r5",
            params={"bad_mtu": 1400},
        ),
        ScenarioSpec(
            scenario_key="smoke_ospf_timer_r5_eth2",
            fault_type="ospf_timer_mismatch",
            root_cause_node="r5",
            root_cause_interface="eth2",
            location_type="local",
            observability="logged",
            difficulty="medium",
            region="triangle_r1_r4_r5",
            params={"bad_hello": 5, "bad_dead": 20},
        ),
        ScenarioSpec(
            scenario_key="smoke_bgp_misconfig_r1_wrong_as",
            fault_type="bgp_neighbor_misconfig",
            root_cause_node="r1",
            root_cause_interface="eth4",
            location_type="local",
            observability="logged",
            difficulty="easy",
            region="ebgp_r1_isp",
            params={"mode": "wrong_as", "bad_as": 65200},
        ),
        ScenarioSpec(
            scenario_key="smoke_bgp_tcp_blocked_isp",
            fault_type="bgp_tcp_blocked",
            root_cause_node="isp",
            root_cause_interface="eth1",
            location_type="local",
            observability="logged",
            difficulty="hard",
            region="ebgp_r1_isp",
            params={"chain": "INPUT", "target": "DROP"},
        ),
        ScenarioSpec(
            scenario_key="smoke_acl_block_r1_h1_to_h2",
            fault_type="acl_block_traffic",
            root_cause_node="r1",
            root_cause_interface=None,
            location_type="local",
            observability="silent",
            difficulty="hard",
            region="triangle_r1_r4_r5",
            params={
                "src_cidr": "10.1.2.0/24",
                "dst_cidr": "10.1.4.0/24",
                "proto": "all",
                "probe_src": "h1",
                "probe_dst": "h2",
            },
        ),
        ScenarioSpec(
            scenario_key="smoke_no_fault",
            fault_type="no_fault",
            root_cause_node="none",
            root_cause_interface=None,
            location_type="none",
            observability="none",
            difficulty="medium",
            region="none",
        ),
    ]


def build_disjoint_dev_test_catalog() -> tuple[list[ScenarioSpec], list[ScenarioSpec]]:
    """Build 36 dev (30.8%) and 81 test (69.2%) scenarios with ZERO config overlap between splits.

    Disjointness guarantees per fault type:
    - link_down_local:       disjoint (device, interface) pairs
    - link_down_remote:      dev uses sw1:{eth1, eth3}; test uses sw1:{eth2}
    - ospf_cost_misconfig:   disjoint (device, interface) pairs
    - ospf_mtu_mismatch:     disjoint (device, interface) pairs
    - ospf_timer_mismatch:   disjoint (device, interface) pairs
    - bgp_neighbor_misconfig: dev uses isp; test uses r1
    - bgp_tcp_blocked:       dev uses isp; test uses r1
    - acl_block_traffic:     dev uses {r2, r5}; test uses {r1, r4, isp}
    - no_fault:              independent healthy captures, same alert rule as other cases
    """
    dev: list[ScenarioSpec] = []
    test: list[ScenarioSpec] = []

    # 1. link_down_local — 4 dev / 9 test on 13 completely distinct router interfaces
    local_dev = [
        ("r2", "eth2", "h1", "eth1", "easy", "sw1_segment"),
        ("r5", "eth3", "h3", "eth1", "easy", "triangle_r1_r4_r5"),
        ("r1", "eth3", "r5", "eth1", "medium", "triangle_r1_r4_r5"),
        ("isp", "eth1", "r1", "eth4", "medium", "ebgp_r1_isp"),
    ]
    local_test = [
        ("r4", "eth3", "h2", "eth1", "easy", "triangle_r1_r4_r5"),
        ("isp", "eth2", "h4", "eth1", "easy", "ebgp_r1_isp"),
        ("r1", "eth2", "r4", "eth1", "medium", "triangle_r1_r4_r5"),
        ("r4", "eth1", "r1", "eth2", "medium", "triangle_r1_r4_r5"),
        ("r5", "eth1", "r1", "eth3", "medium", "triangle_r1_r4_r5"),
        ("r4", "eth2", "r5", "eth2", "medium", "triangle_r1_r4_r5"),
        ("r5", "eth2", "r4", "eth2", "medium", "triangle_r1_r4_r5"),
        ("r1", "eth4", "isp", "eth1", "medium", "ebgp_r1_isp"),
        ("r2", "eth1", "sw1", "eth2", "hard", "sw1_segment"),
    ]
    for idx, (dev_n, iface, pnode, piface, diff, reg) in enumerate(local_dev):
        dev.append(
            ScenarioSpec(
                f"dev_ldl_{idx:02d}_{dev_n}_{iface}",
                "link_down_local",
                dev_n,
                iface,
                "local",
                "logged",
                diff,
                reg,
                {"peer_node": pnode, "peer_iface": piface},
            )
        )
    for idx, (dev_n, iface, pnode, piface, diff, reg) in enumerate(local_test):
        test.append(
            ScenarioSpec(
                f"test_ldl_{idx:02d}_{dev_n}_{iface}",
                "link_down_local",
                dev_n,
                iface,
                "local",
                "logged",
                diff,
                reg,
                {"peer_node": pnode, "peer_iface": piface},
            )
        )

    # 2. link_down_remote — dev: sw1:{eth1, eth3} (4) | test: sw1:{eth2} (9)
    for idx, iface in enumerate(["eth1", "eth3", "eth1", "eth3"]):
        dev.append(
            ScenarioSpec(
                f"dev_ldr_{idx:02d}_sw1_{iface}",
                "link_down_remote",
                "sw1",
                iface,
                "remote",
                "logged",
                "hard",
                "sw1_segment",
                {"variant": idx},
            )
        )
    for idx in range(9):
        test.append(
            ScenarioSpec(
                f"test_ldr_{idx:02d}_sw1_eth2",
                "link_down_remote",
                "sw1",
                "eth2",
                "remote",
                "logged",
                "hard",
                "sw1_segment",
                {"variant": idx},
            )
        )

    # 3. ospf_cost_misconfig
    cost_dev = [
        ("r1", "eth3", 100, "h1", "h3", "medium"),
        ("r1", "eth3", 400, "h1", "h3", "medium"),
        ("r5", "eth2", 150, "h3", "h2", "medium"),
        ("r5", "eth2", 450, "h3", "h2", "medium"),
    ]
    cost_test = [
        ("r1", "eth2", 100, "h1", "h2", "medium"),
        ("r1", "eth2", 250, "h1", "h2", "hard"),
        ("r1", "eth2", 500, "h1", "h2", "medium"),
        ("r4", "eth1", 150, "h2", "h1", "hard"),
        ("r4", "eth1", 300, "h2", "h4", "hard"),
        ("r5", "eth1", 200, "h3", "h1", "hard"),
        ("r5", "eth1", 500, "h3", "h4", "hard"),
        ("r4", "eth2", 150, "h2", "h3", "medium"),
        ("r4", "eth2", 350, "h2", "h3", "medium"),
    ]
    for idx, (dev_n, iface, cost, psrc, pdst, diff) in enumerate(cost_dev):
        dev.append(
            ScenarioSpec(
                f"dev_cost_{idx:02d}_{dev_n}_{iface}_c{cost}",
                "ospf_cost_misconfig",
                dev_n,
                iface,
                "local",
                "silent",
                diff,
                "triangle_r1_r4_r5",
                {"bad_cost": cost, "probe_src": psrc, "probe_dst": pdst},
            )
        )
    for idx, (dev_n, iface, cost, psrc, pdst, diff) in enumerate(cost_test):
        test.append(
            ScenarioSpec(
                f"test_cost_{idx:02d}_{dev_n}_{iface}_c{cost}",
                "ospf_cost_misconfig",
                dev_n,
                iface,
                "local",
                "silent",
                diff,
                "triangle_r1_r4_r5",
                {"bad_cost": cost, "probe_src": psrc, "probe_dst": pdst},
            )
        )

    # 4. ospf_mtu_mismatch
    mtu_dev = [
        ("r1", "eth3", 1380, "medium", "triangle_r1_r4_r5"),
        ("r4", "eth2", 1450, "medium", "triangle_r1_r4_r5"),
        ("r3", "eth1", 1420, "hard", "sw1_segment"),
        ("r5", "eth1", 1400, "medium", "triangle_r1_r4_r5"),
    ]
    mtu_test = [
        ("r1", "eth2", 1390, "medium", "triangle_r1_r4_r5"),
        ("r1", "eth2", 1440, "medium", "triangle_r1_r4_r5"),
        ("r4", "eth1", 1360, "medium", "triangle_r1_r4_r5"),
        ("r4", "eth1", 1420, "medium", "triangle_r1_r4_r5"),
        ("r5", "eth2", 1400, "medium", "triangle_r1_r4_r5"),
        ("r5", "eth2", 1460, "medium", "triangle_r1_r4_r5"),
        ("r2", "eth1", 1380, "hard", "sw1_segment"),
        ("r2", "eth1", 1420, "hard", "sw1_segment"),
        ("r1", "eth1", 1400, "hard", "sw1_segment"),
    ]
    for idx, (dev_n, iface, mtu, diff, reg) in enumerate(mtu_dev):
        dev.append(
            ScenarioSpec(
                f"dev_mtu_{idx:02d}_{dev_n}_{iface}_m{mtu}",
                "ospf_mtu_mismatch",
                dev_n,
                iface,
                "local",
                "logged",
                diff,
                reg,
                {"bad_mtu": mtu},
            )
        )
    for idx, (dev_n, iface, mtu, diff, reg) in enumerate(mtu_test):
        test.append(
            ScenarioSpec(
                f"test_mtu_{idx:02d}_{dev_n}_{iface}_m{mtu}",
                "ospf_mtu_mismatch",
                dev_n,
                iface,
                "local",
                "logged",
                diff,
                reg,
                {"bad_mtu": mtu},
            )
        )

    # 5. ospf_timer_mismatch
    timer_dev = [
        ("r1", "eth3", 3, 12, "medium", "triangle_r1_r4_r5"),
        ("r4", "eth2", 15, 60, "medium", "triangle_r1_r4_r5"),
        ("r3", "eth1", 5, 20, "hard", "sw1_segment"),
        ("r5", "eth1", 20, 80, "medium", "triangle_r1_r4_r5"),
    ]
    timer_test = [
        ("r1", "eth2", 3, 12, "medium", "triangle_r1_r4_r5"),
        ("r1", "eth2", 5, 20, "medium", "triangle_r1_r4_r5"),
        ("r4", "eth1", 5, 20, "medium", "triangle_r1_r4_r5"),
        ("r4", "eth1", 15, 60, "medium", "triangle_r1_r4_r5"),
        ("r5", "eth2", 3, 12, "medium", "triangle_r1_r4_r5"),
        ("r5", "eth2", 5, 20, "medium", "triangle_r1_r4_r5"),
        ("r2", "eth1", 3, 12, "hard", "sw1_segment"),
        ("r2", "eth1", 5, 20, "hard", "sw1_segment"),
        ("r1", "eth1", 5, 20, "hard", "sw1_segment"),
    ]
    for idx, (dev_n, iface, h_int, d_int, diff, reg) in enumerate(timer_dev):
        dev.append(
            ScenarioSpec(
                f"dev_timer_{idx:02d}_{dev_n}_{iface}_h{h_int}",
                "ospf_timer_mismatch",
                dev_n,
                iface,
                "local",
                "logged",
                diff,
                reg,
                {"bad_hello": h_int, "bad_dead": d_int},
            )
        )
    for idx, (dev_n, iface, h_int, d_int, diff, reg) in enumerate(timer_test):
        test.append(
            ScenarioSpec(
                f"test_timer_{idx:02d}_{dev_n}_{iface}_h{h_int}",
                "ospf_timer_mismatch",
                dev_n,
                iface,
                "local",
                "logged",
                diff,
                reg,
                {"bad_hello": h_int, "bad_dead": d_int},
            )
        )

    # 6. bgp_neighbor_misconfig — dev: isp (4) | test: r1 (9)
    bgp_dev = [
        ("isp", "eth1", "wrong_as", 65099, "medium"),
        ("isp", "eth1", "wrong_as", 65111, "medium"),
        ("isp", "eth1", "wrong_as", 65500, "medium"),
        ("isp", "eth1", "neighbor_shutdown", 0, "medium"),
    ]
    bgp_test = [
        ("r1", "eth4", "wrong_as", 65200, "easy"),
        ("r1", "eth4", "wrong_as", 65101, "easy"),
        ("r1", "eth4", "wrong_as", 65002, "easy"),
        ("r1", "eth4", "wrong_as", 65300, "easy"),
        ("r1", "eth4", "wrong_as", 65400, "easy"),
        ("r1", "eth4", "wrong_as", 65600, "easy"),
        ("r1", "eth4", "wrong_as", 65999, "easy"),
        ("r1", "eth4", "neighbor_shutdown", 0, "easy"),
        ("r1", "eth4", "neighbor_shutdown", 0, "medium"),
    ]
    for idx, (dev_n, iface, mode, bad_as, diff) in enumerate(bgp_dev):
        params = {"mode": mode} if mode == "neighbor_shutdown" else {"mode": mode, "bad_as": bad_as}
        dev.append(
            ScenarioSpec(
                f"dev_bgp_{idx:02d}_{dev_n}_{mode}",
                "bgp_neighbor_misconfig",
                dev_n,
                iface,
                "local",
                "logged",
                diff,
                "ebgp_r1_isp",
                params,
            )
        )
    for idx, (dev_n, iface, mode, bad_as, diff) in enumerate(bgp_test):
        params = {"mode": mode} if mode == "neighbor_shutdown" else {"mode": mode, "bad_as": bad_as}
        test.append(
            ScenarioSpec(
                f"test_bgp_{idx:02d}_{dev_n}_{mode}",
                "bgp_neighbor_misconfig",
                dev_n,
                iface,
                "local",
                "logged",
                diff,
                "ebgp_r1_isp",
                params,
            )
        )

    # 7. bgp_tcp_blocked — dev: isp (4) | test: r1 (9) across INPUT/OUTPUT and DROP/REJECT
    bgp_blk_dev = [
        ("isp", "eth1", "INPUT", "DROP"),
        ("isp", "eth1", "OUTPUT", "DROP"),
        ("isp", "eth1", "INPUT", "REJECT"),
        ("isp", "eth1", "OUTPUT", "REJECT"),
    ]
    bgp_blk_test = [
        ("r1", "eth4", "INPUT", "DROP"),
        ("r1", "eth4", "OUTPUT", "DROP"),
        ("r1", "eth4", "INPUT", "REJECT"),
        ("r1", "eth4", "OUTPUT", "REJECT"),
        ("r1", "eth4", "INPUT", "DROP"),
        ("r1", "eth4", "OUTPUT", "DROP"),
        ("r1", "eth4", "INPUT", "REJECT"),
        ("r1", "eth4", "OUTPUT", "REJECT"),
        ("r1", "eth4", "INPUT", "DROP"),
    ]
    for idx, (dev_n, iface, ch, tgt) in enumerate(bgp_blk_dev):
        dev.append(
            ScenarioSpec(
                f"dev_bgptcp_{idx:02d}_{dev_n}_{ch.lower()}_{tgt.lower()}",
                "bgp_tcp_blocked",
                dev_n,
                iface,
                "local",
                "logged",
                "hard",
                "ebgp_r1_isp",
                {"chain": ch, "target": tgt},
            )
        )
    for idx, (dev_n, iface, ch, tgt) in enumerate(bgp_blk_test):
        test.append(
            ScenarioSpec(
                f"test_bgptcp_{idx:02d}_{dev_n}_{ch.lower()}_{tgt.lower()}",
                "bgp_tcp_blocked",
                dev_n,
                iface,
                "local",
                "logged",
                "hard",
                "ebgp_r1_isp",
                {"chain": ch, "target": tgt},
            )
        )

    # 8. acl_block_traffic — dev: {r2, r5} (4) | test: {r1, r4, isp} (9)
    acl_dev = [
        ("r2", "10.1.2.0/24", "10.1.4.0/24", "all", "h1", "h2", "medium", "sw1_segment"),
        ("r2", "10.1.2.0/24", "10.1.5.0/24", "icmp", "h1", "h3", "medium", "sw1_segment"),
        ("r5", "10.1.4.0/24", "10.1.5.0/24", "all", "h2", "h3", "hard", "triangle_r1_r4_r5"),
        ("r5", "10.1.2.0/24", "10.1.5.0/24", "icmp", "h1", "h3", "hard", "triangle_r1_r4_r5"),
    ]
    acl_test = [
        ("r1", "10.1.2.0/24", "10.1.4.0/24", "all", "h1", "h2", "hard", "triangle_r1_r4_r5"),
        ("r1", "10.1.2.0/24", "10.1.5.0/24", "all", "h1", "h3", "hard", "triangle_r1_r4_r5"),
        ("r1", "10.1.2.0/24", "203.0.113.0/24", "all", "h1", "h4", "hard", "ebgp_r1_isp"),
        ("r1", "10.1.4.0/24", "203.0.113.0/24", "icmp", "h2", "h4", "hard", "ebgp_r1_isp"),
        ("r4", "10.1.2.0/24", "10.1.4.0/24", "all", "h1", "h2", "hard", "triangle_r1_r4_r5"),
        ("r4", "10.1.4.0/24", "10.1.5.0/24", "all", "h2", "h3", "medium", "triangle_r1_r4_r5"),
        ("r4", "10.1.4.0/24", "203.0.113.0/24", "all", "h2", "h4", "medium", "triangle_r1_r4_r5"),
        ("isp", "10.1.2.0/24", "203.0.113.0/24", "all", "h1", "h4", "hard", "ebgp_r1_isp"),
        ("isp", "10.1.5.0/24", "203.0.113.0/24", "icmp", "h3", "h4", "hard", "ebgp_r1_isp"),
    ]
    for idx, (dev_n, sc, dc, proto, psrc, pdst, diff, reg) in enumerate(acl_dev):
        dev.append(
            ScenarioSpec(
                f"dev_acl_{idx:02d}_{dev_n}_{psrc}_to_{pdst}",
                "acl_block_traffic",
                dev_n,
                None,
                "local",
                "silent",
                diff,
                reg,
                {
                    "src_cidr": sc,
                    "dst_cidr": dc,
                    "proto": proto,
                    "probe_src": psrc,
                    "probe_dst": pdst,
                },
            )
        )
    for idx, (dev_n, sc, dc, proto, psrc, pdst, diff, reg) in enumerate(acl_test):
        test.append(
            ScenarioSpec(
                f"test_acl_{idx:02d}_{dev_n}_{psrc}_to_{pdst}",
                "acl_block_traffic",
                dev_n,
                None,
                "local",
                "silent",
                diff,
                reg,
                {
                    "src_cidr": sc,
                    "dst_cidr": dc,
                    "proto": proto,
                    "probe_src": psrc,
                    "probe_dst": pdst,
                },
            )
        )

    # 9. Independent healthy captures. The scenario key is evaluator-only.
    for split, target, count in (("dev", dev, 4), ("test", test, 9)):
        for idx in range(count):
            target.append(
                ScenarioSpec(
                    f"{split}_nofault_{idx:02d}",
                    "no_fault",
                    "none",
                    None,
                    "none",
                    "none",
                    "medium",
                    "none",
                )
            )

    return dev, test


def build_full_catalog() -> list[ScenarioSpec]:
    """Return combined list of all 117 scenarios (dev + test)."""
    dev, test = build_disjoint_dev_test_catalog()
    return dev + test
