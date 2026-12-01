#!/usr/bin/env python3
"""A flag that a file writes as an anchored plain no/off can be switched on.

ruamel returns a plain scalar that carries an anchor, and every alias of it,
as PlainScalarString, a subclass of str. yaml11_truth took only an exact str
for a YAML 1.1 boolean, so an anchored no or off counted as text, which is
true: ticking LACP bypass in Edit Bond or Soft Reconfiguration in Fabric Exit
answered success and wrote nothing, and a save with the box left unticked
removed the key.

Made-up names and documentation address ranges. The Python of each action is
taken verbatim from html/fabric-api.sh.
"""

from __future__ import annotations

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml as pyyaml
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from fabric_transactions import yaml11_guard, yaml11_truth  # noqa: E402
from test_ansible_yamltyping_actions import _body, run_action  # noqa: E402

UPDATE_INTERFACE = _body("    update-interface)")
UPDATE_EXTERNAL_PEER = _body("    update-external-peer)")

FALSE_SPELLINGS = ("no", "No", "NO", "off", "Off", "OFF")
TRUE_SPELLINGS = ("yes", "Yes", "YES", "on", "On", "ON")

LEAF = textwrap.dedent("""\
    ---
    h_name:  leaf-07
    lo_ip:   192.0.2.7/32

    bonds:
      bond1:
        bond_members:
          - swp1
        lacp_bypass: &bypass {flag}
        sw_port_profile: TRUNK_ALL
      bond2:
        bond_members:
          - swp2
        lacp_bypass: *bypass
        sw_port_profile: TRUNK_ALL

    interfaces:
      swp1:
        description: server 1
      swp2:
        description: server 2
    """)
EDGE = textwrap.dedent("""\
    ---
    h_name:  edge-01

    soft_default: {default}

    vrfs:
      default: {{}}
      BLUE:
        l3vni: 4001
        bgp:
          bgp_profile: TENANT
          peers:
            198.51.100.1:
              peer_group: External
              soft_reconfiguration: {soft}

    interfaces:
      swp1:
        description:  wan
        subinterfaces:
          1001:
            ip: 198.51.100.0/31
            vlan: 1001
            vrf: BLUE
    """)
BGP_PROFILES = textwrap.dedent("""\
    bgp_profiles:
      TENANT:
        peer_groups:
          External:
            peer_type: external
    """)
PORT_PROFILES = "sw_port_profiles:\n  TRUNK_ALL:\n    sw_port_mode: trunk\n"


class TruthTest(unittest.TestCase):
    """yaml11_truth answers what Ansible reads, with and without an anchor."""

    def both(self, text):
        yaml = YAML()
        yaml.preserve_quotes = True  # as every writer of html/fabric-api.sh
        yaml11_guard(yaml)
        return yaml.load(text), pyyaml.safe_load(text)

    def test_anchored_and_aliased_plain_boolean(self):
        for spelling in FALSE_SPELLINGS + TRUE_SPELLINGS:
            with self.subTest(spelling=spelling):
                loaded, ansible = self.both("first: &flag %s\nsecond: *flag\nthird: %s\n" % ((spelling,) * 2))
                self.assertIsInstance(ansible["first"], bool)
                for key in ("first", "second", "third"):
                    self.assertIs(yaml11_truth(loaded[key]), ansible[key], key)

    def test_anchored_text_stays_text(self):
        # Quoted, in a block scalar or just another word: text for Ansible,
        # and any text is true for a template
        for spelling in ("'no'", '"off"', "|-\n  no", ">-\n  off", "none", "n"):
            with self.subTest(spelling=spelling):
                loaded, ansible = self.both("first: &flag %s\nsecond: *flag\n" % spelling)
                self.assertIsInstance(ansible["first"], str)
                self.assertIs(yaml11_truth(loaded["first"]), True)
                self.assertIs(yaml11_truth(loaded["second"]), True)

    def test_anchored_values_of_other_types(self):
        for spelling in ("true", "false", "0", "1", "~", "[]", "{}"):
            with self.subTest(spelling=spelling):
                loaded, ansible = self.both("first: &flag %s\nsecond: *flag\n" % spelling)
                self.assertIs(yaml11_truth(loaded["first"]), bool(ansible["first"]))
                self.assertIs(yaml11_truth(loaded["second"]), bool(ansible["second"]))


