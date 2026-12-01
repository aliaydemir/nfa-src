#!/usr/bin/env python3
"""BGP profiles: a key that is removed takes its own lines only.

ruamel holds the comment lines and the blank lines that follow a key on that
key, and they introduce what comes after it: the next key, the next peer
group, the next profile, a section header. A plain pop or del of the key
deletes them as well. update-bgp-profile removes a key when a box is unticked
(Export to EVPN Type-5, Enable EVPN of the profile and of a peer group), a
Description or Peers box is emptied or a peer group is removed, and
delete-bgp-profile removes a profile: in each case the lines of the removed
key go and every other line of the file stays.

The Python of both actions is taken verbatim from html/fabric-api.sh, through
the harness of test_fabric_api_integrity.py.
"""

from __future__ import annotations

import copy
import io
import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

from test_fabric_api_integrity import _heredoc_body, run_action


UPDATE_BGP_PROFILE_BODY = _heredoc_body("update_bgp_profile() {")
DELETE_BGP_PROFILE_BODY = _heredoc_body("delete_bgp_profile() {")

# Written the way ruamel writes it back, so that every difference after a
# save is one the action made
PROFILES = """\
    bgp_profiles:
      # the tenant overlay
      OVERLAY:
        ipv4_unicast_af:
          redistribute_connected_routes: true
          export_to_evpn_type5: true
          # leak the default route of the exit VRF
          route_import:
            from_vrf:
            - EXIT
        l2vpn_evpn_af:
          enable_evpn: true

      # IPv6-only overlay
      OVERLAY_V6:
        ipv6_unicast_af:
          redistribute_connected_routes: true
        l2vpn_evpn_af:
          enable_evpn: true

    #############
    # exit
    #############

      EXIT:
        ipv4_unicast_af:
          export_to_evpn_type5: true
          # connected routes since the audit
          redistribute_connected_routes: true
        peer_groups:
          UNDERLAY:
            enable_evpn: true
            # numbered sessions
            peer_type: external
            peers:
            - swp1  # spine1
            - swp2

          # the firewalls: no BFD
          FW:
            description: firewalls
            # eBGP towards the firewall pair
            peer_type: external
            peers:
              10.0.0.1:  # fw-a
                weight: 5
              # the standby unit
              10.0.0.2:
                weight: 6

          # the orchestrator
          ORCH:
            peer_type: external
            enable_evpn: true

    #############
    # last
    #############

      LAST:
        ipv4_unicast_af:
          redistribute_connected_routes: true
        peer_groups:
          ONLY:
            peer_type: external
            description: uplinks

    # the end of the profiles
"""

# What the dialog posts for each profile when it is opened and saved as shown
SHOWN = {
    "OVERLAY": {"redistribute_connected": True, "export_to_evpn_type5": True, "enable_evpn": True,
                "peer_groups": {}},
    "OVERLAY_V6": {"redistribute_connected": False, "export_to_evpn_type5": False, "enable_evpn": True,
                   "peer_groups": {}},
    "EXIT": {"redistribute_connected": True, "export_to_evpn_type5": True, "enable_evpn": False,
             "peer_groups": {
                 "UNDERLAY": {"peer_type": "external", "enable_bfd": False, "enable_evpn": True,
                              "peers": ["swp1", "swp2"]},
                 "FW": {"peer_type": "external", "enable_bfd": False, "enable_evpn": False,
                        "description": "firewalls", "peers": {"10.0.0.1": {}, "10.0.0.2": {}}},
                 "ORCH": {"peer_type": "external", "enable_bfd": False, "enable_evpn": True}}},
    "LAST": {"redistribute_connected": True, "export_to_evpn_type5": False, "enable_evpn": False,
             "peer_groups": {"ONLY": {"peer_type": "external", "enable_bfd": False, "enable_evpn": False,
                                      "description": "uplinks"}}},
}

