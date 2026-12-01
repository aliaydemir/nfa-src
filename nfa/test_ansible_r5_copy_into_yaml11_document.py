#!/usr/bin/env python3
"""A plain flag that is copied into a file with %YAML 1.1 keeps its value.

ruamel reads a plain yes/no/on/off, and a base-60 form, of a file without a
directive as text and writes it plain again, which Ansible reads as a
boolean, or a number. In a file that starts with %YAML 1.1 the same plain
scalar is a boolean for ruamel as well, and a text of that spelling is
written in quotes. Since every document is written with its own directives,
a plain 'disable_ipv4: no' that Assign VRF copied from another device
arrived in such a file as 'no' in quotes: text, and true, for the role,
which rendered ipv4-unicast disabled where the source device has it enabled.

The copy has to read for Ansible the way the stanza it was copied from does.
"""

from __future__ import annotations

import copy
import io
import sys
import tempfile
import unittest
from pathlib import Path

import yaml as pyyaml
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

import fabric_transactions as tx  # noqa: E402
# Imported as a module: a test class imported by name would run a second time here
import test_ansible_r2_backend_scan_loader as scan  # noqa: E402


ASSIGN_VRFS_BODY = scan._heredoc_body("assign_vrfs() {")

YAML11 = "%YAML 1.1\n---\n"
TARGET = "bgp_asn: 65002\nlo_ip: 10.0.0.2\nmlag_enabled: no\nvrfs:\n  default: {}\n"
STANZA = ("  red:\n    l3vni: 4001\n    lo: '{{ lo_ip }}'\n    bgp:\n      asn: '{{ bgp_asn }}'\n"
          "      bgp_profile: OVERLAY_LEAF\n      disable_ipv4: no\n      flag_yes: yes\n"
          "      flag_on: On\n      flag_off: OFF\n      hold: 1:30\n      ratio: 1:30.5\n"
          "      words:\n        - yes\n        - no\n        - plain\n")
SOURCE = "bgp_asn: 65001\nlo_ip: 10.0.0.1\nvrfs:\n  default: {}\n" + STANZA
# The same spellings as text: quoted in the file they are copied from
TEXT_STANZA = ("  red:\n    l3vni: 4001\n    bgp:\n      bgp_profile: OVERLAY_LEAF\n"
               "      note: 'no'\n      label: \"on\"\n      clock: '1:30'\n      words:\n        - 'yes'\n")
TEXT_SOURCE = "bgp_asn: 65001\nvrfs:\n  default: {}\n" + TEXT_STANZA

# How the file with the directive goes on after it, and how the other begins
TARGET_LAYOUTS = {"key after ---": YAML11 + TARGET, "comment after ---": YAML11 + "# leaf\n\n" + TARGET}
SOURCE_LAYOUTS = {"with ---": "---\n" + SOURCE, "without ---": SOURCE}


def guarded():
    yaml = YAML()
    yaml.preserve_quotes = True
    return tx.yaml11_guard(yaml)


def dumped(yaml, document):
    stream = io.StringIO()
    yaml.dump(document, stream)
    return stream.getvalue()


def typed(node):
    """node with the type of every scalar: False and 'no' are not the same."""
    if isinstance(node, dict):
        return {key: typed(value) for key, value in node.items()}
    if isinstance(node, list):
        return [typed(value) for value in node]
    return (type(node).__name__, node)


def stanza(text):
    return typed(pyyaml.safe_load(text)["vrfs"]["red"])


