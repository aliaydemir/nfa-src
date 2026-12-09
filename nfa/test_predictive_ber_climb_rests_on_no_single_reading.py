#!/usr/bin/env python3
"""A climb of the BER does not rest on one reading.

Seen on a fabric with real transceivers, collected at 04:43, 06:02, 20:47 and
22:48: seven findings cited "climbing BER velocity". Four of them, warnings
at 55 points, were ports that read their usual BER in the morning (1e-11,
3e-11), a lower one at 20:47 (4e-12, 7e-12, 1e-11) and the usual one again
two hours later. The two readings of the last six hours were "+4.73" to
"+7.51 decades/24h", the most points a climb gives. A fifth had read 1e-9
and then 7e-9, "+10.04 decades/24h" from those two readings, and was a
critical finding for it; a sixth, critical too, went from 3e-10 to 7e-10 in
eighteen hours and was "+1.74" by its last two.

The BER slope of a window now has to stand without any one of its readings,
as the RX slope has to. Two readings wait for a third. What the readings of
the day say together stays: the port that went to 7e-9 climbs 0.92 decades a
day and is a warning, the one that went to 7e-10 is on the list for its
flaps and its receiver.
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

NOW = 1_796_770_080.0
HOUR = 3600.0
# The collections of that day, hours before the last: 04:43, 06:02, 20:47, 22:48.
AGES = (18.08, 16.77, 2.02, 0.0)

# The ports as the fabric had them.
DIPS = ((3e-11, 3e-11, 7e-12, 3e-11), (1e-11, 1e-11, 4e-12, 1e-11), (3e-11, 3e-11, 1e-11, 3e-11))
JUMPED = (6e-10, 8e-10, 1e-9, 7e-9)
SLOW = (3e-10, 4e-10, 5e-10, 7e-10)
THIN_MARGIN = (5e-11, 5e-11, 2e-10, 2e-10)


def at(hours_ago):
    return NOW - hours_ago * HOUR


def ber_slopes(readings, *, hold_one_out=True):
    """The BER slopes of a port as the extractor asks for them: (short, medium)."""
    return windowed_slopes(
        [at(age) for age, _ in readings], [safe_log10_ber(ber) for _, ber in readings],
        reading_step=ber_reading_step, hold_one_out=hold_one_out, one_move_is_no_slope=hold_one_out)[:2]


def of_the_day(bers):
    return tuple(zip(AGES, bers))


class OneReadingTests(unittest.TestCase):
    def test_a_low_reading_and_the_usual_one_after_it_are_no_climb(self):
        for port, read_as in zip(DIPS, (7.51, 4.73, 5.67)):
            with self.subTest(port=port):
                short, medium = ber_slopes(of_the_day(port), hold_one_out=False)
                self.assertAlmostEqual(short, read_as, delta=0.03)
                self.assertLessEqual(medium, 0.0)
                short, medium = ber_slopes(of_the_day(port))
                self.assertEqual(short, 0.0)
                self.assertLessEqual(medium, 0.0)

    def test_two_readings_wait_for_a_third(self):
        two = ((2.02, 1e-9), (0.0, 7e-9))
        self.assertGreater(ber_slopes(two, hold_one_out=False)[0], 9.0)
        self.assertEqual(ber_slopes(two), (0.0, 0.0))

    def test_a_jump_in_the_newest_reading_is_what_the_day_says(self):
        short, medium = ber_slopes(of_the_day(JUMPED), hold_one_out=False)
        self.assertAlmostEqual(short, 10.04, delta=0.03)
        short, medium = ber_slopes(of_the_day(JUMPED))
        self.assertEqual(short, 0.0)
        self.assertAlmostEqual(medium, 0.92, delta=0.01)

    def test_a_climb_in_every_reading_keeps_its_slopes(self):
        climb = tuple((2.5 * (5 - index), 1e-10 * 2 ** index) for index in range(6))
        self.assertEqual(ber_slopes(climb), ber_slopes(climb, hold_one_out=False))
        self.assertGreater(ber_slopes(climb)[0], 2.0)

    def test_a_jump_that_holds_is_a_climb_over_the_day(self):
        held = ((20.1, 6e-10), (18.8, 8e-10), (4.0, 1e-9), (2.0, 7e-9), (0.0, 7e-9))
        short, medium = ber_slopes(held)
        # The last six hours are one move and its level.
        self.assertEqual(short, 0.0)
        self.assertGreater(medium, 0.9)

    def test_a_step_at_a_time_is_no_climb_on_one_reading(self):
        # 3e-10, 4e-10, 5e-10 and then 7e-10: without the newest reading the
        # rest is one step of the reading and another, a level that moved
        # once (test_predictive_ber_second_move_rests_on_no_single_reading).
        # The port read 4e-10 again in the collections after.
        self.assertAlmostEqual(ber_slopes(of_the_day(SLOW), hold_one_out=False)[0], 1.74, delta=0.01)
        self.assertEqual(ber_slopes(of_the_day(SLOW)), (0.0, 0.0))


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
                    "rx_power_dbm": 2.40, "tx_power_dbm": 2.10, "bias_current_ma": 105.0,
                    "temperature_c": 48.0, "link_margin_db": 7.9, "raw_ber": 1e-10, "effective_ber": 15e-255,
                    "health_status": "excellent", "ber_grade": "excellent",
                    **({"raw_ber": ber, **port1} if number == 1 else {}),
                })
                for age, ber in zip(AGES, bers)
            ]
        features = self.extractor.extract_all(snapshot)
        return {signal.port: signal for signal in self.model.predict_features(features)}["swp1s0"]

    def ber_words(self, signal):
        return [reason for reason in signal.top_reasons if "rising pre-FEC" in reason or "climbing BER" in reason]

    def test_the_ports_that_read_low_once_are_no_findings(self):
        for port in DIPS:
            with self.subTest(port=port):
                signal = self.signal(port, flaps_1h=1, flaps_24h=4)
                self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
                self.assertEqual(self.ber_words(signal), [], signal.top_reasons)
                self.assertEqual(signal.top_reasons, ["link carrier instability (1 flaps/1h, 4/24h)"])
                self.assertEqual(signal.severity, "INFO")

    def test_the_port_that_jumped_is_a_warning_for_what_the_day_says(self):
        signal = self.signal(JUMPED, flaps_1h=1, flaps_24h=30)
        self.assertEqual(self.ber_words(signal), ["climbing BER velocity (+0.92 decades/24h)"])
        self.assertIn("link carrier instability (1 flaps/1h, 30/24h)", signal.top_reasons)
        self.assertEqual(signal.severity, "WARNING", signal.risk_score)

    def test_the_port_that_climbed_slowly_is_on_the_list_for_its_flaps_and_its_receiver(self):
        signal = self.signal(SLOW, rx_power_dbm=-0.60, flaps_1h=1, flaps_24h=30)
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertEqual(self.ber_words(signal), [], signal.top_reasons)
        self.assertEqual(signal.severity, "WARNING", signal.risk_score)
        self.assertTrue([reason for reason in signal.top_reasons if "RX power outlier" in reason])
        self.assertIn("link carrier instability (1 flaps/1h, 30/24h)", signal.top_reasons)

    def test_the_port_with_the_thin_margin_is_listed_for_its_margin(self):
        # 5e-11 twice and 2e-10 twice: one move, and no climb since
        # test_predictive_ber_one_move_is_no_climb.
        signal = self.signal(THIN_MARGIN, rx_power_dbm=-4.50, link_margin_db=1.5, health_status="warning")
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertEqual(self.ber_words(signal), [], signal.top_reasons)
        self.assertTrue([reason for reason in signal.top_reasons if "low optical link margin" in reason])
        self.assertNotEqual(signal.severity, "INFO")

    def test_a_ber_that_is_high_is_found_by_its_level_at_once(self):
        signal = self.signal((1e-10, 1e-10, 1e-10, 4e-6))
        self.assertIn("elevated pre-FEC raw BER (10^-5.4)", signal.top_reasons)
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)


if __name__ == "__main__":
    unittest.main()
