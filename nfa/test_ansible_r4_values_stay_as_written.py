#!/usr/bin/env python3
"""A save that confirms what a file holds leaves the value as it is written.

A hand-written host file may spell a setting another way than NFA writes it:
a member list with a comment on a member or in flow style, a flag as yes.
The writers assigned these from the request on every save,
so a dialog that was opened and saved untouched rewrote the value (a comment
on a bond member was lost) and, with it, the layout of the whole file. They
are now written only when the request asks for something else.

Also here: Fabric Exit accepts a parent port that is written without a value
(swp3:), which answered a Python TypeError.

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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_ansible_yamltyping_actions import _body, run_action  # noqa: E402

UPDATE_INTERFACE = _body("    update-interface)")
SAVE_EVPN_MH = _body('    "save-evpn-mh")')
ADD_EXTERNAL_PEER = _body("    add-external-peer)")
UPDATE_EXTERNAL_PEER = _body("    update-external-peer)")

# Hand-written layout: document marker, aligned values, lists under their key
HOST = textwrap.dedent("""\
    ---
    h_name:  leaf-07
    lo_ip:   192.0.2.7/32

    evpn_mh:
      sysmac: 44:38:39:ff:0a:00
      df_preference: {df}

    # server bonds
    bonds:
      bond1:
        description: rack 7 server 1
        bond_members:
          - swp1   # server 1, port 1
          - swp2
        evpn_mh_id: {mh_id}
        sw_port_profile: TRUNK_ALL
      bond2:
        bond_members: [swp3]
        sw_port_profile: TRUNK_ALL

    interfaces:
      swp1:
        description: server 1
      swp2:
        description: server 1
      swp3:
        description: server 2
    """)
PORT_PROFILES = "sw_port_profiles:\n  TRUNK_ALL:\n    sw_port_mode: trunk\n"


class Inventory(unittest.TestCase):
    DEVICE = "leaf-07"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ansible_dir = Path(tmp.name)
        inventory = self.ansible_dir / "inventory"
        (inventory / "host_vars").mkdir(parents=True)
        self.group = inventory / "group_vars" / "all"
        self.group.mkdir(parents=True)
        (inventory / "inventory.ini").write_text("[leaf]\n%s ansible_host=192.0.2.7\n" % self.DEVICE)
        (self.group / "sw_port_profiles.yaml").write_text(PORT_PROFILES)
        self.host = inventory / "host_vars" / ("%s.yaml" % self.DEVICE)

    def ok(self, body, request):
        result = run_action(body, request, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        return result

    def data(self):
        return pyyaml.safe_load(self.host.read_text())


class BondTest(Inventory):
    BOND1 = {"device": "leaf-07", "interface_name": "bond1", "interface_type": "bond",
             "description": "rack 7 server 1", "profile": "TRUNK_ALL", "bond_members": ["swp1", "swp2"],
             "evpn_mh_id": "7", "lacp_bypass": False}
    BOND2 = {"device": "leaf-07", "interface_name": "bond2", "interface_type": "bond", "description": "",
             "profile": "TRUNK_ALL", "bond_members": ["swp3"], "evpn_mh_id": "", "lacp_bypass": False}

    def write(self, mh_id="7"):
        text = HOST.format(df=10000, mh_id=mh_id)
        self.host.write_text(text)
        return text

    def test_untouched_save_keeps_the_comment_on_a_member(self):
        text = self.write()
        self.ok(UPDATE_INTERFACE, self.BOND1)
        self.assertEqual(self.host.read_text(), text)

    def test_untouched_save_keeps_a_flow_list(self):
        text = self.write()
        self.ok(UPDATE_INTERFACE, self.BOND2)
        self.assertEqual(self.host.read_text(), text)

    def test_number_in_quotes_is_still_written_as_a_number(self):
        # svi_ports.j2 compares evpn_mh.df_preference with a number, so a
        # quoted one is not kept the way a flag or a list is
        self.write('"7"')
        self.ok(UPDATE_INTERFACE, self.BOND1)
        self.assertEqual(self.data()["bonds"]["bond1"]["evpn_mh_id"], 7)

    def test_another_change_keeps_the_members_as_written(self):
        self.write()
        self.ok(UPDATE_INTERFACE, dict(self.BOND1, description="rack 7 server 9"))
        # ruamel lays the changed file out its own way; the comment stays on its member
        self.assertRegex(self.host.read_text(), r"\n +- swp1 +# server 1, port 1\n")
        self.assertEqual(self.data()["bonds"]["bond1"]["description"], "rack 7 server 9")

    def test_changed_members_are_written(self):
        self.write()
        self.ok(UPDATE_INTERFACE, dict(self.BOND1, bond_members=["swp2", "swp1"]))
        self.assertEqual(self.data()["bonds"]["bond1"]["bond_members"], ["swp2", "swp1"])
        self.ok(UPDATE_INTERFACE, dict(self.BOND2, bond_members=["swp3", "swp4"]))
        self.assertEqual(self.data()["bonds"]["bond2"]["bond_members"], ["swp3", "swp4"])

    def test_changed_evpn_mh_id_is_written(self):
        self.write('"7"')
        self.ok(UPDATE_INTERFACE, dict(self.BOND1, evpn_mh_id="8"))
        self.assertEqual(self.data()["bonds"]["bond1"]["evpn_mh_id"], 8)
        self.ok(UPDATE_INTERFACE, dict(self.BOND1, evpn_mh_id=""))
        self.assertNotIn("evpn_mh_id", self.data()["bonds"]["bond1"])

    def test_bond_without_the_key_still_gets_one(self):
        # bonding_ports.j2 iterates bond_members without an 'is defined' guard
        self.host.write_text(self.write().replace("    bond_members: [swp3]\n", ""))
        self.ok(UPDATE_INTERFACE, dict(self.BOND2, bond_members=[]))
        self.assertEqual(self.data()["bonds"]["bond2"]["bond_members"], [])


class EvpnMhTest(Inventory):
    def save(self, spelling, value):
        text = HOST.format(df=spelling, mh_id=7)
        self.host.write_text(text)
        self.ok(SAVE_EVPN_MH, {"device": "leaf-07",
                               "evpn_mh": {"sysmac": "44:38:39:ff:0a:00", "df_preference": value}})
        return text

    def test_stored_df_preference_stays_as_written(self):
        text = self.save("10000", 10000)
        self.assertEqual(self.host.read_text(), text)

    def test_number_in_quotes_is_still_written_as_a_number(self):
        self.save('"10000"', 10000)
        self.assertEqual(self.data()["evpn_mh"]["df_preference"], 10000)

    def test_changed_df_preference_is_written(self):
        self.save("10000", 40000)
        self.assertEqual(self.data()["evpn_mh"]["df_preference"], 40000)


BGP_PROFILES = textwrap.dedent("""\
    bgp_profiles:
      TENANT:
        peer_groups:
          External:
            peer_type: external
    """)
EDGE = textwrap.dedent("""\
    ---
    h_name:  edge-01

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
      swp3:   # spare, cabled later

    # loopbacks
    lo_extra: 192.0.2.99/32
    """)


class ExternalPeerInventory(Inventory):
    DEVICE = "edge-01"
    PEER = {"device": "edge-01", "vrf": "BLUE", "original_peer": "198.51.100.1", "interface": "swp1.1001",
            "original_interface": "swp1.1001", "local_ip": "198.51.100.0", "remote_peer": "198.51.100.1",
            "weight": None, "policy_name": None, "policy_direction": None, "bfd_enabled": False}

    def setUp(self):
        super().setUp()
        self.bgp = self.group / "bgp_profiles.yaml"
        self.bgp.write_text(BGP_PROFILES)

    def write(self, soft):
        text = EDGE.format(soft=soft)
        self.host.write_text(text)
        return text

    def peer(self):
        return self.data()["vrfs"]["BLUE"]["bgp"]["peers"]["198.51.100.1"]


class ExternalPeerTest(ExternalPeerInventory):
    def test_flag_the_request_confirms_stays_as_written(self):
        for soft, state in (("true", True), ("yes", True), ("on", True), ('"yes"', True), ("1", True),
                            ("false", False), ("no", False), ("off", False), ("0", False)):
            with self.subTest(soft=soft):
                text = self.write(soft)
                self.ok(UPDATE_EXTERNAL_PEER, dict(self.PEER, soft_reconfiguration=state))
                self.assertEqual(self.host.read_text(), text)
                self.assertEqual(self.bgp.read_text(), BGP_PROFILES)

    def test_switching_off_removes_a_true_flag_of_any_spelling(self):
        for soft in ("true", "yes", '"yes"', "1"):
            with self.subTest(soft=soft):
                self.write(soft)
                self.ok(UPDATE_EXTERNAL_PEER, dict(self.PEER, soft_reconfiguration=False))
                self.assertNotIn("soft_reconfiguration", self.peer())

    def test_switching_on_writes_true_over_a_false_flag_of_any_spelling(self):
        for soft in ("false", "no", "off", "0"):
            with self.subTest(soft=soft):
                self.write(soft)
                self.ok(UPDATE_EXTERNAL_PEER, dict(self.PEER, soft_reconfiguration=True))
                self.assertIs(self.peer()["soft_reconfiguration"], True)

    def test_another_change_keeps_the_spelling(self):
        self.write("yes")
        self.ok(UPDATE_EXTERNAL_PEER, dict(self.PEER, soft_reconfiguration=True, weight=200))
        self.assertIn("          soft_reconfiguration: yes\n", self.host.read_text())
        self.assertEqual(self.peer()["weight"], 200)


class ValuelessParentPortTest(ExternalPeerInventory):
    """swp3 is written without a value: the role takes it as a plain port."""

    def assert_rest_stays(self):
        text = self.host.read_text()
        self.assertIn("  swp3:   # spare, cabled later\n", text)
        self.assertIn("\n# loopbacks\nlo_extra: 192.0.2.99/32\n", text)
        # the comment block is behind the port, not inside it
        self.assertLess(text.index("subinterfaces:", text.index("  swp3:")), text.index("# loopbacks"))
        self.assertEqual(self.data()["lo_extra"], "192.0.2.99/32")

    def test_peer_is_added_on_a_port_without_a_value(self):
        self.write("true")
        self.ok(ADD_EXTERNAL_PEER, {"device": "edge-01", "vrf": "BLUE", "interface": "swp3.1002",
                                    "vlan_id": 1002, "local_ip": "198.51.100.2/31",
                                    "remote_peer": "198.51.100.3"})
        self.assertEqual(self.data()["interfaces"]["swp3"],
                         {"subinterfaces": {1002: {"ip": "198.51.100.2/31", "vlan": 1002, "vrf": "BLUE"}}})
        self.assertIn("198.51.100.3", self.data()["vrfs"]["BLUE"]["bgp"]["peers"])
        self.assert_rest_stays()

    def test_peer_is_moved_to_a_port_without_a_value(self):
        self.write("true")
        self.ok(UPDATE_EXTERNAL_PEER, dict(self.PEER, interface="swp3.1001", soft_reconfiguration=True))
        data = self.data()
        self.assertEqual(data["interfaces"]["swp3"],
                         {"subinterfaces": {1001: {"ip": "198.51.100.0/31", "vlan": 1001, "vrf": "BLUE"}}})
        self.assertNotIn("subinterfaces", data["interfaces"]["swp1"])
        self.assert_rest_stays()

    def test_refused_request_leaves_the_file(self):
        text = self.write("true")
        result = run_action(ADD_EXTERNAL_PEER, {"device": "edge-01", "vrf": "BLUE", "interface": "swp3.1002",
                                                "vlan_id": 1002, "local_ip": "not-an-address",
                                                "remote_peer": "198.51.100.3"}, self.ansible_dir)
        self.assertIs(result.get("success"), False, result)
        self.assertEqual(self.host.read_text(), text)


if __name__ == "__main__":
    unittest.main()
