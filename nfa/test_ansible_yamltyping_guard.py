#!/usr/bin/env python3
"""Strings a Fabric request writes read back as the same strings under YAML 1.1.

The inventory writers dump with ruamel (YAML 1.2). Ansible, NVUE and the read
actions load with PyYAML (YAML 1.1), where yes/no/on/off are booleans and
12:30:45 or an all-decimal MAC address is a base-60 number. yaml11_guard makes
a ruamel instance write such a string quoted when a request adds it as a value
or list item and refuse it as a new mapping key, while every scalar that was
read from a file and left in place is written back exactly as it was.

Two things quoting cannot do have a rule of their own. A name the role renders
as an unquoted key has to read as text without quotes (yaml11_name_error), and
a reference to a profile has to be written the way the profile is keyed
(yaml11_reference).
"""

from __future__ import annotations

import copy
import gc
import io
import tempfile
import textwrap
import unittest
import weakref
from pathlib import Path

import yaml as pyyaml
from ruamel.yaml import YAML
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from nfa import fabric_transactions as tx
from nfa.fabric_transactions import (
    YAML11_ADDRESS_ERROR, YAML11_NAME_ERROR, yaml11_address_error, yaml11_guard,
    yaml11_name_error, yaml11_reference, yaml11_retyped)

# Written plain by ruamel, read as a boolean or a number by PyYAML
RETYPED = ["no", "No", "NO", "yes", "Yes", "YES", "on", "On", "ON", "off", "Off", "OFF",
           "12:30:45", "1:20", "-1:30", "+12:30", "1:2.5", "190:20:30",
           "44:38:39:22:01:02", "10:0:0:0:0:0:0:1"]
# Text for both, or already quoted by ruamel itself
NOT_RETYPED = ["", "true", "null", "~", "y", "n", "oN", "123", "1e3", "0o17", "2024-01-02",
               "44:38:39:ff:02:00", "00:00:00:00:00:10", "1:60", "65000:100",
               "swp1", "10.0.0.1/31", "uplink to spine", "no way"]
# Every other spelling YAML 1.1 gives a type of its own; ruamel quotes these
OTHER_YAML11_TYPES = ["True", "TRUE", "false", "False", "FALSE", "Null", "NULL",
                      "0", "-7", "+7", "0x1f", "017", "0b11", "1_000", "1.5", ".5", "-.5", "1.",
                      ".inf", "-.INF", ".nan", "2024-1-2", "2024-01-02T10:00:00Z",
                      "2024-01-02 10:00:00", "=", "<<"]


def guarded():
    yaml = YAML()
    yaml.preserve_quotes = True
    return yaml11_guard(yaml)


def dumped(yaml, data):
    stream = io.StringIO()
    yaml.dump(data, stream)
    return stream.getvalue()


class RuleTest(unittest.TestCase):
    def test_rule_is_what_pyyaml_retypes_and_ruamel_leaves_plain(self):
        plain = YAML()
        for text in RETYPED:
            with self.subTest(text=text):
                self.assertTrue(yaml11_retyped(text))
                # The defect: ruamel alone writes it so that PyYAML reads something else
                self.assertNotEqual(pyyaml.safe_load(dumped(plain, {"k": text}))["k"], text)
        for text in NOT_RETYPED + OTHER_YAML11_TYPES:
            with self.subTest(text=text):
                self.assertFalse(yaml11_retyped(text))
                self.assertEqual(pyyaml.safe_load(dumped(plain, {"k": text}))["k"], text)

    def test_only_a_plain_str_is_considered(self):
        for value in (DoubleQuotedScalarString("no"), True, 80, None, ["no"]):
            self.assertFalse(yaml11_retyped(value))

    def test_a_guarded_dump_reads_back_as_the_same_text(self):
        yaml = guarded()
        for text in RETYPED + NOT_RETYPED + OTHER_YAML11_TYPES:
            with self.subTest(text=text):
                out = dumped(yaml, {"k": text, "l": [text], "m": {"d": text}})
                back = pyyaml.safe_load(out)
                self.assertEqual(back, {"k": text, "l": [text], "m": {"d": text}})
                self.assertIs(type(back["k"]), str)
                self.assertIs(type(back["l"][0]), str)


