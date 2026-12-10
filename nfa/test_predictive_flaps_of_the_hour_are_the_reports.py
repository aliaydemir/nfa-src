#!/usr/bin/env python3
"""The flaps of the last hour are the ones the Flap report counted.

Seen on a fabric that is collected by hand: the two ends of a leaf-spine
link read "link carrier instability (1 flaps/1h, 74/24h, between two
switches)" in Predictive, 57 minutes after a collection that had counted
three flaps in the 7.5 hours before it. The link had not flapped since, and
the Flap report showed 0 for the last hour.

The 1 was that collection's event in the timeline. The timeline holds one
event for each collection that counted flaps on a port, stamped when the
collection ended: it says neither how many they were nor when in the
interval before they fell, and Predictive counted each event of the last
hour as a flap of the last hour. On a link between two switches one flap in
the last hour is worth eleven points, the step from WARNING to CRITICAL at
28 flaps a day.

Predictive now takes the numbers of the Flap report where they are, its
history of collection intervals or the columns it published, and counts the
events of the timeline only where they are not.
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

NOW = 1_796_883_480.0
HOUR = 3600.0
MINUTE = 60.0
PORT = "leaf01:swp1s0"
FAR_END = "spine01:swp1s0"
PEERS = tuple(f"leaf01:swp{number}s0" for number in range(2, 9))
DESIGN = 'graph "fabric" { "leaf01":"swp1s0" -- "spine01":"swp1s0" }'

# The collection before was 57 minutes ago and had taken 451 minutes to come.
QUIET_SINCE = (508.0, 57.0, 3)


def entry(began, ended, flaps):
    """What the report keeps of an interval, in minutes before now: (began, ended, flaps)."""
    end = NOW - ended * MINUTE
    start = NOW - began * MINUTE
    return [end, 18000, flaps, start, end - start]


def event(minutes_ago, flaps=1, seconds=600):
    """The event the report writes into the timeline for a collection that counted flaps."""
    return {"ts": int(NOW - minutes_ago * MINUTE), "severity": "warning", "device": "leaf01",
            "object": "swp1s0", "kind": "link-flap",
            "detail": f"{flaps} flap(s) within {seconds}s observation interval"}


def loaded(*, history=None, columns=None, events=(), ports=(PORT,), design=None):
    """The snapshot of a collection: the report's history, its published columns, the timeline."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "monitor-results"
        (root / "export").mkdir(parents=True)
        (root / "events").mkdir()
        if history is not None:
            (root / "flap_history.json").write_text(json.dumps({
                "last_update": NOW,
                "flapping_hist": {port: [entry(*interval) for interval in history] if port in (PORT, FAR_END) else []
                                  for port in ports},
                "carrier_transitions_stats": {port: 18000 for port in ports},
            }))
        if columns is not None:
            (root / "export" / "flap.json").write_text(json.dumps({"generated_at": NOW, "rows": [
                {"device": port.split(":")[0], "interface": port.split(":")[1],
                 "flaps_1h": columns[0] if port in (PORT, FAR_END) else 0,
                 "flaps_24h": columns[1] if port in (PORT, FAR_END) else 0, "total_transitions": 18000}
                for port in ports]}))
        (root / "events" / "flap.json").write_text(json.dumps({"updated_at": NOW, "events": list(events)}))
        if design is not None:
            (Path(tmp) / "topology.dot").write_text(design)
        return NFASnapshotLoader().load(root, now=NOW)


def flaps_of(snapshot, port=PORT):
    """(in the last hour, in the last 24 hours) as Predictive reads them."""
    series = snapshot.physical.get(port) or []
    return (max((s.flaps_1h for s in series), default=0), max((s.flaps_24h for s in series), default=0))


