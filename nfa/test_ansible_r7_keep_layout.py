#!/usr/bin/env python3
"""A save that changes something keeps the layout of the lines it did not reach.

ruamel lays a whole file out its own way when it writes it: aligned values
lose their spaces, indented lists move to the column of their key, a long
line is folded. One description changed in a dialog so showed up in git as a
diff of the whole hand-written file, and the one line that mattered was hard
to find in it.

The guard every inventory writer puts on its ruamel instance now compares
what ruamel makes of the file as it is with what it makes of the changed
document. The lines the two share are taken from the file, byte for byte;
only what the change added or rewrote comes from ruamel, laid out the way
the file lays its lists out. The result is read back and has to hold the
data of the document, otherwise the text of ruamel is written as before.
"""

from __future__ import annotations

import difflib
import io
import random
import sys
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import yaml as pyyaml
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

import fabric_transactions as tx  # noqa: E402
# Imported as a module: its test classes would run a second time here
import test_ansible_r3_iface_unreadable_yaml as iface  # noqa: E402

# Hand-written: document start, aligned values, lists indented under their
# key, comments, a flow list, quotes, a line longer than ruamel writes
LONG = "to the first spine of the pod, port 1, cabled by the " + "integrator " * 6 + "in 2026"
HAND_WRITTEN = textwrap.dedent("""\
    ---
    # leaf-a1, hand written
    h_name:   leaf-a1
    lo_ip:    10.0.0.11/32
    bgp_asn:  65011

    vlan_templates:
      - VLAN_A      # servers
      - VLAN_B

    # uplinks
    interfaces:
      swp1:
        description:  LONG
        sw_port_profile: UPLINK
      swp2:
        description:  to spine 2
        networks: [ "10.1.0.0/24","10.2.0.0/24" ]

    bonds:
      bond1:
        bond_members:
          - swp10
          - swp11
        description:    'srv-a'
""").replace("LONG", LONG)

# What NFA and ruamel write: no document start, lists at the column of their key
KEY_COLUMN = textwrap.dedent("""\
    h_name:   leaf-b1
    vlan_templates:
    - VLAN_A      # servers
    - VLAN_B
    bonds:
      bond1:
        bond_members:
        - swp10
        description:    srv-b
""")


def guarded():
    yaml = YAML()
    yaml.preserve_quotes = True
    return tx.yaml11_guard(yaml)


def dumped(yaml, document):
    stream = io.StringIO()
    yaml.dump(document, stream)
    return stream.getvalue()


def saved(source, change, yaml=None):
    """The text a writer leaves for source after change(document)."""
    yaml = yaml or guarded()
    document = yaml.load(source)
    change(document)
    return dumped(yaml, document)


def put(key, value, *path):
    """A change that sets one key (CommentedMap.update(key=...) raises on ruamel 0.17)."""
    def change(document):
        for step in path:
            document = document[step]
        document[key] = value
    return change


def relaid(source, change):
    """The same save with the text of ruamel alone, as it was written before."""
    with mock.patch.object(tx, "_keep_layout", return_value=None):
        return saved(source, change)


def changes(source, text):
    """(lines only the source has, lines only the text has)."""
    diff = list(difflib.ndiff(source.splitlines(), text.splitlines()))
    return ([line[2:] for line in diff if line.startswith("- ")],
            [line[2:] for line in diff if line.startswith("+ ")])


def plain(node):
    """The data of a document without what ruamel keeps about its layout."""
    if isinstance(node, dict):
        return [(plain(key), plain(value)) for key, value in node.items()]
    if isinstance(node, (list, tuple)):
        return [plain(item) for item in node]
    if node is None or isinstance(node, bool):
        return node
    for kind in (int, float, str):
        if isinstance(node, kind):
            return kind(node)
    return repr(node)


def data_of(text):
    yaml = YAML()
    yaml.preserve_quotes = True
    return plain(yaml.load(text))


