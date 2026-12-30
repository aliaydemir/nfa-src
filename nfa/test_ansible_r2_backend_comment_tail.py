#!/usr/bin/env python3
"""A VRF, peer or VLAN profile a writer adds stays in front of the comment
block that introduces the next section of the file, and taking it out again
leaves that block where it was.

ruamel stores the comment lines that follow a block on the last entry of that
block, so an entry appended to the block lands behind them and the comment
then describes the wrong object. create-vrf-bulk, assign-vrfs,
add-external-peer, assign-vlans, update-vlan and update-external-peer add
their entry or key through _yaml_set, which moves those lines back behind the
block. The entry then carries the lines, and a plain del of it would delete
them: unassign-vrf, delete-vrf-global, unassign-vlan, the delete-vlan cascade
and delete-external-peer remove it through _yaml_keep / _yaml_del_in, so that
add -> remove gives the file a save without a change gives. Made-up names and
documentation address ranges.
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
    """Extract the python heredoc body of a case branch/function by marker."""
    start = SCRIPT_TEXT.index(opener, SCRIPT_TEXT.index(marker)) + len(opener)
    body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
    # Expand the shared defs exactly as the unquoted heredoc would
    body = re.sub(r"^\$(NFA_[A-Z_]+_DEF)$", lambda m: _bash_single_quoted_var(m.group(1)), body, flags=re.M)
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


CREATE_VRF_BULK_BODY = _heredoc_body("create_vrf_bulk() {")
ASSIGN_VRFS_BODY = _heredoc_body("assign_vrfs() {")
UNASSIGN_VRF_BODY = _heredoc_body("unassign_vrf() {")
DELETE_VRF_GLOBAL_BODY = _heredoc_body("delete_vrf_global() {")
ADD_EXTERNAL_PEER_BODY = _heredoc_body("\n    add-external-peer)\n")
DELETE_EXTERNAL_PEER_BODY = _heredoc_body("\n    delete-external-peer)\n")
UPDATE_EXTERNAL_PEER_BODY = _heredoc_body("\n    update-external-peer)\n")
ASSIGN_VLANS_BODY = _heredoc_body("assign_vlans() {")
UNASSIGN_VLAN_BODY = _heredoc_body("unassign_vlan() {")
DELETE_VLAN_BODY = _heredoc_body("delete_vlan() {")
UPDATE_VLAN_BODY = _heredoc_body("update_vlan() {")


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


HOST = """\
bgp_asn: 4200000001
vrfs:
  red:
    l3vni: 4001
    bgp:
      bgp_profile: OVERLAY
      peers:
        192.0.2.1:
          peer_group: External

  # NOTE-BLUE first line
  # NOTE-BLUE second line
  blue:
    l3vni: 4002
    bgp:
      bgp_profile: OVERLAY

# NOTE-TEMPLATES
vlan_templates:
  - VLAN_10

# NOTE-UNIQUE first line
# NOTE-UNIQUE second line
vlan_unique:
  local:
    vlans:
      30:
        description: local

# NOTE-INTERFACES
interfaces:
  swp1:
    description: wan
"""
VLAN_PROFILES = """\
vlan_profiles:
  VLAN_10:
    vlans:
      10:
        description: ten
        l2vni: 10010
        ip: 198.51.100.1/24
        vrf: red

  # NOTE-VLAN20 first line
  # NOTE-VLAN20 second line
  VLAN_20:
    vlans:
      20:
        description: twenty
        l2vni: 10020
"""
BGP_PROFILES = """\
bgp_profiles:
  OVERLAY:
    peer_groups:
      External:
        description: exit
        peer_type: external
        fabric_exit: true

  # NOTE-EDGE
  EDGE:
    peer_groups:
      External:
        fabric_exit: true
        peers:
          192.0.2.9:
            weight: 10

  # NOTE-OTHER
  OTHER:
    peer_groups: {}
