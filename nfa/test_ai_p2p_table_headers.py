#!/usr/bin/env python3
"""A cabling workbook whose sheets are spreadsheet tables is read, once, and an unread one says so.

Seen with the cabling design of a fabric of 572 switches (27,668 cables):

- Each sheet was a table with one header row that names both ends alike. A
  table cannot hold two columns of one name, so the far end read Port2,
  Name3, "U Pos4", Rack5, and it was mirrored (Port, Name, U, Rack) so that
  the two ports sit side by side. No sheet was recognised: 0 connections,
  41 sheets skipped, no warning. The upload stored an empty design.
- Three master tabs repeated the cables of the tabs they were made from.
  Once the sheets could be read every cable was there twice.
"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent / "html"))
sys.path.insert(0, str(SCRIPT_DIR))

import ai_p2p  # noqa: E402
import ai_generate  # noqa: E402
from test_ai_p2p import build_xlsx  # noqa: E402

TABLE_HEADER = [
    "Role", "SU", "Rail", "Pod", "Rack", "U Pos", "Name", "Port", "Transceiver",
    "Port2", "Name3", "U Pos4", "Rack5", "Rail6", "Pod7", "SU8", "Role9",
    "Cable Type", "Basket Tray", "Force Left / Right", "Route Label", "Cable Length", "Cable Label",
]
CUT_SHEET_HEADER = [
    "Source Tab", "Source Row", "Start Rack", "Start U", "Start Name", "Start Port",
    "Finish Rack", "Finish U", "Finish Name", "Finish Port", "Cable Type",
]


def cable(near, near_port, far, far_port, rack="A9", unit="2-3", far_rack="B14", far_unit="29-30"):
    return [
        "Leaf", "FAB", 1, 1, rack, unit, near, near_port, "MMS4X00-NM",
        far_port, far, far_unit, far_rack, 1, 1, "FAB", "Spine",
        "MPO12", 3, "auto", "Right Routing", 4223, "%s-%s to %s-%s" % (rack, near_port, far_rack, far_port),
    ]


POD1 = [cable("leaf01", "1-1", "spine01", "64-2"), cable("leaf01", "2-1", "spine02", "64-2"),
        cable("leaf02", "1-1", "spine01", "63-2")]
POD2 = [cable("leaf03", "1-1", "spine01", "62-2"), cable("leaf04", "1-1", "spine02", "62-2")]
CONSOLE = [cable("leaf01", "con", "console01", "1"), cable("leaf02", "con", "console01", "2")]
CUT_SHEET = [["Pod1", 2, "A9", 2, "leaf01", "1-1", "B14", 29, "spine01", "64-2", "MPO12"]]


def sheet(*rows, header=TABLE_HEADER):
    return [list(header)] + [list(row) for row in rows]


def parse(sheets):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "design.xlsx"
        build_xlsx(path, sheets)
        return ai_p2p.parse_workbook(path)


def site_like(master_first=True):
    master = ("(FAB) Master", sheet(*POD1, *POD2))
    parts = [("(FAB) Pod1", sheet(*POD1)), ("(FAB) Pod2", sheet(*POD2))]
    return (
        [("Validation Summary", [["SUMMARY"], ["Total", 7]]),
         ("Cut Sheet", sheet(*CUT_SHEET, header=CUT_SHEET_HEADER)),
         ("Console", sheet(*CONSOLE))]
        + ([master] + parts if master_first else parts + [master])
    )


class TableHeaderTests(unittest.TestCase):
    def test_the_numbers_of_repeated_column_names_are_taken_off(self):
        self.assertEqual(
            ai_p2p._without_repeat_numbers(["Rack", "U Pos", "Name", "Port", "Port2", "Name3", "U Pos4", "Rack5"]),
            ["Rack", "U Pos", "Name", "Port", "Port", "Name", "U Pos", "Rack"])

    def test_a_number_that_is_part_of_the_name_stays(self):
        for row in (["Port1", "Port2"], ["Name", "BF3 Port", "Rail6"], ["Rack 1", "Rack 2"], ["U", 2, None, ""]):
            with self.subTest(row=row):
                self.assertEqual(ai_p2p._without_repeat_numbers(row), row)

    def test_a_mirrored_far_end_is_mapped_by_what_each_column_is(self):
        col_map = ai_p2p.sniff_header([TABLE_HEADER])[1]
        self.assertEqual(
            {key: TABLE_HEADER[index] for key, index in col_map.items()},
            {"source_rack": "Rack", "source_ru": "U Pos", "source_name": "Name", "source_port": "Port",
             "source_transceiver": "Transceiver", "dest_port": "Port2", "dest_name": "Name3",
             "dest_ru": "U Pos4", "dest_rack": "Rack5", "cable_type": "Cable Type", "cable_length": "Cable Length"})

    def test_plain_repeats_are_read_the_same_way(self):
        header = ["Rack", "U", "Name", "Port", "Port", "Name", "U", "Rack"]
        col_map = ai_p2p.sniff_header([header])[1]
        self.assertEqual(
            (col_map["source_name"], col_map["source_port"], col_map["dest_port"], col_map["dest_name"],
             col_map["dest_ru"], col_map["dest_rack"]), (2, 3, 4, 5, 6, 7))

    def test_numbered_repeats_under_a_source_and_destination_row(self):
        rows = [["SOURCE", None, None, None, "DESTINATION"],
                ["Rack", "U", "Name", "Port", "Rack2", "U3", "Name4", "Port5"]]
        index, col_map = ai_p2p.sniff_header(rows)
        self.assertEqual(index, 1)
        self.assertEqual((col_map["source_name"], col_map["source_port"], col_map["dest_rack"],
                          col_map["dest_name"], col_map["dest_port"]), (2, 3, 4, 6, 7))

    def test_one_name_and_one_port_column_is_no_cabling_header(self):
        self.assertEqual(ai_p2p.sniff_header([["Rack", "U", "Name", "Port", "Transceiver"]]), (-1, {}))
        self.assertEqual(ai_p2p.sniff_header([CUT_SHEET_HEADER]), (-1, {}))


class WorkbookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = parse(site_like())

    def test_the_sheets_are_read(self):
        self.assertEqual(self.result["total_connections"], 7)
        self.assertEqual(
            sorted({record["sheet_name"] for record in self.result["connections"]}),
            ["(FAB) Pod1", "(FAB) Pod2", "Console"])
        first = next(record for record in self.result["connections"] if record["sheet_name"] == "(FAB) Pod1")
        self.assertEqual(
            {key: first[key] for key in (
                "source_rack", "source_ru", "source_name", "source_port", "source_transceiver",
                "dest_rack", "dest_ru", "dest_name", "dest_port", "dest_transceiver",
                "cable_type", "cable_length", "row_number")},
            {"source_rack": "A9", "source_ru": "2-3", "source_name": "leaf01", "source_port": "1-1",
             "source_transceiver": "MMS4X00-NM", "dest_rack": "B14", "dest_ru": "29-30",
             "dest_name": "spine01", "dest_port": "64-2", "dest_transceiver": "",
             "cable_type": "MPO12", "cable_length": "4223", "row_number": 2})
        self.assertEqual(len(ai_p2p.expected_links(self.result)), 7)

    def test_the_master_sheet_is_not_counted_with_its_parts(self):
        self.assertEqual(self.result["skipped_sheets"], ["Validation Summary", "Cut Sheet", "(FAB) Master"])
        self.assertIn(
            "sheet '(FAB) Master': all 5 cable(s) are also on other sheets (a master or summary tab); "
            "not counted twice", self.result["warnings"])

    def test_the_master_goes_and_its_parts_stay_wherever_it_stands(self):
        after = parse(site_like(master_first=False))
        self.assertEqual(after["total_connections"], 7)
        self.assertEqual(after["skipped_sheets"], ["Validation Summary", "Cut Sheet", "(FAB) Master"])

    def test_a_sheet_whose_two_ends_are_not_recognised_is_named(self):
        named = [warning for warning in self.result["warnings"] if warning.startswith("sheet 'Cut Sheet'")]
        self.assertEqual(len(named), 1, self.result["warnings"])
        self.assertIn("Start Name, Start Port", named[0])
        self.assertIn("the two ends of a cable were not recognised; skipped", named[0])
        self.assertFalse(any("Validation Summary" in warning for warning in self.result["warnings"]))

    def test_a_workbook_that_is_read_is_not_called_unread(self):
        self.assertFalse(any(warning.startswith("no cabling sheet") for warning in self.result["warnings"]))


class RepeatedSheetTests(unittest.TestCase):
    def test_separate_short_and_qualified_devices_survive_sheet_dedup_in_either_order(self):
        a = cable("leaf01", "swp1", "spine01", "swp1")
        b = cable("leaf01.east", "swp1", "spine01.east", "swp1")
        tabs = [("ETH 1", sheet(a)), ("ETH 2", sheet(b))]
        live = {dev: {"swp1": {}} for dev in
                ("leaf01", "leaf01.east", "spine01", "spine01.east")}
        for order in (tabs, tabs[::-1]):
            result = parse(order)
            self.assertEqual(result["total_connections"], 2)
            dot = ai_generate.p2p_to_topology_dot(result, scope="sw-to-sw",
                                                 switch_names=set(live), live_ports=live)
            self.assertEqual(dot.count(" -- "), 2)
        self.assertEqual(parse([tabs[0], ("ETH 2", sheet(a))])["total_connections"], 1)

    def test_json_network_conflicts_match_the_workbook_in_either_order(self):
        master, ib, eth = [
            parse([(name, sheet(POD1[0]))])["connections"][0]
            for name in ("Master", "IB CLeaf to CSpine", "Converged")]
        for left, right, expected in ((master, ib, "ib"), (eth, ib, "unknown")):
            for rows in ([left, right], [right, left]):
                stored = {"connections": rows}
                original = [row.copy() for row in rows]
                result = ai_p2p.load_connections(stored)
                self.assertEqual({row["network_type"] for row in result["connections"]}, {expected})
                self.assertEqual(result["warnings"], ai_p2p.load_connections(result)["warnings"])
                for data in (result, stored):
                    self.assertIn("network type conflict", ai_generate.validate_p2p(data)["warnings"][0])
                    for scope, count in (("full", 1), ("ib-only", int(expected == "ib")),
                                         ("sw-to-sw", 0), ("eth-only", 0)):
                        self.assertEqual(ai_generate.p2p_to_topology_dot(data, scope=scope).count(" -- "), count)
                self.assertEqual(rows, original)

    def test_json_conflict_without_sheet_or_row_metadata(self):
        row = dict(source_name="leaf", source_port="1", dest_name="spine", dest_port="2")
        result = ai_p2p.load_connections([row, dict(row, network_type="ib", connection_type="compute")])
        self.assertIn("using ib", result["warnings"][0])
        self.assertEqual(len(ai_p2p.expected_links(result, "ib")), 1)

    def test_an_ib_tab_decides_the_network_over_a_generic_master_in_either_order(self):
        for ib in (POD1[0], cable("leaf01", "swp1s0", "spine01", "swp64s1"),
                   cable("leaf01.dc1", "1/1", "spine01.dc1", "64/2")):
            tabs = [("Master", sheet(POD1[0])), ("IB CLeaf to CSpine", sheet(ib))]
            for ordered in (tabs, tabs[::-1]):
                result = parse(ordered)
                self.assertEqual(result["total_connections"], 1)
                self.assertEqual(result["skipped_sheets"], ["Master"])
                self.assertNotIn(" -- ", ai_generate.p2p_to_topology_dot(result, scope="sw-to-sw"))
                self.assertIn(" -- ", ai_generate.p2p_to_topology_dot(result, scope="ib-only"))
                warnings = ai_generate.validate_p2p(result)["warnings"]
                self.assertTrue(any("'Master' row 2 (eth)" in w and "'IB CLeaf to CSpine' row 2 (ib)" in w
                                    for w in warnings), warnings)

    def test_links_left_out_only_because_of_their_network_are_counted(self):
        host = cable("gpu01", "mlx5_0", "leaf01", "swp9")
        result = parse([("Converged", sheet(POD1[0])), ("Leaf to Spine", sheet(*POD1[1:], host)),
                        ("Rail 1", sheet(cable("leaf08", "1-1", "spine08", "1-1")))])
        for scope, wanted in (("sw-to-sw", {"Leaf to Spine": len(POD1) - 1, "Rail 1": 1}),
                              ("full", {}), ("eth-only", {"Leaf to Spine": len(POD1), "Rail 1": 1}), ("ib-only", {})):
            with self.subTest(scope=scope):
                left_out = {}
                ai_generate.p2p_to_topology_dot(result, scope=scope, left_out=left_out)
                self.assertEqual(left_out, wanted)

    def test_leaf_and_spine_in_a_tab_name_do_not_make_a_cable_infiniband(self):
        for name in ("Leaf-Spine SU1", "SU2 Spine"):
            for other in ("Master", "Converged"):
                tabs = [(other, sheet(*POD1)), (name, sheet(*POD1))]
                for ordered in (tabs, tabs[::-1]):
                    result = parse(ordered)
                    dot = ai_generate.p2p_to_topology_dot(result, scope="sw-to-sw")
                    self.assertEqual(dot.count(" -- "), 3, (name, other))
                    self.assertIn("using eth", result["warnings"][0])
        # The name still decides for a tab that names the compute fabric or
        # stands below its divider, and for one that no other sheet repeats.
        for tabs in ([("Master", sheet(*POD1)), ("DGX to Leaf", sheet(*POD1))],
                     [("Master", sheet(*POD1)), ("NDR400_Spine", sheet(*POD1))],
                     [("Master", sheet(*POD1)), ("COMPUTE FABRIC", [["Tabs"]]), ("SU1-LEAF", sheet(*POD1))],
                     [("Leaf-Spine SU1", sheet(*POD1))]):
            self.assertEqual({row["network_type"] for row in parse(tabs)["connections"]}, {"ib"}, tabs[-1][0])

    def test_an_ethernet_tab_or_two_swp_ports_make_a_cable_ethernet(self):
        """The scope Switch-to-switch left out every cable of a tab called Leaf-Spine."""
        swp, plain = cable("leaf01", "swp1s0", "spine01", "swp64s1"), POD1[0]
        for name, row, network in (
                ("Leaf-Spine", swp, "eth"), ("Leaf-Spine", plain, "ib"), ("GPU to CLeaf SU1", swp, "eth"),
                ("Leaf-Spine", cable("leaf01", "swp1s0", "spine01", "64-2"), "ib"),
                ("Ethernet Leaf-Spine", plain, "eth"), ("SU1_ETH_LEAF", plain, "eth"), ("Leaf ETH1", plain, "eth"),
                ("Method of the Leaf tabs", plain, "ib"),
                ("IB Leaf-Spine", swp, "ib"), ("NDR400 Ethernet Spine", plain, "ib"), ("InfiniBand Leaf", swp, "ib")):
            with self.subTest(tab=name, port=row[7]):
                result = parse([(name, sheet(row))])
                self.assertEqual([found["network_type"] for found in result["connections"]], [network])
                self.assertEqual(result["warnings"], [])
                shown = ai_generate.p2p_to_topology_dot(result, scope="sw-to-sw").count(" -- ")
                self.assertEqual(shown, int(network == "eth"))
        # Nothing contradicts a tab that says nothing of the network.
        warnings = parse([("Leaf-Spine", sheet(swp)), ("Master", sheet(swp))])["warnings"]
        self.assertEqual([said for said in warnings if "network type conflict" in said], [])

    def test_a_master_tab_gives_one_network_warning_not_one_per_cable(self):
        result = parse([("Master", sheet(*POD1, *POD2)), ("IB Pod1", sheet(*POD1)), ("IB Pod2", sheet(*POD2))])
        cables = len(POD1) + len(POD2)
        self.assertEqual(result["total_connections"], cables)
        conflicts = [w for w in result["warnings"] if "network type conflict" in w]
        self.assertEqual(len(conflicts), 1, conflicts)
        self.assertIn(f"(and {cables - 1} more on 3 sheets), using ib", conflicts[0])

    def test_conflicting_explicit_networks_keep_the_cable_in_full_scope_only(self):
        tabs = [("Converged", sheet(POD1[0])), ("IB", sheet(cable("leaf01", "1/1", "spine01", "64/2")))]
        for ordered in (tabs, tabs[::-1]):
            result = parse(ordered)
            self.assertEqual(result["total_connections"], 1)
            self.assertEqual(ai_generate.p2p_to_topology_dot(result, scope="full").count(" -- "), 1)
            for scope in ("sw-to-sw", "eth-only", "ib-only"):
                self.assertNotIn(" -- ", ai_generate.p2p_to_topology_dot(result, scope=scope))
            self.assertIn("full scope only", result["warnings"][0])

    def test_of_two_copies_the_first_is_kept(self):
        result = parse([("Pod1", sheet(*POD1)), ("Pod1 copy", sheet(*reversed(POD1)))])
        self.assertEqual(result["total_connections"], 3)
        self.assertEqual({record["sheet_name"] for record in result["connections"]}, {"Pod1"})
        self.assertEqual(result["skipped_sheets"], ["Pod1 copy"])

    def test_a_cable_listed_from_its_other_end_is_the_same_cable(self):
        turned = [cable(row[10], row[9], row[6], row[7]) for row in POD1]
        result = parse([("Pod1", sheet(*POD1)), ("Seen from the spines", sheet(*turned))])
        self.assertEqual(result["total_connections"], 3)
        self.assertEqual(result["skipped_sheets"], ["Seen from the spines"])

    def test_sheets_that_share_some_cables_are_both_kept(self):
        result = parse([("Pod1", sheet(*POD1)), ("Pod1 and more", sheet(POD1[0], *POD2))])
        self.assertEqual(result["total_connections"], 6)
        self.assertEqual(result["skipped_sheets"], [])
        self.assertEqual(result["warnings"], [])
        self.assertEqual(len(ai_p2p.expected_links(result)), 5)

    def test_a_single_sheet_is_never_a_repeat(self):
        result = parse([("Pod1", sheet(*POD1, POD1[0]))])
        self.assertEqual(result["total_connections"], 4)
        self.assertEqual(result["skipped_sheets"], [])


class UnreadWorkbookTests(unittest.TestCase):
    def test_a_new_header_can_move_both_name_columns(self):
        first = [["Name", "Port", "Port2", "Name3"], ["leaf01", 1, 1, "spine01"]]
        for name in ("Name", "Nae"):
            second = [["Rack", "U", name, "Port", "Port2", name + "3", "U4", "Rack5"],
                      ["A01", 1, "leaf03", 2, 2, "spine03", 2, "A02"]]
            combined = parse([("Cables", first + second)])
            separate = parse([("Cables", first), ("Part2", second)])
            self.assertEqual(combined["total_connections"], 2)
            self.assertEqual([r["row_number"] for r in combined["connections"]], [2, 4])
            self.assertEqual(ai_generate.p2p_to_topology_dot(combined), ai_generate.p2p_to_topology_dot(separate))

    def test_a_workbook_with_no_cabling_sheet_says_so_first(self):
        result = parse([
            ("Cut Sheet", sheet(*CUT_SHEET, header=CUT_SHEET_HEADER)),
            ("BOM", [["Item", "Description", "Qty"], ["cable", "MPO12", 7]]),
        ])
        self.assertEqual(result["total_connections"], 0)
        self.assertEqual(result["skipped_sheets"], ["Cut Sheet", "BOM"])
        self.assertTrue(result["warnings"][0].startswith(
            "no cabling sheet was recognised in this workbook (2 sheet(s) skipped)"), result["warnings"])
        self.assertEqual(len(result["warnings"]), 2)
        self.assertTrue(result["warnings"][1].startswith("sheet 'Cut Sheet'"))

    def test_a_repeated_header_row_inside_a_sheet_is_no_cable(self):
        result = parse([("Pod1", sheet(POD1[0], TABLE_HEADER, POD1[1]))])
        self.assertEqual(result["total_connections"], 2)
        self.assertEqual([record["row_number"] for record in result["connections"]], [2, 4])


if __name__ == "__main__":
    unittest.main()