def read_as_an_unquoted_key(text):
    """What the role renders: the name, unquoted, as a mapping key."""
    for load in (pyyaml.safe_load, YAML(typ="safe", pure=True).load):
        try:
            if list(load(text + ": {}\n")) != [text]:
                return False
        except Exception:
            return False
    return True


class NameRuleTest(unittest.TestCase):
    def test_a_name_is_refused_exactly_when_an_unquoted_key_is_not_that_text(self):
        names = RETYPED + NOT_RETYPED + OTHER_YAML11_TYPES + [
            "bond7", "tenant1", "swp1.100", "swp1s0", "10.1.1.1", "2001:db8::1", "::1", "e3", "0x",
            "nULL", "tRUE", "NaN", "inf", "TRUE", "Null", "0x10", "---", "-", "...",
            "2024-13-45", "a: b", "#x", "[x"]
        for text in names:
            with self.subTest(text=text):
                self.assertEqual(yaml11_name_error(text) is None, read_as_an_unquoted_key(text))

    def test_what_ruamel_quotes_by_itself_is_refused_as_a_name(self):
        # Written quoted in the inventory and unquoted in the rendered config
        for text in ("true", "True", "FALSE", "null", "NULL", "~", "123", "0x10", "1e3", "2024-01-02", ""):
            with self.subTest(text=text):
                self.assertEqual(yaml11_name_error(text), YAML11_NAME_ERROR.format(text))
        # A JSON number is no name either
        self.assertEqual(yaml11_name_error(123), YAML11_NAME_ERROR.format("123"))

    def test_an_address_gets_a_message_of_its_own(self):
        # It is no name, and the user has no other address to choose
        text = "2001:10:20:30:1:2:3:4"
        self.assertEqual(yaml11_name_error(text), YAML11_ADDRESS_ERROR.format(text))
        self.assertEqual(yaml11_address_error(text), YAML11_ADDRESS_ERROR.format(text))
        self.assertNotIn("name", YAML11_ADDRESS_ERROR)
        for fine in ("2001:10:20:30::4", "2001:db8:20:30:1:2:3:4", "192.0.2.1", "swp1"):
            self.assertIsNone(yaml11_address_error(fine))
            self.assertIsNone(yaml11_name_error(fine))


SOURCE = textwrap.dedent("""\
    # hand-written file
    defaults: &d
      lacp_bypass: no        # Ansible reads False
      window: 12:30:45
    bonds:
      bond1:
        <<: *d
        description: "yes"
        bond_members: [on, off, 1:20]
    no: legacy
    """)


