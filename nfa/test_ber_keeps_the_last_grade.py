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
        # One in 200,000: neither 300 nor 2,000 clean frames say that it is over
        self.assertEqual(self.scan(20, 10_000_300, 50), ("WARNING", "insufficient_traffic", 10))
        self.assertEqual(self.scan(30, 10_002_000, 50), ("WARNING", "analyzed", 10))
        self.assertEqual(self.scan(40, 10_002_500, 50), ("WARNING", "insufficient_traffic", 10))
        self.assertEqual((self.alerts.delivered, self.alerts.get_alert_state(HOST, "ber_health")), ([], "WARNINGS"))
        self.assertEqual(self.scan(50, 31_000_000, 50)[0], "EXCELLENT")
        self.assertEqual([title for _severity, title, _message in self.alerts.delivered], ["BER Recovered"])

    def grades(self, *scans):
        """The grade and the messages of each scan; ``scans`` are (new packets, new errors)."""
        self.scan(0, 0)
        packets = errors = 0
        told = []
        for n, (more, bad) in enumerate(scans, 1):
            packets, errors = packets + more, errors + bad
            status, _sample, graded_at = self.scan(10 * n, packets, errors)
            told.append((status, graded_at, *(title for _severity, title, _message in self.alerts.delivered)))
        return told

    def test_a_port_at_the_limit_is_told_once(self):
        # Ten errored frames in a sample are critical, nine alone were good again
        told = self.grades((10_000, 10), (10_000, 9), (10_000, 12), (10_000, 0), (10_000, 8), (10_000, 1), *[(10_000, 0)] * 9)
        self.assertEqual(told[0], ("CRITICAL", None, "BER Critical"))
        self.assertEqual(told[1:7], [("CRITICAL", 10), ("CRITICAL", None), *[("CRITICAL", 30)] * 4])
        # One in 834 were a hundred in 83,400 frames, and there were nine
        self.assertEqual(told[7:], [("CRITICAL", 30)] * 4 + [("EXCELLENT", None, "BER Recovered")] + [("EXCELLENT", None)] * 3)
        (row,) = json.loads((self.results / "export/ber.json").read_text())["rows"]
        self.assertEqual(row["severity_reasons"], "")

    def test_what_an_earlier_sample_says_is_told_as_such(self):
        self.grades((10_000, 10), (10_000, 9))
        (row,) = json.loads((self.results / "export/ber.json").read_text())["rows"]
        self.assertEqual((row["severity_reasons"], row["delta_rx_errors"]), ("1 in 1,001 received frames with errors in an earlier sample", 9))
        self.assertIn(f'<nfa-time at="{START + 10 * 60}" short>', self.page)

    def test_many_errors_that_stop_end_at_the_next_scan(self):
        self.assertEqual(self.grades((1_000_000, 500), (1_000_000, 0)), [("CRITICAL", None, "BER Critical"), ("EXCELLENT", None, "BER Recovered")])

    def test_critical_is_a_warning_again_when_a_tenth_is_left(self):
        told = self.grades((1_000_000, 120), (1_000_000, 90), (1_000_000, 11), (4_000_000, 20), (1_000_000, 90), (1_000_000, 110))
        self.assertEqual([seen[:2] for seen in told], [
            ("CRITICAL", None), ("CRITICAL", 10), ("WARNING", None), ("WARNING", None), ("WARNING", None), ("CRITICAL", None)])

    def test_the_errors_from_before_a_repair_do_not_count_for_long(self):
        # One in 834, then nearly as many for four hours; the new cable has none
        told = self.grades((10_000, 12), *[(10_000, 9)] * 24, *[(10_000, 0)] * 18)
        self.assertEqual({grade for grade, *_more in told[:25]}, {"CRITICAL"})
        after = [grade for grade, *_more in told[25:]]
        self.assertEqual(after, sorted(after))  # critical, then good for good
        self.assertIn(after.index("EXCELLENT"), range(9, 18))

    def test_one_sample_over_the_limit_is_critical_for_a_day_at_most(self):
        grades = []
        for hour in range(28):
            errors = 30 * hour + (80 if hour >= 2 else 0)
            grades.append(self.scan(60 * hour, 1_000_000 * hour, errors)[::2])
        self.assertEqual(grades, [("UNKNOWN", None), ("WARNING", None), ("CRITICAL", None)] + [("CRITICAL", 120)] * 23 + [("WARNING", None)] * 2)

    def test_errored_frames_do_not_make_a_critical_link_a_warning(self):
        # The frames are a warning by an earlier sample, l1-show answers in every second scan
        page = self.results / "ber-data" / f"{HOST}_l1_show.txt"
        page.parent.mkdir(exist_ok=True)
        for first, (reading, bad) in enumerate((("raw_ber_magnitude : -9", "raw_ber_magnitude : -5"), ("phy_symbol_errors : 0", "phy_symbol_errors : %d000"))):
            start, frames, seen, told = 2000 * first, 11_000_000 * first, [], []
            for n in range(8):
                text = L1_SHOW.format(received=10 ** 9 * (n + 1)).replace(reading, (bad % (3 * n) if "%" in bad else bad) if n > 1 else reading)
                page.write_text(text if n % 2 == 0 or n == 1 else "")
                seen.append(self.scan(start + 10 * n, frames + 10_000_000 * min(n, 1) + 2_000 * n, 50 * first + (50 if n else 0))[::2])
                told += [title for _severity, title, _message in self.alerts.delivered if title.startswith("BER")]
            self.assertEqual(seen[1:], [("WARNING", None), ("CRITICAL", None), ("CRITICAL", start + 20), ("CRITICAL", None),
                                        ("CRITICAL", start + 40), ("CRITICAL", None), ("CRITICAL", start + 60)], reading)
            self.assertEqual(told, ["BER Warning", "BER Critical"])
            # The AI insights read the grades of the history
            history = json.loads((self.results / f"ber-history/{HOST}.json").read_text())["history"][f"{HOST}:swp1"]
            self.assertEqual([record.get("status") or record["grade"] for record in history[-6:]], ["critical"] * 6)
            self.scan(start + 100, frames + 10_016_000, 50 * first + 50)  # the link goes down
            self.scan(start + 110, frames + 10_016_000, 50 * first + 50)

    def test_a_damaged_fault_in_the_history_is_none(self):
        shard = self.results / f"ber-history/{HOST}.json"
        self.grades((10_000, 12), (1_000_000, 9))
        for n, fault in enumerate((3, [], ["x"] * 6, *(["critical", side, share, START + 1200, 0, 0] for side, share in (
                ("rx", 0), ("rx", "0.1"), ("rx", None), (["rx"], 0.1)))), 3):
            whole = json.loads(shard.read_text())
            for record in whole["history"][f"{HOST}:swp1"]:
                record["frame_fault"] = fault
            shard.write_text(json.dumps(whole))
            self.assertEqual(self.scan(10 * n, 990_000 + 10_000 * n, 19 + n), ("GOOD", "analyzed", None), fault)

    def test_a_cable_that_damages_few_frames_on_a_link_without_traffic(self):
        """One in 1,000 where 2,000 frames pass in ten minutes: two errors a scan, and "Good" until the job began."""
        told = self.grades(*[(2_000, 2)] * 7)
        self.assertEqual(told, [("GOOD", None)] * 4 + [("CRITICAL", None, "BER Critical")] + [("CRITICAL", None)] * 2)
        (row,) = json.loads((self.results / "export/ber.json").read_text())["rows"]
        self.assertEqual(row["severity_reasons"], "1 in 1,001 received frames with errors, 10 within the hour")
        # Its new cable: 50 clean scans like these would show it, or the first million frames of the job
        self.assertEqual(self.scan(80, 16_000, 14), ("CRITICAL", "analyzed", 70))
        self.assertEqual(self.scan(90, 1_016_000, 14)[0], "EXCELLENT")
        self.assertEqual([title for _severity, title, _message in self.alerts.delivered], ["BER Recovered"])

    def test_few_errors_that_are_none_in_a_row(self):
        for name, scans in (("one scan without any", [(2_000, 2)] * 4 + [(2_000, 0)] + [(2_000, 2)] * 4), ("under the critical share", [(100_000, 9)] * 8),
                            ("a good link", [(200_000, 1)] * 20), ("a partial sample is a part of the next one", [(500, 1)] * 7)):
            with self.subTest(name):
                self.setUp()
                self.assertEqual({grade for grade, *_more in self.grades(*scans)} - {"UNKNOWN", "EXCELLENT"}, {"GOOD"})

    def test_few_errors_within_the_hour_and_in_one_direction(self):
        def scans(*samples):
            """(minute, new errors received, new errors sent), 2,000 frames each way."""
            self.setUp()
            received = sent = 0
            for n, (minute, rx, tx) in enumerate(((0, 0, 0), *samples)):
                received, sent = received + rx, sent + tx
                with mock.patch("time.time", lambda: START + 60 * minute):
                    self.collect_ber({"swp1": (2_000 * n, 2_000 * n, received, sent)})
                (row,) = json.loads((self.results / "export/ber.json").read_text())["rows"]
            return row["status"]
        self.assertEqual(scans(*[(10 * n, 3, 0) for n in range(1, 5)]), "CRITICAL")
        self.assertEqual(scans(*[(10 * n, *((3, 0) if n % 2 else (0, 3))) for n in range(1, 9)]), "GOOD")
        self.assertEqual(scans((10, 3, 0), (40, 3, 0), (70, 3, 0), (100, 3, 0)), "GOOD")       # nine within an hour
        # With errors both ways those of the worse one count: eight, twelve; sixteen
        self.assertEqual([scans((10, 4, 3), (20, 4, 3)), scans((10, 4, 3), (20, 4, 3), (30, 4, 3)), scans((10, 8, 7), (20, 8, 7))], ["GOOD", "CRITICAL", "CRITICAL"])

    def test_the_other_direction_does_not_end_it(self):
        with mock.patch("time.time", lambda: START):
            self.collect_ber({"swp1": (0, 0, 0, 0)})
        grades = []
        for minute, counters in ((10, (10_000, 10 ** 7, 10, 0)), (20, (20_000, 2 * 10 ** 7, 10, 50)), (30, (3 * 10 ** 6, 3 * 10 ** 7, 10, 100))):
            with mock.patch("time.time", lambda: START + 60 * minute):
                self.collect_ber({"swp1": counters})
            (row,) = json.loads((self.results / "export/ber.json").read_text())["rows"]
            grades.append((row["status"], row["severity_reasons"]))
        self.assertEqual(grades, [
            ("CRITICAL", "1 in 1,001 received frames with errors"),
            ("CRITICAL", "1 in 200,001 sent frames with errors; 1 in 1,001 received frames with errors in an earlier sample"),
            ("WARNING", "1 in 200,001 sent frames with errors")])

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
                self.assertEqual(row["severity_reasons"], "1 in 88 received frames with errors in an earlier sample")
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

    def test_a_bit_error_rate_near_its_limit_is_told_once(self):
        page = self.results / "ber-data" / f"{HOST}_l1_show.txt"
        page.parent.mkdir(exist_ok=True)
        # The limits are 1e-6 and 1e-5; in the fourth scan l1-show does not answer
        rates = ("2e-9", "2e-6", "9e-7", "", "6e-7", "9e-6", "2e-5", "9e-6", "6e-6", "4e-6", "6e-7", "4e-7", "9e-7")
        seen = []
        for n, rate in enumerate(rates):
            coefficient, _, magnitude = rate.partition("e-")
            page.write_text(rate and L1_SHOW.format(received=10 ** 9 * (n + 1)).replace(
                "raw_ber_magnitude : -9\n  raw_ber_coef : 2", f"raw_ber_magnitude : -{magnitude}\n  raw_ber_coef : {coefficient}"))
            grade = self.scan(10 * n, 5000 * n)[0]
            (row,) = json.loads((self.results / "export/ber.json").read_text())["rows"]
            seen.append((rate, grade, row["severity_reasons"], *(
                title for _severity, title, _message in self.alerts.delivered if title.startswith("BER"))))
        self.assertEqual(seen, [
            ("2e-9", "UNKNOWN", ""),
            ("2e-6", "WARNING", "raw PHY BER 2.00e-06", "BER Warning"),
            ("9e-7", "WARNING", "raw PHY BER 9.00e-07, not yet below half its limit"),
            ("", "WARNING", "Awaiting PHY measurement: raw BER"),
            ("6e-7", "WARNING", "raw PHY BER 6.00e-07, not yet below half its limit"),
            ("9e-6", "WARNING", "raw PHY BER 9.00e-06"),
            ("2e-5", "CRITICAL", "raw PHY BER 2.00e-05", "BER Critical"),
            ("9e-6", "CRITICAL", "raw PHY BER 9.00e-06, not yet below half its limit"),
            ("6e-6", "CRITICAL", "raw PHY BER 6.00e-06, not yet below half its limit"),
            ("4e-6", "WARNING", "raw PHY BER 4.00e-06", "BER Warning"),
            ("6e-7", "WARNING", "raw PHY BER 6.00e-07, not yet below half its limit"),
            ("4e-7", "GOOD", "", "BER Recovered"),
            ("9e-7", "GOOD", "")])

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
        # The link that comes back begins without the errors of before
        self.assertEqual(self.scan(50, 5200, 15), ("UNKNOWN", "insufficient_traffic", None))
        self.assertEqual(self.scan(60, 5300, 27)[0], "CRITICAL")
        self.assertEqual(self.scan(70, 5300, 27)[0], "UNKNOWN")
        self.assertEqual(self.scan(80, 9_999_999, 27)[0], "EXCELLENT")

    def test_a_second_scan_at_once_forgets_no_errors(self):
        self.scan(0, 0)
        self.scan(10, 5000)
        self.assertEqual(self.scan(20, 5100, 15)[0], "CRITICAL")
        self.scan(20.1, 5100, 15)  # Run Analysis, before the next frame of a quiet port
        self.assertEqual(self.scan(30, 5200, 15)[0], "CRITICAL")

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

    def test_a_fault_of_the_frames_for_a_day_at_most(self):
        self.scan(0, 0)
        self.scan(10, 10_000_000, 50)
        grades = [self.scan(minute, 10_000_000 + 2_000 * n, 50) for n, minute in enumerate((600, 1440, 1450, 1460), 1)]
        self.assertEqual(grades, [("WARNING", "analyzed", 10)] * 2 + [("EXCELLENT", "analyzed", None)] * 2)

    def test_for_a_day_at_most(self):
        self.scan(0, 0)
        self.scan(10, 1200)
        for hour in range(1, 30):
            wanted = ("EXCELLENT", "insufficient_traffic", 10) if hour <= 24 else ("UNKNOWN", "insufficient_traffic", None)
            self.assertEqual(self.scan(60 * hour, 1200 + 10 * hour), wanted, hour)


if __name__ == "__main__":
    unittest.main()
