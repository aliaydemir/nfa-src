#!/usr/bin/env python3
"""A collection interval shorter than an hour that began before the last hour
counts by the part of it that lies within the hour.

Seen on a fabric that was collected every ten minutes for two hours. A
leaf-spine link flapped five times in forty minutes, and from the eighth
collection on the Flap report and Predictive showed different flaps for its
last hour: 4 and 5 at one end, 2 and 3 at the other, then 0 and 2 at both.

The collections were 568 to 629 seconds apart. The report counted an interval
only when the whole of it lay within the hour, and the sixth interval before
a reading had begun some seconds before the hour as often as not: its "last
hour" was then the last fifty minutes. Two flaps that the link had made
between 50 and 60 minutes before a reading were in no count of the hour.
Predictive counted every interval that had been read within the hour, whole:
at one collection that reached seventy minutes back, and it read a flap of
the hour that was 60 to 70 minutes old. The alerts, which run after
Predictive has scored, counted from their own time and never had more than
five intervals.

Where in an interval its flaps fell is not known. They are taken as spread
evenly over it, as for the last 12 and 24 hours: an interval of 624 seconds
that ended 3,017 seconds before gives 0.93 of its flaps to the hour, and one
that ended 3,585 seconds before 0.02. The report, its grade, the alerts and
Predictive count from the instant the report saved its history with, and
show one number. An interval of an hour or longer is of the hour only when
the whole of it lies within it, as before: collected that seldom, a port
grades by the rate of its newest interval.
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
from link_flap_analyzer import (  # noqa: E402
    FlapStatus,
    LinkFlapAnalyzer,
    flaps_of_the_hour,
)
from predictive_engine import NFASnapshotLoader  # noqa: E402

NOW = 1_797_068_043.0
HOUR = 3600.0
PORT = "spine01:swp1s0"

# Seconds before a reading at which the fabric had been collected, and the
# flaps one end of the link made since the reading before.
THE_EIGHTH_COLLECTION = (
    (4244, 0), (3641, 0), (3017, 1), (2436, 1), (1829, 1), (1232, 2), (629, 0), (0, 0))
THE_NINTH = (
    (4209, 0), (3585, 1), (3004, 1), (2397, 1), (1800, 2), (1197, 0), (568, 0), (0, 0))
THE_ELEVENTH = (
    (4217, 0), (3610, 0), (3013, 2), (2410, 0), (1781, 0), (1213, 0), (607, 0), (0, 0))


def analyzer_in(root):
    analyzer = LinkFlapAnalyzer(str(root))
    analyzer.thresholds = {"warning_flaps_per_hour": 10, "critical_flaps_per_hour": 20}
    return analyzer


def read(analyzer, readings):
    """Collect the port at each (seconds before the last reading, flaps since the reading before)."""
    transitions = 18000
    for seconds_before, flaps in readings:
        transitions += 2 * flaps
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW - seconds_before):
            analyzer.update_carrier_transitions(PORT, transitions)
    analyzer.set_collection_coverage({"spine01"}, {"spine01"})


def saved(analyzer):
    with mock.patch("link_flap_analyzer.time.time", return_value=NOW):
        assert analyzer.save_flap_history()


def column(analyzer, after=0.0):
    with mock.patch("link_flap_analyzer.time.time", return_value=NOW + after):
        return analyzer.calculate_flapping_rate(PORT)["flap_1_hr"]


def graded(analyzer, after=0.0):
    """(status, rate, whether an interval is in it at its rate), ``after`` seconds past the last reading."""
    with mock.patch("link_flap_analyzer.time.time", return_value=NOW + after):
        status = analyzer.get_port_flap_status(PORT)
        rate, from_interval = analyzer._hourly_rate_for_grading(PORT)
    return status, round(rate, 2), from_interval


def alerted(root, after):
    """The flaps of the last hour as the alerts count them, ``after`` seconds past the last reading."""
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
    assert not checker.had_error
    return counts["swp1s0"]


def predicted(root, after=0.0):
    """The flaps of the last hour as Predictive reads them."""
    return NFASnapshotLoader().load(Path(root), now=NOW + after).physical[PORT][-1].flaps_1h


class ShareOfTheHourTests(unittest.TestCase):
    def test_an_interval_within_the_hour_gives_all_its_flaps(self):
        self.assertEqual(flaps_of_the_hour(3, 0.0, 600.0), 3.0)
        self.assertEqual(flaps_of_the_hour(3, 3000.0, 600.0), 3.0)

    def test_an_interval_that_ended_before_the_hour_gives_none(self):
        self.assertEqual(flaps_of_the_hour(3, 3600.0, 600.0), 0.0)
        self.assertEqual(flaps_of_the_hour(3, 3641.0, 603.0), 0.0)

    def test_an_interval_that_began_before_the_hour_gives_its_part(self):
        self.assertEqual(flaps_of_the_hour(6, 3300.0, 600.0), 3.0)
        self.assertAlmostEqual(flaps_of_the_hour(1, 3017.0, 624.0), 0.93, places=2)
        self.assertAlmostEqual(flaps_of_the_hour(1, 3585.0, 624.0), 0.02, places=2)
        self.assertAlmostEqual(flaps_of_the_hour(2, 3013.0, 597.0), 1.97, places=2)

    def test_an_interval_just_under_an_hour(self):
        self.assertAlmostEqual(flaps_of_the_hour(15, 30.0, 3590.0), 14.92, places=2)

    def test_an_interval_of_an_hour_or_longer_is_of_the_hour_only_whole(self):
        self.assertEqual(flaps_of_the_hour(15, 0.0, 3600.0), 15.0)
        self.assertEqual(flaps_of_the_hour(15, 30.0, 3600.0), 0.0)
        self.assertEqual(flaps_of_the_hour(15, 1800.0, 3600.0), 0.0)
        self.assertEqual(flaps_of_the_hour(40, 0.0, 7200.0), 0.0)


class AsTheFabricHadItTests(unittest.TestCase):
    """The report's column, its grade, the alerts and Predictive, of one collection."""

    def numbers(self, readings):
        with tempfile.TemporaryDirectory() as root:
            analyzer = analyzer_in(root)
            read(analyzer, readings)
            saved(analyzer)
            # The page is written seconds after the history, Predictive
            # scores for minutes, and the alerts run after it.
            return (column(analyzer, 3.0), graded(analyzer, 3.0)[1], alerted(root, 240.0), predicted(root, 5.0))

    def test_the_eighth_collection(self):
        # The report read 4: the interval that began 41 seconds before the hour was in no count.
        self.assertEqual(self.numbers(THE_EIGHTH_COLLECTION), (5, 5.0, 5, 5))

    def test_the_ninth(self):
        # Predictive read 5: it took the flap of an interval that ended 3,585 seconds before.
        self.assertEqual(self.numbers(THE_NINTH), (4, 4.0, 4, 4))

    def test_the_eleventh(self):
        # The report read 0 where the link had flapped twice 50 to 60 minutes before.
        self.assertEqual(self.numbers(THE_ELEVENTH), (2, 2.0, 2, 2))

    def test_the_alerts_have_the_hour_of_the_report_however_long_predictive_took(self):
        with tempfile.TemporaryDirectory() as root:
            analyzer = analyzer_in(root)
            read(analyzer, THE_EIGHTH_COLLECTION)
            saved(analyzer)
            # From their own time they had 4 after four minutes and 3 after ten.
            self.assertEqual([alerted(root, after) for after in (3.0, 240.0, 600.0, 1800.0)], [5, 5, 5, 5])

    def test_a_history_saved_more_than_an_hour_before_is_not_the_end_of_the_hour(self):
        with tempfile.TemporaryDirectory() as root:
            analyzer = analyzer_in(root)
            read(analyzer, THE_EIGHTH_COLLECTION)
            saved(analyzer)
            self.assertEqual(alerted(root, HOUR + 60.0), 0)
            self.assertEqual(column(analyzer, HOUR + 60.0), 0)


