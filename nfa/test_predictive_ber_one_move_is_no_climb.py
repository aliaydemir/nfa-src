#!/usr/bin/env python3
"""A BER that moved once and has held since is no climb.

Seen on a fabric with real transceivers: a leaf port to a server read a raw
BER of 5e-12 in three collections. The link went down and up once, and the
three collections after read 1e-10, a level as clean as before and the same
each time. The line through the six readings was "climbing BER velocity
(+2.45 decades/24h)", 21 points, which with the ten flaps of the day put the
port on the list at 40.8.

The RX slope has not taken one move for a fall since two levels were told
from a line. The BER slope asks the same now: readings that sit on two
levels, each no wider than one step of the reading, are no slope. A BER
that moves a second time is on its way, and one that moves to a bad level
is found by that level.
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
    ber_reading_step,
    safe_log10_ber,
    windowed_slopes,
)

NOW = 1_796_811_120.0
HOUR = 3600.0
# The collections of that day, hours before the last.
AGES = (13.42, 11.40, 3.67, 2.37, 1.27, 0.0)

AS_THE_FABRIC_HAD_IT = (5e-12, 5e-12, 5e-12, 1e-10, 1e-10, 1e-10)


def at(hours_ago):
    return NOW - hours_ago * HOUR


def of_the_day(bers):
    return tuple(zip(AGES, bers))


def ber_slopes(readings, *, one_move_is_no_slope=True):
    """The BER slopes of a port as the extractor asks for them: (short, medium)."""
    return windowed_slopes(
        [at(age) for age, _ in readings], [safe_log10_ber(ber) for _, ber in readings],
        reading_step=ber_reading_step, hold_one_out=True, one_move_is_no_slope=one_move_is_no_slope)[:2]


class OneMoveTests(unittest.TestCase):
    def test_the_port_as_the_fabric_had_it(self):
        short, medium = ber_slopes(of_the_day(AS_THE_FABRIC_HAD_IT), one_move_is_no_slope=False)
        self.assertEqual(short, 0.0)
        self.assertAlmostEqual(medium, 2.45, delta=0.03)
        self.assertEqual(ber_slopes(of_the_day(AS_THE_FABRIC_HAD_IT)), (0.0, 0.0))

    def test_one_move_down_is_no_fall_either(self):
        down = of_the_day((2e-7, 2e-7, 2e-7, 9e-8, 9e-8, 9e-8))
        self.assertLess(ber_slopes(down, one_move_is_no_slope=False)[1], -0.3)
        self.assertEqual(ber_slopes(down), (0.0, 0.0))

    def test_a_level_may_be_one_step_of_the_reading_wide(self):
        # 5e-12 and 6e-12, 9e-11 and 1e-10: next to each other on the switch.
        wide = of_the_day((5e-12, 6e-12, 5e-12, 1e-10, 9e-11, 1e-10))
        self.assertGreater(ber_slopes(wide, one_move_is_no_slope=False)[1], 2.0)
        self.assertEqual(ber_slopes(wide), (0.0, 0.0))

    def test_readings_that_spread_further_are_no_level(self):
        loose = of_the_day((5e-12, 9e-12, 2e-11, 1e-10, 1e-10, 1e-10))
        self.assertEqual(ber_slopes(loose), ber_slopes(loose, one_move_is_no_slope=False))
        self.assertGreater(ber_slopes(loose)[1], 1.0)

    def test_a_second_move_is_a_climb(self):
        stairs = of_the_day((5e-12, 5e-12, 1e-10, 1e-10, 2e-9, 2e-9))
        short, medium = ber_slopes(stairs)
        # The last six hours hold one of the two moves; the day holds both.
        self.assertEqual(short, 0.0)
        self.assertEqual(medium, ber_slopes(stairs, one_move_is_no_slope=False)[1])
        self.assertGreater(medium, 2.0)

    def test_a_climb_in_every_reading_keeps_its_slopes(self):
        climb = of_the_day((1e-10, 2e-10, 4e-10, 8e-10, 2e-9, 4e-9))
        self.assertEqual(ber_slopes(climb), ber_slopes(climb, one_move_is_no_slope=False))
        self.assertGreater(ber_slopes(climb)[1], 2.0)

    def test_a_climb_and_then_a_jump_is_what_the_day_says(self):
        jumped = ((18.08, 6e-10), (16.77, 8e-10), (2.02, 1e-9), (0.0, 7e-9))
        self.assertEqual(ber_slopes(jumped), ber_slopes(jumped, one_move_is_no_slope=False))
        self.assertAlmostEqual(ber_slopes(jumped)[1], 0.92, delta=0.01)

    def test_a_reading_with_more_digits_has_no_step_to_spread_by(self):
        # A ratio of two counters: the levels have to be the same reading.
        same = of_the_day((5.3e-12, 5.3e-12, 5.3e-12, 1.07e-10, 1.07e-10, 1.07e-10))
        self.assertEqual(ber_slopes(same), (0.0, 0.0))
        # One reading off a level is left out like any one reading; two are no level.
        near = of_the_day((5.3e-12, 5.9e-12, 5.3e-12, 1.07e-10, 1.07e-10, 1.07e-10))
        self.assertEqual(ber_slopes(near), (0.0, 0.0))
        apart = of_the_day((5.3e-12, 5.9e-12, 6.6e-12, 1.07e-10, 1.07e-10, 1.07e-10))
        self.assertEqual(ber_slopes(apart), ber_slopes(apart, one_move_is_no_slope=False))
        self.assertGreater(ber_slopes(apart)[1], 2.0)

    def test_the_ber_call_of_the_extractor_asks_for_it(self):
        source = (SCRIPT_DIR / "predictive_engine" / "features.py").read_text(encoding="utf-8")
        call = source[source.index("ber_short, ber_med, _, _ = windowed_slopes("):]
        call = call[:call.index(")\n") + 1]
        self.assertIn("reading_step=ber_reading_step", call)
        self.assertIn("hold_one_out=True", call)
        self.assertIn("one_move_is_no_slope=True", call)


class PredictedSeverityTests(unittest.TestCase):
    """The same through the model: eight ports of one switch."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signal(self, bers, **port1):
        snapshot = NFASnapshot(timestamp=NOW)
        for number in range(1, 9):
            name = f"swp{number}s0"
            snapshot.physical[f"leaf01:{name}"] = [
                PhysicalPortSample(**{
                    "device": "leaf01", "port": name, "timestamp": at(age),
                    "rx_power_dbm": 3.57, "tx_power_dbm": 2.10, "bias_current_ma": 105.0,
                    "temperature_c": 48.0, "link_margin_db": 9.1, "raw_ber": 1e-10, "effective_ber": 15e-255,
                    "health_status": "excellent", "ber_grade": "excellent",
                    **({"raw_ber": ber, **port1} if number == 1 else {}),
                })
                for age, ber in zip(AGES, bers)
            ]
        features = self.extractor.extract_all(snapshot)
        return {signal.port: signal for signal in self.model.predict_features(features)}["swp1s0"]

    def ber_words(self, signal):
        return [reason for reason in signal.top_reasons if "rising pre-FEC" in reason or "climbing BER" in reason]

    def test_the_port_of_the_fabric_is_no_finding(self):
        signal = self.signal(AS_THE_FABRIC_HAD_IT, flaps_1h=0, flaps_24h=10)
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertEqual(signal.top_reasons, ["link carrier instability (0 flaps/1h, 10/24h)"])
        self.assertEqual(signal.severity, "INFO", signal.risk_score)

    def test_a_second_move_is_predicted(self):
        signal = self.signal((5e-12, 5e-12, 1e-10, 1e-10, 2e-9, 2e-9), flaps_1h=0, flaps_24h=10)
        self.assertGreater(signal.slope_metrics["log10_ber_slope_per_24h"], 2.0)
        self.assertTrue(self.ber_words(signal), signal.top_reasons)
        self.assertNotEqual(signal.severity, "INFO", signal.risk_score)

    def test_a_move_to_a_bad_level_is_found_by_its_level(self):
        signal = self.signal((1e-10, 1e-10, 1e-10, 4e-6, 4e-6, 4e-6))
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertEqual(self.ber_words(signal), [], signal.top_reasons)
        self.assertIn("elevated pre-FEC raw BER (10^-5.4)", signal.top_reasons)

    def test_a_ber_that_keeps_climbing_is_predicted_as_before(self):
        signal = self.signal((1e-10, 2e-10, 4e-10, 8e-10, 2e-9, 4e-9))
        self.assertGreater(signal.slope_metrics["log10_ber_slope_per_24h"], 2.0)
        self.assertEqual(len(self.ber_words(signal)), 1, signal.top_reasons)
        self.assertIn("climbing BER velocity", self.ber_words(signal)[0])


if __name__ == "__main__":
    unittest.main()
