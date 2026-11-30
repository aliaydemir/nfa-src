#!/usr/bin/env python3
"""Edit BGP Profile (update-bgp-profile): a save changes only what the form changed.

roles/nvue_yaml reads an absent key as "off" and prefers bfd.profile over
enable_bfd. The editor follows that reading: saving a profile as it is shown
adds no ipv4_unicast_af block, no false redistribute key and no enable_bfd
key, and BFD that comes from bfd.profile cannot be switched off by storing an
enable_bfd: false the role would ignore. A redistribute key that is written
the Ansible way (yes, on) keeps its meaning and its spelling.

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
      V6_ONLY:
        ipv6_unicast_af:
          redistribute_connected_routes: true
        l2vpn_evpn_af:
          enable_evpn: true
      NO_STATIC_KEY:
        ipv4_unicast_af:
          redistribute_connected_routes: false
      EDGE:
        ipv4_unicast_af:
          redistribute_connected_routes: true
          redistribute_static_routes: false
          route_import:
            from_vrf: [shared]
        peer_groups:
          WITH_PROFILE:
            peer_type: external
            bfd:
              profile: overlay
          LEGACY_ON:
            peer_type: external
            enable_bfd: true
          EXPLICIT_OFF:
            peer_type: external
            enable_bfd: false
          NO_BFD:
            peer_type: external
            peers:
              10.0.0.1:
                weight: 50
"""


def peer_group(enable_bfd, **extra):
    """A peer group as getPeerGroupsFromContainer() posts it."""
    return {"peer_type": "external", "enable_bfd": enable_bfd, "enable_evpn": False, **extra}


class BgpProfileEditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.file = self.ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml"
        self.file.parent.mkdir(parents=True)
        self.file.write_text(textwrap.dedent(PROFILES))
        self.before = self.profiles()

    def profiles(self):
        return YAML(typ="safe").load(self.file.read_text())["bgp_profiles"]

    def save(self, name, **form):
        # The fields saveBgpProfile() posts; every checkbox unticked unless given
        post = {"original_name": name, "profile_name": name, "redistribute_connected": False,
                "redistribute_static": False, "export_to_evpn_type5": False, "enable_evpn": False,
                "peer_groups": {}, "removed_peer_groups": []}
        post.update(form)
        return run_action(UPDATE_BGP_PROFILE_BODY, post, self.ansible_dir)

    def test_profile_without_ipv4_settings_gets_no_ipv4_block(self):
        result = self.save("V6_ONLY", enable_evpn=True)
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.profiles(), self.before)

    def test_absent_redistribute_key_is_not_added_as_false(self):
        result = self.save("NO_STATIC_KEY")
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.profiles(), self.before)

    def test_switching_redistribution_on_writes_only_that_key(self):
        result = self.save("V6_ONLY", enable_evpn=True, redistribute_connected=True)
        self.assertIs(result["success"], True, result)
        after = self.profiles()["V6_ONLY"]
        self.assertEqual(after["ipv4_unicast_af"], {"redistribute_connected_routes": True})
        self.assertEqual(after["ipv6_unicast_af"], self.before["V6_ONLY"]["ipv6_unicast_af"])

    def test_keys_that_exist_still_follow_the_form(self):
        result = self.save("EDGE", redistribute_connected=False, redistribute_static=True)
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.profiles()["EDGE"]["ipv4_unicast_af"],
                         {"redistribute_connected_routes": False, "redistribute_static_routes": True,
                          "route_import": {"from_vrf": ["shared"]}})

    def ansible_style(self, connected="yes", static="off"):
        """A profile whose flags use YAML 1.1 spellings, which this loader reads as text."""
        self.file.write_text(textwrap.dedent(f"""\
            bgp_profiles:
              ANSIBLE_STYLE:
                ipv4_unicast_af:
                  redistribute_connected_routes: {connected}
                  redistribute_static_routes: {static}
        """))
        return self.file.read_text()

    def test_flag_written_the_ansible_way_survives_an_unchanged_save(self):
        # Ansible (YAML 1.1) reads yes/on as true and no/off as false; the
        # dialog shows them that way and posts them back unchanged
        for connected, static in (("yes", "off"), ("On", "no"), ("YES", "false")):
            with self.subTest(connected=connected, static=static):
                text = self.ansible_style(connected, static)
                result = self.save("ANSIBLE_STYLE", redistribute_connected=True, redistribute_static=False)
                self.assertIs(result["success"], True, result)
                after = self.file.read_text()
                self.assertIn(f"redistribute_connected_routes: {connected}\n", after)
                self.assertIn(f"redistribute_static_routes: {static}\n", after)
                self.assertEqual(YAML(typ="safe").load(after), YAML(typ="safe").load(text))

    def test_flag_written_the_ansible_way_still_follows_the_form(self):
        self.ansible_style()
        result = self.save("ANSIBLE_STYLE", redistribute_connected=False, redistribute_static=True)
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.profiles()["ANSIBLE_STYLE"]["ipv4_unicast_af"],
                         {"redistribute_connected_routes": False, "redistribute_static_routes": True})

    def test_type5_export_alone_creates_a_block_with_only_that_key(self):
        result = self.save("V6_ONLY", enable_evpn=True, export_to_evpn_type5=True)
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.profiles()["V6_ONLY"]["ipv4_unicast_af"], {"export_to_evpn_type5": True})

    def test_unchanged_bfd_state_leaves_every_group_as_it_is(self):
        groups = {"WITH_PROFILE": peer_group(True), "LEGACY_ON": peer_group(True),
                  "EXPLICIT_OFF": peer_group(False),
                  "NO_BFD": peer_group(False, peers={"10.0.0.1": {}})}
        result = self.save("EDGE", redistribute_connected=True, peer_groups=groups)
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.profiles(), self.before)

    def test_bfd_follows_the_form_where_enable_bfd_decides(self):
        groups = {"NO_BFD": peer_group(True), "LEGACY_ON": peer_group(False)}
        result = self.save("EDGE", redistribute_connected=True, peer_groups=groups)
        self.assertIs(result["success"], True, result)
        after = self.profiles()["EDGE"]["peer_groups"]
        self.assertIs(after["NO_BFD"]["enable_bfd"], True)
        self.assertEqual(after["NO_BFD"]["peers"], {"10.0.0.1": {"weight": 50}})
        self.assertIs(after["LEGACY_ON"]["enable_bfd"], False)
        self.assertEqual(after["WITH_PROFILE"], self.before["EDGE"]["peer_groups"]["WITH_PROFILE"])

    def test_bfd_off_is_refused_where_bfd_profile_decides(self):
        text = self.file.read_text()
        groups = {"NO_BFD": peer_group(True), "WITH_PROFILE": peer_group(False)}
        result = self.save("EDGE", redistribute_connected=True, peer_groups=groups)
        self.assertIs(result["success"], False, result)
        self.assertEqual(
            result["error"],
            'Peer group WITH_PROFILE gets BFD from bfd.profile "overlay", which this form cannot '
            'switch off. Remove the bfd block of the peer group in bgp_profiles.yaml to disable BFD.')
        self.assertEqual(self.file.read_text(), text)

    def test_new_peer_group_stores_what_the_form_sent(self):
        groups = {"NEW": peer_group(True, peers=["swp1"])}
        result = self.save("V6_ONLY", enable_evpn=True, peer_groups=groups)
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.profiles()["V6_ONLY"]["peer_groups"]["NEW"],
                         {"peer_type": "external", "enable_bfd": True, "peers": ["swp1"]})
        new_off = {"NEW_OFF": peer_group(False)}
        self.assertIs(self.save("V6_ONLY", enable_evpn=True, peer_groups=new_off)["success"], True)
        self.assertEqual(self.profiles()["V6_ONLY"]["peer_groups"]["NEW_OFF"],
                         {"peer_type": "external", "enable_bfd": False})


if __name__ == "__main__":
    unittest.main()
