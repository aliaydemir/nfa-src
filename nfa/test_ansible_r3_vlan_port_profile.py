#!/usr/bin/env python3
"""Port profiles: an Edit Port Profile save that changes nothing writes
nothing, a rename keeps the profile where it is, and a delete leaves a file
that can be read.

- trunk_allowed_vlan_range is rendered by the role as it is written (one VLAN
  ID, one range or several separated by commas) and before the list. The
  dialog sends its entries back one by one; unchanged, the key stays.
- Allow All that is on for the role (true, or yes / on, which Ansible reads as
  true) and stays on keeps the key as it is written, and what it shadows.
  A word in quotes is text for Ansible and on for the role: get-port-profiles
  hands the flags out as the role reads them, and a list that is saved
  replaces such a key.
- A key that is written without a value shows as an empty field: the field
  that stays empty leaves it as it is written.
- A renamed profile keeps its place, so the comment lines around it still
  introduce the profiles they were written for.
- delete-port-profile leaves the comment lines that follow the profile, also
  those of the first profile of the file, and the last profile under a
  comment leaves a plain empty mapping.

Made-up names.
"""

import sys
import tempfile
import unittest
from pathlib import Path

import yaml as pyyaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_ansible_r2_backend_comment_tail import (  # noqa: E402
    _heredoc_body, anchors, resaved, run_action)

UPDATE_PORT_PROFILE_BODY = _heredoc_body("update_port_profile() {")
DELETE_PORT_PROFILE_BODY = _heredoc_body("delete_port_profile() {")
GET_PORT_PROFILES_BODY = _heredoc_body("get_port_profiles() {", "python3 << 'PYTHON'\n")

RANGE_PROFILES = """\
sw_port_profiles:

  TRUNK_TENANTS:
    description: tenant trunks
    sw_port_mode: trunk
    trunk_allowed_vlan_range: 100-103,600-605   # tenants

  TRUNK_ONE_ID:
    sw_port_mode: trunk
    trunk_allowed_vlan_range: 100

  TRUNK_SHADOWED_LIST:
    sw_port_mode: trunk
    trunk_allowed_vlan_range: 60-250
    trunk_allowed_vlan_list: [101, 3010]
"""

ALL_PROFILES = """\
sw_port_profiles:
  TRUNK_ALL_YES:
    sw_port_mode: trunk
    trunk_allowed_vlan_all: yes   # every VLAN
    trunk_untagged: 1
  TRUNK_ALL_SHADOWS:
    sw_port_mode: trunk
    trunk_allowed_vlan_all: true
    trunk_allowed_vlan_range: 100-103
    trunk_allowed_vlan_list: [100, 200]
  TRUNK_ALL_OFF:
    sw_port_mode: trunk
    trunk_allowed_vlan_all: no
    trunk_allowed_vlan_list: [100, 200]
"""

QUOTED_PROFILES = """\
sw_port_profiles:
  TRUNK_QUOTED_NO:
    sw_port_mode: trunk
    trunk_allowed_vlan_all: "no"   # text, not a boolean
    trunk_allowed_vlan_list: [102]
  TRUNK_PLAIN_OFF:
    sw_port_mode: trunk
    trunk_allowed_vlan_all: off
    trunk_allowed_vlan_list: [102]
  FLAGS:
    sw_port_mode: access
    access_vlan: 10
    stp_bpduguard: yes
    stp_portadminedge: No
    stp_portautoedge: 'off'
    stp_portautoedgedisable: ON
    stp_portbpdufilter: false
"""
FLAG_KEYS = ("trunk_allowed_vlan_all", "stp_bpduguard", "stp_portadminedge", "stp_portautoedge",
             "stp_portautoedgedisable", "stp_portbpdufilter")

