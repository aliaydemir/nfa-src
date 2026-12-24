#!/usr/bin/env python3
"""Tests for port serialization in html/ai_p2p.py and html/ai_generate.py.

Covers the three-part port/group/sub notation ('3/1/2' <-> swp3s1), the
group-fitted breakout resolution (2x/4x/8x formula family from p2p-parser),
and the display-alias translation applied when generating topology.dot.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "html"))

import ai_generate  # noqa: E402
import ai_p2p  # noqa: E402


def _conn(src, sport, dst, dport, ctype="oob"):
    return {
        "source_name": src, "source_port": sport,
        "dest_name": dst, "dest_port": dport,
        "connection_type": ctype, "network_type": "eth",
        "unresolved": False,
    }


class PortAliasTests(unittest.TestCase):
    def test_dns_root_dot_does_not_split_or_merge_fqdn_owners(self):
        rows = [_conn('LEAF.LAB.', 'swp1', 'spine', 'swp3')]
        index = ai_p2p.build_port_index(rows, {'leaf.lab': ['swp1']})
        for name in ['leaf.lab', 'leaf.lab.', 'leaf']:
            self.assertEqual(ai_p2p.lookup_by_device_port(index, name, 'swp1')['peer_device'], 'spine')
        self.assertIsNone(ai_p2p.lookup_by_device_port(index, 'leaf.other', 'swp1'))

    def test_conflicting_peer_rows_do_not_supply_csv_metadata_from_either_end(self):
        a = _conn('leaf', 'swp1', 'spine', 'swp3')
        b = _conn('leaf', '1/1', 'other', 'swp3')
        for rows in ([a, b], [b, a]):
            index = ai_p2p.build_port_index(rows)
            for name, port in [('leaf', 'swp1'), ('spine', 'swp3'), ('other', 'swp3')]:
                self.assertIsNone(ai_p2p.lookup_by_device_port(index, name, port))
        index = ai_p2p.build_port_index([a, dict(a)])
        self.assertEqual(ai_p2p.lookup_by_device_port(index, 'leaf', 'swp1')['peer_device'], 'spine')

    def test_firm_fitted_conflicts_and_unresolved_reservations_in_csv_index(self):
        link = dict(_conn('leaf', 'swp3s1', 'spine1', 'swp1'), row_number=2)
        clash = _conn('leaf', '3/1/2', 'spine2', 'swp2')
        spare = dict(_conn('leaf', 'swp3s1', 'tbd', 'tbd'), unresolved=True)
        for rows in ([spare, link], [link, spare], [clash, link], [link, clash]):
            index = ai_p2p.build_port_index(rows, live_ports={'leaf': ['swp3s1']})
            for name, port in [('leaf', 'swp3s1'), ('spine1', 'swp1')]:
                match = ai_p2p.lookup_by_device_port(index, name, port)
                if clash in rows:
                    self.assertIsNone(match)
                else:
                    self.assertEqual(match['row_number'], 2)

    def test_two_part_breakout_roundtrip(self):
        self.assertIn("swp41s0", ai_p2p._port_aliases("41/1"))
        self.assertIn("41/1", ai_p2p._port_aliases("swp41s0"))

    def test_two_part_first_lane_matches_unsplit_port(self):
        self.assertIn("swp49", ai_p2p._port_aliases("49/1"))
        self.assertIn("49/1", ai_p2p._port_aliases("swp49"))

    def test_three_part_candidates_cover_all_breakout_modes(self):
        aliases = ai_p2p._port_aliases("3/1/2")
        # y=1, z=2: 2x_group -> s0, 2x_sub/4x/8x -> s1
        self.assertIn("swp3s1", aliases)
        self.assertIn("swp3s0", aliases)
        aliases = ai_p2p._port_aliases("1/2/1")
        # y=2, z=1: 2x_group -> s1, 2x_sub -> s0, 4x -> s2, 8x -> s4
        for lane in ("swp1s1", "swp1s0", "swp1s2", "swp1s4"):
            self.assertIn(lane, aliases)

    def test_os_spelling_gains_three_part_alias(self):
        self.assertIn("3/1/2", ai_p2p._port_aliases("swp3s1"))


class ResolvePortMapTests(unittest.TestCase):
    def test_two_collected_switches_keep_their_own_cables_in_either_order(self):
        live = {"LEAF": ["swp1"], "leaf.east": ["swp1"]}
        records = [dict(_conn(name, "swp1", peer, "swp1"), row_number=i)
                   for i, (name, peer) in enumerate([("leaf", "b"), ("leaf.east", "c")], 2)]
        for rows in (records, records[::-1]):
            index = ai_p2p.build_port_index(rows, live)
            for name, peer in (("leaf", "b"), ("leaf.east", "c")):
                self.assertEqual(ai_p2p.lookup_by_device_port(index, name, "swp1")["peer_device"], peer)
            self.assertFalse(ai_generate.validate_p2p(rows, live_ports=live)["issues"])
            self.assertEqual(ai_generate.p2p_to_topology_dot(rows, live_ports=live).count(" -- "), 2)
        self.assertEqual(ai_generate.validate_p2p(records)["issues"][0]["kind"], "duplicate-port")

    def test_full_8x_group(self):
        conns = [
            _conn("LEAF-%d" % i, "49", "SPINE SP-01", "1/%d/%d" % (y, z))
            for i, (y, z) in enumerate(
                [(y, z) for y in (1, 2) for z in (1, 2, 3, 4)])
        ]
        resolved = ai_p2p.resolve_port_map(conns)
        self.assertEqual(resolved[("spine sp-01", "1/1/1")], "swp1s0")
        self.assertEqual(resolved[("spine sp-01", "1/2/1")], "swp1s4")
        self.assertEqual(resolved[("spine sp-01", "1/2/4")], "swp1s7")

    def test_sparse_group_uses_device_level_max_z(self):
        # Port 3 leaves lanes uncabled, but port 1 proves the switch is a 4x
        # split, so 3/2/1 is lane s4 (not s3).
        conns = [
            _conn("A", "49", "SP-01", "1/1/4"),
            _conn("B", "49", "SP-01", "3/1/1"),
            _conn("C", "49", "SP-01", "3/2/1"),
        ]
        resolved = ai_p2p.resolve_port_map(conns)
        self.assertEqual(resolved[("sp-01", "3/2/1")], "swp3s4")

    def test_singleton_y1_matches_sub_minus_one(self):
        resolved = ai_p2p.resolve_port_map([_conn("A", "49", "SP-01", "3/1/2")])
        self.assertEqual(resolved[("sp-01", "3/1/2")], "swp3s1")

    def test_resolved_os_port_accepts_any_device_spelling(self):
        conns = [_conn("A", "49", "sp-01.example.com", "3/1/2")]
        resolved = ai_p2p.resolve_port_map(conns)
        self.assertEqual(
            ai_p2p.resolved_os_port(resolved, "SP-01", "3/1/2"), "swp3s1")

    def test_lookup_by_live_os_spelling_finds_three_part_record(self):
        conns = [_conn("OOB-02", "51", "OOB SP-02", "3/1/2")]
        hits = ai_p2p.lookup(conns, "OOB SP-02", "swp3s1")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["peer_device"], "OOB-02")

    def test_two_group_breakout_precise_row_wins_for_first_lane(self):
        # 1/2/1's tolerant aliases include swp1s0, so only the group-fitted
        # index may answer swp1s0 — independently of design row order (the
        # tolerant lookup's first hit flips with the order).
        rows = [
            _conn("peer-b", "49", "SP-01", "1/2/1"),
            _conn("peer-a", "49", "SP-01", "1/1/1"),
        ]
        for conns in (rows, list(reversed(rows))):
            index = ai_p2p.build_port_index(conns)
            hit = ai_p2p.lookup_by_device_port(index, "SP-01", "swp1s0")
            self.assertIsNotNone(hit)
            self.assertEqual(hit["port"], "1/1/1")
            self.assertEqual(hit["peer_device"], "peer-a")

    def test_precise_index_wins_over_ambiguous_three_part_alias(self):
        conns = [
            # 3/3/1 tolerantly includes swp3s4, but with maxZ=4 its precise
            # group-fitted lane is swp3s8 and must not win this lookup.
            _conn("WRONG", "49", "SP-01", "3/3/1"),
            _conn("RIGHT", "49", "SP-01", "3/2/1"),
            # Establish the device-wide four-subs-per-group breakout mode.
            _conn("PROOF", "49", "SP-01", "1/1/4"),
        ]
        index = ai_p2p.build_port_index(conns)
        hit = ai_p2p.lookup_by_device_port(index, "sp-01", "swp3s4")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["peer_device"], "RIGHT")
        self.assertEqual(hit["port"], "3/2/1")


class TopologyGenerationTests(unittest.TestCase):
    def test_links_between_namesakes_at_two_sites_are_both_in_the_drawing(self):
        connections = [_conn("leaf01." + site, "1-1", "spine01." + site, "64-2")
                       for site in ("east.example", "west.example")]
        with_bare = connections + [_conn("leaf01", "2-1", "spine01", "63-2")]
        for rows in (connections, connections[::-1], with_bare, with_bare[::-1]):
            self.assertEqual(ai_generate.validate_p2p(rows)["counts"]["resolved_links"], len(rows))
            for scope in ("sw-to-sw", "full"):
                dot = ai_generate.p2p_to_topology_dot(rows, scope=scope)
                self.assertEqual(dot.count(" -- "), len(rows))
                for site in ("east.example", "west.example"):
                    self.assertIn(f'"leaf01.{site}":"swp1s0" -- "spine01.{site}":"swp64s1"', dot)

    def test_three_part_ports_resolve_in_dot(self):
        conns = [
            _conn("leaf-01", "49", "SPINE-01", "1/1/2"),
            _conn("leaf-02", "49", "SPINE-01", "1/2/2"),
            _conn("leaf-03", "49", "SPINE-01", "1/1/4"),
        ]
        dot = ai_generate.p2p_to_topology_dot(conns)
        self.assertIn('"SPINE-01":"swp1s1"', dot)
        self.assertIn('"SPINE-01":"swp1s5"', dot)
        self.assertNotIn("1/1/2", dot)

    def test_device_alias_translates_design_labels_to_live_names(self):
        conns = [_conn("OOB-02", "51", "OOB SP-02", "3/1/2")]
        dot = ai_generate.p2p_to_topology_dot(
            conns,
            device_aliases={"oob sp-02": "oob-spine-02", "oob-02": "oob-leaf-02"})
        self.assertIn('"oob-spine-02":"swp3s1"', dot)
        self.assertIn('"oob-leaf-02":"swp51"', dot)
        # Untranslated spaced design labels can never appear in topology.dot.
        self.assertNotIn("OOB SP-02", dot)

    def test_spaced_design_label_without_alias_is_dropped(self):
        conns = [_conn("OOB-02", "51", "OOB SP-02", "3/1/2")]
        dot = ai_generate.p2p_to_topology_dot(conns)
        self.assertNotIn("OOB SP-02", dot)

    def test_quoted_design_label_is_dropped(self):
        conns = [
            _conn("leaf-01", "49", 'spine"01', "50"),
            _conn("leaf-02", "51", "spine-02", "52"),
        ]
        dot = ai_generate.p2p_to_topology_dot(conns)
        # a double quote would corrupt the quoted DOT statement
        self.assertNotIn('spine"01', dot)
        self.assertIn('"leaf-02":"swp51" -- "spine-02":"swp52"', dot)


class TopologyScopeTests(unittest.TestCase):
    def setUp(self):
        def ib(src, sport, dst, dport):
            link = _conn(src, sport, dst, dport, ctype="compute")
            link["network_type"] = "ib"
            return link

        self.conns = [
            # ETH switch-to-switch
            _conn("leaf-01", "49", "spine-01", "1/1/1", ctype="converged"),
            # ETH switch-to-host (BMC endpoint)
            _conn("dgx-01", "BMC", "tor-01", "48", ctype="oob"),
            # OOB switch-to-switch (mgmt plane)
            _conn("oob-leaf-01", "51", "oob-spine-01", "3/1/2", ctype="oob"),
            # IB fabric link (HCA endpoint)
            ib("gb300-1-1-dgx", "M1", "cleaf-01", "19/2"),
            # power plane must never appear
            _conn("pdu-01", "1", "pwrshelf-01", "2", ctype="power"),
        ]

    def _edges(self, **kwargs):
        dot = ai_generate.p2p_to_topology_dot(self.conns, **kwargs)
        return [line.strip() for line in dot.splitlines() if " -- " in line]

    def test_full_scope_keeps_everything_but_power(self):
        edges = "\n".join(self._edges(scope="full"))
        for dev in ("leaf-01", "dgx-01", "oob-leaf-01", "gb300-1-1-dgx"):
            self.assertIn(dev, edges)
        self.assertNotIn("pdu-01", edges)

    def test_sw_to_sw_keeps_only_eth_switch_pairs(self):
        edges = "\n".join(self._edges(scope="sw-to-sw"))
        self.assertIn("leaf-01", edges)
        self.assertIn("oob-leaf-01", edges)  # OOB leaf-spine is switch-switch
        self.assertNotIn("dgx-01", edges)    # BMC endpoint is a host
        self.assertNotIn("gb300-1-1-dgx", edges)  # IB excluded
        self.assertNotIn("pdu-01", edges)

    def test_eth_only_excludes_ib(self):
        edges = "\n".join(self._edges(scope="eth-only"))
        self.assertIn("dgx-01", edges)       # host ETH links stay
        self.assertNotIn("gb300-1-1-dgx", edges)

    def test_ib_only_keeps_ib_and_mgmt_modifier_adds_oob(self):
        edges = "\n".join(self._edges(scope="ib-only"))
        self.assertIn("gb300-1-1-dgx", edges)
        self.assertNotIn('"leaf-01"', edges)
        self.assertNotIn('"oob-leaf-01"', edges)
        with_mgmt = "\n".join(self._edges(scope="ib-only", include_mgmt=True))
        self.assertIn("oob-leaf-01", with_mgmt)
        self.assertIn("dgx-01", with_mgmt)   # oob ctype rides in via mgmt
        self.assertNotIn("pdu-01", with_mgmt)

    def test_unknown_scope_is_rejected(self):
        with self.assertRaises(ValueError):
            ai_generate.p2p_to_topology_dot(self.conns, scope="bogus")


class SwitchAuthorityTests(unittest.TestCase):
    """sw-to-sw must not be fooled by storage appliances with swp-named NICs."""

    def setUp(self):
        self.conns = [
            _conn("oob-leaf-01", "49", "oob-spine-01", "3/1/1", ctype="oob"),
            # VAST storage box whose NICs are named swp1/swp2 in the workbook.
            _conn("vast-cbox-01", "swp1", "tan-leaf-09", "1/1/1", ctype="vast"),
        ]
        self.ipam = {"format": "ipam", "subnets": [], "hosts": [], "fabric": [
            {"hostname": "oob-leaf-01", "device": "OOB-01", "role": "oob_leaf",
             "mgmt_ip": "10.0.0.1"},
            {"hostname": "oob-spine-01", "device": "OOB SP-01", "role": "oob_spine",
             "mgmt_ip": "10.0.0.2"},
            {"hostname": "tan-leaf-09", "device": "SLEAF-01", "role": "tan_leaf",
             "mgmt_ip": "10.0.0.3"},
        ]}

    def test_ipam_switch_list_includes_both_spellings(self):
        names = ai_generate.switch_names_from_ipam(self.ipam)
        self.assertIn("oob-leaf-01", names)
        self.assertIn("oob-01", names)      # design label spelling
        self.assertIn("oob sp-01", names)

    def test_server_and_switch_with_same_short_name_stay_in_separate_scopes(self):
        switch, server, spine = "rack1.east.example", "rack1.west.example", "spine01.west.example"
        records = [{"hostname": switch, "role": "leaf", "device": "rack1"},
                   {"hostname": spine, "role": "spine"}]
        links = [_conn(switch, "1", spine, "3"), _conn(server, "enp5s0", spine, "2")]
        for fabric in (records, records + [{"hostname": server, "role": "server", "device": "rack1"}]):
            names = ai_generate.switch_names_from_ipam({"fabric": fabric})
            if len(fabric) == 3:
                self.assertNotIn("rack1", names)
            for rows in (links, links[::-1]):
                limited = ai_generate.p2p_to_topology_dot(rows, switch_names=names, scope="sw-to-sw")
                self.assertIn(switch, limited)
                self.assertNotIn(server, limited)
                full = ai_generate.p2p_to_topology_dot(rows, switch_names=names, scope="full")
                self.assertEqual(full.count(" -- "), 2)

    def test_short_inventory_name_can_still_identify_one_fqdn(self):
        names = {"leaf", "spine"}
        link = _conn("leaf.east", "1", "spine.east", "2")
        dot = ai_generate.p2p_to_topology_dot([link], scope="sw-to-sw", switch_names=names)
        self.assertIn('"leaf.east":"swp1" -- "spine.east":"swp2"', dot)
        self.assertEqual(names, {"leaf", "spine"})

    def test_ipam_switch_count_is_one_per_switch(self):
        # The name set holds one or two spellings per switch, so half its
        # size is not the number of switches.
        same_spelling = {"fabric": [
            {"hostname": "leaf-%02d" % i, "device": "leaf-%02d" % i, "role": "leaf"}
            for i in range(1, 6)
        ]}
        self.assertEqual(ai_generate.switch_count_from_ipam(same_spelling), 5)
        self.assertEqual(
            ai_generate.switch_count_from_ipam(self.ipam),
            sum(1 for record in self.ipam["fabric"]
                if ai_generate.switch_names_from_ipam({"fabric": [record]})))
        self.assertEqual(ai_generate.switch_count_from_ipam({}), 0)

    def test_sw_to_sw_with_ipam_authority_drops_storage_appliances(self):
        names = ai_generate.switch_names_from_ipam(self.ipam)
        dot = ai_generate.p2p_to_topology_dot(
            self.conns, scope="sw-to-sw", switch_names=names)
        self.assertIn('"oob-leaf-01"', dot)
        self.assertNotIn("vast-cbox-01", dot)

    def test_fallback_name_filter_drops_storage_appliances(self):
        dot = ai_generate.p2p_to_topology_dot(self.conns, scope="sw-to-sw")
        self.assertIn('"oob-leaf-01"', dot)
        self.assertNotIn("vast-cbox-01", dot)


class TopologyConfigTests(unittest.TestCase):
    def setUp(self):
        self.ipam = {"format": "ipam", "subnets": [], "hosts": [], "fabric": [
            {"hostname": "tan-spine-%02d" % i, "role": "tan_spine",
             "mgmt_ip": "10.0.1.%d" % i} for i in (1, 2)
        ] + [
            {"hostname": "oob-tor-1-%d-01" % i, "role": "oob_tor",
             "mgmt_ip": "10.0.2.%d" % i} for i in (1, 2)
        ] + [
            {"hostname": "tan-border-01", "role": "tan_border",
             "mgmt_ip": "10.0.3.1"},
        ]}
        # Twenty trays: a family too large for one row gets a stagger rule.
        self.p2p = [
            _conn("gb300-1-%d-dgx-c01" % i, "BMC", "oob-tor-1-1-01", "%d" % i,
                  ctype="oob")
            for i in range(1, 21)
        ] + [
            # Whitespace design names can never appear in topology.dot.
            _conn("Ctrl Node-0%d" % i, "M1", "oob-tor-1-2-01", "1%d" % i,
                  ctype="oob")
            for i in (1, 2, 3, 4)
        ]

    def test_patterns_are_anchored_hostname_families(self):
        cfg = ai_generate.ipam_to_topology_config_yaml(self.ipam)
        self.assertIn('pattern: "^tan-spine"', cfg)
        self.assertIn('pattern: "^oob-tor"', cfg)
        self.assertNotIn("\\-", cfg)  # invalid escape inside YAML double quotes

    def test_oob_plane_sorts_above_inband_and_border_gets_router(self):
        cfg = ai_generate.ipam_to_topology_config_yaml(self.ipam)
        self.assertLess(cfg.index("^oob-tor"), cfg.index("^tan-border"))
        self.assertLess(cfg.index("^tan-border"), cfg.index("^tan-spine"))
        border_block = cfg[cfg.index("^tan-border"):cfg.index("^tan-spine")]
        self.assertIn('icon: "router"', border_block)

    def test_host_family_becomes_stagger_rule_and_spaced_names_skipped(self):
        cfg = ai_generate.ipam_to_topology_config_yaml(self.ipam, p2p=self.p2p)
        self.assertIn("special_rules:", cfg)
        self.assertIn('pattern: "^gb300"', cfg)
        self.assertIn("gb300-\\\\d+-(\\\\d+)", cfg.replace("\n", " "))
        self.assertNotIn("Ctrl", cfg)

    def test_empty_design_still_emits_valid_skeleton(self):
        cfg = ai_generate.ipam_to_topology_config_yaml({"format": "ipam", "fabric": []})
        self.assertIn('pattern: "spine"', cfg)
        self.assertIn("default:", cfg)

    def test_dotted_prefix_pattern_survives_yaml_load(self):
        ipam = {"format": "ipam", "subnets": [], "hosts": [], "fabric": [
            {"hostname": "pod1.leaf-01", "role": "leaf", "mgmt_ip": "10.0.0.1"},
            {"hostname": "pod1.leaf-02", "role": "leaf", "mgmt_ip": "10.0.0.2"},
        ]}
        cfg = ai_generate.ipam_to_topology_config_yaml(ipam)
        # '\.' alone is an invalid escape inside YAML double quotes: the
        # emitted scalar must carry the double-escaped '\\.' form.
        self.assertIn('pattern: "^pod1\\\\.leaf"', cfg)
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not available")
        loaded = yaml.safe_load(cfg)
        patterns = [c["pattern"] for c in loaded["device_categories"]]
        self.assertIn("^pod1\\.leaf", patterns)
        pattern = next(p for p in patterns if "pod1" in p)
        self.assertTrue(re.search(pattern, "pod1.leaf-01"))
        self.assertFalse(re.search(pattern, "pod1-leaf-01"))


class ValidateP2PTests(unittest.TestCase):
    def _validate(self, conns):
        return ai_generate.validate_p2p({"connections": conns, "warnings": []})

    def _kinds(self, report):
        return [i["kind"] for i in report["issues"]]

    def test_json_records_without_unique_spreadsheet_coordinates_are_distinct(self):
        for meta in ({}, {"sheet_name": "Sheet", "row_number": 2}):
            rows = [dict(meta, source_name="leaf", source_port="swp1",
                         dest_name=peer, dest_port="swp12") for peer in ("spine1", "spine2")]
            report = ai_generate.validate_p2p(ai_p2p.load_connections(rows))
            self.assertEqual(report["counts"]["duplicate_ports"], 1)
            issue = next(i for i in report["issues"] if i["kind"] == "duplicate-port")
            self.assertIn("record 1 and record 2", issue["message"])

    def test_unresolved_and_placeholder_ports_produce_no_duplicate_port(self):
        conns = [
            # unresolved record: its real-side port must not own swp5
            {"source_name": "LEAF-01", "source_port": "swp5",
             "dest_name": "tbd", "dest_port": "tbd",
             "connection_type": "oob", "network_type": "eth",
             "row_number": 2, "unresolved": True},
            {"source_name": "LEAF-01", "source_port": "swp5",
             "dest_name": "SPINE-01", "dest_port": "swp1",
             "connection_type": "oob", "network_type": "eth", "row_number": 3},
            # placeholder ports pass truthiness but are not cabled endpoints
            {"source_name": "LEAF-02", "source_port": "x",
             "dest_name": "SPINE-01", "dest_port": "swp2",
             "connection_type": "oob", "network_type": "eth", "row_number": 4},
            {"source_name": "LEAF-02", "source_port": "x",
             "dest_name": "SPINE-01", "dest_port": "swp3",
             "connection_type": "oob", "network_type": "eth", "row_number": 5},
        ]
        report = self._validate(conns)
        self.assertNotIn("duplicate-port", self._kinds(report))
        self.assertEqual(report["counts"]["duplicate_ports"], 0)
        self.assertEqual(report["counts"]["unresolved"], 1)

    def test_exact_duplicate_pair_reported_once_as_duplicate_record(self):
        base = {"source_name": "LEAF-01", "source_port": "swp10",
                "dest_name": "SPINE-01", "dest_port": "swp20",
                "connection_type": "oob", "network_type": "eth"}
        conns = [dict(base, row_number=2), dict(base, row_number=7)]
        report = self._validate(conns)
        self.assertEqual(self._kinds(report), ["duplicate-record"])
        self.assertEqual(report["counts"]["duplicate_records"], 1)
        self.assertEqual(report["counts"]["duplicate_ports"], 0)
        self.assertEqual(report["counts"]["resolved_links"], 1)

    def test_genuine_port_reuse_still_flagged(self):
        conns = [
            {"source_name": "LEAF-01", "source_port": "swp7",
             "dest_name": "SPINE-01", "dest_port": "swp1",
             "connection_type": "oob", "network_type": "eth", "row_number": 2},
            {"source_name": "LEAF-01", "source_port": "swp7",
             "dest_name": "SPINE-02", "dest_port": "swp1",
             "connection_type": "oob", "network_type": "eth", "row_number": 3},
        ]
        report = self._validate(conns)
        dup = [i for i in report["issues"] if i["kind"] == "duplicate-port"]
        self.assertEqual(len(dup), 1)
        self.assertEqual(dup[0]["device"], "LEAF-01")

    def test_breakout_conflict_between_whole_and_split_port(self):
        conns = [
            {"source_name": "LEAF-01", "source_port": "64",
             "dest_name": "SPINE-01", "dest_port": "1/1",
             "connection_type": "converged", "network_type": "eth",
             "row_number": 3},
            {"source_name": "LEAF-01", "source_port": "64/1",
             "dest_name": "SPINE-02", "dest_port": "1/1",
             "connection_type": "converged", "network_type": "eth",
             "row_number": 9},
        ]
        report = self._validate(conns)
        conflicts = [i for i in report["issues"] if i["kind"] == "breakout-conflict"]
        self.assertEqual(len(conflicts), 1)
        issue = conflicts[0]
        self.assertEqual(issue["severity"], "error")
        self.assertEqual(issue["device"], "LEAF-01")
        self.assertEqual(issue["port"], "swp64")
        self.assertIn("row 3", issue["message"])
        self.assertIn("row 9", issue["message"])
        self.assertIn("swp64s0", issue["message"])
        self.assertEqual(report["counts"]["breakout_conflicts"], 1)
        for order in (conns, conns[::-1]):
            with self.assertRaisesRegex(ValueError, "swp64.*breakout"):
                ai_generate.p2p_to_topology_dot(order, scope="sw-to-sw")
        # A cable excluded by the operator's scope cannot block this draft.
        conns[1]["network_type"] = "ib"
        self.assertEqual(ai_generate.p2p_to_topology_dot(conns, scope="sw-to-sw").count(' -- '), 1)
        conns[0]["source_port"] = "64/2"
        self.assertEqual(ai_generate.p2p_to_topology_dot(conns, scope="full").count(' -- '), 2)

    def test_issue_sort_is_numeric_with_unrowed_last(self):
        def self_loop(dev, row=None):
            rec = {"source_name": dev, "source_port": "swp1",
                   "dest_name": dev, "dest_port": "swp1",
                   "connection_type": "oob", "network_type": "eth"}
            if row is not None:
                rec["row_number"] = row
            return rec

        report = self._validate([self_loop("A", 10), self_loop("B", 9),
                                 self_loop("C")])
        rows = [i["row"] for i in report["issues"] if i["kind"] == "self-loop"]
        self.assertEqual(rows, [9, 10, "?"])


class DevicesYamlRoleTests(unittest.TestCase):
    def test_ipam_migrates_flat_ip_rows_without_losing_ssh_settings(self):
        import yaml
        text = ('defaults: {username: cumulus}\nsite: north\n'
                '192.0.2.1: {hostname: leaf-01, username: special} # retained\n'
                '"2001:db8::1": {hostname: leaf-02, username: operator}\n')
        ipam = {'fabric': [
            dict(hostname='leaf-01', role='leaf', mgmt_ip='192.0.2.11'),
            dict(hostname='leaf-02', role='leaf', mgmt_ip='2001:db8::11')]}
        result = ai_generate.ipam_to_devices_yaml(ipam, text)['yaml']
        loaded = yaml.safe_load(result)
        self.assertEqual(set(loaded), {'devices', 'site', 'defaults'})
        self.assertEqual(loaded['devices']['192.0.2.11']['username'], 'special')
        self.assertEqual(loaded['devices']['2001:db8::11']['username'], 'operator')
        self.assertIn('# retained', result)

    def _yaml(self, records):
        ipam = {"format": "ipam", "fabric": records, "subnets": [], "hosts": []}
        return ai_generate.ipam_to_devices_yaml(ipam)["yaml"]

    def test_design_role_column_is_preserved_verbatim(self):
        text = self._yaml([
            {"hostname": "tan-spine-01", "role": "tan_spine", "mgmt_ip": "172.31.44.1"},
            {"hostname": "oob-tor-1-1-01", "role": "oob_tor", "mgmt_ip": "172.31.44.27"},
        ])
        self.assertIn("tan-spine-01 @tan_spine", text)
        self.assertIn("oob-tor-1-1-01 @oob_tor", text)

    def test_missing_role_falls_back_to_canonical_vocabulary(self):
        text = self._yaml([
            {"hostname": "leaf-07", "role": "", "mgmt_ip": "10.0.0.7"},
        ])
        self.assertIn("leaf-07 @leaf", text)

    def test_role_text_is_sanitized_to_a_lowercase_token(self):
        text = self._yaml([
            {"hostname": "spine-x", "role": "Tan Spine (row 3)!", "mgmt_ip": "10.0.0.1"},
        ])
        self.assertIn("spine-x @tan_spine_row_3", text)

    def test_dotted_roles_are_distinct_in_the_design_and_ansible_inventory(self):
        rows = [{"hostname": "leaf-a", "role": "Leaf.Pod1", "mgmt_ip": "10.0.0.1"},
                {"hostname": "leaf-b", "role": "leafpod1", "mgmt_ip": "10.0.0.2"}]
        roles = ai_generate.ansible_inventory_roles("[leaf.pod1]\nleaf-a\n[leafpod1]\nleaf-b\n")
        self.assertEqual(roles, {"leaf-a": "leaf.pod1", "leaf-b": "leafpod1"})
        for groups in (None, roles):
            output = ai_generate.ipam_to_devices_yaml({"fabric": rows}, roles=groups)["yaml"]
            self.assertIn("leaf-a @leaf.pod1", output)
            self.assertIn("leaf-b @leafpod1", output)
        rows[0]["role"] = "leaf+pod1"
        with self.assertRaisesRegex(ValueError, "Conflicting role labels"):
            self._yaml(rows)

    def test_a_space_in_a_role_is_the_underscore_of_its_ansible_group(self):
        rows = [{"hostname": f"tan-leaf-0{i}", "role": role, "mgmt_ip": f"10.0.0.{i}"}
                for i, role in enumerate(("TAN Leaf", "tan_leaf", "Tan  leaf"), 1)]
        for roles in (None, ai_generate.ansible_inventory_roles("[tan_leaf]\ntan-leaf-01\n")):
            output = ai_generate.ipam_to_devices_yaml({"fabric": rows}, roles=roles)["yaml"]
            self.assertEqual(output.count("@tan_leaf"), 3)

    def test_a_sheet_without_a_role_column_does_not_contradict_the_design_role(self):
        given = {"hostname": "sw-01", "role": "Tan Leaf", "mgmt_ip": "10.0.0.1"}
        for bare in ({"hostname": "sw-01", "mgmt_ip": "10.0.0.1"},
                     {"hostname": "SW-01.", "role": "", "mgmt_ip": "10.0.0.1", "asn": 65001}):
            for rows in ([given, bare], [bare, given]):
                result = ai_generate.ipam_to_devices_yaml({"fabric": rows})
                self.assertIn("@tan_leaf", result["yaml"])
                self.assertEqual((result["roles"]["devices"], result["skipped"]), (1, []))
        named = {"hostname": "leaf-01", "mgmt_ip": "10.0.0.2"}      # its name alone says leaf
        for rows in ([dict(named, role="tan_leaf"), named], [named, dict(named, role="tan_leaf")]):
            self.assertIn("leaf-01 @tan_leaf", self._yaml(rows))
        with self.assertRaisesRegex(ValueError, "Conflicting roles for leaf-01"):
            self._yaml([dict(named, role="tan_leaf"), dict(named, role="Leaf")])

    def test_dns_root_dot_preserves_operational_settings_and_diff_in_both_orders(self):
        existing = "devices:\n  192.0.2.1: {hostname: leaf-01, username: special, role: leaf}\n"
        plain = {"hostname": "leaf-01", "role": "leaf", "mgmt_ip": "192.0.2.1"}
        dotted = dict(plain, hostname="LEAF-01.")
        for rows in ([dotted], [dotted, plain], [plain, dotted]):
            result = ai_generate.ipam_to_devices_yaml({"fabric": rows}, existing_yaml=existing)
            self.assertIn("username: special", result["yaml"])
            self.assertEqual(result["diff"], {"added": [], "removed": [], "changed": []})
            self.assertEqual(result["roles"]["devices"], 1)

    def test_capitalized_role_normalized_for_sort_and_diff(self):
        ipam = {"format": "ipam", "subnets": [], "hosts": [], "fabric": [
            {"hostname": "spine-01", "role": "Spine", "mgmt_ip": "10.0.0.9"},
            {"hostname": "leaf-01", "role": "Leaf", "mgmt_ip": "10.0.0.2"},
        ]}
        existing = ("devices:\n"
                    "  10.0.0.9: spine-01 @spine\n"
                    "  10.0.0.2: leaf-01 @leaf\n")
        result = ai_generate.ipam_to_devices_yaml(ipam, existing_yaml=existing)
        self.assertIn("spine-01 @spine", result["yaml"])
        # canonical role buckets apply: spine sorts above leaf despite the
        # higher management IP
        self.assertLess(result["yaml"].index("spine-01"),
                        result["yaml"].index("leaf-01"))
        # case-only role differences must not mark every device changed
        self.assertEqual(result["diff"]["changed"], [])
        self.assertEqual(result["diff"]["added"], [])

    def test_non_switch_records_stay_filtered(self):
        result = ai_generate.ipam_to_devices_yaml({
            "format": "ipam", "subnets": [], "hosts": [],
            "fabric": [
                {"hostname": "gb300-1-1-dgx-01", "role": "DGX", "mgmt_ip": "10.0.1.1"},
                {"hostname": "pdu-a1", "role": "pdu", "mgmt_ip": "10.0.1.2"},
            ],
        })
        self.assertNotIn("dgx", result["yaml"])
        self.assertEqual(sorted(result["skipped"]), ["gb300-1-1-dgx-01", "pdu-a1"])

    def test_quoted_and_scoped_ipv6_do_not_disappear_from_existing_devices_diff(self):
        existing = (
            "defaults:\n"
            "  # Keep the configured collection account.\n"
            "  username: admin\n\n"
            "devices:\n"
            "  \"2001:0DB8:0:0:0:0:0:10\": spine-01 @spine\n"
            "  'fe80::1%eth0':\n"
            "    hostname: leaf-01\n"
            "    role: leaf\n"
            "  fe80::1%eth1: leaf-02 @leaf\n"
            "  192.0.2.10: leaf-03 @leaf\n"
        )
        ipam = {"fabric": [
            {"hostname": "spine-01", "role": "spine", "mgmt_ip": "2001:db8::10"},
            {"hostname": "leaf-01", "role": "leaf", "mgmt_ip": "FE80:0:0:0:0:0:0:1%eth0"},
            {"hostname": "leaf-02", "role": "leaf", "mgmt_ip": "fe80::1%eth1"},
            {"hostname": "leaf-03", "role": "leaf", "mgmt_ip": "192.0.2.10"},
        ]}
        result = ai_generate.ipam_to_devices_yaml(ipam, existing_yaml=existing)
        self.assertEqual(result["diff"], {"added": [], "removed": [], "changed": []})
        self.assertIn("  # Keep the configured collection account.\n  username: admin\n", result["yaml"])
        self.assertIn('  "2001:db8::10": spine-01 @spine', result["yaml"])
        self.assertIn('  "fe80::1%eth0": leaf-01 @leaf', result["yaml"])
        self.assertIn("  192.0.2.10: leaf-03 @leaf", result["yaml"])
        # Generated IPv6 keys round-trip through the same existing-file reader.
        again = ai_generate.ipam_to_devices_yaml(ipam, existing_yaml=result["yaml"])
        self.assertEqual(again["diff"], {"added": [], "removed": [], "changed": []})

    def test_removed_quoted_ipv6_is_visible_in_diff(self):
        result = ai_generate.ipam_to_devices_yaml(
            {"fabric": []}, existing_yaml='devices:\n  "2001:db8::1": spine-01 @spine\n')
        self.assertEqual(result["diff"]["removed"], [
            {"ip": "2001:db8::1", "hostname": "spine-01", "role": "spine"},
        ])


class DeviceRoleSourceTests(unittest.TestCase):
    """The role of a device in devices.yaml: its group in the Ansible
    inventory, else the Role of the IPAM design, else what its name tells."""

    INVENTORY = """\
        stray-01
        [local]
        localhost ansible_connection=local

        [ns_leaf]
        ns-leaf-01
        ns-leaf-02:2222 ansible_user=admin   # a port and a variable
        NS-Leaf-03.example.com

        [ns_spine]
        ns-spine-[01:02]

        ; a host of two groups has no one role
        [pair_a]
        shared-01
        [pair_b]
        shared-01

        [all_leaf:children]
        ns_leaf

        [ns_leaf:vars]
        ansible_group_priority=10
        ns-leaf-09=not-a-host

        [not a role]
        odd-01

        [all]
        ns-leaf-08
        """

    def roles(self):
        import textwrap
        return ai_generate.ansible_inventory_roles(textwrap.dedent(self.INVENTORY))

    def test_numeric_collector_hostname_keeps_extended_ssh_account(self):
        import yaml
        for source, name in [("0", "0"), ("0123", "83"), ('"0123"', "0123")]:
            existing = f"devices:\n  192.0.2.1: {{hostname: {source}, role: leaf, username: ops}}\n"
            design = {"fabric":[{"hostname":name, "role":"leaf", "mgmt_ip":"192.0.2.1"}]}
            draft = ai_generate.ipam_to_devices_yaml(design, existing_yaml=existing)
            device = yaml.safe_load(draft["yaml"])["devices"]["192.0.2.1"]
            self.assertEqual((device['hostname'],device['username']), (name,"ops"))
            self.assertFalse(any(draft["diff"].values()))

    def test_leading_host_range_does_not_end_the_group(self):
        roles = ai_generate.ansible_inventory_roles("[compute_p1_leaf] # east\n[a:c]-leaf\nleaf4")
        self.assertEqual(roles, {name:"compute_p1_leaf" for name in ("a-leaf", "b-leaf", "c-leaf", "leaf4")})

    def test_the_group_that_lists_a_host_is_its_role(self):
        roles = self.roles()
        self.assertEqual([roles.get(name) for name in ("ns-leaf-01", "ns-leaf-02", "ns-leaf-03",
                                                       "ns-spine-01", "ns-spine-02")],
                         ["ns_leaf", "ns_leaf", "ns_leaf", "ns_spine", "ns_spine"])
        # A group of groups, variables, [all] and a host before any group name no role.
        for name in ("ns_leaf", "ns-leaf-08", "ns-leaf-09", "ns-leaf-09=not-a-host", "stray-01", "odd-01",
                     "ansible_group_priority=10"):
            self.assertNotIn(name, roles)
        self.assertNotIn("shared-01", roles)
        self.assertEqual(ai_generate.ansible_inventory_roles(""), {})
        self.assertEqual(ai_generate.ansible_inventory_roles(None), {})

    def test_inventory_decodes_quoted_names_before_reading_the_port(self):
        for token in ("leaf-01.east.example", '"leaf-01.east.example"', "'leaf-01.east.example':2222"):
            roles = ai_generate.ansible_inventory_roles(
                "[east_leaf]\n%s ansible_host=192.0.2.1 # east\n[west_leaf]\nleaf-01.west.example\n" % token)
            result = ai_generate.ipam_to_devices_yaml(self.TWO_SITES, roles=roles)
            self.assertIn("leaf-01.east.example @east_leaf", result["yaml"])
            self.assertIn("leaf-01.west.example @west_leaf", result["yaml"])
            self.assertEqual(result["roles"]["from_inventory"], 2)

    def test_inventory_respects_descending_ranges_and_ignores_broken_quotes(self):
        roles = ai_generate.ansible_inventory_roles(
            '[worker]\n"leaf03.dc1\n"leaf[20:1:-3].dc1":2222\n"leaf#01.dc1" # primary\n')
        self.assertIn("leaf17.dc1", roles)
        self.assertIn("leaf#01.dc1", roles)
        self.assertNotIn("leaf19.dc1", roles)
        self.assertNotIn("leaf03.dc1", roles)
        self.assertEqual(ai_generate.ansible_inventory_roles("[worker]\nleaf[1:1000000000]\n"), {})

    def test_host_ranges_are_read_as_ansible_reads_them(self):
        cases = {
            "leaf[01:03]": ["leaf01", "leaf02", "leaf03"],
            "leaf[8:10]": ["leaf8", "leaf9", "leaf10"],
            "leaf[1:9:4]": ["leaf1", "leaf5", "leaf9"],
            "r[1:2]-sw[a:b]": ["r1-swa", "r1-swb", "r2-swa", "r2-swb"],
            "plain": ["plain"],
            "leaf[01:": None, "leaf[a:10]": None, "leaf[1:2:0]": None,
        }
        for pattern, hosts in cases.items():
            with self.subTest(pattern=pattern):
                self.assertEqual(ai_generate._host_range(pattern), hosts)

    def design(self):
        return {"format": "ipam", "fabric": [
            {"hostname": "ns-leaf-01", "role": "tan_leaf", "mgmt_ip": "192.0.2.11"},
            {"hostname": "ns-spine-01", "role": "tan_spine", "mgmt_ip": "192.0.2.21"},
            {"hostname": "ext-fw-01", "role": "external_fw", "mgmt_ip": "192.0.2.31"},
            {"hostname": "oob-leaf-01", "role": "", "mgmt_ip": "192.0.2.41"},
            {"hostname": "dgx-01", "role": "dgx", "mgmt_ip": "192.0.2.51"},
        ]}

    def test_the_inventory_first_then_the_design_then_the_name(self):
        result = ai_generate.ipam_to_devices_yaml(self.design(), roles=self.roles())
        self.assertIn("192.0.2.11: ns-leaf-01 @ns_leaf\n", result["yaml"])
        self.assertIn("192.0.2.21: ns-spine-01 @ns_spine\n", result["yaml"])
        # Not in the inventory: the Role of the design.
        self.assertIn("192.0.2.31: ext-fw-01 @external_fw\n", result["yaml"])
        # No Role in the design either: what the name tells.
        self.assertIn("192.0.2.41: oob-leaf-01 @leaf\n", result["yaml"])
        self.assertEqual(result["roles"], {"devices": 4, "from_inventory": 2, "renamed": [
            {"hostname": "ns-leaf-01", "role": "ns_leaf", "ipam": "tan_leaf"},
            {"hostname": "ns-spine-01", "role": "ns_spine", "ipam": "tan_spine"}]})

    def test_the_inventory_names_a_role_and_adds_no_device(self):
        # dgx-01 is no switch whatever group lists it; a host of the inventory
        # that the design does not hold has no address to be added with.
        roles = dict(self.roles(), **{"dgx-01": "compute", "ghost-01": "ns_leaf"})
        result = ai_generate.ipam_to_devices_yaml(self.design(), roles=roles)
        self.assertEqual(result["skipped"], ["dgx-01"])
        self.assertNotIn("dgx-01", result["yaml"])
        self.assertNotIn("ghost-01", result["yaml"])

    def test_without_an_inventory_the_design_decides(self):
        for roles in (None, {}):
            with self.subTest(roles=roles):
                result = ai_generate.ipam_to_devices_yaml(self.design(), roles=roles)
                self.assertIn("192.0.2.11: ns-leaf-01 @tan_leaf\n", result["yaml"])
                self.assertEqual(result["roles"], {"devices": 4, "from_inventory": 0, "renamed": []})

    def test_a_file_that_has_the_roles_of_the_inventory_is_left_as_it_is(self):
        existing = ("devices:\n  192.0.2.11: ns-leaf-01 @ns_leaf\n  192.0.2.21: ns-spine-01 @ns_spine\n"
                    "  192.0.2.31: ext-fw-01 @external_fw\n  192.0.2.41: oob-leaf-01 @leaf\n")
        with_inventory = ai_generate.ipam_to_devices_yaml(self.design(), existing_yaml=existing, roles=self.roles())
        self.assertEqual(with_inventory["diff"], {"added": [], "removed": [], "changed": []})
        from_design = ai_generate.ipam_to_devices_yaml(self.design(), existing_yaml=existing)
        self.assertEqual([item["hostname"] for item in from_design["diff"]["changed"]], ["ns-leaf-01", "ns-spine-01"])

    def test_the_design_label_and_the_full_name_find_the_device(self):
        design = {"fabric": [{"hostname": "ns-leaf-03.example.com", "role": "tan_leaf", "mgmt_ip": "192.0.2.13"},
                             {"hostname": "sw-17", "device": "NS-SPINE-02", "role": "tan_spine",
                              "mgmt_ip": "192.0.2.22"}]}
        result = ai_generate.ipam_to_devices_yaml(design, roles=self.roles())
        self.assertIn("ns-leaf-03.example.com @ns_leaf", result["yaml"])
        self.assertIn("sw-17 @ns_spine", result["yaml"])

    TWO_SITES = {"fabric": [{"hostname": "leaf-01.east.example", "role": "leaf", "mgmt_ip": "192.0.2.1"},
                            {"hostname": "leaf-01.west.example", "role": "leaf", "mgmt_ip": "192.0.2.2"}]}

    def test_a_device_does_not_take_the_role_of_another_with_its_short_name(self):
        # The inventory holds the east switch only: leaf-01.west.example is not in it.
        roles = ai_generate.ansible_inventory_roles("[east_leaf]\nleaf-01.east.example\n")
        result = ai_generate.ipam_to_devices_yaml(self.TWO_SITES, roles=roles)
        self.assertIn("192.0.2.1: leaf-01.east.example @east_leaf\n", result["yaml"])
        self.assertIn("192.0.2.2: leaf-01.west.example @leaf\n", result["yaml"])
        self.assertEqual(result["roles"], {"devices": 2, "from_inventory": 1, "renamed": [
            {"hostname": "leaf-01.east.example", "role": "east_leaf", "ipam": "leaf"}]})
        # Two full names that differ are two devices, also where the design holds one of them.
        alone = ai_generate.ipam_to_devices_yaml({"fabric": self.TWO_SITES["fabric"][1:]}, roles=roles)
        self.assertIn("192.0.2.2: leaf-01.west.example @leaf\n", alone["yaml"])
        self.assertEqual(alone["roles"]["from_inventory"], 0)
        # A third switch of the name that the inventory does not hold.
        roles = ai_generate.ansible_inventory_roles("[dc_leaf]\nleaf-01.east.example\nleaf-01.west.example\n")
        design = {"fabric": self.TWO_SITES["fabric"] + [
            {"hostname": "leaf-01.lab.example", "role": "lab_leaf", "mgmt_ip": "192.0.2.3"}]}
        result = ai_generate.ipam_to_devices_yaml(design, roles=roles)
        self.assertIn("leaf-01.east.example @dc_leaf\n", result["yaml"])
        self.assertIn("leaf-01.west.example @dc_leaf\n", result["yaml"])
        self.assertIn("leaf-01.lab.example @lab_leaf\n", result["yaml"])
        self.assertEqual(result["roles"]["from_inventory"], 2)

    def test_a_short_name_that_two_switches_of_the_design_have_names_neither(self):
        roles = ai_generate.ansible_inventory_roles("[east_leaf]\nleaf-01\n")
        result = ai_generate.ipam_to_devices_yaml(self.TWO_SITES, roles=roles)
        self.assertIn("leaf-01.east.example @leaf\n", result["yaml"])
        self.assertIn("leaf-01.west.example @leaf\n", result["yaml"])
        self.assertEqual(result["roles"], {"devices": 2, "from_inventory": 0, "renamed": []})
        # A shared Device column in the workbook gives no more information.
        labelled = {"fabric": [dict(row, device="leaf-01") for row in self.TWO_SITES["fabric"]]}
        self.assertEqual(ai_generate.ipam_to_devices_yaml(labelled, roles=roles), result)
        # The switch that has the name of the inventory as its own takes the role.
        design = {"fabric": [dict(self.TWO_SITES["fabric"][0], hostname="leaf-01"), self.TWO_SITES["fabric"][1]]}
        result = ai_generate.ipam_to_devices_yaml(design, roles=roles)
        self.assertIn("192.0.2.1: leaf-01 @east_leaf\n", result["yaml"])
        self.assertIn("192.0.2.2: leaf-01.west.example @leaf\n", result["yaml"])
        # A device that is no switch is not one the name could mean.
        roles = ai_generate.ansible_inventory_roles("[east_leaf]\nrk1-a\n")
        design = {"fabric": [{"hostname": "rk1-a.east.example", "role": "leaf", "mgmt_ip": "192.0.2.1"},
                             {"hostname": "rk1-a.pwr.example", "role": "pdu", "mgmt_ip": "192.0.2.9"}]}
        result = ai_generate.ipam_to_devices_yaml(design, roles=roles)
        self.assertEqual(result["skipped"], ["rk1-a.pwr.example"])
        self.assertIn("192.0.2.1: rk1-a.east.example @east_leaf\n", result["yaml"])

    def test_an_explicit_short_name_does_not_inherit_the_full_names_group(self):
        roles = ai_generate.ansible_inventory_roles(
            "[east_leaf]\nleaf-01\n[west_leaf]\nleaf-01.west.example\n")
        design = {"fabric": [dict(self.TWO_SITES["fabric"][0], hostname="leaf-01"),
                             self.TWO_SITES["fabric"][1]]}
        result = ai_generate.ipam_to_devices_yaml(design, roles=roles)
        self.assertIn("leaf-01 @east_leaf\n", result["yaml"])
        self.assertIn("leaf-01.west.example @west_leaf\n", result["yaml"])
        self.assertEqual(result["roles"]["from_inventory"], 2)

    def test_the_full_names_decide_where_the_inventory_lists_them(self):
        roles = ai_generate.ansible_inventory_roles(
            "[east_leaf]\nleaf-01.east.example\n[west_leaf]\nleaf-01.west.example\n")
        result = ai_generate.ipam_to_devices_yaml(self.TWO_SITES, roles=roles)
        self.assertIn("leaf-01.east.example @east_leaf\n", result["yaml"])
        self.assertIn("leaf-01.west.example @west_leaf\n", result["yaml"])
        self.assertEqual(result["roles"]["from_inventory"], 2)

    def test_a_full_name_of_the_inventory_finds_the_short_name_of_the_design(self):
        roles = ai_generate.ansible_inventory_roles("[east_leaf]\nleaf-01.east.example\n")
        design = {"fabric": [{"hostname": "leaf-01", "role": "leaf", "mgmt_ip": "192.0.2.1"},
                             {"hostname": "sw-21", "device": "LEAF-02", "role": "leaf", "mgmt_ip": "192.0.2.2"}]}
        result = ai_generate.ipam_to_devices_yaml(design, roles=dict(roles, **{"leaf-02": "east_leaf"}))
        self.assertIn("192.0.2.1: leaf-01 @east_leaf\n", result["yaml"])
        self.assertIn("192.0.2.2: sw-21 @east_leaf\n", result["yaml"])


if __name__ == "__main__":
    unittest.main()
