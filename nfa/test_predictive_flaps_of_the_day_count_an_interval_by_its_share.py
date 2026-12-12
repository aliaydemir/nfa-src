#!/usr/bin/env python3
"""A collection interval that began before the last 24 hours counts by the
part of it that lies within them.

Seen twice on a fabric that is collected by hand, at uneven times.

Every interval whose end lay within the 24 hours once counted whole in
Predictive. A collection interval of 14.75 hours had ended 23 hours 46
minutes before the newest reading, and 24 leaf ports to three servers that
were being installed read 21 to 26 flaps a day where the report of the link
flaps read 12 to 17; eight ports of the out-of-band leaves that had not
flapped since read 20 to 26 where the report read 0. Twenty a day is the
mark of a WARNING.

Then an interval counted only when the whole of it lay within the 24 hours,
in the report and in Predictive. A port to a jump host read 151 flaps in 24
hours and, twenty minutes later, 4: an interval of 409 minutes with 147 of
them had begun three minutes before those 24 hours. The port was OK in the
report and out of Predictive's list, with 209 others whose count fell, and
705 of the 1,818 flaps of that day were in no count.

Where in an interval its flaps fell is not known. They are taken as spread
evenly over it: the 14.75 hours give 0.14 of nine flaps to the day, the 409
minutes 145.9 of 147. The report, Predictive and the alerts count from one
instant, the one the report saved its history with, and show one number.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import check_alerts  # noqa: E402
from link_flap_analyzer import FlapPeriod, LinkFlapAnalyzer, flaps_within  # noqa: E402
from predictive_engine import (  # noqa: E402
    FeatureExtractor,
    NFASnapshotLoader,
    PredictiveRiskModel,
)

NOW = 1_796_848_380.0
HOUR = 3600.0
DAY = 24 * HOUR
PORT = "leaf01:swp1s0"
PEERS = tuple(f"leaf01:swp{number}s0" for number in range(2, 9))

# The intervals of that day with flaps, as (began, ended, flaps), in hours
# before the newest reading.
A_SERVER_PORT = ((38.52, 23.77, 9), (23.77, 21.75, 5), (21.75, 14.02, 3), (6.07, 0.0, 9))
AN_OOB_PORT = ((38.52, 23.77, 22),)
# The port to the jump host, and the same twenty minutes before.
A_JUMP_HOST_PORT = ((25.0, 24.05, 21), (24.05, 17.23, 147), (14.83, 12.32, 4))
TWENTY_MINUTES_BEFORE = tuple((began - 1 / 3, ended - 1 / 3, flaps) for began, ended, flaps in A_JUMP_HOST_PORT)


def entry(began, ended, flaps):
    """What the report keeps of an interval: its end, the counter, its flaps, its start and length."""
    end = NOW - ended * HOUR
    start = NOW - began * HOUR
    return [end, 18000, flaps, start, end - start]


def loaded(entries, *, peers=()):
    """The snapshot of a collection whose flap history holds ``entries`` for the port."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "monitor-results"
        root.mkdir()
        (root / "flap_history.json").write_text(json.dumps({
            "last_update": NOW,
            "flapping_hist": {PORT: list(entries), **{peer: [] for peer in peers}},
            "carrier_transitions_stats": {port: 18000 for port in (PORT, *peers)},
        }))
        return NFASnapshotLoader().load(root, now=NOW)


def flaps_of(entries):
    """(in the last hour, in the last 24 hours) as Predictive reads them."""
    sample = loaded(entries).physical[PORT][-1]
    return sample.flaps_1h, sample.flaps_24h


def readings_of(intervals):
    """The collections that left ``intervals``: (hours before the newest, flaps since the one before)."""
    readings = []
    for began, ended, flaps in intervals:
        if not readings or readings[-1][0] != began:
            readings.append((began, 0))
        readings.append((ended, flaps))
    if readings[-1][0] != 0.0:
        readings.append((0.0, 0))
    return tuple(readings)


