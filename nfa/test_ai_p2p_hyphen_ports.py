#!/usr/bin/env python3
"""A cabling workbook that writes the breakout separator as a hyphen.

Seen with the cabling design of a fabric of 572 switches: the switch ports
were written 64-2 (the second sub-port of port 64, swp64s1 on the switch)
and 31-2-1 (port 31, second group, first sub-port: swp31s2), where other
workbooks write 64/2 and 31/2/1. The design was read, but nothing found a
row by the name the switch gives the port: 41,445 ends of 27,668 cables.

Every reader of a design port takes the hyphen as the slash: the tolerant
aliases and the dedup key, the breakout fit, the device/port index of ai_p2p
and of the LLDP page, and the port names of a generated topology.dot. The
design keeps the port as the workbook wrote it, and a port that is not made
of numbers alone ('BF3-1', '(TAN)1-1') is left alone.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent / "html"))
sys.path.insert(0, str(SCRIPT_DIR))

import ai_generate  # noqa: E402
import ai_p2p  # noqa: E402
from test_ai_p2p import build_xlsx  # noqa: E402

LLDP_HTML = (SCRIPT_DIR.parent / "html" / "lldp.html").read_text(encoding="utf-8")

# [near, near port, far, far port]; the row number of a record is its place
# in this list + 2, as in a sheet with one header row.
ROWS = [
    ["LEAF-01", "64-1", "SPINE-01", "1-1"],        # 2
    ["LEAF-01", "64-2", "SPINE-02", "1-1"],        # 3
    ["LEAF-01", "31-1-1", "srv-01", "ens1f0"],     # 4
    ["LEAF-01", "31-1-2", "srv-02", "ens1f0"],     # 5
    ["LEAF-01", "31-2-1", "srv-03", "ens1f0"],     # 6
    ["LEAF-01", "7", "srv-04", "BF3-1"],           # 7
    ["LEAF-01", "8", "srv-05", "(TAN)1-1"],        # 8
]
PROBES = ["swp64", "swp64s0", "swp64s1", "swp64s2", "64-2", "64/2", "64 - 2",
          "swp31s0", "swp31s1", "swp31s2", "swp31s3", "31-2-1", "31/2/1",
          "swp7", "swp8", "swp1s0", "bf3-1", "bf3/1", "(tan)1-1", "1-1"]
SPELLINGS = ["64-2", "64/2", "64-1", "swp64s1", "swp64", "31-2-1", "31/2/1",
             "1-1-1", " 64 - 2 ", "BF3-1", "(TAN)1-1", "eth1-2", "1-2-3-4",
             "64-", "-2", "64--2", "64-2a", "con", "7"]


def records(rows=ROWS):
    return [{"source_name": a, "source_port": ap, "dest_name": b, "dest_port": bp,
             "connection_type": "compute", "network_type": "eth",
             "sheet_name": "P2P", "row_number": index + 2, "unresolved": False}
            for index, (a, ap, b, bp) in enumerate(rows)]


def with_slashes(rows=ROWS):
    """The same design as a workbook that writes the slash would have it."""
    def slash(port):
        return port.replace("-", "/") if re.fullmatch(r"\d+(-\d+){1,2}", port) else port
    return [[a, slash(ap), b, slash(bp)] for a, ap, b, bp in rows]


def join(rows, live=None, probes=PROBES):
    """{device|probe: row number} of the design rows the probes find."""
    index = ai_p2p.build_port_index(records(rows), live)
    found = {}
    for device in sorted({row[0] for row in rows} | {row[2] for row in rows}):
        for port in probes:
            entry = ai_p2p.lookup_by_device_port(index, device, port)
            if entry is not None:
                found["%s|%s" % (device, port)] = entry["row_number"]
    return found


def edges(dot):
    return {frozenset(((a, ap), (b, bp))) for a, ap, b, bp in re.findall(
        r'^"([^"]+)":"([^"]+)" -- "([^"]+)":"([^"]+)"', dot, re.M)}


def edge(a, ap, b, bp):
    return frozenset(((a, ap), (b, bp)))


class SpellingTests(unittest.TestCase):
    def test_a_hyphen_between_two_numbers_is_the_breakout_slash(self):
        aliases = ai_p2p._port_aliases("64-2")
        self.assertEqual(aliases, ai_p2p._port_aliases("64/2") | {"64-2"})
        self.assertIn("swp64s1", aliases)
        self.assertTrue(aliases & ai_p2p._port_aliases("swp64s1"))
        self.assertFalse(aliases & ai_p2p._port_aliases("swp64s0"))

    def test_the_first_sub_port_also_answers_for_the_unsplit_port(self):
        self.assertIn("swp64", ai_p2p._port_aliases("64-1"))
        self.assertNotIn("swp64", ai_p2p._port_aliases("64-2"))

    def test_three_numbers_are_port_group_and_sub_port(self):
        self.assertEqual(ai_p2p._port_aliases("31-2-1"),
                         ai_p2p._port_aliases("31/2/1") | {"31-2-1"})

    def test_spaces_around_the_hyphen_do_not_hide_it(self):
        self.assertEqual(ai_p2p._port_text(" 64 - 2 "), "64/2")
        self.assertEqual(ai_p2p._port_aliases(" 64 - 2 "), ai_p2p._port_aliases("64-2"))

    def test_a_port_that_is_not_numbers_alone_is_left_as_written(self):
        for port in ("BF3-1", "(TAN)1-1", "eth1-2", "1-2-3-4", "64-", "-2",
                     "64--2", "64-2a", "HA1-A", "con"):
            with self.subTest(port=port):
                self.assertEqual(ai_p2p._port_text(port), port.lower())
                self.assertEqual(ai_p2p._port_aliases(port), {port.lower()})
                self.assertEqual(ai_generate._os_port(port), port)

    def test_a_cable_written_both_ways_is_one_cable(self):
        self.assertEqual(ai_p2p._port_key("64-2"), ai_p2p._port_key("swp64s1"))
        self.assertEqual(ai_p2p._port_key("64-2"), ai_p2p._port_key("64/2"))
        self.assertNotEqual(ai_p2p._port_key("64-2"), ai_p2p._port_key("64-1"))
        twice = records([["LEAF-01", "64-2", "SPINE-02", "1-1"],
                         ["leaf-01", "swp64s1", "spine-02", "swp1s0"],
                         ["LEAF-01", "64-1", "SPINE-01", "1-1"]])
        links = ai_p2p.expected_links(twice)
        self.assertEqual([(link["a_port"], link["b_port"]) for link in links],
                         [("64-2", "1-1"), ("64-1", "1-1")])


class DesignReadTests(unittest.TestCase):
    def test_the_name_the_switch_gives_a_port_finds_its_row(self):
        found = join(ROWS)
        self.assertEqual(
            {port: found.get("LEAF-01|" + port) for port in (
                "swp64", "swp64s0", "swp64s1", "swp64s2",
                "swp31s0", "swp31s1", "swp31s2", "swp31s3", "swp7", "swp8")},
            {"swp64": 2, "swp64s0": 2, "swp64s1": 3, "swp64s2": None,
             "swp31s0": 4, "swp31s1": 5, "swp31s2": 6, "swp31s3": None,
             "swp7": 7, "swp8": 8})
        self.assertEqual(found.get("SPINE-01|swp1s0"), 2)
        self.assertEqual(found.get("SPINE-02|swp1s0"), 3)

    def test_the_port_as_the_workbook_wrote_it_finds_its_row_too(self):
        found = join(ROWS)
        for port, row in (("64-2", 3), ("64/2", 3), ("64 - 2", 3),
                          ("31-2-1", 6), ("31/2/1", 6)):
            with self.subTest(port=port):
                self.assertEqual(found.get("LEAF-01|" + port), row)

    def test_it_is_read_as_the_same_design_written_with_slashes(self):
        self.assertEqual(join(ROWS), join(with_slashes()))
        resolved = ai_p2p.resolve_port_map(records())
        self.assertEqual(resolved, ai_p2p.resolve_port_map(records(with_slashes())))
        self.assertEqual(resolved, {("leaf-01", "31/1/1"): "swp31s0",
                                    ("leaf-01", "31/1/2"): "swp31s1",
                                    ("leaf-01", "31/2/1"): "swp31s2"})

    def test_the_design_keeps_the_port_as_written(self):
        index = ai_p2p.build_port_index(records())
        entry = ai_p2p.lookup_by_device_port(index, "leaf-01", "swp31s2")
        self.assertEqual((entry["port"], entry["peer_device"]), ("31-2-1", "srv-03"))
        entry = ai_p2p.lookup_by_device_port(index, "leaf-01", "swp64s1")
        self.assertEqual((entry["port"], entry["peer_port"]), ("64-2", "1-1"))

    def test_lookup_takes_either_spelling(self):
        for port in ("64-2", "64/2", "swp64s1"):
            with self.subTest(port=port):
                hits = ai_p2p.lookup(records(), "leaf-01", port)
                self.assertEqual([hit["peer_device"] for hit in hits], ["SPINE-02"])

    def test_the_fitted_name_is_found_by_the_written_port(self):
        resolved = ai_p2p.resolve_port_map(records())
        self.assertEqual(ai_p2p.resolved_os_port(resolved, "LEAF-01", "31-2-1"), "swp31s2")
        self.assertEqual(ai_p2p.resolved_os_port(resolved, "LEAF-01", "31/2/1"), "swp31s2")
        self.assertEqual(ai_p2p.resolved_os_port(resolved, "LEAF-01", "64-2"), "")

    def test_the_live_ports_of_the_switch_decide_the_width_of_a_split(self):
        rows = [["LEAF-01", "40-1-1", "srv-01", "ens1f0"],
                ["LEAF-01", "40-2-1", "srv-02", "ens1f0"]]
        live = {"LEAF-01": ["swp40s%d" % sub for sub in range(8)]}
        resolved = ai_p2p.resolve_port_map(records(rows), live)
        self.assertEqual(resolved, {("leaf-01", "40/1/1"): "swp40s0",
                                    ("leaf-01", "40/2/1"): "swp40s4"})
        self.assertEqual(resolved, ai_p2p.resolve_port_map(records(with_slashes(rows)), live))
        index = ai_p2p.build_port_index(records(rows), live)
        self.assertEqual(
            ai_p2p.lookup_by_device_port(index, "LEAF-01", "swp40s4")["row_number"], 3)


class TopologyDotTests(unittest.TestCase):
    def test_the_generated_topology_names_the_ports_as_the_switch_does(self):
        self.assertEqual(ai_generate._os_port("64-2"), "swp64s1")
        self.assertEqual(ai_generate._os_port("64-1"), "swp64s0")
        dot = ai_generate.p2p_to_topology_dot(records())
        self.assertEqual(edges(dot), {
            edge("LEAF-01", "swp64s0", "SPINE-01", "swp1s0"),
            edge("LEAF-01", "swp64s1", "SPINE-02", "swp1s0"),
            edge("LEAF-01", "swp31s0", "srv-01", "ens1f0"),
            edge("LEAF-01", "swp31s1", "srv-02", "ens1f0"),
            edge("LEAF-01", "swp31s2", "srv-03", "ens1f0"),
            edge("LEAF-01", "swp7", "srv-04", "BF3-1"),
            edge("LEAF-01", "swp8", "srv-05", "(TAN)1-1"),
        })
        self.assertEqual(edges(dot), edges(
            ai_generate.p2p_to_topology_dot(records(with_slashes()))))

    def test_links_between_switches_are_told_from_the_rest(self):
        dot = ai_generate.p2p_to_topology_dot(records(), scope="sw-to-sw")
        self.assertEqual(edges(dot), {
            edge("LEAF-01", "swp64s0", "SPINE-01", "swp1s0"),
            edge("LEAF-01", "swp64s1", "SPINE-02", "swp1s0"),
        })


class WorkbookTests(unittest.TestCase):
    HEADER = ["Source Rack", "Source U", "Source Name", "Source Port",
              "Dest Rack", "Dest U", "Dest Name", "Dest Port", "Cable Type"]

    def test_a_workbook_with_hyphen_ports_is_found_by_the_names_of_the_switch(self):
        sheet = [list(self.HEADER)] + [
            ["A1", 40, a, ap, "B1", 20, b, bp, "MPO12"] for a, ap, b, bp in ROWS]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "design.xlsx"
            build_xlsx(path, [("P2P", sheet)])
            result = ai_p2p.parse_workbook(str(path))
        self.assertEqual(result["total_connections"], len(ROWS))
        self.assertEqual([(c["source_port"], c["dest_port"]) for c in result["connections"]],
                         [(ap, bp) for _a, ap, _b, bp in ROWS])
        index = ai_p2p.build_port_index(result)
        for port, peer in (("swp64s0", "SPINE-01"), ("swp64s1", "SPINE-02"),
                           ("swp31s2", "srv-03"), ("swp7", "srv-04")):
            with self.subTest(port=port):
                entry = ai_p2p.lookup_by_device_port(index, "leaf-01", port)
                self.assertIsNotNone(entry)
                self.assertEqual(entry["peer_device"], peer)


def source_between(start, end):
    begin = LLDP_HTML.index(start)
    return LLDP_HTML[begin:LLDP_HTML.index(end, begin)]


def node(script, payload):
    result = subprocess.run(["node", "-e", script], input=json.dumps(payload).encode(),
                            capture_output=True, check=True)
    return json.loads(result.stdout.decode())


@unittest.skipUnless(shutil.which("node"), "Node.js required for the browser mirror")
class LldpPageTests(unittest.TestCase):
    """html/lldp.html reads the design in the browser: it must agree."""

    def test_the_page_gives_a_port_the_same_aliases(self):
        script = ("let portAliasLc = {}, portAliasRevLc = {};\n"
                  + source_between("function cleanPortValue(port)", "function devicesMatch(a, b)")
                  + """
