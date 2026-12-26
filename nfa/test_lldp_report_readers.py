#!/usr/bin/env python3
"""One LLDP report, counted the same way on every page.

lldp_results.ini has three strict readers: lldp_report.py on the server,
wiring-report.js on the wiring pages and a short one on the start page. The
writer got a last line for a complete run without a port, then a second line
that names the scan, and only the first two readers learned them. The start
page refused every report: LLDP and the overall health read N/A there while
LLDP Results showed every cable in its place.

Here the real writer writes the report, and all three readers get it, whole
and broken. They have to count the same, and to refuse the same.
"""

import importlib.util
import io
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "nfa"))

from lldp_report import LLDPReportError, parse_lldp_report  # noqa: E402

CREATED = "2026-12-26 13-50-03"
SCAN = "0123456789abcdef" * 2
SCAN_LINE = f"# NFA LLDP scan: {SCAN}\n"
EMPTY_LINE = "# NFA LLDP complete: 0 rows\n"

# Both browser readers, on the reports of stdin: the counts, or null for a
# report the page shows as unavailable.
BROWSER = r"""
const fs = require('fs'), vm = require('vm');
const reports = JSON.parse(fs.readFileSync(0, 'utf8'));
const wiring = vm.createContext({});
vm.runInContext(fs.readFileSync('html/wiring-report.js', 'utf8'), wiring);
const page = fs.readFileSync('html/start.html', 'utf8');
const from = page.indexOf('function unavailableLldpSummary() {');
const to = page.indexOf('// A rounded 100.0% must never display', from);
if (from < 0 || to < 0) throw new Error('the reader of the start page has moved');
const start = vm.createContext({});
vm.runInContext(page.slice(from, to), start);
const shown = { SUCCESS: 'successful', FAILED: 'failed', WARNING: 'warnings', 'NO INFO': 'no_info' };
console.log(JSON.stringify(reports.map(text => {
    let pages = null;
    try {
        const rows = wiring.parseLLDPReportData(text);
        pages = { total: rows.length, successful: 0, failed: 0, warnings: 0, no_info: 0 };
        for (const row of rows) pages[shown[wiring.determineLLDPStatus(row).status]] += 1;
    } catch (error) { /* the wiring pages show the report as unreadable */ }
    const summary = start.summarizeLldpReport(text);
    return [pages, summary && { total: summary.totalConnections, successful: summary.successful,
        failed: summary.failed, warnings: summary.warning, no_info: summary.noInfo }];
})));
"""


