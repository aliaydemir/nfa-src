#!/usr/bin/env python3
"""Edit BGP Profile (update-bgp-profile): peer_type and description are written only when the form changes them.

roles/nvue_yaml renders peer_type as remote-as, so the key can hold a remote
AS number as well as external or internal. The file has the number as an
integer and the dialog posts the text of its option: a save that leaves the
Type box alone must not rewrite the key, and a group that has no peer_type
gets none unless a type is picked. The Description box posts the stored value
as trimmed text, which must not retype it either: a number stays a number and
a plain yes, which Ansible reads as true, is not quoted into text.

The action's Python is taken verbatim from html/fabric-api.sh, through the
harness of test_fabric_api_integrity.py.
"""

from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

from test_fabric_api_integrity import _heredoc_body, run_action


UPDATE_BGP_PROFILE_BODY = _heredoc_body("update_bgp_profile() {")

PROFILES = """\
    bgp_profiles:
      EXIT:
        ipv4_unicast_af:
          redistribute_connected_routes: true
        peer_groups:
          FW_NUMBER:
            description: firewalls
            peer_type: 4200100200          # the AS of the firewalls
            peers:
              10.0.0.4:
                weight: 50
          FW_TEXT:
            description: 65010
            peer_type: "65010"
          NO_TYPE:
            description: yes
          INTERNAL:
            description: '  to the route reflectors  '
            peer_type: internal
"""


class BgpPeerTypeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.file = self.ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml"
        self.file.parent.mkdir(parents=True)
        self.file.write_text(textwrap.dedent(PROFILES))
        self.text = self.file.read_text()

    def groups(self):
        return YAML(typ="safe").load(self.file.read_text())["bgp_profiles"]["EXIT"]["peer_groups"]

    def post(self, peer_groups, removed=()):
        # The fields saveBgpProfile() posts for the profile as it is stored
        result = run_action(UPDATE_BGP_PROFILE_BODY, {
            "original_name": "EXIT", "profile_name": "EXIT", "redistribute_connected": True,
            "redistribute_static": False, "export_to_evpn_type5": False, "enable_evpn": False,
            "peer_groups": {name: {"enable_bfd": False, "enable_evpn": False, **form}
                            for name, form in peer_groups.items()},
            "removed_peer_groups": list(removed)}, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        return result

    def untouched(self, **changed):
        """What the dialog posts when nothing is touched: the text of the
        selected option, no peer_type for a group without one, and the
        description as the box shows it."""
        groups = {
            "FW_NUMBER": {"peer_type": "4200100200", "description": "firewalls", "peers": {"10.0.0.4": {}}},
            "FW_TEXT": {"peer_type": "65010", "description": "65010"},
            "NO_TYPE": {"description": "yes"},
            "INTERNAL": {"peer_type": "internal", "description": "to the route reflectors"},
        }
        groups.update(changed)
        return groups

    def test_untouched_save_leaves_the_file_as_it_is(self):
        self.post(self.untouched())
        self.assertEqual(self.file.read_text(), self.text)

    def test_number_stays_a_number_when_another_field_changes(self):
        self.post(self.untouched(FW_NUMBER={"peer_type": "4200100200", "description": "edge firewalls",
                                            "peers": {"10.0.0.4": {}}}))
        self.assertEqual(self.file.read_text(),
                         self.text.replace("description: firewalls\n", "description: edge firewalls\n"))
        self.assertEqual(self.groups()["FW_NUMBER"]["peer_type"], 4200100200)

    def test_picked_type_is_written(self):
        self.post(self.untouched(
            FW_NUMBER={"peer_type": "external", "description": "firewalls", "peers": {"10.0.0.4": {}}},
            NO_TYPE={"peer_type": "internal", "description": "yes"},
            INTERNAL={"peer_type": "external", "description": "to the route reflectors"}))
        groups = self.groups()
        self.assertEqual(groups["FW_NUMBER"]["peer_type"], "external")
        self.assertEqual(groups["NO_TYPE"]["peer_type"], "internal")
        self.assertEqual(groups["INTERNAL"]["peer_type"], "external")
        self.assertEqual(groups["FW_NUMBER"]["peers"], {"10.0.0.4": {"weight": 50}})
        self.assertEqual(groups["FW_TEXT"]["peer_type"], "65010")

    def test_empty_type_is_not_written(self):
        self.post(self.untouched(
            FW_NUMBER={"peer_type": "", "description": "firewalls", "peers": {"10.0.0.4": {}}},
            NO_TYPE={"peer_type": None, "description": "yes"}))
        self.assertEqual(self.file.read_text(), self.text)

    def test_renamed_group_keeps_the_number_as_a_number(self):
        # The form sends a rename as remove + add, with the text of the option
        groups = self.untouched()
        groups["FW_NEW"] = groups.pop("FW_NUMBER")
        self.post(groups, removed=["FW_NUMBER"])
        after = self.groups()
        self.assertNotIn("FW_NUMBER", after)
        self.assertEqual(after["FW_NEW"]["peer_type"], 4200100200)
        self.assertNotIn("'4200100200'", self.file.read_text())

    def test_changed_description_is_written(self):
        self.post(self.untouched(FW_TEXT={"peer_type": "65010", "description": "65011"},
                                 NO_TYPE={"description": "no remote-as"}))
        groups = self.groups()
        self.assertEqual(groups["FW_TEXT"]["description"], "65011")
        self.assertEqual(groups["NO_TYPE"], {"description": "no remote-as"})
        self.assertEqual(groups["INTERNAL"]["description"], "  to the route reflectors  ")


if __name__ == "__main__":
    unittest.main()
