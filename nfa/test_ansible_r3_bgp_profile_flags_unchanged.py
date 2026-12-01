#!/usr/bin/env python3
"""Edit BGP Profile (update-bgp-profile): the two EVPN boxes write only what the form changes.

Ansible loads bgp_profiles.yaml as YAML 1.1, where yes and on are true and no
and off are false. The dialog shows export_to_evpn_type5 and
l2vpn_evpn_af.enable_evpn the way the role reads them and posts the state of
both boxes with every save. A box that is saved the way it opened leaves the
key as the file writes it: a yes is not respelled true, an explicit false is
not removed, and an l2vpn_evpn_af block that is off keeps its other keys.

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
      OVERLAY:
        ipv4_unicast_af:
          redistribute_connected_routes: yes
          redistribute_static_routes: no
          export_to_evpn_type5: yes   # tenant prefixes
        l2vpn_evpn_af:
          enable_evpn: On
      PLAIN:
        ipv4_unicast_af:
          redistribute_connected_routes: true
          export_to_evpn_type5: no
        l2vpn_evpn_af:
          enable_evpn: false   # switched off for the migration
          advertise_ipv4_unreachability: true
      UNREACH:
        ipv4_unicast_af:
          redistribute_connected_routes: true
        l2vpn_evpn_af:
          advertise_ipv4_unreachability: true
      BARE:
        ipv4_unicast_af:
          redistribute_connected_routes: true
"""

# The boxes as the dialog opens them (bgpFlagOn() of the page)
SHOWN = {
    "OVERLAY": {"redistribute_connected": True, "redistribute_static": False,
                "export_to_evpn_type5": True, "enable_evpn": True},
    "PLAIN": {"redistribute_connected": True, "redistribute_static": False,
              "export_to_evpn_type5": False, "enable_evpn": False},
    "UNREACH": {"redistribute_connected": True, "redistribute_static": False,
                "export_to_evpn_type5": False, "enable_evpn": False},
    "BARE": {"redistribute_connected": True, "redistribute_static": False,
             "export_to_evpn_type5": False, "enable_evpn": False},
}


class BgpProfileEvpnFlagsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.file = self.ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml"
        self.file.parent.mkdir(parents=True)
        self.file.write_text(textwrap.dedent(PROFILES))
        self.text = self.file.read_text()

    def profiles(self):
        return YAML(typ="safe").load(self.file.read_text())["bgp_profiles"]

    def save(self, name, **boxes):
        result = run_action(UPDATE_BGP_PROFILE_BODY, {
            "original_name": name, "profile_name": name, **SHOWN[name], **boxes,
            "peer_groups": {}, "removed_peer_groups": []}, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        return self.file.read_text()

    def test_untouched_save_writes_nothing(self):
        for name in SHOWN:
            with self.subTest(profile=name):
                self.assertEqual(self.save(name), self.text)

    def test_a_box_that_is_ticked_writes_true(self):
        text = self.save("PLAIN", export_to_evpn_type5=True, enable_evpn=True)
        self.assertEqual(text, self.text.replace(
            "export_to_evpn_type5: no\n", "export_to_evpn_type5: true\n").replace(
            "enable_evpn: false   # switched off for the migration", "enable_evpn: true    # switched off for the migration"))
        self.save("UNREACH", enable_evpn=True)
        self.assertEqual(self.profiles()["UNREACH"]["l2vpn_evpn_af"],
                         {"advertise_ipv4_unreachability": True, "enable_evpn": True})
        self.save("BARE", export_to_evpn_type5=True, enable_evpn=True)
        self.assertEqual(self.profiles()["BARE"], {
            "ipv4_unicast_af": {"redistribute_connected_routes": True, "export_to_evpn_type5": True},
            "l2vpn_evpn_af": {"enable_evpn": True}})

    def test_a_box_that_is_cleared_removes_the_key(self):
        text = self.save("OVERLAY", export_to_evpn_type5=False, enable_evpn=False)
        self.assertEqual(text, self.text.replace(
            "      export_to_evpn_type5: yes   # tenant prefixes\n", "").replace(
            "    l2vpn_evpn_af:\n      enable_evpn: On\n", ""))

    def test_one_box_changed_leaves_the_other_as_it_is_written(self):
        text = self.save("OVERLAY", enable_evpn=False)
        self.assertEqual(text, self.text.replace("    l2vpn_evpn_af:\n      enable_evpn: On\n", ""))


if __name__ == "__main__":
    unittest.main()
