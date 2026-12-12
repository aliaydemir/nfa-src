#!/usr/bin/env python3
"""A port is graded by its newest collection interval, not by twelve hours
spread evenly.

Seen on a fabric that is collected by hand, hours apart: a backend
leaf-spine link flapped 20 times in 14.75 hours, 5 in the next two, 25 in
the 7.7 after and then 26 in the 78 minutes before the last reading, its
routing session down with each. The report of the link flaps graded it OK at
both ends. With no interval under an hour, it took the flaps of the last
twelve hours over twelve hours: 56 / 12 = 4.7 an hour, under the warning of
10, while the newest interval alone was at the critical rate of 20.

The flaps of the intervals that lie within the last hour grade as before.
The interval that ended at the port's last reading and does not fit that
hour counts at its own rate (its flaps as they are when it is shorter than
an hour), and for no longer than it lasted. The alerts read the same.
"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import check_alerts  # noqa: E402
from link_flap_analyzer import FlapStatus, LinkFlapAnalyzer  # noqa: E402
import process_flap_data  # noqa: E402

NOW = 1_796_802_600.0
HOUR = 3600.0
PORT = "spine01:swp17s1"
QUIET = "spine01:swp18s1"

# Hours before the last reading at which the fabric was collected, and the
# flaps the link made since the reading before.
AS_THE_FABRIC_HAD_IT = ((25.78, 0), (11.03, 20), (9.03, 5), (1.3, 25), (0.0, 26))


def analyzer_in(root):
    analyzer = LinkFlapAnalyzer(root)
    analyzer.thresholds = {"warning_flaps_per_hour": 10, "critical_flaps_per_hour": 20}
    return analyzer


def read(analyzer, readings, *, port=PORT, last=NOW):
    """Collect ``port`` at each (hours before the last reading, flaps since the reading before)."""
    transitions = 18000
    for hours_before, flaps in readings:
        transitions += 2 * flaps
        with mock.patch("link_flap_analyzer.time.time", return_value=last - hours_before * HOUR):
            analyzer.update_carrier_transitions(port, transitions)


def graded(analyzer, *, after=30.0, port=PORT):
    """(status, rate, whether an interval is in it at its rate), ``after`` seconds past the last reading."""
    with mock.patch("link_flap_analyzer.time.time", return_value=NOW + after):
        status = analyzer.get_port_flap_status(port)
        rate, from_interval = analyzer._hourly_rate_for_grading(port)
    return status, round(rate, 2), from_interval


class NewestIntervalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.analyzer = analyzer_in(self.tmp.name)

    def test_the_link_as_the_fabric_had_it(self):
        read(self.analyzer, AS_THE_FABRIC_HAD_IT)
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW + 30):
            counters = self.analyzer.calculate_flapping_rate(PORT)
        # No interval fits the hour, and twelve hours hold 57 flaps: the 56
        # of the intervals within them and one of the 14.75 hours before.
        self.assertEqual((counters["flap_1_hr"], counters["flap_12_hrs"]), (0, 57))
        self.assertEqual(graded(self.analyzer), (FlapStatus.CRITICAL, 20.0, True))

    def test_the_reading_before_was_a_slower_link(self):
        # 25 flaps in 7.7 hours: 3.2 an hour, no warning of the hour. (The
        # 30 flaps of the last 24 hours are one of the day.)
        read(self.analyzer, ((24.48, 0), (9.73, 20), (7.73, 5), (0.0, 25)))
        self.assertEqual(graded(self.analyzer), (FlapStatus.WARNING, 3.23, True))
        self.assertTrue(self.analyzer._graded_by_the_day({"flap_24_hrs": 30}, 3.23))

    def test_an_interval_before_the_newest_says_nothing_of_this_hour(self):
        # 15 flaps in one hour, and none in the hour before the reading.
        read(self.analyzer, ((2.0, 0), (1.0, 15), (0.0, 0)))
        self.assertEqual(graded(self.analyzer), (FlapStatus.OK, 0.0, False))

    def test_a_port_read_every_hour(self):
        for flaps, status in ((9, FlapStatus.OK), (10, FlapStatus.WARNING), (19, FlapStatus.WARNING),
                              (20, FlapStatus.CRITICAL)):
            with self.subTest(flaps=flaps):
                with tempfile.TemporaryDirectory() as root:
                    analyzer = analyzer_in(root)
                    read(analyzer, ((3.0, 0), (2.0, 0), (1.0, 0), (0.0, flaps)))
                    self.assertEqual(graded(analyzer), (status, float(flaps), True))

    def test_twelve_quiet_hours_and_one_bad_one(self):
        # Twelve hours spread evenly were 25 / 12 = 2.1 an hour.
        read(self.analyzer, tuple((float(h), 0) for h in range(12, 0, -1)) + ((0.0, 25),))
        self.assertEqual(graded(self.analyzer), (FlapStatus.CRITICAL, 25.0, True))

    def test_a_reading_nothing_has_followed(self):
        # A switch that stopped answering: two hours with 100 flaps, 50 an hour.
        read(self.analyzer, ((4.0, 0), (2.0, 0), (0.0, 100)))
        self.assertEqual(graded(self.analyzer, after=HOUR), (FlapStatus.CRITICAL, 50.0, True))
        self.assertEqual(graded(self.analyzer, after=2 * HOUR), (FlapStatus.CRITICAL, 50.0, True))
        # No rate of the hour is left; the 100 flaps stay a warning of the day.
        self.assertEqual(graded(self.analyzer, after=2 * HOUR + 60), (FlapStatus.WARNING, 0.0, False))

    def test_a_reading_nothing_has_followed_with_few_flaps(self):
        read(self.analyzer, ((4.0, 0), (2.0, 0), (0.0, 19)))
        self.assertEqual(graded(self.analyzer, after=HOUR), (FlapStatus.OK, 9.5, True))
        self.assertEqual(graded(self.analyzer, after=2 * HOUR + 60), (FlapStatus.OK, 0.0, False))

    def test_a_short_interval_once_does_not_hide_a_long_one(self):
        # Two readings twenty minutes apart in the morning, the next eight hours later.
        read(self.analyzer, ((8.67, 0), (8.33, 3), (8.0, 4), (0.0, 100)))
        self.assertTrue(self.analyzer._hourly_window_measurable(PORT))
        self.assertEqual(graded(self.analyzer), (FlapStatus.WARNING, 12.5, True))

    def test_an_interval_just_under_an_hour_read_a_little_late(self):
        # 3,590 seconds and graded 30 seconds after: not within the hour by 20 seconds.
        read(self.analyzer, ((2.0, 0), (3590 / HOUR, 0), (0.0, 15)))
        self.assertEqual(graded(self.analyzer, after=5), (FlapStatus.WARNING, 15.0, False))
        self.assertEqual(graded(self.analyzer, after=30), (FlapStatus.WARNING, 15.0, True))

    def test_a_port_read_every_ten_minutes_is_graded_by_its_hour(self):
        read(self.analyzer, tuple((minutes / 60.0, 3) for minutes in range(70, -1, -10)))
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW + 30):
            counters = self.analyzer.calculate_flapping_rate(PORT)
        # Seven intervals were read. The one that began 70 minutes ago is not
        # within the hour; the one after it began thirty seconds before the
        # hour and gives 2.85 of its three flaps. It gave none, and the hour
        # read 15.
        self.assertEqual(counters["flap_1_hr"], 18)
        self.assertEqual(graded(self.analyzer), (FlapStatus.WARNING, 18.0, False))

    def test_a_flap_carried_from_the_reading_before(self):
        # One transition before the reading and its mate after it: one flap over both intervals.
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW - 4 * HOUR):
            self.analyzer.update_carrier_transitions(PORT, 100)
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW - 2 * HOUR):
            self.analyzer.update_carrier_transitions(PORT, 101)
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW):
            self.analyzer.update_carrier_transitions(PORT, 142)
        # Twenty flaps in two hours and the carried one in four.
        self.assertEqual(graded(self.analyzer), (FlapStatus.WARNING, 10.25, True))

    def test_a_port_with_no_flap_at_all(self):
        read(self.analyzer, ((3.0, 0), (1.5, 0), (0.0, 0)), port=QUIET)
        self.assertEqual(graded(self.analyzer, port=QUIET), (FlapStatus.OK, 0.0, False))


class ReportTests(unittest.TestCase):
    """What the report, the export and the run's own output say of the link."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.analyzer = analyzer_in(self.tmp.name)
        read(self.analyzer, AS_THE_FABRIC_HAD_IT)
        read(self.analyzer, ((1.3, 0), (0.0, 0)), port=QUIET)
        self.at = mock.patch("link_flap_analyzer.time.time", return_value=NOW + 30)
        self.at.start()
        self.addCleanup(self.at.stop)

    def test_the_summary_and_the_anomaly(self):
        summary = self.analyzer.get_flap_summary()
        self.assertEqual([p["port"] for p in summary["critical_ports"]], [PORT])
        self.assertEqual([p["port"] for p in summary["ok_ports"]], [QUIET])
        (anomaly,) = self.analyzer.detect_flap_anomalies()
        self.assertEqual(anomaly["type"], "CRITICAL_FLAPPING")
        self.assertEqual(anomaly["details"]["flap_count_1hr"], 20)
        self.assertEqual(
            anomaly["message"],
            f"Port {PORT} crossed the critical threshold (~20 flaps/hour in the newest collection interval)")
        self.assertTrue(self.analyzer.check_flapping())

    def test_the_line_of_the_run(self):
        summary = self.analyzer.get_flap_summary()
        self.assertEqual(
            process_flap_data._flap_rate_text(self.analyzer, summary["critical_ports"][0]),
            "~20 flaps/hour in the newest collection interval")
        self.assertEqual(
            process_flap_data._flap_rate_text(self.analyzer, summary["ok_ports"][0]), "0 flaps in last hour")

    def test_the_export_row(self):
        rows = {row["interface"]: row for row in self.analyzer.get_export_rows()}
        link = rows["swp17s1"]
        self.assertEqual(
            (link["status"], link["flaps_1h"], link["flaps_12h"], link["flaps_24h"]), ("critical", 0, 57, 74))
        self.assertEqual(rows["swp18s1"]["status"], "ok")

    def test_the_page(self):
        output = str(Path(self.tmp.name) / "link-flap-analysis.html")
        self.analyzer.export_flap_data_for_web(output)
        page = Path(output).read_text(encoding="utf-8")
        row = page.split(f'data-port-key="{PORT}"', 1)[0].rsplit("<tr", 1)[1]
        self.assertIn('data-flap-status="critical"', row)
        cells = page.split(f'data-port-key="{PORT}"', 1)[1].split("</tr>", 1)[0]
        # The hour has no interval of its own: its cell stays a dash, not a count it never had.
        self.assertIn('<td data-value="0">&mdash;</td>', cells)
        self.assertIn("the newest interval at its own hourly rate when it is an hour or longer", page)


