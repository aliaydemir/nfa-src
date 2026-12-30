#!/usr/bin/env python3
"""A lossless fabric with traffic has pause frames, and that predicts nothing.

Jobs that start and stop on 640 ports, no packet lost: 17 good ports were "Warning, 48
hours", for example for "elevated RX PFC pause rate (14.7 frames/s)". At 400 Gb/s fifteen
frames a second hold a port for a thousandth of the time, a hundred for one percent.
"""

import random
import sys
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from predictive_engine import CongestionPortSample, FeatureExtractor, NFASnapshot, PredictiveRiskModel  # noqa: E402

NOW = 1_796_616_000.0


class PauseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")

    def judge(self, rates_by_port, **newest):
        """{port: signal} from pause rates that a port had in the scans of the last hours, ten minutes apart."""
        snapshot = NFASnapshot(timestamp=NOW)
        for port, rates in rates_by_port.items():
            snapshot.congestion[f"leaf01:{port}"] = [
                CongestionPortSample(device="leaf01", port=port, timestamp=NOW - 600.0 * (len(rates) - 1 - number), sample_duration_seconds=600.0,
                                     rx_pause_rate=rx, tx_pause_rate=tx, rx_pause_delta=int(rx * 600), tx_pause_delta=int(tx * 600),
                                     signal="pfc" if rx or tx else "quiet", **(newest if number == len(rates) - 1 else {}))
                for number, (rx, tx) in enumerate(rates)]
        return {signal.port: signal for signal in self.model.predict_features(FeatureExtractor().extract_congestion(snapshot))}

    def test_a_day_of_traffic_without_a_loss_is_no_finding(self):
        chance = random.Random(7)
        ports = {f"swp{number}": [(chance.uniform(0, 100), chance.uniform(0, 100)) if chance.random() < 0.3 else (0.0, 0.0) for _scan in range(24)]
                 for number in range(1, 33)}
        # One that was quiet, and one that went up all the time
        ports["swp40"] = [(0.0, 0.0)] * 23 + [(99.0, 99.0)]
        ports["swp41"] = [(4.0 * number, 0.0) for number in range(24)]
        for port, signal in self.judge(ports).items():
            self.assertEqual(signal.severity, "INFO", port)
            self.assertFalse([reason for reason in signal.top_reasons if "pause" in reason], port)

    def test_a_port_that_is_held_is_one(self):
        ports = {f"swp{number}": [(0.0, 0.0)] * 24 for number in range(1, 13)}
        found = self.judge({**ports, "swp5": [(0.0, 0.0)] * 20 + [(1500.0, 0.0), (3000.0, 0.0), (5000.0, 0.0), (6667.0, 0.0)]})
        self.assertIn(found["swp5"].severity, ("WARNING", "CRITICAL"))
        self.assertTrue(any("elevated RX PFC pause rate (6667.0 frames/s" in reason for reason in found["swp5"].top_reasons))
        self.assertEqual({signal.severity for port, signal in found.items() if port != "swp5"}, {"INFO"})

    def test_a_little_above_is_a_little(self):
        """No step at the limit: a port that goes to and fro around it is not a warning every other scan."""
        score = lambda rate: self.judge({"swp1": [(rate, 0.0)] * 6})["swp1"].tier_scores["tier1_physics"]
        self.assertEqual(score(100.0), 0.0)
        self.assertLess(score(103.0), 10.0)
        self.assertGreater(score(3000.0), score(300.0))

    def test_a_loss_counts_at_once(self):
        ports = {f"swp{number}": [(20.0, 0.0)] * 12 for number in range(1, 9)}
        found = self.judge(ports, loss_delta=4000)
        self.assertTrue(all(any("discards" in reason for reason in signal.top_reasons) for signal in found.values()))
        self.assertGreater(found["swp1"].risk_score, self.judge(ports)["swp1"].risk_score + 10)


if __name__ == "__main__":
    unittest.main()