class ChangedLinesTest(unittest.TestCase):
    """Each edit shows up as the lines it is about and nothing else."""

    def assert_changes(self, source, change, gone, new):
        text = saved(source, change)
        self.assertEqual(changes(source, text), (gone, new))
        # The same data as the text of ruamel, which changes far more lines
        ruamel = relaid(source, change)
        self.assertEqual(data_of(text), data_of(ruamel))
        self.assertGreater(sum(map(len, changes(source, ruamel))), len(gone) + len(new))
        pyyaml.safe_load(text)
        return text

    def test_the_layout_of_ruamel_differs_so_the_tests_mean_something(self):
        gone, new = changes(HAND_WRITTEN, relaid(HAND_WRITTEN, put("h_name", "leaf-a2")))
        self.assertGreater(len(gone), 5)
        self.assertGreater(len(new), 5)

    def test_changed_value(self):
        def change(doc):
            doc["interfaces"]["swp2"]["description"] = "to spine 9"
        self.assert_changes(HAND_WRITTEN, change, ["    description:  to spine 2"], ["    description: to spine 9"])

    def test_changed_value_at_the_top_keeps_the_document_start(self):
        text = self.assert_changes(HAND_WRITTEN, put("h_name", "leaf-a2"),
                                   ["h_name:   leaf-a1"], ["h_name: leaf-a2"])
        self.assertTrue(text.startswith("---\n# leaf-a1, hand written\nh_name: leaf-a2\nlo_ip:    10.0.0.11/32\n"))

    def test_added_key(self):
        def change(doc):
            doc["interfaces"]["swp2"]["mtu"] = 9216
        self.assert_changes(HAND_WRITTEN, change, [], ["    mtu: 9216"])

    def test_added_port(self):
        def change(doc):
            doc["interfaces"]["swp3"] = {"description": "new", "vlans": ["VLAN_A"]}
        self.assert_changes(HAND_WRITTEN, change, [],
                            ["  swp3:", "    description: new", "    vlans:", "      - VLAN_A"])

    def test_added_entry_stands_like_the_lists_of_the_file(self):
        self.assert_changes(HAND_WRITTEN, lambda doc: doc["vlan_templates"].append("VLAN_C"), [], ["  - VLAN_C"])
        text = saved(KEY_COLUMN, lambda doc: doc["vlan_templates"].append("VLAN_C"))
        self.assertEqual(changes(KEY_COLUMN, text), ([], ["- VLAN_C"]))

    def test_new_list_stands_like_the_lists_of_the_file(self):
        def change(doc):
            doc["bonds"]["bond1"]["vlans"] = ["VLAN_A", "VLAN_B"]
        self.assert_changes(HAND_WRITTEN, change, [], ["    vlans:", "      - VLAN_A", "      - VLAN_B"])
        self.assertEqual(changes(KEY_COLUMN, saved(KEY_COLUMN, change)),
                         ([], ["    vlans:", "    - VLAN_A", "    - VLAN_B"]))

    def test_removed_entry(self):
        self.assert_changes(HAND_WRITTEN, lambda doc: doc["bonds"]["bond1"]["bond_members"].remove("swp10"),
                            ["      - swp10"], [])

    def test_removed_key(self):
        def change(doc):
            del doc["interfaces"]["swp1"]["sw_port_profile"]
        self.assert_changes(HAND_WRITTEN, change, ["    sw_port_profile: UPLINK"], [])

    def test_removed_port(self):
        def change(doc):
            del doc["interfaces"]["swp1"]
        self.assert_changes(HAND_WRITTEN, change,
                            ["  swp1:", "    description:  " + LONG, "    sw_port_profile: UPLINK"], [])

    def test_long_line_is_kept_until_it_is_changed(self):
        def change(doc):
            doc["interfaces"]["swp1"]["description"] = LONG + ", checked"
        text = saved(HAND_WRITTEN, change)
        gone, new = changes(HAND_WRITTEN, text)
        self.assertEqual(gone, ["    description:  " + LONG])
        # ruamel folds it, as it folded every such line of the file before
        self.assertGreater(len(new), 1)
        self.assertEqual(data_of(text)[:], data_of(relaid(HAND_WRITTEN, change)))

    def test_several_changes_in_one_save(self):
        def change(doc):
            doc["lo_ip"] = "10.0.0.12/32"
            doc["interfaces"]["swp2"]["networks"].append("10.3.0.0/24")
            doc["bonds"]["bond2"] = {"bond_members": ["swp12"]}
        self.assert_changes(
            HAND_WRITTEN, change,
            ["lo_ip:    10.0.0.11/32", '    networks: [ "10.1.0.0/24","10.2.0.0/24" ]'],
            ["lo_ip: 10.0.0.12/32", '    networks: ["10.1.0.0/24", "10.2.0.0/24", 10.3.0.0/24]',
             "  bond2:", "    bond_members:", "      - swp12"])

    def test_change_and_its_reverse_give_the_file_back(self):
        yaml = guarded()
        first = saved(HAND_WRITTEN, lambda doc: doc["vlan_templates"].append("VLAN_C"), yaml)
        self.assertNotEqual(first, HAND_WRITTEN)
        self.assertEqual(saved(first, lambda doc: doc["vlan_templates"].remove("VLAN_C"), yaml), HAND_WRITTEN)


