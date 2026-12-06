#!/usr/bin/env python3
"""A BER that moved one step of its reading is not a climbing BER.

A switch reports its raw BER as a whole coefficient and a power of ten: 2e-7,
then 3e-7, with nothing between them. On a fabric with real transceivers,
after twelve hours of collections:

- 99% of the ports whose BER was above zero read the same BER all day; 340 of
  50,808 had a slope at all, as many falling (46 under -0.45 decades a day)
  as climbing (59 over +0.45).
- 21 of those 59 had moved one step of the reported coefficient.
- Two findings rested on such a step in the newest reading: 2e-7 to 3e-7,
  read as "+1.15 decades/24h" and enough to turn a warning into a critical
  with a horizon of a day, and 9e-7 to 1e-6.

A BER slope of a window now counts when its readings differ by more than one
step. A doubling over several steps (5e-12 to 1e-11) is still a slope.
"""

from __future__ import annotations

import math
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

NOW = 1_796_461_000.0
# What the fabric had: collections at 08:49, 08:59, 09:31, 16:55, 17:51 and 20:53.
AGES = (43440.0, 42840.0, 40920.0, 14280.0, 10920.0, 0.0)
TIMES = [NOW - age for age in AGES]


def reported(coefficient, magnitude):
    """A raw BER as the BER analyzer builds it from a switch's two numbers."""
    return float(coefficient) * (10.0 ** float(magnitude))


def logs(*bers):
    return [safe_log10_ber(ber) for ber in bers]


def held(values):
    return windowed_slopes(TIMES, values, reading_step=ber_reading_step)


# One step in the newest reading, as on the fabric.
NEWEST_STEP = logs(*[reported(2, -7)] * 5, reported(3, -7))
# One step across a power of ten.
OVER_THE_DECADE = logs(*[reported(9, -7)] * 5, reported(1, -6))
# One step between the morning and the evening.
EVENING_STEP = logs(*[reported(1, -11)] * 3, *[reported(2, -11)] * 3)
# A doubling that is five steps.
DOUBLING = logs(*[reported(5, -12)] * 3, *[reported(1, -11)] * 3)


class ReadingStepTests(unittest.TestCase):
    def test_the_step_of_every_reading_a_switch_reports(self):
        for magnitude in range(-15, 0):
            for coefficient in range(1, 10):
                with self.subTest(reading=f"{coefficient}e{magnitude}"):
                    step = ber_reading_step(math.log10(reported(coefficient, magnitude)))
                    self.assertAlmostEqual(step, math.log10((coefficient + 1) / coefficient), places=9)

    def test_a_power_of_ten_steps_to_twice_itself(self):
        # log10 of 1eN can land a hair under N: that is 1, not 9.99.
        for magnitude in range(-15, 0):
            for nudge in (0.0, -2e-15, 2e-15):
                with self.subTest(magnitude=magnitude, nudge=nudge):
                    self.assertAlmostEqual(ber_reading_step(float(magnitude) + nudge), math.log10(2.0), places=9)

    def test_a_reading_with_more_digits_has_no_step(self):
        # A ratio of two counters, where a switch gave no coefficient.
        for ber in (1.5e-8, 2.37e-9, 12e-8, 4.04e-7):
            with self.subTest(ber=ber):
                self.assertEqual(ber_reading_step(math.log10(ber)), 0.0)

    def test_no_reading_no_step(self):
        self.assertEqual(ber_reading_step(float("nan")), 0.0)
        self.assertEqual(ber_reading_step(float("-inf")), 0.0)


