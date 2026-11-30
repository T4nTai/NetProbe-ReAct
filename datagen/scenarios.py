"""Scenario catalog covering all 9 fault types for smoke tests and full dataset generation."""

from __future__ import annotations

from datagen.injectors.base import ScenarioSpec


def get_smoke_scenarios() -> list[ScenarioSpec]:
    """Exactly 1 representative scenario per fault type (9 total) for quick end-to-end validation."""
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
            variant_seed=101,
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
            variant_seed=102,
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
            variant_seed=103,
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
            variant_seed=104,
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
            variant_seed=105,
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
            variant_seed=106,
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
            params={},
            variant_seed=107,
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
            variant_seed=108,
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
            params={"alarm_template": 0},
            variant_seed=109,
        ),
    ]


def build_full_catalog() -> list[ScenarioSpec]:
    """Build 117 balanced scenarios (13 per fault type x 9 fault types) matching ~111+ in Proposal."""
    scenarios: list[ScenarioSpec] = []
    seed = 1000

    def add(spec: ScenarioSpec) -> None:
        nonlocal seed
        seed += 1
        scenarios.append(
            ScenarioSpec(
                scenario_key=spec.scenario_key,
                fault_type=spec.fault_type,
                root_cause_node=spec.root_cause_node,
                root_cause_interface=spec.root_cause_interface,
                location_type=spec.location_type,
                observability=spec.observability,
                difficulty=spec.difficulty,
                region=spec.region,
                params=spec.params,
                variant_seed=seed,
            )
        )

    # 1. link_down_local (13 scenarios)
    local_links = [
        ("r2", "eth2", "h1", "eth1", "easy", "sw1_segment"),
        ("r4", "eth3", "h2", "eth1", "easy", "triangle_r1_r4_r5"),
        ("r5", "eth3", "h3", "eth1", "easy", "triangle_r1_r4_r5"),
        ("isp", "eth2", "h4", "eth1", "easy", "ebgp_r1_isp"),
        ("r1", "eth2", "r4", "eth1", "medium", "triangle_r1_r4_r5"),
        ("r4", "eth1", "r1", "eth2", "medium", "triangle_r1_r4_r5"),
        ("r1", "eth3", "r5", "eth1", "medium", "triangle_r1_r4_r5"),
        ("r5", "eth1", "r1", "eth3", "medium", "triangle_r1_r4_r5"),
        ("r4", "eth2", "r5", "eth2", "medium", "triangle_r1_r4_r5"),
        ("r5", "eth2", "r4", "eth2", "medium", "triangle_r1_r4_r5"),
        ("r1", "eth4", "isp", "eth1", "medium", "ebgp_r1_isp"),
        ("isp", "eth1", "r1", "eth4", "medium", "ebgp_r1_isp"),
        ("r2", "eth1", "sw1", "eth2", "hard", "sw1_segment"),
    ]
    for idx, (dev, iface, pnode, piface, diff, reg) in enumerate(local_links):
        add(
            ScenarioSpec(
                scenario_key=f"link_down_local_{idx:02d}_{dev}_{iface}",
                fault_type="link_down_local",
                root_cause_node=dev,
                root_cause_interface=iface,
                location_type="local",
                observability="logged",
                difficulty=diff,
                region=reg,
                params={"peer_node": pnode, "peer_iface": piface},
            )
        )

    # 2. link_down_remote (13 scenarios on sw1 ports eth1, eth2, eth3)
    sw1_ports = [
        ("eth2", "hard"),
        ("eth1", "hard"),
        ("eth3", "hard"),
        ("eth2", "hard"),
        ("eth1", "hard"),
        ("eth2", "hard"),
        ("eth3", "hard"),
        ("eth1", "hard"),
        ("eth2", "hard"),
        ("eth1", "hard"),
        ("eth2", "hard"),
        ("eth3", "hard"),
        ("eth1", "hard"),
    ]
    for idx, (iface, diff) in enumerate(sw1_ports):
        add(
            ScenarioSpec(
                scenario_key=f"link_down_remote_{idx:02d}_sw1_{iface}",
                fault_type="link_down_remote",
                root_cause_node="sw1",
                root_cause_interface=iface,
                location_type="remote",
                observability="logged",
                difficulty=diff,
                region="sw1_segment",
                params={"alert_variant": idx % 3},
            )
        )

    # 3. ospf_cost_misconfig (13 scenarios on triangle links)
    cost_cases = [
        ("r1", "eth2", 100, "h1", "h2", "medium"),
        ("r1", "eth2", 500, "h1", "h2", "medium"),
        ("r4", "eth1", 200, "h2", "h1", "hard"),
        ("r4", "eth1", 300, "h2", "h4", "hard"),
        ("r1", "eth3", 100, "h1", "h3", "medium"),
        ("r1", "eth3", 400, "h1", "h3", "medium"),
        ("r5", "eth1", 200, "h3", "h1", "hard"),
        ("r5", "eth1", 500, "h3", "h4", "hard"),
        ("r4", "eth2", 150, "h2", "h3", "medium"),
        ("r4", "eth2", 350, "h2", "h3", "medium"),
        ("r5", "eth2", 150, "h3", "h2", "medium"),
        ("r5", "eth2", 450, "h3", "h2", "medium"),
        ("r1", "eth2", 250, "h1", "h2", "hard"),
    ]
    for idx, (dev, iface, cost, psrc, pdst, diff) in enumerate(cost_cases):
        add(
            ScenarioSpec(
                scenario_key=f"ospf_cost_{idx:02d}_{dev}_{iface}_c{cost}",
                fault_type="ospf_cost_misconfig",
                root_cause_node=dev,
                root_cause_interface=iface,
                location_type="local",
                observability="silent",
                difficulty=diff,
                region="triangle_r1_r4_r5",
                params={"bad_cost": cost, "probe_src": psrc, "probe_dst": pdst},
            )
        )

    # 4. ospf_mtu_mismatch (13 scenarios)
    mtu_cases = [
        ("r1", "eth2", 1400, "medium", "triangle_r1_r4_r5"),
        ("r4", "eth1", 1420, "medium", "triangle_r1_r4_r5"),
        ("r1", "eth3", 1380, "medium", "triangle_r1_r4_r5"),
        ("r5", "eth1", 1400, "medium", "triangle_r1_r4_r5"),
        ("r4", "eth2", 1450, "medium", "triangle_r1_r4_r5"),
        ("r5", "eth2", 1400, "medium", "triangle_r1_r4_r5"),
        ("r2", "eth1", 1400, "hard", "sw1_segment"),
        ("r2", "eth1", 1380, "hard", "sw1_segment"),
        ("r3", "eth1", 1420, "hard", "sw1_segment"),
        ("r1", "eth1", 1400, "hard", "sw1_segment"),
        ("r4", "eth1", 1360, "medium", "triangle_r1_r4_r5"),
        ("r5", "eth2", 1440, "medium", "triangle_r1_r4_r5"),
        ("r1", "eth2", 1390, "medium", "triangle_r1_r4_r5"),
    ]
    for idx, (dev, iface, mtu, diff, reg) in enumerate(mtu_cases):
        add(
            ScenarioSpec(
                scenario_key=f"ospf_mtu_{idx:02d}_{dev}_{iface}_m{mtu}",
                fault_type="ospf_mtu_mismatch",
                root_cause_node=dev,
                root_cause_interface=iface,
                location_type="local",
                observability="logged",
                difficulty=diff,
                region=reg,
                params={"bad_mtu": mtu},
            )
        )

    # 5. ospf_timer_mismatch (13 scenarios)
    timer_cases = [
        ("r1", "eth2", 5, 20, "medium", "triangle_r1_r4_r5"),
        ("r4", "eth1", 5, 20, "medium", "triangle_r1_r4_r5"),
        ("r1", "eth3", 3, 12, "medium", "triangle_r1_r4_r5"),
        ("r5", "eth1", 5, 20, "medium", "triangle_r1_r4_r5"),
        ("r4", "eth2", 3, 12, "medium", "triangle_r1_r4_r5"),
        ("r5", "eth2", 5, 20, "medium", "triangle_r1_r4_r5"),
        ("r2", "eth1", 5, 20, "hard", "sw1_segment"),
        ("r2", "eth1", 3, 12, "hard", "sw1_segment"),
        ("r3", "eth1", 5, 20, "hard", "sw1_segment"),
        ("r1", "eth1", 5, 20, "hard", "sw1_segment"),
        ("r4", "eth2", 15, 60, "medium", "triangle_r1_r4_r5"),
        ("r5", "eth1", 20, 80, "medium", "triangle_r1_r4_r5"),
        ("r1", "eth2", 3, 12, "medium", "triangle_r1_r4_r5"),
    ]
    for idx, (dev, iface, h_int, d_int, diff, reg) in enumerate(timer_cases):
        add(
            ScenarioSpec(
                scenario_key=f"ospf_timer_{idx:02d}_{dev}_{iface}_h{h_int}",
                fault_type="ospf_timer_mismatch",
                root_cause_node=dev,
                root_cause_interface=iface,
                location_type="local",
                observability="logged",
                difficulty=diff,
                region=reg,
                params={"bad_hello": h_int, "bad_dead": d_int},
            )
        )

    # 6. bgp_neighbor_misconfig (13 scenarios)
    bgp_cases = [
        ("r1", "eth4", "wrong_as", 65200, "easy"),
        ("r1", "eth4", "wrong_as", 65101, "easy"),
        ("r1", "eth4", "wrong_as", 65002, "easy"),
        ("r1", "eth4", "wrong_as", 65999, "easy"),
        ("r1", "eth4", "neighbor_shutdown", 0, "easy"),
        ("r1", "eth4", "neighbor_shutdown", 0, "medium"),
        ("isp", "eth1", "wrong_as", 65099, "medium"),
        ("isp", "eth1", "wrong_as", 65000, "medium"),
        ("isp", "eth1", "wrong_as", 65111, "medium"),
        ("isp", "eth1", "wrong_as", 65500, "medium"),
        ("isp", "eth1", "neighbor_shutdown", 0, "medium"),
        ("isp", "eth1", "neighbor_shutdown", 0, "medium"),
        ("r1", "eth4", "wrong_as", 65300, "easy"),
    ]
    for idx, (dev, iface, mode, bad_as, diff) in enumerate(bgp_cases):
        params = {"mode": mode} if mode == "neighbor_shutdown" else {"mode": mode, "bad_as": bad_as}
        add(
            ScenarioSpec(
                scenario_key=f"bgp_misconfig_{idx:02d}_{dev}_{mode}",
                fault_type="bgp_neighbor_misconfig",
                root_cause_node=dev,
                root_cause_interface=iface,
                location_type="local",
                observability="logged",
                difficulty=diff,
                region="ebgp_r1_isp",
                params=params,
            )
        )

    # 7. bgp_tcp_blocked (13 scenarios)
    for idx in range(13):
        dev = "r1" if idx % 2 == 0 else "isp"
        iface = "eth4" if dev == "r1" else "eth1"
        add(
            ScenarioSpec(
                scenario_key=f"bgp_tcp_blocked_{idx:02d}_{dev}",
                fault_type="bgp_tcp_blocked",
                root_cause_node=dev,
                root_cause_interface=iface,
                location_type="local",
                observability="logged",
                difficulty="hard",
                region="ebgp_r1_isp",
                params={"alert_variant": idx % 3},
            )
        )

    # 8. acl_block_traffic (13 scenarios — silent)
    acl_cases = [
        ("r1", "10.1.2.0/24", "10.1.4.0/24", "all", "h1", "h2", "hard", "triangle_r1_r4_r5"),
        ("r1", "10.1.2.0/24", "10.1.5.0/24", "all", "h1", "h3", "hard", "triangle_r1_r4_r5"),
        ("r1", "10.1.2.0/24", "203.0.113.0/24", "all", "h1", "h4", "hard", "ebgp_r1_isp"),
        ("r1", "10.1.4.0/24", "203.0.113.0/24", "icmp", "h2", "h4", "hard", "ebgp_r1_isp"),
        ("r2", "10.1.2.0/24", "10.1.4.0/24", "all", "h1", "h2", "medium", "sw1_segment"),
        ("r2", "10.1.2.0/24", "10.1.5.0/24", "icmp", "h1", "h3", "medium", "sw1_segment"),
        ("r4", "10.1.2.0/24", "10.1.4.0/24", "all", "h1", "h2", "hard", "triangle_r1_r4_r5"),
        ("r4", "10.1.4.0/24", "10.1.5.0/24", "all", "h2", "h3", "medium", "triangle_r1_r4_r5"),
        ("r4", "10.1.4.0/24", "203.0.113.0/24", "all", "h2", "h4", "medium", "triangle_r1_r4_r5"),
        ("r5", "10.1.4.0/24", "10.1.5.0/24", "all", "h2", "h3", "hard", "triangle_r1_r4_r5"),
        ("r5", "10.1.2.0/24", "10.1.5.0/24", "icmp", "h1", "h3", "hard", "triangle_r1_r4_r5"),
        ("isp", "10.1.2.0/24", "203.0.113.0/24", "all", "h1", "h4", "hard", "ebgp_r1_isp"),
        ("isp", "10.1.5.0/24", "203.0.113.0/24", "icmp", "h3", "h4", "hard", "ebgp_r1_isp"),
    ]
    for idx, (dev, sc, dc, proto, psrc, pdst, diff, reg) in enumerate(acl_cases):
        add(
            ScenarioSpec(
                scenario_key=f"acl_block_{idx:02d}_{dev}_{psrc}_to_{pdst}",
                fault_type="acl_block_traffic",
                root_cause_node=dev,
                root_cause_interface=None,
                location_type="local",
                observability="silent",
                difficulty=diff,
                region=reg,
                params={
                    "src_cidr": sc,
                    "dst_cidr": dc,
                    "proto": proto,
                    "probe_src": psrc,
                    "probe_dst": pdst,
                },
            )
        )

    # 9. no_fault (13 healthy baseline scenarios)
    for idx in range(13):
        add(
            ScenarioSpec(
                scenario_key=f"no_fault_{idx:02d}",
                fault_type="no_fault",
                root_cause_node="none",
                root_cause_interface=None,
                location_type="none",
                observability="none",
                difficulty="medium",
                region="none",
                params={"alarm_template": idx % 5},
            )
        )

    return scenarios