class FileShapeTest(unittest.TestCase):
    def test_file_without_a_last_line_end(self):
        source = HAND_WRITTEN[:-1]
        text = saved(source, put("bgp_asn", 65012))
        self.assertEqual(text, source.replace("bgp_asn:  65011", "bgp_asn: 65012"))
        # A key added after the last line gets its own line
        text = saved(source, put("mtu", 9000, "bonds", "bond1"))
        self.assertEqual(text, source + "\n    mtu: 9000\n")

    def test_crlf_file_keeps_its_line_ends_and_its_layout(self):
        source = HAND_WRITTEN.replace("\n", "\r\n")
        text = saved(source, put("bgp_asn", 65012))
        self.assertEqual(text, source.replace("bgp_asn:  65011", "bgp_asn: 65012"))

    def test_yaml_1_1_file(self):
        source = "%YAML 1.1\n---\nflag:   yes\nports:\n  - swp1\nname:   leaf\n"
        text = saved(source, put("name", "spine"))
        self.assertEqual(text, source.replace("name:   leaf", "name: spine"))

    def test_block_scalar_and_anchor_stay(self):
        source = textwrap.dedent("""\
            defaults:   &defaults
              mtu:    9216
            banner: |
              line one
                indented line
            swp1:
              <<: *defaults
              description:  uplink
        """)
        def change(doc):
            doc["swp1"]["description"] = "downlink"
        self.assertEqual(saved(source, change),
                         source.replace("  description:  uplink", "  description: downlink"))

    def test_only_comments_and_a_value(self):
        source = "# head\n\nname:   a   # why\n\n# tail\n"
        self.assertEqual(saved(source, put("other", 1)),
                         "# head\n\nname:   a   # why\n\n# tail\nother: 1\n")


