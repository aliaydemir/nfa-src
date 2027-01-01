#!/usr/bin/env python3
"""What a Fabric action writes means for Ansible what its source meant,
and its checks read what Ansible reads.

An anchored plain yes/no (or base-60 number) is a boolean (a number) for
Ansible and a PlainScalarString for ruamel. Copied into a file with
%YAML 1.1 it was written quoted, as text, and text is true for the role: the
IPv4 unicast of a VRF came out disabled on the device it was assigned to.

A warning class of ruamel that takes more than a message
(MantissaNoDotYAML1_1Warning, for 1e3 under %YAML 1.1) failed the save of
the whole file when it was issued again under the name of that file.

Ansible loads host_vars/<device>/ like a file of that device. The scans
that decide whether an L3VNI is free or a port profile is still used read
those files as well. A VRF that a group_vars file names for a service
(dns.vrf and the like) is in use on every host of that group whose own
file does not set the service.

Of leaf1, leaf1.yml, leaf1.yaml and leaf1.json in host_vars Ansible loads
the first that is there and none of the others, and host_vars/leaf1.dc1 is
the file of the host leaf1.dc1. An inventory entry leaf1:2222 is the host
leaf1 with a port, and a host is in ungrouped exactly when it is in no
group other than all.

The actions' Python is taken verbatim from html/fabric-api.sh.
"""

from __future__ import annotations

import copy
import io
import json
import tempfile
import textwrap
import unittest
import warnings
from pathlib import Path

import yaml as pyyaml
from ruamel.yaml import YAML
from ruamel.yaml.error import MantissaNoDotYAML1_1Warning

from nfa import fabric_transactions as tx
from nfa.fabric_transactions import yaml11_guard
from nfa.test_ansible_yamltyping_actions import QUOTED, _body, run_action


def guarded():
    yaml = YAML()
    yaml.preserve_quotes = True
    return yaml11_guard(yaml)


def dumped(yaml, data):
    stream = io.StringIO()
    yaml.dump(data, stream)
    return stream.getvalue()


SOURCE = textwrap.dedent("""\
    vrfs:
      reviewred:
        l3vni: 50444
        disable_ipv4: &ipv4_flag no
        disable_ipv6: *ipv4_flag
        hold: &hold 1:30
        note: &note 'no'
    """)
TARGET_11 = "%YAML 1.1\n---\nvrfs:\n  default: {}\n"
TARGET_PLAIN = "vrfs:\n  default: {}\n"


class AnchoredPlainScalarTest(unittest.TestCase):
    def copied_into(self, target_text):
        yaml = guarded()
        source = yaml.load(SOURCE)
        target = yaml.load(target_text)
        target["vrfs"]["reviewred"] = copy.deepcopy(source["vrfs"]["reviewred"])
        return dumped(yaml, target)

    def test_a_copy_into_a_yaml11_file_reads_as_its_source_does(self):
        written = self.copied_into(TARGET_11)
        was = pyyaml.safe_load(SOURCE)["vrfs"]["reviewred"]
        now = pyyaml.safe_load(written)["vrfs"]["reviewred"]
        self.assertIs(was["disable_ipv4"], False)
        self.assertEqual(now, was, written)
        self.assertIs(now["disable_ipv4"], False, written)
        self.assertIs(now["disable_ipv6"], False, written)
        self.assertEqual(now["hold"], 90, written)

    def test_text_written_in_quotes_stays_text(self):
        written = self.copied_into(TARGET_11)
        self.assertEqual(pyyaml.safe_load(written)["vrfs"]["reviewred"]["note"], "no", written)

    def test_the_anchor_and_its_alias_are_kept(self):
        written = self.copied_into(TARGET_11)
        self.assertIn("disable_ipv4: &ipv4_flag ", written)
        self.assertIn("disable_ipv6: *ipv4_flag\n", written)
        self.assertIn("hold: &hold 90\n", written)

    def test_a_copy_into_a_file_without_a_directive_is_left_as_written(self):
        written = self.copied_into(TARGET_PLAIN)
        self.assertIn("disable_ipv4: &ipv4_flag no\n", written)
        self.assertIn("disable_ipv6: *ipv4_flag\n", written)
        self.assertEqual(pyyaml.safe_load(written)["vrfs"]["reviewred"],
                         pyyaml.safe_load(SOURCE)["vrfs"]["reviewred"])

    def test_a_save_without_a_change_is_byte_identical(self):
        yaml = guarded()
        self.assertEqual(dumped(yaml, yaml.load(SOURCE)), SOURCE)

    def test_a_second_dump_of_the_same_document_is_the_same(self):
        yaml = guarded()
        source = yaml.load(SOURCE)
        target = yaml.load(TARGET_11)
        target["vrfs"]["reviewred"] = copy.deepcopy(source["vrfs"]["reviewred"])
        self.assertEqual(dumped(yaml, target), dumped(yaml, target))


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
        (self.inventory / "inventory.ini").write_text(
            "[leaf]\nleaf1 ansible_host=192.0.2.11\nleaf2 ansible_host=192.0.2.12\n")

    def host(self, name, text, suffix=".yaml"):
        path = self.host_vars / (name + suffix)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))
        return path