class GuardTest(unittest.TestCase):
    def test_no_change_save_is_byte_identical(self):
        yaml = guarded()
        self.assertEqual(dumped(yaml, yaml.load(SOURCE)), SOURCE)

    def test_request_strings_are_quoted_and_file_scalars_are_not(self):
        yaml = guarded()
        doc = yaml.load(SOURCE)
        bond = doc["bonds"]["bond1"]
        bond["note"] = "no"
        bond["sysmac"] = "44:38:39:22:01:02"
        bond["bond_members"].append("yes")
        bond["peers"] = {"swp1": {"description": "off", "tags": ["1:2", "x"]}}
        out = dumped(yaml, doc)
        self.assertIn('note: "no"', out)
        self.assertIn('sysmac: "44:38:39:22:01:02"', out)
        self.assertIn('bond_members: [on, off, 1:20, "yes"]', out)
        self.assertIn('description: "off"', out)
        self.assertIn('- "1:2"', out)
        self.assertIn("lacp_bypass: no        # Ansible reads False", out)
        self.assertIn("window: 12:30:45", out)
        self.assertIn("<<: *d", out)
        self.assertIn("no: legacy", out)
        back = pyyaml.safe_load(out)
        self.assertEqual(back["bonds"]["bond1"]["note"], "no")
        self.assertEqual(back["bonds"]["bond1"]["sysmac"], "44:38:39:22:01:02")
        self.assertIs(back["defaults"]["lacp_bypass"], False)
        # The merged-in value is still the one of the anchor
        self.assertIs(back["bonds"]["bond1"]["lacp_bypass"], False)

    def test_saving_a_value_again_repairs_it(self):
        yaml = guarded()
        doc = yaml.load("evpn_mh:\n  sysmac: 44:38:39:22:01:02\n")
        doc["evpn_mh"] = {"sysmac": "44:38:39:22:01:02"}
        self.assertEqual(dumped(yaml, doc), 'evpn_mh:\n  sysmac: "44:38:39:22:01:02"\n')

    def test_a_value_written_over_a_quoted_scalar_is_quoted_too(self):
        # Depending on its version ruamel carries the quote style of the old
        # value over to the new one; either quote keeps the text a string
        yaml = guarded()
        doc = yaml.load("a: 'no'\nb: \"on\"\nc: ['yes']\n")
        doc["a"] = "off"
        doc["b"] = "12:30"
        doc["c"][0] = "no"
        out = dumped(yaml, doc)
        self.assertRegex(out, r"""^a: (['"])off\1\nb: (['"])12:30\2\nc: \[(['"])no\3\]\n$""")
        self.assertEqual(pyyaml.safe_load(out), {"a": "off", "b": "12:30", "c": ["no"]})

    def test_a_new_key_is_refused_and_an_existing_key_is_kept(self):
        yaml = guarded()
        doc = yaml.load(SOURCE)
        doc["no"] = "still legacy"          # the key object read from the file stays
        self.assertIn("no: still legacy", dumped(yaml, doc))
        doc["bonds"]["on"] = {"bond_members": []}
        with self.assertRaises(ValueError) as caught:
            dumped(yaml, doc)
        self.assertEqual(str(caught.exception), YAML11_NAME_ERROR.format("on"))
        self.assertEqual(
            YAML11_NAME_ERROR.format("on"),
            "'on' cannot be used as a name: Ansible and NVUE read it as a YAML "
            "boolean or number, not as text. Choose a different name.")

    def test_a_new_key_ruamel_quotes_itself_stays_text(self):
        # Only the strings ruamel would write plain are refused as names. A
        # numeric string is a key the actions add themselves (a prefix-list
        # sequence, a sub-interface id) and is written quoted, as text
        yaml = guarded()
        for text in NOT_RETYPED + OTHER_YAML11_TYPES:
            with self.subTest(text=text):
                back = pyyaml.safe_load(dumped(yaml, {text: 1, "m": {text: {"x": 1}}}))
                self.assertEqual(list(back), [text, "m"])
                self.assertEqual(list(back["m"]), [text])

    def test_a_rebuilt_mapping_may_keep_the_keys_the_file_had(self):
        # A writer that builds a new mapping from the request sends the key of
        # an existing entry as a new object
        yaml = guarded()
        source = textwrap.dedent("""\
            groups:
              ext:
                peers:
                  10:0:0:0:0:0:0:1: {}
                  swp1: {}
            """)
        doc = yaml.load(source)
        doc["groups"]["ext"]["peers"] = {"10:0:0:0:0:0:0:1": {}, "swp1": {}}
        self.assertEqual(dumped(yaml, doc), source)
        # The same text anywhere else is a new key
        doc["groups"]["ext"]["more"] = {"10:0:0:0:0:0:0:1": {}}
        with self.assertRaises(ValueError) as caught:
            dumped(yaml, doc)
        self.assertEqual(str(caught.exception), YAML11_ADDRESS_ERROR.format("10:0:0:0:0:0:0:1"))

    def test_below_a_list_only_the_key_object_itself_counts(self):
        # A list index does not identify an entry once the list changes
        yaml = guarded()
        source = "relays:\n- vrf: a\n  map:\n    off: 1\n"
        doc = yaml.load(source)
        self.assertEqual(dumped(yaml, doc), source)
        doc["relays"][0]["map"] = {"off": 1}
        with self.assertRaises(ValueError):
            dumped(yaml, doc)

    def test_a_stanza_copied_from_another_file_keeps_its_scalars(self):
        # assign-vrfs deep-copies a stanza read from one host file into another
        yaml = guarded()
        source = yaml.load("vrfs:\n  red:\n    flag: no\n    window: 1:30\n")
        target = yaml.load("vrfs: {}\n")
        target["vrfs"]["red"] = copy.deepcopy(source["vrfs"]["red"])
        out = dumped(yaml, target)
        self.assertEqual(out, "vrfs:\n  red:\n    flag: no\n    window: 1:30\n")
        self.assertIs(pyyaml.safe_load(out)["vrfs"]["red"]["flag"], False)

    def test_a_loaded_document_is_not_kept(self):
        # The reference scans load every inventory file through the instance
        # of a writer, once per VLAN of a profile that is deleted
        yaml = guarded()
        loaded = []
        for _ in range(25):
            doc = yaml.load(SOURCE)
            loaded.append(weakref.ref(doc))
        del doc
        gc.collect()
        self.assertEqual([ref() for ref in loaded], [None] * 25)
        # What a file held is still known after its document is gone
        source = yaml.load("vrfs:\n  red:\n    flag: no\n")
        stanza = copy.deepcopy(source["vrfs"]["red"])
        del source
        gc.collect()
        target = yaml.load("vrfs: {}\n")
        target["vrfs"]["red"] = stanza
        self.assertEqual(dumped(yaml, target), "vrfs:\n  red:\n    flag: no\n")

    def test_guarding_twice_is_harmless(self):
        yaml = guarded()
        self.assertIs(yaml11_guard(yaml), yaml)
        self.assertEqual(dumped(yaml, yaml.load(SOURCE)), SOURCE)

    def test_a_refused_key_leaves_a_multi_file_write_untouched(self):
        yaml = guarded()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = root / "first.yaml", root / "second.yaml"
            first.write_text("a: 1\n")
            second.write_text("bonds: {}\n")
            with first.open() as handle:
                one = yaml.load(handle)
            with second.open() as handle:
                two = yaml.load(handle)
            one["a"] = 2
            two["bonds"]["off"] = {}
            with self.assertRaises(ValueError):
                tx.atomic_write_many(yaml, [(one, first), (two, second)], root)
            self.assertEqual(first.read_text(), "a: 1\n")
            self.assertEqual(second.read_text(), "bonds: {}\n")
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["first.yaml", "second.yaml"])


