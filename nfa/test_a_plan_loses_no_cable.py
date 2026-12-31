#!/usr/bin/env python3
"""A cabling plan as a design office sends it: every cable is read, or its loss is said.

28 of 60 cables were missing and no warning came: the second sheet called its columns
"Source Device" and "Dest Device". A hidden sheet brought cables back that had been taken
out, 1/1 had become a date in Excel and then port swp46023, a device written once beside its
eight cables had one, and "HCA 1" took 292 of 439 cables out of topology.dot. The upload
said "Uploaded (1 warning(s))", and "No structural issues found" followed.
"""

from __future__ import annotations

from html import escape
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent / "html"))

import ai_generate  # noqa: E402
import ai_ipam  # noqa: E402
import ai_p2p  # noqa: E402
import device_locations  # noqa: E402

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
LINKS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
HEADER = ["Source Name", "Source Rack", "Source U", "Source Port", "Dest Name", "Dest Port"]


class Day(int):
    """A number that Excel shows as a date: 46023 is what 1/1 became."""


class Sheet:
    def __init__(self, name, rows, merges=(), hidden=False):
        self.name, self.rows, self.merges, self.hidden = name, rows, merges, hidden

    def xml(self):
        def cell(row, column, value):
            where = f'r="{chr(65 + column)}{row}"'
            if isinstance(value, int):
                return f'<c {where} s="{int(isinstance(value, Day))}"><v>{int(value)}</v></c>'
            return f'<c {where} t="inlineStr"><is><t>{escape(value)}</t></is></c>'

        rows = "".join(f'<row r="{number}">' + "".join(cell(number, column, value) for column, value in enumerate(row) if value is not None) + "</row>"
                       for number, row in enumerate(self.rows, 1))
        merges = "".join(f'<mergeCell ref="{ref}"/>' for ref in self.merges)
        return f'<worksheet xmlns="{MAIN}"><sheetData>{rows}</sheetData><mergeCells>{merges}</mergeCells></worksheet>'


def workbook(path, sheets):
    with zipfile.ZipFile(path, "w") as archive:
        listed = "".join(f'<sheet name="{escape(sheet.name)}" sheetId="{number}" r:id="rId{number}"{" state=" + chr(34) + "hidden" + chr(34) if sheet.hidden else ""}/>'
                         for number, sheet in enumerate(sheets, 1))
        archive.writestr("xl/workbook.xml", f'<workbook xmlns="{MAIN}" xmlns:r="{LINKS}"><sheets>{listed}</sheets></workbook>')
        archive.writestr("xl/_rels/workbook.xml.rels", "<Relationships>" + "".join(
            f'<Relationship Id="rId{number}" Target="worksheets/sheet{number}.xml"/>' for number in range(1, len(sheets) + 1)) + "</Relationships>")
        archive.writestr("xl/styles.xml", f'<styleSheet xmlns="{MAIN}"><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>')
        for number, sheet in enumerate(sheets, 1):
            archive.writestr(f"xl/worksheets/sheet{number}.xml", sheet.xml())


def parse(*sheets, reader=ai_p2p):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "plan.xlsx"
        workbook(path, sheets)
        return reader.parse_workbook(path)


def spine(count=4):
    return [["spine-01", "R1", 40, str(number), f"leaf-{number:02d}", "49"] for number in range(1, count + 1)]


