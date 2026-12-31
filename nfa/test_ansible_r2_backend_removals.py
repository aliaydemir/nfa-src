#!/usr/bin/env python3
"""What removing a VRF or a VLAN profile from a device reports and leaves behind.

- unassign-vrf: a route-leak clean-up that could not be written is not
  reported as done. An empty stanza in a BGP profile (route_import: with
  nothing under it) is not a failure: unassign-vrf and delete-vrf-global skip
  it and still clean the profiles after it.
- unassign-vlan and the delete-vlan cascade: a vlan_templates list the removal
  empties goes with it, so the host file is as it was before the first assign.
  Where a group_vars file sets vlan_templates the empty list stays: it
  overrides the list the device would inherit. The file still parses when
  that list carried a comment.
- unassign-vrf and delete-vrf-global: a vrfs mapping the removal empties and
  that carried a comment leaves a file that parses.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml as pyyaml
from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "html" / "fabric-api.sh"
SCRIPT_TEXT = SCRIPT_PATH.read_text(encoding="utf-8")


def _bash_single_quoted_var(name):
    """Extract the value of a NAME='...' bash assignment (no inner quotes)."""
    marker = name + "='"
    start = SCRIPT_TEXT.index(marker) + len(marker)
    return SCRIPT_TEXT[start:SCRIPT_TEXT.index("'", start)]


def _heredoc_body(marker, opener="python3 << PYTHON\n"):
    """Extract the python heredoc body of a function by its opening line."""
    start = SCRIPT_TEXT.index(opener, SCRIPT_TEXT.index(marker)) + len(opener)
    body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
    # Expand the shared defs exactly as the unquoted heredoc would
    body = re.sub(r"^\$(NFA_[A-Z_]+_DEF)$", lambda m: _bash_single_quoted_var(m.group(1)), body, flags=re.M)
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


UNASSIGN_VRF_BODY = _heredoc_body("unassign_vrf() {")
DELETE_VRF_GLOBAL_BODY = _heredoc_body("delete_vrf_global() {")
UNASSIGN_VLAN_BODY = _heredoc_body("unassign_vlan() {")
DELETE_VLAN_BODY = _heredoc_body("delete_vlan() {")
ASSIGN_VLANS_BODY = _heredoc_body("assign_vlans() {")


def run_action(body, post_data, ansible_dir):
    """Exec a heredoc body with POST_DATA/ANSIBLE_DIR set; return its JSON."""
    saved = {k: os.environ.get(k) for k in ("POST_DATA", "ANSIBLE_DIR", "NFA_DIR")}
    os.environ["POST_DATA"] = json.dumps(post_data)
    os.environ["ANSIBLE_DIR"] = str(ansible_dir)
    os.environ["NFA_DIR"] = str(ROOT / "nfa")
    stdout = io.StringIO()
    hook = sys.excepthook
    try:
        with contextlib.redirect_stdout(stdout):
            try:
                exec(compile(body, str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
            except SystemExit:
                pass
    finally:
        sys.excepthook = hook
        for key, val in saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
    return json.loads(stdout.getvalue().strip().splitlines()[-1])


VLAN_PROFILES = """\
vlan_profiles:
  VLAN_10:
    vlans:
      10:
        description: ten
  VLAN_20:
    vlans:
      20:
        description: twenty
  VLAN_30:
    vlans:
      30:
        description: thirty
