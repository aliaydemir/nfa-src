#!/usr/bin/env python3
"""The share of stable ports never reads 100.0% while a port is not stable.

Seen on a fabric of 50,992 ports: the report of the link flaps listed three
warnings and said "100.0%" above them, 99.994% rounded to one decimal. The
dashboard already capped the figure at 99.9 while a port was not stable;
the page, its summary, the line of the run and the count under an analysis
scope did not.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from link_flap_analyzer import LinkFlapAnalyzer, stability_percent  # noqa: E402

NOW = 1_796_826_600.0
HOUR = 3600.0


class StabilityPercentTests(unittest.TestCase):
    def test_the_fabric(self):
        self.assertEqual(stability_percent(50992, 3), 99.9)
        self.assertEqual(stability_percent(50992, 0), 100.0)

    def test_one_port_is_enough(self):
        for total in (2001, 20_000, 1_000_000):
            with self.subTest(total=total):
                self.assertEqual(stability_percent(total, 1), 99.9)

    def test_a_figure_under_the_cap_is_rounded_as_before(self):
        self.assertEqual(stability_percent(2, 1), 50.0)
        self.assertEqual(stability_percent(1000, 1), 99.9)
        self.assertEqual(stability_percent(1000, 2), 99.8)
        self.assertEqual(stability_percent(3, 1), 66.7)
        self.assertEqual(stability_percent(7, 7), 0.0)

    def test_no_port_at_all(self):
        self.assertEqual(stability_percent(0, 0), 0.0)


class PageTests(unittest.TestCase):
    """One port of 2,500 that kept flapping through the day."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.analyzer = LinkFlapAnalyzer(self.tmp.name)
        self.analyzer.thresholds = {"warning_flaps_per_hour": 10, "critical_flaps_per_hour": 20}
        for hours_before, flaps in ((8.0, 0), (4.0, 30), (0.0, 0)):
            with mock.patch("link_flap_analyzer.time.time", return_value=NOW - hours_before * HOUR):
                for number in range(2500):
                    quiet = number != 7
                    self.analyzer.update_carrier_transitions(
                        f"leaf{number // 50:02d}:swp{number % 50 + 1}", 100 if quiet else 100 + 2 * flaps)
        patcher = mock.patch("link_flap_analyzer.time.time", return_value=NOW + 30)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_page_says_99_9(self):
        summary = self.analyzer.get_flap_summary()
        self.assertEqual((summary["total_ports"], len(summary["warning_ports"])), (2500, 1))
        output = str(Path(self.tmp.name) / "link-flap-analysis.html")
        self.analyzer.export_flap_data_for_web(output)
        page = Path(output).read_text(encoding="utf-8")
        self.assertIn('<div class="metric" id="stability-ratio">99.9%</div>', page)
        self.assertIn('data-metric-key="flap_stability_ratio" data-metric-value="99.9"', page)

    def test_a_page_with_no_port_off_says_100(self):
        with tempfile.TemporaryDirectory() as root:
            analyzer = LinkFlapAnalyzer(root)
            for number in range(40):
                analyzer.update_carrier_transitions(f"leaf01:swp{number + 1}", 100)
            output = str(Path(root) / "link-flap-analysis.html")
            analyzer.export_flap_data_for_web(output)
            self.assertIn('id="stability-ratio">100.0%</div>', Path(output).read_text(encoding="utf-8"))


class RunTests(unittest.TestCase):
    def test_the_summary_and_the_line_of_the_run_use_the_same_figure(self):
        source = (SCRIPT_DIR / "process_flap_data.py").read_text(encoding="utf-8")
        self.assertIn("from link_flap_analyzer import LinkFlapAnalyzer, stability_percent", source)
        self.assertEqual(source.count("stability_ratio = stability_percent(read_ports, total_problematic)"), 1)
        self.assertNotIn("round(stability_ratio, 1)", source)
        page = (SCRIPT_DIR / "link_flap_analyzer.py").read_text(encoding="utf-8")
        self.assertEqual(page.count("stability_ratio = stability_percent(read_ports, total_problematic)"), 1)


class ScopeTests(unittest.TestCase):
    """The count the page makes again under an analysis scope (lifecycle-scope.js)."""

    def shown(self, stable, total, unread=0):
        script = (SCRIPT_DIR.parent / "html" / "lifecycle-scope.js").read_text(encoding="utf-8")
        body = script[script.index("    function updateFlap() {"):]
        body = body[:body.index("\n    }\n") + len("\n    }\n")]
        program = """
const shown = {};
const rows = Array.from({length: %d}, (_, index) => ({dataset: {flapStatus: 'ok', status: index < %d ? 'ok' : index < %d ? 'unread' : 'problematic'}}));
const labelled = (selector, name, number, what) => metric(selector, name + (number ? ` (${number} ${what})` : ''));
function scopedRows() { return rows; }
function uniqueDevices() { return 1; }
function metric(selector, value) { shown[selector] = value; }
%s
updateFlap();
process.stdout.write(JSON.stringify(shown));
""" % (total, stable, stable + unread, body)
        result = subprocess.run(["node", "-e", program], capture_output=True, text=True, check=True)
        shown = json.loads(result.stdout)
        self.assertEqual([shown[card] for card in ("#total-ports", "#stable-ports", "#problematic-ports", "#total-ports-card .metric-label")],
                         [total, stable, total - stable - unread, f"Ports and Bonds ({unread} not read)" if unread else "Ports and Bonds"])
        return shown["#stability-ratio"]

    def test_under_a_scope(self):
        self.assertEqual(self.shown(50989, 50992), "99.9%")
        self.assertEqual(self.shown(50992, 50992), "100.0%")
        self.assertEqual(self.shown(1, 2), "50.0%")
        self.assertEqual(self.shown(999, 1000), "99.9%")
        self.assertEqual(self.shown(0, 0), "N/A")
        # The ports of a switch that did not answer were "Stable" here and nowhere else
        self.assertEqual(self.shown(813, 834, 20), "99.9%")
        self.assertEqual(self.shown(814, 834, 20), "100.0%")
        self.assertEqual(self.shown(8, 30, 20), "80.0%")
        self.assertEqual(self.shown(0, 20, 20), "N/A")

    def test_the_script_is_loaded_under_a_new_version(self):
        index = (SCRIPT_DIR.parent / "html" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"lifecycle-scope\.js\?v=([0-9-]+)", index), ["20261230-1"])


if __name__ == "__main__":
    unittest.main()
