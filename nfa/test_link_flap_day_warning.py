#!/usr/bin/env python3
"""A port that kept flapping through the day is a warning whatever its last
hour was.

Seen on a fabric that is collected by hand: a backend leaf-spine link had
flapped 86 times in 24 hours, its routing session down with each, and 10
times in the 66 minutes before the reading. Ten in 66 minutes are 9.1 an
hour, under the warning of 10: the report of the link flaps graded the port
OK at both ends, with 50,990 others, and said every port was stable.
Predictive had both ends critical.

The grade read the last hour alone. A port with 20 or more flaps in the
intervals of the last 24 hours, the mark Predictive calls heavy, is now a
WARNING; CRITICAL stays a matter of the hour. The alerts read the same.
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import check_alerts  # noqa: E402
import link_flap_analyzer  # noqa: E402
from link_flap_analyzer import FLAPS_PER_DAY_WARNING, FlapStatus, LinkFlapAnalyzer  # noqa: E402
import process_flap_data  # noqa: E402

NOW = 1_796_806_560.0
HOUR = 3600.0
PORT = "spine01:swp17s1"

# Hours before the last reading at which the fabric was collected, and the
# flaps the link made since the reading before.
AS_THE_FABRIC_HAD_IT = ((26.88, 0), (12.13, 20), (10.13, 5), (2.4, 25), (1.1, 26), (0.0, 10))


def analyzer_in(root):
    analyzer = LinkFlapAnalyzer(root)
    analyzer.thresholds = {"warning_flaps_per_hour": 10, "critical_flaps_per_hour": 20}
    return analyzer


def read(analyzer, readings, *, port=PORT, last=NOW):
    transitions = 18000
    for hours_before, flaps in readings:
        transitions += 2 * flaps
        with mock.patch("link_flap_analyzer.time.time", return_value=last - hours_before * HOUR):
            analyzer.update_carrier_transitions(port, transitions)


def at(seconds_after=30.0):
    return mock.patch("link_flap_analyzer.time.time", return_value=NOW + seconds_after)


class DayWarningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.analyzer = analyzer_in(self.tmp.name)

    def graded(self, readings, *, seconds_after=30.0, port=PORT):
        with tempfile.TemporaryDirectory() as root:
            analyzer = analyzer_in(root)
            read(analyzer, readings, port=port)
            with at(seconds_after):
                summary = analyzer.get_flap_summary()
                cached = analyzer._port_cache[port]
            status = next(name for name in ("critical", "warning", "ok")
                          if any(p["port"] == port for p in summary[name + "_ports"]))
            return status, cached["counters"]["flap_24_hrs"], round(cached["hourly_rate"], 1), cached["graded_by_the_day"]

    def test_the_mark_is_the_one_predictive_calls_heavy(self):
        self.assertEqual(FLAPS_PER_DAY_WARNING, 20)
        self.assertEqual(check_alerts.LINK_FLAPS_PER_DAY_WARNING, FLAPS_PER_DAY_WARNING)

    def test_the_link_as_the_fabric_had_it(self):
        # Of the 14.75 hours that began 26.9 hours ago 11.9 are within the
        # day, and 16 of their 20 flaps with them: 82 of the 86.
        self.assertEqual(self.graded(AS_THE_FABRIC_HAD_IT), ("warning", 82, 9.1, True))

    def test_nineteen_in_the_day_are_none_and_twenty_are(self):
        self.assertEqual(self.graded(((8.0, 0), (4.0, 10), (0.0, 9))), ("ok", 19, 2.2, False))
        self.assertEqual(self.graded(((8.0, 0), (4.0, 10), (0.0, 10))), ("warning", 20, 2.5, True))

    def test_a_quiet_hour_after_a_bad_night(self):
        # Read every ten minutes: 120 flaps between seven and five hours ago, none since.
        readings = tuple((minutes / 60.0, 10 if 300 <= minutes < 420 else 0) for minutes in range(430, -1, -10))
        self.assertEqual(self.graded(readings), ("warning", 120, 0.0, True))

    def test_the_day_never_makes_a_port_critical(self):
        self.assertEqual(self.graded(((8.0, 0), (4.0, 5000), (0.0, 0))), ("warning", 5000, 0.0, True))

    def test_a_port_over_the_hourly_warning_is_graded_by_the_hour(self):
        self.assertEqual(self.graded(((2.0, 0), (1.0, 30), (0.0, 12))), ("warning", 42, 12.0, False))
        self.assertEqual(self.graded(((2.0, 0), (1.0, 30), (0.0, 25))), ("critical", 55, 25.0, False))

    def test_the_flaps_leave_the_day_as_their_interval_does(self):
        # Its interval of four hours ended four hours before the reading:
        # all of it is within the day for sixteen hours more, half of it
        # after eighteen and none of it after twenty.
        readings = ((8.0, 0), (4.0, 40), (0.0, 0))
        self.assertEqual(self.graded(readings, seconds_after=15 * HOUR), ("warning", 40, 0.0, True))
        self.assertEqual(self.graded(readings, seconds_after=17 * HOUR), ("warning", 30, 0.0, True))
        self.assertEqual(self.graded(readings, seconds_after=18 * HOUR), ("warning", 20, 0.0, True))
        self.assertEqual(self.graded(readings, seconds_after=18.5 * HOUR), ("ok", 15, 0.0, False))
        self.assertEqual(self.graded(readings, seconds_after=20 * HOUR), ("ok", 0, 0.0, False))

    def test_a_port_a_server_took_down_all_day_is_a_warning_too(self):
        readings = tuple((float(hours), 9) for hours in range(11, -1, -1))
        self.assertEqual(self.graded(readings, port="oob01:swp7"), ("warning", 99, 9.0, True))

    def test_the_hourly_warning_switched_off_leaves_the_day(self):
        with tempfile.TemporaryDirectory() as root:
            analyzer = analyzer_in(root)
            analyzer.thresholds = {"warning_flaps_per_hour": 0, "critical_flaps_per_hour": 0}
            read(analyzer, ((2.0, 0), (1.0, 30), (0.0, 30)))
            with at():
                self.assertEqual(analyzer.get_port_flap_status(PORT), FlapStatus.WARNING)


class ReportTests(unittest.TestCase):
    """What the report, the export and the run's own output say of the link."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.analyzer = analyzer_in(self.tmp.name)
        read(self.analyzer, AS_THE_FABRIC_HAD_IT)
        patcher = at()
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_anomaly(self):
        (anomaly,) = self.analyzer.detect_flap_anomalies()
        self.assertEqual((anomaly["type"], anomaly["severity"]), ("WARNING_FLAPPING", "warning"))
        self.assertEqual(
            anomaly["message"], f"Port {PORT} crossed the daily threshold (82 flaps in last 24 hours)")
        self.assertEqual(anomaly["details"]["flap_count_24hr"], 82)
        self.assertEqual(anomaly["details"]["daily_threshold"], 20)
        self.assertEqual(anomaly["details"]["flap_count_1hr"], 9.1)

    def test_an_hourly_warning_says_the_hour(self):
        with tempfile.TemporaryDirectory() as root:
            analyzer = analyzer_in(root)
            read(analyzer, ((2.0, 0), (1.0, 30), (0.0, 12)))
            (anomaly,) = analyzer.detect_flap_anomalies()
        self.assertEqual(
            anomaly["message"],
            f"Port {PORT} crossed the warning threshold (~12 flaps/hour in the newest collection interval)")
        self.assertNotIn("flap_count_24hr", anomaly["details"])

    def test_the_line_of_the_run(self):
        summary = self.analyzer.get_flap_summary()
        self.assertEqual(
            process_flap_data._flap_rate_text(self.analyzer, summary["warning_ports"][0]),
            "82 flaps in last 24 hours")

    def test_the_export_row(self):
        (row,) = self.analyzer.get_export_rows()
        self.assertEqual((row["status"], row["flaps_1h"], row["flaps_24h"]), ("warning", 0, 82))

    def test_the_page(self):
        output = str(Path(self.tmp.name) / "link-flap-analysis.html")
        self.analyzer.export_flap_data_for_web(output)
        page = Path(output).read_text(encoding="utf-8")
        row = page.split(f'data-port-key="{PORT}"', 1)[0].rsplit("<tr", 1)[1]
        self.assertIn('data-flap-status="warning"', row)
        self.assertIn("<td>Daily Warning</td><td>20+ flaps/24 hours</td>", page)
        self.assertNotIn("__FLAP_DAILY_THRESHOLD__", page)