class ShareTests(unittest.TestCase):
    def test_an_interval_within_the_window_gives_all_its_flaps(self):
        self.assertEqual(flaps_within(9, 2 * HOUR, 4 * HOUR, DAY), 9.0)
        self.assertEqual(flaps_within(9, 20 * HOUR, 4 * HOUR, DAY), 9.0)

    def test_an_interval_that_ended_before_the_window_gives_none(self):
        self.assertEqual(flaps_within(9, DAY, 4 * HOUR, DAY), 0.0)
        self.assertEqual(flaps_within(9, 30 * HOUR, 4 * HOUR, DAY), 0.0)

    def test_an_interval_that_began_before_the_window_gives_its_part(self):
        self.assertEqual(flaps_within(40, 22 * HOUR, 4 * HOUR, DAY), 20.0)
        self.assertEqual(flaps_within(40, 23 * HOUR, 4 * HOUR, DAY), 10.0)
        self.assertAlmostEqual(flaps_within(9, 23.77 * HOUR, 14.75 * HOUR, DAY), 0.14, places=2)
        self.assertAlmostEqual(flaps_within(147, 17.23 * HOUR, 6.82 * HOUR, DAY), 145.92, places=2)

    def test_an_interval_of_no_length_counts_by_its_age(self):
        self.assertEqual(flaps_within(3, DAY, 0.0, DAY), 3.0)
        self.assertEqual(flaps_within(3, DAY + 1, 0.0, DAY), 0.0)

    def test_the_twelve_hours_count_the_same_way(self):
        self.assertEqual(flaps_within(40, 10 * HOUR, 4 * HOUR, FlapPeriod.FLAP_12_HRS.value), 20.0)


class FlapsOfTheDayTests(unittest.TestCase):
    def test_the_port_to_a_server_as_the_fabric_had_it(self):
        # 26 with all of the interval that began 38.5 hours before.
        self.assertEqual(flaps_of([entry(*interval) for interval in A_SERVER_PORT]), (0, 17))

    def test_the_port_that_had_not_flapped_since(self):
        self.assertEqual(flaps_of([entry(*interval) for interval in AN_OOB_PORT]), (0, 0))

    def test_the_port_to_the_jump_host_as_the_fabric_had_it(self):
        # 4 without the interval that began three minutes before the day.
        self.assertEqual(flaps_of([entry(*interval) for interval in A_JUMP_HOST_PORT]), (0, 150))

    def test_twenty_minutes_do_not_take_a_day_of_flaps(self):
        # 151 and 4 when an interval counted only whole.
        self.assertEqual(flaps_of([entry(*interval) for interval in TWENTY_MINUTES_BEFORE]), (0, 157))
        self.assertEqual(flaps_of([entry(*interval) for interval in A_JUMP_HOST_PORT]), (0, 150))

    def test_an_interval_that_lies_whole_in_the_day_counts(self):
        self.assertEqual(flaps_of([entry(23.9, 23.77, 4)]), (0, 4))
        self.assertEqual(flaps_of([entry(24.0, 23.0, 4)]), (0, 4))

    def test_an_interval_that_began_before_the_day_counts_by_its_share(self):
        self.assertEqual(flaps_of([entry(25.0, 23.0, 4)]), (0, 2))
        self.assertEqual(flaps_of([entry(27.0, 23.0, 40)]), (0, 10))
        self.assertEqual(flaps_of([entry(24.02, 23.0, 4)]), (0, 4))
        self.assertEqual(flaps_of([entry(25.0, 23.0, 4), entry(23.0, 22.0, 6)]), (0, 8))

    def test_a_share_is_rounded_to_a_whole_flap(self):
        self.assertEqual(flaps_of([entry(30.0, 22.0, 1)]), (0, 0))
        self.assertEqual(flaps_of([entry(26.0, 22.0, 1)]), (0, 1))
        self.assertEqual(flaps_of([entry(27.0, 22.0, 2)]), (0, 1))
        # The shares of a port are added before they are rounded.
        self.assertEqual(flaps_of([entry(30.0, 22.0, 1), entry(22.0, 21.0, 0), entry(21.0, 20.0, 3)]), (0, 3))

    def test_an_interval_that_ended_before_the_day_does_not(self):
        self.assertEqual(flaps_of([entry(25.0, 24.5, 4)]), (0, 0))
        self.assertEqual(flaps_of([entry(25.0, 24.0, 4)]), (0, 0))

    def test_every_interval_of_a_day_at_ten_minutes(self):
        # The last hour takes its six intervals. It took a seventh, which had
        # ended as the hour began, while every interval read within it counted.
        day = [entry((index + 1) / 6.0, index / 6.0, 1) for index in range(150)]
        self.assertEqual(flaps_of(day), (6, 144))

    def test_an_entry_without_its_interval_counts_by_its_age(self):
        # What the report wrote before it kept the intervals.
        self.assertEqual(flaps_of([[NOW - 23.0 * HOUR, 18000, 5]]), (0, 5))
        self.assertEqual(flaps_of([[NOW - 0.5 * HOUR, 18000, 5]]), (5, 5))
        self.assertEqual(flaps_of([[NOW - 25.0 * HOUR, 18000, 5]]), (0, 0))

    def test_the_last_hour_reads_as_before(self):
        self.assertEqual(flaps_of([entry(1.0, 0.0, 3)]), (3, 3))
        self.assertEqual(flaps_of([entry(6.07, 0.0, 7)]), (0, 7))