class LastHourTests(unittest.TestCase):
    def test_the_link_as_the_fabric_had_it(self):
        snapshot = loaded(history=[QUIET_SINCE], columns=(0, 74), events=[event(57, 3, 27060)])
        self.assertEqual(flaps_of(snapshot), (0, 74))

    def test_the_history_alone_says_the_same(self):
        self.assertEqual(flaps_of(loaded(history=[QUIET_SINCE], events=[event(57, 3, 27060)])), (0, 3))

    def test_the_columns_alone_say_the_same(self):
        self.assertEqual(flaps_of(loaded(columns=(0, 74), events=[event(57, 3, 27060)])), (0, 74))

    def test_flaps_of_the_last_hour_are_counted_as_many_as_they_were(self):
        # 21 in the 57 minutes since the collection before: one event, 21 flaps.
        snapshot = loaded(history=[QUIET_SINCE, (57.0, 0.0, 21)], columns=(21, 24),
                          events=[event(57, 3, 27060), event(0, 21, 3420)])
        self.assertEqual(flaps_of(snapshot), (21, 24))

    def test_an_event_of_every_ten_minutes_is_not_a_flap_each(self):
        # Two flaps in an hour of six collections, three of which wrote an event.
        history = [(60.0, 50.0, 1), (30.0, 20.0, 1)]
        events = [event(50), event(20), event(0, 0)]
        self.assertEqual(flaps_of(loaded(history=history, columns=(2, 2), events=events)), (2, 2))

    def test_a_port_with_no_interval_kept_has_none_of_the_timeline(self):
        self.assertEqual(flaps_of(loaded(history=[], events=[event(30), event(10)])), (0, 0))

    def test_the_timeline_counts_where_the_report_left_no_numbers(self):
        snapshot = loaded(events=[event(50), event(20), event(26 * 60)])
        self.assertEqual(flaps_of(snapshot), (2, 2))
        self.assertEqual(snapshot.domain_coverage.get("flap"), "loaded")

    def test_the_flaps_are_read_either_way(self):
        for files in ({"history": [QUIET_SINCE]}, {"columns": (0, 74)}, {"history": [QUIET_SINCE], "columns": (0, 74)}):
            with self.subTest(files=sorted(files)):
                self.assertEqual(loaded(**files).domain_coverage.get("flap"), "loaded")


class ReportTests(unittest.TestCase):
    """The last hour of Predictive and the 1h column of the report."""

    # Minutes before the last reading, and the flaps since the reading before.
    SHAPES = (
        ("a link quiet for 57 minutes", ((508, 0), (57, 3), (0, 0)), 0),
        ("a port that flapped in the last 57 minutes", ((508, 0), (57, 3), (0, 21)), 21),
        ("78 minutes since the collection before", ((155, 0), (78, 4), (0, 28)), 0),
        ("the first reading with flaps", ((57, 0), (0, 2)), 2),
    )

    def test_the_two_show_one_number(self):
        for name, readings, flaps in self.SHAPES:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "monitor-results"
                (root / "events").mkdir(parents=True)
                analyzer = LinkFlapAnalyzer(str(root))
                transitions = 18000
                for minutes_before, since in readings:
                    transitions += 2 * since
                    with mock.patch("link_flap_analyzer.time.time", return_value=NOW - minutes_before * MINUTE):
                        analyzer.update_carrier_transitions(PORT, transitions)
                with mock.patch("link_flap_analyzer.time.time", return_value=NOW):
                    report = analyzer.calculate_flapping_rate(PORT)["flap_1_hr"]
                    self.assertTrue(analyzer.save_flap_history())
                # The events the report wrote on the way, one for each reading with flaps.
                (root / "events" / "flap.json").write_text(json.dumps({
                    "updated_at": NOW, "events": analyzer.cycle_events}))
                self.assertEqual(len(analyzer.cycle_events), sum(1 for _, since in readings if since))
                self.assertEqual(report, flaps)
                self.assertEqual(flaps_of(NFASnapshotLoader().load(root, now=NOW))[0], report)


class PredictedSeverityTests(unittest.TestCase):
    """What the eleven points of a flap in the last hour decide on a link between two switches."""

    # 28 flaps in intervals that lie whole in the day, the newest ended 57 minutes ago.
    A_DAY = [(1380.0, 1290.0, 12), (900.0, 840.0, 13), QUIET_SINCE]

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signal(self, history, events):
        snapshot = loaded(history=history, events=events, ports=(PORT, FAR_END, *PEERS), design=DESIGN)
        self.assertEqual(snapshot.switch_link_ports, {PORT, FAR_END})
        features = self.extractor.extract_all(snapshot)
        return {signal.entity_key: signal for signal in self.model.predict_features(features)}[PORT]

    def test_a_link_quiet_for_an_hour_is_judged_by_its_day(self):
        signal = self.signal(self.A_DAY, [event(57, 3, 27060)])
        self.assertEqual(signal.top_reasons, ["link carrier instability (0 flaps/1h, 28/24h, between two switches)"])
        self.assertEqual(signal.severity, "WARNING", signal.risk_score)

    def test_a_link_that_flapped_in_the_last_hour_is_critical(self):
        signal = self.signal(self.A_DAY[:2] + [(508.0, 57.0, 2), (57.0, 0.0, 1)], [event(57, 2, 27060), event(0, 1, 3420)])
        self.assertEqual(signal.top_reasons, ["link carrier instability (1 flaps/1h, 28/24h, between two switches)"])
        self.assertEqual(signal.severity, "CRITICAL", signal.risk_score)


if __name__ == "__main__":
    unittest.main()
