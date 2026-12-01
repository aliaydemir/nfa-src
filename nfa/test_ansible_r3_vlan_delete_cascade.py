#!/usr/bin/env python3
"""delete-vlan and the ACCESS_VLAN_<id> port profile, create-vlan's reply.

create-vlan writes an ACCESS_VLAN_<id> port profile next to a new VLAN
profile, unless one is already there. delete-vlan takes that port profile
along only when it is the one create-vlan writes and nothing else needs it:

- a port or bond that still names it keeps it (the templates skip a dangling
  sw_port_profile and strip the bridge stanza of that port);
- a profile with settings create-vlan does not write was made or edited by
  hand and is kept;
- a VLAN ID that another VLAN profile or a vlan_unique group still defines
  keeps its port profile.

A port profile that stays is no reason to refuse: the VLAN profile goes, and
the reply names what was kept and why. The comment lines that follow a
deleted profile introduce the next one and stay in the file.

Made-up names.
"""

import sys
import tempfile
import unittest
from pathlib import Path

import yaml as pyyaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_ansible_r2_backend_comment_tail import (  # noqa: E402
    _heredoc_body, anchors, resaved, run_action)

CREATE_VLAN_BODY = _heredoc_body("create_vlan() {")
DELETE_VLAN_BODY = _heredoc_body("delete_vlan() {")

VLAN_PROFILES = """\
vlan_profiles:
  # NOTE-VLAN10
  VLAN_10:
    vlans:
      10:
        description: ten
        l2vni: 100010

  # NOTE-VLAN20 first line
  # NOTE-VLAN20 second line
  VLAN_20:
    vlans:
      20:
        description: twenty
        l2vni: 100020

  # NOTE-VLAN30
  VLAN_30:
    vlans:
      30:
        description: thirty
        l2vni: 100030
  VLAN_30_TWIN:
    vlans:
      30:
        description: thirty again

  # NOTE-PAIR
  VLAN_40_41:
    vlans:
      40:
        description: forty
      41:
        description: forty-one
"""
PORT_PROFILES = """\
sw_port_profiles:
  # NOTE-TRUNK
  TRUNK_ALL:
    sw_port_mode: trunk
    trunk_allowed_vlan_all: true

  # NOTE-ACCESS10
  ACCESS_VLAN_10:
    description: ten
    sw_port_mode: access
    access_vlan: 10
    stp_bpduguard: true
    stp_portadminedge: true

  # NOTE-ACCESS20
  ACCESS_VLAN_20:
    description: twenty
    sw_port_mode: access
    access_vlan: 20
    stp_bpduguard: true

  # NOTE-ACCESS30
  ACCESS_VLAN_30:
    description: thirty
    sw_port_mode: access
    access_vlan: 30
    stp_bpduguard: true

  # NOTE-ACCESS40
  ACCESS_VLAN_40:
    sw_port_mode: access
    access_vlan: 400
  ACCESS_VLAN_41:
    description: forty-one
    sw_port_mode: access
    access_vlan: 41
    stp_bpduguard: false

  # NOTE-ACCESS60
  ACCESS_VLAN_60:
    description: written by hand
    sw_port_mode: access
    access_vlan: 60
    stp_bpduguard: true
    stp_portautoedgedisable: true
"""
NEW_VLAN_60 = {"vlan_id": 60, "profile_name": "VLAN_60", "description": "sixty", "l2vni": 100060,
               "stp_bpduguard": True, "svi_enabled": False, "vrr_enabled": False}


class CascadeTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.inventory = self.ansible_dir / "inventory"
        self.group_all = self.inventory / "group_vars" / "all"
        self.group_all.mkdir(parents=True)
        self.host_vars = self.inventory / "host_vars"
        self.host_vars.mkdir()
        self.vlan_file = self.group_all / "vlan_profiles.yaml"
        self.port_file = self.group_all / "sw_port_profiles.yaml"
        self.vlan_file.write_text(VLAN_PROFILES)
        self.port_file.write_text(PORT_PROFILES)

    def delete(self, profile):
        return run_action(DELETE_VLAN_BODY, {"profile_name": profile}, self.ansible_dir)

    def create(self, data):
        return run_action(CREATE_VLAN_BODY, data, self.ansible_dir)

    def vlan_profiles(self):
        return pyyaml.safe_load(self.vlan_file.read_text())["vlan_profiles"]

    def port_profiles(self):
        return pyyaml.safe_load(self.port_file.read_text())["sw_port_profiles"]

    def assert_deleted(self, result, profile, kept):
        self.assertIs(result.get("success"), True, result)
        self.assertNotIn(profile, self.vlan_profiles())
        self.assertEqual(result.get("port_profiles_kept", []), kept)


