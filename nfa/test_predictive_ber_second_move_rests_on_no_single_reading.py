#!/usr/bin/env python3
"""A second move of the BER rests on no single reading.

Seen on a fabric with real transceivers, the collection after a BER that had
moved once was taken for no climb: the port to a server had gone down and up
three more times and its BER came back at 1e-11. Its readings of the day
were 5e-12 three times, 1e-10 three times and 1e-11 once: three levels, so no
longer one move, and the line through a rise and a fall was "climbing BER
velocity (+1.52 decades/24h)". The port stayed on the list at 42.8.

Without its newest reading the port was what it had been the collection
before: one move. The slope has to stand on every set of readings that
leaves one out, and now each of those sets has to be more than one move as
well. A second move is one when a second reading says so.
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
    RX_READING_MIN_SCATTER_DB,
    RX_SLOPE_MIN_STANDARD_ERRORS,
    ber_reading_step,
    safe_log10_ber,
    windowed_slopes,
)

NOW = 1_796_821_320.0
HOUR = 3600.0
# The collections of that day, hours before the last.
AGES = (16.25, 14.23, 6.50, 5.20, 4.10, 2.83, 0.0)

AS_THE_FABRIC_HAD_IT = (5e-12, 5e-12, 5e-12, 1e-10, 1e-10, 1e-10, 1e-11)


def at(hours_ago):
    return NOW - hours_ago * HOUR


def of_the_day(values, ages=AGES):
    return tuple(zip(ages, values))


def ber_slopes(readings, *, one_move_is_no_slope=True):
    """The BER slopes of a port as the extractor asks for them: (short, medium)."""
    return windowed_slopes(
        [at(age) for age, _ in readings], [safe_log10_ber(ber) for _, ber in readings],
        reading_step=ber_reading_step, hold_one_out=True, one_move_is_no_slope=one_move_is_no_slope)[:2]


def rx_slopes(readings, *, one_move_is_no_slope=True):
    """The RX slopes of a port as the extractor asks for them: (short, medium)."""
    return windowed_slopes(
        [at(age) for age, _ in readings], [value for _, value in readings],
        min_standard_errors=RX_SLOPE_MIN_STANDARD_ERRORS, min_scatter=RX_READING_MIN_SCATTER_DB,
        hold_one_out=True, one_move_is_no_slope=one_move_is_no_slope)[:2]


class SecondMoveTests(unittest.TestCase):
    def test_the_port_as_the_fabric_had_it(self):
        readings = of_the_day(AS_THE_FABRIC_HAD_IT)
        # Three levels: with one move left out alone, a slope.
        self.assertAlmostEqual(ber_slopes(readings, one_move_is_no_slope=False)[1], 1.52, delta=0.03)
        self.assertEqual(ber_slopes(readings), (0.0, 0.0))

    def test_a_second_move_up_on_one_reading_waits(self):
        once = of_the_day((5e-12, 5e-12, 5e-12, 1e-10, 1e-10, 1e-10, 2e-9))
        self.assertGreater(ber_slopes(once, one_move_is_no_slope=False)[1], 2.0)
        self.assertEqual(ber_slopes(once), (0.0, 0.0))

    def test_a_second_move_that_a_second_reading_says_is_a_climb(self):
        twice = of_the_day((5e-12, 5e-12, 5e-12, 1e-10, 1e-10, 2e-9, 2e-9))
        self.assertGreater(ber_slopes(twice)[1], 2.0)
        self.assertEqual(ber_slopes(twice)[1], ber_slopes(twice, one_move_is_no_slope=False)[1])

    def test_a_first_level_of_one_reading_is_no_second_move(self):
        # 5e-12 once and then two levels: without the first reading, one move.
        readings = of_the_day((5e-12, 1e-10, 1e-10, 1e-10, 2e-9, 2e-9, 2e-9))
        self.assertEqual(ber_slopes(readings), (0.0, 0.0))

    def test_one_reading_between_two_levels_is_no_second_move(self):
        readings = of_the_day((5e-12, 5e-12, 5e-12, 1e-10, 2e-9, 2e-9, 2e-9))
        self.assertEqual(ber_slopes(readings), (0.0, 0.0))

    def test_a_climb_in_every_reading_keeps_its_slopes(self):
        climb = of_the_day((1e-10, 2e-10, 4e-10, 8e-10, 2e-9, 4e-9, 8e-9))
        self.assertEqual(ber_slopes(climb), ber_slopes(climb, one_move_is_no_slope=False))
        self.assertGreater(ber_slopes(climb)[1], 2.0)

    def test_a_step_of_the_reading_at_a_time_waits_for_more_than_a_step(self):
        # 3e-10, 4e-10 and 5e-10 are next to each other on the switch.
        steps = ((18.08, 3e-10), (16.77, 4e-10), (2.02, 5e-10), (0.0, 7e-10))
        self.assertEqual(ber_slopes(steps), (0.0, 0.0))
        further = ((18.08, 3e-10), (16.77, 5e-10), (2.02, 9e-10), (0.0, 2e-9))
        self.assertGreater(ber_slopes(further)[1], 0.45)

    def test_many_readings_on_a_line_are_judged_as_before(self):
        # A day at ten minutes, one step of the reading every two hours.
        readings = tuple((24.0 - index / 6.0, 1e-10 * (1 + index // 12)) for index in range(145))
        self.assertEqual(ber_slopes(readings), ber_slopes(readings, one_move_is_no_slope=False))
        self.assertGreater(ber_slopes(readings)[1], 0.45)

    def test_the_rx_power_is_judged_as_before(self):
        # Its slope has to be three standard errors of its fit from zero on
        # every set that leaves a reading out, which a fall in steps is not:
        # the rule changes nothing for it.
        for values in ((3.93, 3.93, 3.93, 2.52, 2.52, 2.52, 1.90), (3.93, 3.93, 3.93, 2.52, 2.52, 1.90, 1.90)):
            with self.subTest(values=values):
                stairs = of_the_day(values)
                self.assertEqual(rx_slopes(stairs), (0.0, 0.0))
                self.assertEqual(rx_slopes(stairs), rx_slopes(stairs, one_move_is_no_slope=False))
        falling = of_the_day((3.93, 3.60, 3.25, 2.92, 2.60, 2.25, 1.90))
        self.assertEqual(rx_slopes(falling), rx_slopes(falling, one_move_is_no_slope=False))
        self.assertLess(rx_slopes(falling)[1], -1.0)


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
        signal = self.signal(AS_THE_FABRIC_HAD_IT, flaps_1h=1, flaps_24h=13)
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertEqual(signal.top_reasons, ["link carrier instability (1 flaps/1h, 13/24h)"])
        self.assertEqual(signal.severity, "INFO", signal.risk_score)

    def test_a_second_move_that_holds_is_predicted(self):
        signal = self.signal((5e-12, 5e-12, 5e-12, 1e-10, 1e-10, 2e-9, 2e-9), flaps_1h=1, flaps_24h=13)
        self.assertGreater(signal.slope_metrics["log10_ber_slope_per_24h"], 2.0)
        self.assertEqual(len(self.ber_words(signal)), 1, signal.top_reasons)
        self.assertNotEqual(signal.severity, "INFO", signal.risk_score)

    def test_a_second_move_to_a_bad_level_is_found_by_its_level(self):
        signal = self.signal((5e-12, 5e-12, 5e-12, 1e-10, 1e-10, 1e-10, 4e-6))
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertIn("elevated pre-FEC raw BER (10^-5.4)", signal.top_reasons)


if __name__ == "__main__":
    unittest.main()