VALUELESS_PROFILES = """\
sw_port_profiles:
  TRUNK_EMPTY_RANGE:
    sw_port_mode: trunk
    trunk_allowed_vlan_range:
    trunk_allowed_vlan_list: [100, 101]
  TRUNK_EMPTY_KEYS:
    description:
    sw_port_mode: trunk
    trunk_untagged:
    trunk_allowed_vlan_all: true
    trunk_allowed_vlan_list:
    access_vlan:
  ACCESS_EMPTY_KEYS:
    description: ''
    sw_port_mode: access
    access_vlan: 10
    trunk_untagged:
    trunk_allowed_vlan_range:

  # NOTE-END
  END:
    sw_port_mode: access
    access_vlan: 20
"""

COMMENTED_PROFILES = """\
sw_port_profiles:
  # NOTE-UPLINK
  TRUNK_UP:   # to the spines
    sw_port_mode: trunk
    trunk_allowed_vlan_all: true

  # NOTE-RACK1 first line
  # NOTE-RACK1 second line
  ACCESS_RACK1:
    sw_port_mode: access
    access_vlan: 10

  # NOTE-RACK2
  ACCESS_RACK2:
    sw_port_mode: access
    access_vlan: 20
"""


class PortProfileTestBase(unittest.TestCase):
    PROFILES = ""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        group_all.mkdir(parents=True)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir()
        self.file = group_all / "sw_port_profiles.yaml"
        self.file.write_text(self.PROFILES)

    def update(self, name, **fields):
        post = {"original_name": name, "profile_name": name, "sw_port_mode": "trunk"}
        post.update(fields)
        return run_action(UPDATE_PORT_PROFILE_BODY, post, self.ansible_dir)

    def profiles(self):
        # PyYAML reads the file as Ansible does (YAML 1.1)
        return pyyaml.safe_load(self.file.read_text())["sw_port_profiles"]

    def assert_ok(self, result):
        self.assertIs(result.get("success"), True, result)


class TrunkRangeTest(PortProfileTestBase):
    PROFILES = RANGE_PROFILES
    RANGE_LINE = "    trunk_allowed_vlan_range: 100-103,600-605   # tenants\n"

    def test_the_entries_sent_back_unchanged_write_nothing(self):
        self.assert_ok(self.update("TRUNK_TENANTS", description="tenant trunks",
                                   trunk_allowed_vlans=["100-103", "600-605"]))
        self.assertEqual(self.file.read_text(), resaved(RANGE_PROFILES))
        self.assertIn(self.RANGE_LINE, self.file.read_text())

    def test_order_spelling_and_repeats_do_not_matter(self):
        # the dialog sends VLANs of the dropdown first, digits as numbers, each entry once
        self.assert_ok(self.update("TRUNK_TENANTS", trunk_allowed_vlans=["600-605", " 0100-103 ", "600-605"]))
        self.assertEqual(self.file.read_text(), resaved(RANGE_PROFILES))

    def test_another_field_can_change_next_to_an_unchanged_range(self):
        self.assert_ok(self.update("TRUNK_TENANTS", description="renamed", native_vlan=100,
                                   trunk_allowed_vlans=["100-103", "600-605"]))
        self.assertIn(self.RANGE_LINE, self.file.read_text())
        self.assertEqual(self.profiles()["TRUNK_TENANTS"], {
            "description": "renamed", "sw_port_mode": "trunk",
            "trunk_allowed_vlan_range": "100-103,600-605", "trunk_untagged": 100})

    def test_a_range_that_is_one_vlan_id_is_kept(self):
        # YAML reads "trunk_allowed_vlan_range: 100" as a number
        self.assert_ok(self.update("TRUNK_ONE_ID", trunk_allowed_vlans=[100]))
        self.assertEqual(self.file.read_text(), resaved(RANGE_PROFILES))

    def test_an_unchanged_range_leaves_the_list_it_shadows_alone(self):
        self.assert_ok(self.update("TRUNK_SHADOWED_LIST", trunk_allowed_vlans=["60-250"]))
        self.assertEqual(self.file.read_text(), resaved(RANGE_PROFILES))

    def test_a_changed_selection_replaces_the_range_by_the_list(self):
        for sent, stored in (
                (["100-103"], ["100-103"]),
                (["100-103", "600-605", 2000], ["100-103", "600-605", 2000]),
                ([100, 101, 102, 103], [100, 101, 102, 103])):
            with self.subTest(sent=sent):
                self.file.write_text(RANGE_PROFILES)
                self.assert_ok(self.update("TRUNK_TENANTS", trunk_allowed_vlans=sent))
                self.assertEqual(self.profiles()["TRUNK_TENANTS"], {
                    "description": "tenant trunks", "sw_port_mode": "trunk", "trunk_allowed_vlan_list": stored})

    def test_allow_all_and_an_empty_selection_remove_the_range(self):
        self.assert_ok(self.update("TRUNK_TENANTS", trunk_allowed_vlan_all=True))
        self.assertEqual(self.profiles()["TRUNK_TENANTS"], {
            "description": "tenant trunks", "sw_port_mode": "trunk", "trunk_allowed_vlan_all": True})
        self.file.write_text(RANGE_PROFILES)
        self.assert_ok(self.update("TRUNK_TENANTS", trunk_allowed_vlans=[]))
        self.assertEqual(self.profiles()["TRUNK_TENANTS"], {"description": "tenant trunks", "sw_port_mode": "trunk"})

    def test_an_invalid_entry_next_to_the_range_is_still_refused(self):
        before = self.file.read_bytes()
        result = self.update("TRUNK_TENANTS", trunk_allowed_vlans=["100-103", "600-605", "abc"])
        self.assertEqual(result, {
            "success": False,
            "error": "Invalid allowed VLAN 'abc' (must be 1-4094 or a range like 100-199)"})
        self.assertEqual(self.file.read_bytes(), before)