class AlertTests(unittest.TestCase):
    """The alerts grade as the report does."""

    def checked(self, readings, *, seconds_after=30.0):
        with tempfile.TemporaryDirectory() as root:
            analyzer = analyzer_in(root)
            read(analyzer, readings)
            analyzer.set_collection_coverage({"spine01"}, {"spine01"})
            # The collection that is graded saved the history: the report
            # and the alerts count the day from that instant.
            with at(seconds_after):
                self.assertTrue(analyzer.save_flap_history())
                report = analyzer.get_port_flap_status(PORT)
            checker = object.__new__(check_alerts.NFAAlerts)
            checker.monitor_results, checker.state_dir = Path(root), Path(root)
            checker.config = {"frequency": {"send_recovery": True}}
            checker.had_error = False
            checker._flap_history_loaded = False
            checker._flap_history_index = None
            checker._flap_history_error = None
            with (
                mock.patch.object(checker, "get_asset_stats", return_value={"statuses": {"spine01": "successful"}}),
                mock.patch.object(checker, "get_data_max_age_seconds", return_value=7 * 86400.0),
                mock.patch.object(checker, "get_device_bgp_status", return_value="unknown"),
                mock.patch.object(checker, "get_device_bgp_flap_counts", return_value=None),
                mock.patch.object(checker, "get_device_bgp_update_storms", return_value=None),
                mock.patch.object(checker, "check_processed_network_alerts", return_value=True),
                mock.patch.object(checker, "should_send_alert", return_value=True),
                mock.patch.object(checker, "send_stateful_notification", return_value=True) as notify,
                mock.patch("check_alerts.time.time", return_value=NOW + seconds_after),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                status = checker.get_device_flap_status("spine01")
                warnings = checker.get_device_flap_day_warnings("spine01")
                checker.check_network_alerts("spine01")
            self.assertFalse(checker.had_error)
            sent = [call.args[:3] for call in notify.call_args_list if call.args[4] == "link_flaps"]
            return report, status, warnings, sent

    def test_the_link_as_the_fabric_had_it(self):
        report, status, warnings, sent = self.checked(AS_THE_FABRIC_HAD_IT)
        self.assertEqual(report, FlapStatus.WARNING)
        self.assertEqual(status, "warnings")
        self.assertEqual(warnings, {"swp17s1": 82})
        self.assertEqual(sent, [(
            "⚠️ High Link Flapping", "Interfaces with high flaps: swp17s1: 82 in 24 hours", "WARNING")])

    def test_an_interval_that_began_before_the_day_counts_by_its_share(self):
        # 147 flaps in 409 minutes that began three minutes before the day.
        readings = ((25.0, 0), (24.05, 21), (17.23, 147), (14.83, 0), (12.32, 4), (0.0, 0))
        report, status, warnings, _ = self.checked(readings, seconds_after=0.0)
        self.assertEqual(report, FlapStatus.WARNING)
        self.assertEqual((status, warnings), ("warnings", {"swp17s1": 150}))

    def test_nineteen_in_the_day_are_no_alert(self):
        report, status, warnings, sent = self.checked(((8.0, 0), (4.0, 10), (0.0, 9)))
        self.assertEqual(report, FlapStatus.OK)
        self.assertEqual((status, warnings), ("stable", {}))
        self.assertEqual([args[2] for args in sent], ["RECOVERED"])

    def test_an_hourly_warning_is_named_by_its_hour(self):
        report, status, warnings, sent = self.checked(((2.0, 0), (1.0, 30), (0.0, 12)))
        self.assertEqual(report, FlapStatus.WARNING)
        self.assertEqual(status, "warnings")
        self.assertEqual(sent, [("⚠️ High Link Flapping", "Interfaces with high flaps: swp17s1: 12", "WARNING")])

    def test_a_critical_hour_stays_critical(self):
        report, status, _, sent = self.checked(((2.0, 0), (1.0, 30), (0.0, 25)))
        self.assertEqual(report, FlapStatus.CRITICAL)
        self.assertEqual(status, "critical")
        self.assertEqual([args[2] for args in sent], ["CRITICAL"])

    def test_rounding_the_hourly_rate_cannot_raise_the_alert_grade(self):
        # 10 and 20 in 3605 seconds are 9.986 and 19.972 per hour.
        # Rounded to one decimal both would reach the next threshold.
        for seconds in (3600, 3605, 3620):
            for count in (10, 20):
                with self.subTest(seconds=seconds, count=count):
                    report, status, _, sent = self.checked(((seconds / HOUR, 0), (0.0, count)))
                    if seconds == 3600:
                        expected = FlapStatus.WARNING if count == 10 else FlapStatus.CRITICAL
                    else:
                        expected = FlapStatus.OK if count == 10 else FlapStatus.WARNING
                    self.assertEqual(report, expected)
                    self.assertEqual((status, [args[2] for args in sent]), {
                        FlapStatus.OK: ("stable", ["RECOVERED"]),
                        FlapStatus.WARNING: ("warnings", ["WARNING"]),
                        FlapStatus.CRITICAL: ("critical", ["CRITICAL"]),
                    }[report])

    def test_the_alerts_and_the_report_agree_on_the_day(self):
        for name, readings, seconds_after in (
            ("the fabric", AS_THE_FABRIC_HAD_IT, 30.0),
            ("twenty", ((8.0, 0), (4.0, 10), (0.0, 10)), 30.0),
            ("nineteen", ((8.0, 0), (4.0, 10), (0.0, 9)), 30.0),
            ("left the day", ((8.0, 0), (4.0, 40), (0.0, 0)), 20 * HOUR + 60),
            ("leaving the day", ((8.0, 0), (4.0, 40), (0.0, 0)), 18.5 * HOUR),
            ("half in the day", ((8.0, 0), (4.0, 40), (0.0, 0)), 18 * HOUR),
            ("still in the day", ((8.0, 0), (4.0, 40), (0.0, 0)), 15 * HOUR),
        ):
            with self.subTest(name=name):
                report, status, _, _ = self.checked(readings, seconds_after=seconds_after)
                self.assertEqual(
                    report, FlapStatus.OK if name in ("nineteen", "left the day", "leaving the day")
                    else FlapStatus.WARNING)
                self.assertEqual(
                    status, {FlapStatus.WARNING: "warnings", FlapStatus.OK: "stable"}[report])


class EventOfTheTimelineTests(unittest.TestCase):
    def severities(self, critical, *flaps):
        """The events of collections ten minutes apart with so many flaps in each."""
        with tempfile.TemporaryDirectory() as root:
            analyzer = analyzer_in(root)
            analyzer.thresholds["critical_flaps_per_hour"] = critical
            read(analyzer, [((len(flaps) - at) / 6, count) for at, count in enumerate((0, *flaps))])
            return [event["severity"] for event in analyzer.cycle_events]

    def test_it_is_critical_when_the_port_is(self):
        """Five flaps were critical there, while the page called the port OK."""
        self.assertEqual(self.severities(20, 5), ["warning"])
        self.assertEqual(self.severities(20, 5, 5, 5, 5), ["warning"] * 3 + ["critical"])
        self.assertEqual(self.severities(20, 25), ["critical"])
        self.assertEqual(self.severities(0, 25), ["warning"])      # this grade is switched off


if __name__ == "__main__":
    unittest.main()