class DeleteVlanPortProfileTest(CascadeTestBase):
    def test_the_port_profile_create_vlan_writes_goes_with_the_vlan(self):
        result = self.delete("VLAN_20")
        self.assert_deleted(result, "VLAN_20", [])
        self.assertEqual((result["port_profile"], result["port_profile_deleted"]), ("ACCESS_VLAN_20", True))
        self.assertEqual(list(self.port_profiles()),
                         ["TRUNK_ALL", "ACCESS_VLAN_10", "ACCESS_VLAN_30", "ACCESS_VLAN_40", "ACCESS_VLAN_41",
                          "ACCESS_VLAN_60"])

    def test_a_port_profile_in_use_is_kept_and_does_not_block(self):
        # the ports are on a device that has VLAN 20 of its own, not from the profile
        (self.host_vars / "rack1.yaml").write_text(
            "vlan_unique:\n  local:\n    vlans:\n      20:\n        description: local\n"
            "interfaces:\n  swp1:\n    sw_port_profile: ACCESS_VLAN_20\n"
            "bonds:\n  bond1:\n    sw_port_profile: ACCESS_VLAN_20\n")
        before = self.port_file.read_bytes()
        result = self.delete("VLAN_20")
        self.assert_deleted(result, "VLAN_20", [
            {"profile": "ACCESS_VLAN_20", "reason": "it is still used by 2 port(s)"}])
        self.assertIs(result["port_profile_deleted"], False)
        self.assertEqual(self.port_file.read_bytes(), before)

    def test_a_port_profile_with_settings_of_its_own_is_kept(self):
        before = self.port_file.read_bytes()
        result = self.delete("VLAN_10")
        self.assert_deleted(result, "VLAN_10", [
            {"profile": "ACCESS_VLAN_10", "reason": "it has settings Create VLAN does not write (stp_portadminedge)"}])
        self.assertIs(result["port_profile_deleted"], False)
        self.assertEqual(self.port_file.read_bytes(), before)

    def test_a_port_profile_of_a_vlan_another_profile_defines_is_kept(self):
        before = self.port_file.read_bytes()
        result = self.delete("VLAN_30")
        self.assert_deleted(result, "VLAN_30", [
            {"profile": "ACCESS_VLAN_30", "reason": "VLAN 30 is still defined by VLAN profile VLAN_30_TWIN"}])
        self.assertEqual(self.port_file.read_bytes(), before)

    def test_a_port_profile_of_a_vlan_a_device_defines_itself_is_kept(self):
        before = self.port_file.read_bytes()
        cases = {
            "host_vars/rack1.yaml": "VLAN 20 is still defined by vlan_unique of rack1",
            "group_vars/racks.yml": "VLAN 20 is still defined by vlan_unique in group_vars/racks.yml",
        }
        for path, reason in cases.items():
            with self.subTest(file=path):
                self.vlan_file.write_text(VLAN_PROFILES)
                (self.inventory / path).write_text("vlan_unique:\n  local:\n    vlans:\n      20:\n"
                                                   "        description: local\n")
                result = self.delete("VLAN_20")
                self.assert_deleted(result, "VLAN_20", [{"profile": "ACCESS_VLAN_20", "reason": reason}])
                self.assertEqual(self.port_file.read_bytes(), before)
                (self.inventory / path).unlink()

    def test_each_vlan_of_a_profile_is_judged_on_its_own(self):
        result = self.delete("VLAN_40_41")
        self.assert_deleted(result, "VLAN_40_41", [
            {"profile": "ACCESS_VLAN_40", "reason": "it is not an access profile for VLAN 40"}])
        # port_profile names one that was deleted
        self.assertEqual((result["port_profile"], result["port_profile_deleted"]), ("ACCESS_VLAN_41", True))
        self.assertIn("ACCESS_VLAN_40", self.port_profiles())
        self.assertNotIn("ACCESS_VLAN_41", self.port_profiles())

    def test_a_vlan_without_a_port_profile_reports_none_deleted(self):
        self.port_file.write_text("sw_port_profiles:\n  TRUNK_ALL:\n    sw_port_mode: trunk\n")
        before = self.port_file.read_bytes()
        result = self.delete("VLAN_20")
        self.assert_deleted(result, "VLAN_20", [])
        self.assertEqual((result["port_profile"], result["port_profile_deleted"]), ("ACCESS_VLAN_20", False))
        self.assertEqual(self.port_file.read_bytes(), before)

    def test_a_device_that_carries_the_profile_and_uses_the_vlan_still_blocks(self):
        (self.host_vars / "leaf1.yaml").write_text(
            "vlan_templates:\n  - VLAN_20\ninterfaces:\n  swp1:\n    sw_port_profile: ACCESS_VLAN_20\n")
        before = self.vlan_file.read_bytes(), self.port_file.read_bytes()
        result = self.delete("VLAN_20")
        self.assertIs(result["success"], False)
        self.assertIn("1 device(s) would lose a VLAN they still use: leaf1 (1 access port(s): swp1)", result["error"])
        self.assertEqual((self.vlan_file.read_bytes(), self.port_file.read_bytes()), before)

    GROUP_BOND = "bonds:\n  bond7:\n    bond_members: [swp30]\n    sw_port_profile: ACCESS_VLAN_20\n"

    def test_a_port_of_a_group_file_on_the_vlan_blocks_as_well(self):
        # the device has no bonds of its own, so it may have those of the group
        # file: it would keep an access port on a VLAN its bridge no longer has
        (self.inventory / "group_vars" / "racks.yaml").write_text(self.GROUP_BOND)
        leaf = self.host_vars / "leaf1.yaml"
        leaf.write_text("vlan_templates:\n  - VLAN_20\ninterfaces:\n  swp1:\n    sw_port_profile: TRUNK_ALL\n")
        before = self.vlan_file.read_bytes(), self.port_file.read_bytes(), leaf.read_bytes()
        result = self.delete("VLAN_20")
        self.assertIs(result["success"], False)
        self.assertEqual(result["error"], (
            "Cannot delete VLAN profile VLAN_20: 1 device(s) would lose a VLAN they still use: "
            "leaf1 (1 access port(s): bond7 in group_vars/racks.yaml). Move the ports to another port profile first."))
        self.assertEqual(result["references"], [{"device": "leaf1", "services": [], "ports": [
            {"vlan": 20, "port": "bond7", "profile": "ACCESS_VLAN_20", "file": "group_vars/racks.yaml"}]}])
        self.assertEqual((self.vlan_file.read_bytes(), self.port_file.read_bytes(), leaf.read_bytes()), before)

    def test_a_device_with_bonds_of_its_own_does_not_have_those_of_a_group_file(self):
        (self.inventory / "group_vars" / "racks.yaml").write_text(self.GROUP_BOND)
        (self.host_vars / "leaf1.yaml").write_text(
            "vlan_templates:\n  - VLAN_20\nbonds:\n  bond1:\n    sw_port_profile: TRUNK_ALL\n")
        result = self.delete("VLAN_20")
        self.assert_deleted(result, "VLAN_20", [
            {"profile": "ACCESS_VLAN_20", "reason": "it is still used by 1 port(s)"}])
        self.assertEqual(result["updated_hosts"], ["leaf1"])

    def test_a_port_of_a_group_file_does_not_block_while_no_device_loses_the_vlan(self):
        (self.inventory / "group_vars" / "racks.yaml").write_text(self.GROUP_BOND)
        (self.host_vars / "leaf1.yaml").write_text("vlan_templates:\n  - VLAN_10\n")
        (self.host_vars / "leaf2.yaml").write_text(
            "vlan_templates:\n  - VLAN_20\nvlan_unique:\n  local:\n    vlans:\n      20:\n        description: own\n")
        result = self.delete("VLAN_20")
        self.assert_deleted(result, "VLAN_20", [
            {"profile": "ACCESS_VLAN_20", "reason": "it is still used by 1 port(s)"}])


