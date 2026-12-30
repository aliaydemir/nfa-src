#!/usr/bin/env python3
"""Fabric Config, ports and bonds: a save that the switch or the fabric cannot use is refused.

A reader typed "swp4, swp50" as the members of a server bond: swp50 is an uplink and carries
the sub-interface to the firewall, and it joined. "lo", "SWP5" and the bond itself were taken
as well, an uplink got an access profile, and a sub-interface the address of another port.
Every one of them was "updated successfully", and Validate said nothing.
"""

import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ansible_config_interface_edit as fixture  # noqa: E402

UPDATE = fixture.UPDATE_INTERFACE_BODY
CREATE_BOND = fixture._heredoc_body("    create-bond)")
DELETE_BOND = fixture._heredoc_body("    delete-bond)")
DELETE_SUBINTERFACE = fixture._heredoc_body("    delete-subinterface)")
HOST = """\
vlan_templates: [SERVERS]
vrfs:
  default:
    bgp:
      peers: [swp49, swp50]
  BLUE: {}
interfaces:
  swp1:
    description: server one
    sw_port_profile: ACCESS_101
  # to the firewall
  swp3:
    ip: 10.70.0.1/30
    vrf: BLUE
  swp10:
    breakout: 4x25G
  swp10s0:
    sw_port_profile: ACCESS_101
  # uplinks, do not change
  swp49:
    description: spine01
  swp50:
    description: spine02
    subinterfaces:
      700:
        vlan: 700
        ip: 10.70.0.9/30
bonds:
  # hypervisors
  bond4:
    description: hypervisor-01
    bond_members: [swp4]
  # storage, keep
  bond6:
    bond_members: [swp6]
"""
VLANS = """\
vlan_profiles:
  SERVERS:
    vlans:
      101: {l2vni: 100101, vrf: BLUE, vrr_vip: 10.1.101.1/24, even_ip: 10.1.101.2/24, odd_ip: 10.1.101.3/24}
  ELSEWHERE:
    vlans:
      220: {l2vni: 100220}
"""
PORTS = """\
sw_port_profiles:
  ACCESS_101: {sw_port_mode: access, access_vlan: 101}
  ACCESS_220: {sw_port_mode: access, access_vlan: 220}
  TRUNK: {sw_port_mode: trunk, trunk_untagged: 220, trunk_allowed_vlan_list: [101, 220]}
  HYPERVISOR: {sw_port_mode: trunk, trunk_untagged: 1, trunk_allowed_vlan_list: [101]}
"""


class PortTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        inventory = self.root / "inventory"
        (inventory / "host_vars").mkdir(parents=True)
        (inventory / "group_vars/all").mkdir(parents=True)
        (inventory / "inventory.ini").write_text("[leaf]\nleaf01\n")
        (inventory / "group_vars/all/vlan_profiles.yaml").write_text(VLANS)
        (inventory / "group_vars/all/sw_port_profiles.yaml").write_text(PORTS)
        self.file = inventory / "host_vars/leaf01.yaml"
        self.file.write_text(HOST)

    def save(self, name, kind, **fields):
        return fixture.run_action(UPDATE, dict({"device": "leaf01", "interface_name": name, "interface_type": kind, "previous_bond": ""}, **fields), self.root)

    def config(self):
        return yaml.safe_load(self.file.read_text())

    def assert_refused(self, answer, *texts):
        self.assertFalse(answer["success"], answer)
        for text in texts:
            self.assertIn(text, answer["error"])
        self.assertEqual(self.file.read_text(), HOST)

    def bond4(self, *members):
        return self.save("bond4", "bond", description="hypervisor-01", profile="", bond_members=["swp4", *members])

    def test_a_bond_takes_ports_of_servers_only(self):
        for member, reason in (("swp49", "swp49 is a port of the fabric (BGP unnumbered peer in vrf default), so it cannot be a member of bond bond4"),
                               ("lo", "lo is not the name of a port, such as swp5"), ("SWP5", "SWP5 is not the name of a port"), ("bond4", "bond4 is not the name of a port"),
                               ("vlan101", "vlan101 is not the name"), ("swp10", "swp10 is broken out (4x25G); name one of its ports, such as swp10s0")):
            with self.subTest(member):
                self.assert_refused(self.bond4(member), reason, "Nothing was changed.")
        self.file.write_text(HOST.replace("[swp49, swp50]", "[swp49]"))
        refused = self.bond4("swp50")
        self.assertIn("swp50 carries sub-interfaces (swp50.700)", refused["error"])
        # The other way round: the port saved as a member
        self.file.write_text(HOST)
        self.assert_refused(self.save("swp49", "bond-member", target_bond="bond4"), "swp49 is a port of the fabric")
        self.assertTrue(self.bond4("swp5", "swp10s1")["success"])
        self.assertTrue(self.save("swp7", "bond-member", target_bond="bond4")["success"])
        self.assertEqual(self.config()["bonds"]["bond4"]["bond_members"], ["swp4", "swp5", "swp10s1", "swp7"])

    def test_a_member_from_before_stays_editable(self):
        self.file.write_text(HOST.replace("bond_members: [swp4]", "bond_members: [swp4, swp49]"))
        self.assertTrue(self.save("bond4", "bond", description="new", profile="", bond_members=["swp4", "swp49"])["success"])
        self.assertEqual(self.config()["bonds"]["bond4"]["description"], "new")

    def test_an_uplink_takes_no_vlan_profile(self):
        self.assert_refused(self.save("swp49", "l2", description="spine01", profile="ACCESS_101"), "swp49 is a port of the fabric", "cannot carry a VLAN profile")
        self.assertTrue(self.save("swp49", "l2", description="spine 1", profile="")["success"])

    def test_an_address_that_the_switch_has_already_is_refused(self):
        for name, kind, fields, problem in (("swp50.701", "subif", {"ip": "10.70.0.10/30"}, "10.70.0.10/30 overlaps 10.70.0.9/30 of swp50.700 in VRF default"),
                                            ("swp50.701", "subif", {"ip": "10.1.101.77/30", "vrf": "BLUE"}, "10.1.101.77/30 overlaps 10.1.101.1/24 of VLAN 101 in VRF BLUE"),
                                            ("swp50.701", "subif", {"ip": "10.9.9.1"}, "10.9.9.1 has no prefix length, such as /31"),
                                            ("swp5", "l3", {"ip": "10.70.0.1/30", "vrf": "BLUE"}, "10.70.0.1/30 overlaps 10.70.0.1/30 of swp3 in VRF BLUE")):
            with self.subTest(fields):
                self.assert_refused(self.save(name, kind, **dict({"vlan_id": 701, "vrf": ""}, **fields)), problem)
        # Another VRF is another network, and a port keeps the address it has
        self.assertTrue(self.save("swp50.701", "subif", vlan_id=701, ip="10.1.101.77/30", vrf="")["success"])
        self.assertTrue(self.save("swp3", "l3", ip="10.70.0.1/30", vrf="BLUE", description="firewall")["success"])
        # Unnumbered ports share one host address
        for port in ("swp20", "swp21"):
            self.assertTrue(self.save(port, "l3", ip="10.255.0.1/32")["success"])
        self.assertIn("10.255.0.1/31 overlaps 10.255.0.1/32 of swp20", self.save("swp22", "l3", ip="10.255.0.1/31")["error"])

    def test_a_profile_whose_vlan_the_device_lacks_is_noted(self):
        self.assertNotIn("warning", self.save("swp5", "l2", profile="ACCESS_101"))
        self.assertEqual(self.save("swp7", "l2", profile="ACCESS_220")["warning"], "leaf01 has no VLAN 220, which port profile ACCESS_220 needs. Assign that VLAN to leaf01 as well.")
        self.assertIn("needs as its untagged VLAN", self.save("bond6", "bond", profile="TRUNK", bond_members=["swp6"])["warning"])
        # VLAN 1 is on every bridge
        self.assertNotIn("warning", self.save("swp5", "l2", profile="HYPERVISOR"))
        # Only the description changed: said once is enough
        self.assertNotIn("warning", self.save("swp7", "l2", profile="ACCESS_220", description="new"))
        # The device may have its VLANs from a group
        (self.root / "inventory/group_vars/leaf.yaml").write_text("vlan_templates: [ELSEWHERE]\n")
        self.file.write_text(HOST.replace("vlan_templates: [SERVERS]\n", ""))
        self.assertNotIn("warning", self.save("swp5", "l2", profile="ACCESS_220"))

    def test_a_breakout_goes_after_its_ports(self):
        self.assert_refused(self.save("swp10", "breakout", breakout=""), "swp10s0 is still configured, and would not exist without the breakout")
        self.file.write_text(HOST.replace("swp10s0:", "swp10s3:").replace("[swp6]", "[swp6, swp10s2]"))
        self.assertIn("swp10s3, swp10s2 are still configured, and would not exist with breakout 2x50G", self.save("swp10", "breakout", breakout="2x50G")["error"])
        self.assertTrue(self.save("swp10", "breakout", breakout="4x10G")["success"])

    def test_a_member_of_a_bond_is_not_split(self):
        self.assert_refused(self.save("swp4", "breakout", breakout="2x"), "swp4 is a member of bond4, and would not exist with breakout 2x")
        self.assertTrue(self.save("swp4", "breakout", breakout="1x100G")["success"])

    def test_the_comments_of_the_file_stay_where_they_are(self):
        """"uplinks, do not change" ended up inside swp10s0, and the comment over bond6 vanished with bond4."""
        self.assertTrue(self.save("swp10s0", "l2", profile="ACCESS_101", description="new server")["success"])
        self.assertIn("    description: new server\n  # uplinks, do not change\n  swp49:\n", self.file.read_text())
        self.assertTrue(self.save("swp1", "l2", profile="", description="server one")["success"])
        self.assertIn("  swp1:\n    description: server one\n  # to the firewall\n  swp3:\n", self.file.read_text())
        self.assertTrue(self.save("bond4", "bond", description="", profile="ACCESS_101", bond_members=["swp4"], evpn_mh_id="")["success"])
        self.assertIn("  # storage, keep\n  bond6:\n", self.file.read_text())
        self.file.write_text(self.file.read_text() + "# the relays\ndhcp_relay: []\n")
        self.assertTrue(fixture.run_action(CREATE_BOND, {"device": "leaf01", "bond_name": "bond7"}, self.root)["success"])
        self.assertIn("    bond_members: []\n# the relays\ndhcp_relay: []\n", self.file.read_text())
        self.assertTrue(fixture.run_action(DELETE_BOND, {"device": "leaf01", "name": "bond4"}, self.root)["success"])
        self.assertIn("  # storage, keep\n  bond6:\n", self.file.read_text())
        for name in ("bond6", "bond7"):
            self.assertTrue(fixture.run_action(DELETE_BOND, {"device": "leaf01", "name": name}, self.root)["success"])
        self.assertNotIn("bonds", self.config())
        self.assertIn("# the relays\ndhcp_relay: []\n", self.file.read_text())

    def test_a_delete_of_what_a_colleague_changed_is_refused(self):
        """bond4 was deleted from a page of the morning. A colleague had given it to another server since."""
        seen = hashlib.sha256(self.file.read_bytes()).hexdigest()
        theirs = HOST.replace("hypervisor-01", "storage-07, do not touch")
        for body, name in ((DELETE_BOND, "bond4"), (DELETE_SUBINTERFACE, "swp50.700")):
            self.file.write_text(theirs)
            answer = fixture.run_action(body, {"device": "leaf01", "name": name, "expected_revision": seen}, self.root)
            self.assertTrue(answer["conflict"], answer)
            self.assertEqual(self.file.read_text(), theirs)
            self.file.write_text(HOST)
            self.assertTrue(fixture.run_action(body, {"device": "leaf01", "name": name, "expected_revision": seen}, self.root)["success"])


if __name__ == "__main__":
    unittest.main()
