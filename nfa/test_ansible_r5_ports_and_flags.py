#!/usr/bin/env python3
"""Ports, sub-interfaces and flags in shapes a hand-written host file has.

- A Fabric Exit peer can be moved off a port that holds nothing but its
  sub-interface and carries a comment on its line. The emptied port was left
  as a block that ruamel writes at column 0, and the move was refused.
- A sub-interface, or the subinterfaces key, that is written without a value
  (1001:) can be edited. The role takes both; the actions answered a Python
  TypeError.
- LACP bypass that a bond takes from a merge key (<<) can be switched off.
- A changed bond member list keeps the comments of the members that stay and
  the comment lines that follow the list.
- delete-subinterface keeps the comment lines that follow the port.
- The Fabric Exit list hands soft_reconfiguration over the way the role
  reads it: an empty list or mapping is off.

Made-up names and documentation address ranges. The Python of each action is
taken verbatim from html/fabric-api.sh.
"""

from __future__ import annotations

import re
import sys
import textwrap
import unittest
from pathlib import Path

import yaml as pyyaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

# Imported as a module: its test classes would run a second time here
import test_ansible_r4_values_stay_as_written as base  # noqa: E402
from test_ansible_yamltyping_actions import QUOTED, _body, run_action  # noqa: E402

UPDATE_INTERFACE = base.UPDATE_INTERFACE
ADD_EXTERNAL_PEER = base.ADD_EXTERNAL_PEER
UPDATE_EXTERNAL_PEER = base.UPDATE_EXTERNAL_PEER
DELETE_SUBINTERFACE = _body("    delete-subinterface)")
LIST_EXTERNAL_PEERS = _body("    list-external-peers)", QUOTED)

EDGE = textwrap.dedent("""\
    ---
    h_name:  edge-01

    vrfs:
      default: {}
      BLUE:
        l3vni: 4001
        bgp:
          bgp_profile: TENANT
          peers:
            198.51.100.1:
              peer_group: External

    interfaces:
      swp1:
        description:  wan
      swp3:   # to the firewall
        subinterfaces:
          1001:
            ip: 198.51.100.0/31
            vlan: 1001
            vrf: BLUE

      # uplinks
      swp49:
        description:  spine 1
    """)
PEER = {"device": "edge-01", "vrf": "BLUE", "original_peer": "198.51.100.1", "interface": "swp3.1001",
        "original_interface": "swp3.1001", "local_ip": "198.51.100.0", "remote_peer": "198.51.100.1",
        "weight": None, "policy_name": None, "policy_direction": None, "soft_reconfiguration": False,
        "bfd_enabled": False}


class Edge(base.ExternalPeerInventory):
    def assert_port_and_comments_stay(self):
        text = self.host.read_text()
        self.assertIn("  swp3: {} # to the firewall\n", text)
        # the lines that introduce the next port are still in front of it
        self.assertRegex(text, r"\n\n +# uplinks\n  swp49:\n")
        self.assertEqual(self.data()["interfaces"]["swp49"], {"description": "spine 1"})


class MovePeerOffItsPortTest(Edge):
    def test_port_that_held_only_the_sub_interface_stays(self):
        self.host.write_text(EDGE)
        self.ok(UPDATE_EXTERNAL_PEER, dict(PEER, interface="swp1.1001"))
        data = self.data()
        self.assertEqual(data["interfaces"]["swp3"], {})
        self.assertEqual(data["interfaces"]["swp1"], {"description": "wan", "subinterfaces": {
            1001: {"ip": "198.51.100.0/31", "vlan": 1001, "vrf": "BLUE"}}})
        self.assert_port_and_comments_stay()

    def test_peer_moves_back(self):
        self.host.write_text(EDGE)
        self.ok(UPDATE_EXTERNAL_PEER, dict(PEER, interface="swp1.1001"))
        self.ok(UPDATE_EXTERNAL_PEER, dict(PEER, original_interface="swp1.1001"))
        data = self.data()
        self.assertEqual(data["interfaces"]["swp1"], {"description": "wan"})
        self.assertEqual(data["interfaces"]["swp3"], {"subinterfaces": {
            1001: {"ip": "198.51.100.0/31", "vlan": 1001, "vrf": "BLUE"}}})
        self.assertIn("# to the firewall", self.host.read_text())
        self.assertIn("# uplinks", self.host.read_text())

    def test_port_with_a_key_of_its_own_loses_only_the_sub_interface(self):
        self.host.write_text(EDGE.replace("  swp3:   # to the firewall\n",
                                          "  swp3:   # to the firewall\n    description:  fw\n"))
        self.ok(UPDATE_EXTERNAL_PEER, dict(PEER, interface="swp1.1001"))
        self.assertEqual(self.data()["interfaces"]["swp3"], {"description": "fw"})
        self.assertIn("# to the firewall", self.host.read_text())
        self.assertIn("# uplinks", self.host.read_text())

    def test_one_of_two_sub_interfaces_moves(self):
        two = EDGE.replace("        vrf: BLUE\n\n", "        vrf: BLUE\n      1002:\n        vlan: 1002\n\n")
        self.assertNotEqual(two, EDGE)
        self.host.write_text(two)
        self.ok(UPDATE_EXTERNAL_PEER, dict(PEER, interface="swp1.1001"))
        self.assertEqual(self.data()["interfaces"]["swp3"], {"subinterfaces": {1002: {"vlan": 1002}}})
        self.assertIn("# uplinks", self.host.read_text())