class AssignVrfTest(_Inventory):
    def test_the_assigned_vrf_keeps_what_ansible_reads_of_an_anchored_flag(self):
        source = self.host("leaf1", """\
            h_name: leaf1
            vrfs:
              default: {}
              reviewred:
                l3vni: 50444
                disable_ipv4: &ipv4_flag no
            """)
        target = self.host_vars / "leaf2.yaml"
        target.write_text("%YAML 1.1\n---\nh_name: leaf2\nvrfs:\n  default: {}\n")
        result = run_action(_body("assign_vrfs() {"),
                            {"device": "leaf2", "vrfs": ["reviewred"]}, self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        was = pyyaml.safe_load(source.read_text())["vrfs"]["reviewred"]
        now = pyyaml.safe_load(target.read_text())["vrfs"]["reviewred"]
        self.assertIs(was["disable_ipv4"], False)
        self.assertIs(now["disable_ipv4"], False, target.read_text())
        self.assertEqual(now["l3vni"], 50444)
        self.assertTrue(target.read_text().startswith("%YAML 1.1\n---\n"))


class WarningOfRuamelTest(_Inventory):
    def test_a_warning_class_with_more_arguments_is_issued_again(self):
        yaml = guarded()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            document = yaml.load("%YAML 1.1\n---\na: 1e3\n")
        self.assertEqual([item.category for item in caught], [MantissaNoDotYAML1_1Warning])
        self.assertIn('"1e3"', str(caught[0].message))
        self.assertIn("a", document)

    def test_a_warning_that_names_the_text_names_the_file_instead(self):
        class Stream:
            name = "/inventory/host_vars/leaf1.yaml"

        for category in (UserWarning, MantissaNoDotYAML1_1Warning):
            with self.subTest(category=category.__name__):
                made = tx._warning_of(category, 'in "<unicode string>", line 3')
                record = warnings.WarningMessage(made, category, "ruamel.py", 7)
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    tx._warn_again(record, Stream())
                self.assertEqual(len(caught), 1)
                self.assertIsInstance(caught[0].message, category)
                self.assertEqual(str(caught[0].message),
                                 'in "/inventory/host_vars/leaf1.yaml", line 3')

    def test_another_port_of_a_file_with_such_a_value_can_be_edited(self):
        path = self.host_vars / "leaf1.yaml"
        path.write_text(textwrap.dedent("""\
            %YAML 1.1
            ---
            h_name: leaf1
            interfaces:
              swp1:
                description: to_srv1
              swp4:
                description: 1e3
            """))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", MantissaNoDotYAML1_1Warning)
            result = run_action(_body("    update-interface)"),
                                {"device": "leaf1", "interface_name": "swp1",
                                 "interface_type": "l2", "description": "to_srv2"},
                                self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        written = path.read_text()
        self.assertIn("    description: to_srv2\n", written)
        self.assertIn("  swp4:\n    description: 1e3\n", written)
        data = pyyaml.safe_load(written)["interfaces"]
        self.assertEqual(data["swp4"]["description"], "1e3")
        self.assertEqual(data["swp1"]["description"], "to_srv2")


class HostDirectoryTest(_Inventory):
    """host_vars/leaf1/ holds what the checks of another device must see."""

    def setUp(self):
        super().setUp()
        self.host("leaf1/vrfs", """\
            vrfs:
              default: {}
              red:
                l3vni: 10001
            """, ".yml")
        self.leaf2 = self.host("leaf2", """\
            h_name: leaf2
            vrfs:
              default: {}
            """)

    def test_create_vrf_refuses_an_l3vni_that_a_host_directory_uses(self):
        before = self.leaf2.read_text()
        result = run_action(_body("create_vrf() {"),
                            {"device": "leaf2", "vrf_name": "green", "l3vni": 10001},
                            self.ansible_dir)
        self.assertFalse(result.get("success"), result)
        self.assertIn("10001", result["error"])
        self.assertIn("red", result["error"])
        self.assertEqual(self.leaf2.read_text(), before)

    def test_bulk_create_refuses_it_as_well(self):
        before = self.leaf2.read_text()
        result = run_action(_body("create_vrf_bulk() {"),
                            {"devices": ["leaf2"], "vrf_name": "green", "l3vni": 10001},
                            self.ansible_dir)
        self.assertFalse(result.get("success"), result)
        self.assertIn("10001", json.dumps(result))
        self.assertEqual(self.leaf2.read_text(), before)

    def test_a_free_l3vni_is_created(self):
        result = run_action(_body("create_vrf() {"),
                            {"device": "leaf2", "vrf_name": "green", "l3vni": 10002},
                            self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(pyyaml.safe_load(self.leaf2.read_text())["vrfs"]["green"]["l3vni"], 10002)


class FilesAnsibleLoadsTest(_Inventory):
    """A name without an extension and .json are loaded like .yml; a hidden
    file, a backup and a directory with an extension are not."""

    VRF = "vrfs:\n  default: {}\n  red:\n    l3vni: 10001\n"

    def setUp(self):
        super().setUp()
        self.leaf2 = self.host("leaf2", """\
            h_name: leaf2
            vrfs:
              default: {}
            """)

    def create(self, bulk=False):
        if bulk:
            return run_action(_body("create_vrf_bulk() {"),
                              {"devices": ["leaf2"], "vrf_name": "green", "l3vni": 10001},
                              self.ansible_dir)
        return run_action(_body("create_vrf() {"),
                          {"device": "leaf2", "vrf_name": "green", "l3vni": 10001}, self.ansible_dir)

    def test_an_l3vni_is_seen_in_every_file_ansible_loads(self):
        loaded = {
            "leaf1/vrfs": self.VRF,
            "leaf1/vrfs.json": json.dumps({"vrfs": {"default": {}, "red": {"l3vni": 10001}}}),
            "leaf1/sub/vrfs.yaml": self.VRF,
            "leaf1": self.VRF,
            "leaf1.json": json.dumps({"vrfs": {"red": {"l3vni": 10001}}}),
        }
        for name, text in loaded.items():
            for bulk in (False, True):
                with self.subTest(file=name, bulk=bulk):
                    path = self.host_vars / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text)
                    before = self.leaf2.read_text()
                    try:
                        result = self.create(bulk)
                        self.assertFalse(result.get("success"), result)
                        self.assertIn("10001", json.dumps(result))
                        self.assertEqual(self.leaf2.read_text(), before)
                    finally:
                        path.unlink()
                        for parent in (path.parent, path.parent.parent):
                            if parent != self.host_vars and parent.is_dir() and not any(parent.iterdir()):
                                parent.rmdir()

    def test_the_yml_of_a_device_that_has_a_yaml_as_well_counts(self):
        # Ansible loads leaf1.yml and not leaf1.yaml, which is the one NFA edits.
        self.host("leaf1", "h_name: leaf1\nvrfs:\n  default: {}\n")
        self.host("leaf1", self.VRF, ".yml")
        for bulk in (False, True):
            with self.subTest(bulk=bulk):
                before = self.leaf2.read_text()
                result = self.create(bulk)
                self.assertFalse(result.get("success"), result)
                answer = json.dumps(result)
                for part in ("10001", "red", "leaf1"):
                    self.assertIn(part, answer)
                self.assertEqual(self.leaf2.read_text(), before)

    def test_a_port_profile_named_in_such_a_yml_is_not_deleted(self):
        profiles = self.group_all / "sw_port_profiles.yaml"
        profiles.write_text("sw_port_profiles:\n  ACCESS_RACK1:\n    sw_port_mode: access\n"
                            "    access_vlan: 10\n")
        self.host("leaf1", "h_name: leaf1\n")
        self.host("leaf1", "interfaces:\n  swp1:\n    sw_port_profile: ACCESS_RACK1\n", ".yml")
        result = run_action(_body("delete_port_profile() {"),
                            {"profile_name": "ACCESS_RACK1"}, self.ansible_dir)
        self.assertFalse(result.get("success"), result)
        self.assertIn("leaf1", json.dumps(result))
        self.assertIn("ACCESS_RACK1", profiles.read_text())

    def test_an_l2vni_of_such_a_yml_is_taken(self):
        (self.group_all / "vlan_profiles.yaml").write_text("vlan_profiles: {}\n")
        self.host("leaf1", "h_name: leaf1\n")
        self.host("leaf1", "vlan_unique:\n  g1:\n    vlans:\n      2000:\n        l2vni: 123456\n", ".yml")
        result = run_action(_body("create_vlan() {"),
                            {"profile_name": "P1", "vlan_id": 301, "l2vni": 123456}, self.ansible_dir)
        self.assertFalse(result.get("success"), result)
        self.assertIn("L2VNI 123456 is already used by VLAN 2000 (leaf1 vlan_unique.g1)", result["error"])

    def test_what_ansible_does_not_load_does_not_count(self):
        for name in ("leaf1/.vrfs.yml", "leaf1/vrfs.yml~", "leaf1/old.d/vrfs.yml", "leaf1/vrfs.txt"):
            with self.subTest(file=name):
                path = self.host_vars / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(self.VRF)
                self.leaf2.write_text("h_name: leaf2\nvrfs:\n  default: {}\n")
                result = self.create()
                self.assertTrue(result.get("success"), result)
                path.unlink()

    def test_a_file_ansible_does_not_load_for_its_host_takes_no_l3vni(self):
        # ansible-inventory: next to leaf1.yaml, leaf1.yml or leaf1/ the file
        # leaf1.json is not loaded, so leaf1 has no VRF red and 10001 is free.
        (self.group_all / "bgp_profiles.yaml").write_text("bgp_profiles:\n  OVERLAY_LEAF: {}\n")
        unloaded = self.host_vars / "leaf1.json"
        unloaded.write_text(json.dumps({"vrfs": {"default": {}, "red": {"l3vni": 10001}}}))
        for name in ("leaf1.yaml", "leaf1.yml", "leaf1/main.yml"):
            for bulk in (False, True):
                with self.subTest(loaded=name, bulk=bulk):
                    path = self.host_vars / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("h_name: leaf1\nvrfs:\n  default: {}\n")
                    self.leaf2.write_text("h_name: leaf2\nvrfs:\n  default: {}\n")
                    try:
                        result = self.create(bulk)
                        self.assertTrue(result.get("success"), result)
                        self.assertEqual(
                            pyyaml.safe_load(self.leaf2.read_text())["vrfs"]["green"]["l3vni"], 10001)
                    finally:
                        path.unlink()
                        if path.parent != self.host_vars:
                            path.parent.rmdir()

    def test_such_a_file_does_not_fix_the_l3vni_of_its_vrf_either(self):
        self.host("leaf1", "h_name: leaf1\nvrfs:\n  default: {}\n")
        (self.host_vars / "leaf1.json").write_text(json.dumps({"vrfs": {"red": {"l3vni": 10001}}}))
        result = run_action(_body("create_vrf() {"),
                            {"device": "leaf2", "vrf_name": "red", "l3vni": 20001}, self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(pyyaml.safe_load(self.leaf2.read_text())["vrfs"]["red"]["l3vni"], 20001)

    def test_such_a_file_that_cannot_be_read_does_not_block(self):
        self.host("leaf1", "h_name: leaf1\nvrfs:\n  default: {}\n")
        (self.host_vars / "leaf1.json").write_text("{vrfs: [\n")
        self.assertTrue(self.create().get("success"))

    def test_the_file_nfa_edits_counts_whichever_file_ansible_loads(self):
        # Ansible loads leaf1.yml or leaf1/ and not leaf1.yaml. NFA shows and
        # edits leaf1.yaml, so the L3VNI its pages show for leaf1 stays taken.
        self.host("leaf1", self.VRF)
        for name in ("leaf1.yml", "leaf1/main.yml"):
            for bulk in (False, True):
                with self.subTest(loaded=name, bulk=bulk):
                    path = self.host_vars / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("h_name: leaf1\nvrfs:\n  default: {}\n")
                    before = self.leaf2.read_text()
                    try:
                        result = self.create(bulk)
                        self.assertFalse(result.get("success"), result)
                        answer = json.dumps(result)
                        for part in ("10001", "red", "leaf1"):
                            self.assertIn(part, answer)
                        self.assertEqual(self.leaf2.read_text(), before)
                    finally:
                        path.unlink()
                        if path.parent != self.host_vars:
                            path.parent.rmdir()

    def test_the_file_of_a_host_with_a_dot_in_its_name_counts(self):
        # ansible-inventory: host_vars/leaf1.dc1 is the file without an
        # extension of the host leaf1.dc1, which has its VRF red.
        (self.host_vars / "leaf1.dc1").write_text(self.VRF)
        for entry in ("leaf1.dc1 ansible_host=192.0.2.13", "leaf1.dc1:2222 ansible_host=192.0.2.13",
                      "leaf1.dc1\nleaf[3:4]"):
            for bulk in (False, True):
                with self.subTest(entry=entry, bulk=bulk):
                    (self.inventory / "inventory.ini").write_text(
                        "[leaf]\nleaf2 ansible_host=192.0.2.12\n" + entry + "\n")
                    before = self.leaf2.read_text()
                    result = self.create(bulk)
                    self.assertFalse(result.get("success"), result)
                    answer = json.dumps(result)
                    for part in ("10001", "red", "leaf1.dc1"):
                        self.assertIn(part, answer)
                    self.assertEqual(self.leaf2.read_text(), before)

    def test_a_file_with_another_extension_that_names_no_host_does_not_count(self):
        # Ansible loads host_vars/<name> for a host of that name alone: a
        # copy or a note with an extension it does not read reaches no device.
        for name in ("leaf1.bak", "leaf1.yaml.orig", "README.md", "leaf9.dc1"):
            with self.subTest(file=name):
                path = self.host_vars / name
                path.write_text(self.VRF)
                self.leaf2.write_text("h_name: leaf2\nvrfs:\n  default: {}\n")
                result = self.create()
                self.assertTrue(result.get("success"), result)
                path.unlink()

    def test_a_dotted_host_in_a_range_or_quotes_keeps_its_vni_and_port_profile(self):
        ini = self.inventory / "inventory.ini"
        profiles = self.group_all / "sw_port_profiles.yaml"
        profiles.write_text("sw_port_profiles:\n  ACCESS_RACK1:\n    sw_port_mode: access\n    access_vlan: 10\n")
        (self.host_vars / "leaf01.dc1").write_text(
            self.VRF + "interfaces:\n  swp1:\n    sw_port_profile: ACCESS_RACK1\n")
        before = (self.leaf2.read_bytes(), profiles.read_bytes())
        for entry in ("leaf[01:02].dc1", '"leaf01.dc1"', "'leaf01.dc1':2222",
                      "leaf[01:05:2].dc[1:2]:2222", "leaf01.d[a:d][:2]"):
            ini.write_text("[leaf]\nleaf2\n" + entry + " ansible_user=ops\n")
            with self.subTest(entry=entry):
                for bulk in (False, True):
                    result = self.create(bulk)
                    self.assertFalse(result.get("success"), result)
                    self.assertIn("leaf01.dc1", result["error"])
                result = run_action(_body("delete_port_profile() {"),
                                    {"profile_name": "ACCESS_RACK1"}, self.ansible_dir)
                self.assertEqual(result["in_use"], [{"device": "leaf01.dc1", "port": "swp1"}])
                self.assertEqual((self.leaf2.read_bytes(), profiles.read_bytes()), before)

    def test_a_host_outside_the_range_and_a_backup_do_not_count(self):
        (self.inventory / "inventory.ini").write_text("[leaf]\nleaf2\nleaf[01:05:2].dc1\n")
        for name in ("leaf02.dc1", "leaf01.dc1.bak", "leaf1.dc1", "leaf07.dc1"):
            (self.host_vars / name).write_text(self.VRF)
        self.assertTrue(self.create()["success"])

    def test_descending_hosts_literal_hash_and_dotted_groups_keep_referenced_objects(self):
        ini = self.inventory / "inventory.ini"
        profiles = self.group_all / "sw_port_profiles.yaml"
        profiles.write_text("sw_port_profiles:\n  ACCESS_RACK1:\n    sw_port_mode: access\n    access_vlan: 10\n")
        for entry, folder, name in (
            ("leaf[04:00:-1].dc1", "host_vars", "leaf03.dc1"),
            ("leaf[20:1:-3].dc1:2222", "host_vars", "leaf17.dc1"),
            ('"leaf#01.dc1" # primary', "host_vars", "leaf#01.dc1"),
            ("[leaf.dc1] # rack group\nleaf01", "group_vars", "leaf.dc1"),
            ("[leaf.dc1]\nleaf01", "group_vars", "leaf.dc1.yaml"),
        ):
            with self.subTest(entry=entry, name=name):
                ini.write_text("[leaf]\nleaf2\n" + entry + "\n")
                path = self.inventory / folder / name
                path.write_text(self.VRF + "interfaces:\n  swp1:\n    sw_port_profile: ACCESS_RACK1\n")
                original = self.leaf2.read_bytes(), profiles.read_bytes()
                try:
                    for bulk in (False, True):
                        result = self.create(bulk)
                        self.assertFalse(result.get("success"), result)
                        self.assertIn(name, result["error"])
                    result = run_action(_body("delete_port_profile() {"),
                                        {"profile_name": "ACCESS_RACK1"}, self.ansible_dir)
                    self.assertFalse(result.get("success"), result)
                    self.assertIn("swp1", json.dumps(result))
                    self.assertEqual((self.leaf2.read_bytes(), profiles.read_bytes()), original)
                finally:
                    path.unlink()

    def test_dotted_group_and_descending_range_skip_unrelated_files(self):
        (self.inventory / "inventory.ini").write_text("[leaf.dc1]\nleaf2\nleaf[20:1:-3].dc1\n")
        (self.host_vars / "leaf19.dc1").write_text(self.VRF)
        (self.inventory / "group_vars" / "leaf.dc1.bak").write_text(self.VRF)
        self.assertTrue(self.create()["success"])

    def test_a_port_profile_named_in_the_file_of_a_host_with_a_dot_is_not_deleted(self):
        profiles = self.group_all / "sw_port_profiles.yaml"
        profiles.write_text("sw_port_profiles:\n  ACCESS_RACK1:\n    sw_port_mode: access\n"
                            "    access_vlan: 10\n")
        ini = self.inventory / "inventory.ini"
        ini.write_text(ini.read_text() + "leaf1.dc1 ansible_host=192.0.2.13\n")
        (self.host_vars / "leaf1.dc1").write_text(
            "interfaces:\n  swp1:\n    sw_port_profile: ACCESS_RACK1\n")
        result = run_action(_body("delete_port_profile() {"),
                            {"profile_name": "ACCESS_RACK1"}, self.ansible_dir)
        self.assertFalse(result.get("success"), result)
        self.assertIn("leaf1.dc1", json.dumps(result))
        self.assertIn("ACCESS_RACK1", profiles.read_text())

    def test_a_port_profile_named_in_a_file_without_an_extension_is_not_deleted(self):
        profiles = self.group_all / "sw_port_profiles.yaml"
        profiles.write_text("sw_port_profiles:\n  ACCESS_RACK1:\n    sw_port_mode: access\n"
                            "    access_vlan: 10\n")
        (self.host_vars / "leaf1").mkdir()
        (self.host_vars / "leaf1" / "ports").write_text(
            "interfaces:\n  swp1:\n    sw_port_profile: ACCESS_RACK1\n")
        result = run_action(_body("delete_port_profile() {"),
                            {"profile_name": "ACCESS_RACK1"}, self.ansible_dir)
        self.assertFalse(result.get("success"), result)
        self.assertIn("leaf1", json.dumps(result))
        self.assertIn("ACCESS_RACK1", profiles.read_text())


class PortProfileOfAHostDirectoryTest(_Inventory):
    def setUp(self):
        super().setUp()
        self.profiles = self.group_all / "sw_port_profiles.yaml"
        self.profiles.write_text(textwrap.dedent("""\
            sw_port_profiles:
              ACCESS_RACK1:
                sw_port_mode: access
                access_vlan: 10
              OTHER:
                sw_port_mode: access
                access_vlan: 20
            """))
        self.ports = self.host("leaf1/ports", """\
            interfaces:
              swp1:
                sw_port_profile: ACCESS_RACK1
            """, ".yml")

    def test_a_profile_a_host_directory_names_is_not_deleted(self):
        result = run_action(_body("delete_port_profile() {"),
                            {"profile_name": "ACCESS_RACK1"}, self.ansible_dir)
        self.assertFalse(result.get("success"), result)
        self.assertIn("leaf1", json.dumps(result))
        self.assertIn("ACCESS_RACK1", pyyaml.safe_load(self.profiles.read_text())["sw_port_profiles"])
        self.assertIn("sw_port_profile: ACCESS_RACK1", self.ports.read_text())

    def test_it_is_deleted_once_nothing_names_it(self):
        self.ports.write_text("interfaces:\n  swp1:\n    sw_port_profile: OTHER\n")
        result = run_action(_body("delete_port_profile() {"),
                            {"profile_name": "ACCESS_RACK1"}, self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(list(pyyaml.safe_load(self.profiles.read_text())["sw_port_profiles"]), ["OTHER"])


class InheritedVrfReferenceTest(_Inventory):
    def setUp(self):
        super().setUp()
        (self.inventory / "inventory.ini").write_text(textwrap.dedent("""\
            [leaf]
            leaf1 ansible_host=192.0.2.11
            leaf2 ansible_host=192.0.2.12

            [spine]
            spine1 ansible_host=192.0.2.21

            [fabric:children]
            leaf
            spine
            """))
        self.leaf1 = self.host("leaf1", """\
            h_name: leaf1
            vrfs:
              default: {}
              RED:
                l3vni: 4001
            """)

    def group(self, name, text):
        path = self.inventory / "group_vars" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))
        return path

    def remove(self):
        return run_action(_body("unassign_vrf() {"), {"device": "leaf1", "vrf": "RED"},
                          self.ansible_dir)

    def test_a_vrf_the_dns_of_all_uses_is_not_removed(self):
        self.group("all/dns.yaml", "dns:\n  vrf: RED\n  servers: [192.0.2.53]\n")
        before = self.leaf1.read_text()
        for action, post in (("unassign_vrf() {", {"device": "leaf1", "vrf": "RED"}),
                             ("delete_vrf_global() {", {"vrf_name": "RED"})):
            with self.subTest(action=action):
                result = run_action(_body(action), post, self.ansible_dir)
                self.assertFalse(result.get("success"), result)
                answer = json.dumps(result)
                for part in ("leaf1", "dns.vrf", "RED", "group_vars/all/dns.yaml"):
                    self.assertIn(part, answer)
                self.assertEqual(self.leaf1.read_text(), before)

    def test_a_group_the_device_is_a_child_member_of_counts(self):
        self.group("fabric.yml", "ntp:\n  vrf: RED\n")
        result = self.remove()
        self.assertFalse(result.get("success"), result)
        self.assertIn("ntp.vrf", json.dumps(result))

    def test_the_setting_of_the_device_itself_is_the_one_in_effect(self):
        self.group("all/dns.yaml", "dns:\n  vrf: RED\n  servers: [192.0.2.53]\n")
        self.leaf1.write_text(self.leaf1.read_text() + "dns:\n  vrf: mgmt\n")
        result = self.remove()
        self.assertTrue(result.get("success"), result)
        self.assertNotIn("RED", pyyaml.safe_load(self.leaf1.read_text())["vrfs"])

    def test_a_group_file_without_an_extension_counts(self):
        self.group("all/dns", "dns:\n  vrf: RED\n")
        result = self.remove()
        self.assertFalse(result.get("success"), result)
        self.assertIn("group_vars/all/dns", json.dumps(result))

    def test_the_deeper_group_is_the_one_in_effect(self):
        # Ansible: leaf (depth 1) over all (depth 0), and a child over its parent.
        self.group("all/dns.yaml", "dns:\n  vrf: RED\n")
        self.group("leaf/dns.yaml", "dns:\n  vrf: default\n")
        result = self.remove()
        self.assertTrue(result.get("success"), result)

    def test_the_deeper_group_that_names_the_vrf_counts(self):
        self.group("all/dns.yaml", "dns:\n  vrf: default\n")
        self.group("leaf/dns.yaml", "dns:\n  vrf: RED\n")
        result = self.remove()
        self.assertFalse(result.get("success"), result)
        self.assertIn("group_vars/leaf/dns.yaml", json.dumps(result))

    def test_a_child_group_is_over_its_parent(self):
        self.group("fabric.yml", "ntp:\n  vrf: RED\n")
        self.group("leaf.yml", "ntp:\n  vrf: mgmt\n")
        result = self.remove()
        self.assertTrue(result.get("success"), result)

    def test_a_group_the_device_is_not_in_does_not_count(self):
        self.group("spine/dns.yaml", "dns:\n  vrf: RED\n")
        result = self.remove()
        self.assertTrue(result.get("success"), result)

    def test_a_group_the_inventory_does_not_declare_does_not_count(self):
        self.group("border/dns.yaml", "dns:\n  vrf: RED\n")
        result = self.remove()
        self.assertTrue(result.get("success"), result)

    def test_a_line_that_cannot_be_read_makes_every_group_count(self):
        before = (self.inventory / "inventory.ini").read_text()
        # A range of hosts can be read: leaf1 is none of the spines, and in the last one it is
        for line, removed in (('"spine1', False), ('"spine1"', True), ("spine[1:2]:22", True), ("spine[1:2]\nleaf[1:4:3]", False)):
            with self.subTest(line):
                self.setUp()
                self.group("spine/dns.yaml", "dns:\n  vrf: RED\n")
                (self.inventory / "inventory.ini").write_text(before.replace("spine1 ansible_host=192.0.2.21", line))
                result = self.remove()
                self.assertEqual(bool(result.get("success")), removed, result)

    def test_a_host_entry_with_a_port_is_the_host_without_the_port(self):
        # ansible-inventory: leaf1:2222 is the host leaf1 with ansible_port
        # 2222. It is in leaf, as the plain entry is, and has its dns.vrf RED.
        self.group("leaf/dns.yaml", "dns:\n  vrf: RED\n")
        ini = self.inventory / "inventory.ini"
        plain = ini.read_text()
        before = self.leaf1.read_text()
        for entry in ("leaf1 ansible_host", "leaf1:2222 ansible_host"):
            ini.write_text(plain.replace("leaf1 ansible_host", entry))
            for action, post in (("unassign_vrf() {", {"device": "leaf1", "vrf": "RED"}),
                                 ("delete_vrf_global() {", {"vrf_name": "RED"})):
                with self.subTest(entry=entry, action=action):
                    result = run_action(_body(action), post, self.ansible_dir)
                    self.assertFalse(result.get("success"), result)
                    self.assertIn("dns.vrf (group_vars/leaf/dns.yaml)", json.dumps(result))
                    self.assertEqual(self.leaf1.read_text(), before)

    def test_only_digits_behind_one_colon_are_a_port(self):
        # ansible-inventory: leaf1:abc and leaf1:22:33 are hosts of that name.
        ini = self.inventory / "inventory.ini"
        ini.write_text(ini.read_text().replace("spine1 ansible_host=192.0.2.21",
                                               "leaf1:abc\nleaf1:22:33"))
        self.group("spine/dns.yaml", "dns:\n  vrf: RED\n")
        self.assertTrue(self.remove().get("success"))

    def test_a_host_name_ansible_reads_as_a_shell_does_makes_every_group_count(self):
        # ansible-inventory: each of these entries is the host leaf1, in leaf.
        self.group("leaf/dns.yaml", "dns:\n  vrf: RED\n")
        before = self.leaf1.read_text()
        for entry in ('"leaf1"', "'leaf1'", "leaf1#spare", "lea\\f1"):
            with self.subTest(entry=entry):
                (self.inventory / "inventory.ini").write_text(
                    "[leaf]\n" + entry + " ansible_host=192.0.2.11\n\n[spine]\nspine1\n")
                result = self.remove()
                self.assertFalse(result.get("success"), result)
                self.assertIn("group_vars/leaf/dns.yaml", json.dumps(result))
                self.assertEqual(self.leaf1.read_text(), before)

    def test_an_inventory_that_is_no_ini_file_makes_every_group_count(self):
        # ansible-inventory reads a YAML inventory in a file named hosts:
        # leaf1 is in leaf and has its dns.vrf RED. A line of it (leaf1:) is
        # no host entry of an INI inventory.
        (self.inventory / "inventory.ini").unlink()
        (self.inventory / "hosts").write_text(textwrap.dedent("""\
            all:
              children:
                leaf:
                  hosts:
                    leaf1:
                      ansible_host: 192.0.2.11
            """))
        self.group("leaf/dns.yaml", "dns:\n  vrf: RED\n")
        before = self.leaf1.read_text()
        result = self.remove()
        self.assertFalse(result.get("success"), result)
        self.assertIn("group_vars/leaf/dns.yaml", json.dumps(result))
        self.assertEqual(self.leaf1.read_text(), before)

    def test_a_host_before_the_first_section_is_in_ungrouped(self):
        (self.inventory / "inventory.ini").write_text(
            "leaf1 ansible_host=192.0.2.11\n\n[spine]\nspine1 ansible_host=192.0.2.21\n")
        self.group("ungrouped.yml", "dns:\n  vrf: RED\n")
        result = self.remove()
        self.assertFalse(result.get("success"), result)
        self.assertIn("dns.vrf (group_vars/ungrouped.yml)", json.dumps(result))

    def test_a_host_listed_under_all_alone_is_in_ungrouped(self):
        # ansible-inventory: leaf1 is in ungrouped and has its dns.vrf RED.
        (self.inventory / "inventory.ini").write_text(
            "[all]\nleaf1 ansible_host=192.0.2.11\n\n[spine]\nspine1 ansible_host=192.0.2.21\n")
        self.group("ungrouped.yml", "dns:\n  vrf: RED\n")
        before = self.leaf1.read_text()
        for action, post in (("unassign_vrf() {", {"device": "leaf1", "vrf": "RED"}),
                             ("delete_vrf_global() {", {"vrf_name": "RED"})):
            with self.subTest(action=action):
                result = run_action(_body(action), post, self.ansible_dir)
                self.assertFalse(result.get("success"), result)
                self.assertIn("dns.vrf (group_vars/ungrouped.yml)", json.dumps(result))
                self.assertEqual(self.leaf1.read_text(), before)

    def listed_before_the_first_section_and_under_leaf(self):
        (self.inventory / "inventory.ini").write_text(
            "leaf1 ansible_host=192.0.2.11\n\n[leaf]\nleaf1\n")

    def test_a_host_of_a_group_is_not_in_ungrouped(self):
        # ansible-inventory: leaf1 is in leaf alone and has its dns.vrf RED.
        # As a member of ungrouped too, that group would be the last by name.
        self.listed_before_the_first_section_and_under_leaf()
        self.group("leaf.yml", "dns:\n  vrf: RED\n")
        self.group("ungrouped.yml", "dns:\n  vrf: default\n")
        before = self.leaf1.read_text()
        result = self.remove()
        self.assertFalse(result.get("success"), result)
        self.assertIn("dns.vrf (group_vars/leaf.yml)", json.dumps(result))
        self.assertEqual(self.leaf1.read_text(), before)

    def test_what_ungrouped_sets_does_not_reach_a_host_of_a_group(self):
        self.listed_before_the_first_section_and_under_leaf()
        self.group("ungrouped.yml", "ntp:\n  vrf: RED\n")
        self.assertTrue(self.remove().get("success"))

    def two_groups(self, extra=""):
        (self.inventory / "inventory.ini").write_text(
            "[alpha]\nleaf1\n\n[zeta]\nleaf1\n" + extra)
        self.group("alpha.yml", "dns:\n  vrf: RED\n")
        self.group("zeta.yml", "dns:\n  vrf: default\n")

    def test_among_groups_of_one_depth_the_last_by_name_is_in_effect(self):
        self.two_groups()
        self.assertTrue(self.remove().get("success"))

    def test_the_group_priority_of_the_inventory_is_over_the_name(self):
        # ansible-inventory: leaf1 has dns.vrf RED, from alpha.
        for line in ("ansible_group_priority=10", "ansible_group_priority = 10",
                     'ansible_group_priority="10"'):
            with self.subTest(line=line):
                self.two_groups("\n[alpha:vars]\n%s\n" % line)
                before = self.leaf1.read_text()
                result = self.remove()
                self.assertFalse(result.get("success"), result)
                self.assertIn("dns.vrf (group_vars/alpha.yml)", json.dumps(result))
                self.assertEqual(self.leaf1.read_text(), before)

    def test_the_higher_priority_decides(self):
        self.two_groups("\n[alpha:vars]\nansible_group_priority=10\n"
                        "\n[zeta:vars]\nansible_group_priority=20\n")
        self.assertTrue(self.remove().get("success"))

    def test_a_priority_set_in_a_group_file_orders_nothing(self):
        self.two_groups()
        self.group("alpha.yml", "ansible_group_priority: 10\ndns:\n  vrf: RED\n")
        self.assertTrue(self.remove().get("success"))

    def test_the_depth_is_over_the_priority(self):
        (self.inventory / "inventory.ini").write_text(
            "[sub]\nleaf1\n\n[top:children]\nsub\n\n[top:vars]\nansible_group_priority=10\n")
        self.group("top.yml", "dns:\n  vrf: RED\n")
        self.group("sub.yml", "dns:\n  vrf: default\n")
        self.assertTrue(self.remove().get("success"))

    def test_a_priority_that_is_no_number_makes_every_group_count(self):
        self.two_groups("\n[zeta:vars]\nansible_group_priority=high\n")
        result = self.remove()
        self.assertFalse(result.get("success"), result)
        self.assertIn("group_vars/alpha.yml", json.dumps(result))

    def test_the_last_file_of_a_group_that_sets_a_variable_is_in_effect(self):
        # ansible-inventory: 99-local.yml is loaded after 10-defaults.yml
        self.group("all/10-defaults.yml", "dns:\n  vrf: RED\nntp:\n  vrf: mgmt\n")
        self.group("all/99-local.yml", "dns:\n  vrf: default\n")
        self.assertTrue(self.remove().get("success"))

    def test_the_last_file_that_names_the_vrf_counts(self):
        self.group("all/10-defaults.yml", "dns:\n  vrf: default\n")
        self.group("all/99-local.yml", "dns:\n  vrf: RED\n")
        result = self.remove()
        self.assertFalse(result.get("success"), result)
        self.assertIn("dns.vrf (group_vars/all/99-local.yml)", json.dumps(result))

    def test_a_variable_only_the_first_file_sets_stays_in_effect(self):
        self.group("all/10-defaults.yml", "dns:\n  vrf: RED\n")
        self.group("all/99-local.yml", "ntp:\n  vrf: mgmt\n")
        result = self.remove()
        self.assertFalse(result.get("success"), result)
        self.assertIn("dns.vrf (group_vars/all/10-defaults.yml)", json.dumps(result))

    def test_a_directory_is_loaded_where_its_name_sorts(self):
        # Ansible reads the directory a before the file a.yml: a.yml is the later one.
        self.group("all/a/z.yml", "dns:\n  vrf: default\n")
        self.group("all/a.yml", "dns:\n  vrf: RED\n")
        result = self.remove()
        self.assertFalse(result.get("success"), result)
        self.assertIn("group_vars/all/a.yml", json.dumps(result))

    def test_a_group_file_beside_the_directory_of_the_group_is_not_loaded(self):
        # Ansible stops at group_vars/all/ and never reads group_vars/all.yml.
        self.group("all.yml", "dns:\n  vrf: RED\n")
        self.group("all/other.yml", "ntp:\n  vrf: mgmt\n")
        self.assertTrue(self.remove().get("success"))


class ListDevicesTest(_Inventory):
    def test_extended_yaml_matches_collector_scalar_conversion(self):
        path = self.inventory / "devices.yaml"
        path.write_text("devices:\n  192.0.2.1: {hostname: 0, role: 42}\n  192.0.2.2: leaf2 @leaf\n")
        result = run_action(_body("list_devices() {", QUOTED), None, self.ansible_dir,
                            INVENTORY_FILE="", DEVICES_YAML=str(path))
        self.assertEqual(result["devices"]["42"], [{"hostname":"0", "ip":"192.0.2.1"}])
        self.assertEqual(result["devices"]["leaf"][0]["hostname"], "leaf2")

    def test_ini_quoted_hostnames_and_ranges_are_decoded_before_expansion(self):
        ini = self.inventory / "inventory.ini"
        ini.write_text('[leaf]\n"leaf1":2222 ansible_host="192.0.2.1"\n"leaf[2:3]" # other devices\n')
        result = run_action(_body("list_devices() {", QUOTED), None, self.ansible_dir,
                            INVENTORY_FILE=str(ini), DEVICES_YAML="")
        self.assertEqual([row["hostname"] for row in result["devices"]["leaf"]], ["leaf1","leaf2","leaf3"])
        self.assertEqual(result["devices"]["leaf"][0]["ip"], "192.0.2.1")

    def test_hosts_that_nfa_does_not_collect_are_named(self):
        # The firewall of the project: "55/56 devices" read as a switch that is missing
        ini, own = self.inventory / "inventory.ini", self.inventory / "devices.yaml"
        ini.write_text("[leaf]\nleaf-01 ansible_host=192.0.2.1\nleaf-02 ansible_host=192.0.2.2\n[firewall]\nfw-01 ansible_host=192.0.2.9\n")
        own.write_text("devices:\n  192.0.2.1: leaf-01 @leaf\n  192.0.2.2: second-leaf @leaf\n")
        for listed, expected in ((str(own), ["fw-01"]), (str(self.inventory / "none.yaml"), [])):
            result = run_action(_body("list_devices() {", QUOTED), None, self.ansible_dir,
                                INVENTORY_FILE=str(ini), DEVICES_YAML=listed)
            self.assertEqual(result["ansible_only"], expected)

    def test_a_page_that_asks_a_switch_gets_those_that_only_nfa_has_as_well(self):
        # Two new leaves in devices.yaml and not in Ansible yet: the Console said "leaf-03 is not in the list"
        ini, own = self.inventory / "inventory.ini", self.inventory / "devices.yaml"
        ini.write_text("[leaf]\nleaf-01 ansible_host=192.0.2.1\nleaf-02 ansible_host=192.0.2.2\n")
        own.write_text("devices:\n  192.0.2.1: leaf-01 @leaf\n  192.0.2.2: second-leaf @leaf\n  192.0.2.3: leaf-03 @leaf\n  192.0.2.4: spine-09\n")
        names = lambda query: {group: [device["hostname"] for device in members] for group, members in run_action(
            _body("list_devices() {", QUOTED), None, self.ansible_dir, INVENTORY_FILE=str(ini), DEVICES_YAML=str(own),
            QUERY_STRING=query)["devices"].items()}
        self.assertEqual(names("action=list-devices"), {"leaf": ["leaf-01", "leaf-02"]})
        self.assertEqual(names("action=list-devices&all=1"), {"leaf": ["leaf-01", "leaf-02", "leaf-03"], "all": ["spine-09"]})

    def test_expanded_ini_hosts_can_be_selected_for_diff(self):
        ini = self.inventory / "inventory.ini"
        ini.write_text("[leaf]\nleaf[1:3]\nleaf2\nspine[01:03:2]:2222\n[a:c]-leaf\n")
        result = run_action(_body("list_devices() {", QUOTED), None, self.ansible_dir,
                            INVENTORY_FILE=str(ini), DEVICES_YAML="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual([d["hostname"] for d in result["devices"]["leaf"]],
                         ["leaf1", "leaf2", "leaf3", "spine01", "spine03", "a-leaf", "b-leaf", "c-leaf"])


    def test_range_padding_and_step_match_ansible_inventory(self):
        ini = self.inventory / "inventory.ini"
        ini.write_text("[leaf]\nleaf[5:1:-1]\n")
        result = run_action(_body("list_devices() {", QUOTED), None, self.ansible_dir,
                            INVENTORY_FILE=str(ini), DEVICES_YAML="")
        self.assertEqual([row["hostname"] for row in result["devices"]["leaf"]],
                         ["leaf5", "leaf4", "leaf3"])
        for pattern in ("leaf[01:3]", "leaf[1:3:0]", "leaf[0:65536]"):
            ini.write_text(f"[leaf]\n{pattern}\n")
            result = run_action(_body("list_devices() {", QUOTED), None, self.ansible_dir,
                                INVENTORY_FILE=str(ini), DEVICES_YAML="")
            self.assertFalse(result.get("success"), result)
            self.assertIn("Cannot expand", result["error"])

    def test_a_host_entry_with_a_port_is_listed_under_the_host_name(self):
        # ansible-inventory: leaf1:2222 is the host leaf1 with ansible_port
        # 2222. Listed with the port, the device could not be opened: its
        # name is refused as a hostname.
        ini = self.inventory / "inventory.ini"
        ini.write_text("[leaf]\nleaf1:2222 ansible_host=192.0.2.11\nleaf2 ansible_host=192.0.2.12\n"
                       "\n[spine]\n2001:db8::1\n")
        result = run_action(_body("list_devices() {", QUOTED), None, self.ansible_dir,
                            INVENTORY_FILE=str(ini), DEVICES_YAML="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["devices"], {
            "leaf": [{"hostname": "leaf1", "ip": "192.0.2.11"},
                     {"hostname": "leaf2", "ip": "192.0.2.12"}],
            "spine": [{"hostname": "2001:db8::1", "ip": None}]})


if __name__ == "__main__":
    unittest.main()
