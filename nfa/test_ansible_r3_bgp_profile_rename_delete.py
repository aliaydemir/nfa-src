#!/usr/bin/env python3
"""BGP profiles: a rename keeps the place of the profile, a delete leaves a file that reads back.

update-bgp-profile: ruamel holds the comment lines that introduce a profile
behind the profile in front of it. A renamed profile that is taken out and
added again moves to the end of the file and takes the comment of the profile
after it along, so the rename happens in place.

delete-bgp-profile: ruamel writes an emptied block mapping whose key still
carries a comment as "{}" at column 0, which no YAML reader takes. Ansible
loads bgp_profiles.yaml for every host, so deleting the only profile under a
comment must leave a readable file, and a result that does not read back is
never written.

The Python of both actions is taken verbatim from html/fabric-api.sh, through
the harness of test_fabric_api_integrity.py.
"""

from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

from test_fabric_api_integrity import _heredoc_body, run_action


UPDATE_BGP_PROFILE_BODY = _heredoc_body("update_bgp_profile() {")
DELETE_BGP_PROFILE_BODY = _heredoc_body("delete_bgp_profile() {")

PROFILES = """\
    # The BGP profiles of the fabric
    bgp_profiles:
      # tenant overlays
      TENANT_A:  # the first tenant
        ipv4_unicast_af:
          redistribute_connected_routes: true
        l2vpn_evpn_af:
          enable_evpn: true

      # IPv6-only tenant overlay
      TENANT_V6:
        ipv6_unicast_af:
          redistribute_connected_routes: true

      #############
      # Exit
      #############
      EXIT:
        ipv4_unicast_af:
          redistribute_connected_routes: true
        peer_groups:
          FW:
            peer_type: external
            peers:
              10.0.0.9: {}
"""