class Inventory(unittest.TestCase):
    DEVICE = "leaf-07"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ansible_dir = Path(tmp.name)
        inventory = self.ansible_dir / "inventory"
        (inventory / "host_vars").mkdir(parents=True)
        group = inventory / "group_vars" / "all"
        group.mkdir(parents=True)
        (inventory / "inventory.ini").write_text("[leaf]\n%s ansible_host=192.0.2.7\n" % self.DEVICE)
        (group / "sw_port_profiles.yaml").write_text(PORT_PROFILES)
        (group / "bgp_profiles.yaml").write_text(BGP_PROFILES)
        self.host = inventory / "host_vars" / ("%s.yaml" % self.DEVICE)

    def ok(self, body, request):
        result = run_action(body, request, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        return result

    def data(self):
        return pyyaml.safe_load(self.host.read_text())


class BondTest(Inventory):
    """bond1 holds the anchor, bond2 the alias."""

    MEMBERS = {"bond1": ["swp1"], "bond2": ["swp2"]}

    def save(self, flag, bond, lacp_bypass):
        text = LEAF.format(flag=flag)
        self.host.write_text(text)
        self.ok(UPDATE_INTERFACE, {"device": "leaf-07", "interface_name": bond, "interface_type": "bond",
                                   "description": "", "profile": "TRUNK_ALL", "evpn_mh_id": "",
                                   "bond_members": self.MEMBERS[bond], "lacp_bypass": lacp_bypass})
        return text

    def flags(self):
        bonds = self.data()["bonds"]
        return bonds["bond1"].get("lacp_bypass"), bonds["bond2"].get("lacp_bypass")

    def test_ticking_writes_true_over_an_anchored_false_flag(self):
        for flag in FALSE_SPELLINGS:
            with self.subTest(flag=flag):
                self.save(flag, "bond1", True)
                # the other bond keeps the value the anchor stood for
                self.assertEqual(self.flags(), (True, False))

    def test_ticking_writes_true_over_an_alias_of_a_false_flag(self):
        for flag in FALSE_SPELLINGS:
            with self.subTest(flag=flag):
                self.save(flag, "bond2", True)
                self.assertEqual(self.flags(), (False, True))
                self.assertIn("    lacp_bypass: &bypass %s\n" % flag, self.host.read_text())

    def test_untouched_save_keeps_an_anchored_flag_and_its_alias(self):
        for flag, state in (("no", False), ("off", False), ("yes", True), ("on", True)):
            for bond in ("bond1", "bond2"):
                with self.subTest(flag=flag, bond=bond):
                    text = self.save(flag, bond, state)
                    self.assertEqual(self.host.read_text(), text)

    def test_unticking_removes_an_anchored_true_flag(self):
        self.save("yes", "bond1", False)
        self.assertEqual(self.flags(), (None, True))
        self.save("yes", "bond2", False)
        self.assertEqual(self.flags(), (True, None))


class ExternalPeerTest(Inventory):
    DEVICE = "edge-01"

    def save(self, default, soft, soft_reconfiguration):
        text = EDGE.format(default=default, soft=soft)
        self.host.write_text(text)
        self.ok(UPDATE_EXTERNAL_PEER, {
            "device": "edge-01", "vrf": "BLUE", "original_peer": "198.51.100.1", "interface": "swp1.1001",
            "original_interface": "swp1.1001", "local_ip": "198.51.100.0", "remote_peer": "198.51.100.1",
            "weight": None, "policy_name": None, "policy_direction": None, "bfd_enabled": False,
            "soft_reconfiguration": soft_reconfiguration})
        return text

    def peer(self):
        return self.data()["vrfs"]["BLUE"]["bgp"]["peers"]["198.51.100.1"]

    def test_switching_on_writes_true_over_an_anchored_false_flag(self):
        for flag in FALSE_SPELLINGS:
            with self.subTest(flag=flag):
                self.save("unused", "&soft %s" % flag, True)
                self.assertIs(self.peer()["soft_reconfiguration"], True)

    def test_switching_on_writes_true_over_an_alias_of_a_false_flag(self):
        for flag in FALSE_SPELLINGS:
            with self.subTest(flag=flag):
                self.save("&soft %s" % flag, "*soft", True)
                self.assertIs(self.peer()["soft_reconfiguration"], True)
                self.assertIs(self.data()["soft_default"], False)

    def test_untouched_save_keeps_an_anchored_flag_and_its_alias(self):
        for default, soft, state in (("unused", "&soft off", False), ("&soft no", "*soft", False),
                                     ("unused", "&soft on", True), ("&soft yes", "*soft", True)):
            with self.subTest(default=default, soft=soft):
                text = self.save(default, soft, state)
                self.assertEqual(self.host.read_text(), text)

    def test_switching_off_removes_an_alias_of_a_true_flag(self):
        self.save("&soft yes", "*soft", False)
        self.assertNotIn("soft_reconfiguration", self.peer())
        self.assertIs(self.data()["soft_default"], True)


if __name__ == "__main__":
    unittest.main()