class CopyBetweenDocumentsTest(unittest.TestCase):
    """The guard, in memory."""

    def copied(self, target_text, source_text, target_first=True):
        yaml = guarded()
        if target_first:
            target, source = yaml.load(target_text), yaml.load(source_text)
        else:
            source, target = yaml.load(source_text), yaml.load(target_text)
        target["vrfs"]["red"] = copy.deepcopy(source["vrfs"]["red"])
        return dumped(yaml, target)

    def test_source_reads_as_this_test_assumes(self):
        bgp = pyyaml.safe_load(SOURCE)["vrfs"]["red"]["bgp"]
        self.assertIs(bgp["disable_ipv4"], False)
        self.assertIs(bgp["flag_yes"], True)
        self.assertIs(bgp["flag_on"], True)
        self.assertIs(bgp["flag_off"], False)
        self.assertEqual(bgp["hold"], 90)
        self.assertEqual(bgp["ratio"], 90.5)
        self.assertEqual(bgp["words"], [True, False, "plain"])

    def test_plain_flags_copied_into_a_yaml_1_1_document_read_as_in_the_source(self):
        for target_name, target_text in TARGET_LAYOUTS.items():
            for source_name, source_text in SOURCE_LAYOUTS.items():
                for target_first in (True, False):
                    with self.subTest(target=target_name, source=source_name, target_first=target_first):
                        text = self.copied(target_text, source_text, target_first)
                        self.assertEqual(stanza(text), stanza(source_text))
                        self.assertNotIn("'no'", text)
                        self.assertTrue(text.startswith(YAML11), text)
                        self.assertIs(pyyaml.safe_load(text)["mlag_enabled"], False)

    def test_text_of_the_source_stays_text(self):
        for target_first in (True, False):
            with self.subTest(target_first=target_first):
                text = self.copied(YAML11 + TARGET, TEXT_SOURCE, target_first)
                self.assertEqual(stanza(text), stanza(TEXT_SOURCE))
                bgp = pyyaml.safe_load(text)["vrfs"]["red"]["bgp"]
                self.assertEqual((bgp["note"], bgp["label"], bgp["clock"], bgp["words"]),
                                 ("no", "on", "1:30", ["yes"]))

    def test_word_a_request_adds_is_still_text(self):
        yaml = guarded()
        target = yaml.load(YAML11 + TARGET)
        yaml.load(SOURCE)
        target["note"] = "no"
        target["times"] = ["1:30"]
        read = pyyaml.safe_load(dumped(yaml, target))
        self.assertEqual((read["note"], read["times"]), ("no", ["1:30"]))

    def test_text_the_yaml_1_1_file_holds_itself_stays_text(self):
        # Older ruamel hands a tagged scalar over as a plain str
        yaml = guarded()
        document = yaml.load(YAML11 + "note: !!str no\nclock: !!str 1:30\nname: a\n")
        yaml.load(SOURCE)
        document["name"] = "changed"
        read = pyyaml.safe_load(dumped(yaml, document))
        self.assertEqual(read, {"note": "no", "clock": "1:30", "name": "changed"})

    def test_file_without_a_directive_keeps_the_spelling_of_the_copy(self):
        for target_text in ("---\n" + TARGET, TARGET):
            with self.subTest(target=target_text[:4]):
                text = self.copied(target_text, SOURCE)
                self.assertIn("      disable_ipv4: no\n", text)
                self.assertIn("      flag_on: On\n", text)
                self.assertIn("      hold: 1:30\n", text)
                self.assertEqual(stanza(text), stanza(SOURCE))

    def test_yaml11_plain_reads_what_pyyaml_reads(self):
        for text in ("yes", "Yes", "YES", "no", "No", "NO", "on", "On", "ON", "off", "Off", "OFF",
                     "1:30", "12:30:45", "-1:30", "+1:30", "1_0:05", "44:38:39:22:01:02",
                     "1:30.5", "0:30.25", "-2:00:01.5", "1:30."):
            with self.subTest(text=text):
                self.assertTrue(tx.yaml11_retyped(text))
                self.assertEqual(typed(tx.yaml11_plain(text)), typed(pyyaml.safe_load(text)))


class AssignVrfsTest(unittest.TestCase):
    """The action, with the files on disk."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.hosts = self.root / "inventory" / "host_vars"
        self.hosts.mkdir(parents=True)
        (self.root / "inventory" / "group_vars" / "all").mkdir(parents=True)

    def assign(self, target, source, target_text, source_text):
        for path in self.hosts.glob("*.yaml"):
            path.unlink()
        (self.hosts / (target + ".yaml")).write_text(target_text)
        (self.hosts / (source + ".yaml")).write_text(source_text)
        result = scan.run_action(ASSIGN_VRFS_BODY, {"device": target, "vrfs": ["red"]}, self.root)[0]
        self.assertIs(result.get("success"), True, result)
        self.assertEqual(result.get("added"), ["red"])
        return (self.hosts / (target + ".yaml")).read_text()

    def test_flag_of_the_copied_stanza_is_not_turned_into_text(self):
        # The host file of the target is read first and again in host name
        # order, so it comes before the source in one case and after it in
        # the other
        for target, source in (("leaf-a", "leaf-b"), ("leaf-b", "leaf-a")):
            for target_name, target_text in TARGET_LAYOUTS.items():
                for source_name, source_text in SOURCE_LAYOUTS.items():
                    with self.subTest(target=target, layout=target_name, source=source_name):
                        text = self.assign(target, source, target_text, source_text)
                        bgp = pyyaml.safe_load(text)["vrfs"]["red"]["bgp"]
                        # What the role tests: '... is defined and vrfs[vrf].bgp.disable_ipv4'
                        self.assertIs(bgp["disable_ipv4"], False, text)
                        self.assertEqual(stanza(text), stanza(source_text))
                        self.assertTrue(text.startswith(YAML11), text)
                        self.assertIs(pyyaml.safe_load(text)["mlag_enabled"], False)

    def test_text_of_the_copied_stanza_stays_text(self):
        text = self.assign("leaf-a", "leaf-b", YAML11 + TARGET, "---\n" + TEXT_SOURCE)
        self.assertEqual(stanza(text), stanza(TEXT_SOURCE))

    def test_files_without_a_directive_are_written_as_before(self):
        text = self.assign("leaf-a", "leaf-b", "---\n" + TARGET, "---\n" + SOURCE)
        self.assertIn("      disable_ipv4: no\n", text)
        self.assertEqual(stanza(text), stanza(SOURCE))


if __name__ == "__main__":
    unittest.main()
