#!/usr/bin/env python3
"""The topology_config.yaml draft of the Inventory page follows the design.

The cabling of the P2P design says which switch families are one fabric and
in which row each sits. Every fabric gets a layer range of its own, so that
Topology v2 draws it as a block; the planes of a fabric share their layers
and are its pods; the servers sit below the fabric they are cabled to.

The design below is made up: an OOB network, a front-end fabric with a way
out, and a back-end fabric of two planes that share their GPU nodes.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "html"))

import ai_generate  # noqa: E402
import setup_safety  # noqa: E402


def _generator():
    spec = importlib.util.spec_from_file_location("nfa_generate_topology", ROOT / "nfa" / "generate_topology.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def names(prefix, count):
    return ["%s-%02d" % (prefix, number) for number in range(1, count + 1)]


class Design:
    """Switch families (name prefix -> role, count) and the cables between devices."""

    def __init__(self):
        self.families = []
        self.cables = []
        self.power = []

    def switches(self, prefix, role, count):
        self.families.append((prefix, role, count))
        return names(prefix, count)

    def mesh(self, lower, upper, each=1):
        for a in lower:
            for b in upper:
                for _ in range(each):
                    self.cables.append((a, b))

    def ipam(self):
        fabric = []
        for prefix, role, count in self.families:
            for name in names(prefix, count):
                fabric.append({"hostname": name, "role": role, "mgmt_ip": "192.0.2.%d" % (len(fabric) + 1)})
        return {"format": "ipam", "subnets": [], "hosts": [], "fabric": fabric}

    def p2p(self):
        ports = {}
        records = []
        for a, b in self.cables + self.power:
            ports[a] = ports.get(a, 0) + 1
            ports[b] = ports.get(b, 0) + 1
            records.append({"source_name": a, "source_port": "swp%d" % ports[a],
                            "dest_name": b, "dest_port": "swp%d" % ports[b],
                            "connection_type": "x" if len(records) < len(self.cables) else "power",
                            "network_type": "eth", "unresolved": False})
        return records

    def draft(self, cabling=True, **more):
        return ai_generate.ipam_to_topology_config_yaml(self.ipam(), p2p=self.p2p() if cabling else None, **more)

    def devices(self):
        listed = [name for prefix, _, count in self.families for name in names(prefix, count)]
        return sorted(set(listed) | set(name for cable in self.cables for name in cable))


def site():
    design = Design()
    oob_spine = design.switches("oob-spine", "oob_spine", 2)
    oob_leaf = design.switches("oob-leaf", "oob_leaf", 4)
    oob_tor = design.switches("oob-tor", "oob_tor", 2)
    design.switches("mgmt-sw", "oob_switch", 1)
    firewall = design.switches("edge-fw", "external_fw", 1)
    border = design.switches("fe-border", "fe_border", 2)
    sspine = design.switches("fe-sspine", "fe_super_spine", 2)
    spine = design.switches("fe-spine", "fe_spine", 2)
    leaf = design.switches("fe-leaf", "fe_leaf", 4)
    planes = []
    for plane in ("p1", "p2"):
        plane_spine = design.switches("be-%s-spine" % plane, "be_%s_spine" % plane, 2)
        plane_leaf = design.switches("be-%s-leaf" % plane, "be_%s_leaf" % plane, 4)
        design.mesh(plane_leaf, plane_spine)
        planes.append(plane_leaf)
    design.mesh(oob_leaf, oob_spine)
    design.mesh(oob_tor, oob_spine)
    design.mesh(border, oob_spine)  # the OOB network's way out
    design.mesh(firewall, border)
    design.mesh(border, sspine)
    design.mesh(spine, sspine)
    design.mesh(leaf, spine)
    design.mesh(names("cpu-node", 4), leaf[:2])
    design.mesh(names("nas", 2), leaf[2:])
    for node in names("gpu-node", 8):
        for plane_leaf in planes:
            design.mesh([node], plane_leaf[:2], each=2)
        design.mesh([node], leaf[:1])
    return design


def categories(text):
    return dict((entry["pattern"], entry) for entry in yaml.safe_load(text)["device_categories"])


class FabricLayersTest(unittest.TestCase):
    def setUp(self):
        self.design = site()
        self.text = self.design.draft()
        self.found = categories(self.text)

    def layers(self, *patterns):
        return [self.found[pattern]["layer"] for pattern in patterns]

    def test_the_draft_is_a_file_setup_accepts(self):
        setup_safety.validate_topology_config(self.text)
        self.assertEqual(yaml.safe_load(self.text)["topology"], "minimal")

    def test_each_fabric_has_a_layer_range_of_its_own(self):
        self.assertEqual(self.layers("^oob-spine", "^oob-leaf", "^oob-tor"), [1, 2, 2])
        self.assertEqual(self.layers("^edge-fw", "^fe-border", "^fe-sspine", "^fe-spine", "^fe-leaf"),
                         [11, 12, 13, 14, 15])
        self.assertEqual(self.layers("^be-p1-spine", "^be-p1-leaf"), [21, 22])
        self.assertEqual(yaml.safe_load(self.text)["default"], {"layer": 30, "icon": "host"})

    def test_the_planes_of_a_fabric_share_their_layers_and_are_its_pods(self):
        self.assertEqual(self.layers("^be-p1-spine", "^be-p2-spine", "^be-p1-leaf", "^be-p2-leaf"),
                         [21, 21, 22, 22])
        self.assertEqual([self.found[pattern]["group"] for pattern in
                          ("^be-p1-spine", "^be-p1-leaf", "^be-p2-spine", "^be-p2-leaf")],
                         ["be/be-p1", "be/be-p1", "be/be-p2", "be/be-p2"])
        self.assertEqual(self.found["^fe-spine"]["group"], "fe")
        self.assertEqual(self.found["^oob-tor"]["group"], "oob")

    def test_the_cabling_decides_the_rows(self):
        # Leaves and ToRs both hang off the OOB spines: one row below them.
        self.assertLess(self.found["^oob-spine"]["layer"], self.found["^oob-leaf"]["layer"])
        self.assertEqual(self.found["^oob-leaf"]["layer"], self.found["^oob-tor"]["layer"])
        # The uplink of the OOB network to the border does not make it part of that fabric.
        self.assertEqual(self.found["^fe-border"]["group"], "fe")

    def test_a_switch_whose_name_and_cabling_say_nothing_joins_the_bottom_row(self):
        self.assertEqual(self.found["^mgmt-sw"]["layer"], self.found["^oob-tor"]["layer"])
        self.assertEqual(self.found["^mgmt-sw"]["group"], "oob")

    def test_the_firewall_and_the_border_are_on_top_of_their_fabric(self):
        self.assertEqual(self.found["^edge-fw"]["icon"], "firewall")
        self.assertEqual(self.found["^fe-border"]["icon"], "router")
        self.assertEqual(self.found["^edge-fw"]["group"], "fe")

    def test_servers_sit_below_the_fabric_most_of_their_cables_go_to(self):
        # A GPU node has eight cables to the back-end planes and one to the front end.
        self.assertEqual(self.found["^gpu-node"], {"pattern": "^gpu-node", "layer": 23, "icon": "server",
                                                   "group": "be"})
        self.assertEqual(self.layers("^cpu-node", "^nas"), [16, 16])
        self.assertEqual(self.found["^nas"]["group"], "fe")
        self.assertNotIn("special_rules", yaml.safe_load(self.text))

    def test_a_server_whose_name_begins_with_the_code_of_its_site(self):
        # The first word was "mx", too short for a pattern: all of them fell to the layer of unknown hosts.
        design = site()
        design.mesh(names("mx-gpu", 4), names("be-p1-leaf", 2))
        found = categories(design.draft())
        self.assertEqual(found["^mx-gpu"], {"pattern": "^mx-gpu", "layer": 23, "icon": "server", "group": "be"})

    def test_the_cable_of_a_bmc_does_not_draw_a_server_above_its_leaf(self):
        design = site()
        design.mesh(names("login", 3), names("oob-tor", 1))     # the OOB plane is the first one
        design.mesh(names("login", 3), names("fe-leaf", 1))
        found = categories(design.draft())
        self.assertEqual((found["^login"]["group"], found["^login"]["layer"]), ("fe", found["^cpu-node"]["layer"]))

    def test_a_leaf_without_servers_in_the_design_is_no_top_row(self):
        design = site()
        design.mesh(design.switches("fe-svc-leaf", "fe_service_leaf", 2), names("fe-spine", 2))
        found = categories(design.draft())
        self.assertEqual(found["^fe-svc-leaf"]["layer"], found["^fe-leaf"]["layer"])

    def test_a_firewall_on_the_leaves_is_an_endpoint_below_them(self):
        design = site()
        design.mesh(design.switches("svc-fw", "service_firewall", 2), names("fe-leaf", 2))
        found = categories(design.draft())
        self.assertGreater(found["^svc-fw"]["layer"], found["^fe-leaf"]["layer"])
        self.assertEqual(found["^edge-fw"]["layer"], 11)

    def test_a_power_cable_is_no_cable_of_the_fabric(self):
        # Two PSU cables on every switch: the border has as many of them as uplinks.
        design = site()
        for prefix, _, count in design.families:
            for switch in names(prefix, count):
                design.power += [(switch, "pdu-a-01"), (switch, "pdu-b-01")]
        self.assertEqual(design.draft(), self.text)
        self.assertNotIn("pdu", design.draft())
        # One spine, two leaves and one cable from the spine to a PDU.
        small = Design()
        small.mesh(small.switches("leaf", "leaf", 2), small.switches("spine", "spine", 1))
        small.power.append(("spine-01", "pdu-01"))
        self.assertEqual([(entry["pattern"], entry["layer"]) for entry in
                          yaml.safe_load(small.draft())["device_categories"]], [("^spine", 1), ("^leaf", 2)])

    def test_servers_of_one_name_sit_below_the_fabric_each_is_cabled_to(self):
        # server-fe-* have their cables on the front end, server-be-* on the back end.
        design = site()
        design.mesh(names("server-fe", 2), names("fe-leaf", 2))
        design.mesh(names("server-be", 2), names("be-p1-leaf", 2))
        found = categories(design.draft())
        self.assertNotIn("^server", found)
        self.assertEqual(found["^server-fe"], {"pattern": "^server-fe", "layer": 16, "icon": "server", "group": "fe"})
        self.assertEqual(found["^server-be"], {"pattern": "^server-be", "layer": 23, "icon": "server", "group": "be"})
        # The others are where they were.
        for pattern, entry in self.found.items():
            self.assertEqual(found[pattern], entry)

    def test_servers_that_no_prefix_tells_apart_are_listed_by_name(self):
        # srv-01 and srv-02 on the front end, srv-03 to srv-08 on the back end.
        design = site()
        design.mesh(names("srv", 2), names("fe-leaf", 2))
        design.mesh(names("srv", 8)[2:], names("be-p1-leaf", 2))
        text = design.draft()
        setup_safety.validate_topology_config(text)
        config = yaml.safe_load(text)
        found = categories(text)
        self.assertEqual(found["^(?:srv-01|srv-02)$"]["layer"], 16)
        self.assertEqual(found["^srv"]["layer"], 23)
        # The first match wins: the names come before the prefix.
        self.assertLess(text.index('"^(?:srv-01|srv-02)$"'), text.index('"^srv"'))
        generator = _generator()
        self.assertEqual([generator.categorize_device(name, config) for name in ("srv-01", "srv-02", "srv-03", "srv-08")],
                         [(16, "server"), (16, "server"), (23, "server"), (23, "server")])
        self.assertEqual([generator.device_group(name, config) for name in ("srv-02", "srv-03")], ["fe", "be"])

    def test_a_stagger_rule_takes_no_server_of_another_fabric(self):
        generator = _generator()
        # dgx-01 to dgx-20 on the back end; a rule for dgx-* is read before every category.
        design = site()
        design.mesh(names("dgx", 20), names("be-p1-leaf", 2))
        design.mesh(["dgx-head-01"], names("fe-leaf", 2))
        config = yaml.safe_load(design.draft())
        self.assertEqual(config["special_rules"], [
            {"pattern": "^dgx-\\d+", "type": "stagger", "number_regex": "^dgx-(\\d+)", "layer": 23, "icon": "server"}])
        self.assertEqual(generator.categorize_device("dgx-head-01", config), (16, "server"))
        self.assertEqual(generator.categorize_device("dgx-07", config), (23, "server"))
        # dgx-21 on the front end: no pattern tells it from the twenty, the rule names them.
        design = site()
        design.mesh(names("dgx", 20), names("be-p1-leaf", 2))
        design.mesh(["dgx-21"], names("fe-leaf", 2))
        text = design.draft()
        setup_safety.validate_topology_config(text)
        config = yaml.safe_load(text)
        self.assertEqual([rule["layer"] for rule in config["special_rules"]], [23])
        self.assertTrue(config["special_rules"][0]["pattern"].startswith("^(?:dgx-01|dgx-02|"))
        self.assertEqual(generator.categorize_device("dgx-21", config), (16, "server"))
        self.assertIsNone(generator.stagger_row_for("dgx-21", config))
        self.assertEqual(generator.categorize_device("dgx-07", config), (23, "server"))
        self.assertEqual((generator.stagger_row_for("dgx-07", config), generator.stagger_row_for("dgx-08", config)), (0, 1))

    def test_without_cabling_the_names_give_the_rows(self):
        found = categories(self.design.draft(cabling=False))
        self.assertEqual([found[pattern]["layer"] for pattern in ("^oob-spine", "^oob-leaf", "^oob-tor")],
                         [1, 2, 3])
        rows = [found[pattern]["layer"] for pattern in
                ("^edge-fw", "^fe-border", "^fe-sspine", "^fe-spine", "^be-p1-spine", "^fe-leaf", "^be-p2-leaf")]
        self.assertEqual(rows, [11, 12, 13, 14, 14, 15, 15])
        self.assertFalse(any(pattern.startswith("^gpu") for pattern in found))


def two_fabrics(spine_role, leaf_role, per_fabric=False, oob=False):
    """A front end and a back end that share no cable; GPU nodes on both."""
    design = Design()
    for fabric in ("fe", "be"):
        spine = design.switches(fabric + "-spine", "%s_%s" % (fabric, spine_role) if per_fabric else spine_role, 2)
        leaf = design.switches(fabric + "-leaf", "%s_%s" % (fabric, leaf_role) if per_fabric else leaf_role, 4)
        design.mesh(leaf, spine)
        design.mesh(names(fabric + "cpu", 2), leaf[2:])
        design.mesh(names("gpu", 4), leaf[:1], each=1 if fabric == "fe" else 4)
    if oob:
        oob_leaf = design.switches("oob-leaf", "oob_%s" % leaf_role if per_fabric else leaf_role, 2)
        design.mesh(oob_leaf, design.switches("oob-spine", "oob_%s" % spine_role if per_fabric else spine_role, 2))
        # The eth0 of every switch of the fabrics is on an OOB leaf.
        for prefix in ("fe-spine", "fe-leaf", "be-spine", "be-leaf"):
            design.mesh(names(prefix, 2), oob_leaf[:1])
    return design


class SameRolesTest(unittest.TestCase):
    """Fabrics whose switches have the same roles: the cabling tells them apart."""

    def test_two_fabrics_with_the_same_roles_have_a_layer_range_each(self):
        found = categories(two_fabrics("spine", "leaf").draft())
        self.assertEqual([(pattern, found[pattern]["layer"], found[pattern]["group"]) for pattern in
                          ("^be-spine", "^be-leaf", "^becpu", "^gpu", "^fe-spine", "^fe-leaf", "^fecpu")],
                         [("^be-spine", 1, "be"), ("^be-leaf", 2, "be"), ("^becpu", 3, "be"), ("^gpu", 3, "be"),
                          ("^fe-spine", 11, "fe"), ("^fe-leaf", 12, "fe"), ("^fecpu", 13, "fe")])
        # The same file as with roles that name the fabric, but for the comments.
        self.assertEqual(found, categories(two_fabrics("spine", "leaf", per_fabric=True).draft()))

    def test_a_design_without_roles_is_told_apart_as_well(self):
        # No Role in the IPAM design: the name tells spine and leaf, in the OOB network too.
        found = categories(two_fabrics("", "", oob=True).draft())
        self.assertEqual(found, categories(two_fabrics("spine", "leaf", per_fabric=True, oob=True).draft()))
        self.assertEqual([found[pattern]["layer"] for pattern in
                          ("^oob-spine", "^oob-leaf", "^be-spine", "^be-leaf", "^fe-spine", "^fe-leaf")],
                         [1, 2, 11, 12, 21, 22])

    def test_without_cabling_a_role_is_one_family(self):
        found = categories(two_fabrics("spine", "leaf").draft(cabling=False))
        self.assertEqual([(entry["pattern"], entry["layer"]) for entry in found.values()], [("spine", 1), ("leaf", 2)])

    def test_switches_whose_uplinks_the_design_does_not_hold_stay_in_their_family(self):
        # leaf-07 and leaf-08 have their ToRs only: by the cabling a network
        # of its own, by its names the leaves of the one fabric.
        design = Design()
        spine = design.switches("spine", "spine", 2)
        leaf = design.switches("leaf", "leaf", 8)
        tor = design.switches("tor", "tor", 4)
        design.mesh(leaf[:6], spine)
        design.mesh(tor[:2], leaf[:2])
        design.mesh(tor[2:], leaf[6:])
        text = design.draft()
        self.assertEqual([(entry["pattern"], entry["layer"]) for entry in yaml.safe_load(text)["device_categories"]],
                         [("^spine", 1), ("^leaf", 2), ("^tor", 3)])
        self.assertIn("# leaf (8 devices)", text)


class PatternTest(unittest.TestCase):
    def test_a_pattern_is_written_in_lower_case(self):
        # generate_topology.py matches a pattern against the name in lower case.
        design = Design()
        design.switches("DC1-Spine", "spine", 2)
        text = design.draft()
        self.assertIn('pattern: "^dc1-spine"', text)
        generator = _generator()
        self.assertEqual(generator.categorize_device("DC1-Spine-01", yaml.safe_load(text)), (1, "switch"))

    def test_the_more_specific_pattern_comes_first(self):
        design = Design()
        leaf = design.switches("leaf", "leaf", 2)
        edge = design.switches("leaf-edge", "edge_leaf", 2)
        spine = design.switches("spine", "spine", 2)
        design.mesh(leaf, spine)
        design.mesh(edge, spine)
        design.mesh(names("node", 4), leaf)
        text = design.draft()
        self.assertLess(text.index('"^leaf-edge"'), text.index('"^leaf"'))
        generator = _generator()
        config = yaml.safe_load(text)
        self.assertEqual(generator.categorize_device("leaf-edge-01", config)[1], "router")
        self.assertEqual(generator.categorize_device("leaf-01", config)[1], "switch")

    def classified(self, design):
        generator = _generator()
        config = yaml.safe_load(design.draft())
        setup_safety.validate_topology_config(design.draft())
        return dict((prefix, set(generator.categorize_device(name, config) for name in names(prefix, count)))
                    for prefix, _, count in design.families)

    def test_names_that_start_with_the_place_get_the_word_that_tells_them_apart(self):
        # rack1-leaf-01 and rack1-spine-01 share "rack": that prefix would take both.
        design = Design()
        for rack in ("rack1", "rack2"):
            design.families.append((rack + "-leaf", "leaf", 2))
            design.families.append((rack + "-spine", "spine", 1))
            design.mesh(names(rack + "-leaf", 2), ["rack1-spine-01", "rack2-spine-01"])
            design.mesh(names("node-" + rack, 2), names(rack + "-leaf", 2))
        found = categories(design.draft())
        self.assertEqual((found["spine"]["layer"], found["leaf"]["layer"]), (1, 2))
        self.assertEqual(self.classified(design), {
            "rack1-leaf": {(2, "switch")}, "rack2-leaf": {(2, "switch")},
            "rack1-spine": {(1, "switch")}, "rack2-spine": {(1, "switch")}})

    def test_a_family_no_pattern_tells_apart_is_listed_by_name(self):
        # Two roles whose devices differ in nothing but their number.
        design = Design()
        design.families.append(("sw", "spine", 2))
        fabric = design.ipam()["fabric"] + [
            {"hostname": "sw-%02d" % number, "role": "leaf", "mgmt_ip": "192.0.2.%d" % number} for number in (3, 4)]
        text = ai_generate.ipam_to_topology_config_yaml({"fabric": fabric})
        setup_safety.validate_topology_config(text)
        config = yaml.safe_load(text)
        generator = _generator()
        rows = [generator.categorize_device("sw-%02d" % number, config)[0] for number in (1, 2, 3, 4)]
        self.assertEqual((rows[0], rows[1]), (rows[2] - 1, rows[3] - 1))
        self.assertIn("^(?:sw-0", text)

    def test_a_long_list_of_names_is_split_into_patterns_setup_accepts(self):
        fabric = [{"hostname": "sw-%03d" % number, "role": "spine" if number % 2 else "leaf",
                   "mgmt_ip": "192.0.2.1"} for number in range(1, 201)]
        text = ai_generate.ipam_to_topology_config_yaml({"fabric": fabric})
        setup_safety.validate_topology_config(text)
        config = yaml.safe_load(text)
        generator = _generator()
        self.assertEqual(len(set(generator.categorize_device("sw-%03d" % number, config) for number in range(1, 201, 2))), 1)
        self.assertEqual(len(set(generator.categorize_device("sw-%03d" % number, config) for number in range(2, 201, 2))), 1)

    def test_the_patterns_are_for_the_names_of_the_display_aliases(self):
        # topology.dot has compute02 for the gpu-01 of the design, and sw-17 for fe-spine-01.
        design = Design()
        design.mesh(design.switches("fe-leaf", "fe_leaf", 2), design.switches("fe-spine", "fe_spine", 2))
        design.mesh(["gpu-01"], names("fe-leaf", 2))
        aliases = {"gpu-01": "compute02", "fe-spine-01": "sw-17", "fe-spine-02": "sw-18"}
        text = design.draft(device_aliases=aliases)
        setup_safety.validate_topology_config(text)
        config = yaml.safe_load(text)
        generator = _generator()
        self.assertEqual([generator.categorize_device(name, config) for name in
                          ("sw-17", "sw-18", "fe-leaf-01", "compute02")],
                         [(1, "switch"), (1, "switch"), (2, "switch"), (3, "server")])
        self.assertNotIn("gpu", text)
        self.assertNotIn("fe-spine", text)
        # Without an alias the names of the design are the names.
        for none in (None, {}, {"other-01": "compute09"}):
            self.assertEqual(design.draft(device_aliases=none), design.draft())

    def test_two_parts_of_the_oob_network_that_share_no_cable_both_get_rows(self):
        design = Design()
        for hall in ("a", "b"):
            spine = design.switches("oob-%s-spine" % hall, "oob_spine_" + hall, 2)
            design.mesh(design.switches("oob-%s-tor" % hall, "oob_tor_" + hall, 3), spine)
        found = categories(design.draft())
        self.assertEqual([found[pattern]["layer"] for pattern in
                          ("^oob-a-spine", "^oob-b-spine", "^oob-a-tor", "^oob-b-tor")], [1, 1, 2, 2])

    def test_a_storage_leaf_is_no_tor(self):
        self.assertEqual(ai_generate._name_tier("storage_leaf", "storage-leaf-01"), "leaf")
        self.assertEqual(ai_generate._name_tier("oob_tor", "oob-tor-1-1-01"), "tor")
        self.assertEqual(ai_generate._name_tier("tan_super_spine", "ns-sspine-01"), "super")


class StaggerTest(unittest.TestCase):
    def design(self, hosts):
        design = Design()
        spine = design.switches("spine", "spine", 2)
        leaf = design.switches("storage-leaf", "storage_leaf", 2)
        design.mesh(leaf, spine)
        design.mesh(hosts, leaf)
        return design

    def test_a_family_too_large_for_one_row_gets_a_stagger_rule(self):
        design = self.design(names("dgx", 20))
        config = yaml.safe_load(design.draft())
        self.assertEqual(config["special_rules"], [
            {"pattern": "^dgx", "type": "stagger", "number_regex": "^dgx-(\\d+)", "layer": 3, "icon": "server"}])
        self.assertFalse(any(entry["pattern"].startswith("^dgx") for entry in config["device_categories"]))
        setup_safety.validate_topology_config(design.draft())

    def test_a_small_family_is_a_category(self):
        config = yaml.safe_load(self.design(names("dgx", 16)).draft())
        self.assertNotIn("special_rules", config)
        self.assertIn({"pattern": "^dgx", "layer": 3, "icon": "server"}, config["device_categories"])

    def test_a_stagger_rule_does_not_take_a_switch(self):
        # The rule of the hosts storage-01.. is read before the category of storage-leaf-01.
        text = self.design(names("storage", 20)).draft()
        config = yaml.safe_load(text)
        self.assertEqual(config["special_rules"][0]["pattern"], "^storage-\\d+")
        generator = _generator()
        self.assertEqual(generator.categorize_device("storage-leaf-01", config), (2, "switch"))
        self.assertEqual(generator.categorize_device("storage-07", config), (3, "server"))
        self.assertEqual(generator.stagger_row_for("storage-07", config), 0)
        self.assertIsNone(generator.stagger_row_for("storage-leaf-01", config))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TopologyV2Test(unittest.TestCase):
    """What Topology v2 makes of the draft, with its own layout code."""

    SCRIPT = r"""
