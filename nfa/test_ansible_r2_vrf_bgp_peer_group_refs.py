#!/usr/bin/env python3
"""update-bgp-profile: a peer group that host-level peers still name cannot be removed or renamed.

Fabric Exit saves a peer as vrfs.<vrf>.bgp.peers.<ip>.peer_group: <exit group>.
roles/nvue_yaml refuses to render a device whose peer names a peer group the
profile of its VRF does not have, so the profile editor does not take such a
group away. The form sends a rename as remove + add, so a rename is refused
the same way.

The action's Python is taken verbatim from html/fabric-api.sh, through the
harness of test_fabric_api_integrity.py.
"""

from __future__ import annotations

import shutil
import os
import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

from test_fabric_api_integrity import _heredoc_body, run_action


UPDATE_BGP_PROFILE_BODY = _heredoc_body("update_bgp_profile() {")

PROFILES = """\
    bgp_profiles:
      SHARED_BLEAF:
        ipv4_unicast_af:
          redistribute_connected_routes: false
        peer_groups:
          Underlay:
            peer_type: external
          External:
            peer_type: external
            password: example
      OTHER:
        peer_groups:
          External:
            peer_type: external
"""

EXIT_HOST = """\
    vrfs:
      red:
        bgp:
          bgp_profile: SHARED_BLEAF
          peers:
            192.0.2.30:
              peer_group: External
            192.0.2.31: {}
      blue:
        bgp:
          bgp_profile: OTHER
"""


def group(**extra):
    """A peer group as getPeerGroupsFromContainer() posts it."""
    return {"peer_type": "external", "enable_bfd": False, "enable_evpn": False, **extra}


class PeerGroupReferenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.inventory = self.ansible_dir / "inventory"
        (self.inventory / "group_vars" / "all").mkdir(parents=True)
        (self.inventory / "host_vars").mkdir()
        self.profiles_file = self.inventory / "group_vars" / "all" / "bgp_profiles.yaml"
        self.profiles_file.write_text(textwrap.dedent(PROFILES))
        (self.inventory / "host_vars" / "exit1.yaml").write_text(textwrap.dedent(EXIT_HOST))
        (self.inventory / "host_vars" / "exit2.yaml").write_text(
            textwrap.dedent(EXIT_HOST).replace("192.0.2.30", "192.0.2.40"))

    def snapshot(self):
        return {str(p.relative_to(self.ansible_dir)): p.read_bytes()
                for p in sorted(self.ansible_dir.rglob("*")) if p.is_file()}

    def save(self, name, **form):
        post = {"original_name": name, "profile_name": name, "redistribute_connected": False,
                "redistribute_static": False, "export_to_evpn_type5": False, "enable_evpn": False,
                "peer_groups": {}, "removed_peer_groups": []}
        post.update(form)
        return run_action(UPDATE_BGP_PROFILE_BODY, post, self.ansible_dir)

    def groups(self, name):
        profiles = YAML(typ="safe").load(self.profiles_file.read_text())["bgp_profiles"]
        return list(profiles[name]["peer_groups"])

    def assert_refused(self, result, before):
        self.assertIs(result["success"], False, result)
        self.assertIn("Peer group External of BGP profile SHARED_BLEAF is still used by host-level peers: "
                      "exit1/red 192.0.2.30, exit2/red 192.0.2.40.", result["error"])
        self.assertIn("Delete these peers on Fabric Exit, or change the name in host_vars, first.",
                      result["error"])
        self.assertIn("Nothing was changed.", result["error"])
        self.assertEqual(result["references"], [
            {"device": "exit1", "vrf": "red", "peer": "192.0.2.30", "peer_group": "External"},
            {"device": "exit2", "vrf": "red", "peer": "192.0.2.40", "peer_group": "External"}])
        self.assertEqual(self.snapshot(), before)

    def test_rename_of_a_referenced_peer_group_is_refused(self):
        before = self.snapshot()
        result = self.save("SHARED_BLEAF", peer_groups={"Underlay": group(), "WAN": group()},
                           removed_peer_groups=["External"])
        self.assert_refused(result, before)

    def test_removal_of_a_referenced_peer_group_is_refused(self):
        before = self.snapshot()
        result = self.save("SHARED_BLEAF", peer_groups={"Underlay": group()}, removed_peer_groups=["External"])
        self.assert_refused(result, before)

    def test_the_other_places_that_name_a_group(self):
        """The role refuses these as well: "dangling BGP peer-group reference(s)"."""
        for text, place in (
                ("vrfs:\n  red:\n    bgp:\n      bgp_profile: SHARED_BLEAF\n      peer_group_overrides:\n        External: {description: hall 3}\n", "peer_group_overrides"),
                ("vrfs:\n  red:\n    bgp: {bgp_profile: SHARED_BLEAF}\nbgp_peer_group_overrides:\n  External: {description: hall 3}\n", "bgp_peer_group_overrides"),
                ("vrfs:\n  red:\n    bgp:\n      bgp_profile: SHARED_BLEAF\n      dynamic_neighbor:\n        listen_range: {192.0.2.0/24: External}\n", "listen_range 192.0.2.0/24")):
            with self.subTest(place):
                for name in ("exit1", "exit2"):
                    (self.inventory / f"host_vars/{name}.yaml").write_text(text)
                before = self.snapshot()
                result = self.save("SHARED_BLEAF", peer_groups={"Underlay": group()}, removed_peer_groups=["External"])
                self.assertIn(f"exit1/red {place}, exit2/red {place}.", result.get("error", ""), result)
                self.assertEqual(self.snapshot(), before)
                self.assertIs(self.save("OTHER", peer_groups={}, removed_peer_groups=["External"])["success"], True)
                self.profiles_file.write_text(textwrap.dedent(PROFILES))

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_the_file_of_a_device_that_nfa_may_not_read(self):
        (self.inventory / "host_vars/exit1.yaml").write_text("vrfs: {}\n")
        hidden = self.inventory / "host_vars/exit2.yaml"
        hidden.chmod(0)
        result = self.save("SHARED_BLEAF", peer_groups={"Underlay": group()}, removed_peer_groups=["External"])
        hidden.chmod(0o600)
        self.assertEqual((result["success"], result.get("error")), (False,
            "Nothing was changed. The web server may not read host_vars/exit2.yaml, and External can stand there as well. Give it read access first."))
        self.assertEqual(self.groups("SHARED_BLEAF"), ["Underlay", "External"])

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_the_folder_of_a_device_that_nfa_may_not_read(self):
        """The group left the profile without a word, and the peer of exit2 named one that is not there."""
        folder = self.inventory / "host_vars/exit2"
        folder.mkdir()
        (folder / "main.yml").write_text("vrfs: {red: {bgp: {bgp_profile: SHARED_BLEAF, peers: {192.0.2.9: {peer_group: External}}}}}\n")
        (self.inventory / "host_vars/exit2.yaml").unlink()
        (self.inventory / "host_vars/exit1.yaml").write_text("vrfs: {}\n")
        for closed, open_mode, named in ((folder / "main.yml", 0o600, "host_vars/exit2/main.yml"), (folder, 0o700, "host_vars/exit2")):
            with self.subTest(named):
                closed.chmod(0)
                result = self.save("SHARED_BLEAF", peer_groups={"Underlay": group()}, removed_peer_groups=["External"])
                closed.chmod(open_mode)
                self.assertEqual((result["success"], result.get("warning")), (True, f"NFA may not read {named}. Look whether External stands there."))
                self.profiles_file.write_text(textwrap.dedent(PROFILES))

    def test_refused_together_with_a_profile_rename(self):
        # host_vars still carry the old profile name when the check runs
        before = self.snapshot()
        result = self.save("SHARED_BLEAF", profile_name="SHARED_BLEAF2",
                           peer_groups={"Underlay": group(), "WAN": group()}, removed_peer_groups=["External"])
        self.assert_refused(result, before)

    def test_removed_groups_that_are_not_a_list_are_refused(self):
        # An object would be skipped by the reference check and still be
        # iterated, name by name, by the removal
        for removed in ({"External": 1}, "External", 7):
            with self.subTest(removed=removed):
                before = self.snapshot()
                result = self.save("SHARED_BLEAF", peer_groups={"Underlay": group()}, removed_peer_groups=removed)
                self.assertIs(result["success"], False, result)
                self.assertEqual(result["error"], "removed_peer_groups must be a list of peer group names")
                self.assertEqual(self.snapshot(), before)

    def test_reference_in_group_vars_is_named_by_its_file(self):
        group_file = self.inventory / "group_vars" / "exits" / "vrfs.yaml"
        group_file.parent.mkdir()
        group_file.write_text(textwrap.dedent(EXIT_HOST).replace("192.0.2.30", "192.0.2.50"))
        before = self.snapshot()
        result = self.save("SHARED_BLEAF", peer_groups={"Underlay": group()}, removed_peer_groups=["External"])
        self.assertIs(result["success"], False, result)
        self.assertIn({"device": "group_vars/exits/vrfs.yaml", "vrf": "red", "peer": "192.0.2.50",
                       "peer_group": "External"}, result["references"])
        self.assertIn("group_vars/exits/vrfs.yaml/red 192.0.2.50", result["error"])
        self.assertEqual(self.snapshot(), before)

    def test_the_settings_of_a_group_stand_in_another_file_than_the_vrfs(self):
        """The new name was saved, and Generate refused the device: "dangling BGP peer-group reference(s)"."""
        vrfs = "vrfs:\n  red:\n    bgp: {bgp_profile: SHARED_BLEAF}\n"
        settings = "bgp_peer_group_overrides:\n  External: {description: hall 3}\n"
        (self.inventory / "inventory.ini").write_text("[exits]\nexit1\nexit2\n")
        for files, named in (
                ({"host_vars/exit1.yaml": vrfs, "group_vars/exits/bgp.yaml": settings}, "exit1/red bgp_peer_group_overrides in group_vars/exits/bgp.yaml"),
                ({"host_vars/exit1.yaml": settings, "group_vars/exits/vrfs.yaml": vrfs}, "exit1/red bgp_peer_group_overrides in host_vars/exit1"),
                ({"host_vars/exit1.yaml": "x: 1\n", "group_vars/exits/vrfs.yaml": vrfs, "group_vars/all/bgp.yaml": settings}, "exit1/red bgp_peer_group_overrides in group_vars/all/bgp.yaml"),
                ({"host_vars/exit1/vrfs.yaml": vrfs, "host_vars/exit1/bgp.yaml": settings}, "exit1/red bgp_peer_group_overrides in host_vars/exit1"),
                ({"host_vars/exit1.yaml": "x: 1\n", "group_vars/exits/all.yaml": vrfs + settings}, "group_vars/exits/all.yaml/red bgp_peer_group_overrides")):
            with self.subTest(sorted(files)):
                for name in ("host_vars", "group_vars/exits"):
                    shutil.rmtree(self.inventory / name, ignore_errors=True)
                (self.inventory / "group_vars/all/bgp.yaml").unlink(missing_ok=True)
                for name, text in {"host_vars/exit2.yaml": "vrfs: {}\n", **files}.items():
                    (self.inventory / name).parent.mkdir(parents=True, exist_ok=True)
                    (self.inventory / name).write_text(text)
                before = self.snapshot()
                result = self.save("SHARED_BLEAF", peer_groups={"Underlay": group()}, removed_peer_groups=["External"])
                self.assertIn(f"by host-level peers: {named}. Removing", result.get("error", ""), result)
                self.assertEqual(self.snapshot(), before)

    def test_unreferenced_peer_group_can_still_be_removed(self):
        # Underlay is named by no peer; 192.0.2.31 has no peer_group key
        result = self.save("SHARED_BLEAF", peer_groups={"External": group()}, removed_peer_groups=["Underlay"])
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.groups("SHARED_BLEAF"), ["External"])

    def test_same_group_name_in_another_profile_is_not_a_reference(self):
        # blue uses OTHER; the peers that name External sit in VRFs on SHARED_BLEAF
        result = self.save("OTHER", peer_groups={"WAN": group()}, removed_peer_groups=["External"])
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.groups("OTHER"), ["WAN"])

    def test_group_that_is_sent_again_is_not_leaving(self):
        result = self.save("SHARED_BLEAF", peer_groups={"Underlay": group(), "External": group()},
                           removed_peer_groups=["External"])
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.groups("SHARED_BLEAF"), ["Underlay", "External"])


if __name__ == "__main__":
    unittest.main()
