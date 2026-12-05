#!/usr/bin/env python3
"""A trend of the receiver is read from samples of a working link and has to clear the noise of the reading.

On a fabric with real transceivers, after twelve hours of collections:

- 30 ports had come up during the day. While their links were down they had
  read the dark floor of -40 dBm and a BER of 0; read as a trend that was
  +100 dB of RX power and +9 decades of BER a day, and two of them became
  early warnings for a "climbing BER velocity" although they were healthy.
- Six of the ten findings that cited "optical RX power sloping down" had RX
  readings within 0.07 to 0.18 dB all day, while RX readings scattered about
  their line by a median 0.007 dB and by 0.044 dB at the 99.9th percentile.

Samples taken while a link was down now leave the RX, bias and BER trends,
and an RX slope counts when it is three standard errors from zero with the
readings taken to scatter by at least 0.05 dB.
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
    link_was_down,
    windowed_slopes,
)

NOW = 1_796_461_000.0
# What the fabric had: collections at 08:49, 08:59, 09:31, 16:55, 17:51 and 20:53.
AGES = (43440.0, 42840.0, 40920.0, 14280.0, 10920.0, 0.0)
TIMES = [NOW - age for age in AGES]
DAY = 86400.0
# The RX readings of one healthy port that day: 0.18 dB apart at most.
JITTER = (-1.88, -1.83, -1.81, -1.70, -1.80, -1.84)
# Readings that agree to the hundredth all morning and then drift 0.07 dB:
# almost no scatter of their own, so only the floor keeps this from a slope.
DRIFT = (1.80, 1.80, 1.80, 1.80, 1.78, 1.73)


def falling(per_day, start=2.0):
    """RX readings at TIMES that fall ``per_day`` dB a day."""
    return tuple(start - per_day * (t - TIMES[0]) / DAY for t in TIMES)


def rx_held(values):
    return windowed_slopes(TIMES, values, min_standard_errors=RX_SLOPE_MIN_STANDARD_ERRORS, min_scatter=RX_READING_MIN_SCATTER_DB)


class ReadingNoiseTests(unittest.TestCase):
    def test_the_criterion(self):
        self.assertEqual(RX_SLOPE_MIN_STANDARD_ERRORS, 3.0)
        self.assertEqual(RX_READING_MIN_SCATTER_DB, 0.05)

    def test_readings_within_a_fifth_of_a_db_are_no_slope(self):
        # The last six hours, read as a slope, fall more than the 0.35 dB a
        # day the model counts; over the whole day the readings are level.
        short, medium, _long, _accel = windowed_slopes(TIMES, JITTER)
        self.assertLess(short, -0.35)
        self.assertLess(abs(medium), abs(short) * .5)
        self.assertEqual(rx_held(JITTER)[:3], (0.0, 0.0, 0.0))

    def test_readings_that_agree_are_not_a_quiet_receiver_either(self):
        held_without_floor = windowed_slopes(TIMES, DRIFT, min_standard_errors=RX_SLOPE_MIN_STANDARD_ERRORS)
        self.assertLess(held_without_floor[0], -0.35)
        self.assertEqual(rx_held(DRIFT)[:3], (0.0, 0.0, 0.0))

    def test_a_steady_fall_is_the_slope(self):
        values = falling(4.0)
        medium = rx_held(values)[1]
        self.assertAlmostEqual(medium, -4.0, places=6)
        self.assertEqual(medium, windowed_slopes(TIMES, values)[1])

    def test_the_floor_is_absolute_and_the_larger_one_counts(self):
        # A floor of 0.05 dB on readings near 0 dBm, where a share of the
        # level would be no floor at all.
        values = (0.10, 0.12, 0.09, 0.02, 0.0, -0.03)
        self.assertNotEqual(windowed_slopes(TIMES, values, min_standard_errors=3.0)[1], 0.0)
        self.assertEqual(windowed_slopes(TIMES, values, min_standard_errors=3.0, min_scatter=0.05)[1], 0.0)
        # With both, the larger floor holds: 0.5% of 320 mA is 1.6 mA.
        bias = (320.0, 320.4, 319.8, 321.0, 320.6, 321.4)
        self.assertEqual(windowed_slopes(TIMES, bias, min_standard_errors=3.0, scatter_fraction=.005, min_scatter=0.05)[1], 0.0)
        self.assertNotEqual(windowed_slopes(TIMES, bias, min_standard_errors=3.0, min_scatter=0.05)[1], 0.0)


class DarkSampleTests(unittest.TestCase):
    def sample(self, **kw):
        return PhysicalPortSample(device="leaf01", port="swp1s0", timestamp=NOW, **kw)

    def test_a_down_link_is_a_dark_sample(self):
        self.assertTrue(link_was_down(self.sample(health_status="down", rx_power_dbm=-40.0)))
        self.assertTrue(link_was_down(self.sample(health_status="unknown", link_state="down")))
        self.assertTrue(link_was_down(self.sample(link_state="DOWN ")))

    def test_a_dark_reading_on_a_working_link_stays_evidence(self):
        # A receiver that reads no light on a link that is up is a failure,
        # not a pause: it stays in the trend.
        self.assertFalse(link_was_down(self.sample(health_status="critical", rx_power_dbm=-40.0, link_state="up")))
        self.assertFalse(link_was_down(self.sample()))


class PredictedSeverityTests(unittest.TestCase):
    """The same through the model: eight healthy ports of one switch, six samples each."""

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

    def test_readings_within_a_fifth_of_a_db_are_no_predicted_failure(self):
        signal = self.signals(lambda i: {"rx_power_dbm": JITTER[i], "link_margin_db": JITTER[i] + 9.9})["swp1s0"]
        self.assertEqual(signal.severity, "INFO", signal.top_reasons)
        self.assertFalse(any("sloping down" in reason for reason in signal.top_reasons), signal.top_reasons)
        self.assertEqual(signal.slope_metrics["rx_power_slope_db_per_24h"], 0.0)

    def test_a_drift_of_a_few_hundredths_is_no_predicted_failure(self):
        signal = self.signals(lambda i: {"rx_power_dbm": DRIFT[i], "link_margin_db": DRIFT[i] + 9.9})["swp1s0"]
        self.assertFalse(any("sloping down" in reason for reason in signal.top_reasons), signal.top_reasons)
        self.assertEqual(signal.slope_metrics["rx_power_slope_db_per_24h"], 0.0)

    def test_a_port_that_came_up_today_has_no_trend_from_its_dark_hours(self):
        def came_up(i):
            if i < 3:
                return {"rx_power_dbm": -40.0, "link_margin_db": -30.0, "raw_ber": 0.0, "effective_ber": 0.0,
                        "health_status": "down", "ber_grade": "unknown", "bias_current_ma": 0.0}
            return {"rx_power_dbm": 2.15, "link_margin_db": 12.0, "raw_ber": 9e-13}
        signal = self.signals(came_up)["swp1s0"]
        self.assertEqual(signal.severity, "INFO", signal.top_reasons)
        for words in ("climbing BER", "correlated optical decay", "bias current rising", "sloping down"):
            self.assertFalse(any(words in reason for reason in signal.top_reasons), (words, signal.top_reasons))
        for metric in ("rx_power_slope_db_per_24h", "log10_ber_slope_per_24h", "bias_current_slope_ma_per_24h"):
            self.assertEqual(signal.slope_metrics[metric], 0.0, metric)

    def test_a_steady_fall_is_still_predicted(self):
        values = falling(4.0)
        signals = self.signals(lambda i: {"rx_power_dbm": values[i], "link_margin_db": values[i] + 9.9})
        signal = signals["swp1s0"]
        self.assertNotEqual(signal.severity, "INFO", signal.top_reasons)
        self.assertIn("optical RX power sloping down (-4.00 dB/24h)", signal.top_reasons)
        self.assertEqual(signals["swp2s0"].severity, "INFO")


if __name__ == "__main__":
    unittest.main()
