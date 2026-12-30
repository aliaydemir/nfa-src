#!/usr/bin/env python3
"""The Fabric actions write request strings so that Ansible reads them as text.

Every inventory writer of html/fabric-api.sh guards its ruamel instance with
yaml11_guard (nfa/fabric_transactions.py): a description "no", an all-decimal
MAC address or a time such as 12:30:45 is written quoted, a name such as "on"
is refused before anything is written, and what a file already holds is left
as it is. The read actions answer when the inventory holds an unquoted date.

The role renders names and some addresses as unquoted mapping keys and looks
profiles up by name. There quoting does not help: such a name or address is
refused, also when ruamel would quote it by itself (true, null, 123), and a
reference to a profile is written the way the profile is keyed.

The actions' Python is taken verbatim from html/fabric-api.sh.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import yaml as pyyaml

from nfa.fabric_transactions import YAML11_ADDRESS_ERROR, YAML11_NAME_ERROR

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "html" / "fabric-api.sh"
SCRIPT_TEXT = SCRIPT_PATH.read_text(encoding="utf-8")
QUOTED = "python3 << 'PYTHON'\n"


def _shared_def(name):
    """Value of a NAME='...' bash assignment (it holds no inner quote)."""
    marker = name + "='"
    start = SCRIPT_TEXT.index(marker) + len(marker)
    return SCRIPT_TEXT[start:SCRIPT_TEXT.index("'", start)]


def _body(marker, opener="python3 << PYTHON\n"):
    """Heredoc body of a function or case branch, shared defs expanded as bash would."""
    start = SCRIPT_TEXT.index(opener, SCRIPT_TEXT.index(marker)) + len(opener)
    body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
    if opener != QUOTED:
        body = re.sub(r"^\$(NFA_[A-Z_]+_DEF)$", lambda m: _shared_def(m.group(1)), body, flags=re.M)
        if "$NFA" in body:
            raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


def run_action(body, post_data, ansible_dir, **env):
    """Exec a heredoc body the way the CGI runs it; return its JSON answer."""
    env = dict(env, ANSIBLE_DIR=str(ansible_dir))
    if post_data is not None:
        env["POST_DATA"] = json.dumps(post_data)
    stdout = io.StringIO()
    hook = sys.excepthook
    try:
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(stdout):
            try:
                exec(compile(body, str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
            except SystemExit:
                pass
            except Exception:
                # What the interpreter does with an exception nothing caught:
                # the heredocs with NFA_JSON_EXCEPTHOOK_DEF answer from the hook
                if sys.excepthook is hook:
                    raise
                with contextlib.redirect_stderr(io.StringIO()):
                    sys.excepthook(*sys.exc_info())
    finally:
        sys.excepthook = hook
    return json.loads(stdout.getvalue().strip().splitlines()[-1])


HOST = textwrap.dedent("""\
    h_name: leaf1
    evpn_mh:
      sysmac: 44:38:39:ff:02:00
      df_preference: 10000
    vrfs:
      default: {}
      red:
        l3vni: 4001
    bonds:
      bond1:
        description: no
        lacp_bypass: yes
        bond_members: [swp3]
    interfaces:
      swp1:
        description: to_srv1
      swp2:
        description: 'quoted'
    """)
BGP_PROFILES = textwrap.dedent("""\
    bgp_profiles:
      on:
        ipv4_unicast_af:
          redistribute_connected_routes: yes
      TENANT:
        ipv4_unicast_af:
          redistribute_connected_routes: true
        peer_groups:
          EXT:
            remote_as: external
            peers:
              10:0:0:0:0:0:0:1: {}
              swp9: {}
    """)
VLAN_PROFILES = textwrap.dedent("""\
    vlan_profiles:
      V10:
        vlans:
          10:
            description: servers
            l2vni: 100010
    """)
PORT_PROFILES = textwrap.dedent("""\
    sw_port_profiles:
      on:
        sw_port_mode: access
        access_vlan: 10
      ACC10:
        sw_port_mode: access
        access_vlan: 10
    """)


class _Inventory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.inventory = self.ansible_dir / "inventory"
        self.host_vars = self.inventory / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.group_all = self.inventory / "group_vars" / "all"
        self.group_all.mkdir(parents=True)
        (self.inventory / "inventory.ini").write_text("[leaf]\nleaf1 ansible_host=192.0.2.11\n")
        self.host = self.host_vars / "leaf1.yaml"
        self.host.write_text(HOST)
        self.bgp = self.group_all / "bgp_profiles.yaml"
        self.bgp.write_text(BGP_PROFILES)
        self.vlans = self.group_all / "vlan_profiles.yaml"
        self.vlans.write_text(VLAN_PROFILES)
        self.ports = self.group_all / "sw_port_profiles.yaml"
        self.ports.write_text(PORT_PROFILES)

    def files(self):
        return {str(p.relative_to(self.ansible_dir)): p.read_bytes()
                for p in sorted(self.ansible_dir.rglob("*")) if p.is_file()}

    def assert_refused(self, result, before, name):
        """The answer names the reason and no file was written or left behind."""
        self.assertIs(result.get("success"), False, result)
        self.assertIn(YAML11_NAME_ERROR.format(name), result["error"])
        self.assertEqual(self.files(), before)


class ValueTest(_Inventory):
    def test_update_interface_description_reads_back_as_text(self):
        body = _body("    update-interface)")
        for text in ("no", "On", "12:30:45"):
            with self.subTest(text=text):
                self.host.write_text(HOST)
                result = run_action(body, {"device": "leaf1", "interface_name": "swp1",
                                           "interface_type": "l2", "description": text}, self.ansible_dir)
                self.assertTrue(result["success"], result)
                written = self.host.read_text()
                self.assertIn(f'    description: "{text}"\n', written)
                data = pyyaml.safe_load(written)
                self.assertEqual(data["interfaces"]["swp1"]["description"], text)
                # Hand-written scalars the request did not touch keep their
                # text, and with it what Ansible reads from them
                self.assertIn("    description: no\n    lacp_bypass: yes\n", written)
                self.assertIs(data["bonds"]["bond1"]["description"], False)
                self.assertIs(data["bonds"]["bond1"]["lacp_bypass"], True)
                self.assertIn("    description: 'quoted'\n", written)

    def test_an_ordinary_description_is_written_plain(self):
        result = run_action(_body("    update-interface)"),
                            {"device": "leaf1", "interface_name": "swp1", "interface_type": "l2",
                             "description": "uplink to spine"}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn("    description: uplink to spine\n", self.host.read_text())

    def test_save_evpn_mh_quotes_an_all_decimal_mac(self):
        result = run_action(_body('    "save-evpn-mh")'),
                            {"device": "leaf1", "evpn_mh": {"sysmac": "44:38:39:22:01:02",
                                                              "df_preference": 10000}}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn('  sysmac: "44:38:39:22:01:02"\n', self.host.read_text())
        self.assertEqual(pyyaml.safe_load(self.host.read_text())["evpn_mh"]["sysmac"], "44:38:39:22:01:02")

    def test_a_mac_with_hex_letters_stays_unquoted(self):
        result = run_action(_body('    "save-evpn-mh")'),
                            {"device": "leaf1", "evpn_mh": {"sysmac": "44:38:39:ff:02:0a",
                                                              "df_preference": 10000}}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn("  sysmac: 44:38:39:ff:02:0a\n", self.host.read_text())

    def test_create_vlan_quotes_description_and_vmac_in_both_files(self):
        result = run_action(_body("create_vlan() {"),
                            {"vlan_id": 310, "profile_name": "V310", "description": "off", "l2vni": 100310,
                             "svi_enabled": True, "vrf": "red", "vrr_enabled": True,
                             "vrr_vip": "192.0.2.129/26", "even_ip": "192.0.2.130/26",
                             "odd_ip": "192.0.2.131/26", "vrr_vmac": "44:38:39:10:07:07"}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn('        description: "off"\n', self.vlans.read_text())
        self.assertIn('        vrr_vmac: "44:38:39:10:07:07"\n', self.vlans.read_text())
        vlan = pyyaml.safe_load(self.vlans.read_text())["vlan_profiles"]["V310"]["vlans"][310]
        self.assertEqual((vlan["description"], vlan["vrr_vmac"]), ("off", "44:38:39:10:07:07"))
        # Values the action types itself are untouched
        self.assertIs(vlan["ipv6"], False)
        self.assertEqual(vlan["l2vni"], 100310)
        port = pyyaml.safe_load(self.ports.read_text())["sw_port_profiles"]["ACCESS_VLAN_310"]
        self.assertEqual(port["description"], "off")

    def test_bulk_create_vlans_quotes_the_description(self):
        result = run_action(_body("bulk_create_vlans() {"),
                            {"start_id": 320, "end_id": 321, "profile_name": "BULK_A",
                             "description": "yes", "l2vni_offset": 100000}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        bulk = pyyaml.safe_load(self.vlans.read_text())["vlan_profiles"]["BULK_A"]["vlans"]
        self.assertEqual([bulk[320]["description"], bulk[321]["description"]], ["yes", "yes"])

    def test_update_vlan_quotes_the_description(self):
        result = run_action(_body("update_vlan() {"),
                            {"original_name": "V10", "profile_name": "V10", "vlan_id": 10,
                             "description": "Yes", "l2vni": 100010}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn('        description: "Yes"\n', self.vlans.read_text())

    def test_port_profile_description(self):
        result = run_action(_body("create_port_profile() {"),
                            {"profile_name": "ACC20", "sw_port_mode": "access", "description": "no",
                             "access_vlan": 20}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(pyyaml.safe_load(self.ports.read_text())["sw_port_profiles"]["ACC20"]["description"], "no")
        result = run_action(_body("update_port_profile() {"),
                            {"original_name": "ACC10", "profile_name": "ACC10", "sw_port_mode": "access",
                             "description": "1:30", "access_vlan": 10}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(pyyaml.safe_load(self.ports.read_text())["sw_port_profiles"]["ACC10"]["description"], "1:30")

    def test_create_bond_description_and_mode(self):
        result = run_action(_body("    create-bond)"),
                            {"device": "leaf1", "bond_name": "bond7", "description": "OFF",
                             "bond_mode": "on"}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        bond = pyyaml.safe_load(self.host.read_text())["bonds"]["bond7"]
        self.assertEqual((bond["description"], bond["mode"]), ("OFF", "on"))

    def test_a_description_over_a_profile_reference_is_still_quoted(self):
        # Only the reference follows the profile key; a description of the
        # same text in the same request is a value like any other
        result = run_action(_body("    update-interface)"),
                            {"device": "leaf1", "interface_name": "swp1", "interface_type": "l2",
                             "profile": "on", "description": "on"}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn('    description: "on"\n    sw_port_profile: on\n', self.host.read_text())


class ReferenceTest(_Inventory):
    """A profile the inventory keys with a plain yes/no/on/off is a boolean
    key for Ansible. A reference to it is written plain as well, so that the
    role still finds the profile; for a quoted key it is written quoted."""

    def assert_profile_found(self, reference, profiles_file, top):
        """What the role preflight checks, with the loader Ansible uses."""
        self.assertIn(reference, pyyaml.safe_load(profiles_file.read_text())[top])

    def host_data(self):
        return pyyaml.safe_load(self.host.read_text())

    def migrate(self, changes):
        # The quoted heredoc cannot expand the shared definition and imports
        # the helpers itself
        request = self.ansible_dir / "request.json"
        request.write_text(json.dumps({"changes": {"leaf1": changes}}))
        result = run_action(_body("migrate_port_profiles() {", QUOTED), None, self.ansible_dir,
                            POST_DATA_FILE=str(request))
        self.assertTrue(result["success"], result)
        return result

    def test_update_interface_references_a_plain_profile_key_plain(self):
        result = run_action(_body("    update-interface)"),
                            {"device": "leaf1", "interface_name": "swp1", "interface_type": "l2",
                             "description": "to_srv1", "profile": "on"}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn("    sw_port_profile: on\n", self.host.read_text())
        self.assert_profile_found(self.host_data()["interfaces"]["swp1"]["sw_port_profile"],
                                  self.ports, "sw_port_profiles")
        # Saving the same form again changes nothing
        before = self.host.read_bytes()
        result = run_action(_body("    update-interface)"),
                            {"device": "leaf1", "interface_name": "swp1", "interface_type": "l2",
                             "description": "to_srv1", "profile": "on"}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.host.read_bytes(), before)

    def test_update_interface_keeps_the_plain_reference_of_a_bond(self):
        self.host.write_text(HOST.replace("    bond_members: [swp3]\n",
                                          "    bond_members: [swp3]\n    sw_port_profile: on\n"))
        before = self.host.read_text()
        result = run_action(_body("    update-interface)"),
                            {"device": "leaf1", "interface_name": "bond1", "interface_type": "bond",
                             "profile": "on", "bond_members": ["swp3"], "lacp_bypass": True},
                            self.ansible_dir)
        self.assertTrue(result["success"], result)
        after = self.host.read_text()
        self.assertIn("    sw_port_profile: on\n", after)
        self.assertNotIn('"on"', after)
        self.assert_profile_found(self.host_data()["bonds"]["bond1"]["sw_port_profile"],
                                  self.ports, "sw_port_profiles")
        self.assertEqual(before.count("sw_port_profile"), after.count("sw_port_profile"))

    def test_create_bond_references_a_plain_profile_key_plain(self):
        result = run_action(_body("    create-bond)"),
                            {"device": "leaf1", "bond_name": "bond7", "profile": "on"}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn("    sw_port_profile: on\n", self.host.read_text())
        self.assert_profile_found(self.host_data()["bonds"]["bond7"]["sw_port_profile"],
                                  self.ports, "sw_port_profiles")

    def test_a_quoted_profile_key_is_referenced_quoted(self):
        self.ports.write_text(PORT_PROFILES.replace("  on:\n", '  "on":\n'))
        result = run_action(_body("    update-interface)"),
                            {"device": "leaf1", "interface_name": "swp1", "interface_type": "l2",
                             "profile": "on"}, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn('    sw_port_profile: "on"\n', self.host.read_text())
        self.assert_profile_found(self.host_data()["interfaces"]["swp1"]["sw_port_profile"],
                                  self.ports, "sw_port_profiles")
        self.migrate({"interfaces": {"swp2": {"old": "", "new": "on"}}})
        self.assertEqual(self.host.read_text().count('    sw_port_profile: "on"\n'), 2)

    def test_migrate_port_profiles_and_its_rollback_keep_the_plain_reference(self):
        result = self.migrate({"interfaces": {"swp1": {"old": "", "new": "on"}}})
        self.assertEqual(result["total_applied"], 1)
        assigned = self.host.read_text()
        self.assertIn("    sw_port_profile: on\n", assigned)
        self.assert_profile_found(self.host_data()["interfaces"]["swp1"]["sw_port_profile"],
                                  self.ports, "sw_port_profiles")
        # A plan and its rollback: the port is back on the profile it had
        self.migrate({"interfaces": {"swp1": {"old": "on", "new": "ACC10"}}})
        self.assertIn("    sw_port_profile: ACC10\n", self.host.read_text())
        result = self.migrate({"interfaces": {"swp1": {"old": "ACC10", "new": "on"}}})
        self.assertEqual(result["total_applied"], 1)
        self.assertEqual(self.host.read_text(), assigned)

    def test_create_vrf_references_a_plain_bgp_profile_key_plain(self):
        result = run_action(_body("create_vrf() {"),
                            {"device": "leaf1", "vrf_name": "blue", "l3vni": 4002, "bgp_profile": "on"},
                            self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn("      bgp_profile: on\n", self.host.read_text())
        self.assert_profile_found(self.host_data()["vrfs"]["blue"]["bgp"]["bgp_profile"],
                                  self.bgp, "bgp_profiles")

    def test_create_vrf_bulk_references_a_plain_bgp_profile_key_plain(self):
        result = run_action(_body("create_vrf_bulk() {"),
                            {"devices": ["leaf1"], "vrf_name": "blue", "l3vni": 4002, "bgp_profile": "on"},
                            self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn("      bgp_profile: on\n", self.host.read_text())
        self.assert_profile_found(self.host_data()["vrfs"]["blue"]["bgp"]["bgp_profile"],
                                  self.bgp, "bgp_profiles")

    def test_assign_vlans_references_a_plain_vlan_profile_key_plain(self):
        self.vlans.write_text(VLAN_PROFILES + "  NO:\n    vlans:\n      20:\n"
                              "        description: storage\n        l2vni: 100020\n")
        result = run_action(_body("assign_vlans() {"), {"device": "leaf1", "vlans": ["NO", "V10"]},
                            self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn("vlan_templates:\n- NO\n- V10\n", self.host.read_text())
        for template in self.host_data()["vlan_templates"]:
            self.assert_profile_found(template, self.vlans, "vlan_profiles")


class NameTest(_Inventory):
    def test_create_bond_named_like_a_boolean_is_refused(self):
        before = self.files()
        result = run_action(_body("    create-bond)"),
                            {"device": "leaf1", "bond_name": "on", "description": "x"}, self.ansible_dir)
        self.assert_refused(result, before, "on")
        self.assertEqual(result["error"], YAML11_NAME_ERROR.format("on"))
        self.assertEqual([p.name for p in self.host_vars.iterdir()], ["leaf1.yaml"])

    def test_create_bond_named_like_what_ruamel_quotes_is_refused(self):
        # The inventory key would be quoted, the rendered interface name not
        before = self.files()
        for name in ("true", "null", "False"):
            with self.subTest(name=name):
                result = run_action(_body("    create-bond)"),
                                    {"device": "leaf1", "bond_name": name, "description": "x"},
                                    self.ansible_dir)
                self.assert_refused(result, before, name)
                self.assertEqual(result["error"], YAML11_NAME_ERROR.format(name))

    def test_create_vrf_named_like_a_boolean_is_refused(self):
        before = self.files()
        result = run_action(_body("create_vrf() {"),
                            {"device": "leaf1", "vrf_name": "no", "l3vni": 4002}, self.ansible_dir)
        self.assert_refused(result, before, "no")
        # The name is checked before any file is read
        self.assertEqual(result["error"], YAML11_NAME_ERROR.format("no"))

    def test_create_vrf_named_like_what_ruamel_quotes_is_refused(self):
        # The role renders the VRF name unquoted: quoted in the inventory,
        # it would still be a boolean, null, a number or a date on the switch
        before = self.files()
        for name in ("true", "null", "123", "1e3", "0x10", "2024-01-02", 123):
            with self.subTest(name=name):
                result = run_action(_body("create_vrf() {"),
                                    {"device": "leaf1", "vrf_name": name, "l3vni": 4002}, self.ansible_dir)
                self.assert_refused(result, before, name)
                result = run_action(_body("create_vrf_bulk() {"),
                                    {"devices": ["leaf1"], "vrf_name": name, "l3vni": 4003,
                                     "bgp_profile": ""}, self.ansible_dir)
                self.assert_refused(result, before, name)
        # A name that only looks like one of them is text
        result = run_action(_body("create_vrf() {"),
                            {"device": "leaf1", "vrf_name": "tenant-123", "l3vni": 4002}, self.ansible_dir)
        self.assertTrue(result["success"], result)

    def test_create_vrf_bulk_refuses_the_name_once(self):
        before = self.files()
        result = run_action(_body("create_vrf_bulk() {"),
                            {"devices": ["leaf1"], "vrf_name": "Off", "l3vni": 4003, "bgp_profile": ""},
                            self.ansible_dir)
        self.assert_refused(result, before, "Off")
        self.assertEqual(result["error"], YAML11_NAME_ERROR.format("Off"))
        self.assertNotIn("device_errors", result)

    def test_update_interface_refuses_a_name_that_is_not_text(self):
        before = self.files()
        for name in ("on", "true", "123", "null"):
            with self.subTest(name=name):
                result = run_action(_body("    update-interface)"),
                                    {"device": "leaf1", "interface_name": name, "interface_type": "l2",
                                     "description": "x"}, self.ansible_dir)
                self.assert_refused(result, before, name)
                self.assertEqual(result["error"], YAML11_NAME_ERROR.format(name))
        # A bond the request creates for a member, and a member of a bond
        result = run_action(_body("    update-interface)"),
                            {"device": "leaf1", "interface_name": "swp1", "interface_type": "bond-member",
                             "target_bond": "true"}, self.ansible_dir)
        self.assert_refused(result, before, "true")
        result = run_action(_body("    update-interface)"),
                            {"device": "leaf1", "interface_name": "bond1", "interface_type": "bond",
                             "bond_members": ["swp3", "null"], "lacp_bypass": True}, self.ansible_dir)
        self.assert_refused(result, before, "null")

    def test_port_profile_named_like_a_boolean_is_refused(self):
        before = self.files()
        result = run_action(_body("create_port_profile() {"),
                            {"profile_name": "off", "sw_port_mode": "access", "access_vlan": 20},
                            self.ansible_dir)
        self.assert_refused(result, before, "off")
        # This writer answers through the shared excepthook
        self.assertEqual(result["error"], "ValueError: " + YAML11_NAME_ERROR.format("off"))
        result = run_action(_body("update_port_profile() {"),
                            {"original_name": "ACC10", "profile_name": "YES", "sw_port_mode": "access",
                             "access_vlan": 10}, self.ansible_dir)
        self.assert_refused(result, before, "YES")

    def test_vlan_profile_named_like_a_boolean_is_refused(self):
        before = self.files()
        result = run_action(_body("create_vlan() {"),
                            {"vlan_id": 330, "profile_name": "no", "description": "x", "l2vni": 100330},
                            self.ansible_dir)
        self.assert_refused(result, before, "no")
        self.assertEqual(result["error"], YAML11_NAME_ERROR.format("no"))
        result = run_action(_body("update_vlan() {"),
                            {"original_name": "V10", "profile_name": "On", "vlan_id": 10,
                             "description": "servers", "l2vni": 100010}, self.ansible_dir)
        self.assert_refused(result, before, "On")

    def test_bgp_profile_renamed_to_a_boolean_is_refused(self):
        before = self.files()
        result = run_action(_body("create_bgp_profile() {"), {"profile_name": "yes"}, self.ansible_dir)
        self.assert_refused(result, before, "yes")
        result = run_action(_body("update_bgp_profile() {"),
                            {"original_name": "TENANT", "profile_name": "off"}, self.ansible_dir)
        self.assert_refused(result, before, "off")
        self.assertEqual(result["error"], YAML11_NAME_ERROR.format("off"))

    def test_an_entry_the_file_already_keys_that_way_can_still_be_saved(self):
        # bgp_profiles.yaml holds a hand-written profile "on" and a peer whose
        # address is all decimal; saving either entry unchanged is no new key
        before = self.files()
        result = run_action(_body("update_bgp_profile() {"),
                            {"original_name": "on", "profile_name": "on",
                             "redistribute_connected": True, "redistribute_static": False},
                            self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.files(), before)
        # The form posts the whole peer set of a group, which the action
        # stores as a new mapping
        result = run_action(_body("update_bgp_profile() {"),
                            {"original_name": "TENANT", "profile_name": "TENANT",
                             "redistribute_connected": True, "redistribute_static": False,
                             "peer_groups": {"EXT": {"peers": {"10:0:0:0:0:0:0:1": {}, "swp9": {}}}}},
                            self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.files(), before)
        # A peer the request adds under such a name is a new key
        result = run_action(_body("update_bgp_profile() {"),
                            {"original_name": "TENANT", "profile_name": "TENANT",
                             "redistribute_connected": True, "redistribute_static": False,
                             "peer_groups": {"EXT": {"peers": {"10:0:0:0:0:0:0:1": {}, "swp9": {},
                                                               "20:0:0:0:0:0:0:1": {}}}}},
                            self.ansible_dir)
        # ... and it is an address, not a name the user could choose again
        self.assertIs(result.get("success"), False, result)
        self.assertEqual(result["error"], YAML11_ADDRESS_ERROR.format("20:0:0:0:0:0:0:1"))
        self.assertEqual(self.files(), before)

    def test_a_renamed_bgp_profile_keeps_its_all_decimal_peer(self):
        # The peers are rebuilt from the request; a peer that stays keeps the
        # key the file has, wherever the profile ends up
        result = run_action(_body("update_bgp_profile() {"),
                            {"original_name": "TENANT", "profile_name": "TENANT2",
                             "redistribute_connected": True, "redistribute_static": False,
                             "peer_groups": {"EXT": {"peers": {"10:0:0:0:0:0:0:1": {}, "swp9": {}}}}},
                            self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.bgp.read_text(), BGP_PROFILES.replace("  TENANT:\n", "  TENANT2:\n"))

    def test_a_hand_quoted_peer_key_keeps_its_quotes(self):
        self.bgp.write_text(BGP_PROFILES.replace("10:0:0:0:0:0:0:1: {}", '"10:0:0:0:0:0:0:1": {}'))
        before = self.files()
        request = {"original_name": "TENANT", "profile_name": "TENANT",
                   "redistribute_connected": True, "redistribute_static": False,
                   "peer_groups": {"EXT": {"peers": {"10:0:0:0:0:0:0:1": {}, "swp9": {}}}}}
        result = run_action(_body("update_bgp_profile() {"), request, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.files(), before)
        peers = pyyaml.safe_load(self.bgp.read_text())["bgp_profiles"]["TENANT"]["peer_groups"]["EXT"]["peers"]
        self.assertEqual(list(peers), ["10:0:0:0:0:0:0:1", "swp9"])
        result = run_action(_body("update_bgp_profile() {"), dict(request, profile_name="TENANT2"),
                            self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn('          "10:0:0:0:0:0:0:1": {}\n', self.bgp.read_text())

    def test_a_new_peer_group_or_neighbor_must_read_as_text(self):
        # The role renders both as unquoted keys
        before = self.files()
        for groups, name in (({"true": {"peers": {"swp1": {}}}}, "true"),
                             ({"EXT": {"peers": {"swp9": {}, "123": {}}}}, "123"),
                             ({"UPLINK": {"peers": ["null"]}}, "null")):
            with self.subTest(name=name):
                result = run_action(_body("update_bgp_profile() {"),
                                    {"original_name": "TENANT", "profile_name": "TENANT",
                                     "redistribute_connected": True, "redistribute_static": False,
                                     "peer_groups": groups}, self.ansible_dir)
                self.assert_refused(result, before, name)
                self.assertEqual(result["error"], YAML11_NAME_ERROR.format(name))
                result = run_action(_body("create_bgp_profile() {"),
                                    {"profile_name": "NEW", "peer_groups": groups}, self.ansible_dir)
                self.assert_refused(result, before, name)
        result = run_action(_body("create_bgp_profile() {"),
                            {"profile_name": "NEW", "peer_groups": {
                                "UPLINK": {"peers": {"swp1": {}, "192.0.2.1": {}, "2001:db8::1": {}}}}},
                            self.ansible_dir)
        self.assertTrue(result["success"], result)

    def test_add_external_peer_refuses_an_all_decimal_ipv6_neighbor_as_an_address(self):
        self.host.write_text(HOST.replace("    l3vni: 4001\n",
                                          "    l3vni: 4001\n    bgp:\n      bgp_profile: TENANT\n      peers: {}\n"))
        self.bgp.write_text(BGP_PROFILES.replace("        remote_as: external\n",
                                                 "        remote_as: external\n        fabric_exit: true\n"))
        before = self.files()
        request = {"device": "leaf1", "vrf": "red", "interface": "swp5.2500", "vlan_id": 2500,
                   "local_ip": "2001:10:20:30:1:2:3:5/127", "remote_peer": "2001:10:20:30:1:2:3:4"}
        result = run_action(_body("    add-external-peer)"), request, self.ansible_dir)
        self.assertIs(result.get("success"), False, result)
        self.assertEqual(result["error"], YAML11_ADDRESS_ERROR.format("2001:10:20:30:1:2:3:4"))
        self.assertEqual(self.files(), before)
        # The same neighbor with a zero group is stored in its short spelling
        result = run_action(_body("    add-external-peer)"),
                            dict(request, remote_peer="2001:10:20:30:0:0:0:4", local_ip="2001:10:20:30::5/127"), self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertIn("        2001:10:20:30::4:\n", self.host.read_text())

    def test_save_dhcp_relay_refuses_what_the_role_would_render_as_another_type(self):
        # dhcp_relay.j2 renders servers and interfaces as unquoted keys, so a
        # quoted inventory value would still reach the device as a number
        before = self.files()
        relay = {"device": "leaf1", "vrf": "red", "interfaces": ["vlan10"],
                 "servers": ["192.0.2.53"], "upstream": ["vlan4001"]}
        result = run_action(_body('    "save-dhcp-relay")'),
                            dict(relay, servers=["10:0:0:0:0:0:0:1", "192.0.2.53"]), self.ansible_dir)
        self.assertIs(result.get("success"), False, result)
        self.assertEqual(result["error"], YAML11_ADDRESS_ERROR.format("10:0:0:0:0:0:0:1"))
        self.assertEqual(self.files(), before)
        for field, value, name in (("interfaces", ["vlan10", "on"], "on"), ("upstream", ["4001"], "4001"),
                                   ("giaddr", "true", "true"), ("vrf", "null", "null")):
            with self.subTest(field=field):
                result = run_action(_body('    "save-dhcp-relay")'), dict(relay, **{field: value}),
                                    self.ansible_dir)
                self.assert_refused(result, before, name)
        result = run_action(_body('    "save-dhcp-relay")'), relay, self.ansible_dir)
        self.assertTrue(result["success"], result)

    def test_a_dhcp_server_the_old_backend_wrote_unquoted_is_not_reported_as_saved(self):
        # The file holds the number Ansible reads; typing the address again
        # cannot repair it, and the answer says why instead of "saved"
        self.host.write_text(HOST + "dhcp_relay:\n- vrf: red\n  interfaces:\n  - vlan10\n  servers:\n"
                             "  - 10:0:0:0:0:0:0:1\n  - 192.0.2.53\n  upstream:\n  - vlan4001\n")
        before = self.files()
        result = run_action(_body('    "save-dhcp-relay")'),
                            {"device": "leaf1", "index": 0, "vrf": "red", "interfaces": ["vlan10"],
                             "servers": ["10:0:0:0:0:0:0:1", "192.0.2.53"], "upstream": ["vlan4001"]},
                            self.ansible_dir)
        self.assertIs(result.get("success"), False, result)
        self.assertEqual(result["error"], YAML11_ADDRESS_ERROR.format("10:0:0:0:0:0:0:1"))
        self.assertEqual(self.files(), before)
        # Replacing it with a server that reads as an address is saved
        result = run_action(_body('    "save-dhcp-relay")'),
                            {"device": "leaf1", "index": 0, "vrf": "red", "interfaces": ["vlan10"],
                             "servers": ["192.0.2.54", "192.0.2.53"], "upstream": ["vlan4001"]},
                            self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(pyyaml.safe_load(self.host.read_text())["dhcp_relay"][0]["servers"],
                         ["192.0.2.54", "192.0.2.53"])


class ReadTest(_Inventory):
    """A date somebody wrote into the inventory does not break the read actions."""

    def test_get_device(self):
        self.host.write_text(HOST + "installed: 2024-01-02\n")
        result = run_action(_body("get_device() {", QUOTED), None, self.ansible_dir, DEVICE_HOSTNAME="leaf1")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["config"]["installed"], "2024-01-02")
        self.assertEqual(result["config"]["h_name"], "leaf1")

    def test_profile_readers(self):
        self.vlans.write_text(VLAN_PROFILES + "        added: 2024-01-02\n")
        self.ports.write_text(PORT_PROFILES + "    added: 2024-01-02\n")
        self.bgp.write_text(BGP_PROFILES + "    added: 2024-01-02\n")
        result = run_action(_body("get_vlan_profiles() {", QUOTED), None, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["vlan_profiles"]["V10"]["vlans"]["10"]["added"], "2024-01-02")
        result = run_action(_body("get_vlan_report() {", QUOTED), None, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["vlan_profiles"]["V10"]["vlans"]["10"]["added"], "2024-01-02")
        result = run_action(_body("get_port_profiles() {", QUOTED), None, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["port_profiles"]["ACC10"]["added"], "2024-01-02")
        result = run_action(_body("get_fabric_port_state() {", QUOTED), None, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["port_profiles"]["ACC10"]["added"], "2024-01-02")
        result = run_action(_body("get_bgp_profiles() {", QUOTED), None, self.ansible_dir)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["bgp_profiles"]["TENANT"]["added"], "2024-01-02")


class CoverageTest(unittest.TestCase):
    def test_every_inventory_writer_is_guarded(self):
        """A heredoc that builds a ruamel instance and dumps with it guards it
        before it loads anything."""
        position = 0
        checked = 0
        while True:
            start = SCRIPT_TEXT.find("python3 << ", position)
            if start < 0:
                break
            end = SCRIPT_TEXT.index("\nPYTHON\n", start)
            body = SCRIPT_TEXT[start:end]
            position = end
            if "yaml = YAML()" not in body:
                continue
            if "yaml.dump(" not in body and "_atomic_write_many(" not in body:
                continue
            checked += 1
            where = body.splitlines()[0] + " near offset %d" % start
            if body.startswith(QUOTED):
                guard = body.find("\nyaml11_guard(yaml)\n")
            else:
                guard = body.find("\n_nfa_yaml11_guard(yaml)\n")
                # The variable that carries the definition
                self.assertIn("\n$NFA_MODE_FLOOR_DEF\n", body, where)
            self.assertGreater(guard, 0, where + " is not guarded")
            self.assertGreater(body.find("yaml.load("), guard, where + " loads before the guard")
        self.assertGreaterEqual(checked, 31)

    def test_the_shared_definition_calls_the_guard(self):
        shared = _shared_def("NFA_MODE_FLOOR_DEF")
        self.assertIn("def _nfa_yaml11_guard(_yaml):", shared)
        self.assertIn("yaml11_guard(_yaml)", shared.split("def _nfa_yaml11_guard(_yaml):", 1)[1])

    def test_ansible_api_has_no_yaml_writer(self):
        # save-file stores the editor text as it is; a YAML dump added there
        # needs the same guard
        text = (ROOT / "html" / "ansible-api.sh").read_text(encoding="utf-8")
        for marker in ("ruamel", "yaml.dump", "safe_dump"):
            self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