"""


class RemovalTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.inventory = self.ansible_dir / "inventory"
        self.host_vars = self.inventory / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.group_all = self.inventory / "group_vars" / "all"
        self.group_all.mkdir(parents=True)
        (self.inventory / "inventory.ini").write_text("[switches]\nleaf1\nleaf2\n")
        (self.group_all / "vlan_profiles.yaml").write_text(VLAN_PROFILES)
        (self.group_all / "sw_port_profiles.yaml").write_text("sw_port_profiles: {}\n")

    def host(self, name, text):
        path = self.host_vars / name
        path.write_text(text)
        return path

    def group(self, text, name="leaf"):
        path = self.inventory / "group_vars" / name
        path.mkdir(exist_ok=True)
        (path / "vlans.yaml").write_text(text)
        return path / "vlans.yaml"

    @staticmethod
    def load(path):
        return YAML(typ="safe").load(path.read_text())


# A profile without a stanza, with an empty address family and with an empty
# route_import, in front of the one that imports from BLUE: the role accepts
# all three
PROFILES_WITH_EMPTY_STANZAS = (
    "bgp_profiles:\n  BARE:\n  NO_AF:\n    ipv4_unicast_af:\n  NO_IMPORT:\n    ipv4_unicast_af:\n"
    "      route_import:\n  NO_LIST:\n    ipv4_unicast_af:\n      route_import:\n        from_vrf:\n"
    "  SHARED:\n    ipv4_unicast_af:\n      route_import:\n        from_vrf:\n"
    "          - BLUE\n          - RED\n")


class UnassignVrfLeakCleanupTest(RemovalTestBase):
    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can write to a read-only directory")
    def test_cleanup_that_was_not_written_is_not_reported_as_done(self):
        # The reference is found and taken out in memory, but the directory
        # of bgp_profiles.yaml cannot be written
        profiles = self.group_all / "bgp_profiles.yaml"
        profiles.write_text(
            "bgp_profiles:\n  SHARED:\n    ipv4_unicast_af:\n      route_import:\n        from_vrf:\n"
            "          - BLUE\n")
        leaf = self.host("leaf1.yaml", "vrfs:\n  default: {}\n  BLUE:\n    l3vni: 4001\n")
        before = profiles.read_bytes()
        os.chmod(self.group_all, 0o555)
        self.addCleanup(os.chmod, self.group_all, 0o755)
        result = run_action(UNASSIGN_VRF_BODY, {"device": "leaf1", "vrf": "BLUE"}, self.ansible_dir)
        self.assertIs(result["success"], True)
        self.assertIs(result["leaking_cleanup_failed"], True)
        self.assertTrue(result["warning"].startswith("leak cleanup failed: "), result["warning"])
        self.assertIs(result["leaking_removed"], False)
        self.assertEqual(profiles.read_bytes(), before)
        self.assertNotIn("BLUE", self.load(leaf)["vrfs"])

    def test_empty_stanza_of_a_profile_is_not_a_failed_cleanup(self):
        profiles = self.group_all / "bgp_profiles.yaml"
        profiles.write_text(PROFILES_WITH_EMPTY_STANZAS)
        self.host("leaf1.yaml", "vrfs:\n  default: {}\n  BLUE:\n    l3vni: 4001\n")
        result = run_action(UNASSIGN_VRF_BODY, {"device": "leaf1", "vrf": "BLUE"}, self.ansible_dir)
        # no leaking_cleanup_failed, no warning: the page shows a plain success
        self.assertEqual(result, {"success": True, "leaking_removed": True, "remaining_devices": 0})
        loaded = self.load(profiles)["bgp_profiles"]
        self.assertEqual(loaded["SHARED"]["ipv4_unicast_af"]["route_import"], {"from_vrf": ["RED"]})
        self.assertEqual(list(loaded), ["BARE", "NO_AF", "NO_IMPORT", "NO_LIST", "SHARED"])

    def test_empty_stanza_without_a_reference_reports_nothing(self):
        # The VRF is named nowhere: nothing to remove and nothing failed
        profiles = self.group_all / "bgp_profiles.yaml"
        profiles.write_text("bgp_profiles:\n  NO_IMPORT:\n    ipv4_unicast_af:\n      route_import:\n")
        before = profiles.read_bytes()
        self.host("leaf1.yaml", "vrfs:\n  default: {}\n  BLUE:\n    l3vni: 4001\n")
        result = run_action(UNASSIGN_VRF_BODY, {"device": "leaf1", "vrf": "BLUE"}, self.ansible_dir)
        self.assertEqual(result, {"success": True, "leaking_removed": False, "remaining_devices": 0})
        self.assertEqual(profiles.read_bytes(), before)

    def test_cleanup_that_was_written_is_reported(self):
        profiles = self.group_all / "bgp_profiles.yaml"
        profiles.write_text(
            "bgp_profiles:\n  SHARED:\n    ipv4_unicast_af:\n      route_import:\n        from_vrf:\n"
            "          - BLUE\n          - RED\n")
        self.host("leaf1.yaml", "vrfs:\n  default: {}\n  BLUE:\n    l3vni: 4001\n")
        result = run_action(UNASSIGN_VRF_BODY, {"device": "leaf1", "vrf": "BLUE"}, self.ansible_dir)
        self.assertEqual(result, {"success": True, "leaking_removed": True, "remaining_devices": 0})
        self.assertEqual(self.load(profiles)["bgp_profiles"]["SHARED"]["ipv4_unicast_af"]["route_import"],
                         {"from_vrf": ["RED"]})


class DeleteVrfGlobalLeakCleanupTest(RemovalTestBase):
    def test_empty_stanza_of_a_profile_is_not_a_failed_cleanup(self):
        profiles = self.group_all / "bgp_profiles.yaml"
        profiles.write_text(PROFILES_WITH_EMPTY_STANZAS)
        leaf = self.host("leaf1.yaml", "vrfs:\n  default: {}\n  BLUE:\n    l3vni: 4001\n")
        result = run_action(DELETE_VRF_GLOBAL_BODY, {"vrf_name": "BLUE"}, self.ansible_dir)
        self.assertEqual(result, {"success": True, "devices_updated": ["leaf1"], "leaking_removed": True})
        self.assertEqual(self.load(profiles)["bgp_profiles"]["SHARED"]["ipv4_unicast_af"]["route_import"],
                         {"from_vrf": ["RED"]})
        self.assertEqual(self.load(leaf), {"vrfs": {"default": {}}})

    def test_a_file_that_is_not_changed_and_still_has_the_vrf_is_named(self):
        # Ansible reads <device>.json and <device> without an extension as well: "deleted" was said, and the VRF stayed
        (self.inventory / "inventory.ini").write_text("[switches]\nleaf1\nleaf2\nleaf3\nleaf4.dc1\n")
        self.host("leaf1.yaml", "vrfs:\n  BLUE: {l3vni: 4001}\n")
        self.host("leaf2.json", '{"vrfs": {"BLUE": {"l3vni": 4001}}}')
        for name in ("leaf3", "leaf4.dc1"):
            self.host(name, "vrfs:\n  BLUE: {l3vni: 4001}\n")
        profiles = self.group_all / "bgp_profiles.yaml"
        profiles.write_text(PROFILES_WITH_EMPTY_STANZAS)
        stay = ["host_vars/leaf2.json", "host_vars/leaf3", "host_vars/leaf4.dc1"]
        result = run_action(DELETE_VRF_GLOBAL_BODY, {"vrf_name": "BLUE"}, self.ansible_dir)
        self.assertEqual((result["devices_updated"], sorted(result["group_vars_definitions"]), result["leaking_removed"]), (["leaf1"], stay, False))
        self.assertRegex(result["warning"], r"^VRF is still defined in host_vars/.*, which this did not change; leaking references were kept\.$")
        self.assertEqual(profiles.read_text(), PROFILES_WITH_EMPTY_STANZAS)


class EmptiedVrfsTest(RemovalTestBase):
    """ruamel writes an emptied block mapping whose key carries a comment as
    {} at column 0. The emptied vrfs stays in the file as a plain mapping."""

    HOSTS = (
        ("comment under the key", "vrfs:\n  # NOTE-VRFS\n  BLUE:\n    l3vni: 4001\n\n# NOTE-AFTER\nafter: 1\nlast: 2\n"),
        ("comment on the key line", "vrfs:  # NOTE-VRFS\n  BLUE:\n    l3vni: 4001\n\n# NOTE-AFTER\nafter: 1\nlast: 2\n"),
        ("blank line under the key", "vrfs:\n\n  BLUE:\n    l3vni: 4001\n\n# NOTE-AFTER\nafter: 1\nlast: 2\n"),
        ("no comment", "vrfs:\n  BLUE:\n    l3vni: 4001\n\n# NOTE-AFTER\nafter: 1\nlast: 2\n"),
    )

    def check(self, body, post):
        for name, text in self.HOSTS:
            with self.subTest(case=name):
                leaf = self.host("leaf1.yaml", text)
                result = run_action(body, post, self.ansible_dir)
                self.assertIs(result["success"], True, result)
                # PyYAML is the parser Ansible reads the file with
                self.assertEqual(pyyaml.safe_load(leaf.read_text()), {"vrfs": {}, "after": 1, "last": 2})
                lines = [line.strip() for line in leaf.read_text().splitlines() if line.strip()]
                # the comment that introduces the next key is still in front of it
                self.assertEqual(lines[lines.index("# NOTE-AFTER") + 1], "after: 1")
                if "NOTE-VRFS" in text:
                    self.assertIn("# NOTE-VRFS", leaf.read_text())

    def test_unassign_of_the_only_vrf_leaves_a_file_that_parses(self):
        self.check(UNASSIGN_VRF_BODY, {"device": "leaf1", "vrf": "BLUE"})

    def test_delete_of_the_only_vrf_leaves_a_file_that_parses(self):
        self.check(DELETE_VRF_GLOBAL_BODY, {"vrf_name": "BLUE"})


# A list that carries a comment line and is followed by a comment block and
# two keys (ruamel writes a plain [] behind the comment without the line
# break after it, which joins the two keys on one line)
COMMENTED_LIST = "vlan_templates:\n  # NOTE-LIST\n  - %s\n\n# NOTE-AFTER\nafter: 1\nlast: 2\n"


class UnassignVlanTest(RemovalTestBase):
    def unassign(self, vlan="VLAN_20"):
        return run_action(UNASSIGN_VLAN_BODY, {"device": "leaf1", "vlan": vlan}, self.ansible_dir)

    def test_list_the_removal_emptied_is_dropped_from_the_host_file(self):
        leaf = self.host("leaf1.yaml", "h_name: leaf1\nvlan_templates:\n  - VLAN_20\n")
        self.assertEqual(self.unassign(), {"success": True, "device": "leaf1", "removed_vlan": "VLAN_20"})
        self.assertEqual(self.load(leaf), {"h_name": "leaf1"})

    def test_list_that_keeps_other_profiles_stays(self):
        leaf = self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_20\n  - VLAN_10\n")
        self.assertIs(self.unassign()["success"], True)
        self.assertEqual(self.load(leaf), {"vlan_templates": ["VLAN_10"]})

    def test_emptied_list_stays_when_group_vars_set_vlan_templates(self):
        group = self.group("vlan_templates:\n  - VLAN_10\n")
        leaf = self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_20\n")
        self.assertIs(self.unassign()["success"], True)
        self.assertEqual(self.load(leaf), {"vlan_templates": []})
        self.assertEqual(self.load(group), {"vlan_templates": ["VLAN_10"]})

    def test_emptied_list_stays_when_a_group_vars_file_cannot_be_read(self):
        self.group("vlan_templates: [unclosed\n")
        leaf = self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_20\n")
        self.assertIs(self.unassign()["success"], True)
        self.assertEqual(self.load(leaf), {"vlan_templates": []})

    def test_emptied_list_that_carried_a_comment_stays_parseable(self):
        # ruamel writes the emptied list as [] at column 0 behind the comment
        self.group("vlan_templates:\n  - VLAN_10\n")
        leaf = self.host("leaf1.yaml", COMMENTED_LIST % "VLAN_20")
        self.assertEqual(self.unassign(), {"success": True, "device": "leaf1", "removed_vlan": "VLAN_20"})
        # PyYAML is the parser Ansible reads the file with
        self.assertEqual(pyyaml.safe_load(leaf.read_text()), {"vlan_templates": [], "after": 1, "last": 2})
        lines = [line.strip() for line in leaf.read_text().splitlines() if line.strip()]
        self.assertIn("# NOTE-LIST", lines)
        self.assertEqual(lines[lines.index("# NOTE-AFTER") + 1], "after: 1")

    def test_dropped_list_that_carried_a_comment_leaves_the_next_comment(self):
        leaf = self.host("leaf1.yaml", "h_name: leaf1\n" + COMMENTED_LIST % "VLAN_20")
        self.assertIs(self.unassign()["success"], True)
        self.assertEqual(pyyaml.safe_load(leaf.read_text()), {"h_name": "leaf1", "after": 1, "last": 2})
        lines = [line.strip() for line in leaf.read_text().splitlines() if line.strip()]
        self.assertEqual(lines[lines.index("# NOTE-AFTER") + 1], "after: 1")

    def test_only_the_first_of_two_equal_entries_is_removed(self):
        # As before: one request takes one entry out
        leaf = self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_20\n  - VLAN_10\n  - VLAN_20\n")
        self.assertIs(self.unassign()["success"], True)
        self.assertEqual(self.load(leaf), {"vlan_templates": ["VLAN_10", "VLAN_20"]})

    def test_assign_then_unassign_returns_the_host_data(self):
        leaf = self.host("leaf1.yaml", "h_name: leaf1\ninterfaces:\n  swp1:\n    description: x\n")
        before = self.load(leaf)
        added = run_action(ASSIGN_VLANS_BODY, {"device": "leaf1", "vlans": ["VLAN_20"]}, self.ansible_dir)
        self.assertIs(added["success"], True, added)
        self.assertEqual(self.load(leaf)["vlan_templates"], ["VLAN_20"])
        self.assertIs(self.unassign()["success"], True)
        self.assertEqual(self.load(leaf), before)


class DeleteVlanCascadeTest(RemovalTestBase):
    def delete(self, profile="VLAN_30"):
        return run_action(DELETE_VLAN_BODY, {"profile_name": profile}, self.ansible_dir)

    def test_cascade_drops_a_host_list_it_emptied(self):
        leaf1 = self.host("leaf1.yaml", "h_name: leaf1\nvlan_templates:\n  - VLAN_30\n")
        leaf2 = self.host("leaf2.yaml", "vlan_templates:\n  - VLAN_30\n  - VLAN_10\n")
        result = self.delete()
        self.assertIs(result["success"], True, result)
        self.assertEqual(sorted(result["updated_hosts"]), ["leaf1", "leaf2"])
        self.assertEqual(self.load(leaf1), {"h_name": "leaf1"})
        self.assertEqual(self.load(leaf2), {"vlan_templates": ["VLAN_10"]})

    def test_cascade_keeps_the_empty_list_when_group_vars_set_vlan_templates(self):
        group = self.group("vlan_templates:\n  - VLAN_30\n")
        leaf = self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_30\n")
        result = self.delete()
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.load(leaf), {"vlan_templates": []})
        # The list of the group is the definition the hosts inherit: it stays
        self.assertEqual(self.load(group), {"vlan_templates": []})

    def test_emptied_lists_that_carried_a_comment_stay_parseable(self):
        # ruamel writes the emptied list as [] at column 0 behind the comment
        group = self.group(COMMENTED_LIST % "VLAN_30")
        leaf = self.host("leaf1.yaml", COMMENTED_LIST % "VLAN_30")
        result = self.delete()
        self.assertIs(result["success"], True, result)
        self.assertNotIn("update_errors", result)
        for path in (leaf, group):
            # PyYAML is the parser Ansible reads the file with
            self.assertEqual(pyyaml.safe_load(path.read_text()), {"vlan_templates": [], "after": 1, "last": 2})
            lines = [line.strip() for line in path.read_text().splitlines() if line.strip()]
            self.assertIn("# NOTE-LIST", lines)
            self.assertEqual(lines[lines.index("# NOTE-AFTER") + 1], "after: 1")

    def test_cascade_removes_every_copy_of_the_profile(self):
        leaf = self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_30\n  - VLAN_10\n  - VLAN_30\n")
        self.assertIs(self.delete()["success"], True)
        self.assertEqual(self.load(leaf), {"vlan_templates": ["VLAN_10"]})


if __name__ == "__main__":
    unittest.main()