class AllowAllTest(PortProfileTestBase):
    PROFILES = ALL_PROFILES

    def test_allow_all_written_as_yes_stays_as_it_is_written(self):
        self.assert_ok(self.update("TRUNK_ALL_YES", native_vlan=1, trunk_allowed_vlan_all=True))
        self.assertEqual(self.file.read_text(), resaved(ALL_PROFILES))
        self.assertIn("    trunk_allowed_vlan_all: yes   # every VLAN\n", self.file.read_text())

    def test_allow_all_that_stays_on_keeps_the_keys_it_shadows(self):
        self.assert_ok(self.update("TRUNK_ALL_SHADOWS", trunk_allowed_vlan_all=True))
        self.assertEqual(self.file.read_text(), resaved(ALL_PROFILES))

    def test_allow_all_that_reads_as_off_stays_next_to_an_unchanged_list(self):
        self.assert_ok(self.update("TRUNK_ALL_OFF", trunk_allowed_vlans=[100, 200]))
        self.assertEqual(self.file.read_text(), resaved(ALL_PROFILES))

    def test_ticking_allow_all_replaces_the_list(self):
        self.assert_ok(self.update("TRUNK_ALL_OFF", trunk_allowed_vlan_all=True))
        self.assertEqual(self.profiles()["TRUNK_ALL_OFF"], {"sw_port_mode": "trunk", "trunk_allowed_vlan_all": True})

    def test_unticking_allow_all_removes_it(self):
        self.assert_ok(self.update("TRUNK_ALL_YES", native_vlan=1, trunk_allowed_vlans=[100, "300-399"]))
        self.assertEqual(self.profiles()["TRUNK_ALL_YES"], {
            "sw_port_mode": "trunk", "trunk_untagged": 1, "trunk_allowed_vlan_list": [100, "300-399"]})

    def test_unticking_allow_all_brings_back_the_range_when_its_entries_are_sent(self):
        self.assert_ok(self.update("TRUNK_ALL_SHADOWS", trunk_allowed_vlans=["100-103"]))
        self.assertEqual(self.profiles()["TRUNK_ALL_SHADOWS"], {
            "sw_port_mode": "trunk", "trunk_allowed_vlan_range": "100-103", "trunk_allowed_vlan_list": [100, 200]})


