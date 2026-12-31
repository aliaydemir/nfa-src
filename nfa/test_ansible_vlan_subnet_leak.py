#!/usr/bin/env python3
"""add-subnet-leak: a leak that cannot be written is refused, not reported as done.

NFA adds a leaked subnet to the prefix-list that has the same name as the
import route-map. When no device has such a prefix-list the action must say
so; success with count 0 is kept for "already present" only.
"""

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_fabric_api_integrity import _heredoc_body, run_action  # noqa: E402

ADD_BODY = _heredoc_body('    "add-subnet-leak")')
REMOVE_BODY = _heredoc_body('    "remove-subnet-leak")')

BGP_PROFILES = textwrap.dedent("""\
    bgp_profiles:
      TENANT_BLUE:
        ipv4_unicast_af:
          route_import:
            from_vrf:
              - RED
            route_map: BLUE_IMPORT
      TENANT_GREEN:
        ipv4_unicast_af:
          route_import:
            from_vrf:
              - RED
            route_map: GREEN_IMPORT
""")
# The import route-map matches a prefix-list with another name
OTHER_NAMED_LIST = textwrap.dedent("""\
    vrfs:
      BLUE:
        bgp:
          bgp_profile: TENANT_BLUE
    policies:
      prefix_list:
        DEFAULT_ONLY:
          10:
            match: 0.0.0.0/0
      route_map:
        BLUE_IMPORT:
          10:
            match:
              ip_prefix_list: DEFAULT_ONLY
""")
SAME_NAMED_LISTS = textwrap.dedent("""\
    vrfs:
      BLUE:
        bgp:
          bgp_profile: TENANT_BLUE
      GREEN:
        bgp:
          bgp_profile: TENANT_GREEN
    policies:
      prefix_list:
        BLUE_IMPORT:
          10:
            match: 10.10.0.0/24
            max_prefix_len: 32
        GREEN_IMPORT:
          10:
            match: 10.20.0.0/24
            max_prefix_len: 32
""")
LEAK = {"subnet": "10.33.0.0/24", "route_map": "BLUE_IMPORT"}


class AddSubnetLeakTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        group_all.mkdir(parents=True)
        (group_all / "bgp_profiles.yaml").write_text(BGP_PROFILES)
        self.leaf1 = self.host_vars / "leaf1.yaml"

    def assert_refused_for_missing_prefix_list(self, result):
        self.assertEqual(result, {
            "success": False,
            "error": "No device has a prefix-list named BLUE_IMPORT, so subnet 10.33.0.0/24 was not leaked. "
                     "NFA adds a leaked subnet to the prefix-list that has the same name as the import "
                     "route-map; edit route-map BLUE_IMPORT and its prefix-lists by hand in the device policies.",
            "devices_updated": [], "count": 0})

    def test_no_prefix_list_named_like_the_route_map_is_refused(self):
        self.leaf1.write_text(OTHER_NAMED_LIST)
        self.assert_refused_for_missing_prefix_list(run_action(ADD_BODY, LEAK, self.ansible_dir))
        self.assertEqual(self.leaf1.read_text(), OTHER_NAMED_LIST)

    def test_prefix_list_without_a_body_is_refused(self):
        text = "policies:\n  prefix_list:\n    BLUE_IMPORT:\n"
        self.leaf1.write_text(text)
        self.assert_refused_for_missing_prefix_list(run_action(ADD_BODY, LEAK, self.ansible_dir))
        self.assertEqual(self.leaf1.read_text(), text)

    def test_added_once_then_reported_as_already_present(self):
        self.leaf1.write_text(SAME_NAMED_LISTS)
        leaf2 = self.host_vars / "leaf2.yaml"
        leaf2.write_text(OTHER_NAMED_LIST)
        # leaf2 imports through BLUE_IMPORT as well, and nothing was said about it
        not_on = "Not leaked on leaf2: a VRF there imports through BLUE_IMPORT, but there is no prefix-list of that name in the file of the device."
        self.assertEqual(run_action(ADD_BODY, LEAK, self.ansible_dir), {
            "success": True, "not_on": not_on, "devices_updated": ["leaf1"], "count": 1, "already_present": [],
            "message": "Subnet 10.33.0.0/24 added to prefix-list BLUE_IMPORT on 1 device(s). " + not_on})
        stored = YAML(typ="safe").load(self.leaf1.read_text())["policies"]["prefix_list"]["BLUE_IMPORT"]
        self.assertEqual(stored[20], {"match": "10.33.0.0/24", "max_prefix_len": 32})

        after_first = self.leaf1.read_bytes()
        self.assertEqual(run_action(ADD_BODY, LEAK, self.ansible_dir), {
            "success": True, "not_on": not_on, "devices_updated": [], "count": 0, "already_present": ["leaf1"],
            "message": "Subnet 10.33.0.0/24 is already in prefix-list BLUE_IMPORT on 1 device(s); nothing to add. " + not_on})
        self.assertEqual(self.leaf1.read_bytes(), after_first)
        self.assertEqual(leaf2.read_text(), OTHER_NAMED_LIST)

    def test_a_device_without_that_import_is_not_named(self):
        self.leaf1.write_text(SAME_NAMED_LISTS)
        (self.host_vars / "leaf2.yaml").write_text(OTHER_NAMED_LIST.replace("TENANT_BLUE", "TENANT_GREEN"))
        result = run_action(ADD_BODY, LEAK, self.ansible_dir)
        self.assertEqual((result["not_on"], result["message"]), ("", "Subnet 10.33.0.0/24 added to prefix-list BLUE_IMPORT on 1 device(s)"))

    def test_only_the_devices_that_are_named_get_it(self):
        # The leak moves to another subnet, and leaf2 lacked it on purpose; leaf3 has no such list
        for name, text in (("leaf1", SAME_NAMED_LISTS), ("leaf2", SAME_NAMED_LISTS), ("leaf3", OTHER_NAMED_LIST)):
            (self.host_vars / f"{name}.yaml").write_text(text)
        result = run_action(ADD_BODY, dict(LEAK, devices=["leaf1"]), self.ansible_dir)
        self.assertEqual((result["devices_updated"], result["count"], result["not_on"]), (["leaf1"], 1, ""))
        self.assertEqual((self.host_vars / "leaf2.yaml").read_text(), SAME_NAMED_LISTS)
        refused = run_action(ADD_BODY, dict(LEAK, devices=["leaf3"]), self.ansible_dir)
        self.assertTrue(refused["error"].startswith("leaf3: there is no prefix-list named BLUE_IMPORT, so subnet 10.33.0.0/24 was not leaked."), refused)

    def group_leak(self):
        """leaf1 has a prefix-list of its own, leaf2 that of its group; both with the subnet."""
        entry = "  prefix_list:\n    BLUE_IMPORT:\n      10: {match: 10.33.0.0/24, max_prefix_len: 32}\n"
        vrfs = "vrfs:\n  BLUE: {bgp: {bgp_profile: TENANT_BLUE}}\n"
        (self.ansible_dir / "inventory" / "inventory.ini").write_text("[leaf]\nleaf1\nleaf2\n")
        (self.ansible_dir / "inventory" / "group_vars" / "leaf.yaml").write_text("common_policies:\n" + entry)
        self.leaf1.write_text(vrfs + "policies:\n" + entry)
        (self.host_vars / "leaf2.yaml").write_text(vrfs)

    def test_a_leak_from_the_list_of_a_group_is_not_called_removed(self):
        self.group_leak()
        still_in = "10.33.0.0/24 is still in the prefix-list BLUE_IMPORT of leaf2, which comes from group_vars/leaf.yaml. Remove the entry there, in Fabric Editor."
        for count, what in ((1, "removed from prefix-list BLUE_IMPORT on 1 device(s). "), (0, "was not present in prefix-list BLUE_IMPORT; nothing to remove. ")):
            result = run_action(REMOVE_BODY, LEAK, self.ansible_dir)
            self.assertEqual((result["count"], result["still_in"], result["message"]), (count, still_in, "Subnet 10.33.0.0/24 " + what + still_in))

    def test_a_device_with_the_list_of_its_group_is_leaked(self):
        self.group_leak()
        self.assertEqual(run_action(ADD_BODY, LEAK, self.ansible_dir)["not_on"], "")
        self.assertTrue(run_action(ADD_BODY, dict(LEAK, subnet="10.34.0.0/24"), self.ansible_dir)["not_on"].startswith("Not leaked on leaf2: "))

    def test_every_device_has_the_list_of_its_group(self):
        self.group_leak()
        self.leaf1.write_text("vrfs:\n  BLUE: {bgp: {bgp_profile: TENANT_BLUE}}\n")
        self.assertEqual(run_action(ADD_BODY, dict(LEAK, subnet="10.34.0.0/24"), self.ansible_dir), {
            "success": False, "devices_updated": [], "count": 0,
            "error": "Subnet 10.34.0.0/24 was not leaked. The prefix-list BLUE_IMPORT comes from group_vars/leaf.yaml, and NFA writes only "
                     "the lists in the files of the devices. Add the subnet there, in Fabric Editor."})

    def test_a_device_with_a_folder_is_named(self):
        # NFA writes host_vars/<device>.yaml only, and said that no device has the list, or nothing at all
        (self.ansible_dir / "inventory/inventory.ini").write_text("[leaf]\nleaf1.dc1.example.com\n")
        folder = self.host_vars / "leaf1.dc1.example.com"
        folder.mkdir()
        (folder / "main.yml").write_text(SAME_NAMED_LISTS)
        self.assertEqual(run_action(ADD_BODY, LEAK, self.ansible_dir)["error"],
                         "Subnet 10.33.0.0/24 was not leaked. The prefix-list BLUE_IMPORT comes from host_vars/leaf1.dc1.example.com, and NFA writes "
                         "only the lists in the files of the devices. Add the subnet there, in Fabric Editor.")
        removed = run_action(REMOVE_BODY, dict(LEAK, subnet="10.10.0.0/24"), self.ansible_dir)
        self.assertEqual((removed["success"], removed["count"], removed["still_in"]), (True, 0,
                         "10.10.0.0/24 is still in the prefix-list BLUE_IMPORT of leaf1.dc1.example.com, which comes from "
                         "host_vars/leaf1.dc1.example.com. Remove the entry there, in Fabric Editor."))

    def test_subnet_leaked_to_another_vrf_is_still_refused(self):
        self.leaf1.write_text(SAME_NAMED_LISTS)
        result = run_action(ADD_BODY, {"subnet": "10.20.0.0/24", "route_map": "BLUE_IMPORT"}, self.ansible_dir)
        self.assertFalse(result.get("success"), result)
        self.assertEqual(result["error"],
                         "Subnet 10.20.0.0/24 is already leaked to GREEN via prefix-list GREEN_IMPORT")
        self.assertEqual(self.leaf1.read_text(), SAME_NAMED_LISTS)

    def test_remove_stays_a_success_when_the_prefix_list_is_missing(self):
        self.leaf1.write_text(OTHER_NAMED_LIST)
        result = run_action(REMOVE_BODY, LEAK, self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["count"], 0)
        self.assertEqual(self.leaf1.read_text(), OTHER_NAMED_LIST)


if __name__ == "__main__":
    unittest.main()
