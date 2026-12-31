#!/usr/bin/env python3
"""Another name in the box of a peer group wrote the group anew, from what the form shows.

"BGP profile updated successfully!", and the password, multihop_ttl, the policies and the
settings of its peers were gone. Generate passed, and the sessions to the firewalls did not
come up any more. The group keeps its entry now, only the line of its name is another one.
"""

import re
import textwrap
import unittest

from test_ansible_r3_bgp_profile_rename_delete import UPDATE_BGP_PROFILE_BODY, Base
from test_fabric_api_integrity import run_action

PROFILES = textwrap.dedent("""\
    bgp_profiles:
      # The way out
      EXIT:
        ipv4_unicast_af:
          redistribute_connected_routes: true
        peer_groups:
          # the pair in rack 7
          FW:  # both of them
            peer_type: external
            description: Firewalls
            password: "{{ vault_fw }}"
            multihop_ttl: 3
            bfd:
              profile: SLOW
            policy:
              outbound: EXPORT_V4
            peers:
              10.0.0.9:   # the active one
                weight: 5
              10.0.0.10: {}
          # to the provider
          WAN:
            peer_type: external
            update_source: lo
            peers: [swp1, swp2]
          LAB:
            peer_type: external
            peers: "{{ lab_peers }}"
      TENANT:
        ipv4_unicast_af:
          redistribute_connected_routes: true
""")


