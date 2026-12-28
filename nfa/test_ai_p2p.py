#!/usr/bin/env python3
"""Tests for the P2P cabling-design workbook parser (html/ai_p2p.py)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "html"))

import ai_p2p  # noqa: E402


# ---------------------------------------------------------------------------
# Synthetic mini-xlsx fixture builder (zipfile + hand-rolled sheet XML)
# ---------------------------------------------------------------------------

def _col_letter(idx):
    letters = ""
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


def build_xlsx(path, sheets, string_mode="shared"):
    """Write a minimal xlsx. `sheets` is [(name, rows)]; rows are lists whose
    None entries are omitted entirely (sparse cells rely on r= references).
    Numeric python values become number cells; strings become shared or
    inline string cells depending on `string_mode`."""
    shared = []
    shared_index = {}

    def cell_xml(ref, value):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return '<c r="%s"><v>%s</v></c>' % (ref, value)
        text = str(value)
        if string_mode == "inline":
            return '<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (ref, escape(text))
        if text not in shared_index:
            shared_index[text] = len(shared)
            shared.append(text)
        return '<c r="%s" t="s"><v>%d</v></c>' % (ref, shared_index[text])

    sheet_xmls = []
    for _name, rows in sheets:
        parts = ['<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>']
        for row_num, row in enumerate(rows, start=1):
            cells = []
            for col_idx, value in enumerate(row):
                if value is None:
                    continue  # sparse: cell entirely absent from the XML
                cells.append(cell_xml("%s%d" % (_col_letter(col_idx), row_num), value))
            parts.append('<row r="%d">%s</row>' % (row_num, "".join(cells)))
        parts.append("</sheetData></worksheet>")
        sheet_xmls.append("".join(parts))

    with zipfile.ZipFile(path, "w") as zf:
        sheet_tags = []
        rel_tags = []
        for i, (name, _rows) in enumerate(sheets, start=1):
            sheet_tags.append(
                '<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(name, {'"': "&quot;"}), i, i)
            )
            rel_tags.append(
                '<Relationship Id="rId%d" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                'Target="worksheets/sheet%d.xml"/>' % (i, i)
            )
        zf.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            "<sheets>%s</sheets></workbook>" % "".join(sheet_tags),
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">%s'
            "</Relationships>" % "".join(rel_tags),
        )
        if shared:
            items = "".join("<si><t>%s</t></si>" % escape(s) for s in shared)
            zf.writestr(
                "xl/sharedStrings.xml",
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="%d" '
                'uniqueCount="%d">%s</sst>' % (len(shared), len(shared), items),
            )
        for i, xml in enumerate(sheet_xmls, start=1):
            zf.writestr("xl/worksheets/sheet%d.xml" % i, xml)


def build_sparse_xlsx(path, sheet_name, rows_by_number):
    """Minimal one-sheet xlsx with explicit Excel row numbers (inline strings),
    for sparse layouts build_xlsx cannot express (e.g. a stray bottom-row cell)."""
    parts = ['<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>']
    for row_num in sorted(rows_by_number):
        cells = []
        for col_idx, value in enumerate(rows_by_number[row_num]):
            if value is None:
                continue
            cells.append(
                '<c r="%s%d" t="inlineStr"><is><t>%s</t></is></c>'
                % (_col_letter(col_idx), row_num, escape(str(value))))
        parts.append('<row r="%d">%s</row>' % (row_num, "".join(cells)))
    parts.append("</sheetData></worksheet>")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="%s" sheetId="1" r:id="rId1"/></sheets></workbook>'
            % escape(sheet_name, {'"': "&quot;"}),
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/></Relationships>',
        )
        zf.writestr("xl/worksheets/sheet1.xml", "".join(parts))


# Split two-row header with prefix columns, 'nae' typo on
# the dest name header and float artifacts in numeric cells.
PREFIXED_SHEET_ROWS = [
    [None, None, None, None, "Source", None, None, None, None, "Dest",
     None, None, None, None, None, None, "label", "source"],
    ["MVP", "Bundle_ID", "SEQ", None, "rack", "U", "name", "HCA/port", "Transceiver",
     "rack", "U", "nae", "port", "Transceiver", "Cable Length", "Cable Type", "hostname", "Rack U Port"],
    ["Y", "00012 - 2B4->2B4", 101, None, "2B4", 31.0, "CLEAF-01", "41/1", "MMA4Z00-NS-T",
     "2B4", 37.0, "SPINE-01", "1/1", "MMA4Z00-NS-T", 7.0, "MFP7E10-N07", "CLEAF-01", "2B4_31_41/1"],
    # merged bundle cell (empty) + sparse rack cells -> forward fill, r= alignment
    ["Y", None, 102, None, "2B4", 31.0, "CLEAF-01", "41/2", "N/A",
     "2B4", 37.0, "SPINE-01", "1/2", "N/A", 7.0, "MFP7E10-N07", "CLEAF-01", "2B4_31_41/2"],
    # duplicate of row 3 in reverse direction (dedup check for expected_links)
    ["Y", None, 103, None, "2B4", 37.0, "SPINE-01", "1/1", "MMA4Z00-NS-T",
     "2B4", 31.0, "CLEAF-01", "41/1", "MMA4Z00-NS-T", 7.0, "MFP7E10-N07", "SPINE-01", "2B4_37_1/1"],
]

# Split two-row header without prefix columns, includes a
# bmc row inside a compute-named sheet and tbd/customer-provided peers.
PLAIN_SHEET_ROWS = [
    ["SOURCE", None, None, None, "DESTINATION", None, None, None, None, None],
    ["RACK", "U", "NAME", "HCA/PORT", "RACK", "U", "NAME", "PORT", "CABLE LENGTH", "CABLE TYPE"],
    ["H1-D-02", 6, "h1-ib-r1-leaf1", "bmc", "H1-D-02", 46, "h1-oob-gpu-leaf12", 1, None, "CAT6 CABLE"],
    ["H1-B-02", 11, "H1-GPU-B02ru11", 1, "H1-D-02", 6, "h1-ib-r1-leaf1", "1/1", 10.0, "SMF MPO12 APC"],
    ["H1-B-02", 11, "H1-GPU-B02ru11", 2, "TBD", "TBD", "tbd", "TBD", None, None],
    ["H1-B-02", 12, "H1-GPU-B02ru12", 1, None, None, "Customer-provided router", "TBD", None, None],
    [None, None, None, None, None, None, None, None, None, None],
]

BOM_SHEET_ROWS = [
    ["Bill of Materials"],
    ["Part Number", "Description", "Qty"],
    ["MFP7E10-N07", "Fiber cable 7m", 42],
]


def build_fixture(path, string_mode="shared"):
    build_xlsx(
        path,
        [
            ("BOM", BOM_SHEET_ROWS),
            ("COMPUTE FABRIC", [["COMPUTE FABRIC SECTION"]]),
            ("SU1-GB300-LEAF", PLAIN_SHEET_ROWS),
            ("Converged Ethernet", [["Converged Ethernet"]]),
            ("CLeaf to Spine", PREFIXED_SHEET_ROWS),
        ],
        string_mode=string_mode,
    )


class WorkbookReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "mini.xlsx"

    def test_read_workbook_shared_strings_numbers_and_sparse_cells(self):
        build_fixture(self.path)
        book = ai_p2p.read_workbook(self.path)
        self.assertEqual(
            list(book),
            ["BOM", "COMPUTE FABRIC", "SU1-GB300-LEAF", "Converged Ethernet", "CLeaf to Spine"],
        )
        rows = book["CLeaf to Spine"]
        # sparse cell (index 3 omitted from XML) must stay aligned via r= refs
        self.assertEqual(rows[1][2], "SEQ")
        self.assertIsNone(rows[1][3])
        self.assertEqual(rows[1][4], "rack")
        self.assertEqual(rows[2][6], "CLEAF-01")
        self.assertEqual(rows[2][5], "31.0")  # raw float artifact preserved by reader

    def test_read_workbook_inline_strings(self):
        build_fixture(self.path, string_mode="inline")
        book = ai_p2p.read_workbook(self.path)
        self.assertEqual(book["CLeaf to Spine"][2][6], "CLEAF-01")
        self.assertEqual(book["SU1-GB300-LEAF"][1][2], "NAME")


class HeaderSniffTest(unittest.TestCase):
    def test_prefixed_split_header_is_sniffed_with_typo_tolerance(self):
        idx, col_map = ai_p2p.sniff_header(PREFIXED_SHEET_ROWS)
        self.assertEqual(idx, 1)
        self.assertEqual(col_map["source_rack"], 4)
        self.assertEqual(col_map["source_name"], 6)
        self.assertEqual(col_map["source_port"], 7)   # 'HCA/port'
        self.assertEqual(col_map["dest_name"], 11)    # 'nae' typo
        self.assertEqual(col_map["dest_port"], 12)
        self.assertEqual(col_map["cable_length"], 14)
        self.assertEqual(col_map["cable_type"], 15)
        self.assertEqual(col_map["seq"], 2)
        self.assertEqual(col_map["bundle_id"], 1)
        # helper columns after the dest section must not leak into the map
        self.assertNotIn(16, col_map.values())
        self.assertNotIn(17, col_map.values())

    def test_plain_split_header_without_prefix_columns(self):
        idx, col_map = ai_p2p.sniff_header(PLAIN_SHEET_ROWS)
        self.assertEqual(idx, 1)
        self.assertEqual(col_map["source_rack"], 0)
        self.assertEqual(col_map["source_port"], 3)
        self.assertEqual(col_map["dest_rack"], 4)
        self.assertEqual(col_map["dest_port"], 7)
        self.assertEqual(col_map["cable_length"], 8)
        self.assertNotIn("source_transceiver", col_map)

    def test_flat_single_row_header(self):
        rows = [
            ["Cable#", "SEQ", "SourceRack", "SourceRU", "SourceHostname",
             "Source Customer Name_lowercase", "SourcePhysicalPort", "SourceTransceiver",
             "DestRack", "DestRU", "DestHostname", "DestPhysicalPort", "DestTransceiver",
             "CableLength", "CablePartNo"],
        ]
        idx, col_map = ai_p2p.sniff_header(rows)
        self.assertEqual(idx, 0)
        self.assertEqual(col_map["source_name"], 4)  # not the customer-name column
        self.assertEqual(col_map["source_port"], 6)
        self.assertEqual(col_map["dest_name"], 10)
        self.assertEqual(col_map["cable_length"], 13)
        self.assertEqual(col_map["cable_part"], 14)

    def test_non_data_tab_fails_the_sniff(self):
        idx, col_map = ai_p2p.sniff_header(BOM_SHEET_ROWS)
        self.assertEqual(idx, -1)
        self.assertEqual(col_map, {})


class ParseWorkbookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "fixture.xlsx"
        build_fixture(self.path)
        self.result = ai_p2p.parse_workbook(self.path)

    def _sheet(self, name):
        return [r for r in self.result["connections"] if r["sheet_name"] == name]

    def test_top_level_shape(self):
        for key in ("format", "source_file", "generated_at", "total_connections",
                    "connections", "skipped_sheets", "warnings"):
            self.assertIn(key, self.result)
        self.assertEqual(self.result["source_file"], "fixture.xlsx")
        self.assertEqual(self.result["total_connections"], len(self.result["connections"]))

    def test_non_data_tabs_are_skipped_naturally(self):
        self.assertEqual(
            self.result["skipped_sheets"],
            ["BOM", "COMPUTE FABRIC", "Converged Ethernet"],
        )

    def test_canonical_record_mapping_and_float_cleanup(self):
        records = self._sheet("CLeaf to Spine")
        first = records[0]
        self.assertEqual(first["source_rack"], "2B4")
        self.assertEqual(first["source_ru"], "31")           # 31.0 -> 31
        self.assertEqual(first["source_name"], "CLEAF-01")
        self.assertEqual(first["source_port"], "41/1")
        self.assertEqual(first["source_transceiver"], "MMA4Z00-NS-T")
        self.assertEqual(first["dest_name"], "SPINE-01")
        self.assertEqual(first["dest_port"], "1/1")
        self.assertEqual(first["cable_length"], "7")         # 7.0 -> 7
        self.assertEqual(first["cable_type"], "MFP7E10-N07")
        self.assertEqual(first["seq"], "101")
        self.assertEqual(first["bundle_id"], "00012 - 2B4->2B4")
        self.assertEqual(first["row_number"], 3)

    def test_bundle_id_forward_fill_across_merged_rows(self):
        records = self._sheet("CLeaf to Spine")
        self.assertEqual(records[1]["seq"], "102")
        self.assertEqual(records[1]["bundle_id"], "00012 - 2B4->2B4")

    def test_network_classification_uses_sheet_name_and_section(self):
        compute = self._sheet("SU1-GB300-LEAF")
        gpu_rows = [r for r in compute if r["source_port"] not in ("bmc",)]
        self.assertTrue(all(r["network_type"] == "ib" for r in gpu_rows))
        self.assertTrue(all(r["connection_type"] == "compute" for r in gpu_rows))
        converged = self._sheet("CLeaf to Spine")
        self.assertTrue(all(r["network_type"] == "eth" for r in converged))
        self.assertTrue(all(r["connection_type"] == "converged" for r in converged))

    def test_bmc_rows_are_never_classified_as_compute(self):
        bmc = [r for r in self._sheet("SU1-GB300-LEAF") if r["source_port"] == "bmc"]
        self.assertEqual(len(bmc), 1)
        self.assertEqual(bmc[0]["connection_type"], "oob")
        self.assertEqual(bmc[0]["network_type"], "eth")

    def test_unresolved_rows_kept_with_warning_flag(self):
        records = self._sheet("SU1-GB300-LEAF")
        unresolved = [r for r in records if r.get("unresolved")]
        self.assertEqual(len(unresolved), 2)
        peers = {r["dest_name"] for r in unresolved}
        self.assertEqual(peers, {"tbd", "Customer-provided router"})
        self.assertTrue(any("unresolved" in w for w in self.result["warnings"]))

    def test_lookup_is_case_and_port_format_tolerant(self):
        hits = ai_p2p.lookup(self.result, "cleaf-01", port="swp41s0")  # == 41/1
        # the fixture has the row plus its reversed duplicate: both must match
        self.assertEqual(len(hits), 2)
        for hit in hits:
            self.assertEqual(hit["peer_device"], "SPINE-01")
            self.assertEqual(hit["peer_port"], "1/1")
            self.assertEqual(hit["cable_type"], "MFP7E10-N07")
            self.assertEqual(hit["cable_length"], "7")
            self.assertEqual(hit["network_type"], "eth")
        self.assertEqual({hit["row_number"] for hit in hits}, {3, 5})
        # device-only lookup returns every design row touching the device
        self.assertEqual(len(ai_p2p.lookup(self.result, "CLEAF-01")), 3)

    def test_expected_links_dedupes_and_excludes_unresolved(self):
        links = ai_p2p.expected_links(self.result)
        pairs = {(l["a_dev"], l["a_port"], l["b_dev"], l["b_port"]) for l in links}
        # reversed duplicate row collapsed into one link
        self.assertEqual(len([p for p in pairs if "CLEAF-01" in (p[0], p[2]) and "41/1" in (p[1], p[3])]), 1)
        # unresolved tbd/customer rows are excluded from link truth
        for link in links:
            self.assertNotIn("tbd", (link["a_dev"].lower(), link["b_dev"].lower()))
            self.assertNotIn("Customer-provided router", (link["a_dev"], link["b_dev"]))
        ib_links = ai_p2p.expected_links(self.result, network_type="ib")
        self.assertTrue(ib_links)
        self.assertTrue(all(l["meta"]["network_type"] == "ib" for l in ib_links))
        self.assertTrue(all("meta" in l for l in links))

    def test_inline_string_workbook_parses_identically(self):
        path = Path(self.tmp.name) / "inline.xlsx"
        build_fixture(path, string_mode="inline")
        result = ai_p2p.parse_workbook(path)
        self.assertEqual(result["total_connections"], self.result["total_connections"])
        self.assertEqual(
            [r["source_name"] for r in result["connections"]],
            [r["source_name"] for r in self.result["connections"]],
        )


class CablePathTest(unittest.TestCase):
    columns = ["Source Name", "Source Port", "Dest Name", "Dest Port"]
    link = ["gpu-01", "eth1", "ew-p1-leaf-01", "swp1"]
    route = {"compute_tray_id": "T01", "shuffle_box_id": "B02", "cassette_id": "04", "shuffle_port": "A1"}

    def parse(self, sheets):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "route.xlsx"
            build_xlsx(path, sheets)
            return ai_p2p.parse_workbook(path)

    def test_workbook_and_json_keep_physical_path_on_both_ends(self):
        rows = [
            self.columns + ["Compute Tray ID", "shuffle_box_id", "Cassette-ID", "Shuffle Box Port"],
            self.link + list(self.route.values()),
            ["gpu-02", "eth1", "ew-p1-leaf-01", "swp2", "", "TBD", "N/A", "unknown"],
        ]
        design = self.parse([("Cables", rows)])
        for result in (design, ai_p2p.load_connections(json.dumps(design))):
            self.assertEqual(result["total_connections"], 2)
            self.assertFalse(set(self.route).intersection(result["connections"][1]))
            index = ai_p2p.build_port_index(result)
            for name, port in (self.link[:2], self.link[2:]):
                entry = ai_p2p.lookup_by_device_port(index, name, port)
                self.assertEqual({k: entry[k] for k in self.route}, self.route)

    def test_passive_ports_are_never_endpoint_ports(self):
        for group in ([], [["Source", None, None, None, "Dest", None, None, "Path"]]):
            rows = group + [
                ["Tray Name", "Name", "Shuffle Port", "Port", "Name", "Cassette Port", "Port",
                 "Compute Tray", "Shuffle Box", "Cassette"],
                ["ignored", "gpu-01", "A1", "eth1", "ew-p1-leaf-01", "P7", "swp1", "T01", "B02", "04"],
            ]
            record, = self.parse([("Cables", rows)])["connections"]
            self.assertEqual([record[k] for k in ("source_name", "source_port", "dest_name", "dest_port")], self.link)
            self.assertEqual({k: record[k] for k in self.route}, self.route)
        self.assertEqual(ai_p2p.sniff_header([["Name", "Port", "Name", "Shuffle Port"]]), (-1, {}))

    def test_duplicate_or_auxiliary_columns_do_not_define_shared_groups(self):
        cols = self.columns + ["Tray Name", "Tray Port", "Shuffle Box ID", "Shuffle Box ID2"]
        data = self.link + ["T1", "X", "B1", "B2"]
        record, = self.parse([("Cables", [cols, data])])["connections"]
        self.assertFalse(set(self.route).intersection(record))

    def test_json_ignores_invalid_labels_and_conflicting_routes(self):
        row = dict(source_name="gpu-01", source_port="eth1", dest_name="leaf-01", dest_port="swp1")
        bad = dict(row, compute_tray_id=0, shuffle_box_id=[], cassette_id=False, shuffle_port={})
        record, = ai_p2p.load_connections([bad])["connections"]
        self.assertEqual(record["compute_tray_id"], "0")
        self.assertEqual(set(self.route).intersection(record), {"compute_tray_id"})
        first = dict(row, **self.route)
        data = ai_p2p.load_connections([first, dict(first, cassette_id="05")])
        self.assertTrue(any("conflicting physical paths" in warning for warning in data["warnings"]))
        for record in data["connections"]:
            self.assertFalse(set(self.route).intersection(record))
        self.assertEqual(first["cassette_id"], "04")

    def test_master_only_path_survives_dedup_but_conflicting_paths_are_omitted(self):
        master = [self.columns + list(self.route), self.link + list(self.route.values())]
        detail = [self.columns.copy(), self.link[2:] + self.link[:2]]
        result = self.parse([("Master", master), ("Cables", detail)])
        record, = result["connections"]
        self.assertEqual(record["sheet_name"], "Cables")
        self.assertEqual({k: record[k] for k in self.route}, self.route)
        detail[0].append("Shuffle Box ID")
        detail[1].append("B07")
        result = self.parse([("Master", master), ("Cables", detail)])
        record, = result["connections"]
        self.assertFalse(set(self.route).intersection(record))
        self.assertTrue(any("conflicting physical paths" in warning for warning in result["warnings"]))


class ArtifactJsonIngestionTest(unittest.TestCase):
    ARTIFACT = {
        "format": "generic",
        "source_file": "example.xlsx",
        "total_connections": 2,
        "connections_by_type": {
            "cl-cs": [
                {
                    "source_rack": "2B4", "source_ru": "31", "source_name": "CLEAF-01",
                    "source_port": "41/1", "source_transceiver": "MMA4Z00-NS-T",
                    "dest_rack": "2B4", "dest_ru": "37", "dest_name": "SPINE-01",
                    "dest_port": "1/1", "cable_length": "7",
                    "sheet_name": "CLeaf to Spine", "network_type": "eth", "row_number": 3,
                },
            ],
            "oob": [
                {
                    "source_name": "OOB-SW-01", "source_port": "1",
                    "dest_name": "tbd", "dest_port": "TBD",
                    "sheet_name": "Other OOB", "network_type": "eth", "row_number": 9,
                },
            ],
        },
    }

    def test_connections_by_type_layout_is_normalized(self):
        result = ai_p2p.load_connections(self.ARTIFACT)
        self.assertEqual(result["total_connections"], 2)
        by_name = {r["source_name"]: r for r in result["connections"]}
        rec = by_name["CLEAF-01"]
        self.assertEqual(rec["connection_type"], "cl-cs")  # taken from the dict key
        self.assertEqual(rec["dest_transceiver"], "")      # missing key filled
        self.assertEqual(rec["cable_length"], "7")
        self.assertTrue(by_name["OOB-SW-01"].get("unresolved"))
        links = ai_p2p.expected_links(result)
        self.assertEqual(len(links), 1)

    def test_artifact_json_file_and_string(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "connections.json"
            path.write_text(json.dumps(self.ARTIFACT), encoding="utf-8")
            from_file = ai_p2p.load_connections(str(path))
        from_string = ai_p2p.load_connections(json.dumps(self.ARTIFACT))
        self.assertEqual(from_file["total_connections"], 2)
        self.assertEqual(from_string["total_connections"], 2)
        self.assertEqual(
            ai_p2p.lookup(from_file, "spine-01", port="swp1s0")[0]["peer_device"],
            "CLEAF-01",
        )

    def test_canonical_dict_round_trips(self):
        canonical = ai_p2p.load_connections(self.ARTIFACT)
        again = ai_p2p.load_connections(canonical)
        self.assertEqual(again["total_connections"], canonical["total_connections"])

    def test_load_connections_rejects_unknown_layouts(self):
        with self.assertRaises(ValueError):
            ai_p2p.load_connections({"foo": "bar"})


class SheetRowCapTest(unittest.TestCase):
    def test_stray_bottom_row_does_not_materialize_a_million_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stray.xlsx"
            build_sparse_xlsx(path, "SU1-LEAF", {
                1: ["SOURCE", None, None, None, "DESTINATION"],
                2: ["RACK", "U", "NAME", "HCA/PORT", "RACK", "U", "NAME", "PORT"],
                3: ["R1", "1", "leaf-01", "1", "R2", "2", "spine-01", "1/1"],
                # stray formatting cell Excel left behind at the sheet bottom
                1048576: ["x"],
            })
            book = ai_p2p.read_workbook(path)
            self.assertLessEqual(len(book["SU1-LEAF"]), ai_p2p.MAX_SHEET_ROWS)
            result = ai_p2p.parse_workbook(path)
            self.assertEqual(result["total_connections"], 1)
            self.assertEqual(result["connections"][0]["dest_name"], "spine-01")


class ExpectedLinksDedupTest(unittest.TestCase):
    """_port_key must collide alias-equivalent spellings (swp41 == 41 == 41/1)."""

    def test_reversed_row_with_breakout_spelling_dedupes(self):
        conns = [
            {"source_name": "LEAF-01", "source_port": "swp41",
             "dest_name": "SPINE-01", "dest_port": "1/1",
             "connection_type": "converged", "network_type": "eth"},
            # same cable, reversed, with the OS spelling swapped for '41/1'
            {"source_name": "SPINE-01", "source_port": "1/1",
             "dest_name": "LEAF-01", "dest_port": "41/1",
             "connection_type": "converged", "network_type": "eth"},
        ]
        self.assertEqual(len(ai_p2p.expected_links(conns)), 1)

    def test_port_key_canonical_forms(self):
        for spelling in ("swp41s0", "41/1", "swp41", "41", "41.0"):
            self.assertEqual(ai_p2p._port_key(spelling), "41/1")
        self.assertEqual(ai_p2p._port_key("swp41s1"), "41/2")
        # three-part breakout mode is ambiguous without group context: kept
        self.assertEqual(ai_p2p._port_key("3/1/2"), "3/1/2")
        self.assertEqual(ai_p2p._port_key("BMC"), "bmc")


class RowClassificationTest(unittest.TestCase):
    def test_lowercase_oob_names_and_eth0_ports_reclassified(self):
        rows = [
            ["SOURCE", None, None, None, "DESTINATION"],
            ["RACK", "U", "NAME", "HCA/PORT", "RACK", "U", "NAME", "PORT"],
            ["R1", "1", "gpu-01", "1", "R2", "1", "oob-spine-01", "1/1"],
            ["R1", "2", "cleaf-01", "eth0", "R2", "2", "cumulus-sw-05", "12"],
            ["R1", "3", "gpu-02", "2", "R2", "3", "cleaf-02", "2/1"],
        ]
        records, _ = ai_p2p._parse_sheet("SU1-GB300-LEAF", rows, None)
        by_src = {r["source_name"]: r for r in records}
        # name-initial lowercase 'oob-...' peer inside a compute sheet
        self.assertEqual(by_src["gpu-01"]["connection_type"], "oob")
        self.assertEqual(by_src["gpu-01"]["network_type"], "eth")
        # eth0 is the Cumulus switch OOB port
        self.assertEqual(by_src["cleaf-01"]["connection_type"], "oob")
        self.assertEqual(by_src["cleaf-01"]["network_type"], "eth")
        # ordinary compute rows keep the sheet classification
        self.assertEqual(by_src["gpu-02"]["connection_type"], "compute")
        self.assertEqual(by_src["gpu-02"]["network_type"], "ib")


def holds(expected, found):
    """Whether ``found`` has everything that ``expected`` names; it may have more."""
    if isinstance(expected, dict):
        return isinstance(found, dict) and all(
            key in found and holds(value, found[key]) for key, value in expected.items())
    if isinstance(expected, list):
        return all(any(holds(one, other) for other in found) for one in expected)
    return expected == found


def check_real_workbooks(case, kind, parse):
    """The design workbooks of real sites, for whoever has some. They are not public.

    NFA_DESIGN_WORKBOOKS names a JSON file that says what the parser has to find:
    {"p2p": [{"file": "plan.xlsx", "at_least": {"connections": 1000},
              "holds": {"skipped_sheets": ["Change Log"], "connections": [{"source_name": "leaf-01", ...}]},
              "lacks": {"connections": [{"sheet_name": "OOB", "network_type": "ib"}]}}], "ipam": [...]}
    """
    if not os.environ.get("NFA_DESIGN_WORKBOOKS"):
        case.skipTest("NFA_DESIGN_WORKBOOKS is not set")
    listed = Path(os.environ["NFA_DESIGN_WORKBOOKS"])
    for expected in json.loads(listed.read_text(encoding="utf-8"))[kind]:
        with case.subTest(file=expected["file"]):
            result = parse(listed.parent / expected["file"], expected)
            for name, least in expected.get("at_least", {}).items():
                case.assertGreaterEqual(len(result[name]), least, name)
            for name, wanted in expected.get("holds", {}).items():
                for one in wanted if isinstance(wanted, list) else [wanted]:
                    case.assertTrue(holds([one] if isinstance(wanted, list) else one, result[name]), (name, one))
            for name, unwanted in expected.get("lacks", {}).items():
                for one in unwanted:
                    case.assertFalse(holds([one], result[name]), (name, one))


class RealWorkbookTest(unittest.TestCase):
    def test_what_the_parser_finds_in_them(self):
        def parse(path, expected):
            result = ai_p2p.parse_workbook(path)
            result["lookup"] = [
                hit for device, port in expected.get("lookup", []) for hit in ai_p2p.lookup(result, device, port=port)]
            if "reference" in expected:
                reference = ai_p2p.load_connections(expected["reference"])
                ratio = result["total_connections"] / reference["total_connections"]
                self.assertTrue(0.8 < ratio < 1.2, ratio)
            return result

        check_real_workbooks(self, "p2p", parse)

    def test_the_list_says_more_and_less(self):
        """The rules of that list, as nobody else runs them."""
        with tempfile.TemporaryDirectory() as tmp:
            build_fixture(Path(tmp) / "plan.xlsx")
            listed = Path(tmp) / "expected.json"
            good = {"file": "plan.xlsx", "at_least": {"connections": 7}, "lookup": [["CLEAF-01", "swp41s0"]],
                    "holds": {"skipped_sheets": ["BOM"], "lookup": [{"peer_device": "SPINE-01", "peer_port": "1/1"}]},
                    "lacks": {"connections": [{"sheet_name": "CLeaf to Spine", "network_type": "ib"}]}}
            for change, passes in (({}, True), ({"at_least": {"connections": 8}}, False),
                                   ({"holds": {"skipped_sheets": ["Index"]}}, False),
                                   ({"lacks": {"connections": [{"network_type": "ib"}]}}, False)):
                with self.subTest(change=change), mock.patch.dict(os.environ, {"NFA_DESIGN_WORKBOOKS": str(listed)}):
                    listed.write_text(json.dumps({"p2p": [{**good, **change}]}), encoding="utf-8")
                    outcome = RealWorkbookTest("test_what_the_parser_finds_in_them").run()
                    self.assertEqual(outcome.wasSuccessful(), passes)


if __name__ == "__main__":
    unittest.main()
