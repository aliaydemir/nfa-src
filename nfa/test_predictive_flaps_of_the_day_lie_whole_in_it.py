#!/usr/bin/env python3
"""The flaps of the last 24 hours are those of the intervals that lie whole
in them.

Seen on a fabric that is collected by hand, at uneven times: 26 more
warnings than six hours before, on ports the report of the link flaps
showed as OK. A collection interval of 14.75 hours had ended 23 hours 46
minutes before the newest reading, and Predictive gave its flaps to "the
last 24 hours": every interval whose end lay within them counted whole. So
24 leaf ports to three servers that were being installed read 21 to 26
flaps a day where the report read 12 to 17, and eight ports of the
out-of-band leaves that had not flapped since read 20 to 26 where the
report read 0. Twenty a day is the mark of a WARNING.

Where in an interval its flaps fell is not known. Predictive now counts an
interval in the 24 hours when the whole of it lies in them, as the report
does, and the two show one number.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from link_flap_analyzer import LinkFlapAnalyzer  # noqa: E402
from predictive_engine import (  # noqa: E402
    FeatureExtractor,
    NFASnapshotLoader,
    PredictiveRiskModel,
)

NOW = 1_796_848_380.0
HOUR = 3600.0
PORT = "leaf01:swp1s0"
PEERS = tuple(f"leaf01:swp{number}s0" for number in range(2, 9))

# The intervals of that day with flaps, as (began, ended, flaps), in hours
# before the newest reading.
A_SERVER_PORT = ((38.52, 23.77, 9), (23.77, 21.75, 5), (21.75, 14.02, 3), (6.07, 0.0, 9))
AN_OOB_PORT = ((38.52, 23.77, 22),)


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


class FlapsOfTheDayTests(unittest.TestCase):
    def test_the_port_to_a_server_as_the_fabric_had_it(self):
        # 26 with the interval that began 38.5 hours before.
        self.assertEqual(flaps_of([entry(*interval) for interval in A_SERVER_PORT]), (0, 17))

    def test_the_port_that_had_not_flapped_since(self):
        self.assertEqual(flaps_of([entry(*interval) for interval in AN_OOB_PORT]), (0, 0))

    def test_an_interval_that_lies_whole_in_the_day_counts(self):
        self.assertEqual(flaps_of([entry(23.9, 23.77, 4)]), (0, 4))
        self.assertEqual(flaps_of([entry(24.0, 23.0, 4)]), (0, 4))

    def test_an_interval_that_began_before_the_day_does_not(self):
        self.assertEqual(flaps_of([entry(24.02, 23.0, 4)]), (0, 0))
        self.assertEqual(flaps_of([entry(24.02, 23.0, 4), entry(23.0, 22.0, 6)]), (0, 6))

    def test_an_interval_that_ended_before_the_day_does_not(self):
        self.assertEqual(flaps_of([entry(25.0, 24.5, 4)]), (0, 0))

    def test_every_interval_of_a_day_at_ten_minutes(self):
        # The last hour takes the seven intervals that ended in it, as before.
        day = [entry((index + 1) / 6.0, index / 6.0, 1) for index in range(150)]
        self.assertEqual(flaps_of(day), (7, 144))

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
        ("a link that flapped all day", ((23.5, 0), (12.13, 20), (10.13, 5), (2.4, 25), (1.1, 26), (0.0, 10)), 86),
        ("an hour at ten minutes", tuple((index / 6.0, 2) for index in range(6, -1, -1)), 12),
        ("one interval of thirty hours", ((30.0, 0), (0.0, 40)), 0),
    )

    def test_the_two_show_one_number(self):
        for name, readings, flaps in self.SHAPES:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "monitor-results"
                root.mkdir()
                analyzer = LinkFlapAnalyzer(str(root))
                transitions = 18000
                for hours_before, since in readings:
                    transitions += 2 * since
                    with mock.patch("link_flap_analyzer.time.time", return_value=NOW - hours_before * HOUR):
                        analyzer.update_carrier_transitions(PORT, transitions)
                with mock.patch("link_flap_analyzer.time.time", return_value=NOW):
                    report = analyzer.calculate_flapping_rate(PORT)["flap_24_hrs"]
                    self.assertTrue(analyzer.save_flap_history())
                self.assertEqual(report, flaps)
                self.assertEqual(NFASnapshotLoader().load(root, now=NOW).physical[PORT][-1].flaps_24h, report)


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

    def test_twenty_flaps_within_the_day_are_a_warning(self):
        signal = self.signal(((38.52, 23.77, 9), (23.77, 21.75, 5), (21.75, 14.02, 3), (6.07, 0.0, 13)))
        self.assertEqual(signal.top_reasons, ["link carrier instability (0 flaps/1h, 21/24h)"])
        self.assertEqual(signal.severity, "WARNING", signal.risk_score)


if __name__ == "__main__":
    unittest.main()