class RenameTests(Base):
    def setUp(self):
        super().setUp()
        self.write(PROFILES)
        self.shown = {"FW": {"peer_type": "external", "enable_bfd": True, "enable_evpn": False, "description": "Firewalls", "peers": {"10.0.0.9": {}, "10.0.0.10": {}}},
                      "WAN": {"peer_type": "external", "enable_bfd": False, "enable_evpn": False, "peers": ["swp1", "swp2"]},
                      "LAB": {"peer_type": "external", "enable_bfd": False, "enable_evpn": False}}

    def save(self, renamed=(), removed=(), profile="EXIT", **more):
        """The form with other names for some of its groups."""
        renamed = dict(renamed)
        groups = {renamed.get(name, name): group for name, group in self.shown.items() if name not in removed}
        return run_action(UPDATE_BGP_PROFILE_BODY, {
            "original_name": "EXIT", "profile_name": profile, "redistribute_connected": True, "redistribute_static": False, "export_to_evpn_type5": False,
            "enable_evpn": False, "peer_groups": groups, "renamed_peer_groups": renamed, "removed_peer_groups": list(removed), **more}, self.ansible_dir)

    def test_only_the_line_of_the_name_is_another_one(self):
        self.assertTrue(self.save()["success"])
        self.assertEqual(self.file.read_text(), self.text)
        one_blank = lambda text: re.sub(" +#", " #", text)      # a comment behind a name keeps its column where it can
        for old, new in (("FW", "Firewalls"), ("WAN", "PROVIDER"), ("LAB", "LAB2")):
            for profile in ("EXIT", "EXIT2"):
                with self.subTest(group=old, profile=profile):
                    self.write(PROFILES)
                    self.assertTrue(self.save({old: new}, profile=profile)["success"])
                    self.assertEqual(one_blank(self.file.read_text()), one_blank(self.text.replace(f"\n      {old}:", f"\n      {new}:").replace("\n  EXIT:", f"\n  {profile}:")))

    def test_two_that_swap_their_names_and_the_name_of_one_that_goes(self):
        before = self.data()["bgp_profiles"]["EXIT"]["peer_groups"]
        self.assertTrue(self.save({"FW": "WAN", "WAN": "FW"})["success"])
        self.assertEqual(self.data()["bgp_profiles"]["EXIT"]["peer_groups"], {"WAN": before["FW"], "FW": before["WAN"], "LAB": before["LAB"]})
        self.write(PROFILES)
        self.assertTrue(self.save({"WAN": "FW"}, ["FW"])["success"])
        self.assertEqual(self.data()["bgp_profiles"]["EXIT"]["peer_groups"], {"FW": before["WAN"], "LAB": before["LAB"]})

    def test_the_group_that_fabric_exit_knows_by_its_name(self):
        """Its peers left that page without a word when External became Firewalls."""
        self.write(PROFILES.replace("      FW:  # both", "      External:  # both"))
        self.shown["External"] = self.shown.pop("FW")
        self.assertTrue(self.save({"External": "Firewalls"})["success"])
        self.assertEqual(self.data()["bgp_profiles"]["EXIT"]["peer_groups"]["Firewalls"]["fabric_exit"], True)
        self.assertIn("            10.0.0.10: {}\n        fabric_exit: true\n      # to the provider\n".replace("            10", "          10"), self.file.read_text())
        # Back to that name, and a group that says no by itself
        self.shown["Firewalls"] = self.shown.pop("External")
        self.assertTrue(self.save({"Firewalls": "External"})["success"])
        self.write(PROFILES.replace("      FW:  # both of them\n", "      External:\n        fabric_exit: false\n"))
        self.shown["External"] = self.shown.pop("Firewalls")
        self.assertTrue(self.save({"External": "Firewalls"})["success"])
        self.assertIs(self.data()["bgp_profiles"]["EXIT"]["peer_groups"]["Firewalls"]["fabric_exit"], False)

    def test_a_change_beside_the_new_name(self):
        self.shown["FW"].update(description="Pair 7", peers={"10.0.0.9": {}, "10.0.0.11": {}})
        self.assertTrue(self.save({"FW": "PAIR"})["success"])
        group = self.data()["bgp_profiles"]["EXIT"]["peer_groups"]["PAIR"]
        self.assertEqual((group["password"], group["multihop_ttl"], group["description"], group["peers"]), ("{{ vault_fw }}", 3, "Pair 7", {"10.0.0.9": {"weight": 5}, "10.0.0.11": {}}))

    def test_what_is_refused_changes_nothing(self):
        host = self.ansible_dir / "inventory/host_vars/leaf-01.yaml"
        host.write_text("vrfs:\n  RED:\n    bgp:\n      bgp_profile: EXIT\n      peers:\n        10.1.1.1: {peer_group: FW}\n")
        for names, removed, said in (({"FW": "PAIR"}, [], "leaf-01/RED 10.1.1.1"), ({"FW": "WAN", "WAN": "FW"}, [], "leaf-01/RED 10.1.1.1"), ({"WAN": "FW"}, ["FW"], "leaf-01/RED 10.1.1.1"),
                                     ({"WAN": "yes"}, [], "yes"), ({"WAN": "X", "LAB": "X"}, [], "renamed_peer_groups")):
            with self.subTest(names=names):
                answer = self.save(names, removed)
                self.assertFalse(answer["success"])
                self.assertIn(said, answer["error"])
                self.assertEqual(self.file.read_text(), self.text)
        self.assertIn("already has a peer group LAB", self.save({"WAN": "LAB"}, peer_groups={"LAB": {}, "FW": {}})["error"])
        self.assertEqual(self.file.read_text(), self.text)

    def test_groups_that_a_yaml_anchor_shares(self):
        self.write(PROFILES.replace("    peer_groups:\n", "    peer_groups: &groups\n") + "    peer_groups: *groups\n")
        self.assertIn("through a YAML anchor", self.save({"FW": "PAIR"})["error"])
        self.assertEqual(self.file.read_text(), self.text)
        for more, name in (("  COPY: *exit\n", "EXIT"), ("  COPY: *exit\n", "COPY"), ("  COPY:\n    <<: *exit\n", "COPY")):
            with self.subTest(more, profile=name):
                self.write(PROFILES.replace("  EXIT:\n", "  EXIT: &exit\n") + more)
                self.assertIn("through a YAML anchor", self.save({"FW": "PAIR"}, original_name=name, profile=name)["error"])
                self.assertEqual(self.file.read_text(), self.text)

    def test_two_neighbors_on_one_line_are_no_neighbor(self):
        """One neighbor called "swp3, swp4" went through Generate and its validation."""
        self.shown["WAN"]["peers"] = ["swp1", "swp2", "swp3, swp4"]
        self.assertEqual(self.save()["error"], '"swp3, swp4" is no port and no address. Name one neighbor per line.')
        self.assertEqual(self.file.read_text(), self.text)


if __name__ == "__main__":
    unittest.main()