class DeleteSubinterfaceTest(Edge):
    def setUp(self):
        super().setUp()
        # No peer on the sub-interface: delete-subinterface leaves one that
        # carries a Fabric Exit peer to the Fabric Exit page
        self.plain = EDGE.replace("      peers:\n        198.51.100.1:\n          peer_group: External\n", "")
        self.assertNotEqual(self.plain, EDGE)
        self.host.write_text(self.plain)

    def test_lines_that_follow_the_port_stay(self):
        self.ok(DELETE_SUBINTERFACE, {"device": "edge-01", "name": "swp3.1001"})
        self.assertEqual(self.data()["interfaces"]["swp3"], {})
        self.assert_port_and_comments_stay()

    def test_port_or_key_without_a_value_holds_no_sub_interface(self):
        for stanza in ("  swp7:\n", "  swp7:\n    subinterfaces:\n"):
            with self.subTest(stanza=stanza):
                text = self.plain + stanza
                self.host.write_text(text)
                result = run_action(DELETE_SUBINTERFACE, {"device": "edge-01", "name": "swp7.5"}, self.ansible_dir)
                self.assertEqual(result, {"success": False, "error": "Subinterface swp7.5 not found"})
                self.assertEqual(self.host.read_text(), text)


LEAF = textwrap.dedent("""\
    ---
    h_name:  leaf-07

    bond_defaults: &bd
      lacp_bypass: true
      sw_port_profile: TRUNK_ALL

    bonds:
      bond1:
        sw_port_profile: TRUNK_ALL
        bond_members:
          - swp1   # server 1, port 1
          - swp2

        # second server
      bond2:
        <<: *bd
        bond_members:
          - swp3

    interfaces:
      swp1:
        description: server 1
      swp5:
        subinterfaces:
          1001:      # reserved for the firewall
          1002:
            vlan: 1002
      swp6:
        subinterfaces:
      swp9:
        description: free
    """)
BOND1 = {"device": "leaf-07", "interface_name": "bond1", "interface_type": "bond", "description": "",
         "profile": "TRUNK_ALL", "bond_members": ["swp1", "swp2"], "evpn_mh_id": "", "lacp_bypass": False}
BOND2 = dict(BOND1, interface_name="bond2", bond_members=["swp3"], lacp_bypass=True)
SUBIF = {"device": "leaf-07", "interface_type": "subif", "description": "", "vlan_id": "", "ip": "", "vrf": "",
         "previous_bond": ""}


class Leaf(base.Inventory):
    def setUp(self):
        super().setUp()
        self.host.write_text(LEAF)


class MergedFlagTest(Leaf):
    def bond2(self):
        return self.data()["bonds"]["bond2"]

    def test_untouched_save_keeps_what_ansible_reads(self):
        was = self.data()
        self.ok(UPDATE_INTERFACE, BOND2)
        self.assertEqual(self.data(), was)
        self.assertIs(self.bond2()["lacp_bypass"], True)

    def test_flag_from_a_merge_key_is_switched_off_and_on_again(self):
        self.ok(UPDATE_INTERFACE, dict(BOND2, lacp_bypass=False))
        self.assertIs(self.bond2()["lacp_bypass"], False)
        self.assertIs(self.data()["bond_defaults"]["lacp_bypass"], True)
        self.assertRegex(self.host.read_text(), r"\n    <<: \*bd\n")
        self.ok(UPDATE_INTERFACE, BOND2)
        self.assertIs(self.bond2()["lacp_bypass"], True)


class ChangedMemberListTest(Leaf):
    def test_unchanged_list_leaves_the_file(self):
        self.ok(UPDATE_INTERFACE, BOND1)
        self.assertEqual(self.host.read_text(), LEAF)

    def test_member_comment_and_the_lines_after_the_list_stay(self):
        for members in (["swp1", "swp2", "swp9"], ["swp2", "swp1"], ["swp1"]):
            with self.subTest(members=members):
                self.host.write_text(LEAF)
                self.ok(UPDATE_INTERFACE, dict(BOND1, bond_members=members))
                text = self.host.read_text()
                self.assertEqual(self.data()["bonds"]["bond1"]["bond_members"], members)
                self.assertRegex(text, r"\n +- swp1 +# server 1, port 1\n")
                # still in front of bond2, which it introduces
                self.assertRegex(text, r"\n\n +# second server\n  bond2:\n")