class ReportTests(unittest.TestCase):
    """The 24 hours of Predictive and the 24h column of the report."""

    SHAPES = (
        ("a port to a server", ((38.52, 0), (23.77, 9), (21.75, 5), (14.02, 3), (6.07, 0), (0.0, 9)), 17),
        ("a port that had not flapped since", ((38.52, 0), (23.77, 22), (21.75, 0), (0.0, 0)), 0),
        ("a port to a jump host", readings_of(A_JUMP_HOST_PORT), 150),
        ("the same twenty minutes before", readings_of(TWENTY_MINUTES_BEFORE), 157),
        ("a link that flapped all day", ((23.5, 0), (12.13, 20), (10.13, 5), (2.4, 25), (1.1, 26), (0.0, 10)), 86),
        ("an hour at ten minutes", tuple((index / 6.0, 2) for index in range(6, -1, -1)), 12),
        ("one interval of thirty hours", ((30.0, 0), (0.0, 40)), 32),
    )

    def collected(self, root, readings):
        analyzer = LinkFlapAnalyzer(str(root))
        transitions = 18000
        for hours_before, since in readings:
            transitions += 2 * since
            with mock.patch("link_flap_analyzer.time.time", return_value=NOW - hours_before * HOUR):
                analyzer.update_carrier_transitions(PORT, transitions)
        return analyzer

    def test_the_two_show_one_number(self):
        for name, readings, flaps in self.SHAPES:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "monitor-results"
                root.mkdir()
                analyzer = self.collected(root, readings)
                with mock.patch("link_flap_analyzer.time.time", return_value=NOW):
                    report = analyzer.calculate_flapping_rate(PORT)["flap_24_hrs"]
                    self.assertTrue(analyzer.save_flap_history())
                self.assertEqual(report, flaps)
                self.assertEqual(NFASnapshotLoader().load(root, now=NOW).physical[PORT][-1].flaps_24h, report)

    def test_the_twelve_hours_of_the_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            analyzer = self.collected(tmp, ((16.0, 0), (8.0, 40), (0.0, 0)))
            with mock.patch("link_flap_analyzer.time.time", return_value=NOW):
                counters = analyzer.calculate_flapping_rate(PORT)
        # Half of the eight hours lie within the twelve, all of them within the day.
        self.assertEqual((counters["flap_1_hr"], counters["flap_12_hrs"], counters["flap_24_hrs"]), (0, 20, 40))

    def test_an_interval_of_an_hour_is_of_no_shorter_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            analyzer = self.collected(tmp, ((1.5, 0), (0.5, 40), (0.0, 0)))
            with mock.patch("link_flap_analyzer.time.time", return_value=NOW):
                counters = analyzer.calculate_flapping_rate(PORT)
        # An hour that began 90 minutes ago is in no hour, and in no minute.
        self.assertEqual(
            [counters[name] for name in ("flap_30_sec", "flap_1_min", "flap_5_min", "flap_1_hr")], [0, 0, 0, 0])
        self.assertEqual((counters["flap_12_hrs"], counters["flap_24_hrs"]), (40, 40))


