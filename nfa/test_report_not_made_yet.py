#!/usr/bin/env python3
"""The menu leads to a report that no scan has made yet.

Until the first scan had ended, thirteen entries of the menu opened the bare
"404 Not Found" of the web server.
"""

import re
import sys
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from test_followup_docs_text import directive, select_location, site_server  # noqa: E402

MENU = (ROOT / "html/index.html").read_text(encoding="utf-8")
PAGE = (ROOT / "html/no-report.html").read_text(encoding="utf-8")


def pages_for_errors(uri):
    """The error pages of the location that answers, and whether it is behind the login."""
    chain, _ = select_location(site_server(), uri)
    pages = next(([statement for statement in block.statements if statement.startswith("error_page ")]
                  for block in reversed(chain) if any(s.startswith("error_page ") for s in block.statements)), [])
    return pages, directive(chain, "auth_request") == "/nfa-session-gate"


class ReportNotMadeYetTests(unittest.TestCase):
    def test_every_report_of_the_menu_has_the_page_and_no_other_file(self):
        reports = set(re.findall(r'href="(/monitor-results/[^"?]+)', MENU))
        self.assertGreaterEqual(len(reports), 12)
        for report in reports:
            # Without "=": that would turn the 404, which programs read, into 200.
            self.assertEqual(pages_for_errors(report),
                             (["error_page 401 /login.html", "error_page 404 /no-report.html"], True), report)
        # Programs read these, and a missing device has another reason.
        for other in ("leaf-01.html", ".nfa-stale", "export/bgp.json", "summary/bgp-summary.json", "bgp-analysis.html.bak"):
            self.assertEqual(pages_for_errors("/monitor-results/" + other), (["error_page 401 /login.html"], True), other)

    def test_a_browser_does_not_keep_it_for_the_next_scan(self):
        chain, exact = select_location(site_server(), "/no-report.html")
        self.assertTrue(exact)
        self.assertIn("internal", chain[-1].statements)
        self.assertEqual(directive(chain, "add_header"), 'Cache-Control "no-store" always')

    def test_it_says_what_to_do(self):
        self.assertIn("No scan yet. Once there are devices under Assets → Edit Devices, the reports appear after the first scan (every 10 minutes by default).", PAGE)
        # It stands in for a file that is protected: nothing of the installation is on it.
        self.assertEqual(re.findall(r'(?:src|href)=("[^"]*"|[^\s>]*)', PAGE), ['"/css/theme.js"'])


if __name__ == "__main__":
    unittest.main()