class PlanTests(unittest.TestCase):
    def ends(self, plan):
        return [(c["source_name"], c["source_port"], c["dest_name"], c["dest_port"]) for c in plan["connections"]]

    def test_the_words_people_use_for_the_two_ends(self):
        rows = [["spine-01", "1", "leaf-01", "49"], ["spine-01", "2", "leaf-02", "49"]]
        for header in ("Source Device|Source Port|Dest Device|Dest Port", "Source Host|Source Interface|Destination Host|Destination Interface",
                       "A-End Device|A-End Port|Z-End Device|Z-End Port", "Device A|Port A|Device B|Port B", "From|Port|To|Port",
                       "Local Device|Local Port|Remote Device|Remote Port", "Switch|Switch Port|Server|NIC", "Leaf|Leaf Port|Spine|Spine Port",
                       "Device|Port|Device|Port", "Hostname|Interface|Hostname|Interface", "Source|Source Port|Destination|Destination Port",
                       "Source Name|Source Port|Target Name|Target Port", "Device|Port|Peer Device|Peer Port"):
            with self.subTest(header):
                plan = parse(Sheet("Cables", [header.split("|"), *rows, header.split("|"), rows[0]]))
                self.assertEqual(self.ends(plan), [tuple(row) for row in [*rows, rows[0]]])
                self.assertEqual(plan["warnings"], [])

    def test_a_sheet_that_is_not_read_is_named(self):
        plan = parse(Sheet("Leafs", [HEADER, *spine()]), Sheet("Console", [["Device", "Console Port", "Rack"], ["leaf-01", "3", "R1"]]),
                     Sheet("Notes", [["Please check the length of the cables"]]))
        self.assertEqual(plan["skipped_sheets"], ["Console", "Notes"])
        self.assertEqual(len(plan["warnings"]), 1)
        self.assertIn("sheet 'Console': has device and port columns (Device, Console Port, Rack)", plan["warnings"][0])

    def test_an_address_plan_beside_the_cables_brings_no_cable(self):
        addresses = Sheet("P2P addresses", [["Switch", "Interface", "IP Address", "Peer Switch", "Peer Interface", "Peer IP"],
                                            ["spine-01", "swp9", "192.0.2.0/31", "leaf-09", "swp49", "192.0.2.1/31"]])
        plan = parse(Sheet("Leafs", [HEADER, *spine()]), addresses)
        self.assertEqual((len(plan["connections"]), plan["warnings"]), (4, []))

    def test_a_list_of_cables_with_an_address_column_says_why_it_is_not_read(self):
        # "names a device and a port for each end of a cable": that is what the sheet does
        header = ["Source Device", "Source Port", "Dest Device", "Dest Port", "Subnet"]
        plan = parse(Sheet("Links", [header, ["spine-01", "1", "leaf-01", "49", "192.0.2.0/31"]]))
        self.assertEqual((plan["connections"], len(plan["warnings"])), ([], 2))
        self.assertEqual(plan["warnings"][1], "sheet 'Links' names both ends of a cable, and with its address column(s) 'Subnet' it counts as "
                                              "an address plan. Without them it is read as cabling")
        self.assertEqual(len(parse(Sheet("Links", [header[:4], ["spine-01", "1", "leaf-01", "49"]]))["connections"]), 1)

    def test_a_date_is_no_port_and_no_unit(self):
        rows = spine()
        rows[1][3], rows[2][2] = Day(46023), Day(46030)
        plan = parse(Sheet("Leafs", [HEADER, *rows]))
        self.assertEqual([c["source_port"] for c in plan["connections"]], ["1", "", "3", "4"])
        self.assertEqual([c["source_ru"] for c in plan["connections"]], ["40", "40", "", "40"])
        self.assertEqual([bool(c.get("unresolved")) for c in plan["connections"]], [False, True, False, False])
        self.assertEqual(len(plan["warnings"]), 1)
        self.assertRegex(plan["warnings"][0], r"has made a date of a port, a rack or a unit.* in 2 row\(s\) \(3, 4\).*as Text")
        self.assertNotIn("46023", ai_generate.p2p_to_topology_dot(plan))

    def test_a_device_that_is_written_once_beside_its_cables(self):
        rows = [row if number == 0 else [None, None, None, *row[3:]] for number, row in enumerate(spine())]
        plan = parse(Sheet("Leafs", [HEADER, *rows], merges=("A2:A5", "B2:B5", "C2:C5")))
        self.assertEqual({(c["source_name"], c["source_rack"], c["source_ru"]) for c in plan["connections"]}, {("spine-01", "R1", "40")})
        self.assertEqual((len(plan["connections"]), plan["warnings"]), (4, []))
        # A port over two rows may be a breakout or a mistake: it stays blank, and is counted
        plan = parse(Sheet("Leafs", [HEADER, spine()[0], ["spine-01", "R1", 40, None, "leaf-02", "49"]], merges=("D2:D3",)))
        self.assertEqual([c["source_port"] for c in plan["connections"]], ["1", ""])
        self.assertIn("1 row(s) with unresolved peer", plan["warnings"][0])

    def test_a_hidden_sheet_is_left_out_and_named(self):
        old = Sheet("Decommissioned", [HEADER, ["spine-09", "R1", 1, "1", "leaf-09", "1"]], hidden=True)
        plan = parse(Sheet("Leafs", [HEADER, *spine()]), old, Sheet("Lists", [["Optics"], ["DR4"]], hidden=True))
        self.assertEqual((len(plan["connections"]), len(plan["warnings"])), (4, 1))
        self.assertIn("sheet 'Decommissioned' is hidden in the workbook: its 1 cable(s) are left out", plan["warnings"][0])

    def test_a_second_table_beside_the_first_one_is_named(self):
        header = ["Name", "Port", "Name", "Port"]
        rows = [[*row, None, *row] for row in (header, ["spine-01", "1", "leaf-01", "49"])]
        self.assertIn("a second cabling table stands to the right", parse(Sheet("Leafs", rows))["warnings"][0])


