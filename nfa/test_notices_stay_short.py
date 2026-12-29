#!/usr/bin/env python3
"""A notice names the first switches and counts the rest.

The inventory of a new fabric has hundreds of switches that do not stand yet.
The Optical report named them all, one below the other, and its table began
7,600 pixels down the page.
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import process_evpn_mh_data
import process_log_data
import process_pfc_ecn_data
from optical_analyzer import OpticalAnalyzer


HOSTS = [f"plan-leaf-{number:03}" for number in range(1, 401)]
FAILURES = {host: "asset status UNREACHABLE" for host in HOSTS}
EACH_ITS_OWN = {host: f"no answer after {number} s" for number, host in enumerate(HOSTS)}


class NoticesStayShortTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.root = Path(temporary.name)
        os.chdir(self.root)

    def check(self, page, start, named, rest):
        notice = page[page.index(start):]
        notice = re.sub(r"<[^>]+>", " ", notice[:notice.index("</div>", 200)])
        self.assertEqual(len(re.findall(r"plan-leaf-\d+", notice)), named)
        self.assertIn(rest, notice)

    def test_evpn_multihoming(self):
        page = process_evpn_mh_data.render_report(
            [], coverage_status="partial", coverage_failures=FAILURES, generated_at=datetime.now(timezone.utc))
        self.check(page, '<div class="coverage-banner">Partial collection: ', 6, "(+394 more)")

    def test_pfc_ecn(self):
        for failures, rest in ((FAILURES, "and 394 more: asset status"), (EACH_ITS_OWN, "(+394 more)")):
            page = process_pfc_ecn_data.render_report([], expected_hosts=401, current_hosts=1, coverage_failures=failures)
            self.check(page, '<div class="notice">Partial PFC/ECN collection. ', 6, rest)

    def test_optical(self):
        for failures, named, rest in ((FAILURES, 6, "and 394 more"), (EACH_ITS_OWN, 10, "and 390 more")):
            analyzer = OpticalAnalyzer(str(self.root), load_history=False)
            analyzer.coverage_missing_hosts, analyzer.coverage_failures = HOSTS, {host: [why] for host, why in failures.items()}
            analyzer.export_optical_data_for_web(str(self.root / "optical.html"))
            page = (self.root / "optical.html").read_text(encoding="utf-8")
            self.check(page, '<p>Other monitoring categories remain current.', named, rest)

    def test_logs(self):
        analyzer = process_log_data.LogAnalyzer(str(self.root))
        analyzer.expected_devices, analyzer.current_devices = set(HOSTS) | {"leaf-01"}, {"leaf-01"}
        analyzer.generate_html_report()
        page = (self.root / "log-analysis.html").read_text(encoding="utf-8")
        self.check(page, '<div class="coverage-banner">Partial collection: 400 device(s) missing', 20, ", +380 more)")


if __name__ == "__main__":
    unittest.main()
