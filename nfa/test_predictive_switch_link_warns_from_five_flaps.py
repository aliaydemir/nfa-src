#!/usr/bin/env python3
"""Five flaps in a day on a link between two switches are a warning.

Seen on a fabric with real transceivers: a backend leaf-spine link that had
flapped 74 and 66 times in a day at its two ends, a CRITICAL, went on
flapping at four times in seven hours while its routing session went down
five times. As the busy hours left the day its ends read 14 and 12, and both
left the list: the flaps of a port give 32 points at most below 20 in a day,
the same for a link of the fabric as for a port that a server takes down and
up while it is installed. The Flap report, which does not know what is at the
other end of a port, had both as OK.

A port NFA reads at both ends has no server behind it. From five flaps in the
last 24 hours its flaps give the 40 points of a WARNING, with no other
reason. Under five it reads as before, from 20 on it reads as before, a port
to a server reads as before, and CRITICAL is where it was.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from predictive_engine import (  # noqa: E402
    DayOneAnomalyScorer,
    FeatureExtractor,
    NFASnapshotLoader,
    PredictiveRiskModel,
)
from predictive_engine.model import (  # noqa: E402
    FLAP_POINTS_MAX,
    SWITCH_LINK_FLAP_POINTS_MIN,
    SWITCH_LINK_FLAPS_PER_DAY_WARNING,
)
from test_predictive_flapping_switch_link_is_critical import NOW, snapshot_of  # noqa: E402


def reason(flaps, *, switch_link):
    return (f"link carrier instability ({flaps[0]} flaps/1h, {flaps[1]}/24h"
            f"{', between two switches' if switch_link else ''})")


class FlapPointsTests(unittest.TestCase):
    """The points of the first tier, which no trained model moves."""

    def assessment(self, flaps, *, switch_link):
        features = FeatureExtractor().extract_physical(snapshot_of(flaps, switch_link=switch_link))
        return DayOneAnomalyScorer().score(next(f for f in features if f.entity_key == "leaf01:swp1s0"))

    def points(self, flaps, *, switch_link):
        return self.assessment(flaps, switch_link=switch_link).score

    def test_the_line_is_five_in_a_day_and_the_points_are_those_of_a_warning(self):
        self.assertEqual(SWITCH_LINK_FLAPS_PER_DAY_WARNING, 5.0)
        self.assertEqual(SWITCH_LINK_FLAP_POINTS_MIN, 40.0)

    def test_five_to_nineteen_in_a_day_give_the_points_of_a_warning(self):
        for flaps in ((0, 5), (0, 8), (0, 12), (0, 14), (0, 19), (1, 5), (4, 5), (2, 19)):
            with self.subTest(flaps=flaps):
                assessment = self.assessment(flaps, switch_link=True)
                self.assertEqual(assessment.score, SWITCH_LINK_FLAP_POINTS_MIN)
                self.assertEqual(assessment.reasons, [reason(flaps, switch_link=True)])

    def test_under_five_in_a_day_reads_as_on_a_port_to_a_server(self):
        for flaps, points in (((0, 3), 2.5), ((0, 4), 5.0), ((1, 4), 16.0), ((3, 4), 32.0)):
            with self.subTest(flaps=flaps):
                self.assertEqual(self.points(flaps, switch_link=True), points)
                self.assertEqual(self.points(flaps, switch_link=False), points)

    def test_a_port_to_a_server_reads_as_it_did(self):
        for flaps, points in (((0, 5), 7.5), ((0, 12), 25.0), ((0, 14), 30.0), ((0, 19), 32.0),
                              ((2, 19), 32.0), ((0, 20), 45.0), ((0, 99), FLAP_POINTS_MAX)):
            with self.subTest(flaps=flaps):
                assessment = self.assessment(flaps, switch_link=False)
                self.assertEqual(assessment.score, points)
                self.assertEqual(assessment.reasons, [reason(flaps, switch_link=False)])

    def test_from_twenty_in_a_day_or_five_in_the_hour_it_reads_as_it_did(self):
        for flaps, points in (((0, 20), 45.0), ((0, 24), 55.0), ((0, 32), 75.0), ((0, 33), 77.5),
                              ((5, 5), 62.5), ((6, 6), 76.0), ((1, 50), 80.0)):
            with self.subTest(flaps=flaps):
                self.assertEqual(self.points(flaps, switch_link=True), points)

    def test_more_flaps_in_the_day_never_give_fewer_points(self):
        before = 0.0
        for day in range(0, 45):
            with self.subTest(day=day):
                points = self.points((0, day), switch_link=True)
                self.assertGreaterEqual(points, before)
                self.assertGreaterEqual(points, self.points((0, day), switch_link=False))
                before = points


class PredictedSeverityTests(unittest.TestCase):
    """The same through the model."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signal(self, flaps, *, switch_link, **port1):
        features = self.extractor.extract_all(snapshot_of(flaps, switch_link=switch_link, **port1))
        return {signal.port: signal for signal in self.model.predict_features(features)}["swp1s0"]

    def test_the_link_as_the_fabric_had_it(self):
        leaf_end = self.signal((0, 14), switch_link=True)
        self.assertEqual(leaf_end.severity, "WARNING", leaf_end.risk_score)
        self.assertEqual(leaf_end.top_reasons, [reason((0, 14), switch_link=True)])
        self.assertGreaterEqual(leaf_end.risk_score, 40.0)
        # The spine end received 3 dB less than the other ports of its switch.
        spine_end = self.signal((0, 12), switch_link=True, rx_power_dbm=-0.60)
        self.assertEqual(spine_end.severity, "WARNING", spine_end.risk_score)
        self.assertIn(reason((0, 12), switch_link=True), spine_end.top_reasons)
        self.assertGreater(spine_end.risk_score, leaf_end.risk_score)

    def test_as_it_was_read_before(self):
        # The points the two ends had: those of a port to a server.
        for flaps in ((0, 14), (0, 12)):
            with self.subTest(flaps=flaps):
                before = self.signal(flaps, switch_link=False)
                self.assertEqual(before.severity, "INFO", before.risk_score)
                self.assertLess(before.risk_score, 40.0)

    def test_every_count_from_five_to_nineteen_is_a_warning(self):
        for day in range(5, 20):
            with self.subTest(day=day):
                signal = self.signal((0, day), switch_link=True)
                self.assertEqual(signal.severity, "WARNING", signal.risk_score)

    def test_four_in_a_day_are_no_finding(self):
        for flaps in ((0, 3), (0, 4), (1, 4)):
            with self.subTest(flaps=flaps):
                signal = self.signal(flaps, switch_link=True)
                self.assertEqual(signal.severity, "INFO", signal.risk_score)
                self.assertEqual(signal.risk_score, self.signal(flaps, switch_link=False).risk_score)

    def test_a_port_a_server_took_down_a_few_times_is_no_finding(self):
        for flaps in ((0, 5), (0, 14), (2, 19)):
            with self.subTest(flaps=flaps):
                signal = self.signal(flaps, switch_link=False)
                self.assertEqual(signal.severity, "INFO", signal.risk_score)

    def test_critical_is_where_it_was(self):
        self.assertEqual(self.signal((0, 32), switch_link=True).severity, "WARNING")
        self.assertEqual(self.signal((0, 33), switch_link=True).severity, "CRITICAL")
        self.assertEqual(self.signal((4, 5), switch_link=True).severity, "WARNING")
        self.assertEqual(self.signal((6, 6), switch_link=True).severity, "CRITICAL")


