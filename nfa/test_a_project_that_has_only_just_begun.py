#!/usr/bin/env python3
"""An Ansible project in which the files are still to be written.

A file that has only comments so far lost them with the first save, and "ask the NOC before
you enter them" was gone. Without bgp_profiles.yaml the pages offered OVERLAY_LEAF, which
does not exist: "VRF created", and Generate failed. The first BGP profile could not be saved,
"No such file or directory".
"""

import io
import json
import tempfile
import unittest
from pathlib import Path

from ruamel.yaml import YAML

import fabric_transactions
from test_fabric_api_integrity import _heredoc_body, run_action

BODIES = {name: _heredoc_body(name + "() {") for name in ("create_bgp_profile", "create_vrf_bulk", "assign_vlans", "create_port_profile")}
NOTE = "# leaf-01, rack 12, ordered for hall 3\n#\n# lo_ip and bgp_asn: ask the NOC before you enter them\n"


class CommentTests(unittest.TestCase):
    def write(self, text, change):
        yaml = YAML()
        yaml.preserve_quotes = True
        fabric_transactions.yaml11_guard(yaml)
        document = yaml.load(io.StringIO(text)) or {}
        change(document)
        out = io.StringIO()
        yaml.dump(document, out)
        return out.getvalue()

    def test_the_first_key_comes_below_the_comments(self):
        for text, written in (
                (NOTE, NOTE + "bgp_asn: 65001\n"), ("---\n" + NOTE, "---\n" + NOTE + "bgp_asn: 65001\n"), (NOTE.rstrip("\n"), NOTE + "bgp_asn: 65001\n"),
                ("", "bgp_asn: 65001\n"), ("---\n", "bgp_asn: 65001\n"), ("\n\n", "bgp_asn: 65001\n"), ("null\n", "bgp_asn: 65001\n")):
            with self.subTest(text):
                self.assertEqual(self.write(text, lambda document: document.update({"bgp_asn": 65001})), written)

    def test_what_was_empty_and_stays_so(self):
        yaml = fabric_transactions.yaml11_guard(YAML())
        self.assertIsNone(yaml.load(io.StringIO("")))
        blank = yaml.load(io.StringIO(NOTE))
        self.assertEqual((dict(blank), len(blank), bool(blank)), ({}, 0, True))


class NewProjectTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inventory = self.root / "inventory"
        (self.inventory / "host_vars").mkdir(parents=True)
        (self.inventory / "inventory.ini").write_text("[leaf]\nleaf-01\n")
        self.host = self.inventory / "host_vars/leaf-01.yaml"
        self.host.write_text(NOTE)
        self.profiles = self.inventory / "group_vars/all/bgp_profiles.yaml"

    def act(self, name, **request):
        return run_action(BODIES[name], request, self.root)

    def new_vrf(self):
        return self.act("create_vrf_bulk", devices=["leaf-01"], vrf_name="BLUE", l3vni=104001, vxlan_int="", bgp_profile="OVERLAY")

    def test_the_first_profile_and_the_first_vrf(self):
        refused = self.new_vrf()
        self.assertEqual((refused["success"], refused["error"]), (
            False, "BGP profile 'OVERLAY' is not defined: this project has no BGP profiles yet. Create one in VRF Report, under BGP Profiles, first"))
        self.assertEqual(self.host.read_text(), NOTE)
        self.assertTrue(self.act("create_bgp_profile", profile_name="OVERLAY", peer_groups={})["success"])
        self.assertEqual(list(YAML(typ="safe").load(self.profiles.read_text())["bgp_profiles"]), ["OVERLAY"])
        self.assertTrue(self.new_vrf()["success"])
        text = self.host.read_text()
        self.assertTrue(text.startswith(NOTE + "vrfs:\n"), text)

    def test_profiles_that_stand_in_another_group_file(self):
        (self.inventory / "group_vars").mkdir()
        (self.inventory / "group_vars/leaf.yaml").write_text("bgp_profiles:\n  OVERLAY: {}\n")
        self.assertTrue(self.new_vrf()["success"])

    def test_every_file_that_begins(self):
        self.profiles.parent.mkdir(parents=True)
        for text in ("", "# our profiles\n", "bgp_profiles:\n", "---\nbgp_profiles:\n# more to come\n"):
            with self.subTest(text):
                self.profiles.write_text(text)
                self.assertTrue(self.act("create_bgp_profile", profile_name="OVERLAY", peer_groups={})["success"])
                self.assertEqual(list(YAML(typ="safe").load(self.profiles.read_text())["bgp_profiles"]), ["OVERLAY"])
                self.assertEqual([line for line in self.profiles.read_text().splitlines() if "#" in line], [line for line in text.splitlines() if "#" in line])
        (self.profiles.parent / "vlan_profiles.yaml").write_text("vlan_profiles:\n  WEB:\n    vlans:\n      101: {description: web, l2vni: 10101}\n")
        self.assertTrue(self.act("assign_vlans", device="leaf-01", vlans=["WEB"])["success"])
        self.assertEqual(self.host.read_text(), NOTE + "vlan_templates:\n- WEB\n")
        ports = self.profiles.parent / "sw_port_profiles.yaml"
        ports.write_text("# ACCESS_nn: one VLAN\n")
        self.assertTrue(self.act("create_port_profile", profile_name="ACCESS_101", sw_port_mode="access", access_vlan=101)["success"])
        self.assertTrue(ports.read_text().startswith("# ACCESS_nn: one VLAN\nsw_port_profiles:\n"), ports.read_text())

    def test_a_new_profile_stands_with_the_others(self):
        """It was written below the comment that introduces the next section."""
        self.profiles.parent.mkdir(parents=True)
        rest = "\n# VRFs of the infrastructure, do not remove\ninfra_vrfs:\n  - default\n"
        first = "bgp_profiles:\n  # tenants\n  OVERLAY:\n    ipv4_unicast_af:\n      redistribute_connected_routes: true\n"
        self.profiles.write_text(first + rest)
        self.assertTrue(self.act("create_bgp_profile", profile_name="EXIT", redistribute_connected=True, redistribute_static=False, peer_groups={})["success"])
        text = self.profiles.read_text()
        self.assertTrue(text.startswith(first + "  EXIT:\n"), text)
        self.assertTrue(text.endswith(rest), text)


if __name__ == "__main__":
    unittest.main()
