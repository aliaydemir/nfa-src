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
L1_SHOW = """Port:  swp1
  phy_received_bits : {received}
  phy_symbol_errors : 0
  raw_ber_magnitude : -9
  raw_ber_coef : 2
  effective_ber_magnitude : -15
  effective_ber_coef : 1
"""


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

    def test_a_clean_reading_of_the_link_does_not_clear_the_frames(self):
        # l1-show answers in every scan, the frames are graded in every third
        page = self.results / "ber-data" / f"{HOST}_l1_show.txt"
        told = []
        for n in range(12):
            page.parent.mkdir(exist_ok=True)
            page.write_text(L1_SHOW.format(received=10 ** 9 * (n + 1)))
            status, sample, graded_at = self.scan(10 * n, 350 * n, 4 * n)
            told += [title for _severity, title, _message in self.alerts.delivered if title.startswith("BER")]
            if n >= 3:
                self.assertEqual((status, graded_at), ("CRITICAL", None if sample == "analyzed" else (n // 3) * 30), n)
            if n % 3 == 1 and n > 3:
                (row,) = json.loads((self.results / "export/ber.json").read_text())["rows"]
                self.assertEqual(row["severity_reasons"], "1 in 88 received frames with errors in the last complete sample")
        self.assertEqual(told, ["BER Critical"])
        history = json.loads((self.results / f"ber-history/{HOST}.json").read_text())["history"][f"{HOST}:swp1"]
        self.assertEqual({entry.get("status") for entry in history if entry["sample_status"] == "insufficient_traffic"}, {None, "good"})

    def test_an_old_reading_of_the_link_does_not_come_back(self):
        # l1-show answers in every second scan; the complete sample has a bad raw rate, every reading after it is good
        page, told = self.results / "ber-data" / f"{HOST}_l1_show.txt", []
        for n in range(12):
            page.parent.mkdir(exist_ok=True)
            page.write_text(L1_SHOW.format(received=10 ** 9 * (n + 1)).replace("magnitude : -9", "magnitude : -5" if n <= 1 else "magnitude : -9")
                            if n % 2 or n == 0 else "")
            status = self.scan(10 * n, 1000 if n == 1 else 1000 + 50 * n if n else 0)[0]
            told += [title for _severity, title, _message in self.alerts.delivered if title.startswith("BER")]
            self.assertEqual(status, {0: "UNKNOWN", 1: "CRITICAL", 2: "CRITICAL"}.get(n, "GOOD"), n)
        self.assertEqual(told, ["BER Critical"])

    def test_the_time_is_that_of_the_reading(self):
        page = self.results / "ber-data" / f"{HOST}_l1_show.txt"
        page.parent.mkdir(exist_ok=True)
        good = L1_SHOW.format(received=10 ** 9)
        for minute, packets, errors, link, wanted in (
                (0, 0, 0, good, "UNKNOWN"), (10, 1200, 0, good, "GOOD"),
                (20, 1250, 0, good.replace("magnitude : -9", "magnitude : -5"), "CRITICAL"), (30, 1300, 0, "", ("CRITICAL", 20)),
                (40, 1350, 0, "", ("CRITICAL", 20)), (50, 11_001_300, 50, good, "WARNING"), (60, 11_001_350, 50, good, ("WARNING", 50)),
                (70, 11_001_400, 50, "", ("WARNING", 50))):
            page.write_text(link)
            status, _sample, graded_at = self.scan(minute, packets, errors)
            self.assertEqual((status, graded_at), wanted if isinstance(wanted, tuple) else (wanted, None), minute)

    def test_a_problem_ends_on_the_timeline_after_a_day_without_the_switch(self):
        million = 1_000_000
        for minute, packets, errors in ((0, 0, 0), (10, million, 0), (20, 2 * million, 50), (20 + 25 * 60, 3 * million, 50)):
            self.scan(minute, packets, errors)
        events = json.loads((self.results / "events/ber.json").read_text())["events"]
        self.assertEqual([event["kind"] for event in events], ["link-errors", "link-errors-ended"])

    def test_a_port_that_gave_errors_and_went_down_is_idle(self):
        self.scan(0, 0)
        self.scan(10, 5000)
        self.assertEqual(self.scan(20, 5100, 15)[0], "CRITICAL")
        for minute in (30, 40):
            self.assertEqual(self.scan(minute, 5100, 15), ("UNKNOWN", "idle", None))
        self.assertEqual(self.scan(50, 5200, 15)[0], "CRITICAL")
        self.assertEqual(self.scan(60, 9_999_999, 15)[0], "WARNING")

    def test_errors_without_a_good_frame_are_not_covered_by_the_last_grade(self):
        self.scan(0, 0)
        self.assertEqual(self.scan(10, 1200)[0], "EXCELLENT")
        with mock.patch("time.time", lambda: START + 1200):
            self.collect_ber({"swp1": (1200, 300, 40, 0)})
        (row,) = json.loads((self.results / "export/ber.json").read_text())["rows"]
        self.assertEqual((row["status"], row["graded_at"]), ("UNKNOWN", None))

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