class DeleteVlanCommentsTest(CascadeTestBase):
    def test_the_comments_of_the_next_profiles_stay(self):
        self.assert_deleted(self.delete("VLAN_20"), "VLAN_20", [])
        found = anchors(self.vlan_file.read_text())
        self.assertEqual(found["# NOTE-VLAN30"], "VLAN_30:")
        self.assertEqual(found["# NOTE-PAIR"], "VLAN_40_41:")
        found = anchors(self.port_file.read_text())
        self.assertEqual(found["# NOTE-ACCESS30"], "ACCESS_VLAN_30:")
        self.assertEqual(found["# NOTE-ACCESS10"], "ACCESS_VLAN_10:")

    def test_the_comments_of_the_profile_after_the_first_one_stay(self):
        # the first profile has no profile in front that could take the lines
        # over; here the port profile that goes with the VLAN is the first too
        self.port_file.write_text(
            "sw_port_profiles:\n  # NOTE-ACCESS10\n  ACCESS_VLAN_10:\n    description: ten\n"
            "    sw_port_mode: access\n    access_vlan: 10\n    stp_bpduguard: true\n\n"
            "  # NOTE-TRUNK\n  TRUNK_ALL:\n    sw_port_mode: trunk\n    trunk_allowed_vlan_all: true\n")
        self.assertIs(self.delete("VLAN_10")["port_profile_deleted"], True)
        found = anchors(self.vlan_file.read_text())
        self.assertEqual(found["# NOTE-VLAN20 first line"], "VLAN_20:")
        self.assertEqual(found["# NOTE-VLAN20 second line"], "VLAN_20:")
        self.assertEqual(list(self.vlan_profiles())[0], "VLAN_20")
        # nothing but the five lines of the profile is gone
        kept = [line for line in resaved(VLAN_PROFILES).splitlines(True)
                if line.strip() not in ("VLAN_10:", "10:", "description: ten", "l2vni: 100010")]
        kept.remove("    vlans:\n")
        self.assertEqual(self.vlan_file.read_text(), "".join(kept))
        found = anchors(self.port_file.read_text())
        self.assertEqual(found["# NOTE-TRUNK"], "TRUNK_ALL:")
        self.assertEqual(list(self.port_profiles())[0], "TRUNK_ALL")

    def test_the_only_profile_under_a_comment_leaves_a_file_that_parses(self):
        # ruamel writes the emptied mapping as {} at column 0 behind the comment
        self.vlan_file.write_text("vlan_profiles:\n  # NOTE-ONLY\n  VLAN_20:\n    vlans:\n      20:\n"
                                  "        description: twenty\nvxlan_int:\n  red: 3001\n")
        result = self.delete("VLAN_20")
        self.assertIs(result.get("success"), True, result)
        self.assertEqual(pyyaml.safe_load(self.vlan_file.read_text()), {"vlan_profiles": {}, "vxlan_int": {"red": 3001}})
        self.assertIn("# NOTE-ONLY", self.vlan_file.read_text())