class TopologyTests(unittest.TestCase):
    def plan(self, *cables, network="eth"):
        return {"connections": [dict(zip(("source_name", "source_port", "dest_name", "dest_port"), cable), network_type=network,
                                     connection_type="general", sheet_name="Leafs", row_number=number) for number, cable in enumerate(cables, 2)]}

    def test_a_port_in_capitals_is_the_port_of_the_switch(self):
        self.assertIn('"leaf-01":"swp33s0" -- "spine-01":"swp1"', ai_generate.p2p_to_topology_dot(self.plan(("leaf-01", "SWP33S0", "spine-01", "Swp1"))))

    def test_a_name_with_a_blank_is_counted_and_named(self):
        plan, unnamed = self.plan(("leaf-01", "1", "gpu-01", "HCA 1"), ("leaf-01", "2", "gpu-01", "HCA 2"), ("leaf-01", "3", "gpu-01", "eth0")), []
        content = ai_generate.p2p_to_topology_dot(plan, unnamed=unnamed)
        self.assertEqual((content.count(" -- "), unnamed), (1, [("gpu-01", "HCA 1"), ("gpu-01", "HCA 2")]))
        (issue,) = ai_generate.validate_p2p(plan)["issues"]
        self.assertEqual((issue["kind"], issue["count"]), ("unusable-name", 2))
        self.assertIn('2 link(s) are left out of topology.dot', issue["message"])
        self.assertIn('gpu-01 "HCA 1", gpu-01 "HCA 2".', issue["message"])
        # The display alias of the real port brings the cable back
        self.assertEqual(ai_generate.validate_p2p(plan, port_aliases={"hca 1": "enp1s0", "hca 2": "enp2s0"})["issues"], [])

    def test_a_port_name_that_no_switch_reports(self):
        for cable, odd in ((("leaf-01", "33.1", "gpu-01", "eth0"), "leaf-01 33.1"), (("leaf-01", "Ethernet33/1", "spine-01", "swp1"), None)):
            issues = ai_generate.validate_p2p(self.plan(cable, ("leaf-01", "5", "gpu-02", "eth0")))["issues"]
            self.assertEqual([issue["kind"] for issue in issues], ["port-not-read"], cable)
            self.assertIn(odd or "leaf-01 Ethernet33/1", issues[0]["message"])
        # A switch of another maker calls its port like this
        self.assertEqual(ai_generate.validate_p2p(self.plan(("core-01", "Ethernet1/33", "leaf-01", "swp5")))["issues"], [])

    def test_ethernet_only_names_the_tabs_it_leaves_out(self):
        left_out = {}
        plan = self.plan(("leaf-01", "1", "gpu-01", "eth0"))
        plan["connections"] += self.plan(("leaf-01", "2", "gpu-02", "eth0"), network="ib")["connections"]
        ai_generate.p2p_to_topology_dot(plan, scope="eth-only", left_out=left_out)
        self.assertEqual(left_out, {"Leafs": 1})


class PlacesAndAddressesTests(unittest.TestCase):
    def test_a_unit_with_its_letter(self):
        for text, unit in (("U42", "42"), ("RU 6", "6"), ("u6-7", "6-7"), ("RU1 - RU8", "1-8"), ("42", "42")):
            self.assertEqual(device_locations.normalize_unit(text), unit)
        plan = {"connections": [{"source_name": "leaf-01", "source_rack": "R1", "source_ru": "U42", "dest_name": "leaf-02", "dest_rack": "R1", "dest_ru": "top"},
                                {"source_name": "leaf-03", "source_rack": "R1", "source_ru": "", "dest_name": "leaf 4", "dest_rack": "R1", "dest_ru": "3"}]}
        places = device_locations.resolve_locations(plan, None)
        self.assertEqual(list(places["locations"]), ["leaf-01"])
        self.assertEqual(places["unread"], ['leaf-02 "top"'])
        self.assertNotIn("unread", device_locations.resolve_locations({"connections": plan["connections"][:0]}, None))

    def test_a_sheet_with_addresses_that_is_not_read_is_named(self):
        plan = parse(Sheet("Switches", [["Switch Name", "IP Address"], ["leaf-01", "192.0.2.11"]]), Sheet("Notes", [["Version", "1.1"]]),
                     Sheet("Old", [["Hostname", "Role", "Mgmt IP"], ["leaf-09", "leaf", "192.0.2.19"]], hidden=True), reader=ai_ipam)
        self.assertEqual((plan["total_records"], plan["skipped_sheets"]), (0, ["Switches", "Notes", "Old"]))
        self.assertIn("sheet 'Switches': has IP addresses, but no table that NFA knows (Switch Name, IP Address); skipped", plan["warnings"])
        self.assertTrue(any("sheet 'Old' is hidden" in text for text in plan["warnings"]))


if __name__ == "__main__":
    unittest.main()
