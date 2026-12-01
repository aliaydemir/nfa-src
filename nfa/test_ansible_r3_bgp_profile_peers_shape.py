#!/usr/bin/env python3
"""Edit BGP Profile (update-bgp-profile): the peers of a group keep the shape the file has.

roles/nvue_yaml reads the peers of a peer group as a list of names or as a
mapping of name -> per-peer settings (weight, soft_reconfiguration, policy,
password), for interface names and addresses alike. The dialog shows the names
only and posts them by their look, whatever the file holds: a list when no
line is an address, a mapping of empty values when one is. The stored shape
decides what is written: a mapping stays a mapping and a peer that stays keeps
its settings, a list stays a list, the comments of the peers and the comment
block that introduces the next profile stay where they are, and a save that
names the same peers writes nothing.

The action's Python is taken verbatim from html/fabric-api.sh, through the
harness of test_fabric_api_integrity.py.
"""

from __future__ import annotations

import io
import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

from test_fabric_api_integrity import _heredoc_body, run_action


UPDATE_BGP_PROFILE_BODY = _heredoc_body("update_bgp_profile() {")

# Written the way ruamel writes it back, so that every difference after a
# save is one the action made
PROFILES = """\
    bgp_profiles:
      FABRIC_LEAF:
        ipv4_unicast_af:
          redistribute_connected_routes: true
        peer_groups:
          Fabric:
            peer_type: external
            peers:
              swp1:  # to spine1
                weight: 100
                policy:
                  direction: inbound
                  name: IMPORT_POLICY
              swp2: {}  # to spine2
              # spare uplink
              swp3:
          Servers:
            peer_type: external
            peers:
            - swp10  # rack A
            - swp11  # rack B

      # ------------------------
      # the profile of the edge
      # ------------------------
      EDGE:
        ipv4_unicast_af:
          redistribute_connected_routes: true
        peer_groups:
          FW:
            peer_type: external
            peers:
            - 10.0.0.1  # fw-a
            - 10.0.0.2  # fw-b

      # ------------------------
      # the profile of the exit
      # ------------------------
      EXIT:
        ipv4_unicast_af:
          redistribute_connected_routes: true
        peer_groups:
          FW:
            peer_type: external
            peers:
              10.0.1.1: {}  # fw-a
              10.0.1.2:  # fw-b
              # more firewalls go here

      # ------------------------
      # the last profile
      # ------------------------
      LAST:
        ipv4_unicast_af:
          redistribute_connected_routes: true
        peer_groups:
          UP:
            peer_type: external
            peers: [swp1, swp2]  # uplinks
"""

SWP1 = {"weight": 100, "policy": {"direction": "inbound", "name": "IMPORT_POLICY"}}
EDGE_HEADER = "\n  # ------------------------\n  # the profile of the edge\n  # ------------------------\n  EDGE:\n"


def peer_group(**extra):
    """A peer group as getPeerGroupsFromContainer() posts it."""
    return {"peer_type": "external", "enable_bfd": False, "enable_evpn": False, **extra}


def names(*peers):
    """Peers as the dialog posts them when one of them looks like an address."""
    return {peer: {} for peer in peers}


class BgpProfilePeersShapeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.file = self.ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml"
        self.file.parent.mkdir(parents=True)
        self.write(textwrap.dedent(PROFILES))

    def write(self, text):
        self.text = text
        self.file.write_text(text)
        # The fixture is what a plain round trip writes
        yaml = YAML()
        yaml.preserve_quotes = True
        out = io.StringIO()
        yaml.dump(yaml.load(text), out)
        self.assertEqual(out.getvalue(), text)

    def profiles(self):
        return YAML(typ="safe").load(self.file.read_text())["bgp_profiles"]

    def save(self, name, **groups):
        result = run_action(UPDATE_BGP_PROFILE_BODY, {
            "original_name": name, "profile_name": name,
            "redistribute_connected": True, "redistribute_static": False,
            "export_to_evpn_type5": False, "enable_evpn": False,
            "peer_groups": groups, "removed_peer_groups": [],
        }, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        return self.file.read_text()

    def test_unchanged_save_writes_nothing(self):
        # What the dialog posts when it is opened and saved as it is shown
        posts = {
            "FABRIC_LEAF": {"Fabric": peer_group(peers=["swp1", "swp2", "swp3"]),
                            "Servers": peer_group(peers=["swp10", "swp11"])},
            "EDGE": {"FW": peer_group(peers=names("10.0.0.1", "10.0.0.2"))},
            "EXIT": {"FW": peer_group(peers=names("10.0.1.1", "10.0.1.2"))},
            "LAST": {"UP": peer_group(peers=["swp1", "swp2"])},
        }
        for name, groups in posts.items():
            with self.subTest(profile=name):
                self.assertEqual(self.save(name, **groups), self.text)

    def test_interface_mapping_keeps_the_per_peer_settings(self):
        self.save("FABRIC_LEAF", Fabric=peer_group(peers=["swp1", "swp2", "swp3"]))
        self.assertEqual(self.profiles()["FABRIC_LEAF"]["peer_groups"]["Fabric"]["peers"],
                         {"swp1": SWP1, "swp2": {}, "swp3": None})

    def test_peer_added_to_and_removed_from_an_interface_mapping(self):
        text = self.save("FABRIC_LEAF", Fabric=peer_group(peers=["swp1", "swp3", "swp4"]))
        self.assertEqual(self.profiles()["FABRIC_LEAF"]["peer_groups"]["Fabric"]["peers"],
                         {"swp1": SWP1, "swp3": None, "swp4": {}})
        self.assertEqual(text, self.text.replace(
            "          swp2: {}  # to spine2\n", "").replace(
            "          swp3:\n", "          swp3:\n          swp4: {}\n"))

    def test_every_peer_of_a_mapping_replaced(self):
        text = self.save("EXIT", FW=peer_group(peers=names("10.0.1.9")))
        self.assertEqual(self.profiles()["EXIT"]["peer_groups"]["FW"]["peers"], {"10.0.1.9": {}})
        # the header of the profile after it is still in front of that profile
        self.assertIn("\n  # ------------------------\n  # the last profile\n  # ------------------------\n  LAST:\n",
                      text)

    def test_peer_added_to_and_removed_from_a_list(self):
        text = self.save("FABRIC_LEAF", Fabric=peer_group(peers=["swp1", "swp2", "swp3"]),
                         Servers=peer_group(peers=["swp11", "swp12"]))
        self.assertEqual(text, self.text.replace(
            "        - swp10  # rack A\n        - swp11  # rack B\n",
            "        - swp11  # rack B\n        - swp12\n"))

    def test_list_of_addresses_stays_a_list(self):
        text = self.save("EDGE", FW=peer_group(peers=names("10.0.0.1", "10.0.0.2", "10.0.0.3")))
        self.assertEqual(text, self.text.replace(
            "        - 10.0.0.2  # fw-b\n", "        - 10.0.0.2  # fw-b\n        - 10.0.0.3\n"))
        self.assertEqual(self.profiles()["EDGE"]["peer_groups"]["FW"]["peers"],
                         ["10.0.0.1", "10.0.0.2", "10.0.0.3"])

    def test_last_peer_removed_keeps_the_lines_that_follow(self):
        text = self.save("EXIT", FW=peer_group(peers=names("10.0.1.1")))
        self.assertEqual(text, self.text.replace("          10.0.1.2:  # fw-b\n", ""))
        text = self.save("EDGE", FW=peer_group(peers=names("10.0.0.1")))
        self.assertEqual(text, self.text.replace(
            "          10.0.1.2:  # fw-b\n", "").replace("        - 10.0.0.2  # fw-b\n", ""))
        self.assertEqual(self.profiles()["EDGE"]["peer_groups"]["FW"]["peers"], ["10.0.0.1"])

    def test_address_added_to_an_interface_list_stays_in_the_list(self):
        # One address in the box makes the dialog post a mapping of empty values
        text = self.save("FABRIC_LEAF", Fabric=peer_group(peers=["swp1", "swp2", "swp3"]),
                         Servers=peer_group(peers=names("swp10", "swp11", "10.9.9.8")))
        self.assertEqual(text, self.text.replace(
            "        - swp11  # rack B\n", "        - swp11  # rack B\n        - 10.9.9.8\n"))

    def test_flow_list_stays_on_its_line(self):
        text = self.save("LAST", UP=peer_group(peers=["swp2", "swp3"]))
        self.assertEqual(text, self.text.replace("peers: [swp1, swp2]  # uplinks", "peers: [swp2, swp3]  # uplinks"))

    def test_request_with_per_peer_settings_is_stored(self):
        # Not sent by the dialog: a request that carries per-peer settings
        text = self.save("FABRIC_LEAF",
                         Fabric=peer_group(peers={"swp1": {"weight": 5}, "swp2": {}, "swp3": {}}),
                         Servers=peer_group(peers={"swp10": {"weight": 7}, "swp11": {}}))
        groups = self.profiles()["FABRIC_LEAF"]["peer_groups"]
        self.assertEqual(groups["Fabric"]["peers"], {"swp1": {"weight": 5}, "swp2": {}, "swp3": None})
        # a list cannot hold them, so this group takes the shape of the request
        self.assertEqual(groups["Servers"]["peers"], {"swp10": {"weight": 7}, "swp11": {}})
        self.assertIn(EDGE_HEADER, text)

    def test_group_without_peers_takes_the_shape_of_the_request(self):
        self.write(textwrap.dedent("""\
            bgp_profiles:
              P:
                ipv4_unicast_af:
                  redistribute_connected_routes: true
                peer_groups:
                  A:
                    peer_type: external
                  B:
                    peer_type: external
                  C:
                    peer_type: external
                    peers: []
                  D:
                    peer_type: external

              # the next profile
              NEXT:
                ipv4_unicast_af:
                  redistribute_connected_routes: true
        """))
        text = self.save("P", A=peer_group(peers=["swp1"]), B=peer_group(peers=names("10.0.0.1")),
                         C=peer_group(peers=names("10.0.0.2")), D=peer_group(peers=["swp2"]))
        groups = self.profiles()["P"]["peer_groups"]
        self.assertEqual(groups["A"]["peers"], ["swp1"])
        self.assertEqual(groups["B"]["peers"], {"10.0.0.1": {}})
        self.assertEqual(groups["C"]["peers"], {"10.0.0.2": {}})
        self.assertEqual(groups["D"]["peers"], ["swp2"])
        # the new key of the last group stands in front of the lines after it
        self.assertTrue(text.endswith(
            "        peers:\n        - swp2\n\n  # the next profile\n  NEXT:\n"
            "    ipv4_unicast_af:\n      redistribute_connected_routes: true\n"), text)

    def test_peers_shared_with_another_group_change_for_the_saved_group_only(self):
        # An alias and a merge key hand the same peers to two groups
        self.write(textwrap.dedent("""\
            bgp_profiles:
              P:
                ipv4_unicast_af:
                  redistribute_connected_routes: true
                peer_groups:
                  A:
                    peer_type: external
                    peers: &uplinks
                      swp1:
                        weight: 5
                      swp2: {}
                  B:
                    peer_type: external
                    peers: *uplinks
                  TEMPLATE: &template
                    peer_type: external
                    peers:
                      10.0.0.1:
                        weight: 9
                  COPY:
                    <<: *template
                    description: copy
        """))
        shown = {"A": peer_group(peers=["swp1", "swp2"]), "B": peer_group(peers=["swp1", "swp2"]),
                 "TEMPLATE": peer_group(peers=names("10.0.0.1")),
                 "COPY": peer_group(description="copy", peers=names("10.0.0.1"))}
        self.assertEqual(self.save("P", **shown), self.text)

        self.save("P", **dict(shown, A=peer_group(peers=["swp1", "swp3"]),
                              COPY=peer_group(description="copy", peers=names("10.0.0.1", "10.0.0.2"))))
        groups = self.profiles()["P"]["peer_groups"]
        self.assertEqual(groups["A"]["peers"], {"swp1": {"weight": 5}, "swp3": {}})
        self.assertEqual(groups["B"]["peers"], {"swp1": {"weight": 5}, "swp2": {}})
        self.assertEqual(groups["COPY"]["peers"], {"10.0.0.1": {"weight": 9}, "10.0.0.2": {}})
        self.assertEqual(groups["TEMPLATE"]["peers"], {"10.0.0.1": {"weight": 9}})

    def test_group_that_shares_its_peers_leaves_the_lines_behind_them(self):
        # The lines that follow the shared peers are kept on the last of
        # them, in the group that is written first. The group that gets a
        # mapping of its own still holds those peers and must not move them.
        header_b = ("\n      # ---------------------------\n      # B: the backup firewall pair\n"
                    "      # ---------------------------\n      B:\n")
        header_copy = "\n      # the copy of the template\n      COPY:\n"
        shared = textwrap.dedent("""\
            bgp_profiles:
              P:
                ipv4_unicast_af:
                  redistribute_connected_routes: true
                peer_groups:
                  A:
                    peer_type: external
                    peers: &uplinks
                      10.0.0.1:
                        weight: 5
                      10.0.0.2:
                        weight: 6

                  # ---------------------------
                  # B: the backup firewall pair
                  # ---------------------------
                  B:
                    peer_type: external
                    peers: *uplinks
                  TEMPLATE: &template
                    peer_type: external
                    peers:
                      10.0.1.1:
                        weight: 9

                  # the copy of the template
                  COPY:
                    <<: *template
                    description: copy
        """)
        shown = {"A": peer_group(peers=names("10.0.0.1", "10.0.0.2")),
                 "B": peer_group(peers=names("10.0.0.1", "10.0.0.2")),
                 "TEMPLATE": peer_group(peers=names("10.0.1.1")),
                 "COPY": peer_group(description="copy", peers=names("10.0.1.1"))}
        uplinks = {"10.0.0.1": {"weight": 5}, "10.0.0.2": {"weight": 6}}
        changes = {
            "the alias adds a peer": ("B", names("10.0.0.1", "10.0.0.2", "10.0.0.3"), dict(uplinks, **{"10.0.0.3": {}})),
            "the alias drops the last peer": ("B", names("10.0.0.1"), {"10.0.0.1": {"weight": 5}}),
            "the merge key adds a peer": ("COPY", names("10.0.1.1", "10.0.1.2"),
                                          {"10.0.1.1": {"weight": 9}, "10.0.1.2": {}}),
        }
        for label, (group, peers, stored) in changes.items():
            with self.subTest(change=label):
                self.write(shared)
                text = self.save("P", **dict(shown, **{group: dict(shown[group], peers=peers)}))
                groups = self.profiles()["P"]["peer_groups"]
                self.assertEqual(groups[group]["peers"], stored)
                self.assertEqual(groups["A"]["peers"], uplinks)
                self.assertEqual(groups["TEMPLATE"]["peers"], {"10.0.1.1": {"weight": 9}})
                self.assertIn(header_b, text)
                self.assertIn(header_copy, text)
                # no comment line is lost or repeated
                self.assertEqual(sorted(line for line in text.splitlines() if line.lstrip().startswith("#")),
                                 sorted(line for line in shared.splitlines() if line.lstrip().startswith("#")))


if __name__ == "__main__":
    unittest.main()
