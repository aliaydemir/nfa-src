#!/usr/bin/env python3
"""A fall of the receiver's power does not rest on one reading.

Seen on a fabric with real transceivers: a port read -0.02 dBm for two days,
+1.33 dBm once, and -0.01 and -0.03 dBm in the two collections after. The
three readings of the last six hours span 2 h 18 min and fit a line well, so
the port became an early warning for "optical RX power sloping down
(-14.76 dB/24h)": the whole slope was the one high reading.

The RX slope of a window now has to stand without any one of its readings.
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
    windowed_slopes,
)

NOW = 1_796_580_120.0
HOUR = 3600.0
DAY = 86400.0

# The port's readings as the fabric had them: hours before the last collection, dBm.
BLIP = (
    (32.52, -0.04), (25.12, -0.02), (24.18, -0.02), (21.15, -0.02),
    (10.90, -0.01), (9.48, -0.02), (8.55, -0.02),
    (2.30, 1.33), (0.25, -0.01), (0.0, -0.03),
)


def at(hours_ago):
    return NOW - hours_ago * HOUR


def rx_slopes(samples, *, hold_one_out=True, one_move_is_no_slope=False):
    return windowed_slopes(
        [at(age) for age, _ in samples], [value for _, value in samples],
        min_standard_errors=RX_SLOPE_MIN_STANDARD_ERRORS, min_scatter=RX_READING_MIN_SCATTER_DB,
        hold_one_out=hold_one_out, one_move_is_no_slope=one_move_is_no_slope)[:3]


def every(hours, values):
    """Readings ``hours`` apart, the last one now."""
    last = len(values) - 1
    return tuple(((last - index) * hours, value) for index, value in enumerate(values))


class OneReadingTests(unittest.TestCase):
    def test_one_high_reading_followed_by_the_usual_level_is_no_fall(self):
        short, medium, long_ = rx_slopes(BLIP, hold_one_out=False)
        self.assertAlmostEqual(short, -14.76, delta=0.3)
        self.assertEqual((medium, long_), (0.0, 0.0))
        self.assertEqual(rx_slopes(BLIP), (0.0, 0.0, 0.0))

    def test_one_low_reading_at_the_end_is_not_yet_a_fall(self):
        dip = every(3.0, (1.80, 1.80, 1.80, 1.80, 1.80, 1.20))
        self.assertEqual(rx_slopes(dip), (0.0, 0.0, 0.0))

    def test_a_fall_seen_in_every_reading_is_the_slope(self):
        falling = every(3.0, tuple(2.0 - 0.5 * index for index in range(6)))
        for held, plain in zip(rx_slopes(falling), rx_slopes(falling, hold_one_out=False)):
            self.assertAlmostEqual(held, -4.0, places=6)
            self.assertEqual(held, plain)

    def test_a_drop_that_stays_stands_without_any_one_reading(self):
        # Leaving a reading out does not tell a level that moved once from a
        # fall: a line through the two levels stands on any seven of the
        # eight. That it is no fall is the one-move rule, which the RX slope
        # asks for as well (test_predictive_zero_ber_and_one_move_are_no_trend).
        step = every(3.0, (1.80, 1.81, 1.79, 1.80, 0.42, 0.40, 0.41, 0.40))
        short, medium, long_ = rx_slopes(step)
        self.assertAlmostEqual(medium, -2.13, delta=0.05)
        self.assertEqual(long_, medium)
        # The readings of the last six hours are level: nothing fell in them.
        self.assertEqual(short, 0.0)
        self.assertEqual(rx_slopes(step, hold_one_out=False), (short, medium, long_))
        self.assertEqual(rx_slopes(step, one_move_is_no_slope=True), (0.0, 0.0, 0.0))

    def test_a_drop_seen_three_times_on_each_side_does_not_stand_without_one_of_them(self):
        # Without one of the readings beside the drop the line no longer
        # clears its own scatter by three standard errors.
        step = every(4.0, (1.80, 1.81, 1.79, 0.42, 0.40, 0.41))
        self.assertAlmostEqual(rx_slopes(step, hold_one_out=False)[1], -2.15, delta=0.05)
        self.assertEqual(rx_slopes(step), (0.0, 0.0, 0.0))

    def test_two_readings_wait_for_a_third(self):
        two = ((3.0, 1.80), (0.0, 1.20))
        self.assertLess(rx_slopes(two, hold_one_out=False)[0], -1.0)
        self.assertEqual(rx_slopes(two), (0.0, 0.0, 0.0))
        self.assertLess(rx_slopes(((6.0, 2.40),) + two)[0], -1.0)

    def test_readings_whose_span_is_one_reading_wait_too(self):
        # Three readings within the window, two of them minutes apart: without
        # the first one what is left does not span two hours.
        close = ((2.5, 1.80), (0.2, 1.21), (0.0, 1.20))
        self.assertLess(rx_slopes(close, hold_one_out=False)[0], -1.0)
        self.assertEqual(rx_slopes(close)[0], 0.0)

    def test_other_series_are_judged_as_before(self):
        times = [at(age) for age, _ in BLIP]
        values = [value for _, value in BLIP]
        self.assertEqual(windowed_slopes(times, values), windowed_slopes(times, values, hold_one_out=False))
        self.assertLess(windowed_slopes(times, values)[0], -10.0)
        source = (SCRIPT_DIR / "predictive_engine" / "features.py").read_text(encoding="utf-8")
        # The RX slope asks for it, and the BER slope
        # (test_predictive_ber_climb_rests_on_no_single_reading); the laser
        # bias and the temperature do not.
        self.assertEqual(source.count("hold_one_out=True"), 2)
        rx_call = source.index("rx_short, rx_med, rx_long, rx_accel = windowed_slopes(")
        bias_call = source.index("bias_short, bias_med, _, _ = windowed_slopes(")
        ber_call = source.index("ber_short, ber_med, _, _ = windowed_slopes(")
        first = source.index("hold_one_out=True")
        second = source.index("hold_one_out=True", first + 1)
        self.assertLess(rx_call, first)
        self.assertLess(first, bias_call)
        self.assertLess(ber_call, second)
        self.assertLess(second, source.index("ber_slope_24h = max(ber_med, ber_short)"))


class PredictedSeverityTests(unittest.TestCase):
    """The same through the model: eight ports of one switch."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signal(self, readings):
        snapshot = NFASnapshot(timestamp=NOW)
        for number in range(1, 9):
            name = f"swp{number}s0"
            snapshot.physical[f"leaf01:{name}"] = [
                PhysicalPortSample(
                    device="leaf01", port=name, timestamp=at(age),
                    rx_power_dbm=value if number == 1 else 1.80,
                    link_margin_db=(value if number == 1 else 1.80) + 9.9,
                    tx_power_dbm=1.16, bias_current_ma=75.96, temperature_c=48.0,
                    raw_ber=1e-10, effective_ber=1e-15, health_status="good", ber_grade="excellent",
                )
                for age, value in readings
            ]
        features = self.extractor.extract_all(snapshot)
        return {signal.port: signal for signal in self.model.predict_features(features)}["swp1s0"]

    def test_the_port_with_one_high_reading_is_no_early_warning(self):
        signal = self.signal(BLIP)
        self.assertFalse(any("sloping down" in reason for reason in signal.top_reasons), signal.top_reasons)
        self.assertEqual(signal.slope_metrics["rx_power_slope_db_per_24h"], 0.0)
        self.assertEqual(signal.severity, "INFO", signal.top_reasons)

    def test_a_port_that_falls_in_every_reading_is_still_one(self):
        signal = self.signal(every(3.0, tuple(2.0 - 0.5 * index for index in range(6))))
        self.assertIn("optical RX power sloping down (-4.00 dB/24h)", signal.top_reasons)
        self.assertNotEqual(signal.severity, "INFO", signal.top_reasons)


if __name__ == "__main__":
    unittest.main()