def load_writer():
    spec = importlib.util.spec_from_file_location("wiring_validator", ROOT / "nfa/lldp-validate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def server(text):
    try:
        return parse_lldp_report(text).counts.as_dict(include_total=True)
    except LLDPReportError:
        return None


@unittest.skipUnless(shutil.which("node"), "node is needed for the readers of the pages")
class LLDPReportReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.writer = load_writer()

    def report(self, results, scan_id=SCAN):
        out = io.StringIO()
        self.writer.write_results_report(out, results, CREATED, scan_id=scan_id)
        return out.getvalue()

    def fabric(self):
        """A cable in its place, a wrong one, one that is down, one without an
        answer, a port with two neighbours and a row without a local port."""
        v = self.writer

        def seen(port, name, remote):
            return {"interface": port, "sys_name": name, "port_id": remote}

        edges = [v.TopologyEdge("leaf-a", port, "spine-a", port) for port in ("swp1", "swp2", "swp3", "swp4", "swp5")]
        neighbors = {
            "leaf-a": [seen("swp1", "spine-a", "swp1"), seen("swp2", "spine-a", "swp9"),
                       seen("swp5", "spine-a", "swp5"), seen("swp5", "spine-a", "swp6")],
            "spine-a": [seen("swp1", "leaf-a", "swp1")],
        }
        ports = {"leaf-a": {"swp1": "UP", "swp2": "UP", "swp3": "DOWN", "swp4": "UP", "swp5": "UP"},
                 "spine-a": {"swp1": "UP", "swp2": "UP", "swp3": "DOWN"}}
        results = v.check_connections(edges, neighbors, ports, managed_devices=["leaf-a", "spine-a"])
        results["leaf-a"].append({"Port": "None", "Status": "Fail", "Exp-Nbr": "spine-a", "Exp-Nbr-Port": "swp7",
                                  "Act-Nbr": "None", "Act-Nbr-Port": "None", "Port-Status": "N/A"})
        return results

    def readers(self, *reports):
        """[(server, wiring pages, start page), ...]"""
        result = subprocess.run(["node", "-e", BROWSER], cwd=ROOT, input=json.dumps(reports),
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [(server(text), *pages) for text, pages in zip(reports, json.loads(result.stdout))]

    def test_every_reader_counts_the_report_of_a_scan(self):
        fabric = self.fabric()
        report = self.report(fabric)
        self.assertEqual(report.splitlines()[:2], [f"Created on {CREATED}", SCAN_LINE.strip()])
        counts, wiring, start = self.readers(report)[0]
        self.assertEqual(counts["total"], sum(map(len, fabric.values())))
        # Each kind of row is in the report: a reader that mixed two of them
        # up would not go unnoticed.
        self.assertTrue(all(counts.values()), counts)
        self.assertEqual((wiring, start), (counts, counts))

    def test_every_reader_counts_a_report_without_the_line_of_the_scan(self):
        counts, wiring, start = self.readers(self.report(self.fabric(), scan_id=None))[0]
        self.assertEqual(counts, server(self.report(self.fabric())))
        self.assertEqual((wiring, start), (counts, counts))

    def test_a_complete_run_without_a_port_is_a_result(self):
        nothing = {"total": 0, "successful": 0, "failed": 0, "warnings": 0, "no_info": 0}
        for scan_id in (SCAN, None):
            report = self.report({"leaf-a": [], "spine-a": []}, scan_id=scan_id)
            self.assertTrue(report.endswith(EMPTY_LINE))
            self.assertEqual(self.readers(report), [(nothing,) * 3])

    def test_every_reader_refuses_a_broken_report(self):
        report = self.report(self.fabric())
        empty = self.report({"leaf-a": []})
        first_row = next(line for line in report.splitlines() if line.startswith("swp1 "))
        broken = {
            "nothing": "",
            "only the head": report[:report.index("=")],
            "cut in a row": report[:report.index(first_row) + len(first_row) // 2],
            "a time that does not exist": report.replace("2026-12-26", "2026-02-30"),
            "no time": report.split("\n", 1)[1],
            "a scan id that is cut": report.replace(SCAN, SCAN[:-1]),
            "a scan id in capitals": report.replace(SCAN, SCAN.upper()),
            "two scans": report.replace(SCAN_LINE, SCAN_LINE * 2),
            "a scan in the middle": report.replace(SCAN_LINE, "").replace(first_row, SCAN_LINE + first_row),
            "an unknown line": report.replace(SCAN_LINE, SCAN_LINE + "# NFA LLDP note: something new\n"),
            "an unknown result": report.replace(first_row, first_row.replace("Pass", "Good")),
            "an unknown port state": report.replace(first_row, first_row[:-2] + "ODD"),
            "a row too many for an empty run": report + EMPTY_LINE,
            "an empty run without a table": empty[:empty.index("=")] + EMPTY_LINE,
            "a table without its rows": empty.replace(EMPTY_LINE, ""),
            "an empty run that goes on": empty + first_row + "\n",
        }
        for name, text in broken.items():
            self.assertNotIn(text, (report, empty), name)
        for name, answer in zip(broken, self.readers(*broken.values())):
            with self.subTest(report=name):
                self.assertEqual(answer, (None, None, None))


if __name__ == "__main__":
    unittest.main()