UNDERLAY = """\
      UNDERLAY:
        enable_evpn: true
        # numbered sessions
        peer_type: external
        peers:
        - swp1  # spine1
        - swp2
"""
FW = """\
      FW:
        description: firewalls
        # eBGP towards the firewall pair
        peer_type: external
        peers:
          10.0.0.1:  # fw-a
            weight: 5
          # the standby unit
          10.0.0.2:
            weight: 6
"""
FW_PEERS = FW[FW.index("          10.0.0.1:"):]
ORCH = """\
      ORCH:
        peer_type: external
        enable_evpn: true
"""
OVERLAY = """\
  OVERLAY:
    ipv4_unicast_af:
      redistribute_connected_routes: true
      export_to_evpn_type5: true
      # leak the default route of the exit VRF
      route_import:
        from_vrf:
        - EXIT
    l2vpn_evpn_af:
      enable_evpn: true
"""
OVERLAY_V6 = """\
  OVERLAY_V6:
    ipv6_unicast_af:
      redistribute_connected_routes: true
    l2vpn_evpn_af:
      enable_evpn: true
"""
LAST = """\
  LAST:
    ipv4_unicast_af:
      redistribute_connected_routes: true
    peer_groups:
      ONLY:
        peer_type: external
        description: uplinks
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.file = self.ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml"
        self.file.parent.mkdir(parents=True)
        (self.ansible_dir / "inventory" / "host_vars").mkdir()
        self.text = textwrap.dedent(PROFILES)
        self.file.write_text(self.text)
        # The fixture is what a plain round trip writes
        yaml = YAML()
        yaml.preserve_quotes = True
        out = io.StringIO()
        yaml.dump(yaml.load(self.text), out)
        self.assertEqual(out.getvalue(), self.text)

    def without(self, *blocks):
        """The file as it was, without the given lines."""
        text = self.text
        for block in blocks:
            self.assertEqual(text.count(block), 1, block)
            text = text.replace(block, "")
        return text

    def data(self):
        return YAML(typ="safe").load(self.file.read_text())["bgp_profiles"]


class UpdateRemovesOnlyTheKeyTest(Base):
    def save(self, name, change):
        """An untouched save of the profile with one change made in the dialog."""
        post = copy.deepcopy(SHOWN[name])
        change(post)
        post["removed_peer_groups"] = [group for group in SHOWN[name]["peer_groups"]
                                       if group not in post["peer_groups"]]
        result = run_action(UPDATE_BGP_PROFILE_BODY, {
            "original_name": name, "profile_name": name, "redistribute_static": False, **post}, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        return self.file.read_text()

    def test_untouched_save_writes_nothing(self):
        for name in SHOWN:
            with self.subTest(profile=name):
                self.assertEqual(self.save(name, lambda post: None), self.text)

    def test_export_to_evpn_type5_unticked(self):
        text = self.save("OVERLAY", lambda post: post.update(export_to_evpn_type5=False))
        # the comment in front of route_import stays there
        self.assertEqual(text, self.text.replace(
            "      export_to_evpn_type5: true\n      # leak the default", "      # leak the default"))

    def test_export_to_evpn_type5_unticked_as_the_first_key(self):
        text = self.save("EXIT", lambda post: post.update(export_to_evpn_type5=False))
        self.assertEqual(text, self.text.replace(
            "    ipv4_unicast_af:\n      export_to_evpn_type5: true\n      # connected routes since the audit\n",
            "    ipv4_unicast_af:\n      # connected routes since the audit\n"))

    def test_enable_evpn_unticked_keeps_the_header_of_the_next_profile(self):
        block = "    l2vpn_evpn_af:\n      enable_evpn: true\n"
        text = self.save("OVERLAY", lambda post: post.update(enable_evpn=False))
        self.assertEqual(text, self.text.replace(block + "\n  # IPv6-only overlay\n", "\n  # IPv6-only overlay\n"))
        self.file.write_text(self.text)
        # here the lines that follow are a section header at column 0
        text = self.save("OVERLAY_V6", lambda post: post.update(enable_evpn=False))
        self.assertEqual(text, self.text.replace(block + "\n#############\n# exit\n", "\n#############\n# exit\n"))

    def test_peer_group_evpn_unticked(self):
        def untick(group):
            return lambda post: post["peer_groups"][group].update(enable_evpn=False)
        # the first key of its group: the comment behind it stays in front of peer_type
        text = self.save("EXIT", untick("UNDERLAY"))
        self.assertEqual(text, self.text.replace(
            "      UNDERLAY:\n        enable_evpn: true\n", "      UNDERLAY:\n"))
        self.file.write_text(self.text)
        # the last key of the last group: the header of the next profile stays
        text = self.save("EXIT", untick("ORCH"))
        self.assertEqual(text, self.text.replace(
            "        peer_type: external\n        enable_evpn: true\n\n#############\n# last\n",
            "        peer_type: external\n\n#############\n# last\n"))

    def test_description_emptied(self):
        def empty(group):
            return lambda post: post["peer_groups"][group].update(description="")
        text = self.save("EXIT", empty("FW"))
        self.assertEqual(text, self.without("        description: firewalls\n"))
        self.file.write_text(self.text)
        text = self.save("LAST", empty("ONLY"))
        self.assertEqual(text, self.without("        description: uplinks\n"))

    def test_peers_emptied_keeps_the_lines_that_follow(self):
        text = self.save("EXIT", lambda post: post["peer_groups"]["FW"].update(peers={}))
        # the peers go with their own comments, the header of ORCH stays
        self.assertEqual(text, self.text.replace("        peers:\n" + FW_PEERS, "        peers: {}\n"))
        self.assertEqual(self.data()["EXIT"]["peer_groups"]["FW"]["peers"], {})
        self.file.write_text(self.text)
        text = self.save("EXIT", lambda post: post["peer_groups"]["UNDERLAY"].update(peers=[]))
        self.assertEqual(text, self.text.replace(
            "        peers:\n        - swp1  # spine1\n        - swp2\n", "        peers: []\n"))

    def test_peer_group_removed(self):
        def remove(*groups):
            return lambda post: [post["peer_groups"].pop(group) for group in groups]
        cases = {
            "the first group": (("UNDERLAY",), (UNDERLAY,)),
            "a group in the middle": (("FW",), (FW,)),
            "the last group": (("ORCH",), (ORCH,)),
            "the first two groups": (("UNDERLAY", "FW"), (UNDERLAY, FW)),
        }
        for label, (groups, blocks) in cases.items():
            with self.subTest(removed=label):
                self.file.write_text(self.text)
                text = self.save("EXIT", remove(*groups))
                self.assertEqual(text, self.without(*blocks))
                self.assertEqual(list(self.data()["EXIT"]["peer_groups"]),
                                 [group for group in SHOWN["EXIT"]["peer_groups"] if group not in groups])

    def test_only_peer_group_removed_drops_the_key_and_keeps_what_follows(self):
        text = self.save("LAST", lambda post: post["peer_groups"].clear())
        self.assertEqual(text, self.without(
            "    peer_groups:\n      ONLY:\n        peer_type: external\n        description: uplinks\n"))
        self.assertTrue(text.endswith("      redistribute_connected_routes: true\n\n# the end of the profiles\n"))

    def test_every_peer_group_removed_keeps_the_header_of_the_next_profile(self):
        text = self.save("EXIT", lambda post: post["peer_groups"].clear())
        self.assertNotIn("peer_groups", self.data()["EXIT"])
        self.assertIn("      redistribute_connected_routes: true\n\n#############\n# last\n#############\n\n  LAST:\n",
                      text)

    def test_group_header_held_in_front_of_a_removed_group_stays(self):
        # Behind a flow value ruamel holds the lines that follow on the next
        # key, here the group that is removed
        self.text = self.text.replace("          10.0.0.2:\n            weight: 6\n", "          10.0.0.2: {}\n")
        self.file.write_text(self.text)
        text = self.save("EXIT", lambda post: post["peer_groups"].pop("ORCH"))
        self.assertEqual(text, self.without(ORCH))
        self.assertIn("          10.0.0.2: {}\n\n      # the orchestrator\n\n#############\n# last\n", text)

    def test_nothing_is_moved_behind_a_mapping_the_save_empties(self):
        # ruamel writes an emptied block mapping at column 0 once its key
        # carries a comment, which is not YAML: such a save was written
        # before and still is
        shapes = {
            "the address family, then EVPN off": ("""\
                bgp_profiles:
                  P:
                    ipv4_unicast_af:
                      export_to_evpn_type5: true
                    l2vpn_evpn_af:
                      enable_evpn: true

                  # the next profile
                  Q:
                    ipv4_unicast_af:
                      redistribute_connected_routes: true
                """, {"peer_groups": {}, "removed_peer_groups": []},
                {"P": {"ipv4_unicast_af": {}}}),
            "a peer group, then the group after it removed": ("""\
                bgp_profiles:
                  P:
                    peer_groups:
                      G:
                        enable_evpn: true
                      H:
                        peer_type: external

                      # the last group
                      I:
                        peer_type: external
                  Q:
                    ipv4_unicast_af:
                      redistribute_connected_routes: true
                """, {"peer_groups": {"G": {"enable_bfd": False, "enable_evpn": False},
                                     "I": {"peer_type": "external", "enable_bfd": False, "enable_evpn": False}},
                      "removed_peer_groups": ["H"]},
                {"P": {"peer_groups": {"G": {}, "I": {"peer_type": "external"}}}}),
            "the address family, then the only peer group removed": ("""\
                bgp_profiles:
                  P:
                    ipv4_unicast_af:
                      export_to_evpn_type5: true
                    peer_groups:
                      G:
                        peer_type: external

                  # the next profile
                  Q:
                    ipv4_unicast_af:
                      redistribute_connected_routes: true
                """, {"peer_groups": {}, "removed_peer_groups": ["G"]},
                {"P": {"ipv4_unicast_af": {}}}),
        }
        for label, (text, post, expected) in shapes.items():
            with self.subTest(emptied=label):
                self.file.write_text(textwrap.dedent(text))
                result = run_action(UPDATE_BGP_PROFILE_BODY, {
                    "original_name": "P", "profile_name": "P", "redistribute_connected": False,
                    "redistribute_static": False, "export_to_evpn_type5": False, "enable_evpn": False,
                    **post}, self.ansible_dir)
                self.assertIs(result.get("success"), True, result)
                # raises when the file is not YAML
                self.assertEqual(self.data(), dict(expected, Q={"ipv4_unicast_af": {"redistribute_connected_routes": True}}))


class DeleteRemovesOnlyTheProfileTest(Base):
    def delete(self, name):
        result = run_action(DELETE_BGP_PROFILE_BODY, {"profile_name": name}, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        return self.file.read_text()

    def test_profile_in_the_middle_keeps_the_header_of_the_next_profile(self):
        self.assertEqual(self.delete("OVERLAY_V6"), self.without(OVERLAY_V6))

    def test_first_profile_keeps_the_header_of_the_next_profile(self):
        text = self.delete("OVERLAY")
        self.assertEqual(text, self.without(OVERLAY))
        self.assertTrue(text.startswith(
            "bgp_profiles:\n  # the tenant overlay\n\n  # IPv6-only overlay\n  OVERLAY_V6:\n"), text)

    def test_last_profile_keeps_the_lines_at_the_end_of_the_file(self):
        self.assertEqual(self.delete("LAST"), self.without(LAST))

    def test_profiles_deleted_one_after_another(self):
        self.delete("OVERLAY")
        self.delete("OVERLAY_V6")
        text = self.delete("LAST")
        self.assertEqual(text, self.without(OVERLAY, OVERLAY_V6, LAST))
        self.assertEqual(list(self.data()), ["EXIT"])


if __name__ == "__main__":
    unittest.main()