class FallbackTest(unittest.TestCase):
    """What cannot be kept safely is written by ruamel, as it was before."""

    def test_result_that_does_not_hold_the_data_is_not_written(self):
        def change(doc):
            doc["bgp_asn"] = 65012
        with mock.patch.object(tx, "_keep_layout", return_value="h_name: someone else\n"):
            text = saved(HAND_WRITTEN, change)
        self.assertEqual(text, relaid(HAND_WRITTEN, change))

    def test_result_that_does_not_parse_is_not_written(self):
        def change(doc):
            doc["bgp_asn"] = 65012
        with mock.patch.object(tx, "_keep_layout", return_value="h_name: [\n"):
            text = saved(HAND_WRITTEN, change)
        self.assertEqual(text, relaid(HAND_WRITTEN, change))

    def test_error_while_keeping_is_not_written(self):
        def change(doc):
            doc["bgp_asn"] = 65012
        expected = relaid(HAND_WRITTEN, change)
        with mock.patch.object(tx, "_same_data", side_effect=RuntimeError("boom")):
            self.assertEqual(saved(HAND_WRITTEN, change), expected)

    def test_file_above_the_line_limit_is_written_by_ruamel(self):
        def change(doc):
            doc["bgp_asn"] = 65012
        with mock.patch.object(tx, "_KEEP_LAYOUT_MAX_LINES", 5):
            self.assertEqual(saved(HAND_WRITTEN, change), relaid(HAND_WRITTEN, change))

    def test_document_built_by_the_writer_has_no_file_to_follow(self):
        yaml = guarded()
        self.assertEqual(dumped(yaml, {"vlans": ["a", "b"], "name": "x"}), "vlans:\n- a\n- b\nname: x\n")

    def test_the_instance_is_left_as_the_writer_configured_it(self):
        yaml = guarded()
        saved(HAND_WRITTEN, put("bgp_asn", 65012), yaml)
        # The next document, built by the writer, is not laid out like the file
        self.assertEqual(dumped(yaml, {"vlans": ["a"]}), "vlans:\n- a\n")
        self.assertEqual(saved(KEY_COLUMN, lambda doc: doc["vlan_templates"].append("VLAN_C"), yaml),
                         KEY_COLUMN.replace("- VLAN_B\n", "- VLAN_B\n- VLAN_C\n"))


class FileStyleTest(unittest.TestCase):
    def test_style_is_read_off_the_file(self):
        for text, style in (
                ("---\na: 1\n", (True, None)),
                ("a: 1\n", (False, None)),
                ("# note\n%YAML 1.1\n--- # start\na:\n  - x\n", (True, 2)),
                ("a:\n  - x\n  - y\nb:\n- z\n", (False, 2)),
                ("a:\n- x\nb:\n- z\nc:\n  - y\n", (False, 0)),
                ("a:   # note\n    b:\n      - x\n", (False, 2)),
                ("- name: x\n  ports:\n  - swp1\n", (False, 0)),
                ("", (False, None)),
        ):
            with self.subTest(text=text):
                self.assertEqual(tx._file_style(text), style)

    def test_line_changes_are_those_of_difflib(self):
        rng = random.Random(7)
        for _ in range(200):
            left = [rng.choice("abcd") for _ in range(rng.randrange(0, 12))]
            right = [rng.choice("abcd") for _ in range(rng.randrange(0, 12))]
            rebuilt, at_left, at_right = [], 0, 0
            for tag, i1, i2, j1, j2 in tx._line_changes(left, right):
                self.assertEqual((i1, j1), (at_left, at_right))
                if tag == "equal":
                    self.assertEqual(left[i1:i2], right[j1:j2])
                rebuilt += right[j1:j2]
                at_left, at_right = i2, j2
            self.assertEqual((at_left, at_right, rebuilt), (len(left), len(right), right))


def _random_change(document, rng):
    """One change somewhere in the document, the same for the same rng."""
    places = []

    def walk(node):
        if isinstance(node, dict):
            for key in list(node):
                places.append((node, key))
                walk(node[key])
        elif isinstance(node, list):
            for index, item in enumerate(node):
                places.append((node, index))
                walk(item)

    walk(document)
    if not places:
        document["refilled"] = "x"  # earlier rounds removed everything
        return
    holder, key = rng.choice(places)
    value = holder[key]
    kind = rng.choice(("set", "set", "add", "add", "remove", "nest"))
    if kind == "remove":
        del holder[key]
    elif kind == "set" and not isinstance(value, (dict, list)):
        holder[key] = rng.choice(("changed", 4242, True, "10.9.9.9/32", "two words", "no"))
    elif isinstance(value, dict):
        value["added_" + str(rng.randrange(100))] = rng.choice(("x", 7, ["VLAN_X", "VLAN_Y"], {"inner": "y"}))
    elif isinstance(value, list):
        value.insert(rng.randrange(len(value) + 1), rng.choice(("VLAN_X", "swp99", 12)))
    elif isinstance(holder, dict):
        holder["added_" + str(rng.randrange(100))] = {"description": "new", "members": ["a", "b"]}
    else:
        holder.append("appended")


