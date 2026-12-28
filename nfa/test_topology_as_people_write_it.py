#!/usr/bin/env python3
"""The cabling plan as people type, paste and save it.

A plan pasted from a mail or a document has typographic quotes. They were
taken for a part of the names, the editor said that all is well, and every
cable of the plan was missing. Notepad puts a mark in front of the text,
and the plan "must start with 'graph'", which it did.
"""

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import backup_import  # noqa: E402
import topology_edges  # noqa: E402

LINKS = '"leaf-01":"swp1" -- "spine-01":"swp1"\n"leaf-02":"swp1" -- "spine-01":"swp2"\n'
PLAN = "graph G {\n" + LINKS + "}\n"
EXPECTED = [("leaf-01", "swp1", "spine-01", "swp1"), ("leaf-02", "swp1", "spine-01", "swp2")]


class TopologyAsPeopleWriteItTests(unittest.TestCase):
    def read(self, text):
        """The links, or the message; the editor and the analysis have to agree."""
        try:
            links = [edge.as_tuple() for edge in topology_edges.parse_topology_text(text, source="topology.dot")]
        except topology_edges.TopologyError as error:
            links = str(error)
        try:
            backup_import._check_topology_dot(text)
            editor = None
        except backup_import.BackupImportError as error:
            editor = str(error)
        self.assertEqual(editor, links if isinstance(links, str) else None)
        return links

    def test_ways_to_write_the_same_plan(self):
        for name, text in {
            "as the guide has it": PLAN,
            "without quotes": PLAN.replace('"', ""),
            "names in quotes only": PLAN.replace('"swp1"', "swp1").replace('"swp2"', "swp2"),
            "with attributes": PLAN.replace('swp1"\n', 'swp1" [color=red, label="x"];\n'),
            "saved by Windows": PLAN.replace("\n", "\r\n"),
            "saved by Notepad": "\ufeff" + PLAN.replace("\n", "\r\n"),
            "with no-break spaces": PLAN.replace(" -- ", "\u00a0--\u00a0"),
            "in one line": PLAN.replace("\n", " "),
            "with remarks": PLAN.replace('swp1"\n', 'swp1" // cable 7 "x":"y" -- "z":"w"\n').replace("}", "/* } */ # }\n}"),
        }.items():
            with self.subTest(name):
                self.assertEqual(self.read(text), EXPECTED)

    def test_typographic_quotes_are_named(self):
        pasted = PLAN.replace('"', "\u201d").replace("\u201dleaf", "\u201cleaf")
        self.assertEqual(self.read(pasted),
                         'topology.dot:2:1: typographic quote in \u201cleaf-01\u201d; write it as "')
        for left, right in ("\u201e\u201c", "\u00ab\u00bb", "\u00bb\u00ab"):
            with self.subTest(quotes=left + right):
                self.assertIn("typographic quote", self.read(PLAN.replace('"leaf-01"', f"{left}leaf-01{right}")))

    def test_what_stands_in_plain_quotes_is_left_alone(self):
        self.assertEqual(self.read(PLAN.replace("leaf-01", "\u201eRack7\u201c")),
                         [("\u201eRack7\u201c", "swp1", "spine-01", "swp1"), EXPECTED[1]])

    def test_mistakes_have_a_line(self):
        for name, (text, message) in {
            "arrow": (PLAN.replace("--", "->"), "topology.dot:2:18: directed edges are unsupported; use '--'"),
            "a port used twice": (PLAN.replace("}", '"leaf-03":"swp1" -- "spine-01":"swp2"\n}'),
                                  "topology.dot:4: endpoint spine-01:swp2 is reused; first used on line 3"),
            "a quote is missing": (PLAN.replace('swp1"\n', "swp1\n", 1), "topology.dot:2:32: newline in quoted identifier"),
        }.items():
            with self.subTest(name):
                self.assertEqual(self.read(text), message)


if __name__ == "__main__":
    unittest.main()