class QuotedFlagTest(PortProfileTestBase):
    """Ansible reads a plain yes / no / on / off as a boolean and a quoted
    one as text, which the role takes for on like any text."""

    PROFILES = QUOTED_PROFILES

    def test_the_flags_are_handed_out_as_the_role_reads_them(self):
        result = run_action(GET_PORT_PROFILES_BODY, None, self.ansible_dir)
        self.assert_ok(result)
        served = result["port_profiles"]
        self.assertEqual({key: served["FLAGS"][key] for key in FLAG_KEYS if key in served["FLAGS"]}, {
            "stp_bpduguard": True, "stp_portadminedge": False, "stp_portautoedge": "off",
            "stp_portautoedgedisable": True, "stp_portbpdufilter": False})
        self.assertEqual((served["TRUNK_QUOTED_NO"]["trunk_allowed_vlan_all"],
                          served["TRUNK_PLAIN_OFF"]["trunk_allowed_vlan_all"]), ("no", False))
        # on or off, key by key, as for Ansible
        for name, profile in self.profiles().items():
            for key in FLAG_KEYS:
                with self.subTest(profile=name, key=key):
                    self.assertEqual(bool(served[name].get(key)), bool(profile.get(key)))

    def test_a_quoted_no_that_stays_on_writes_nothing(self):
        # the dialog opens such a profile with Allow All ticked
        self.assertEqual(self.profiles()["TRUNK_QUOTED_NO"]["trunk_allowed_vlan_all"], "no")
        self.assert_ok(self.update("TRUNK_QUOTED_NO", trunk_allowed_vlan_all=True))
        self.assertEqual(self.file.read_text(), resaved(QUOTED_PROFILES))

    def test_a_list_that_is_saved_replaces_a_quoted_no(self):
        # left in place it would shadow the list: the trunk would keep every VLAN
        self.assert_ok(self.update("TRUNK_QUOTED_NO", trunk_allowed_vlans=[102, 601]))
        self.assertEqual(self.profiles()["TRUNK_QUOTED_NO"],
                         {"sw_port_mode": "trunk", "trunk_allowed_vlan_list": [102, 601]})

    def test_a_plain_off_stays_next_to_an_unchanged_list(self):
        self.assert_ok(self.update("TRUNK_PLAIN_OFF", trunk_allowed_vlans=[102]))
        self.assertEqual(self.file.read_text(), resaved(QUOTED_PROFILES))


class ValuelessKeyTest(PortProfileTestBase):
    """The dialog shows nothing for a key that holds no value, and the role
    reads it as not set. The field that stays empty does not remove it."""

    PROFILES = VALUELESS_PROFILES
    # what the dialog posts for each profile when it is saved untouched
    UNTOUCHED = {
        "TRUNK_EMPTY_RANGE": {"description": "", "sw_port_mode": "trunk", "trunk_allowed_vlans": [100, 101]},
        "TRUNK_EMPTY_KEYS": {"description": "", "sw_port_mode": "trunk", "trunk_allowed_vlan_all": True},
        "ACCESS_EMPTY_KEYS": {"description": "", "sw_port_mode": "access", "access_vlan": 10},
    }

    def test_an_untouched_save_leaves_them_as_they_are_written(self):
        for name, post in self.UNTOUCHED.items():
            with self.subTest(profile=name):
                self.file.write_text(VALUELESS_PROFILES)
                self.assert_ok(self.update(name, **post))
                self.assertEqual(self.file.read_text(), resaved(VALUELESS_PROFILES))

    def test_another_field_can_change_next_to_them(self):
        self.assert_ok(self.update("TRUNK_EMPTY_RANGE", description="uplinks", sw_port_mode="trunk",
                                   trunk_allowed_vlans=[100, 101, 102]))
        self.assertEqual(self.profiles()["TRUNK_EMPTY_RANGE"], {
            "sw_port_mode": "trunk", "trunk_allowed_vlan_range": None, "trunk_allowed_vlan_list": [100, 101, 102],
            "description": "uplinks"})

    def test_a_field_that_is_emptied_still_removes_its_key(self):
        self.file.write_text(ALL_PROFILES)
        self.assert_ok(self.update("TRUNK_ALL_YES", description="", trunk_allowed_vlan_all=True))
        self.assertEqual(self.profiles()["TRUNK_ALL_YES"], {"sw_port_mode": "trunk", "trunk_allowed_vlan_all": True})


