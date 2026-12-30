#!/usr/bin/env python3
"""Edit Port Profile (update-port-profile): what is written for the trunk VLAN list.

trunk_allowed_vlan_list holds VLAN IDs and ranges ("100-199"). A save must
store what it was sent, refuse anything else, and leave an unchanged list as
it is written in the file. An entry sent twice is stored once: the role
renders one bridge VLAN key per entry.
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

  TRUNK_RANGE:
    description: uplink
    sw_port_mode: trunk
    stp_bpduguard: true
    trunk_allowed_vlan_list: [60-250]

  ACCESS_HOST_LOCAL:
    sw_port_mode: access
    access_vlan: 3010
"""


class UpdatePortProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        group_all.mkdir(parents=True)
        self.file = group_all / "sw_port_profiles.yaml"
        self.file.write_text(PORT_PROFILES)

    def update_trunk(self, **fields):
        post = {"original_name": "TRUNK_RANGE", "profile_name": "TRUNK_RANGE",
                "description": "uplink", "sw_port_mode": "trunk"}
        post.update(fields)
        return run_action(UPDATE_PORT_PROFILE_BODY, post, self.ansible_dir)

    def profile(self, name="TRUNK_RANGE"):
        return YAML(typ="safe").load(self.file.read_text())["sw_port_profiles"][name]

    def test_a_range_entry_is_written_back_as_the_range(self):
        result = self.update_trunk(trunk_allowed_vlans=["60-250"])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profile()["trunk_allowed_vlan_list"], ["60-250"])
        self.assertTrue(self.profile()["stp_bpduguard"])

    def test_the_answer_names_every_device_with_the_profile(self):
        """Changed in VLAN Report, four leaves changed with it, and nothing said so."""
        host_vars = self.ansible_dir / "inventory" / "host_vars"
        host_vars.mkdir()
        port = "{sw_port_profile: TRUNK_RANGE}"
        (host_vars / "leaf1.yaml").write_text(f"interfaces: {{swp1: {port}, swp2: {port}}}\n")
        (host_vars / "leaf2.yaml").write_text(f"bonds: {{bond1: {port}}}\n")
        (host_vars / "leaf3.yaml").write_text("interfaces: {swp1: {sw_port_profile: ACCESS_HOST_LOCAL}}\n")
        self.assertEqual(self.update_trunk(trunk_allowed_vlans=["60-250"])["devices"], ["leaf1", "leaf2"])
        ports = self.ansible_dir / "inventory/group_vars/leafs/ports.yaml"
        ports.parent.mkdir(parents=True)
        ports.write_text(f"interfaces: {{swp9: {port}}}\n")
        renamed = self.update_trunk(profile_name="RENAMED", trunk_allowed_vlans=["60-250"])
        self.assertEqual((renamed["devices"], renamed["group_files"]), (["leaf1", "leaf2"], ["group_vars/leafs/ports.yaml"]))

    def test_an_unchanged_list_keeps_its_line(self):
        self.assertTrue(self.update_trunk(trunk_allowed_vlans=["60-250"]).get("success"))
        self.assertIn("    trunk_allowed_vlan_list: [60-250]\n", self.file.read_text())

    def test_ids_and_ranges_can_be_mixed(self):
        result = self.update_trunk(trunk_allowed_vlans=[100, "300-399", "3010", " 7 "])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profile()["trunk_allowed_vlan_list"], [100, "300-399", 3010, 7])

    def test_a_range_is_stored_without_leading_zeros(self):
        result = self.update_trunk(trunk_allowed_vlans=["060-0250", " 0300-399 "])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profile()["trunk_allowed_vlan_list"], ["60-250", "300-399"])

    def test_an_entry_sent_twice_is_stored_once(self):
        # the dialog offers a VLAN ID once per VLAN profile that defines it
        result = self.update_trunk(trunk_allowed_vlans=[601, 602, 602, "602", "300-399", "0300-399"])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profile()["trunk_allowed_vlan_list"], [601, 602, "300-399"])

    def test_a_repeated_entry_does_not_rewrite_an_unchanged_list(self):
        self.assertTrue(self.update_trunk(trunk_allowed_vlans=["60-250", "60-250"]).get("success"))
        self.assertIn("    trunk_allowed_vlan_list: [60-250]\n", self.file.read_text())

    def test_anything_else_is_refused_and_nothing_is_written(self):
        before = self.file.read_bytes()
        for bad in ("abc", 0, 4095, "250-60", "100-100", "60-4095", "60-", "1-2-3", None, True, 1.5, [100],
                    # digits of another script: int() reads them as 60-250, the role would render the text
                    "\u0666\u0660-\u0662\u0665\u0660", "60-\u0662\u0665\u0660"):
            with self.subTest(entry=bad):
                result = self.update_trunk(trunk_allowed_vlans=[100, bad])
                self.assertEqual(result, {
                    "success": False,
                    "error": f"Invalid allowed VLAN {bad!r} (must be 1-4094 or a range like 100-199)"})
                self.assertEqual(self.file.read_bytes(), before)

    def test_a_bare_value_instead_of_a_list_is_refused(self):
        before = self.file.read_bytes()
        result = self.update_trunk(trunk_allowed_vlans="60-250")
        self.assertEqual(result, {"success": False, "error": "Allowed VLANs must be a list"})
        self.assertEqual(self.file.read_bytes(), before)

    def test_allow_all_wins_over_the_list_and_an_empty_selection_removes_it(self):
        self.assertTrue(self.update_trunk(trunk_allowed_vlan_all=True, trunk_allowed_vlans=["junk"]).get("success"))
        self.assertIs(self.profile().get("trunk_allowed_vlan_all"), True)
        self.assertNotIn("trunk_allowed_vlan_list", self.profile())
        self.assertTrue(self.update_trunk(trunk_allowed_vlans=[]).get("success"))
        self.assertNotIn("trunk_allowed_vlan_list", self.profile())
        self.assertNotIn("trunk_allowed_vlan_all", self.profile())

    def test_access_vlan_outside_the_vlan_profiles_round_trips(self):
        post = {"original_name": "ACCESS_HOST_LOCAL", "profile_name": "ACCESS_HOST_LOCAL",
                "description": "console", "sw_port_mode": "access", "access_vlan": 3010,
                "stp_bpduguard": True, "stp_portadminedge": True, "stp_portautoedgedisable": True}
        self.assertTrue(run_action(UPDATE_PORT_PROFILE_BODY, post, self.ansible_dir).get("success"))
        self.assertEqual(self.profile("ACCESS_HOST_LOCAL")["access_vlan"], 3010)
        self.assertEqual(self.profile("ACCESS_HOST_LOCAL")["description"], "console")
        before = self.file.read_bytes()
        post["access_vlan"] = "{{ mgmt_vlan }}"
        result = run_action(UPDATE_PORT_PROFILE_BODY, post, self.ansible_dir)
        self.assertEqual(result, {"success": False, "error": "Invalid access VLAN (must be 1-4094)"})
        self.assertEqual(self.file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
