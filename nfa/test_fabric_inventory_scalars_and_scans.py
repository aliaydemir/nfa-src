#!/usr/bin/env python3
"""What a Fabric action writes means for Ansible what its source meant.

An anchored plain yes/no (or base-60 number) is a boolean (a number) for
Ansible and a PlainScalarString for ruamel. Copied into a file with
%YAML 1.1 it was written quoted, as text, and text is true for the role: the
IPv4 unicast of a VRF came out disabled on the device it was assigned to.

A warning class of ruamel that takes more than a message
(MantissaNoDotYAML1_1Warning, for 1e3 under %YAML 1.1) failed the save of
the whole file when it was issued again under the name of that file.

The actions' Python is taken verbatim from html/fabric-api.sh.
"""

from __future__ import annotations

import copy
import io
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
from nfa.test_ansible_yamltyping_actions import _body, run_action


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


if __name__ == "__main__":
    unittest.main()