class RenameTest(PortProfileTestBase):
    PROFILES = COMMENTED_PROFILES

    def rename(self, old, new, **fields):
        post = {"original_name": old, "profile_name": new}
        post.update(fields)
        return run_action(UPDATE_PORT_PROFILE_BODY, post, self.ansible_dir)

    RACK1 = {"sw_port_mode": "access", "access_vlan": 10}
    UPLINK = {"sw_port_mode": "trunk", "trunk_allowed_vlan_all": True}

    def test_a_renamed_profile_keeps_its_place_and_its_comments(self):
        self.assert_ok(self.rename("ACCESS_RACK1", "ACCESS_ROW1", **self.RACK1))
        self.assertEqual(list(self.profiles()), ["TRUNK_UP", "ACCESS_ROW1", "ACCESS_RACK2"])
        found = anchors(self.file.read_text())
        self.assertEqual(found["# NOTE-RACK1 first line"], "ACCESS_ROW1:")
        self.assertEqual(found["# NOTE-RACK1 second line"], "ACCESS_ROW1:")
        self.assertEqual(found["# NOTE-RACK2"], "ACCESS_RACK2:")
        self.assertEqual(self.file.read_text(),
                         resaved(COMMENTED_PROFILES).replace("ACCESS_RACK1:", "ACCESS_ROW1:"))

    def test_the_first_and_the_last_profile_keep_their_place(self):
        self.assert_ok(self.rename("TRUNK_UP", "TRUNK_SPINE", **self.UPLINK))
        self.assert_ok(self.rename("ACCESS_RACK2", "ACCESS_ROW2", sw_port_mode="access", access_vlan=20))
        self.assertEqual(list(self.profiles()), ["TRUNK_SPINE", "ACCESS_RACK1", "ACCESS_ROW2"])
        found = anchors(self.file.read_text())
        # the comment that ends the key line stays on that line (ruamel writes
        # it at its column, or one space behind a key that reaches it)
        self.assertRegex(found["# NOTE-UPLINK"], r"^TRUNK_SPINE: +# to the spines$")
        self.assertEqual(found["# NOTE-RACK2"], "ACCESS_ROW2:")

    def test_renaming_back_gives_the_file_an_unchanged_save_gives(self):
        self.assert_ok(self.rename("ACCESS_RACK1", "ACCESS_ROW1", **self.RACK1))
        self.assert_ok(self.rename("ACCESS_ROW1", "ACCESS_RACK1", **self.RACK1))
        self.assertEqual(self.file.read_text(), resaved(COMMENTED_PROFILES))

    def test_the_ports_follow_the_new_name(self):
        leaf = self.host_vars / "leaf1.yaml"
        leaf.write_text("interfaces:\n  swp1:\n    sw_port_profile: ACCESS_RACK1\n")
        result = self.rename("ACCESS_RACK1", "ACCESS_ROW1", **self.RACK1)
        self.assert_ok(result)
        self.assertEqual(result["updated_hosts"], ["leaf1"])
        self.assertEqual(pyyaml.safe_load(leaf.read_text()),
                         {"interfaces": {"swp1": {"sw_port_profile": "ACCESS_ROW1"}}})

    def test_a_name_that_is_taken_is_still_refused(self):
        before = self.file.read_bytes()
        self.assertEqual(self.rename("ACCESS_RACK1", "ACCESS_RACK2", **self.RACK1),
                         {"success": False, "error": "Profile ACCESS_RACK2 already exists"})
        self.assertEqual(self.file.read_bytes(), before)