class ReferenceTest(unittest.TestCase):
    """A reference reads the way the key it names reads, or it finds nothing."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.profiles = Path(tmp.name) / "sw_port_profiles.yaml"

    def referenced(self, key_as_written, name):
        """The host document after a request referenced profile `name`."""
        self.profiles.write_text(f"sw_port_profiles:\n  {key_as_written}:\n    sw_port_mode: access\n")
        yaml = guarded()
        host = yaml.load("interfaces:\n  swp1:\n    description: x\n")
        host["interfaces"]["swp1"]["sw_port_profile"] = yaml11_reference(
            yaml, self.profiles, "sw_port_profiles", name)
        return dumped(yaml, host)

    def assert_found(self, out):
        keys = pyyaml.safe_load(self.profiles.read_text())["sw_port_profiles"]
        self.assertIn(pyyaml.safe_load(out)["interfaces"]["swp1"]["sw_port_profile"], keys)

    def test_a_plain_key_is_referenced_plain(self):
        # Ansible reads key and reference as the same boolean; a quoted
        # reference would be text and name no profile
        for name in ("on", "NO", "Off", "yes"):
            with self.subTest(name=name):
                out = self.referenced(name, name)
                self.assertIn(f"    sw_port_profile: {name}\n", out)
                self.assert_found(out)

    def test_a_quoted_key_is_referenced_quoted(self):
        for key in ('"on"', "'NO'"):
            with self.subTest(key=key):
                out = self.referenced(key, key[1:-1])
                self.assertIn(f"    sw_port_profile: {key}\n", out)
                self.assert_found(out)

    def test_a_name_no_file_keys_is_written_as_text(self):
        out = self.referenced("ACC10", "on")
        self.assertIn('    sw_port_profile: "on"\n', out)
        yaml = guarded()
        self.assertEqual(yaml11_reference(yaml, self.profiles.with_name("missing.yaml"), "x", "on"), "on")
        self.profiles.write_text("- not a mapping\n")
        self.assertEqual(yaml11_reference(yaml, self.profiles, "sw_port_profiles", "on"), "on")

    def test_an_ordinary_name_is_returned_without_reading_anything(self):
        name = "ACC10"
        self.assertIs(yaml11_reference(None, self.profiles.with_name("missing.yaml"), "x", name), name)


if __name__ == "__main__":
    unittest.main()