"""


def anchors(text):
    """{comment line: the next line that is neither blank nor a comment}."""
    lines = text.split("\n")
    out = {}
    for i, line in enumerate(lines):
        if line.strip().startswith("#"):
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or lines[j].strip().startswith("#")):
                j += 1
            out[line.strip()] = lines[j].strip() if j < len(lines) else "<EOF>"
    return out


def resaved(text):
    """The file as ruamel alone writes it (other test modules compare with it)."""
    yaml = YAML()
    yaml.preserve_quotes = True
    out = io.StringIO()
    yaml.dump(yaml.load(text), out)
    return out.getvalue()


class CommentTailTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        inventory = self.ansible_dir / "inventory"
        (inventory / "host_vars").mkdir(parents=True)
        (inventory / "group_vars" / "all").mkdir(parents=True)
        (inventory / "inventory.ini").write_text("[switches]\nsw1\nsw2\n")
        self.host_file = inventory / "host_vars" / "sw1.yaml"
        self.host_file.write_text(HOST)
        self.vlan_file = inventory / "group_vars" / "all" / "vlan_profiles.yaml"
        self.vlan_file.write_text(VLAN_PROFILES)
        self.bgp_file = inventory / "group_vars" / "all" / "bgp_profiles.yaml"
        self.bgp_file.write_text(BGP_PROFILES)
        (inventory / "group_vars" / "all" / "sw_port_profiles.yaml").write_text("sw_port_profiles: {}\n")

    def host(self):
        return YAML(typ="safe").load(self.host_file.read_text())

    def run_ok(self, body, post):
        result = run_action(body, post, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        return result

    def assert_comments_stay(self, result, changed=None, host=HOST):
        """The request succeeded, wrote the file it changes, and every comment
        line of the three files is still in front of the line it was in
        front of."""
        self.assertIs(result.get("success"), True, result)
        before = {self.host_file: host, self.vlan_file: VLAN_PROFILES, self.bgp_file: BGP_PROFILES}
        changed = changed or self.host_file
        self.assertNotEqual(changed.read_text(), before[changed])
        for path, text in before.items():
            self.assertEqual(anchors(path.read_text()), anchors(text), path.name)


class CommentTailTest(CommentTailTestBase):

    def test_fixture_comments_introduce_the_next_section(self):
        self.assertEqual(anchors(HOST), {
            "# NOTE-BLUE first line": "blue:", "# NOTE-BLUE second line": "blue:",
            "# NOTE-TEMPLATES": "vlan_templates:",
            "# NOTE-UNIQUE first line": "vlan_unique:", "# NOTE-UNIQUE second line": "vlan_unique:",
            "# NOTE-INTERFACES": "interfaces:"})

    def test_create_vrf_bulk_writes_the_vrf_in_front_of_the_next_comment_block(self):
        self.assert_comments_stay(run_action(CREATE_VRF_BULK_BODY, {
            "devices": ["sw1"], "vrf_name": "green", "l3vni": 4003, "vxlan_int": None,
            "bgp_profile": "OVERLAY", "leaking_enabled": False, "leak_from_vrf": None}, self.ansible_dir))
        host = self.host()
        self.assertEqual(list(host["vrfs"]), ["red", "blue", "green"])
        self.assertEqual(host["vrfs"]["green"], {"l3vni": 4003, "lo": "{{ lo_ip }}", "bgp": {"bgp_profile": "OVERLAY"}})

    def test_create_vrf_bulk_on_a_host_without_vrfs_writes_the_mapping_whole(self):
        text = "bgp_asn: 4200000001\ninterfaces:\n  swp1:\n    description: wan\n\n# NOTE-END\n"
        self.host_file.write_text(text)
        result = run_action(CREATE_VRF_BULK_BODY, {
            "devices": ["sw1"], "vrf_name": "green", "l3vni": 4003, "vxlan_int": 4003,
            "bgp_profile": "OVERLAY", "leaking_enabled": False, "leak_from_vrf": None}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        host = self.host()
        self.assertEqual(host["vrfs"], {"green": {"l3vni": 4003, "lo": "{{ lo_ip }}", "vxlan_int": 4003,
                                                  "bgp": {"bgp_profile": "OVERLAY"}}})
        self.assertEqual(host["vxlan_int"], {"green": 4003})
        self.assertEqual(host["interfaces"], {"swp1": {"description": "wan"}})
        # the comment is not pushed between the vrfs key and the VRF
        lines = [line.strip() for line in self.host_file.read_text().splitlines() if line.strip()]
        self.assertEqual(lines[lines.index("vrfs:") + 1], "green:")
        self.assertIn("# NOTE-END", lines)

    def test_add_external_peer_writes_the_peer_in_front_of_the_next_comment_block(self):
        self.assert_comments_stay(run_action(ADD_EXTERNAL_PEER_BODY, {
            "device": "sw1", "vrf": "red", "interface": "swp1.100", "vlan_id": 100,
            "local_ip": "203.0.113.0/31", "remote_peer": "203.0.113.1", "weight": None,
            "policy_name": None, "policy_direction": None, "soft_reconfiguration": False}, self.ansible_dir))
        host = self.host()
        self.assertEqual(host["vrfs"]["red"]["bgp"]["peers"],
                         {"192.0.2.1": {"peer_group": "External"}, "203.0.113.1": {"peer_group": "External"}})
        self.assertEqual(list(host["vrfs"]), ["red", "blue"])

    def test_add_external_peer_to_a_vrf_without_peers_writes_them_in_front_of_the_comment(self):
        self.assert_comments_stay(run_action(ADD_EXTERNAL_PEER_BODY, {
            "device": "sw1", "vrf": "blue", "interface": "swp1.200", "vlan_id": 200,
            "local_ip": "203.0.113.2/31", "remote_peer": "203.0.113.3"}, self.ansible_dir))
        self.assertEqual(self.host()["vrfs"]["blue"]["bgp"]["peers"], {"203.0.113.3": {"peer_group": "External"}})

    def test_assign_vlans_appends_in_front_of_the_next_comment_block(self):
        result = run_action(ASSIGN_VLANS_BODY, {"device": "sw1", "vlans": ["VLAN_20"]}, self.ansible_dir)
        self.assert_comments_stay(result)
        self.assertEqual(result["added_vlans"], ["VLAN_20"])
        self.assertEqual(result["total_vlans"], 2)
        self.assertEqual(self.host()["vlan_templates"], ["VLAN_10", "VLAN_20"])

    def test_assign_vlans_of_a_profile_the_device_has_adds_nothing(self):
        result = run_action(ASSIGN_VLANS_BODY, {"device": "sw1", "vlans": ["VLAN_10"]}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        self.assertEqual(result["added_vlans"], [])
        self.assertEqual(result["total_vlans"], 1)
        self.assertEqual(self.host()["vlan_templates"], ["VLAN_10"])
        self.assertEqual(anchors(self.host_file.read_text()), anchors(HOST))

    def test_assign_vlans_to_a_host_without_the_list_creates_it(self):
        # VLAN_10 has an SVI in VRF red, which the device needs
        self.host_file.write_text("bgp_asn: 4200000001\nvrfs:\n  red:\n    l3vni: 4001\n"
                                  "interfaces:\n  swp1:\n    description: wan\n")
        result = run_action(ASSIGN_VLANS_BODY, {"device": "sw1", "vlans": ["VLAN_20", "VLAN_10"]}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        self.assertEqual(result["total_vlans"], 2)
        self.assertEqual(self.host()["vlan_templates"], ["VLAN_20", "VLAN_10"])


# sw1 with a top-level vxlan_int mapping in front of another section
HOST_WITH_MAPPING = HOST + """
# NOTE-MAPPING
vxlan_int:
  red: 3001

