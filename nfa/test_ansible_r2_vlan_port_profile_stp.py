#!/usr/bin/env python3
"""Edit Port Profile (update-port-profile): the STP keys of an access profile.

The dialog sends an stp_* field only for a box the user changed. The action
writes only the fields it was sent, so a save that changed nothing (or only
the description) adds no stp_* key to the profile and flips none: the role
renders bpdu-guard, admin-edge and auto-edge from these keys.
"""

import sys
import tempfile
import unittest
from pathlib import Path

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_fabric_api_integrity import _heredoc_body, run_action  # noqa: E402

UPDATE_PORT_PROFILE_BODY = _heredoc_body("update_port_profile() {")

PORT_PROFILES = """\
---
sw_port_profiles:

  ACCESS_VLAN_720:
    description: as create-vlan writes it
    sw_port_mode: access
    access_vlan: 720
    stp_bpduguard: true

  ACCESS_BARE:
    sw_port_mode: access
    access_vlan: 3010

  ACCESS_NO_EDGE:
    sw_port_mode: access
    access_vlan: 3010
    stp_bpduguard: true
    stp_portadminedge: false
    stp_portautoedgedisable: false

  ACCESS_AUTO_EDGE:
    sw_port_mode: access
    access_vlan: 3010
    stp_portautoedge: true

  TRUNK_RANGE:
    description: uplink
    sw_port_mode: trunk
    stp_bpduguard: true
    trunk_allowed_vlan_list: [60-250]
"""
ACCESS_PROFILES = ("ACCESS_VLAN_720", "ACCESS_BARE", "ACCESS_NO_EDGE", "ACCESS_AUTO_EDGE")


class UpdateAccessProfileStpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        group_all.mkdir(parents=True)
        self.file = group_all / "sw_port_profiles.yaml"
        self.file.write_text(PORT_PROFILES)
        self.before = self.profiles()

    def profiles(self):
        return YAML(typ="safe").load(self.file.read_text())["sw_port_profiles"]

    def save(self, name, **fields):
        """The dialog's POST for an access profile; fields override or add to it."""
        stored = self.before[name]
        post = {"original_name": name, "profile_name": name, "sw_port_mode": "access",
                "description": stored.get("description", ""), "access_vlan": stored.get("access_vlan")}
        post.update(fields)
        result = run_action(UPDATE_PORT_PROFILE_BODY, post, self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        return self.profiles()[post["profile_name"]]

    def test_unchanged_save_adds_no_stp_key_and_flips_none(self):
        for name in ACCESS_PROFILES:
            with self.subTest(profile=name):
                self.assertEqual(self.save(name), self.before[name])

    def test_unchanged_save_keeps_the_file_as_it_is_written(self):
        # apart from the document start marker, which is not what this is about
        before = self.file.read_text().removeprefix("---\n")
        self.save("ACCESS_VLAN_720")
        self.assertEqual(self.file.read_text().removeprefix("---\n"), before)

    def test_description_only_edit_leaves_the_stp_keys_alone(self):
        for name in ACCESS_PROFILES:
            with self.subTest(profile=name):
                self.assertEqual(self.save(name, description="edited"), {**self.before[name], "description": "edited"})

    def test_only_the_submitted_box_is_written(self):
        self.assertEqual(self.save("ACCESS_VLAN_720", stp_portadminedge=True), {
            "description": "as create-vlan writes it", "sw_port_mode": "access", "access_vlan": 720,
            "stp_bpduguard": True, "stp_portadminedge": True})
        self.assertEqual(self.save("ACCESS_NO_EDGE", stp_bpduguard=False), {
            "sw_port_mode": "access", "access_vlan": 3010,
            "stp_bpduguard": False, "stp_portadminedge": False, "stp_portautoedgedisable": False})
        self.assertEqual(self.save("ACCESS_BARE", stp_bpduguard=True, stp_portadminedge=False), {
            "sw_port_mode": "access", "access_vlan": 3010, "stp_bpduguard": True, "stp_portadminedge": False})

    def test_all_three_fields_are_still_written_when_sent(self):
        self.assertEqual(
            self.save("ACCESS_BARE", stp_bpduguard=True, stp_portadminedge=True, stp_portautoedgedisable=True),
            {"sw_port_mode": "access", "access_vlan": 3010, "stp_bpduguard": True, "stp_portadminedge": True,
             "stp_portautoedgedisable": True})

    def test_trunk_switched_to_access_keeps_its_own_stp_keys(self):
        self.assertEqual(self.save("TRUNK_RANGE", access_vlan=3010), {
            "description": "uplink", "sw_port_mode": "access", "access_vlan": 3010, "stp_bpduguard": True})

    def test_rename_without_stp_fields_adds_none(self):
        self.assertEqual(self.save("ACCESS_BARE", profile_name="ACCESS_CONSOLE"), self.before["ACCESS_BARE"])
        self.assertNotIn("ACCESS_BARE", self.profiles())


if __name__ == "__main__":
    unittest.main()
