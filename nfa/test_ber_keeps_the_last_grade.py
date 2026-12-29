#!/usr/bin/env python3
"""A port with little traffic keeps its last grade until the next sample is full.

A grade needs 1,000 packets, and after it the count starts again: most ports
of a quiet network were "Not Graded" a few minutes after a clean sample.
"""

import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_audit_beralert_alerts import AlertSiteTestCase, HOST  # noqa: E402

START = int(time.time()) - 40 * 3600


class KeptGradeTests(AlertSiteTestCase):
    def scan(self, minute, packets, errors=0):
        """One collection of swp1 at that minute; returns its row of the export."""
        with mock.patch("time.time", lambda: START + 60 * minute):
            self.collect_ber({"swp1": (packets, 0, errors, 0)})
            self.alerts = self.immediate()
        self.page = (self.results / "ber-analysis.html").read_text()
        (row,) = json.loads((self.results / "export/ber.json").read_text())["rows"]
        return row["status"], row["sample_status"], row["graded_at"] and (row["graded_at"] - START) // 60

    def test_until_the_new_sample_is_complete(self):
        self.assertEqual(self.scan(0, 0), ("UNKNOWN", "baseline", None))
        self.assertEqual(self.scan(10, 400), ("UNKNOWN", "insufficient_traffic", None))
        self.assertEqual(self.scan(20, 1200), ("EXCELLENT", "analyzed", None))
        for minute, packets in ((30, 1500), (40, 1800), (50, 2100)):
            self.assertEqual(self.scan(minute, packets), ("EXCELLENT", "insufficient_traffic", 20))
            self.assertIn('<td data-filter="EXCELLENT"><span class="badge badge-green">EXCELLENT</span> <small title=', self.page)
            self.assertIn(f'<nfa-time at="{START + 20 * 60}" short>', self.page)
            self.assertIn('id="unknown-ports">0<', self.page)
        self.assertEqual(self.scan(60, 2300), ("EXCELLENT", "analyzed", None))
        self.assertNotIn("data-filter=\"EXCELLENT\"", self.page)
        # The timeline reads the history: there the partial samples have no grade
        history = json.loads((self.results / f"ber-history/{HOST}.json").read_text())["history"][f"{HOST}:swp1"]
        self.assertFalse(any(entry.get("status") for entry in history))

    def test_a_warning_stays_until_it_is_measured_again(self):
        self.scan(0, 0)
        self.assertEqual(self.scan(10, 10_000_000, 50)[0], "WARNING")
        self.assertEqual([title for _severity, title, _message in self.alerts.delivered], ["BER Warning"])
        self.assertEqual(self.scan(20, 10_000_300, 50), ("WARNING", "insufficient_traffic", 10))
        self.assertEqual((self.alerts.delivered, self.alerts.get_alert_state(HOST, "ber_health")), ([], "WARNINGS"))
        self.assertEqual(self.scan(30, 10_002_000, 50)[0], "EXCELLENT")
        self.assertEqual([title for _severity, title, _message in self.alerts.delivered], ["BER Recovered"])

    def test_a_link_that_was_down_and_reset_counters_start_over(self):
        for between, reason in (((1200, "idle"), "down"), ((100, "counter_reset"), "reset")):
            with self.subTest(reason):
                self.scan(0, 0)
                self.assertEqual(self.scan(10, 1200)[0], "EXCELLENT")
                self.assertEqual(self.scan(20, between[0]), ("UNKNOWN", between[1], None))
                for minute, more in ((30, 100), (40, 200), (50, 300)):
                    self.assertEqual(self.scan(minute, between[0] + more), ("UNKNOWN", "insufficient_traffic", None))
                for name in ("ber-history", "ber_baseline.json"):
                    path = self.results / name
                    for file in path.glob("*") if path.is_dir() else [path]:
                        file.unlink()

    def test_for_a_day_at_most(self):
        self.scan(0, 0)
        self.scan(10, 1200)
        for hour in range(1, 30):
            wanted = ("EXCELLENT", "insufficient_traffic", 10) if hour <= 24 else ("UNKNOWN", "insufficient_traffic", None)
            self.assertEqual(self.scan(60 * hour, 1200 + 10 * hour), wanted, hour)


if __name__ == "__main__":
    unittest.main()