class ValuelessSubinterfaceTest(Leaf):
    def test_untouched_save_leaves_the_file(self):
        self.ok(UPDATE_INTERFACE, dict(SUBIF, interface_name="swp5.1001"))
        self.assertEqual(self.host.read_text(), LEAF)

    def test_edit_is_written_under_it(self):
        self.ok(UPDATE_INTERFACE, dict(SUBIF, interface_name="swp5.1001", vlan_id="1001", ip="192.0.2.1/31"))
        subs = self.data()["interfaces"]["swp5"]["subinterfaces"]
        self.assertEqual(subs, {1001: {"vlan": 1001, "ip": "192.0.2.1/31"}, 1002: {"vlan": 1002}})
        self.assertIn("# reserved for the firewall", self.host.read_text())

    def test_sub_interface_is_created_under_a_key_without_a_value(self):
        self.ok(UPDATE_INTERFACE, dict(SUBIF, interface_name="swp6.2001", vlan_id="2001", ip="192.0.2.3/31",
                                       create=True))
        self.assertEqual(self.data()["interfaces"]["swp6"],
                         {"subinterfaces": {"2001": {"vlan": 2001, "ip": "192.0.2.3/31"}}})

    def test_existing_one_is_still_refused_on_create(self):
        result = run_action(UPDATE_INTERFACE, dict(SUBIF, interface_name="swp5.1001", create=True),
                            self.ansible_dir)
        self.assertIs(result.get("success"), False, result)
        self.assertIn("already exists", result["error"])
        self.assertEqual(self.host.read_text(), LEAF)


class ExternalPeerUnderValuelessKeyTest(base.ExternalPeerInventory):
    def test_peer_is_added_under_a_subinterfaces_key_without_a_value(self):
        self.host.write_text(EDGE + "  swp50:\n    description: spare\n    subinterfaces:\n")
        self.ok(ADD_EXTERNAL_PEER, {"device": "edge-01", "vrf": "BLUE", "interface": "swp50.1002",
                                    "vlan_id": 1002, "local_ip": "198.51.100.2/31",
                                    "remote_peer": "198.51.100.3"})
        self.assertEqual(self.data()["interfaces"]["swp50"], {"description": "spare", "subinterfaces": {
            1002: {"ip": "198.51.100.2/31", "vlan": 1002, "vrf": "BLUE"}}})

    def test_peer_is_moved_under_a_subinterfaces_key_without_a_value(self):
        self.host.write_text(EDGE + "  swp50:\n    description: spare\n    subinterfaces:\n")
        self.ok(UPDATE_EXTERNAL_PEER, dict(PEER, interface="swp50.1001"))
        self.assertEqual(self.data()["interfaces"]["swp50"], {"description": "spare", "subinterfaces": {
            1001: {"ip": "198.51.100.0/31", "vlan": 1001, "vrf": "BLUE"}}})


class ListedFlagTest(base.ExternalPeerInventory):
    def listed(self, spelling):
        text = EDGE.replace("          peer_group: External\n",
                            "          peer_group: External\n          soft_reconfiguration: %s\n" % spelling)
        self.assertNotEqual(text, EDGE)
        self.host.write_text(text)
        result = run_action(LIST_EXTERNAL_PEERS, {}, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        rows = [row for row in result["peers"] if row["remote_peer"] == "198.51.100.1"]
        self.assertEqual(len(rows), 1, result)
        return rows[0]["soft_reconfiguration"]

    def test_flag_is_listed_the_way_the_role_reads_it(self):
        # What a Jinja test of the value gives
        for spelling, state in (("true", True), ("yes", True), ("1", True), ('"no"', True), ("[a]", True),
                                ("false", False), ("no", False), ("0", False), ('""', False), ("~", False),
                                ("[]", False), ("{}", False)):
            with self.subTest(spelling=spelling):
                self.assertIs(self.listed(spelling), state)


class PageSourceTest(unittest.TestCase):
    def test_df_preference_select_is_not_required(self):
        # The browser would refuse the "Not set" entry of a required select:
        # its value is empty
        page = (ROOT / "html" / "fabric-config.html").read_text(encoding="utf-8")
        tag = re.search(r'<select id="evpn-mh-df-preference"[^>]*>', page).group(0)
        self.assertNotIn("required", tag)


if __name__ == "__main__":
    unittest.main()
