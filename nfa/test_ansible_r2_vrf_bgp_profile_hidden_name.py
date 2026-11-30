#!/usr/bin/env python3
"""A BGP profile cannot be created under, or renamed to, a name the pages hide.

The BGP Profiles table of the VRF page and the VRF profile lists leave out
every profile with UNDERLAY in its name. create-bgp-profile and a rename
through update-bgp-profile refuse such a name instead of confirming a profile
that can then not be viewed, edited, deleted or selected. A profile that
already carries such a name is saved under it.

The actions' Python is taken verbatim from html/fabric-api.sh, through the
harness of test_fabric_api_integrity.py.
"""

from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

from test_fabric_api_integrity import _heredoc_body, run_action


CREATE_BGP_PROFILE_BODY = _heredoc_body("create_bgp_profile() {")
UPDATE_BGP_PROFILE_BODY = _heredoc_body("update_bgp_profile() {")
GET_BGP_PROFILES_BODY = _heredoc_body("get_bgp_profiles() {", opener="python3 << 'PYTHON'\n")

PROFILES = """\
    bgp_profiles:
      OVERLAY_LEAF:
        ipv4_unicast_af:
          redistribute_connected_routes: true
      VxLAN_UNDERLAY_LEAF:
        ipv4_unicast_af:
          redistribute_connected_routes: true
      my_underlay_x:
        ipv4_unicast_af:
          redistribute_connected_routes: true
"""


class HiddenProfileNameTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.file = self.ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml"
        self.file.parent.mkdir(parents=True)
        self.file.write_text(textwrap.dedent(PROFILES))
        self.before = self.file.read_bytes()

    def names(self):
        return sorted(YAML(typ="safe").load(self.file.read_text())["bgp_profiles"])

    def update(self, original, name):
        return run_action(UPDATE_BGP_PROFILE_BODY, {
            "original_name": original, "profile_name": name, "redistribute_connected": True,
            "redistribute_static": False, "export_to_evpn_type5": False, "enable_evpn": False,
            "peer_groups": {}, "removed_peer_groups": []}, self.ansible_dir)

    def test_create_refuses_a_name_the_pages_hide(self):
        for name in ("TEST_UNDERLAY_X", "test_underlay_y", "Lab_Underlay_Leaf"):
            with self.subTest(name=name):
                result = run_action(CREATE_BGP_PROFILE_BODY, {"profile_name": name}, self.ansible_dir)
                self.assertIs(result["success"], False, result)
                self.assertIn(f"Profile name {name} contains UNDERLAY.", result["error"])
                self.assertIn("Use another name", result["error"])
                self.assertEqual(self.file.read_bytes(), self.before)

    def test_rename_refuses_a_name_the_pages_hide(self):
        for name in ("OVERLAY_UNDERLAY", "overlay_underlay"):
            with self.subTest(name=name):
                result = self.update("OVERLAY_LEAF", name)
                self.assertIs(result["success"], False, result)
                self.assertIn(f"Profile name {name} contains UNDERLAY.", result["error"])
                self.assertEqual(self.file.read_bytes(), self.before)

    def test_saving_a_stored_profile_under_its_own_name_is_not_a_rename(self):
        for name in ("VxLAN_UNDERLAY_LEAF", "my_underlay_x"):
            with self.subTest(name=name):
                result = self.update(name, name)
                self.assertIs(result["success"], True, result)
        self.assertEqual(self.names(), ["OVERLAY_LEAF", "VxLAN_UNDERLAY_LEAF", "my_underlay_x"])

    def test_other_names_are_created_renamed_and_listed(self):
        result = run_action(CREATE_BGP_PROFILE_BODY, {"profile_name": "TEST_OVERLAY_Z"}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        result = self.update("OVERLAY_LEAF", "OVERLAY_SPINE")
        self.assertIs(result["success"], True, result)
        listed = run_action(GET_BGP_PROFILES_BODY, {}, self.ansible_dir)
        self.assertIn({"name": "TEST_OVERLAY_Z"}, listed["profiles"])
        self.assertIn({"name": "OVERLAY_SPINE"}, listed["profiles"])


if __name__ == "__main__":
    unittest.main()
