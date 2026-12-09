#!/usr/bin/env python3
"""A BER below one in 10^12 is no point of a climb.

Seen on a fabric with real transceivers, the evening after its frontend
links had come up again in the night: four warnings cited "climbing BER
velocity". Three of them were ports whose raw BER read 1e-14 (or 9e-14) in
the first two collections after the restart and 1e-13 to 8e-13 fifteen
hours later: "+1.47" to "+2.02 decades/24h", 11 to 16 points, which with the
flaps of that night put them on the list at 40 to 42. The fourth read 5e-11
and then 2e-10 on a link with 1.5 dB of margin.

One error in 10^12 bits is what a link is asked to stay under. A reading
below it says the link is cleaner than that, and by how much depends on how
long the switch has counted: it is no point of a trend. A BER that climbs
through readings above it is one as before.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from predictive_engine import (  # noqa: E402
    FeatureExtractor,
    NFASnapshot,
    PhysicalPortSample,
    PredictiveRiskModel,
)
from predictive_engine.features import (  # noqa: E402
    BER_TREND_FLOOR,
    ber_reading_step,
    ber_was_measured,
    safe_log10_ber,
    windowed_slopes,
)

NOW = 1_796_763_000.0
HOUR = 3600.0
# The collections of that day: 16 hours, 14 hours 45 minutes before the last, and the last.
AGES = (16.07, 14.75, 0.0)

# The ports as the fabric had them.
FRONTEND_PORTS = ((1e-14, 1e-14, 2e-13), (9e-14, 9e-14, 8e-13), (1e-14, 1e-14, 1e-13))
THIN_MARGIN_PORT = (5e-11, 5e-11, 2e-10)


def at(hours_ago):
    return NOW - hours_ago * HOUR


def every(hours, values):
    last = len(values) - 1
    return tuple(((last - index) * hours, value) for index, value in enumerate(values))


class FloorTests(unittest.TestCase):
    def test_the_floor_is_one_in_ten_to_the_twelve(self):
        self.assertEqual(BER_TREND_FLOOR, 1e-12)

    def test_what_is_a_point_of_a_trend(self):
        for reading in (0.0, 15e-255, 1e-15, 1e-14, 9e-14, 8e-13, 1e-12, None, float("nan")):
            with self.subTest(reading=reading):
                self.assertFalse(ber_was_measured(reading, floor=BER_TREND_FLOOR))
        for reading in (1.1e-12, 2e-12, 5e-11, 2e-10, 9e-8, 4e-4):
            with self.subTest(reading=reading):
                self.assertTrue(ber_was_measured(reading, floor=BER_TREND_FLOOR))

    def test_read_as_a_trend_the_ports_climbed(self):
        # What the extractor made of them before: every reading a point.
        for port, expected in zip(FRONTEND_PORTS, (2.02, 1.47, 1.55)):
            with self.subTest(port=port):
                slopes = windowed_slopes([at(age) for age in AGES], [safe_log10_ber(ber) for ber in port],
                                         reading_step=ber_reading_step)
                self.assertAlmostEqual(slopes[1], expected, delta=0.03)

    def test_the_extractor_asks_for_the_floor(self):
        source = (SCRIPT_DIR / "predictive_engine" / "features.py").read_text(encoding="utf-8")
        self.assertEqual(source.count("if ber_was_measured(reading, floor=BER_TREND_FLOOR)"), 1)
        self.assertNotIn("if ber_was_measured(reading)\n", source)


class PredictedSeverityTests(unittest.TestCase):
    """Through the model: eight ports of one switch."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signal(self, readings, **port1):
        """Port swp1s0 reads ``readings`` (hours ago, raw BER); the others are steady."""
        snapshot = NFASnapshot(timestamp=NOW)
        for number in range(1, 9):
            name = f"swp{number}s0"
            snapshot.physical[f"leaf01:{name}"] = [
                PhysicalPortSample(**{
                    "device": "leaf01", "port": name, "timestamp": at(age),
                    "rx_power_dbm": 2.40, "tx_power_dbm": 2.10, "bias_current_ma": 105.0,
                    "temperature_c": 48.0, "link_margin_db": 7.9, "raw_ber": 1e-10, "effective_ber": 15e-255,
                    "health_status": "excellent", "ber_grade": "excellent",
                    **({"raw_ber": ber, **port1} if number == 1 else {}),
                })
                for age, ber in readings
            ]
        features = self.extractor.extract_all(snapshot)
        return {signal.port: signal for signal in self.model.predict_features(features)}["swp1s0"]

    def ber_words(self, signal):
        return [reason for reason in signal.top_reasons if "rising pre-FEC" in reason or "climbing BER" in reason]

    def test_the_frontend_ports_of_the_fabric_do_not_climb(self):
        for port in FRONTEND_PORTS:
            with self.subTest(port=port):
                signal = self.signal(tuple(zip(AGES, port)))
                self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
                self.assertEqual(self.ber_words(signal), [], signal.top_reasons)
                self.assertEqual(signal.severity, "INFO", signal.top_reasons)

    def test_a_port_that_climbs_above_the_floor_does(self):
        # A climb has to stand without any one of its readings
        # (test_predictive_ber_climb_rests_on_no_single_reading) and be more
        # than one move (test_predictive_ber_one_move_is_no_climb): the port
        # of that fabric read 5e-11 twice and 2e-10 twice, and is none.
        readings = ((18.08, 5e-11), (16.77, 8e-11), (2.02, 2e-10), (0.0, 3e-10))
        signal = self.signal(readings, rx_power_dbm=-4.50, link_margin_db=1.5, health_status="warning")
        self.assertGreater(signal.slope_metrics["log10_ber_slope_per_24h"], 0.45)
        self.assertEqual(len(self.ber_words(signal)), 1, signal.top_reasons)
        self.assertIn("climbing BER velocity", self.ber_words(signal)[0])
        self.assertNotEqual(signal.severity, "INFO", signal.top_reasons)

    def test_the_port_with_the_thin_margin_moved_once(self):
        readings = ((18.08, 5e-11), (16.77, 5e-11), (2.02, 2e-10), (0.0, 2e-10))
        signal = self.signal(readings, rx_power_dbm=-4.50, link_margin_db=1.5, health_status="warning")
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertEqual(self.ber_words(signal), [], signal.top_reasons)
        self.assertNotEqual(signal.severity, "INFO", signal.top_reasons)

    def test_a_ber_that_climbs_out_of_the_floor_is_predicted_from_there(self):
        climb = every(3.0, (1e-14, 1e-13, 5e-12, 4e-11, 3e-10, 2e-9))
        signal = self.signal(climb)
        # From 5e-12 to 2e-9 in nine hours: the readings under the floor are no part of it.
        expected = windowed_slopes([at(age) for age, _ in climb[2:]], [safe_log10_ber(ber) for _, ber in climb[2:]],
                                   reading_step=ber_reading_step)[1]
        self.assertAlmostEqual(signal.slope_metrics["log10_ber_slope_per_24h"], expected, places=3)
        self.assertGreater(expected, 0.45)
        self.assertTrue(self.ber_words(signal), signal.top_reasons)

    def test_one_reading_above_the_floor_is_no_trend_yet(self):
        signal = self.signal(every(3.0, (1e-14, 1e-14, 1e-14, 1e-14, 1e-14, 3e-10)))
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertEqual(self.ber_words(signal), [])

    def test_a_ber_that_comes_out_of_the_floor_high_is_found_by_its_level(self):
        signal = self.signal(every(3.0, (1e-14, 1e-14, 1e-14, 1e-14, 1e-14, 4e-6)))
        self.assertIn("elevated pre-FEC raw BER (10^-5.4)", signal.top_reasons)
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)

    def test_a_port_that_stays_under_the_floor_is_no_finding(self):
        signal = self.signal(every(3.0, (3e-14, 8e-13, 1e-14, 5e-13, 2e-14, 9e-13)))
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertEqual(signal.severity, "INFO", signal.top_reasons)


if __name__ == "__main__":
    unittest.main()
