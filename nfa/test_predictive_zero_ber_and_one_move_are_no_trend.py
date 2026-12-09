#!/usr/bin/env python3
"""A reading that counted no errors and a level that moved once are no trend.

Seen on a fabric with real transceivers: a port of a spine was a critical
finding with a risk of 94.8 and a horizon of a day. Its receiver read
+2.52 dBm with 11.9 dB of margin, its raw BER 9e-8. What the finding said:

- "optical RX power sloping down (-3.07 dB/24h)". The receiver had read
  3.93 dBm in five collections and 2.52 dBm in the three after them, the last
  of those eight hours on. Of 24,718 ports five moved 0.8 dB or more between
  those two collections; three of them were early warnings for it.
- "rising pre-FEC raw BER (10^-7.0, +6.95 dec/24h)" and "climbing BER
  velocity". The BER read zero once, 22 hours before, then 2e-7 five times
  and 9e-8 three times: it had fallen. The zero was read as 10^-15.
- "correlated optical decay + BER/bias escalation", from the two above.

A reading of zero is no point of a BER trend, and the RX slope of a window
whose readings sit on two levels is none. What a move leaves behind is still
judged by its level.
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
    ber_was_measured,
    windowed_slopes,
)

NOW = 1_796_667_120.0
HOUR = 3600.0

# The port's readings as the fabric had them: hours before the last collection.
RX_MOVED_ONCE = (
    (24.17, -6.24), (14.05, 3.93), (13.90, 3.93), (11.87, 3.93), (10.50, 3.93), (9.82, 3.93),
    (8.13, 2.52), (4.85, 2.51), (0.0, 2.52),
)
BER_AFTER_A_ZERO = (
    (22.50, 0.0), (14.05, 2e-7), (13.90, 2e-7), (11.87, 2e-7), (10.50, 2e-7), (9.82, 2e-7),
    (8.13, 9e-8), (4.85, 9e-8), (0.0, 9e-8),
)
# A port of a leaf of the same fabric, an early warning for the same move.
RX_MOVED_ONCE_ON_A_LEAF = (
    (14.05, 2.89), (13.90, 2.88), (11.87, 2.89), (10.48, 2.90), (9.82, 2.89),
    (8.13, 1.94), (4.85, 1.95), (0.0, 1.92),
)


def at(hours_ago):
    return NOW - hours_ago * HOUR


def every(hours, values):
    """Readings ``hours`` apart, the last one now."""
    last = len(values) - 1
    return tuple(((last - index) * hours, value) for index, value in enumerate(values))


def rx_slopes(samples, *, one_move_is_no_slope=True, hold_one_out=True):
    """The RX slopes of a port as the extractor asks for them."""
    return windowed_slopes(
        [at(age) for age, _ in samples], [value for _, value in samples],
        min_standard_errors=RX_SLOPE_MIN_STANDARD_ERRORS, min_scatter=RX_READING_MIN_SCATTER_DB,
        hold_one_out=hold_one_out, one_move_is_no_slope=one_move_is_no_slope)[:3]


class NoErrorsCountedTests(unittest.TestCase):
    def test_a_reading_that_counted_no_errors_is_not_a_measured_ber(self):
        # Zero, the 15E-255 a switch prints for it, and anything under the floor.
        for reading in (0.0, 15e-255, 1.5e-254, 1e-15, 9e-16, -1e-9, None, float("nan"), float("inf")):
            with self.subTest(reading=reading):
                self.assertFalse(ber_was_measured(reading))

    def test_a_ber_a_switch_reports_is_measured(self):
        for reading in (2e-15, 5e-13, 9e-8, 2e-7, 4e-4):
            with self.subTest(reading=reading):
                self.assertTrue(ber_was_measured(reading))


class OneMoveTests(unittest.TestCase):
    def test_the_receiver_that_moved_once_is_not_sloping_down(self):
        plain = rx_slopes(RX_MOVED_ONCE, one_move_is_no_slope=False)
        self.assertAlmostEqual(plain[1], -3.07, delta=0.01)
        self.assertEqual(rx_slopes(RX_MOVED_ONCE), (0.0, 0.0, 0.0))

    def test_the_same_move_on_a_leaf(self):
        self.assertAlmostEqual(rx_slopes(RX_MOVED_ONCE_ON_A_LEAF, one_move_is_no_slope=False)[1], -2.08, delta=0.03)
        self.assertEqual(rx_slopes(RX_MOVED_ONCE_ON_A_LEAF), (0.0, 0.0, 0.0))

    def test_a_move_up_is_no_slope_either(self):
        up = tuple((age, 1.83 if age > 9.0 else 3.05) for age, _ in RX_MOVED_ONCE_ON_A_LEAF)
        self.assertGreater(rx_slopes(up, one_move_is_no_slope=False)[1], 2.0)
        self.assertEqual(rx_slopes(up), (0.0, 0.0, 0.0))

    def test_a_fall_seen_in_every_reading_is_the_slope(self):
        falling = every(3.0, tuple(2.0 - 0.5 * index for index in range(6)))
        self.assertEqual(rx_slopes(falling), rx_slopes(falling, one_move_is_no_slope=False))
        self.assertAlmostEqual(rx_slopes(falling)[1], -4.0, places=6)

    def test_a_level_that_then_keeps_falling_is_the_slope(self):
        # What follows the level is not a level.
        falling = every(3.0, (3.90, 3.90, 3.91, 3.90, 3.40, 2.90, 2.40, 1.90))
        self.assertEqual(rx_slopes(falling), rx_slopes(falling, one_move_is_no_slope=False))
        self.assertLess(rx_slopes(falling)[1], -2.0)

    def test_two_moves_are_a_slope(self):
        stairs = every(3.0, (3.93, 3.93, 3.93, 2.52, 2.52, 2.51, 1.10, 1.10, 1.11))
        self.assertEqual(rx_slopes(stairs), rx_slopes(stairs, one_move_is_no_slope=False))
        self.assertLess(rx_slopes(stairs)[1], -2.0)

    def test_a_slow_fall_within_the_scatter_of_a_reading_is_still_a_line(self):
        # Four readings 0.09 dB apart: each pair is within the 0.1 dB a level
        # may spread, but a line tells them better than two levels do.
        slow = every(2.0, (2.00, 1.91, 1.82, 1.73))
        held = rx_slopes(slow, hold_one_out=False)
        self.assertEqual(held, rx_slopes(slow, hold_one_out=False, one_move_is_no_slope=False))
        self.assertAlmostEqual(held[0], -1.08, delta=0.01)

    def test_a_level_spreads_by_no_more_than_twice_the_scatter_of_a_reading(self):
        # 0.3 dB between the readings after the move: that side is not level.
        loose = every(3.0, (3.93, 3.93, 3.93, 3.93, 2.70, 2.40, 2.70, 2.40))
        self.assertEqual(rx_slopes(loose, hold_one_out=False), rx_slopes(loose, hold_one_out=False, one_move_is_no_slope=False))
        self.assertLess(rx_slopes(loose, hold_one_out=False)[1], -1.0)

    def test_two_readings_are_not_two_levels(self):
        two = ((3.0, 1.80), (0.0, 1.20))
        self.assertEqual(rx_slopes(two, hold_one_out=False), rx_slopes(two, hold_one_out=False, one_move_is_no_slope=False))
        self.assertLess(rx_slopes(two, hold_one_out=False)[0], -1.0)

    def test_the_rx_and_the_ber_slope_ask_for_it(self):
        times = [at(age) for age, _ in RX_MOVED_ONCE]
        values = [value for _, value in RX_MOVED_ONCE]
        self.assertEqual(windowed_slopes(times, values), windowed_slopes(times, values, one_move_is_no_slope=False))
        source = (SCRIPT_DIR / "predictive_engine" / "features.py").read_text(encoding="utf-8")
        # The BER slope since test_predictive_ber_one_move_is_no_climb; the bias and the temperature do not.
        self.assertEqual(source.count("one_move_is_no_slope=True"), 2)
        rx_call = source.index("rx_short, rx_med, rx_long, rx_accel = windowed_slopes(")
        bias_call = source.index("bias_short, bias_med, _, _ = windowed_slopes(")
        ber_call = source.index("ber_short, ber_med, _, _ = windowed_slopes(")
        first = source.index("one_move_is_no_slope=True")
        second = source.index("one_move_is_no_slope=True", first + 1)
        self.assertLess(rx_call, first)
        self.assertLess(first, bias_call)
        self.assertLess(ber_call, second)


class PredictedSeverityTests(unittest.TestCase):
    """The same through the model: eight ports of one switch."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signal(self, rx=None, ber=None, *, temperature=63.5):
        """Port swp1s0 reads ``rx`` and ``ber``; the other seven are steady."""
        rx = dict(rx if rx is not None else every(3.0, (3.0,) * 8))
        ber = dict(ber if ber is not None else {age: 1e-7 for age in rx})
        snapshot = NFASnapshot(timestamp=NOW)
        for number in range(1, 9):
            name = f"swp{number}s0"
            mine = number == 1
            samples = []
            for age in sorted(set(rx) | set(ber), reverse=True):
                fields = {"device": "spine01", "port": name, "timestamp": at(age),
                          "temperature_c": temperature if mine else 55.0}
                if age in rx:
                    power = rx[age] if mine else 3.0
                    fields.update(rx_power_dbm=power, link_margin_db=power + 9.4, tx_power_dbm=1.97,
                                  bias_current_ma=320.0, health_status="warning" if power < 0 else "excellent")
                if age in ber:
                    fields.update(raw_ber=ber[age] if mine else 1e-7, effective_ber=15e-255, ber_grade="excellent")
                samples.append(PhysicalPortSample(**fields))
            snapshot.physical[f"spine01:{name}"] = samples
        features = self.extractor.extract_all(snapshot)
        return {signal.port: signal for signal in self.model.predict_features(features)}["swp1s0"]

    def words(self, signal, *parts):
        return [reason for reason in signal.top_reasons if any(part in reason for part in parts)]

    def test_the_port_of_the_fabric_is_no_finding(self):
        signal = self.signal(RX_MOVED_ONCE, BER_AFTER_A_ZERO)
        self.assertEqual(signal.top_reasons, ["elevated transceiver temperature (63.5 °C)"])
        self.assertEqual(signal.severity, "INFO")
        self.assertEqual(signal.slope_metrics["rx_power_slope_db_per_24h"], 0.0)
        self.assertLessEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)

    def test_the_zero_alone_made_the_ber_climb(self):
        signal = self.signal(ber=BER_AFTER_A_ZERO)
        self.assertEqual(self.words(signal, "rising pre-FEC", "climbing BER", "correlated"), [], signal.top_reasons)
        # 2e-7 five times and 9e-8 three times: one move, down.
        self.assertLessEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)

    def test_a_zero_between_two_equal_readings_is_no_dip(self):
        ber = every(3.0, (2e-7, 2e-7, 2e-7, 0.0, 2e-7, 2e-7, 2e-7, 2e-7))
        signal = self.signal(ber=ber)
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertEqual(self.words(signal, "rising pre-FEC", "climbing BER"), [], signal.top_reasons)

    def test_a_port_that_only_counted_no_errors_has_no_ber_trend(self):
        signal = self.signal(ber=every(3.0, (0.0,) * 8), temperature=55.0)
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertEqual(signal.severity, "INFO", signal.top_reasons)

    def test_a_ber_that_climbs_after_the_zero_is_still_predicted(self):
        ber = every(3.0, (0.0, 0.0, 2e-8, 3e-8, 6e-8, 9e-8, 2e-7, 3e-7))
        signal = self.signal(ber=ber)
        self.assertGreater(signal.slope_metrics["log10_ber_slope_per_24h"], 0.45)
        self.assertTrue(self.words(signal, "climbing BER velocity"), signal.top_reasons)

    def test_a_ber_that_comes_out_of_zero_high_is_found_by_its_level(self):
        ber = every(3.0, (0.0,) * 7 + (4e-6,))
        signal = self.signal(ber=ber)
        self.assertEqual(self.words(signal, "elevated pre-FEC raw BER"), ["elevated pre-FEC raw BER (10^-5.4)"])
        self.assertEqual(self.words(signal, "rising pre-FEC", "climbing BER"), [], signal.top_reasons)
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)

    def test_a_move_to_a_thin_margin_is_found_by_its_level(self):
        rx = tuple((age, 3.93 if age > 9.0 else -8.40) for age, _ in RX_MOVED_ONCE_ON_A_LEAF)
        signal = self.signal(rx)
        self.assertEqual(self.words(signal, "sloping down"), [], signal.top_reasons)
        self.assertEqual(self.words(signal, "low optical link margin"), ["low optical link margin (1.00 dB, RX -8.40 dBm)"])
        self.assertNotEqual(signal.severity, "INFO", signal.top_reasons)

    def test_a_port_that_falls_in_every_reading_is_still_an_early_finding(self):
        signal = self.signal(every(3.0, tuple(3.0 - 0.5 * index for index in range(6))))
        self.assertIn("optical RX power sloping down (-4.00 dB/24h)", signal.top_reasons)
        self.assertNotEqual(signal.severity, "INFO", signal.top_reasons)


if __name__ == "__main__":
    unittest.main()
