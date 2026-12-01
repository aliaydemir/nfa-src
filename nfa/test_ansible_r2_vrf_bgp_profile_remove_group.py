#!/usr/bin/env python3
"""Edit BGP Profile (update-bgp-profile): a save never leaves bgp_profiles.yaml unreadable.

ruamel writes a block mapping that carried a comment and was emptied as "{}"
at column 0, which is not YAML. Ansible loads bgp_profiles.yaml for every
host, so such a file stops generate and deploy for the whole inventory.
Removing the last peer group of a profile therefore drops the peer_groups key
(the role reads an absent key like an empty one). A profile whose only key it
was keeps the key with a plain empty mapping instead, because the emptied
profile would be written the same broken way. Any other save whose result
would not read back is refused before the file is replaced.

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
      COMMENTED:
        ipv4_unicast_af:
          redistribute_connected_routes: true
        peer_groups:
          # Why this group exists.
          ONLY:
            peer_type: external
      KEY_LINE:
        peer_groups:  # note on the key line
          ONLY:
            peer_type: external
      TWO:
        peer_groups:
          # first
          A:
            peer_type: external
          # second
          B:
            peer_type: external
      PLAIN:
        peer_groups:
          ONLY:
            peer_type: external
      TYPE5_ONLY:
        ipv4_unicast_af:
          # the only key of the block
          export_to_evpn_type5: true
      ABOVE_KEY:
        # eBGP to the WAN routers
        peer_groups:
          WAN:
            peer_type: external
      PROFILE_LINE:   # note on the profile line
        peer_groups:
          WAN:
            peer_type: external
      EVPN_TOO:
        # overlay
        l2vpn_evpn_af:
          enable_evpn: true
        peer_groups:
          # the only group
          WAN:
            peer_type: external
      LAST:
        l2vpn_evpn_af:
          enable_evpn: true
"""


class RemovePeerGroupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.file = self.ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml"
        self.file.parent.mkdir(parents=True)
        self.file.write_text(textwrap.dedent(PROFILES))

    def profiles(self):
        # Raises when the file is not YAML
        return YAML(typ="safe").load(self.file.read_text())["bgp_profiles"]

    def save(self, name, **form):
        # The fields saveBgpProfile() posts; every checkbox unticked unless given
        post = {"original_name": name, "profile_name": name, "redistribute_connected": False,
                "redistribute_static": False, "export_to_evpn_type5": False, "enable_evpn": False,
                "peer_groups": {}, "removed_peer_groups": []}
        post.update(form)
        return run_action(UPDATE_BGP_PROFILE_BODY, post, self.ansible_dir)

    def test_removing_the_last_peer_group_keeps_the_file_readable(self):
        for name, removed in (("COMMENTED", ["ONLY"]), ("KEY_LINE", ["ONLY"]),
                              ("TWO", ["A", "B"]), ("PLAIN", ["ONLY"])):
            with self.subTest(profile=name):
                before = self.profiles()
                form = {"removed_peer_groups": removed}
                if name == "COMMENTED":
                    form["redistribute_connected"] = True
                result = self.save(name, **form)
                self.assertIs(result["success"], True, result)
                after = self.profiles()
                self.assertFalse(after[name].get("peer_groups"))
                self.assertNotIn("\n{}", self.file.read_text())
                if not before[name].keys() - {"peer_groups"}:
                    # The only key stays, with the empty mapping next to it:
                    # ruamel 0.17 writes one left below a comment at column 0
                    self.assertIn("    peer_groups: {}", self.file.read_text())
                # The rest of the profile and every other profile are as they
                # were. A profile with nothing else keeps the key, empty.
                del before[name]["peer_groups"]
                if not before[name]:
                    before[name]["peer_groups"] = {}
                self.assertEqual(after, before)

    def test_removing_the_only_key_of_a_commented_profile_is_saved(self):
        # The comment sits on the profile, which the removal would leave
        # without a key: above peer_groups, on the profile line, or above an
        # l2vpn_evpn_af block that the same save removes (EVPN unticked)
        for name in ("ABOVE_KEY", "PROFILE_LINE", "EVPN_TOO"):
            with self.subTest(profile=name):
                before = self.profiles()
                result = self.save(name, removed_peer_groups=["WAN"])
                self.assertIs(result["success"], True, result)
                before[name] = {"peer_groups": {}}
                self.assertEqual(self.profiles(), before)
                text = self.file.read_text()
                self.assertNotIn("\n{}", text)
                # The comments of the profiles are still there
                for note in ("# eBGP to the WAN routers", "# note on the profile line", "# overlay"):
                    self.assertIn(note, text)

    def test_removing_one_of_two_groups_keeps_the_other(self):
        keep = {"B": {"peer_type": "external", "enable_bfd": False, "enable_evpn": False}}
        result = self.save("TWO", peer_groups=keep, removed_peer_groups=["A"])
        self.assertIs(result["success"], True, result)
        self.assertEqual(list(self.profiles()["TWO"]["peer_groups"]), ["B"])

    def test_a_save_that_would_not_read_back_is_refused_and_writes_nothing(self):
        text = self.file.read_text()
        # Unticks Export to EVPN Type-5, which empties the commented block
        result = self.save("TYPE5_ONLY")
        self.assertIs(result["success"], False, result)
        self.assertIn("BGP profile TYPE5_ONLY was not saved", result["error"])
        self.assertIn("bgp_profiles.yaml is unchanged", result["error"])
        self.assertEqual(self.file.read_text(), text)
        self.assertEqual([p.name for p in self.file.parent.iterdir()], ["bgp_profiles.yaml"])

    def test_a_value_with_an_ansible_tag_does_not_make_the_check_refuse(self):
        # The check reads the result back with a loader that takes !vault,
        # as the loader that read the file does
        self.file.write_text(textwrap.dedent("""\
            bgp_profiles:
              SECRET:
                peer_groups:
                  # exit
                  WAN:
                    peer_type: external
                    password: !vault |
                      $ANSIBLE_VAULT;1.1;AES256
                      6162636465666768
                  LAN:
                    peer_type: external
        """))
        keep = {"WAN": {"peer_type": "external", "enable_bfd": False, "enable_evpn": False}}
        result = self.save("SECRET", peer_groups=keep, removed_peer_groups=["LAN"])
        self.assertIs(result["success"], True, result)
        text = self.file.read_text()
        self.assertIn("password: !vault |\n", text)
        self.assertIn("6162636465666768", text)
        self.assertNotIn("LAN", text)


if __name__ == "__main__":
    unittest.main()