class CollectionTests(unittest.TestCase):
    """From the files of a collection: the design says which ports are a link."""

    PORTS = (("leaf01", "swp1s0", 14), ("spine01", "swp1s0", 12), ("leaf01", "swp2s0", 14),
             ("leaf01", "swp3s0", 1), ("spine01", "swp2s0", 1), ("leaf01", "swp4s0", 0))
    DOT = """graph "fabric" {
        "leaf01":"swp1s0" -- "spine01":"swp1s0"
        "leaf01":"swp3s0" -- "spine01":"swp2s0"
        "leaf01":"swp2s0" -- "gpu01":"eth1"
        "leaf01":"swp4s0" -- "gpu02":"eth1"
    }"""

    @classmethod
    def setUpClass(cls):
        model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "monitor-results"
            (root / "export").mkdir(parents=True)
            (root / "export" / "flap.json").write_text(json.dumps({"rows": [
                {"device": device, "interface": port, "flaps_1h": 0, "flaps_24h": day, "total_transitions": 2 * day}
                for device, port, day in cls.PORTS]}))
            (root / "export" / "ber.json").write_text(json.dumps({"rows": [
                {"device": device, "interface": port, "raw_ber": 1e-10, "status": "excellent"}
                for device, port, _ in cls.PORTS]}))
            (Path(tmp) / "topology.dot").write_text(cls.DOT)
            snapshot = NFASnapshotLoader().load(root, now=NOW)
        cls.links = snapshot.switch_link_ports
        cls.signals = {signal.entity_key: signal
                       for signal in model.predict_features(FeatureExtractor().extract_all(snapshot))
                       if signal.family == "physical"}

    def test_the_ports_read_at_both_ends(self):
        self.assertEqual(self.links, {"leaf01:swp1s0", "spine01:swp1s0", "leaf01:swp3s0", "spine01:swp2s0"})

    def test_both_ends_of_the_flapping_link_are_listed(self):
        for key, day in (("leaf01:swp1s0", 14), ("spine01:swp1s0", 12)):
            with self.subTest(port=key):
                signal = self.signals[key]
                self.assertEqual(signal.severity, "WARNING", signal.risk_score)
                self.assertEqual(signal.top_reasons, [reason((0, day), switch_link=True)])

    def test_the_port_to_a_server_with_as_many_flaps_is_not(self):
        signal = self.signals["leaf01:swp2s0"]
        self.assertEqual(signal.severity, "INFO", signal.risk_score)
        self.assertEqual(signal.top_reasons, [reason((0, 14), switch_link=False)])

    def test_a_link_that_flapped_once_is_not(self):
        for key in ("leaf01:swp3s0", "spine01:swp2s0", "leaf01:swp4s0"):
            with self.subTest(port=key):
                self.assertEqual(self.signals[key].severity, "INFO", self.signals[key].risk_score)


if __name__ == "__main__":
    unittest.main()