# The boxes of each profile as the dialog opens them
SHOWN = {
    "TENANT_A": {"redistribute_connected": True, "enable_evpn": True, "peer_groups": {}},
    "TENANT_V6": {"redistribute_connected": False, "enable_evpn": False, "peer_groups": {}},
    "EXIT": {"redistribute_connected": True, "enable_evpn": False,
             "peer_groups": {"FW": {"peer_type": "external", "enable_bfd": False, "enable_evpn": False,
                                    "peers": {"10.0.0.9": {}}}}},
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.file = self.ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml"
        self.file.parent.mkdir(parents=True)
        (self.ansible_dir / "inventory" / "host_vars").mkdir()
        self.write(textwrap.dedent(PROFILES))

    def write(self, text):
        self.file.write_text(text)
        self.text = text

    def data(self):
        return YAML(typ="safe").load(self.file.read_text())


class RenameInPlaceTest(Base):
    def rename(self, old, new, shown=None):
        result = run_action(UPDATE_BGP_PROFILE_BODY, {
            "original_name": old, "profile_name": new, "redistribute_static": False,
            "export_to_evpn_type5": False, **SHOWN[shown or old], "removed_peer_groups": []}, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        return self.file.read_text()

    def test_renamed_profile_keeps_its_place_and_no_comment_moves(self):
        renames = {"TENANT_A": "TENANT_B", "TENANT_V6": "TENANT_V4", "EXIT": "EXIT_WAN"}
        for old, new in renames.items():
            with self.subTest(profile=old):
                self.write(textwrap.dedent(PROFILES))
                before = self.data()["bgp_profiles"]
                text = self.rename(old, new)
                # only the line of the name differs
                self.assertEqual(text, self.text.replace(f"\n  {old}:", f"\n  {new}:"))
                after = self.data()["bgp_profiles"]
                self.assertEqual(list(after), [new if name == old else name for name in before])
                self.assertEqual(after[new], before[old])

    def test_rename_and_back_restores_the_file(self):
        self.rename("TENANT_A", "TENANT_X")
        self.assertEqual(self.rename("TENANT_X", "TENANT_A", shown="TENANT_A"), self.text)

    def test_change_and_rename_in_one_save(self):
        result = run_action(UPDATE_BGP_PROFILE_BODY, {
            "original_name": "TENANT_A", "profile_name": "TENANT_B", "redistribute_connected": False,
            "redistribute_static": False, "export_to_evpn_type5": False, "enable_evpn": True,
            "peer_groups": {}, "removed_peer_groups": []}, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        self.assertEqual(self.file.read_text(), self.text.replace("\n  TENANT_A:", "\n  TENANT_B:").replace(
            "redistribute_connected_routes: true\n    l2vpn_evpn_af:",
            "redistribute_connected_routes: false\n    l2vpn_evpn_af:"))

    def test_references_in_host_vars_follow_the_rename(self):
        host = self.ansible_dir / "inventory" / "host_vars" / "leaf-01.yaml"
        host.write_text("vrfs:\n  RED:\n    bgp:\n      bgp_profile: TENANT_A\n")
        self.rename("TENANT_A", "TENANT_B")
        self.assertEqual(YAML(typ="safe").load(host.read_text())["vrfs"]["RED"]["bgp"]["bgp_profile"], "TENANT_B")


class DeleteLastProfileTest(Base):
    def delete(self, name, body=DELETE_BGP_PROFILE_BODY):
        return run_action(body, {"profile_name": name}, self.ansible_dir)

    def test_only_profile_under_a_comment_leaves_a_readable_file(self):
        profile = ["  ONLY:", "    ipv4_unicast_af:", "      redistribute_connected_routes: true"]
        shapes = {
            "a comment above the profile": ["bgp_profiles:", "  # tenant profiles"] + profile,
            "a blank line above the profile": ["bgp_profiles:", ""] + profile,
            "a comment on the key line": ["bgp_profiles:  # all profiles"] + profile,
            "a comment after the profile": ["bgp_profiles:"] + profile + ["# end of the profiles"],
            "another key after it": ["bgp_profiles:", "  # tenant profiles"] + profile + ["infra_vrfs:", "- default"],
            "no comment": ["bgp_profiles:"] + profile,
        }
        for label, lines in shapes.items():
            with self.subTest(shape=label):
                self.write("\n".join(lines) + "\n")
                expected = self.data()
                expected["bgp_profiles"] = {}
                result = self.delete("ONLY")
                self.assertIs(result.get("success"), True, result)
                # raises when the file is not YAML
                self.assertEqual(self.data(), expected)

    def test_one_of_several_profiles_is_removed(self):
        expected = self.data()
        del expected["bgp_profiles"]["TENANT_V6"]
        result = self.delete("TENANT_V6")
        self.assertIs(result.get("success"), True, result)
        self.assertEqual(self.data(), expected)
        self.assertTrue(self.file.read_text().startswith("# The BGP profiles of the fabric\nbgp_profiles:\n"))

    def test_result_that_does_not_read_back_is_not_written(self):
        # The action without its repair of the emptied mapping: what ruamel
        # writes for it is not YAML, and the check before the write refuses it
        repair = "        _plain_empty(config, 'bgp_profiles')\n"
        self.assertEqual(DELETE_BGP_PROFILE_BODY.count(repair), 1)
        self.write("bgp_profiles:\n  # tenant profiles\n  ONLY:\n    ipv4_unicast_af:\n"
                   "      redistribute_connected_routes: true\n")
        result = self.delete("ONLY", DELETE_BGP_PROFILE_BODY.replace(repair, "        pass\n"))
        self.assertIs(result.get("success"), False, result)
        self.assertIn("BGP profile ONLY was not deleted", result["error"])
        self.assertIn("bgp_profiles.yaml is unchanged", result["error"])
        self.assertEqual(self.file.read_text(), self.text)
        self.assertEqual(sorted(p.name for p in self.file.parent.iterdir()), ["bgp_profiles.yaml"])

    def test_profile_in_use_is_still_refused(self):
        host = self.ansible_dir / "inventory" / "host_vars" / "leaf-01.yaml"
        host.write_text("vrfs:\n  RED:\n    bgp:\n      bgp_profile: TENANT_A\n")
        result = self.delete("TENANT_A")
        self.assertIs(result.get("success"), False, result)
        self.assertEqual([(ref["device"], ref["vrf"]) for ref in result["in_use"]], [("leaf-01", "RED")])
        self.assertEqual(self.file.read_text(), self.text)


if __name__ == "__main__":
    unittest.main()