# NOTE-RELAY
dhcp_relay: []
"""
PEER = {"device": "sw1", "interface": "swp1.100", "vlan_id": 100,
        "local_ip": "203.0.113.0/31", "remote_peer": "203.0.113.1"}
GREEN = {"devices": ["sw1"], "vrf_name": "green", "l3vni": 4003, "vxlan_int": None,
         "bgp_profile": "OVERLAY", "leaking_enabled": False, "leak_from_vrf": None}


class AddThenRemoveTest(CommentTailTestBase):
    """Add -> remove gives the file back as it was: the comment block the
    added entry carried is not deleted with it, and the lines neither save
    reached keep the layout they have in the file."""

    def assert_back(self, host=HOST):
        self.assertEqual(self.host_file.read_text(), host)

    def test_create_vrf_then_unassign(self):
        self.assert_comments_stay(self.run_ok(CREATE_VRF_BULK_BODY, GREEN))
        self.run_ok(UNASSIGN_VRF_BODY, {"device": "sw1", "vrf": "green"})
        self.assert_back()

    def test_create_vrf_then_delete(self):
        self.run_ok(CREATE_VRF_BULK_BODY, GREEN)
        self.assertNotEqual(self.host_file.read_text(), HOST)
        self.run_ok(DELETE_VRF_GLOBAL_BODY, {"vrf_name": "green"})
        self.assert_back()

    def test_create_vrf_with_a_vlan_records_it_in_front_of_the_next_comment_block(self):
        self.host_file.write_text(HOST_WITH_MAPPING)
        result = self.run_ok(CREATE_VRF_BULK_BODY, dict(GREEN, vxlan_int=4003))
        self.assert_comments_stay(result, host=HOST_WITH_MAPPING)
        self.assertEqual(self.host()["vxlan_int"], {"red": 3001, "green": 4003})

    def test_create_vrf_with_a_vlan_then_remove(self):
        for name, body, post in (("unassign", UNASSIGN_VRF_BODY, {"device": "sw1", "vrf": "green"}),
                                 ("delete", DELETE_VRF_GLOBAL_BODY, {"vrf_name": "green"})):
            with self.subTest(removal=name):
                self.host_file.write_text(HOST_WITH_MAPPING)
                self.run_ok(CREATE_VRF_BULK_BODY, dict(GREEN, vxlan_int=4003))
                self.run_ok(body, post)
                self.assert_back(HOST_WITH_MAPPING)

    def test_assign_vlan_then_unassign(self):
        self.run_ok(ASSIGN_VLANS_BODY, {"device": "sw1", "vlans": ["VLAN_20"]})
        self.assertNotEqual(self.host_file.read_text(), HOST)
        self.run_ok(UNASSIGN_VLAN_BODY, {"device": "sw1", "vlan": "VLAN_20"})
        self.assert_back()

    def test_assign_vlan_then_delete_the_profile(self):
        self.run_ok(ASSIGN_VLANS_BODY, {"device": "sw1", "vlans": ["VLAN_20"]})
        result = self.run_ok(DELETE_VLAN_BODY, {"profile_name": "VLAN_20"})
        self.assertEqual(result["updated_hosts"], ["sw1"])
        self.assert_back()

    def test_unassign_of_the_only_vlan_profile_keeps_the_next_comment_block(self):
        # The list goes with its last entry, the block that follows it stays
        self.run_ok(UNASSIGN_VLAN_BODY, {"device": "sw1", "vlan": "VLAN_10"})
        self.assertNotIn("vlan_templates", self.host())
        found = anchors(self.host_file.read_text())
        self.assertEqual(found["# NOTE-UNIQUE first line"], "vlan_unique:")
        self.assertEqual(found["# NOTE-UNIQUE second line"], "vlan_unique:")

    def test_add_peer_then_delete_in_a_vrf_with_other_peers(self):
        self.assert_comments_stay(self.run_ok(ADD_EXTERNAL_PEER_BODY, dict(PEER, vrf="red")))
        self.run_ok(DELETE_EXTERNAL_PEER_BODY, dict(PEER, vrf="red"))
        self.assert_back()

    def test_add_peer_then_delete_in_a_vrf_without_peers(self):
        # The only peer: the peers key goes with it
        self.assert_comments_stay(self.run_ok(ADD_EXTERNAL_PEER_BODY, dict(PEER, vrf="blue")))
        self.run_ok(DELETE_EXTERNAL_PEER_BODY, dict(PEER, vrf="blue"))
        self.assertNotIn("peers", self.host()["vrfs"]["blue"]["bgp"])
        self.assert_back()


# sw2 defines a VRF that sw1 can take; in its file a comment block follows it
SOURCE = """\
bgp_asn: 4200000002
vrfs:
  green:
    l3vni: 4003
    bgp:
      bgp_profile: OVERLAY