const L = require(process.argv[2]);
const built = L.structure(L.buildModel(JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'))), {});
console.log(JSON.stringify(built.blocks.map((block) => {
    const rows = new Map();
    block.nodes.forEach((name) => {
        const tier = built.tiers.get(name);
        const family = name.replace(/-\d+$/, '');
        if (!rows.has(tier)) rows.set(tier, new Set());
        rows.get(tier).add(family);
    });
    return { label: block.label, pods: block.pods.map((pod) => pod.label),
             rows: Array.from(rows.keys()).sort((a, b) => a - b).map((tier) => Array.from(rows.get(tier)).sort()) };
})));
"""

    def drawn(self, text, design, group=True):
        generator = _generator()
        config = yaml.safe_load(text)
        managed = set(name for prefix, _, count in design.families for name in names(prefix, count))
        nodes = []
        for name in design.devices():
            layer, icon = generator.categorize_device(name, config)
            node = {"name": name, "icon": icon, "layerSortPreference": layer, "managed": name in managed,
                    "matched": generator.category_matched(name, config)}
            if group and generator.device_group(name, config):
                node["group"] = generator.device_group(name, config)
            nodes.append(node)
        data = {"nodes": nodes, "layerSource": "config",
                "links": [{"srcDevice": a, "tgtDevice": b, "srcIfName": "x%d" % index, "tgtIfName": "y%d" % index,
                           "is_missing": "no"} for index, (a, b) in enumerate(design.cables)]}
        with tempfile.TemporaryDirectory() as scratch:
            Path(scratch, "data.json").write_text(json.dumps(data))
            Path(scratch, "run.js").write_text(self.SCRIPT)
            result = subprocess.run(
                ["node", str(Path(scratch, "run.js")), str(ROOT / "html" / "topology" / "v2-layout.js"),
                 str(Path(scratch, "data.json"))], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    EXPECTED = [
        {"label": "oob", "pods": [],
         "rows": [["oob-spine"], ["mgmt-sw", "oob-leaf", "oob-tor"]]},
        {"label": "fe", "pods": [],
         "rows": [["edge-fw"], ["fe-border"], ["fe-sspine"], ["fe-spine"], ["fe-leaf"], ["cpu-node", "nas"]]},
        {"label": "be", "pods": ["be-p1", "be-p2"],
         "rows": [["be-p1-spine", "be-p2-spine"], ["be-p1-leaf", "be-p2-leaf"], ["gpu-node"]]},
    ]

    def test_every_fabric_is_a_block_with_its_rows_and_pods(self):
        design = site()
        self.assertEqual(self.drawn(design.draft(), design), self.EXPECTED)

    def test_two_fabrics_with_the_same_roles_are_two_blocks(self):
        # The GPU nodes have a cable to the front end: by the links alone the two are one block.
        design = two_fabrics("spine", "leaf")
        self.assertEqual(self.drawn(design.draft(), design), [
            {"label": "be", "pods": [], "rows": [["be-spine"], ["be-leaf"], ["becpu", "gpu"]]},
            {"label": "fe", "pods": [], "rows": [["fe-spine"], ["fe-leaf"], ["fecpu"]]}])

    def test_the_layers_alone_give_the_same_fabrics(self):
        # Without the groups the layer ranges and the links say the same,
        # but for the switch that has no cable: it is a block of its own.
        design = site()
        drawn = self.drawn(design.draft(), design, group=False)
        self.assertEqual([block["label"] for block in drawn if block["label"] != "mgmt"], ["oob", "fe", "be"])
        self.assertEqual(drawn[-1], self.EXPECTED[-1])


if __name__ == "__main__":
    unittest.main()