class RandomEditsTest(unittest.TestCase):
    """Whatever the edit: the data of ruamel, and never more changed lines."""

    SOURCES = {
        "hand written": HAND_WRITTEN,
        "key column": KEY_COLUMN,
        "crlf": HAND_WRITTEN.replace("\n", "\r\n"),
        "no last line end": KEY_COLUMN[:-1],
        "profiles": textwrap.dedent("""\
            ---
            vlan_profiles:
              VLAN_10:           # servers
                vlans:
                  10:
                    description: "srv"
                    l2vni:       10010
                    vrr:   { state: on, vip: 10.0.10.1/24 }
              VLAN_20:

                vlans:
                  20: {description: storage, l2vni: 10020}
            # end
        """),
    }
    ROUNDS = 120

    def test_random_edits(self):
        kept = total = 0
        for name, source in self.SOURCES.items():
            for seed in range(self.ROUNDS):
                rounds = 1 + seed % 3

                def change(doc, seed=seed, rounds=rounds):
                    rng = random.Random(seed)
                    for _ in range(rounds):
                        _random_change(doc, rng)

                try:
                    expected = relaid(source, change)
                except tx.UnreadableYaml:
                    # ruamel wrote an emptied block no parser reads: refused
                    # with the layout kept as well
                    with self.assertRaises(tx.UnreadableYaml):
                        saved(source, change)
                    continue
                with self.subTest(source=name, seed=seed):
                    text = saved(source, change)
                    total += 1
                    self.assertEqual(data_of(text), data_of(expected))
                    pyyaml.safe_load(text)
                    mine, ruamel = (sum(map(len, changes(source, out))) for out in (text, expected))
                    self.assertLessEqual(mine, ruamel)
                    kept += mine < ruamel
                    if "\r\n" in source:
                        self.assertNotIn("\n", text.replace("\r\n", ""))
        # The layout was kept for nearly every edit, not only for a few
        self.assertGreater(total, 0.8 * self.ROUNDS * len(self.SOURCES))
        self.assertGreater(kept, 0.9 * total)


class ActionTest(iface._HostFileCase):
    """The dialogs of the ANSIBLE menu, on a hand-written host file."""

    HOST = textwrap.dedent("""\
        ---
        # dev1, hand written
        h_name:   dev1
        interfaces:
          swp1:
            description:    uplink
            sw_port_profile: TRUNK
          swp4:
            description:    spare        # not cabled
        bonds:
          bond1:
            bond_members:
              - swp2
              - swp3
            description:    srv-a
    """)

    def test_description_of_a_port(self):
        self._write(self.HOST)
        result = self._run("update-interface", interface_name="swp1", interface_type="l2", profile="TRUNK",
                           description="uplink to spine", previous_bond="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(changes(self.HOST, self._text()),
                         (["    description:    uplink"], ["    description: uplink to spine"]))

    def test_new_bond(self):
        self._write(self.HOST)
        result = self._run("create-bond", bond_name="bond2")
        self.assertTrue(result.get("success"), result)
        gone, new = changes(self.HOST, self._text())
        self.assertEqual(gone, [])
        self.assertEqual(new[0], "  bond2:")
        self.assertTrue(all(line.startswith("    ") for line in new[1:]), new)

    def test_deleted_bond(self):
        self._write(self.HOST)
        result = self._run("delete-bond", name="bond1")
        self.assertTrue(result.get("success"), result)
        text = self._text()
        self.assertTrue(text.startswith(self.HOST.split("bonds:")[0]), text)
        self.assertNotIn("bond1", text)


if __name__ == "__main__":
    unittest.main()
