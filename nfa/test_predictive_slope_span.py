#!/usr/bin/env python3
"""Checks that a slope per day is not read out of samples minutes apart.

On a fabric with real transceivers the second collection of a new deployment,
ten minutes after the first, showed 2,161 of about 51,000 ports as critical
within 24 hours. Each of them had two optical samples 640 seconds apart whose
RX power differed by one 0.01 dB step of the reading: extrapolated to a day
that is 1.35 dB, with a bias current "rising" 67 mA a day beside it. The raw
status of nearly all of those ports was excellent or good.

windowed_slopes() had a two-hour floor for its short window only, and where
the history itself was shorter it widened the window instead of giving no
slope. Now samples that span less than two hours are no per-day slope in any
window, and no acceleration.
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
    DAILY_SLOPE_MIN_SPAN_SECONDS,
    windowed_slopes,
)

NOW = 1_796_461_000.0
TEN_MINUTES = 600.0


def series(count, step, spacing=TEN_MINUTES, start=-2.00):
    """``count`` samples ``spacing`` apart ending at NOW, each ``step`` above the last."""
    times = [NOW - spacing * (count - 1 - index) for index in range(count)]
    return times, [start + step * index for index in range(count)]


class WindowedSlopesTests(unittest.TestCase):
    def test_the_floor_is_two_hours(self):
        self.assertEqual(DAILY_SLOPE_MIN_SPAN_SECONDS, 7200.0)

    def test_two_samples_minutes_apart_are_no_slope_per_day(self):
        # What the fabric had: 640 seconds and one step of the reading.
        self.assertEqual(
            windowed_slopes([NOW - 640.0, NOW], [-2.00, -2.01]), (0.0, 0.0, 0.0, 0.0))

    def test_samples_that_span_less_than_two_hours_are_no_slope_per_day(self):
        times, values = series(12, -0.05)
        self.assertEqual(times[-1] - times[0], 6600.0)
        self.assertEqual(windowed_slopes(times, values), (0.0, 0.0, 0.0, 0.0))

    def test_samples_that_span_two_hours_give_the_slope(self):
        times, values = series(13, -0.5 / 12)
        self.assertEqual(times[-1] - times[0], 7200.0)
        short, medium, long_, _acceleration = windowed_slopes(times, values)
        # 0.5 dB in two hours is 6 dB in a day.
        for slope in (short, medium, long_):
            self.assertAlmostEqual(slope, -6.0, places=6)

    def test_the_newest_samples_after_a_gap_are_no_slope_of_their_own(self):
        # One sample 60 hours ago, then three within twenty minutes.
        times = [NOW - 60 * 3600.0, NOW - 1200.0, NOW - 600.0, NOW]
        values = [-2.00, -2.00, -2.01, -2.02]
        short, medium, long_, acceleration = windowed_slopes(times, values)
        self.assertEqual((short, medium, acceleration), (0.0, 0.0, 0.0))
        # The 72-hour window holds the old sample too: 0.02 dB in 60 hours.
        self.assertLess(long_, 0.0)
        self.assertGreater(long_, -0.02)

    def test_a_slope_per_hour_still_reads_samples_minutes_apart(self):
        short, medium, long_, _acceleration = windowed_slopes(
            [NOW - 600.0, NOW], [10.0, 11.0], unit_seconds=3600.0)
        for slope in (short, medium, long_):
            self.assertAlmostEqual(slope, 6.0, places=6)

    def test_acceleration_needs_two_hours_in_each_half(self):
        # Flat, then falling: four samples in half an hour, then the same
        # shape over four hours.
        times, _values = series(4, 0.0)
        self.assertEqual(
            windowed_slopes(times, [-2.00, -2.00, -2.05, -2.10])[3], 0.0)
        times, _values = series(25, 0.0)
        values = [-2.00] * 13 + [-2.00 - 0.05 * index for index in range(1, 13)]
        short, _medium, _long, acceleration = windowed_slopes(times, values)
        # The later half falls 0.6 dB in two hours, the earlier half is flat.
        self.assertAlmostEqual(acceleration, -7.2, places=6)
        self.assertLess(short, 0.0)


class PredictedSeverityTests(unittest.TestCase):
    """The same through the model: eight healthy ports of one switch, two samples each unless told."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signals(self, gap_seconds, rx_step, bias_step, moved_ports, collections=2):
        """``collections`` samples ``gap_seconds`` apart; a moved port moves one step in each."""
        snapshot = NFASnapshot(timestamp=NOW)
        for number in range(1, 9):
            moved = number in moved_ports
            snapshot.physical[f"leaf01:swp{number}s0"] = [
                PhysicalPortSample(
                    device="leaf01", port=f"swp{number}s0",
                    timestamp=NOW - gap_seconds * (collections - 1 - index),
                    rx_power_dbm=1.80 - (rx_step * index if moved else 0.0),
                    tx_power_dbm=2.10,
                    bias_current_ma=320.0 + (bias_step * index if moved else 0.0),
                    temperature_c=48.0, link_margin_db=11.7,
                    raw_ber=1e-10, effective_ber=1e-15,
                    health_status="excellent", ber_grade="excellent",
                )
                for index in range(collections)
            ]
        features = self.extractor.extract_all(snapshot)
        return {signal.port: signal for signal in self.model.predict_features(features)}

    def assert_no_slope_finding(self, signal):
        self.assertEqual(signal.severity, "INFO", signal.top_reasons)
        reasons = " | ".join(signal.top_reasons)
        for words in ("sloping down", "bias current rising", "correlated optical decay"):
            self.assertNotIn(words, reasons)
        self.assertEqual(signal.slope_metrics["rx_power_slope_db_per_24h"], 0.0)
        self.assertEqual(signal.slope_metrics["bias_current_slope_ma_per_24h"], 0.0)

    def test_one_step_of_the_reading_ten_minutes_later_is_no_predicted_failure(self):
        signals = self.signals(640.0, 0.01, 0.5, moved_ports={1})
        self.assert_no_slope_finding(signals["swp1s0"])
        self.assertEqual(signals["swp2s0"].severity, "INFO")

    def test_every_port_moving_one_step_is_no_predicted_failure(self):
        signals = self.signals(640.0, 0.01, 0.5, moved_ports=set(range(1, 9)))
        self.assertEqual(len(signals), 8)
        for signal in signals.values():
            self.assert_no_slope_finding(signal)

    def test_a_decay_seen_in_three_collections_three_hours_apart_is_still_predicted(self):
        signals = self.signals(3 * 3600.0, 0.50, 12.0, moved_ports={1}, collections=3)
        decaying = signals["swp1s0"]
        self.assertEqual(decaying.severity, "CRITICAL", decaying.top_reasons)
        self.assertIn("optical RX power sloping down (-4.00 dB/24h)", decaying.top_reasons)
        self.assertEqual(signals["swp2s0"].severity, "INFO")

    def test_a_fall_between_two_collections_waits_for_the_third(self):
        # One lower reading is one reading: the receiver's fall is not named
        # yet. The laser bias is judged as before.
        signals = self.signals(3 * 3600.0, 0.50, 12.0, moved_ports={1})
        waiting = signals["swp1s0"]
        self.assertFalse(any("sloping down" in reason for reason in waiting.top_reasons), waiting.top_reasons)
        self.assertEqual(waiting.slope_metrics["rx_power_slope_db_per_24h"], 0.0)
        self.assertTrue(any(reason.startswith("laser bias current rising (+96.00 mA/24h")
                            for reason in waiting.top_reasons), waiting.top_reasons)
        self.assertEqual(signals["swp2s0"].severity, "INFO")


if __name__ == "__main__":
    unittest.main()