class CadenceTests(unittest.TestCase):
    def numbers(self, readings):
        with tempfile.TemporaryDirectory() as root:
            analyzer = analyzer_in(root)
            read(analyzer, readings)
            saved(analyzer)
            return column(analyzer, 3.0), graded(analyzer, 3.0), alerted(root, 240.0), predicted(root, 5.0)

    def test_ten_minutes_to_the_second(self):
        # Six intervals lie within the hour and the seventh ended as it began.
        readings = tuple((seconds, 3) for seconds in range(4200, -1, -600))
        self.assertEqual(self.numbers(readings), (18, (FlapStatus.WARNING, 18.0, False), 18, 18))

    def test_every_thirty_minutes(self):
        # The interval before the newest began twelve seconds before the hour: 3.97 of its four flaps.
        readings = ((5420, 0), (3612, 2), (1805, 4), (0, 6))
        self.assertEqual(self.numbers(readings), (10, (FlapStatus.WARNING, 10.0, False), 10, 10))

    def test_twenty_one_flaps_an_hour_are_critical_at_every_collection(self):
        # 18 in the five intervals within the hour, and 2.95 of the three of
        # the one that began ten seconds before it. It read 18, a warning.
        readings = ((4215, 0), (3610, 4), (3004, 3), (2401, 4), (1803, 3), (1199, 4), (601, 3), (0, 4))
        self.assertEqual(self.numbers(readings), (21, (FlapStatus.CRITICAL, 21.0, False), 21, 21))

    def test_nineteen_stay_a_warning(self):
        readings = ((4215, 0), (3610, 4), (3004, 1), (2401, 4), (1803, 3), (1199, 4), (601, 3), (0, 4))
        self.assertEqual(self.numbers(readings), (19, (FlapStatus.WARNING, 19.0, False), 19, 19))

    def test_the_port_that_shows_ten_is_graded_ten(self):
        # 9 within the hour and 0.58 of the one before: the column rounds to 10, and so does the grade.
        readings = ((4500, 0), (3900, 0), (3190, 1), (2401, 0), (1803, 0), (1199, 0), (601, 0), (0, 9))
        self.assertEqual(self.numbers(readings), (10, (FlapStatus.WARNING, 10.0, False), 10, 10))

    def test_a_collection_every_hour_reads_as_before(self):
        # 3,650 seconds are of no hour: the newest interval grades at its rate,
        # and Predictive takes an interval that came some minutes late whole.
        readings = ((7300, 0), (3650, 0), (0, 15))
        self.assertEqual(self.numbers(readings), (0, (FlapStatus.WARNING, 14.79, True), 14.8, 15))

    def test_an_hour_of_flaps_read_an_hour_ago_is_of_no_hour(self):
        readings = ((7300, 0), (3650, 15), (0, 0))
        self.assertEqual(self.numbers(readings), (0, (FlapStatus.OK, 0.0, False), 0, 0))

    def test_collections_hours_apart_read_as_before(self):
        readings = ((30000, 0), (0, 26))
        self.assertEqual(self.numbers(readings)[0], 0)
        self.assertEqual(self.numbers(readings)[3], 0)


