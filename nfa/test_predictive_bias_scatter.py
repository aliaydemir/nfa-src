#!/usr/bin/env python3
"""Checks that a laser bias slope is not read out of the scatter of the readings.

On a fabric with real transceivers the bias readings of healthy lasers moved
by up to about 0.6% of their level within forty minutes: 1 to 3 mA on a laser
at 320 mA. With four samples, three within 42 minutes and one eight hours
later, 4,479 of 32,726 ports showed a bias "rising" by more than 1 mA a day,
as many as showed it falling, with no relation to the module temperature.
Next to a BER that had moved between the morning and the evening that became
"correlated optical decay + BER/bias escalation": 24 of the 132 findings of
the run, and 17 of its 19 early warnings, existed only through it.

A bias slope now counts when it is three standard errors of its own fit from
zero, and the readings are taken to scatter by at least 0.5% of their level,
so that a few samples that happen to agree do not pass for a quiet laser.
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
    BIAS_READING_SCATTER_FRACTION,
    BIAS_SLOPE_MIN_STANDARD_ERRORS,
    linear_slope,
    slope_standard_error,
    windowed_slopes,
)

NOW = 1_796_461_000.0
DAY = 86400.0
# What the fabric had: 08:49, 08:59, 09:31 and 16:55.
AGES = (29160.0, 28560.0, 26640.0, 0.0)
TIMES = [NOW - age for age in AGES]
LEVEL = 320.0
# Readings of one healthy laser, as far from each other as the fabric's were.
JITTER = (0.0, 1.4, -0.8, 1.9)
QUIET_MORNING = (0.0, 0.0, 0.0, 0.4)
RISE = (0.0, 0.6, -0.3, 8.1)
# Ten-minute readings scatter by this, over and over; it sums to nothing.
TEN_MINUTE_SCATTER = (0.9, -1.1, 0.3, -0.6, 1.2, -0.7, 0.1, -0.1)


def held(times, values):
    """The slopes with the criterion the laser bias is held to."""
    return windowed_slopes(
        times, values,
        min_standard_errors=BIAS_SLOPE_MIN_STANDARD_ERRORS,
        scatter_fraction=BIAS_READING_SCATTER_FRACTION,
    )


def readings(offsets, level=LEVEL):
    return [level + offset for offset in offsets]


def one_day_of_readings(per_day):
    """145 readings ten minutes apart that rise ``per_day`` and scatter."""
    times = [NOW - DAY + 600.0 * index for index in range(145)]
    values = [
        LEVEL + per_day * (600.0 * index / DAY) + TEN_MINUTE_SCATTER[index % 8]
        for index in range(145)
    ]
    return times, values


class SlopeStandardErrorTests(unittest.TestCase):
    def test_scattered_samples(self):
        # Slope 0.2 a day, residuals -0.2, 0.6, -0.6, 0.2.
        times = [NOW + DAY * day for day in range(4)]
        self.assertAlmostEqual(linear_slope(times, [0.0, 1.0, 0.0, 1.0]), 0.2, places=9)
        self.assertAlmostEqual(
            slope_standard_error(times, [0.0, 1.0, 0.0, 1.0]), 0.2828427, places=6)

    def test_three_samples_have_a_scatter(self):
        # No slope, residuals -1/3, 2/3, -1/3 with one degree of freedom.
        times = [NOW + DAY * day for day in range(3)]
        self.assertAlmostEqual(
            slope_standard_error(times, [0.0, 1.0, 0.0]), (2.0 / 3.0) ** 0.5 / 2.0 ** 0.5, places=9)

    def test_the_unit_is_the_one_of_the_slope(self):
        times = [NOW + DAY * day for day in range(4)]
        self.assertAlmostEqual(
            slope_standard_error(times, [0.0, 1.0, 0.0, 1.0], unit_seconds=3600.0),
            0.2828427 / 24.0, places=7)

    def test_samples_on_a_line_have_no_error_of_their_own(self):
        times = [NOW + DAY * day for day in range(4)]
        self.assertEqual(slope_standard_error(times, [1.0, 2.0, 3.0, 4.0]), 0.0)

    def test_the_scatter_is_at_least_what_it_is_taken_to_be(self):
        times = [NOW + DAY * day for day in range(4)]
        # Sum of squares of the days about their mean: 5.
        self.assertAlmostEqual(
            slope_standard_error(times, [1.0, 2.0, 3.0, 4.0], min_scatter=1.0),
            1.0 / 5.0 ** 0.5, places=9)
        # A measured scatter above it stands: 0.632 against 0.5.
        self.assertAlmostEqual(
            slope_standard_error(times, [0.0, 1.0, 0.0, 1.0], min_scatter=0.5),
            0.2828427, places=6)
        self.assertAlmostEqual(
            slope_standard_error(times, [0.0, 1.0, 0.0, 1.0], min_scatter=2.0),
            2.0 / 5.0 ** 0.5, places=9)

    def test_two_samples_have_only_the_scatter_they_are_taken_to_have(self):
        times = [NOW, NOW + DAY]
        self.assertEqual(slope_standard_error(times, [1.0, 5.0]), 0.0)
        self.assertAlmostEqual(
            slope_standard_error(times, [1.0, 5.0], min_scatter=1.0), 2.0 ** 0.5, places=9)

    def test_no_slope_no_error(self):
        self.assertEqual(slope_standard_error([NOW], [1.0], min_scatter=1.0), 0.0)
        self.assertEqual(slope_standard_error([NOW, NOW], [1.0, 2.0], min_scatter=1.0), 0.0)
        self.assertEqual(
            slope_standard_error([NOW, None, NOW + DAY], [1.0, 2.0, float("nan")], min_scatter=1.0),
            0.0)


class HeldSlopesTests(unittest.TestCase):
    def test_the_criterion(self):
        self.assertEqual(BIAS_SLOPE_MIN_STANDARD_ERRORS, 3.0)
        self.assertEqual(BIAS_READING_SCATTER_FRACTION, 0.005)

    def test_readings_that_scatter_are_no_slope(self):
        values = readings(JITTER)
        # Read as a slope it is nearly 5 mA a day.
        for slope in windowed_slopes(TIMES, values)[:3]:
            self.assertAlmostEqual(slope, 4.9323, places=3)
        self.assertEqual(held(TIMES, values)[:3], (0.0, 0.0, 0.0))

    def test_a_few_samples_that_agree_are_not_a_quiet_laser(self):
        # Three equal readings and one 0.4 mA above them: the fit has almost
        # no scatter of its own, so only the scatter a reading is taken to
        # have stands between this and a slope.
        values = readings(QUIET_MORNING)
        measured_only = windowed_slopes(
            TIMES, values, min_standard_errors=BIAS_SLOPE_MIN_STANDARD_ERRORS)
        for slope in measured_only[:3]:
            self.assertAlmostEqual(slope, 1.2219, places=3)
        self.assertEqual(held(TIMES, values)[:3], (0.0, 0.0, 0.0))

    def test_a_rise_that_stands_out_is_the_slope(self):
        values = readings(RISE)
        expected = windowed_slopes(TIMES, values)
        self.assertAlmostEqual(expected[1], 24.335, places=3)
        self.assertEqual(held(TIMES, values), expected)

    def test_a_fall_is_held_to_the_same(self):
        self.assertEqual(held(TIMES, readings([-offset for offset in JITTER]))[:3], (0.0, 0.0, 0.0))
        values = readings([-offset for offset in RISE])
        slopes = held(TIMES, values)
        self.assertAlmostEqual(slopes[1], -24.335, places=3)
        self.assertEqual(slopes, windowed_slopes(TIMES, values))

    def test_the_scatter_goes_with_the_level(self):
        # 0.4 mA is 0.125% of 320 mA and 4% of 10 mA.
        self.assertEqual(held(TIMES, readings(QUIET_MORNING, level=320.0))[1], 0.0)
        self.assertAlmostEqual(held(TIMES, readings(QUIET_MORNING, level=10.0))[1], 1.2219, places=3)
        # 8.1 mA is 2.5% of 320 mA and 0.8% of 1,000 mA.
        self.assertEqual(held(TIMES, readings(RISE, level=1000.0))[1], 0.0)

    def test_two_samples(self):
        times = [NOW - 3 * 3600.0, NOW]
        # With two samples a rise counts from 2.1% of the level.
        self.assertEqual(held(times, [320.0, 326.0])[:3], (0.0, 0.0, 0.0))
        for slope in held(times, [320.0, 332.0])[:3]:
            self.assertAlmostEqual(slope, 96.0, places=6)

    def test_a_day_of_readings_that_only_scatter(self):
        times, values = one_day_of_readings(0.0)
        short, medium, long_, _acceleration = windowed_slopes(times, values)
        self.assertNotEqual(short, 0.0)
        self.assertNotEqual(medium, 0.0)
        self.assertEqual(held(times, values)[:3], (0.0, 0.0, 0.0))

    def test_a_day_of_readings_that_rise(self):
        # 3 mA a day at 320 mA shows in a day of readings, not in six hours.
        times, values = one_day_of_readings(3.0)
        short, medium, long_, _acceleration = held(times, values)
        self.assertEqual(short, 0.0)
        self.assertAlmostEqual(medium, 3.0, delta=0.1)
        self.assertEqual(long_, medium)
        # 12 mA a day shows in six hours too.
        times, values = one_day_of_readings(12.0)
        short, medium, _long, _acceleration = held(times, values)
        self.assertAlmostEqual(short, 12.0, delta=0.5)
        self.assertAlmostEqual(medium, 12.0, delta=0.1)

    def test_the_acceleration_is_not_held_to_it(self):
        # Half a day flat, then 0.5 mA up in half a day: too little to be a
        # slope at 320 mA, and still an acceleration of 1 mA a day.
        times, _values = one_day_of_readings(0.0)
        values = [LEVEL] * 73 + [LEVEL + 0.5 * index / 72 for index in range(1, 73)]
        slopes = held(times, values)
        self.assertEqual(slopes[:3], (0.0, 0.0, 0.0))
        self.assertAlmostEqual(slopes[3], 1.0, places=6)
        self.assertEqual(slopes[3], windowed_slopes(times, values)[3])

    def test_a_slope_per_hour_is_held_to_the_same(self):
        per_hour = dict(
            unit_seconds=3600.0,
            min_standard_errors=BIAS_SLOPE_MIN_STANDARD_ERRORS,
            scatter_fraction=BIAS_READING_SCATTER_FRACTION,
        )
        self.assertEqual(windowed_slopes(TIMES, readings(JITTER), **per_hour)[:3], (0.0, 0.0, 0.0))
        for slope in windowed_slopes(TIMES, readings(RISE), **per_hour)[:3]:
            self.assertAlmostEqual(slope, 24.335 / 24.0, places=4)

    def test_without_the_criterion_nothing_changes(self):
        values = readings(JITTER)
        self.assertEqual(
            windowed_slopes(TIMES, values, scatter_fraction=BIAS_READING_SCATTER_FRACTION),
            windowed_slopes(TIMES, values))


class PredictedBiasTests(unittest.TestCase):
    """The same through the model: eight healthy ports of one switch."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signals(self, bias, ber_factor, rx=(0.0, 0.0, 0.0, 0.0), ages=AGES):
        """Port 1 reads ``bias`` about the level, its BER ends ``ber_factor``
        higher (a tuple gives the factor of every reading)."""
        factors = ber_factor if isinstance(ber_factor, tuple) else tuple(
            ber_factor if age == 0 else 1.0 for age in ages)
        rx = rx if len(rx) == len(ages) else (0.0,) * len(ages)
        snapshot = NFASnapshot(timestamp=NOW)
        for number in range(1, 9):
            moved = number == 1
            snapshot.physical[f"leaf01:swp{number}s0"] = [
                PhysicalPortSample(
                    device="leaf01", port=f"swp{number}s0", timestamp=NOW - age,
                    rx_power_dbm=1.80 + (rx[index] if moved else 0.0),
                    tx_power_dbm=2.10,
                    # The other ports scatter too, each its own way.
                    bias_current_ma=LEVEL + (
                        bias[index] if moved else JITTER[(index + number) % 4] - 0.6),
                    temperature_c=48.0, link_margin_db=11.7,
                    # From 5e-10: twice that is five steps of the reading, not one.
                    raw_ber=5e-10 * (factors[index] if moved else 1.0),
                    effective_ber=1e-15,
                    health_status="excellent", ber_grade="excellent",
                )
                for index, age in enumerate(ages)
            ]
        features = self.extractor.extract_all(snapshot)
        return {signal.port: signal for signal in self.model.predict_features(features)}

    def assert_no_bias_finding(self, signal):
        self.assertEqual(signal.severity, "INFO", signal.top_reasons)
        reasons = " | ".join(signal.top_reasons)
        for words in ("bias current rising", "correlated optical decay", "cross rx drop"):
            self.assertNotIn(words, reasons)
        self.assertEqual(signal.slope_metrics["bias_current_slope_ma_per_24h"], 0.0)

    def test_scatter_beside_a_ber_that_moved_is_no_predicted_failure(self):
        # What the fabric had: the BER twice what it was in the morning.
        signals = self.signals(JITTER, 2.0)
        self.assertEqual(len(signals), 8)
        for signal in signals.values():
            self.assert_no_bias_finding(signal)
        # One reading in the evening is no climb of the BER either
        # (test_predictive_ber_climb_rests_on_no_single_reading).
        self.assertEqual(signals["swp1s0"].slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertFalse([reason for reason in signals["swp1s0"].top_reasons if "climbing BER" in reason])

    def test_scatter_beside_a_ber_ten_times_higher_is_no_predicted_failure(self):
        signal = self.signals(JITTER, 10.0)["swp1s0"]
        self.assert_no_bias_finding(signal)
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)

    def test_scatter_beside_a_ber_that_climbs_is_no_predicted_failure(self):
        # A fifth collection two hours before the last, the BER twice what
        # it was in every reading: a climb, and still no bias finding. (Twice
        # and then three times in the two readings of the evening is none:
        # a second move rests on no single reading,
        # test_predictive_ber_second_move_rests_on_no_single_reading.)
        ages = AGES[:3] + (7200.0, 0.0)
        waits = self.signals(JITTER + (0.4,), (1.0, 1.0, 1.0, 2.0, 3.0), ages=ages)["swp1s0"]
        self.assertEqual(waits.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        signal = self.signals(JITTER + (0.4,), (1.0, 2.0, 4.0, 8.0, 16.0), ages=ages)["swp1s0"]
        self.assert_no_bias_finding(signal)
        self.assertGreater(signal.slope_metrics["log10_ber_slope_per_24h"], 0.45)
        self.assertTrue([reason for reason in signal.top_reasons if "climbing BER velocity" in reason])

    def test_a_quiet_morning_is_no_predicted_failure(self):
        self.assert_no_bias_finding(self.signals(QUIET_MORNING, 3.0)["swp1s0"])

    def test_scatter_alone_is_not_named(self):
        signal = self.signals(JITTER, 1.0)["swp1s0"]
        self.assert_no_bias_finding(signal)
        self.assertEqual(signal.risk_score, 0.0)

    def test_scatter_does_not_make_a_falling_rx_a_correlated_decay(self):
        # 0.2 dB down in each of four collections three hours apart: 1.6 dB a day.
        signal = self.signals(
            JITTER, 1.0, rx=(0.0, -0.2, -0.4, -0.6), ages=(32400.0, 21600.0, 10800.0, 0.0))["swp1s0"]
        self.assert_no_bias_finding(signal)
        self.assertIn("optical RX power sloping down (-1.60 dB/24h)", signal.top_reasons)

    def test_one_lower_rx_reading_in_the_evening_is_no_fall_and_no_correlated_decay(self):
        # 0.2 dB down by the evening, after three readings in the morning,
        # rests on the evening's reading alone.
        signal = self.signals(JITTER, 1.0, rx=(0.0, 0.0, 0.0, -0.2))["swp1s0"]
        self.assert_no_bias_finding(signal)
        self.assertFalse(any("sloping down" in reason for reason in signal.top_reasons), signal.top_reasons)
        self.assertEqual(signal.slope_metrics["rx_power_slope_db_per_24h"], 0.0)

    def test_a_bias_that_rises_is_still_predicted(self):
        # Beside a BER that climbs in every reading: one reading would be no
        # climb, and a bias that rises alone is no finding.
        ages = AGES[:3] + (7200.0, 0.0)
        rise = RISE[:3] + (6.1, 8.1)
        signals = self.signals(rise, (1.0, 2.0, 4.0, 8.0, 16.0), ages=ages)
        rising = signals["swp1s0"]
        expected = held([NOW - age for age in ages], readings(rise))[1]
        self.assertGreater(expected, 20.0)
        self.assertIn(rising.severity, ("WARNING", "CRITICAL"), rising.top_reasons)
        self.assertIn("laser bias current rising (+%.2f mA/24h, now 328.1 mA)" % expected, rising.top_reasons)
        self.assertIn("correlated optical decay + BER/bias escalation", rising.top_reasons)
        self.assertAlmostEqual(rising.slope_metrics["bias_current_slope_ma_per_24h"], expected, places=3)
        for port, signal in signals.items():
            if port != "swp1s0":
                self.assert_no_bias_finding(signal)

    def test_a_bias_that_rises_beside_one_higher_ber_reading_waits(self):
        rising = self.signals(RISE, 3.0)["swp1s0"]
        self.assertIn("laser bias current rising (+24.34 mA/24h, now 328.1 mA)", rising.top_reasons)
        self.assertAlmostEqual(rising.slope_metrics["bias_current_slope_ma_per_24h"], 24.335, places=3)
        self.assertEqual(rising.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertNotIn("correlated optical decay + BER/bias escalation", rising.top_reasons)
        self.assertEqual(rising.severity, "INFO", rising.top_reasons)


if __name__ == "__main__":
    unittest.main()