class DeletePortProfileTest(PortProfileTestBase):
    PROFILES = COMMENTED_PROFILES

    def delete(self, name):
        return run_action(DELETE_PORT_PROFILE_BODY, {"profile_name": name}, self.ansible_dir)

    def test_the_only_profile_under_a_comment_leaves_a_file_that_parses(self):
        # ruamel writes the emptied mapping as {} at column 0 behind a comment
        # or a blank line that stands under its key
        profile = "  ONLY_ONE:\n    sw_port_mode: access\n    access_vlan: 9\n"
        shapes = {
            "comment line above the profile": "sw_port_profiles:\n  # NOTE-ONLY\n" + profile,
            "comment behind the key": "sw_port_profiles:   # NOTE-ONLY\n" + profile,
            "blank line above the profile": "sw_port_profiles:\n\n" + profile,
        }
        for shape, text in shapes.items():
            for tail in ("", "last: 1\n"):
                with self.subTest(shape=shape, tail=tail):
                    self.file.write_text(text + tail)
                    self.assertEqual(self.delete("ONLY_ONE"), {"success": True, "deleted": "ONLY_ONE"})
                    self.assertEqual(pyyaml.safe_load(self.file.read_text()),
                                     dict({"sw_port_profiles": {}}, **({"last": 1} if tail else {})))
                    if "NOTE-ONLY" in text:
                        self.assertIn("# NOTE-ONLY", self.file.read_text())

    def test_deleting_every_profile_one_by_one_keeps_the_file_readable(self):
        for name in ("TRUNK_UP", "ACCESS_RACK2", "ACCESS_RACK1"):
            self.assertEqual(self.delete(name), {"success": True, "deleted": name})
            self.assertNotIn(name, pyyaml.safe_load(self.file.read_text())["sw_port_profiles"])
        self.assertEqual(pyyaml.safe_load(self.file.read_text()), {"sw_port_profiles": {}})

    def test_the_comment_of_the_next_profile_stays(self):
        self.assertEqual(self.delete("ACCESS_RACK1"), {"success": True, "deleted": "ACCESS_RACK1"})
        self.assertEqual(list(self.profiles()), ["TRUNK_UP", "ACCESS_RACK2"])
        self.assertEqual(anchors(self.file.read_text())["# NOTE-RACK2"], "ACCESS_RACK2:")

    def test_the_comment_of_the_profile_after_the_first_one_stays(self):
        # the first profile has no profile in front that could take the lines over
        self.assertEqual(self.delete("TRUNK_UP"), {"success": True, "deleted": "TRUNK_UP"})
        self.assertEqual(list(self.profiles()), ["ACCESS_RACK1", "ACCESS_RACK2"])
        found = anchors(self.file.read_text())
        self.assertEqual(found["# NOTE-RACK1 first line"], "ACCESS_RACK1:")
        self.assertEqual(found["# NOTE-RACK1 second line"], "ACCESS_RACK1:")
        self.assertEqual(found["# NOTE-RACK2"], "ACCESS_RACK2:")
        # nothing but the three lines of the profile is gone
        kept = [line for line in resaved(COMMENTED_PROFILES).splitlines(True)
                if "TRUNK_UP" not in line and "trunk" not in line]
        self.assertEqual(self.file.read_text(), "".join(kept))

    def test_a_first_profile_without_a_comment_above_it_leaves_the_next_comment_too(self):
        self.file.write_text(COMMENTED_PROFILES.replace("  # NOTE-UPLINK\n", ""))
        self.assertEqual(self.delete("TRUNK_UP"), {"success": True, "deleted": "TRUNK_UP"})
        self.assertEqual(anchors(self.file.read_text())["# NOTE-RACK1 first line"], "ACCESS_RACK1:")
        self.assertEqual(list(self.profiles()), ["ACCESS_RACK1", "ACCESS_RACK2"])

    def test_a_profile_in_use_is_still_refused(self):
        (self.host_vars / "leaf1.yaml").write_text("bonds:\n  bond1:\n    sw_port_profile: ACCESS_RACK1\n")
        before = self.file.read_bytes()
        result = self.delete("ACCESS_RACK1")
        self.assertEqual(result, {"success": False,
                                  "error": "Port profile ACCESS_RACK1 is still in use by 1 port(s)",
                                  "in_use": [{"device": "leaf1", "port": "bond1"}]})
        self.assertEqual(self.file.read_bytes(), before)

    def test_an_unknown_profile_is_still_refused(self):
        before = self.file.read_bytes()
        self.assertEqual(self.delete("NOPE"), {"success": False, "error": "Profile NOPE not found"})
        self.assertEqual(self.file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
