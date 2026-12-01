#!/usr/bin/env python3
"""Edit Bond leaves lacp_bypass as it is written when its state does not change.

roles/nvue_yaml/templates/bonding_ports.j2 renders lacp-bypass for every value
of lacp_bypass that is true for Ansible: true, yes, 1, "yes" or a quoted Jinja
expression. update-interface wrote the key from the request alone: a truthy
value that the request confirmed was rewritten to true, and one the dialog had
shown unticked was deleted, so a save that changed nothing took lacp-bypass
out of the next generated config. The key is now written only when the request
asks for the other state.

The action's Python is taken verbatim from html/fabric-api.sh.
"""

import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml as pyyaml

from test_ansible_yamltyping_actions import _body, run_action

BODY = _body("    update-interface)")
# Hand-written layout: document marker, aligned values, lists under their key
HOST = textwrap.dedent("""\
    ---
    h_name:  fw1
    lo_ip:   192.0.2.211/32

    # LACP bond to the border pair
    bonds:
      bond_uplink:
        description: to_border-mlag
        bond_members:
          - swp1
          - swp2
        lacp_bypass: {value}
        sw_port_profile: TRUNK_ALL

    interfaces:
      swp1:
        description: to_border-01
      swp2:
        description: to_border-02
    """)
PORT_PROFILES = "sw_port_profiles:\n  TRUNK_ALL:\n    sw_port_mode: trunk\n"
# What Ansible takes as true, and as false
TRUE_SPELLINGS = ("true", "True", "yes", "on", "1", '"yes"', "'true'", '"on"', '"{{ fw_lacp_bypass }}"')
FALSE_SPELLINGS = ("false", "no", "off", "0", '""', "~")


class BondLacpBypassSpellingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        inventory = self.ansible_dir / "inventory"
        (inventory / "host_vars").mkdir(parents=True)
        (inventory / "group_vars" / "all").mkdir(parents=True)
        (inventory / "inventory.ini").write_text("[external_fw]\nfw1 ansible_host=192.0.2.211\n")
        (inventory / "group_vars" / "all" / "sw_port_profiles.yaml").write_text(PORT_PROFILES)
        self.host = inventory / "host_vars" / "fw1.yaml"

    def save(self, value, lacp_bypass, **changed):
        self.host.write_text(HOST.format(value=value))
        request = {"device": "fw1", "interface_name": "bond_uplink", "interface_type": "bond",
                   "description": "to_border-mlag", "profile": "TRUNK_ALL", "bond_members": ["swp1", "swp2"],
                   "evpn_mh_id": "", "lacp_bypass": lacp_bypass}
        result = run_action(BODY, dict(request, **changed), self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        return self.host.read_text()

    def bond(self):
        return pyyaml.safe_load(self.host.read_text())["bonds"]["bond_uplink"]

    def test_a_true_value_the_request_confirms_stays_as_written(self):
        for value in TRUE_SPELLINGS:
            with self.subTest(value=value):
                self.assertEqual(self.save(value, True), HOST.format(value=value))

    def test_a_false_value_the_request_confirms_stays_as_written(self):
        for value in FALSE_SPELLINGS:
            with self.subTest(value=value):
                self.assertEqual(self.save(value, False), HOST.format(value=value))

    def test_another_change_of_the_bond_keeps_the_spelling(self):
        for value, state in (("1", True), ('"{{ fw_lacp_bypass }}"', True), ("yes", True), ("no", False)):
            with self.subTest(value=value):
                written = self.save(value, state, description="uplink")
                self.assertIn(f"    lacp_bypass: {value}\n", written)
                self.assertEqual(self.bond()["description"], "uplink")

    def test_unticking_removes_a_true_value_of_any_spelling(self):
        for value in TRUE_SPELLINGS:
            with self.subTest(value=value):
                self.save(value, False)
                self.assertNotIn("lacp_bypass", self.bond())

    def test_ticking_writes_true_over_a_false_value_of_any_spelling(self):
        for value in FALSE_SPELLINGS:
            with self.subTest(value=value):
                self.save(value, True)
                self.assertIs(self.bond()["lacp_bypass"], True)

    def test_ticking_adds_the_key_to_a_bond_without_one(self):
        self.host.write_text(HOST.format(value="x").replace("    lacp_bypass: x\n", ""))
        before = self.host.read_text()
        request = {"device": "fw1", "interface_name": "bond_uplink", "interface_type": "bond",
                   "description": "to_border-mlag", "profile": "TRUNK_ALL", "bond_members": ["swp1", "swp2"],
                   "evpn_mh_id": ""}
        self.assertTrue(run_action(BODY, dict(request, lacp_bypass=False), self.ansible_dir).get("success"))
        self.assertEqual(self.host.read_text(), before)
        self.assertTrue(run_action(BODY, dict(request, lacp_bypass=True), self.ansible_dir).get("success"))
        self.assertIs(self.bond()["lacp_bypass"], True)


if __name__ == "__main__":
    unittest.main()