class OneInstantTests(unittest.TestCase):
    """The page is written seconds after the history, and the alerts minutes after."""

    # Seven flaps in ten minutes that ended 3,298.3 seconds before: 3.52 of
    # them are of the hour when the history is saved, 3.48 three seconds on.
    READINGS = ((3898.3, 0), (3298.3, 7), (0, 0))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.analyzer = analyzer_in(self.tmp.name)
        read(self.analyzer, self.READINGS)

    def test_the_share_moves_with_the_seconds(self):
        self.assertEqual((column(self.analyzer, 0.0), column(self.analyzer, 3.0)), (4, 3))

    def test_the_page_counts_from_the_instant_the_history_was_saved_with(self):
        saved(self.analyzer)
        self.assertEqual((column(self.analyzer, 3.0), column(self.analyzer, 240.0)), (4, 4))
        self.assertEqual(graded(self.analyzer, 3.0), (FlapStatus.OK, 4.0, False))
        self.assertEqual(predicted(self.tmp.name, 3.0), 4)

    def test_the_alerts_count_from_it_too(self):
        saved(self.analyzer)
        self.assertEqual((alerted(self.tmp.name, 3.0), alerted(self.tmp.name, 600.0)), (4, 4))

    def test_the_export_row_is_the_number_of_predictive(self):
        saved(self.analyzer)
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW + 3.0):
            (row,) = self.analyzer.get_export_rows()
        self.assertEqual(row["flaps_1h"], 4)


class PageTests(unittest.TestCase):
    def test_the_page_says_how_the_hour_is_counted(self):
        with tempfile.TemporaryDirectory() as root:
            analyzer = analyzer_in(root)
            read(analyzer, THE_EIGHTH_COLLECTION)
            saved(analyzer)
            output = str(Path(root) / "link-flap-analysis.html")
            with mock.patch("link_flap_analyzer.time.time", return_value=NOW + 3.0):
                analyzer.export_flap_data_for_web(output)
            page = Path(output).read_text(encoding="utf-8")
        cells = page.split(f'data-port-key="{PORT}"', 1)[1].split("</tr>", 1)[0]
        self.assertIn('<td data-value="5">5</td>', cells)
        self.assertIn(
            "a sampling interval shorter than an hour that began before it counted by the part of it within the hour",
            page)
        self.assertIn("The 1h count takes that part of an interval shorter than an hour", page)
        self.assertIn(
            'data-tooltip="A poll interval shorter than an hour that began before this window '
            'counts by the part of it within the window', page)
        self.assertNotIn("complete sampling intervals within the last hour", page)


if __name__ == "__main__":
    unittest.main()