class CreateDeleteRoundTripTest(CascadeTestBase):
    def test_create_says_that_the_port_profile_is_new(self):
        result = self.create(dict(NEW_VLAN_60, vlan_id=70, profile_name="VLAN_70", l2vni=100070))
        self.assertEqual(result, {"success": True, "message": "VLAN 70 created successfully",
                                  "vlan_profile": "VLAN_70", "port_profile": "ACCESS_VLAN_70",
                                  "port_profile_created": True})
        self.assertEqual(self.port_profiles()["ACCESS_VLAN_70"], {
            "description": "sixty", "sw_port_mode": "access", "access_vlan": 70, "stp_bpduguard": True})

    def test_create_says_that_the_port_profile_was_already_there(self):
        before = self.port_file.read_bytes()
        result = self.create(NEW_VLAN_60)
        self.assertEqual(result, {"success": True, "message": "VLAN 60 created successfully",
                                  "vlan_profile": "VLAN_60", "port_profile": "ACCESS_VLAN_60",
                                  "port_profile_created": False})
        self.assertEqual(self.port_file.read_bytes(), before)

    def test_create_then_delete_leaves_a_port_profile_that_was_already_there(self):
        self.assertIs(self.create(NEW_VLAN_60)["success"], True)
        result = self.delete("VLAN_60")
        self.assert_deleted(result, "VLAN_60", [{
            "profile": "ACCESS_VLAN_60",
            "reason": "it has settings Create VLAN does not write (stp_portautoedgedisable)"}])
        self.assertEqual(self.port_file.read_text(), PORT_PROFILES)
        self.assertEqual(self.vlan_file.read_text(), resaved(VLAN_PROFILES))

    def test_create_then_delete_takes_the_port_profile_it_made(self):
        self.assertIs(self.create(dict(NEW_VLAN_60, vlan_id=70, profile_name="VLAN_70", l2vni=100070))["success"], True)
        result = self.delete("VLAN_70")
        self.assert_deleted(result, "VLAN_70", [])
        self.assertEqual((result["port_profile"], result["port_profile_deleted"]), ("ACCESS_VLAN_70", True))
        self.assertEqual(self.port_file.read_text(), resaved(PORT_PROFILES))
        self.assertEqual(self.vlan_file.read_text(), resaved(VLAN_PROFILES))

    def test_a_vlan_created_next_to_a_port_profile_in_use_can_be_deleted(self):
        # the ports are on a device that defines VLAN 60 itself
        (self.host_vars / "rack1.yaml").write_text(
            "vlan_unique:\n  local:\n    vlans:\n      60:\n        description: local\n"
            "interfaces:\n  swp1:\n    sw_port_profile: ACCESS_VLAN_60\n")
        self.assertIs(self.create(NEW_VLAN_60)["success"], True)
        result = self.delete("VLAN_60")
        self.assert_deleted(result, "VLAN_60", [
            {"profile": "ACCESS_VLAN_60", "reason": "it is still used by 1 port(s)"}])
        self.assertEqual(self.port_file.read_text(), PORT_PROFILES)


if __name__ == "__main__":
    unittest.main()