# NOTE-SOURCE first line
# NOTE-SOURCE second line
vlan_templates:
  - VLAN_10
"""


class AssignVrfTest(CommentTailTestBase):
    def setUp(self):
        super().setUp()
        self.source_file = self.host_file.with_name("sw2.yaml")
        self.source_file.write_text(SOURCE)

    def assign(self):
        return self.run_ok(ASSIGN_VRFS_BODY, {"device": "sw1", "vrfs": ["green"]})

    def test_only_the_stanza_is_copied(self):
        result = self.assign()
        self.assertEqual(result, {"success": True, "added": ["green"]})
        self.assertNotIn("NOTE-SOURCE", self.host_file.read_text())
        self.assertEqual(self.host()["vrfs"]["green"], {"l3vni": 4003, "bgp": {"bgp_profile": "OVERLAY"}})
        # the source keeps its own comment
        self.assertEqual(self.source_file.read_text(), SOURCE)

    def test_stanza_goes_in_front_of_the_comment_block_of_the_target(self):
        self.assert_comments_stay(self.assign())
        self.assertEqual(list(self.host()["vrfs"]), ["red", "blue", "green"])

    def test_vlan_of_the_source_is_recorded_in_front_of_the_next_comment_block(self):
        self.source_file.write_text(SOURCE + "vxlan_int:\n  green: 4003\n")
        self.host_file.write_text(HOST_WITH_MAPPING)
        self.assert_comments_stay(self.assign(), host=HOST_WITH_MAPPING)
        self.assertEqual(self.host()["vxlan_int"], {"red": 3001, "green": 4003})

    def test_assign_then_unassign(self):
        for name, mapping, host in (("no vlan", "", HOST),
                                    ("vlan in the mapping of the source", "vxlan_int:\n  green: 4003\n",
                                     HOST_WITH_MAPPING)):
            with self.subTest(case=name):
                self.source_file.write_text(SOURCE + mapping)
                self.host_file.write_text(host)
                self.assign()
                self.assertNotEqual(self.host_file.read_text(), host)
                self.run_ok(UNASSIGN_VRF_BODY, {"device": "sw1", "vrf": "green"})
                self.assertEqual(self.host_file.read_text(), host)


class UpdateWritersTest(CommentTailTestBase):
    """update-vlan and update-external-peer: a key added to or removed from
    the end of a profile entry leaves the comment that introduces the next
    profile where it is."""

    VLAN_10 = {"original_name": "VLAN_10", "profile_name": "VLAN_10", "vlan_id": 10, "description": "ten",
               "l2vni": 10010, "vrr_enabled": False}

    def test_update_vlan_adds_keys_in_front_of_the_next_comment_block(self):
        # Switching VRR on adds the three addresses to the VLAN entry and a
        # vrr block to the profile, both at the end of what they belong to
        self.host_file.write_text("vrr_ip: even\n" + self.host_file.read_text())
        result = run_action(UPDATE_VLAN_BODY, dict(
            self.VLAN_10, svi_enabled=True, vrf="red", vrr_enabled=True, vrr_vip="198.51.100.1/24",
            even_ip="198.51.100.2/24", odd_ip="198.51.100.3/24"), self.ansible_dir)
        self.assert_comments_stay(result, self.vlan_file)
        entry = YAML(typ="safe").load(self.vlan_file.read_text())["vlan_profiles"]["VLAN_10"]
        self.assertEqual(entry["vlans"][10], {"description": "ten", "l2vni": 10010, "vrf": "red",
                                             "vrr_vip": "198.51.100.1/24", "even_ip": "198.51.100.2/24",
                                             "odd_ip": "198.51.100.3/24"})
        self.assertEqual(entry["vrr"], {"state": True})

    def test_update_vlan_that_changes_nothing_leaves_the_file_alone(self):
        result = run_action(UPDATE_VLAN_BODY, dict(self.VLAN_10, svi_enabled=True, vrf="red",
                                                   gateway_ip="198.51.100.1/24"), self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        self.assertEqual(self.vlan_file.read_text(), VLAN_PROFILES)

    def test_update_vlan_removing_the_last_key_keeps_the_next_comment_block(self):
        result = run_action(UPDATE_VLAN_BODY, dict(self.VLAN_10, svi_enabled=False), self.ansible_dir)
        self.assert_comments_stay(result, self.vlan_file)
        entry = YAML(typ="safe").load(self.vlan_file.read_text())["vlan_profiles"]["VLAN_10"]
        self.assertEqual(entry["vlans"][10], {"description": "ten", "l2vni": 10010})
        self.assertIn("# NOTE-VLAN20 first line", self.vlan_file.read_text())

    def update_peer(self, device, vrf, peer, weight=None):
        return run_action(UPDATE_EXTERNAL_PEER_BODY, {
            "device": device, "vrf": vrf, "original_peer": peer, "interface": "", "original_interface": "",
            "local_ip": "", "remote_peer": peer, "weight": weight, "policy_name": None, "policy_direction": None,
            "soft_reconfiguration": False, "bfd_enabled": True}, self.ansible_dir)

    def groups(self, profile):
        return YAML(typ="safe").load(self.bgp_file.read_text())["bgp_profiles"][profile]["peer_groups"]

    def test_update_of_a_host_level_peer_adds_enable_bfd_in_front_of_the_next_comment_block(self):
        self.assert_comments_stay(self.update_peer("sw1", "red", "192.0.2.1"), self.bgp_file)
        self.assertIs(self.groups("OVERLAY")["External"]["enable_bfd"], True)

    def test_update_of_a_profile_peer_adds_enable_bfd_in_front_of_the_next_comment_block(self):
        # EDGE is the profile of this one VRF, so nobody else has to confirm
        self.host_file.with_name("sw2.yaml").write_text(
            "bgp_asn: 4200000002\nvrfs:\n  edge:\n    l3vni: 4009\n    bgp:\n      bgp_profile: EDGE\n")
        self.assert_comments_stay(self.update_peer("sw2", "edge", "192.0.2.9", weight=10), self.bgp_file)
        self.assertEqual(self.groups("EDGE")["External"],
                         {"fabric_exit": True, "peers": {"192.0.2.9": {"weight": 10}}, "enable_bfd": True})


class HelperSourceTest(unittest.TestCase):
    """NFA_VALIDATORS_DEF is a single-quoted bash string expanded into unquoted
    heredocs: a quote ends it early, and bash rewrites $, backtick and
    backslash sequences."""

    def test_helper_is_inside_the_string_and_safe_to_expand(self):
        text = _bash_single_quoted_var("NFA_VALIDATORS_DEF")
        for name in ("_yaml_commented", "_yaml_set", "_yaml_del"):
            self.assertIn("def " + name + "(", text)
        helper = text[text.index("def _yaml_commented("):text.index("def _yaml_set(")]
        for char in ("$", "`", "\\"):
            self.assertFalse(char in helper, char)
        compile(text, "NFA_VALIDATORS_DEF", "exec")

    def test_plain_nested_value_is_written_with_the_comment_behind_it(self):
        scope = {}
        exec(compile(_bash_single_quoted_var("NFA_VALIDATORS_DEF"), "NFA_VALIDATORS_DEF", "exec"), scope)
        yaml = YAML()
        data = yaml.load("a:\n  x: 1\n\n# NOTE-B\nb: 2\n")
        scope["_yaml_set"](data["a"], "y", {"k": [1, {"z": 2}]})
        out = io.StringIO()
        yaml.dump(data, out)
        self.assertEqual(out.getvalue(), "a:\n  x: 1\n  y:\n    k:\n    - 1\n    - z: 2\n\n# NOTE-B\nb: 2\n")


    def test_removal_helpers_are_inside_the_string_and_safe_to_expand(self):
        text = _bash_single_quoted_var("NFA_REF_SCAN_DEF")
        for name in ("_yaml_keep", "_yaml_del_in", "_l3vni_vlan_by_device"):
            self.assertIn("def " + name + "(", text)
        helpers = text[text.index("def _yaml_keep("):]
        for char in ("$", "`", "\\"):
            self.assertFalse(char in helpers, char)
        compile(text, "NFA_REF_SCAN_DEF", "exec")

    def test_every_heredoc_that_calls_a_comment_tail_helper_expands_it(self):
        # _yaml_keep, _yaml_del_in and the two L3VNI VLAN helpers live in
        # NFA_REF_SCAN_DEF and call _yaml_set / _yaml_del of NFA_VALIDATORS_DEF
        calls = re.compile(r"\b(_yaml_set|_yaml_del|_yaml_keep|_yaml_del_in|_pin_l3vni_vlan|_unpin_l3vni_vlan)\(")
        opener = "python3 << PYTHON\n"
        found = 0
        start = SCRIPT_TEXT.find(opener)
        while start != -1:
            body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
            if calls.search(body):
                found += 1
                line = SCRIPT_TEXT.count("\n", 0, start) + 1
                self.assertIn("\n$NFA_VALIDATORS_DEF\n", body, "heredoc at line %d" % line)
            start = SCRIPT_TEXT.find(opener, start + 1)
        self.assertGreaterEqual(found, 12)

    def helpers(self):
        scope = {}
        for name in ("NFA_VALIDATORS_DEF", "NFA_REF_SCAN_DEF"):
            exec(compile(_bash_single_quoted_var(name), name, "exec"), scope)
        return scope

    def dump(self, yaml, data):
        out = io.StringIO()
        yaml.dump(data, out)
        return out.getvalue()

    def test_keep_moves_the_lines_behind_a_dropped_block_in_front_of_the_next_key(self):
        yaml = YAML()
        text = "a: 1\nb:\n  # NOTE-INSIDE\n  - x\n\n# NOTE-C\nc: 2\n"
        data = yaml.load(text)
        self.helpers()["_yaml_keep"](data, "b", [], True)
        self.assertEqual(self.dump(yaml, data), "a: 1\n\n# NOTE-C\nc: 2\n")

    def test_keep_writes_an_emptied_block_that_stays_as_a_plain_one(self):
        # ruamel writes the emptied block as [] / {} at column 0 behind a
        # comment of its key, and a plain [] behind the lines under the key
        # without the line break after it ("c: 2 d: 3")
        yaml = YAML()
        for text, expected in (
                ("a: 1\nb:\n  # NOTE-INSIDE\n  - x\n\n# NOTE-C\nc: 2\nd: 3\n",
                 "a: 1\nb: []\n  # NOTE-INSIDE\n\n# NOTE-C\nc: 2\nd: 3\n"),
                ("a: 1\nb:\n\n  - x\nc: 2\nd: 3\n", "a: 1\nb: []\n\nc: 2\nd: 3\n"),
                ("a: 1\nb:\n  # NOTE-INSIDE\n  x: 1\nc: 2\nd: 3\n", "a: 1\nb: {}\n  # NOTE-INSIDE\nc: 2\nd: 3\n"),
                ("a: 1\nb:  # NOTE-B\n  x: 1\n\n# NOTE-C\nc: 2\nd: 3\n",
                 "a: 1\nb: {} # NOTE-B\n\n# NOTE-C\nc: 2\nd: 3\n"),
                ("a: 1\nb:\n  x: 1\n", "a: 1\nb: {}\n")):
            with self.subTest(text=text):
                data = yaml.load(text)
                self.helpers()["_yaml_keep"](data, "b", [])
                self.assertEqual(self.dump(yaml, data), expected)
                loaded = pyyaml.safe_load(expected)
                self.assertEqual(loaded["b"], [] if "- x" in text else {})
                self.assertEqual(loaded.get("d"), 3 if "d: 3" in text else None)

    def test_del_in_moves_the_lines_behind_the_only_key_in_front_of_the_mapping(self):
        yaml = YAML()
        data = yaml.load("a:\n  x: 1\n  b:\n    only: 1\n\n# NOTE-C\nc: 2\n")
        self.helpers()["_yaml_del_in"](data["a"], "b", "only")
        # what the caller does with the emptied mapping
        del data["a"]["b"]
        self.assertEqual(self.dump(yaml, data), "a:\n  x: 1\n\n# NOTE-C\nc: 2\n")


if __name__ == "__main__":
    unittest.main()
