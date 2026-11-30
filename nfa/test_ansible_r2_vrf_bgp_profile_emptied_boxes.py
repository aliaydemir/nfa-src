#!/usr/bin/env python3
"""Edit BGP Profile (update-bgp-profile): an emptied Peers or Description box is applied.

The form posts an emptied box of a group that has a value stored as an empty
value. An empty description removes the key. An empty peer set removes every
peer and keeps the peers key, empty: roles/nvue_yaml hands the auto-discovered
and the host_vars neighbors to the first peer group WITHOUT a peers key, so
dropping the key would move those neighbors into the group. For the same
reason an empty value never adds a key to a group that has none.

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
        peer_groups:
          AUTO:
            description: receives host_vars peers
            peer_type: external
          FW:
            description: firewalls
            peer_type: external
            peers:
              10.0.0.9:
                soft_reconfiguration: true
          UPLINKS:
            peer_type: external
            peers: [swp1, swp2]
"""


def peer_group(**extra):
    """A peer group as getPeerGroupsFromContainer() posts it."""
    return {"peer_type": "external", "enable_bfd": False, "enable_evpn": False, **extra}


def exit_groups(**changed):
    """The groups of EXIT as the untouched dialog posts them, with some replaced."""
    groups = {
        "AUTO": peer_group(description="receives host_vars peers"),
        "FW": peer_group(description="firewalls", peers={"10.0.0.9": {}}),
        "UPLINKS": peer_group(peers=["swp1", "swp2"]),
    }
    groups.update(changed)
    return groups


class EmptiedBoxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.file = self.ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml"
        self.file.parent.mkdir(parents=True)
        self.file.write_text(textwrap.dedent(PROFILES))
        self.before = self.groups()

    def groups(self):
        return YAML(typ="safe").load(self.file.read_text())["bgp_profiles"]["EXIT"]["peer_groups"]

    def save(self, peer_groups):
        return run_action(UPDATE_BGP_PROFILE_BODY, {
            "original_name": "EXIT", "profile_name": "EXIT", "redistribute_connected": False,
            "redistribute_static": False, "export_to_evpn_type5": False, "enable_evpn": False,
            "peer_groups": peer_groups, "removed_peer_groups": []}, self.ansible_dir)

    def test_unchanged_dialog_changes_nothing(self):
        result = self.save(exit_groups())
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.groups(), self.before)

    def test_emptied_peers_box_removes_every_peer_and_keeps_the_key(self):
        result = self.save(exit_groups(FW=peer_group(description="firewalls", peers={}),
                                       UPLINKS=peer_group(peers=[])))
        self.assertIs(result["success"], True, result)
        after = self.groups()
        self.assertEqual(after["FW"], {"description": "firewalls", "peer_type": "external", "peers": {}})
        self.assertEqual(after["UPLINKS"], {"peer_type": "external", "peers": []})
        self.assertEqual(after["AUTO"], self.before["AUTO"])
        self.assertNotIn("peers", after["AUTO"])

    def test_emptied_description_box_removes_the_key(self):
        result = self.save(exit_groups(FW=peer_group(description="", peers={"10.0.0.9": {}})))
        self.assertIs(result["success"], True, result)
        after = self.groups()
        # The attributes of the peer that stays are kept
        self.assertEqual(after["FW"], {"peer_type": "external",
                                       "peers": {"10.0.0.9": {"soft_reconfiguration": True}}})
        self.assertEqual(after["AUTO"], self.before["AUTO"])
        self.assertEqual(after["UPLINKS"], self.before["UPLINKS"])

    def test_empty_values_add_nothing_to_a_group_without_them(self):
        result = self.save(exit_groups(AUTO=peer_group(description="receives host_vars peers", peers={}),
                                       UPLINKS=peer_group(description="", peers=["swp1", "swp2"])))
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.groups(), self.before)

    def test_emptied_peers_with_a_comment_next_to_them_are_saved(self):
        # ruamel holds a comment line above the first peer on the peers key
        # and would write it between the key and the empty value, which is
        # not YAML: the save would be refused
        shapes = {
            "before the first peer of a mapping": ["peers:", "  # main", "  10.0.0.9: {}"],
            "on the key line of a mapping": ["peers:  # main", "  10.0.0.9: {}"],
            "before the first peer of a list": ["peers:", "  # uplinks", "  - swp1", "  - swp2"],
            "on the key line of a list": ["peers:  # uplinks", "  - swp1"],
        }
        followers = {
            "a commented group": ["      # the next group", "      AUTO:", "        peer_type: external"],
            "another profile": ["  NEXT:", "    ipv4_unicast_af:", "      redistribute_connected_routes: true"],
            "the end of the file": [],
        }
        for label, peers in shapes.items():
            for follower, rest in followers.items():
                with self.subTest(comment=label, then=follower):
                    lines = ["bgp_profiles:", "  EXIT:", "    peer_groups:", "      FW:",
                             "        peer_type: external"]
                    lines += ["        " + line for line in peers] + rest
                    self.file.write_text("\n".join(lines) + "\n")
                    expected = YAML(typ="safe").load(self.file.read_text())
                    empty = [] if "  - swp1" in peers else {}
                    expected["bgp_profiles"]["EXIT"]["peer_groups"]["FW"]["peers"] = empty
                    posted = {"FW": peer_group(peers=empty)}
                    if follower == "a commented group":
                        posted["AUTO"] = peer_group()
                    result = self.save(posted)
                    self.assertIs(result["success"], True, result)
                    # raises when the file is not YAML
                    self.assertEqual(YAML(typ="safe").load(self.file.read_text()), expected)

    def test_a_peer_set_that_is_empty_already_stays_as_it_is(self):
        self.file.write_text(self.file.read_text().replace("peers: [swp1, swp2]", "peers: []"))
        before = self.file.read_text()
        result = self.save(exit_groups(UPLINKS=peer_group(peers=[])))
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.file.read_text(), before)


if __name__ == "__main__":
    unittest.main()
