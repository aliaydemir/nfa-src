#!/usr/bin/env python3
"""Inventory scans that write nothing back do not use the round-trip loader.

get-vrfs, the VLAN uniqueness checks of create-vlan / bulk-create-vlans /
update-vlan and the reference scan of delete-vrf-global read every host_vars
file. The ruamel round-trip load is many times slower than the PyYAML load,
so with one per host the request time grows with the fabric. These scans read
with PyYAML (as Ansible does, taking !vault and !unsafe) and keep ruamel for
the files they write and as the fallback for a file PyYAML rejects.

So do the list behind "Assign VRF", the assignment itself, the check before
a VLAN profile is deleted, and the renames of a VLAN, port or BGP profile:
with 500 switches each of them took 20 to 60 seconds, and the web server
answered "504 Gateway Time-out" to a change that was made all the same.

The tests count round-trip loads instead of measuring time.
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

from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "html" / "fabric-api.sh"
SCRIPT_TEXT = SCRIPT_PATH.read_text(encoding="utf-8")
HOSTS = 40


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


GET_VRFS_BODY = _heredoc_body("get_vrfs() {", opener="python3 << 'PYTHON'\n")
CREATE_VLAN_BODY = _heredoc_body("create_vlan() {")
BULK_CREATE_VLANS_BODY = _heredoc_body("bulk_create_vlans() {")
UPDATE_VLAN_BODY = _heredoc_body("update_vlan() {")
DELETE_VRF_GLOBAL_BODY = _heredoc_body("delete_vrf_global() {")
UNASSIGN_VRF_BODY = _heredoc_body("unassign_vrf() {")
GET_AVAILABLE_VRFS_BODY = _heredoc_body("get_available_vrfs() {", opener="python3 << 'PYTHON'\n")
ASSIGN_VRFS_BODY = _heredoc_body("assign_vrfs() {")
ASSIGN_VLANS_BODY = _heredoc_body("assign_vlans() {")
DELETE_VLAN_BODY = _heredoc_body("delete_vlan() {")
UPDATE_PORT_PROFILE_BODY = _heredoc_body("update_port_profile() {")
UPDATE_BGP_PROFILE_BODY = _heredoc_body("update_bgp_profile() {")


def run_action(body, post_data, ansible_dir):
    """Exec a heredoc body; return (its JSON, number of round-trip loads)."""
    saved = {k: os.environ.get(k) for k in ("POST_DATA", "ANSIBLE_DIR", "NFA_DIR")}
    os.environ["POST_DATA"] = json.dumps(post_data)
    os.environ["ANSIBLE_DIR"] = str(ansible_dir)
    os.environ["NFA_DIR"] = str(ROOT / "nfa")
    stdout = io.StringIO()
    hook = sys.excepthook
    real_load = YAML.load
    loads = []

    def counting_load(self, stream):
        loads.append(getattr(stream, "name", None))
        return real_load(self, stream)

    YAML.load = counting_load
    try:
        with contextlib.redirect_stdout(stdout):
            try:
                exec(compile(body, str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
            except SystemExit:
                pass
    finally:
        YAML.load = real_load
        sys.excepthook = hook
        for key, val in saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
    return json.loads(stdout.getvalue().strip().splitlines()[-1]), len(loads)


class ScanLoaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.inventory = self.ansible_dir / "inventory"
        self.host_vars = self.inventory / "host_vars"
        self.host_vars.mkdir(parents=True)
        group_all = self.inventory / "group_vars" / "all"
        group_all.mkdir(parents=True)
        (group_all / "vlan_profiles.yaml").write_text(
            "vlan_profiles:\n  VLAN_A:\n    vlans:\n      100:\n        description: a\n        l2vni: 100100\n")
        (group_all / "sw_port_profiles.yaml").write_text("sw_port_profiles: {}\n")
        (group_all / "bgp_profiles.yaml").write_text("bgp_profiles: {}\n")
        for n in range(HOSTS):
            text = ("vrfs:\n  default: {}\n  blue:\n    l3vni: 4001\n"
                    "interfaces:\n  swp1:\n    description: x\n")
            if n < 2:
                text = text.replace("interfaces:", "  gone:\n    l3vni: 4002\ninterfaces:")
                text += ("vlan_unique:\n  g1:\n    vlans:\n      2000:\n        l2vni: 123456\n"
                         "        vrf: blue\n        ip: 10.9.%d.1/24\n" % n)
            (self.host_vars / ("sw%02d.yaml" % n)).write_text(text)

    def files(self):
        return {str(p.relative_to(self.inventory)): p.read_bytes()
                for p in sorted(self.inventory.rglob("*")) if p.is_file()}

    def test_get_vrfs(self):
        result, loads = run_action(GET_VRFS_BODY, {}, self.ansible_dir)
        self.assertEqual(result, {"success": True, "vrfs": ["blue", "default", "gone"], "undefined_vrfs": []})
        self.assertLessEqual(loads, 2)

    def test_create_vlan(self):
        result, loads = run_action(CREATE_VLAN_BODY, {
            "profile_name": "P1", "vlan_id": 300, "l2vni": 100300, "svi_enabled": False}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        # The two profile files it writes are loaded once more each, to tell
        # whether the save changed them; the hosts are not
        self.assertLessEqual(loads, 5)
        self.assertLess(loads, HOSTS)

    def test_create_vlan_still_finds_an_l2vni_a_host_uses(self):
        before = self.files()
        result, loads = run_action(CREATE_VLAN_BODY, {
            "profile_name": "P2", "vlan_id": 301, "l2vni": 123456}, self.ansible_dir)
        self.assertEqual(result, {
            "success": False,
            "error": "L2VNI 123456 is already used by VLAN 2000 (sw00 vlan_unique.g1). Pick another L2VNI."})
        self.assertEqual(self.files(), before)
        self.assertLessEqual(loads, 3)

    def test_bulk_create_vlans(self):
        result, loads = run_action(BULK_CREATE_VLANS_BODY, {
            "profile_name": "P3", "start_id": 310, "end_id": 312, "l2vni_offset": 100000}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        self.assertLessEqual(loads, 3)

    def test_update_vlan(self):
        result, loads = run_action(UPDATE_VLAN_BODY, {
            "original_name": "VLAN_A", "profile_name": "VLAN_A", "vlan_id": 100, "description": "a",
            "l2vni": 199100, "svi_enabled": False}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        self.assertLessEqual(loads, 3)

    def test_delete_vrf_global_reads_only_the_hosts_with_the_vrf_with_the_round_trip_loader(self):
        result, loads = run_action(DELETE_VRF_GLOBAL_BODY, {"vrf_name": "gone"}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        self.assertEqual(set(result["devices_updated"]), {"sw00", "sw01"})
        # the two host files, one load more for each when it is written, and
        # the group_vars files
        self.assertLessEqual(loads, 10)

    def test_get_available_vrfs(self):
        result, loads = run_action(GET_AVAILABLE_VRFS_BODY, {}, self.ansible_dir)
        self.assertEqual({vrf["name"]: vrf["device_count"] for vrf in result["vrfs"]},
                         {"default": HOSTS, "blue": HOSTS, "gone": 2})
        self.assertEqual(loads, 0)
        path = self.host_vars / "sw03.yaml"
        path.write_text(path.read_text().replace("interfaces:", "  NO:\n    l3vni: 4004\ninterfaces:"))
        result, loads = run_action(GET_AVAILABLE_VRFS_BODY, {}, self.ansible_dir)
        self.assertIn("NO", [vrf["name"] for vrf in result["vrfs"]])
        self.assertEqual(loads, 1)

    def test_assign_vrfs_copies_the_stanza_as_its_file_has_it(self):
        for name in ("sw00.yaml", "sw01.yaml"):
            path = self.host_vars / name
            path.write_text(path.read_text().replace("    l3vni: 4002\n", "    l3vni: 4002   # storage\n    note: 'on'\n"))
        result, loads = run_action(ASSIGN_VRFS_BODY, {"device": "sw09", "vrfs": ["gone"]}, self.ansible_dir)
        self.assertEqual(result, {"success": True, "added": ["gone"]})
        self.assertIn("  gone:\n    l3vni: 4002   # storage\n    note: 'on'\n", (self.host_vars / "sw09.yaml").read_text())
        self.assertLessEqual(loads, 8)

    def test_assign_vrfs_copies_from_a_file_with_a_repeated_key(self):
        # Ansible reads such a file, the round-trip loader refuses it
        for name in ("sw00.yaml", "sw01.yaml"):
            path = self.host_vars / name
            path.write_text("ssh_vrf: mgmt\nssh_vrf: mgmt\n" + path.read_text())
        result, _ = run_action(ASSIGN_VRFS_BODY, {"device": "sw09", "vrfs": ["gone"]}, self.ansible_dir)
        self.assertEqual(result, {"success": True, "added": ["gone"]})
        self.assertIn("  gone:\n    l3vni: 4002\n", (self.host_vars / "sw09.yaml").read_text())

    def test_assign_vrfs_never_writes_a_vault_value_without_its_tag(self):
        path = self.host_vars / "sw00.yaml"
        path.write_text("ssh_vrf: mgmt\nssh_vrf: mgmt\n" + path.read_text().replace(
            "    l3vni: 4002\n", "    l3vni: 4002\n    password: !vault |\n      $ANSIBLE_VAULT;1.1;AES256\n      3030\n"))
        before = self.files()
        result, _ = run_action(ASSIGN_VRFS_BODY, {"device": "sw09", "vrfs": ["gone"], "sources": {"gone": "sw00"}},
                               self.ansible_dir)
        self.assertIs(result["success"], False)
        self.assertIn("sw00.yaml repeats a key", result["error"])
        self.assertEqual(self.files(), before)

    def test_assign_vrfs_beside_a_device_without_vrfs(self):
        (self.host_vars / "sw03.yaml").write_text("vrfs:\ninterfaces: {}\n")
        result, _ = run_action(ASSIGN_VRFS_BODY, {"device": "sw09", "vrfs": ["deleted"]}, self.ansible_dir)
        self.assertIn("is not defined on any device", result["error"])
        self.assertNotIn("parse_errors", result)

    def test_unassign_vrf_counts_the_other_devices(self):
        result, loads = run_action(UNASSIGN_VRF_BODY, {"device": "sw00", "vrf": "gone"}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        self.assertEqual(result["remaining_devices"], 1)
        self.assertLessEqual(loads, 8)

    def with_profiles(self):
        """Two of the hosts use the VLAN, the port and the BGP profile."""
        group_all = self.inventory / "group_vars" / "all"
        (group_all / "sw_port_profiles.yaml").write_text(
            "sw_port_profiles:\n  SERVER:\n    sw_port_mode: access\n    access_vlan: 1\n")
        (group_all / "bgp_profiles.yaml").write_text("bgp_profiles:\n  BLUE:\n    peer_groups: {}\n")
        for name in ("sw00.yaml", "sw01.yaml"):
            path = self.host_vars / name
            path.write_text("vlan_templates:\n  - VLAN_A   # storage\n" + path.read_text().replace(
                "    l3vni: 4001\n", "    l3vni: 4001\n    bgp:\n      bgp_profile: BLUE\n").replace(
                "    description: x\n", "    description: x\n    sw_port_profile: SERVER\n"))

    def test_assign_vlans(self):
        self.with_profiles()
        result, loads = run_action(ASSIGN_VLANS_BODY, {"device": "sw02", "vlans": ["VLAN_A"]}, self.ansible_dir)
        self.assertEqual(result["added_vlans"], ["VLAN_A"])
        self.assertLessEqual(loads, 2)

    def test_assign_vlans_with_what_pyyaml_reads_in_another_way(self):
        # A VRF named NO is a boolean for PyYAML, a profile without content is
        # none: both were assigned with the round-trip loader, and still are
        self.with_profiles()
        profiles = self.inventory / "group_vars" / "all" / "vlan_profiles.yaml"
        profiles.write_text(profiles.read_text() + "  NORWAY:\n    vlans:\n      200:\n        l2vni: 100200\n"
                            "        vrf: NO\n        ip: 10.9.9.1/24\n  EMPTY:\n")
        path = self.host_vars / "sw02.yaml"
        path.write_text(path.read_text().replace("interfaces:", "  NO:\n    l3vni: 4007\ninterfaces:"))
        result, _ = run_action(ASSIGN_VLANS_BODY, {"device": "sw02", "vlans": ["NORWAY", "EMPTY"]}, self.ansible_dir)
        self.assertEqual(result.get("added_vlans"), ["NORWAY", "EMPTY"], result)

    def test_delete_vlan_loads_only_the_hosts_with_the_profile(self):
        self.with_profiles()
        # as Create VLAN writes it: who uses it was a second round of all hosts
        (self.inventory / "group_vars" / "all" / "sw_port_profiles.yaml").write_text(
            "sw_port_profiles:\n  ACCESS_VLAN_100:\n    description: a\n    sw_port_mode: access\n    access_vlan: 100\n")
        result, loads = run_action(DELETE_VLAN_BODY, {"profile_name": "VLAN_A"}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        self.assertIs(result["port_profile_deleted"], True)
        self.assertEqual(set(result["updated_hosts"]), {"sw00", "sw01"})
        self.assertLessEqual(loads, 12)

    def test_renames_load_only_the_hosts_with_the_profile(self):
        for body, request, text in (
                (UPDATE_VLAN_BODY, {"original_name": "VLAN_A", "profile_name": "VLAN_B", "vlan_id": 100,
                                    "description": "a", "l2vni": 100100, "svi_enabled": False}, "  - VLAN_B"),
                (UPDATE_PORT_PROFILE_BODY, {"original_name": "SERVER", "profile_name": "RACK", "sw_port_mode": "access",
                                            "access_vlan": 1}, "sw_port_profile: RACK\n"),
                (UPDATE_BGP_PROFILE_BODY, {"original_name": "BLUE", "profile_name": "AZURE", "peer_groups": {}},
                 "bgp_profile: AZURE\n")):
            with self.subTest(profile=request["profile_name"]):
                self.setUp()
                self.with_profiles()
                result, loads = run_action(body, request, self.ansible_dir)
                self.assertIs(result["success"], True, result)
                self.assertEqual(set(result["updated_hosts"]), {"sw00", "sw01"})
                self.assertIn(text, (self.host_vars / "sw01.yaml").read_text())
                self.assertLessEqual(loads, 12)

    def test_file_with_ansible_tags_is_read(self):
        path = self.host_vars / "sw05.yaml"
        path.write_text(path.read_text().replace(
            "interfaces:", "  red:\n    l3vni: 4003\nsecret: !vault |\n  abc\nplain: !unsafe \"{{ x }}\"\ninterfaces:"))
        result, loads = run_action(GET_VRFS_BODY, {}, self.ansible_dir)
        self.assertEqual(result["vrfs"], ["blue", "default", "gone", "red"])
        self.assertEqual(result["undefined_vrfs"], [])
        self.assertLessEqual(loads, 2)

    def test_file_only_the_round_trip_loader_reads_is_still_scanned(self):
        # PyYAML has no constructor for a tag of the yaml.org namespace it
        # does not know; ruamel keeps the value as it is
        path = self.host_vars / "sw06.yaml"
        path.write_text("odd: !!custom value\n" + path.read_text().replace(
            "interfaces:\n  swp1:\n", "  red:\n    l3vni: 4003\ninterfaces:\n  swp1:\n    vrf: red\n"))
        result, _ = run_action(GET_VRFS_BODY, {}, self.ansible_dir)
        self.assertIn("red", result["vrfs"])
        result, _ = run_action(UNASSIGN_VRF_BODY, {"device": "sw06", "vrf": "red"}, self.ansible_dir)
        self.assertIs(result["success"], False)
        self.assertEqual(result["in_use"], [{"device": "sw06", "ref": "interface swp1"}])
        path.write_text(path.read_text().replace("interfaces:", "vlan_unique:\n  g9:\n    vlans:\n      2900:\n"
                                                 "        l2vni: 777777\ninterfaces:"))
        result, _ = run_action(CREATE_VLAN_BODY, {
            "profile_name": "P9", "vlan_id": 309, "l2vni": 777777}, self.ansible_dir)
        self.assertEqual(result["error"],
                         "L2VNI 777777 is already used by VLAN 2900 (sw06 vlan_unique.g9). Pick another L2VNI.")

    def test_file_with_a_repeated_key_is_scanned_as_ansible_reads_it(self):
        # The round-trip loader rejects a repeated key, which hid the file
        # from the scan; Ansible reads it, the last value wins
        path = self.host_vars / "sw00.yaml"
        path.write_text(path.read_text().replace("    description: x\n", "    description: x\n    vrf: gone\n")
                        + "ssh_vrf: mgmt\nssh_vrf: mgmt\n")
        before = self.files()
        result, _ = run_action(DELETE_VRF_GLOBAL_BODY, {"vrf_name": "gone"}, self.ansible_dir)
        self.assertIs(result["success"], False)
        self.assertEqual(result["in_use"], [{"device": "sw00", "ref": "interface swp1"}])
        self.assertEqual(self.files(), before)

    def test_reference_still_blocks_the_global_delete(self):
        path = self.host_vars / "sw00.yaml"
        path.write_text(path.read_text().replace("    description: x\n", "    description: x\n    vrf: gone\n"))
        before = self.files()
        result, _ = run_action(DELETE_VRF_GLOBAL_BODY, {"vrf_name": "gone"}, self.ansible_dir)
        self.assertIs(result["success"], False)
        self.assertEqual(result["in_use"], [{"device": "sw00", "ref": "interface swp1"}])
        self.assertEqual(self.files(), before)


    def test_a_name_that_stands_in_the_file_in_another_way_is_renamed(self):
        # PyYAML writes "\\xDC" for a letter, and doubles an apostrophe
        for name, written in (("MÜŞTERİ", '"M\\xDC\\u015ETER\\u0130"'), ("it's", "'it''s'"), ("Hall 2", "Hall\n      2")):
            with self.subTest(name=name):
                self.setUp()
                self.with_profiles()
                (self.inventory / "group_vars" / "all" / "sw_port_profiles.yaml").write_text(
                    "sw_port_profiles:\n  %s:\n    sw_port_mode: access\n    access_vlan: 1\n" % json.dumps(name))
                for host in ("sw00.yaml", "sw01.yaml"):
                    path = self.host_vars / host
                    path.write_text(path.read_text().replace("sw_port_profile: SERVER", "sw_port_profile: " + written))
                result, _ = run_action(UPDATE_PORT_PROFILE_BODY, {
                    "original_name": name, "profile_name": "RACK", "sw_port_mode": "access", "access_vlan": 1}, self.ansible_dir)
                self.assertIs(result["success"], True, result)
                self.assertEqual(set(result["updated_hosts"]), {"sw00", "sw01"})
                self.assertRegex((self.host_vars / "sw01.yaml").read_text(), "sw_port_profile: [\"']?RACK[\"']?\n")


class SharedSourceTest(unittest.TestCase):
    """The shared definitions are single-quoted bash strings expanded into
    unquoted heredocs: a quote ends them early, and bash rewrites $, backtick
    and backslash sequences."""

    def test_vlan_check_string_is_safe_to_expand(self):
        text = _bash_single_quoted_var("NFA_VLAN_CHECK_DEF")
        self.assertIn("def _vc_load_ro(", text)
        for char in ("$", "`", "\\"):
            self.assertNotIn(char, text)
        compile(text, "NFA_VLAN_CHECK_DEF", "exec")
        self.assertTrue(SCRIPT_TEXT[SCRIPT_TEXT.index("NFA_VLAN_CHECK_DEF='") + len("NFA_VLAN_CHECK_DEF='") + len(text):]
                        .startswith("'\n"))


if __name__ == "__main__":
    unittest.main()
