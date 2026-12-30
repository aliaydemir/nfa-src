#!/usr/bin/env python3
"""The top-level vxlan_int mapping follows a VRF through assign, unassign and delete.

roles/nvue_yaml renders the L3VNI VLAN of a VRF only from the top-level
vxlan_int mapping (VRF name -> VLAN). Create VRF writes the entry.

- assign-vrfs records the VLAN the source device renders (its own mapping
  entry, else the vxlan_int key of the copied stanza) in the mapping of the
  target, or refuses the whole request. A VRF without a VLAN of its own gets
  the group entry copied when the target has a mapping that hides it.
- unassign-vrf and delete-vrf-global take the entry NFA wrote away with the
  VRF: one a create wrote, and one an assign copied from the mapping of
  another device. An entry written by hand stays.
- A create without a VLAN that empties a commented mapping still writes a
  file that parses.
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


CREATE_VRF_BODY = _heredoc_body("create_vrf() {")
CREATE_VRF_BULK_BODY = _heredoc_body("create_vrf_bulk() {")
ASSIGN_VRFS_BODY = _heredoc_body("assign_vrfs() {")
UNASSIGN_VRF_BODY = _heredoc_body("unassign_vrf() {")
DELETE_VRF_GLOBAL_BODY = _heredoc_body("delete_vrf_global() {")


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


BGP_PROFILES = "bgp_profiles:\n  OVERLAY_LEAF:\n    ipv4_unicast_af: {}\n"
# A device with one VRF of its own
HOST = "lo_ip: 10.0.0.%d/32\nbgp_asn: %d\nvrfs:\n  default: {}\n  blue:\n    l3vni: 10001\n"
# A stanza made only of references: usable on any device that has lo_ip
TENANT = "  tenant2:\n    l3vni: 40002\n    lo: \"{{ lo_ip }}\"\n"


class L3vniVlanTestBase(unittest.TestCase):
    GROUP_VXLAN_INT = ""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.inventory = self.ansible_dir / "inventory"
        self.host_vars = self.inventory / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.group_all = self.inventory / "group_vars" / "all"
        self.group_all.mkdir(parents=True)
        (self.inventory / "inventory.ini").write_text("[switches]\nsrc\ndst\nleaf1\nleaf2\n")
        (self.group_all / "bgp_profiles.yaml").write_text(BGP_PROFILES)
        (self.group_all / "vlan_profiles.yaml").write_text(self.GROUP_VXLAN_INT + "vlan_profiles: {}\n")

    def write(self, name, text):
        path = self.host_vars / (name + ".yaml")
        path.write_text(text)
        return path

    def host(self, name):
        return YAML(typ="safe").load((self.host_vars / (name + ".yaml")).read_text())

    def files(self):
        return {str(p.relative_to(self.inventory)): p.read_bytes()
                for p in sorted(self.inventory.rglob("*")) if p.is_file()}

    def assign(self, vrfs, device="dst"):
        return run_action(ASSIGN_VRFS_BODY, {"device": device, "vrfs": vrfs}, self.ansible_dir)

    def unassign(self, vrf, device):
        return run_action(UNASSIGN_VRF_BODY, {"device": device, "vrf": vrf}, self.ansible_dir)

    def delete(self, vrf):
        return run_action(DELETE_VRF_GLOBAL_BODY, {"vrf_name": vrf}, self.ansible_dir)

    def create(self, **post):
        data = {"devices": ["leaf1", "leaf2"], "vrf_name": "green", "l3vni": 10002, "vxlan_int": 4002,
                "bgp_profile": "OVERLAY_LEAF", "leaking_enabled": False, "leak_from_vrf": None}
        data.update(post)
        result = run_action(CREATE_VRF_BULK_BODY, data, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        return result

    def assert_refused(self, result, before, *fragments):
        self.assertIs(result.get("success"), False, result)
        for fragment in fragments:
            self.assertIn(fragment, result["error"])
        self.assertEqual(self.files(), before)


class AssignRecordsTheVlanTest(L3vniVlanTestBase):
    """assign-vrfs: the target renders the L3VNI VLAN the source renders."""

    def source(self, stanza_key=True, mapping="vxlan_int:\n  tenant2: 4002\n"):
        return self.write("src", HOST % (1, 65001) + TENANT
                          + ("    vxlan_int: 4002\n" if stanza_key else "") + mapping)

    def test_entry_is_added_beside_the_ones_the_target_has(self):
        self.source()
        self.write("dst", HOST % (3, 65003) + "vxlan_int:\n  blue: 3001\n")
        self.assertEqual(self.assign(["tenant2"]), {"success": True, "added": ["tenant2"]})
        dst = self.host("dst")
        self.assertEqual(dst["vxlan_int"], {"blue": 3001, "tenant2": 4002})
        self.assertEqual(dst["vrfs"]["tenant2"], {"l3vni": 40002, "lo": "{{ lo_ip }}", "vxlan_int": 4002})

    def test_target_without_a_mapping_gets_one(self):
        self.source()
        self.write("dst", HOST % (3, 65003))
        self.assertEqual(self.assign(["tenant2"]), {"success": True, "added": ["tenant2"]})
        self.assertEqual(self.host("dst")["vxlan_int"], {"tenant2": 4002})

    def test_key_of_the_stanza_is_used_when_the_source_has_no_entry(self):
        self.source(mapping="")
        self.write("dst", HOST % (3, 65003) + "vxlan_int:\n  blue: 3001\n")
        self.assertTrue(self.assign(["tenant2"])["success"])
        self.assertEqual(self.host("dst")["vxlan_int"], {"blue": 3001, "tenant2": 4002})

    def test_entry_of_the_source_wins_over_the_key_of_the_stanza(self):
        # The role renders the mapping entry on the source, not the key
        self.source(mapping="vxlan_int:\n  tenant2: 4010\n")
        self.write("dst", HOST % (3, 65003))
        self.assertTrue(self.assign(["tenant2"])["success"])
        dst = self.host("dst")
        self.assertEqual(dst["vxlan_int"], {"tenant2": 4010})
        self.assertEqual(dst["vrfs"]["tenant2"]["vxlan_int"], 4002)

    def test_entry_of_the_source_is_used_without_a_key_in_the_stanza(self):
        self.source(stanza_key=False)
        self.write("dst", HOST % (3, 65003) + "vxlan_int:\n  blue: 3001\n")
        self.assertTrue(self.assign(["tenant2"])["success"])
        dst = self.host("dst")
        self.assertEqual(dst["vxlan_int"], {"blue": 3001, "tenant2": 4002})
        self.assertNotIn("vxlan_int", dst["vrfs"]["tenant2"])

    def test_leftover_entry_of_the_target_is_replaced(self):
        self.source(mapping="vxlan_int:\n  tenant2: 4010\n")
        self.write("dst", HOST % (3, 65003) + "vxlan_int:\n  tenant2: 4002\n")
        self.assertTrue(self.assign(["tenant2"])["success"])
        self.assertEqual(self.host("dst")["vxlan_int"], {"tenant2": 4010})

    def test_vlan_of_another_vrf_on_the_target_refuses_everything(self):
        self.source()
        self.write("src2", HOST % (2, 65002) + "  shared:\n    l3vni: 5000\n")
        self.write("dst", HOST % (3, 65003) + "vxlan_int:\n  blue: 4002\n")
        before = self.files()
        result = self.assign(["shared", "tenant2"])
        self.assert_refused(result, before, "VLAN 4002 is already the L3VNI VLAN of VRF blue")
        self.assertEqual(
            result["error"],
            "Nothing was assigned to dst. VRF tenant2 cannot get its L3VNI VLAN on this device: "
            "VLAN 4002 is already the L3VNI VLAN of VRF blue")

    def test_vlan_that_the_target_has_for_servers_refuses(self):
        self.source()
        (self.group_all / "vlan_profiles.yaml").write_text("vlan_profiles:\n  WEB:\n    vlans:\n      4002: {l2vni: 14002}\n")
        for of_its_own in ("vlan_templates: [WEB]\n", "vlan_unique: {rack: {vlans: {4002: {}}}}\n"):
            self.write("dst", HOST % (3, 65003) + of_its_own)
            self.assert_refused(self.assign(["tenant2"]), self.files(),
                                "VRF tenant2 cannot get its L3VNI VLAN on this device: VLAN 4002 is a VLAN for servers there")
        self.write("dst", HOST % (3, 65003))
        self.assertTrue(self.assign(["tenant2"])["success"])

    def test_two_vrfs_of_one_request_with_the_same_vlan_are_refused(self):
        self.source()
        self.write("src2", HOST % (2, 65002) + "  tenant3:\n    l3vni: 40003\n    vxlan_int: 4002\n")
        self.write("dst", HOST % (3, 65003))
        before = self.files()
        self.assert_refused(self.assign(["tenant2", "tenant3"]), before,
                            "VRF tenant3 cannot get its L3VNI VLAN on this device",
                            "VLAN 4002 is already the L3VNI VLAN of VRF tenant2")

    def test_value_that_is_not_a_vlan_id_refuses(self):
        self.source(stanza_key=False, mapping="vxlan_int:\n  tenant2: \"{{ l3_vlan }}\"\n")
        self.write("dst", HOST % (3, 65003))
        before = self.files()
        result = self.assign(["tenant2"])
        self.assert_refused(result, before)
        self.assertEqual(
            result["error"],
            "Nothing was assigned to dst. VRF tenant2 cannot get its L3VNI VLAN on this device: "
            "vxlan_int {{ l3_vlan }} on src is not a VLAN id (1-4094). Correct it there first")

    def test_vrf_without_a_vlan_leaves_the_mapping_alone(self):
        self.write("src", HOST % (1, 65001) + "  shared:\n    l3vni: 5000\n")
        for name, mapping, expected in (
                ("mapping with other entries", "vxlan_int:\n  blue: 3001\n", {"blue": 3001}),
                ("entry written by hand for the VRF", "vxlan_int:\n  shared: 4006\n", {"shared": 4006}),
                ("no mapping", "", None)):
            with self.subTest(case=name):
                self.write("dst", HOST % (3, 65003) + mapping)
                self.assertEqual(self.assign(["shared"]), {"success": True, "added": ["shared"]})
                self.assertEqual(self.host("dst").get("vxlan_int"), expected)


class AssignWithGroupMappingTest(L3vniVlanTestBase):
    GROUP_VXLAN_INT = "vxlan_int:\n  grp: 3100\n  blue: 3001\n  unused: 3101\n"

    def setUp(self):
        super().setUp()
        self.write("src", HOST % (1, 65001) + TENANT + "    vxlan_int: 4050\n"
                   + "  grp:\n    l3vni: 40100\n" + "vxlan_int:\n  blue: 3001\n  tenant2: 4050\n")

    def test_new_mapping_carries_the_group_entries_of_every_vrf_the_target_has(self):
        # A mapping on the device hides the group one as a whole
        for order in (["tenant2", "grp"], ["grp", "tenant2"]):
            with self.subTest(order=order):
                self.write("dst", HOST % (3, 65003))
                self.assertEqual(self.assign(order), {"success": True, "added": order})
                self.assertEqual(self.host("dst")["vxlan_int"], {"blue": 3001, "grp": 3100, "tenant2": 4050})

    def test_group_entry_is_copied_into_a_mapping_that_hides_it(self):
        self.write("dst", HOST % (3, 65003) + "vxlan_int:\n  blue: 3001\n")
        self.assertEqual(self.assign(["grp"]), {"success": True, "added": ["grp"]})
        self.assertEqual(self.host("dst")["vxlan_int"], {"blue": 3001, "grp": 3100})

    def test_group_entry_is_not_copied_over_an_entry_written_by_hand(self):
        self.write("dst", HOST % (3, 65003) + "vxlan_int:\n  grp: 3555\n")
        self.assertTrue(self.assign(["grp"])["success"])
        self.assertEqual(self.host("dst")["vxlan_int"], {"grp": 3555})

    def test_target_that_inherits_the_group_mapping_is_left_without_one(self):
        self.write("dst", HOST % (3, 65003))
        self.assertTrue(self.assign(["grp"])["success"])
        self.assertNotIn("vxlan_int", self.host("dst"))

    def test_group_entry_that_clashes_on_the_target_refuses(self):
        self.write("dst", HOST % (3, 65003) + "vxlan_int:\n  blue: 3100\n")
        before = self.files()
        self.assert_refused(self.assign(["grp"]), before,
                            "Nothing was assigned to dst. VRF grp cannot get its L3VNI VLAN on this device: ",
                            "VLAN 3100 of the group vxlan_int mapping is already the L3VNI VLAN of VRF blue")

    def test_unreadable_group_mapping_refuses_only_when_a_vlan_is_recorded(self):
        # switches is a group of the inventory, so Ansible loads the file
        group = self.inventory / "group_vars" / "switches"
        group.mkdir()
        (group / "broken.yaml").write_text("vxlan_int: [unclosed\n")
        self.write("dst", HOST % (3, 65003))
        before = self.files()
        result = self.assign(["tenant2"])
        self.assert_refused(result, before,
                            "VRF tenant2 cannot get its L3VNI VLAN on this device: "
                            "the vxlan_int mappings in group_vars could not be read (")
        self.assertTrue(result["error"].endswith("Fix that file first"))
        # A VRF without a VLAN needs nothing from the group mappings
        self.assertEqual(self.assign(["grp"]), {"success": True, "added": ["grp"]})
        self.assertNotIn("vxlan_int", self.host("dst"))


class GroupMappingForSomeGroupsTest(L3vniVlanTestBase):
    """Mappings that do not reach every host: without an INI inventory NFA cannot tell which applies."""

    def setUp(self):
        super().setUp()
        group = self.inventory / "group_vars" / "leaf"
        group.mkdir()
        (group / "vlans.yaml").write_text("vxlan_int:\n  tenant2: 4777\n  blue: 3001\n")
        self.write("src", HOST % (1, 65001) + TENANT + "    vxlan_int: 4002\n")
        self.ini = self.inventory / "inventory.ini"
        self.ini.unlink()

    def test_with_the_groups_of_the_device_it_is_known(self):
        for ini, blue in (("[leaf]\ndst\nsrc\n", {"blue": 3001}), ("[leaf]\nsrc\n[border]\ndst\n", {})):
            with self.subTest(ini):
                self.ini.write_text(ini)
                self.write("dst", HOST % (3, 65003))
                self.assertEqual(self.assign(["tenant2"]), {"success": True, "added": ["tenant2"]})
                self.assertEqual(self.host("dst")["vxlan_int"], dict(blue, tenant2=4002))

    def test_vlan_of_the_assigned_vrf_is_given_so_only_other_vrfs_can_be_unsure(self):
        # dst has blue, whose VLAN depends on which group mapping applies
        self.write("dst", HOST % (3, 65003))
        before = self.files()
        result = self.assign(["tenant2"])
        self.assert_refused(result, before, "Cannot tell which L3VNI VLAN VRF blue has on this device")
        # The advice is one that works here: Assign has no VLAN field to
        # leave empty, as Create VRF has
        self.assertTrue(result["error"].endswith(
            "Add vxlan_int to the host_vars of the device by hand first, then assign the VRF again"),
            result["error"])
        self.assertNotIn("create the VRF", result["error"])
        # Without blue nothing is unsure: tenant2 itself gets the given VLAN
        self.write("dst", "lo_ip: 10.0.0.3/32\nbgp_asn: 65003\nvrfs:\n  default: {}\n")
        self.assertEqual(self.assign(["tenant2"]), {"success": True, "added": ["tenant2"]})
        self.assertEqual(self.host("dst")["vxlan_int"], {"tenant2": 4002})


    def test_several_vrfs_that_are_unsure_are_named_in_the_plural(self):
        (self.inventory / "group_vars" / "leaf" / "vlans.yaml").write_text(
            "vxlan_int:\n  tenant2: 4777\n  blue: 3001\n  red: 3002\n")
        self.write("dst", HOST % (3, 65003) + "  red:\n    l3vni: 10003\n")
        before = self.files()
        self.assert_refused(self.assign(["tenant2"]), before,
                            "Cannot tell which L3VNI VLAN VRFs blue, red have on this device: ")


class AssignedEntryGoesWithTheVrfTest(L3vniVlanTestBase):
    """The source pins the VLAN in its own top-level mapping only, without a
    vxlan_int key in the stanza. The entry an assign copies from there is
    taken back when the VRF leaves the target."""

    def setUp(self):
        super().setUp()
        self.write("src", HOST % (1, 65001) + TENANT + "vxlan_int:\n  tenant2: 4002\n")

    def test_assign_then_unassign_returns_the_host_data(self):
        for name, mapping in (("target without a mapping", ""),
                              ("target with a mapping", "vxlan_int:\n  blue: 3001\n")):
            with self.subTest(case=name):
                self.write("dst", HOST % (3, 65003) + mapping)
                before = self.host("dst")
                self.assertEqual(self.assign(["tenant2"]), {"success": True, "added": ["tenant2"]})
                self.assertEqual(self.host("dst")["vxlan_int"].get("tenant2"), 4002)
                self.assertNotIn("vxlan_int", self.host("dst")["vrfs"]["tenant2"])
                self.assertIs(self.unassign("tenant2", "dst")["success"], True)
                self.assertEqual(self.host("dst"), before)

    def test_assign_then_delete_returns_the_host_data(self):
        self.write("dst", HOST % (3, 65003) + "vxlan_int:\n  blue: 3001\n")
        before = self.host("dst")
        self.assertTrue(self.assign(["tenant2"])["success"])
        result = self.delete("tenant2")
        self.assertIs(result["success"], True, result)
        self.assertEqual(sorted(result["devices_updated"]), ["dst", "src"])
        self.assertEqual(self.host("dst"), before)

    def test_removed_vrf_created_again_without_a_vlan_is_assigned_without_one(self):
        # The entry an earlier assign wrote must not come back to life
        self.write("dst", HOST % (3, 65003))
        self.assertTrue(self.assign(["tenant2"])["success"])
        self.assertIs(self.unassign("tenant2", "dst")["success"], True)
        self.assertIs(self.delete("tenant2")["success"], True)
        self.write("leaf1", HOST % (4, 65004))
        self.create(devices=["leaf1"], vrf_name="tenant2", l3vni=40002, vxlan_int=None)
        self.assertEqual(self.assign(["tenant2"]), {"success": True, "added": ["tenant2"]})
        self.assertNotIn("vxlan_int", self.host("dst"))

    def test_entry_with_a_vlan_no_other_device_maps_is_kept(self):
        # Written by hand: it is neither what the stanza names nor what an
        # assign would have copied
        self.write("dst", HOST % (3, 65003) + TENANT + "vxlan_int:\n  tenant2: 4099\n")
        self.assertIs(self.unassign("tenant2", "dst")["success"], True)
        self.assertEqual(self.host("dst")["vxlan_int"], {"tenant2": 4099})

    def test_entry_is_kept_when_the_file_of_the_other_device_cannot_be_read(self):
        self.write("dst", HOST % (3, 65003))
        self.assertTrue(self.assign(["tenant2"])["success"])
        self.write("src", "vrfs: [unclosed\n")
        self.assertIs(self.unassign("tenant2", "dst")["success"], True)
        self.assertEqual(self.host("dst")["vxlan_int"], {"tenant2": 4002})


class RemoveTakesTheEntryBackTest(L3vniVlanTestBase):
    """unassign-vrf / delete-vrf-global undo what Create VRF wrote."""

    def setUp(self):
        super().setUp()
        self.write("leaf1", HOST % (1, 65001) + "vxlan_int:\n  blue: 3001\n")   # mapping of its own
        self.write("leaf2", HOST % (2, 65002))                                  # none

    def state(self):
        return {name: self.host(name) for name in ("leaf1", "leaf2")}

    def test_create_then_delete_returns_the_host_data(self):
        before = self.state()
        self.create()
        self.assertEqual(self.host("leaf1")["vxlan_int"], {"blue": 3001, "green": 4002})
        self.assertEqual(self.host("leaf2")["vxlan_int"], {"green": 4002})
        result = self.delete("green")
        self.assertIs(result["success"], True, result)
        self.assertEqual(sorted(result["devices_updated"]), ["leaf1", "leaf2"])
        self.assertEqual(self.state(), before)

    def test_create_then_unassign_returns_the_host_data(self):
        before = self.state()
        self.create()
        for device in ("leaf1", "leaf2"):
            self.assertIs(self.unassign("green", device)["success"], True)
        self.assertEqual(self.state(), before)

    def test_entry_written_by_hand_is_kept(self):
        # blue has no vxlan_int key in its stanza and no group entry
        self.assertIs(self.unassign("blue", "leaf1")["success"], True)
        self.assertEqual(self.host("leaf1")["vxlan_int"], {"blue": 3001})

    def test_entry_changed_by_hand_after_the_create_is_kept(self):
        self.create(devices=["leaf1"])
        path = self.host_vars / "leaf1.yaml"
        path.write_text(path.read_text().replace("green: 4002", "green: 4003"))
        self.assertIs(self.delete("green")["success"], True)
        self.assertEqual(self.host("leaf1")["vxlan_int"], {"blue": 3001, "green": 4003})

    def test_removed_vrf_assigned_again_renders_the_vlan_of_its_new_source(self):
        self.create()
        self.assertIs(self.delete("green")["success"], True)
        self.create(devices=["leaf2"], vxlan_int=4010)
        self.assertEqual(self.assign(["green"], device="leaf1"), {"success": True, "added": ["green"]})
        self.assertEqual(self.host("leaf1")["vxlan_int"], {"blue": 3001, "green": 4010})

    def test_unassign_then_assign_keeps_the_vlan(self):
        self.create()
        self.assertIs(self.unassign("green", "leaf1")["success"], True)
        self.assertEqual(self.host("leaf1")["vxlan_int"], {"blue": 3001})
        self.assertEqual(self.assign(["green"], device="leaf1"), {"success": True, "added": ["green"]})
        self.assertEqual(self.host("leaf1")["vxlan_int"], {"blue": 3001, "green": 4002})

    def test_emptied_mapping_that_carried_a_comment_leaves_a_file_that_parses(self):
        # Without a readable group mapping the emptied key stays, as {}
        # (switches is a group of the inventory, so Ansible loads the file)
        group = self.inventory / "group_vars" / "switches"
        group.mkdir()
        (group / "broken.yaml").write_text("vxlan_int: [unclosed\n")
        for action in ("unassign", "delete"):
            for block in ("vxlan_int:\n  # L3VNI VLAN pins of this leaf\n  green: 4002\n",
                          "vxlan_int:   # L3VNI VLAN pins of this leaf\n  green: 4002\n"):
                with self.subTest(action=action, block=block):
                    path = self.write("leaf2", HOST % (2, 65002) + "  green:\n    l3vni: 10002\n"
                                      "    vxlan_int: 4002\n" + block + "after: 1\n")
                    result = self.unassign("green", "leaf2") if action == "unassign" else self.delete("green")
                    self.assertIs(result["success"], True, result)
                    host = pyyaml.safe_load(path.read_text())
                    self.assertEqual(host["vxlan_int"], {})
                    self.assertEqual(host["after"], 1)
                    self.assertNotIn("green", host["vrfs"])
                    self.assertIn("# L3VNI VLAN pins of this leaf", path.read_text())


class RemoveWithGroupMappingTest(L3vniVlanTestBase):
    GROUP_VXLAN_INT = "vxlan_int:\n  blue: 3001\n  ghost: 3002\n"

    def setUp(self):
        super().setUp()
        self.write("leaf1", HOST % (1, 65001) + "vxlan_int:\n  blue: 3001\n")
        self.write("leaf2", HOST % (2, 65002))

    def test_emptied_mapping_stays_when_the_group_names_a_vrf_the_device_keeps(self):
        # An empty mapping set by hand must not give way to the group one,
        # which would start to render VLAN 3001 for blue
        self.write("leaf2", HOST % (2, 65002) + "vxlan_int: {}\n")
        self.create(devices=["leaf2"])
        self.assertEqual(self.host("leaf2")["vxlan_int"], {"green": 4002})
        self.assertIs(self.delete("green")["success"], True)
        self.assertEqual(self.host("leaf2")["vxlan_int"], {})

    def test_group_entry_copied_by_a_create_without_a_vlan_is_taken_back(self):
        self.create(devices=["leaf1"], vrf_name="ghost", l3vni=10020, vxlan_int=None)
        self.assertEqual(self.host("leaf1")["vxlan_int"], {"blue": 3001, "ghost": 3002})
        self.assertIs(self.delete("ghost")["success"], True)
        self.assertEqual(self.host("leaf1")["vxlan_int"], {"blue": 3001})

    def test_group_entries_a_create_carried_over_stay(self):
        self.create(devices=["leaf2"])
        self.assertEqual(self.host("leaf2")["vxlan_int"], {"blue": 3001, "green": 4002})
        self.assertIs(self.delete("green")["success"], True)
        self.assertEqual(self.host("leaf2")["vxlan_int"], {"blue": 3001})


class CreateWithoutVlanTest(L3vniVlanTestBase):
    """A leftover entry removed by a create without a VLAN may be the last one."""

    BLOCKS = {
        "comment inside the block": "vxlan_int:\n  # L3VNI VLAN pins of this leaf\n  green: 3999\n",
        "comment on the key line": "vxlan_int:   # L3VNI VLAN pins of this leaf\n  green: 3999\n",
        "no comment": "vxlan_int:\n  green: 3999\n",
    }

    def test_emptied_commented_mapping_still_writes_a_file_that_parses(self):
        for action in ("bulk", "single"):
            for name, block in self.BLOCKS.items():
                with self.subTest(action=action, block=name):
                    path = self.write("leaf2", HOST % (2, 65002) + block + "after: 1\n")
                    if action == "bulk":
                        result = run_action(CREATE_VRF_BULK_BODY, {
                            "devices": ["leaf2"], "vrf_name": "green", "l3vni": 10002,
                            "bgp_profile": "OVERLAY_LEAF"}, self.ansible_dir)
                    else:
                        result = run_action(CREATE_VRF_BODY, {
                            "device": "leaf2", "vrf_name": "green", "l3vni": 10002,
                            "bgp_profile": "OVERLAY_LEAF"}, self.ansible_dir)
                    self.assertIs(result["success"], True, result)
                    # PyYAML is the parser Ansible uses
                    host = pyyaml.safe_load(path.read_text())
                    self.assertEqual(host["vxlan_int"], {})
                    self.assertEqual(host["after"], 1)
                    self.assertIn("green", host["vrfs"])
                    if name != "no comment":
                        self.assertIn("# L3VNI VLAN pins of this leaf", path.read_text())
                    # The empty mapping stands next to its key: ruamel 0.17
                    # writes one that is left below its comment at column 0
                    self.assertIn("\nvxlan_int: {}", path.read_text())


if __name__ == "__main__":
    unittest.main()