class AlertTests(unittest.TestCase):
    """The alerts read the history the report wrote, and grade as it does."""

    def counts(self, readings, *, after=30.0, drop_last_readings=False):
        with tempfile.TemporaryDirectory() as root:
            analyzer = analyzer_in(root)
            read(analyzer, readings)
            with mock.patch("link_flap_analyzer.time.time", return_value=NOW):
                self.assertTrue(analyzer.save_flap_history())
            if drop_last_readings:
                import json
                history = Path(root) / "flap_history.json"
                data = json.loads(history.read_text())
                del data["prev_sample_time"]
                history.write_text(json.dumps(data))
            with mock.patch("link_flap_analyzer.time.time", return_value=NOW + after):
                rate, _ = analyzer._hourly_rate_for_grading(PORT)
            checker = object.__new__(check_alerts.NFAAlerts)
            checker.monitor_results = Path(root)
            checker.had_error = False
            checker._flap_history_loaded = False
            checker._flap_history_index = None
            checker._flap_history_error = None
            stats = {"statuses": {"spine01": "successful"}}
            with (
                mock.patch.object(checker, "get_asset_stats", create=True, return_value=stats),
                mock.patch.object(checker, "get_data_max_age_seconds", create=True, return_value=86400.0),
                mock.patch("check_alerts.time.time", return_value=NOW + after),
            ):
                counts = checker.get_device_flap_counts("spine01", window_seconds=3600)
            self.assertFalse(checker.had_error)
            return counts, rate

    def test_the_link_as_the_fabric_had_it(self):
        counts, rate = self.counts(AS_THE_FABRIC_HAD_IT)
        self.assertEqual(counts, {"swp17s1": 20})
        self.assertEqual(rate, 20.0)

    def test_the_alerts_and_the_report_agree(self):
        for name, readings, after in (
            ("every hour", ((3.0, 0), (2.0, 0), (1.0, 0), (0.0, 15)), 30.0),
            ("hours apart", ((24.48, 0), (9.73, 20), (7.73, 5), (0.0, 25)), 30.0),
            ("quiet newest interval", ((2.0, 0), (1.0, 300), (0.0, 0)), 30.0),
            ("mixed", ((8.67, 0), (8.33, 3), (8.0, 4), (0.0, 100)), 30.0),
            ("every ten minutes", tuple((minutes / 60.0, 3) for minutes in range(70, -1, -10)), 30.0),
            ("just under an hour", ((2.0, 0), (3590 / HOUR, 0), (0.0, 15)), 30.0),
            ("nothing followed", ((4.0, 0), (2.0, 0), (0.0, 100)), 2 * HOUR + 60),
        ):
            with self.subTest(name=name):
                counts, rate = self.counts(readings, after=after)
                self.assertAlmostEqual(float(counts["swp17s1"]), rate, delta=0.05)

    def test_a_history_that_does_not_say_when_the_port_was_last_read(self):
        counts, _ = self.counts(AS_THE_FABRIC_HAD_IT, drop_last_readings=True)
        self.assertEqual(counts, {"swp17s1": 0})


if __name__ == "__main__":
    unittest.main()