class OneInstantTests(unittest.TestCase):
    """The page is written seconds after the history, and the alerts minutes after."""

    # 147 flaps in 409 minutes, their share of the day 100.505 when the
    # history is saved and 100.487 three seconds later.
    LENGTH = 24540.0
    AGE = DAY - 100.505 * LENGTH / 147

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.analyzer = LinkFlapAnalyzer(str(self.root))
        for at, transitions in ((NOW - self.AGE - self.LENGTH, 18000), (NOW - self.AGE, 18294), (NOW, 18294)):
            with mock.patch("link_flap_analyzer.time.time", return_value=at):
                self.analyzer.update_carrier_transitions(PORT, transitions)
        self.analyzer.set_collection_coverage({"leaf01"}, {"leaf01"})

    def saved(self):
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW):
            self.assertTrue(self.analyzer.save_flap_history())

    def report(self, seconds_after):
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW + seconds_after):
            return self.analyzer.calculate_flapping_rate(PORT)["flap_24_hrs"]

    def alerts(self, seconds_after):
        checker = object.__new__(check_alerts.NFAAlerts)
        checker.monitor_results = self.root
        checker.config = {}
        checker.had_error = False
        checker._flap_history_loaded = False
        checker._flap_history_index = None
        checker._flap_history_error = None
        with (
            mock.patch.object(checker, "get_asset_stats", return_value={"statuses": {"leaf01": "successful"}}),
            mock.patch.object(checker, "get_data_max_age_seconds", return_value=1800.0),
            mock.patch("check_alerts.time.time", return_value=NOW + seconds_after),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            warnings = checker.get_device_flap_day_warnings("leaf01")
        self.assertFalse(checker.had_error)
        return warnings

    def test_the_share_moves_with_the_seconds(self):
        self.assertEqual((self.report(0.0), self.report(3.0)), (101, 100))

    def test_the_page_counts_from_the_instant_the_history_was_saved_with(self):
        self.saved()
        self.assertEqual(self.report(3.0), 101)
        self.assertEqual(self.report(240.0), 101)
        self.assertEqual(NFASnapshotLoader().load(self.root, now=NOW + 3.0).physical[PORT][-1].flaps_24h, 101)

    def test_the_alerts_count_from_it_too(self):
        self.saved()
        self.assertEqual(self.alerts(3.0), {"swp1s0": 101})
        self.assertEqual(self.alerts(600.0), {"swp1s0": 101})

    def test_the_export_row_is_the_number_of_predictive(self):
        self.saved()
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW + 3.0):
            (row,) = self.analyzer.get_export_rows()
        self.assertEqual(row["flaps_24h"], 101)

    def test_a_reading_after_the_save_counts_from_its_own_time(self):
        self.saved()
        with mock.patch("link_flap_analyzer.time.time", return_value=NOW + 3.0):
            self.analyzer.update_carrier_transitions(PORT, 18294)
        self.assertEqual(self.report(3.0), 100)

    def test_a_history_saved_long_before_is_not_the_end_of_the_day(self):
        self.saved()
        self.assertEqual(self.report(2 * HOUR), 57)


class PredictedSeverityTests(unittest.TestCase):
    """The same through the model: eight ports of one switch."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signal(self, intervals):
        snapshot = loaded([entry(*interval) for interval in intervals], peers=PEERS)
        features = self.extractor.extract_all(snapshot)
        return {signal.port: signal for signal in self.model.predict_features(features)}["swp1s0"]

    def test_the_port_to_a_server_is_no_finding(self):
        signal = self.signal(A_SERVER_PORT)
        self.assertEqual(signal.top_reasons, ["link carrier instability (0 flaps/1h, 17/24h)"])
        self.assertEqual(signal.severity, "INFO", signal.risk_score)

    def test_the_port_that_had_not_flapped_since_is_no_finding(self):
        signal = self.signal(AN_OOB_PORT)
        self.assertNotIn("link carrier instability", " ".join(signal.top_reasons))
        self.assertEqual(signal.severity, "INFO", signal.risk_score)

    def test_the_port_to_the_jump_host_stays_a_warning(self):
        signal = self.signal(A_JUMP_HOST_PORT)
        self.assertEqual(signal.top_reasons, ["link carrier instability (0 flaps/1h, 150/24h)"])
        self.assertEqual(signal.severity, "WARNING", signal.risk_score)

    def test_twenty_flaps_within_the_day_are_a_warning(self):
        signal = self.signal(((38.52, 23.77, 9), (23.77, 21.75, 5), (21.75, 14.02, 3), (6.07, 0.0, 13)))
        self.assertEqual(signal.top_reasons, ["link carrier instability (0 flaps/1h, 21/24h)"])
        self.assertEqual(signal.severity, "WARNING", signal.risk_score)


if __name__ == "__main__":
    unittest.main()