const ports = JSON.parse(require('fs').readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(ports.map(port => Array.from(portAliasesJs(port)).sort())));
""")
        browser = node(script, SPELLINGS)
        self.assertEqual(len(browser), len(SPELLINGS))
        for port, got in zip(SPELLINGS, browser):
            with self.subTest(port=port):
                self.assertEqual(got, sorted(ai_p2p._port_aliases(port)))

    def test_the_page_joins_a_live_port_to_the_same_row(self):
        script = ("""
let allConnections = [];
let portAliasLc = {}, portAliasRevLc = {}, deviceAliasLc = {}, deviceAliasRevLc = {};
const updateCsvExportAvailability = () => {};
""" + source_between("function normalizedValue(value)", "function sameHostname(left, right)")
            + source_between("let p2pDesignStatus = 'loading';", "function setP2pDesignStatus(status)")
            + source_between("function deviceKeysJs(name)", "function loadP2pDesign()")
            + source_between("function activeP2pDesignFor(conn)", "function kvRow(label, value, cls)")
            + """
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(input.cases.map(c => {
    allConnections = Object.keys(c.live || {}).flatMap(device => c.live[device].map(port => (
        { localDevice: device, localPort: port, portStatus: 'UP', actualDevice: null, actualPort: null })));
    buildP2pIndex({ connections: c.records });
    p2pDesignStatus = 'ready';
    const found = {};
    c.devices.forEach(device => input.probes.forEach(port => {
        const entry = activeP2pDesignFor({ localDevice: device, localPort: port });
        if (entry) found[device + '|' + port] = entry.row_number;
    }));
    return found;
})));
""")
        wide = [["LEAF-01", "40-1-1", "srv-01", "ens1f0"],
                ["LEAF-01", "40-2-1", "srv-02", "ens1f0"]]
        live = {"LEAF-01": ["swp40s%d" % sub for sub in range(8)]}
        cases = [(ROWS, None), (with_slashes(), None), (wide, live)]
        probes = PROBES + ["swp40s%d" % sub for sub in range(8)] + ["40-2-1"]
        browser = node(script, {"probes": probes, "cases": [
            {"records": records(rows), "live": inventory,
             "devices": sorted({row[0] for row in rows} | {row[2] for row in rows})}
            for rows, inventory in cases]})
        for (rows, inventory), got in zip(cases, browser):
            self.assertEqual(got, join(rows, inventory, probes))
        self.assertEqual(browser[0]["LEAF-01|swp64s1"], 3)
        self.assertEqual(browser[0]["LEAF-01|swp31s2"], 6)
        self.assertEqual(browser[2]["LEAF-01|swp40s4"], 3)
        self.assertEqual(browser[2]["LEAF-01|40-2-1"], 3)


if __name__ == "__main__":
    unittest.main()