class OneStepTests(unittest.TestCase):
    def test_one_step_in_the_newest_reading_is_no_slope(self):
        # Read as a slope it is more than the 0.45 decades a day of a
        # "climbing BER velocity", and more than the 0.30 of a "rising" BER.
        self.assertGreater(windowed_slopes(TIMES, NEWEST_STEP)[0], 1.0)
        self.assertEqual(held(NEWEST_STEP)[:3], (0.0, 0.0, 0.0))

    def test_one_step_across_a_power_of_ten_is_no_slope(self):
        self.assertGreater(windowed_slopes(TIMES, OVER_THE_DECADE)[0], 0.25)
        self.assertEqual(held(OVER_THE_DECADE)[:3], (0.0, 0.0, 0.0))

    def test_one_step_over_the_day_is_no_slope(self):
        self.assertGreater(windowed_slopes(TIMES, EVENING_STEP)[1], 0.45)
        self.assertEqual(held(EVENING_STEP)[:3], (0.0, 0.0, 0.0))

    def test_one_step_down_is_no_slope(self):
        values = list(reversed(EVENING_STEP))
        self.assertLess(windowed_slopes(TIMES, values)[1], -0.45)
        self.assertEqual(held(values)[:3], (0.0, 0.0, 0.0))

    def test_readings_that_flicker_between_two_neighbours_are_no_slope(self):
        values = logs(*[reported(c, -9) for c in (4, 5, 4, 4, 5, 5)])
        self.assertNotEqual(windowed_slopes(TIMES, values)[1], 0.0)
        self.assertEqual(held(values)[:3], (0.0, 0.0, 0.0))

    def test_a_doubling_over_several_steps_is_the_slope(self):
        self.assertEqual(held(DOUBLING), windowed_slopes(TIMES, DOUBLING))
        self.assertGreater(held(DOUBLING)[1], 0.45)

    def test_two_steps_are_a_slope(self):
        values = logs(*[reported(2, -7)] * 3, *[reported(4, -7)] * 3)
        self.assertEqual(held(values), windowed_slopes(TIMES, values))
        self.assertGreater(held(values)[1], 0.45)

    def test_each_window_is_held_on_its_own_readings(self):
        # Three steps over the day, one of them within the last six hours.
        values = logs(*[reported(1, -11)] * 3, reported(3, -11), reported(3, -11), reported(4, -11))
        plain = windowed_slopes(TIMES, values)
        self.assertGreater(plain[0], 0.45)
        short, medium, _long, _accel = held(values)
        self.assertEqual(short, 0.0)
        self.assertEqual(medium, plain[1])

    def test_readings_with_more_digits_keep_every_slope(self):
        values = logs(2.1e-7, 2.1e-7, 2.1e-7, 2.4e-7, 2.4e-7, 2.9e-7)
        self.assertEqual(held(values), windowed_slopes(TIMES, values))
        self.assertGreater(held(values)[0], 0.0)

    def test_without_a_step_function_nothing_is_held(self):
        self.assertGreater(windowed_slopes(TIMES, NEWEST_STEP, reading_step=None)[0], 1.0)


class PredictedSeverityTests(unittest.TestCase):
    """The same through the model: eight ports of one switch, six samples each."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signals(self, port1):
        """Port swp1s0 reads ``port1(index)``; the other seven are steady."""
        snapshot = NFASnapshot(timestamp=NOW)
        for number in range(1, 9):
            name = f"swp{number}s0"
            snapshot.physical[f"leaf01:{name}"] = [
                PhysicalPortSample(**{
                    "device": "leaf01", "port": name, "timestamp": TIMES[i],
                    "rx_power_dbm": 1.80, "tx_power_dbm": 2.10, "bias_current_ma": 105.0,
                    "temperature_c": 48.0, "link_margin_db": 11.7, "raw_ber": 1e-10, "effective_ber": 1e-15,
                    "health_status": "excellent", "ber_grade": "excellent",
                    **(port1(i) if number == 1 else {}),
                })
                for i in range(len(TIMES))
            ]
        features = self.extractor.extract_all(snapshot)
        return {signal.port: signal for signal in self.model.predict_features(features)}

    def ber_words(self, signal):
        return [reason for reason in signal.top_reasons if "rising pre-FEC" in reason or "climbing BER" in reason]

    def test_one_step_on_a_weak_port_does_not_make_its_ber_climb(self):
        # The port of the fabric: a thin margin, an RX far under its peers,
        # and a raw BER that went from 2e-7 to 3e-7 in the newest reading.
        weak = {"rx_power_dbm": -6.89, "link_margin_db": -0.89, "health_status": "critical"}
        stepped = self.signals(lambda i: {**weak, "raw_ber": reported(3 if i == 5 else 2, -7)})["swp1s0"]
        level = self.signals(lambda i: {**weak, "raw_ber": reported(3, -7)})["swp1s0"]
        self.assertEqual(self.ber_words(stepped), [], stepped.top_reasons)
        self.assertEqual(stepped.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        # It is rated as the same port with a level BER of 3e-7 is.
        self.assertEqual(stepped.severity, level.severity)
        self.assertEqual(stepped.risk_score, level.risk_score)
        self.assertEqual(stepped.top_reasons, level.top_reasons)

    def test_one_step_on_a_healthy_port_is_no_climbing_ber(self):
        signal = self.signals(lambda i: {"raw_ber": reported(2 if i >= 3 else 1, -11)})["swp1s0"]
        self.assertEqual(signal.severity, "INFO", signal.top_reasons)
        self.assertEqual(self.ber_words(signal), [], signal.top_reasons)
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)

    def test_a_ber_that_climbs_through_the_day_is_still_predicted(self):
        climb = (reported(2, -8), reported(2, -8), reported(3, -8), reported(9, -8), reported(1, -7), reported(2, -7))
        signal = self.signals(lambda i: {"raw_ber": climb[i]})["swp1s0"]
        self.assertGreater(signal.slope_metrics["log10_ber_slope_per_24h"], 0.45)
        self.assertTrue(any("climbing BER velocity" in reason for reason in signal.top_reasons), signal.top_reasons)
        self.assertTrue(any("rising pre-FEC raw BER" in reason for reason in signal.top_reasons), signal.top_reasons)


if __name__ == "__main__":
    unittest.main()
