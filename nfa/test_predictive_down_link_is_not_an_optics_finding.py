#!/usr/bin/env python3
"""A link that is down is not a receiver with too little light.

Seen on a fabric of 572 switches: every port the optical analysis graded
Down came out of the predictive model as a finding, 41 of 98.

- 31 were lanes of a breakout module that nothing is connected to (their
  sibling lanes were up). Each read the dark floor of -40 dBm and was a
  warning in every run for "low optical link margin" and "RX power outlier
  vs switch peers", with the advice to clean the fibre.
- 10 were the links of one server that was switched off. Its 8 backend
  links had also gone up and down that day and were critical.

No light on a link that is down is the state of the link, not a margin
running out. The optical, LLDP and flap analyses report that state.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from predictive_engine import (  # noqa: E402
    FeatureExtractor,
    NFASnapshot,
    NFASnapshotLoader,
    PhysicalPortSample,
    PredictiveRiskModel,
)
from predictive_analyzer import _build_raw_status_map

NOW = 1_796_571_000.0
TIMES = [NOW - age for age in (43440.0, 42840.0, 40920.0, 14280.0, 10920.0, 0.0)]
LAST = len(TIMES) - 1

DARK = {"rx_power_dbm": -40.0, "link_margin_db": -34.0, "bias_current_ma": 0.0,
        "raw_ber": None, "effective_ber": None, "ber_grade": "unknown"}
OPTICS_WORDS = ("low optical link margin", "RX power outlier vs switch peers", "degraded optical RX power")


class DownLinkTests(unittest.TestCase):
    """Eight ports of one switch, six samples each; swp1s0 is the one looked at."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def run_model(self, port1):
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
        context = {feature.port: feature.context for feature in features}
        signals = {signal.port: signal for signal in self.model.predict_features(features)}
        return signals, context

    def optics_reasons(self, signal):
        return [reason for reason in signal.top_reasons if reason.startswith(OPTICS_WORDS)]

    def test_a_lane_nothing_is_connected_to_is_no_finding(self):
        signals, context = self.run_model(lambda i: {**DARK, "health_status": "down"})
        signal = signals["swp1s0"]
        self.assertEqual(self.optics_reasons(signal), [])
        self.assertEqual(signal.severity, "INFO", signal.top_reasons)
        self.assertTrue(context["swp1s0"]["link_down"])
        self.assertFalse(context["swp2s0"]["link_down"])
        # Its dark reading does not make the lit lanes beside it look strong or weak either.
        self.assertEqual(signals["swp2s0"].severity, "INFO", signals["swp2s0"].top_reasons)

    def test_the_links_of_a_host_that_was_switched_off_are_no_optics_finding(self):
        def switched_off(i):
            if i < LAST:
                return {}
            return {**DARK, "health_status": "down", "flaps_1h": 1, "flaps_24h": 6}
        signal = self.run_model(switched_off)[0]["swp1s0"]
        self.assertEqual(self.optics_reasons(signal), [])
        self.assertIn("link carrier instability (1 flaps/1h, 6/24h)", signal.top_reasons)
        self.assertEqual(signal.severity, "INFO", signal.top_reasons)

    def test_a_link_that_keeps_going_down_is_still_a_finding(self):
        def bouncing(i):
            if i < LAST:
                return {}
            return {**DARK, "health_status": "down", "flaps_1h": 6, "flaps_24h": 25}
        signal = self.run_model(bouncing)[0]["swp1s0"]
        self.assertEqual(self.optics_reasons(signal), [])
        self.assertIn("link carrier instability (6 flaps/1h, 25/24h)", signal.top_reasons)
        self.assertNotEqual(signal.severity, "INFO", signal.top_reasons)

    def test_the_link_state_alone_says_a_link_is_down(self):
        signals, context = self.run_model(lambda i: {**DARK, "health_status": "unknown", "link_state": "down"})
        self.assertTrue(context["swp1s0"]["link_down"])
        self.assertEqual(self.optics_reasons(signals["swp1s0"]), [])
        self.assertEqual(signals["swp1s0"].severity, "INFO", signals["swp1s0"].top_reasons)

    def test_no_light_on_a_link_that_is_up_is_still_a_finding(self):
        # The same readings as the unused lane, on a link that is up: a receiver that failed.
        signals, context = self.run_model(lambda i: {**DARK, "health_status": "critical", "link_state": "up"})
        signal = signals["swp1s0"]
        self.assertFalse(context["swp1s0"]["link_down"])
        self.assertIn("low optical link margin (-34.00 dB, RX -40.00 dBm)", signal.top_reasons)
        self.assertTrue(any(reason.startswith("RX power outlier vs switch peers") for reason in signal.top_reasons),
                        signal.top_reasons)
        self.assertNotEqual(signal.severity, "INFO", signal.top_reasons)

    def test_a_weak_receiver_on_a_working_link_is_still_a_finding(self):
        signal = self.run_model(lambda i: {
            "rx_power_dbm": -9.87, "link_margin_db": 0.03, "health_status": "warning"})[0]["swp1s0"]
        self.assertIn("low optical link margin (0.03 dB, RX -9.87 dBm)", signal.top_reasons)
        self.assertTrue(any(reason.startswith("RX power outlier vs switch peers") for reason in signal.top_reasons),
                        signal.top_reasons)
        self.assertNotEqual(signal.severity, "INFO", signal.top_reasons)

    def test_idle_lanes_do_not_hide_a_working_receivers_warning(self):
        for fleet in (False, True):
            snapshot = NFASnapshot(timestamp=NOW)
            for n in range(1, 6):
                device = "spine" if fleet and n > 1 else "leaf"
                snapshot.physical[f"{device}:swp{n}"] = [PhysicalPortSample(
                    device=device, port=f"swp{n}", timestamp=NOW, link_state="up",
                    rx_power_dbm=-9.87 if n == 1 else 1.8, link_margin_db=0.03 if n == 1 else 11.7,
                    health_status="warning" if n == 1 else "good", bias_current_ma=20.0)]
            for dark in (0, 5, 12):
                for n in range(6, dark + 6):
                    snapshot.physical[f"leaf:swp{n}"] = [PhysicalPortSample(
                        device="leaf", port=f"swp{n}", timestamp=NOW, rx_power_dbm=-40.0,
                        link_state="down" if n % 2 else "unknown", health_status="unknown" if n % 2 else "down",
                        bias_current_ma=5.0)]
                with self.subTest(fleet=fleet, dark=dark):
                    weak = next(f for f in self.extractor.extract_physical(snapshot) if f.port == "swp1")
                    signal, = self.model.predict_features([weak])
                    self.assertEqual(signal.severity, "WARNING")
                    self.assertEqual(weak.peer_group_size, 5)
                    self.assertEqual(weak.context["peer_bias_median_ma"], 20.0)
                    if not dark:
                        baseline = signal.risk_score
                    self.assertEqual(signal.risk_score, baseline)

    def test_a_link_that_came_back_is_judged_by_its_light_again(self):
        def came_back_weak(i):
            if i < LAST:
                return {**DARK, "health_status": "down"}
            return {"rx_power_dbm": -9.87, "link_margin_db": 0.03, "health_status": "warning"}
        signals, context = self.run_model(came_back_weak)
        self.assertFalse(context["swp1s0"]["link_down"])
        self.assertIn("low optical link margin (0.03 dB, RX -9.87 dBm)", signals["swp1s0"].top_reasons)

    def test_explicit_empty_diagnostics_supersede_the_last_weak_reading(self):
        key = "leaf01:swp1"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "optical-history").mkdir()
            (root / "export").mkdir()
            shard = root / "optical-history" / "leaf01.json"
            export = root / "export" / "optical.json"
            for age in (60, 600, 86400, 604800):
                history = {key: [
                    {"timestamp": NOW - age - i * 600, "health": "critical",
                     "rx_power_dbm": -30 + i, "link_margin_db": -16 + i}
                    for i in reversed(range(6))
                ]}
                for status in ("unplugged", "unknown"):
                    for source in ("current", "export"):
                        with self.subTest(age=age, status=status, source=source), tempfile.TemporaryFile() as spool:
                            current = {key: {"last_updated": NOW, "health_status": status, "rx_power_dbm": None}}
                            row = {"device": "leaf01", "interface": "swp1", "health": status, "rx_power_dbm": None}
                            shard.write_text(json.dumps({"history": history, "current": current if source == "current" else {}}))
                            export.write_text(json.dumps({"generated_at": NOW, "rows": [row] if source == "export" else []}))
                            snap = NFASnapshotLoader().load(root, now=NOW, port_spool=spool)
                            feat, = self.extractor.extract_physical(snap)
                            signal, = self.model.predict_features([feat])
                            self.assertEqual(feat.context["health_status"], status)
                            self.assertFalse(feat.context["has_optical"])
                            self.assertEqual(_build_raw_status_map(snap)["physical", key], status)
                            self.assertEqual(feat.slope_metrics["rx_power_slope_db_per_24h"], 0)
                            self.assertEqual(signal.severity, "INFO", signal.top_reasons)
                            if status == "unknown":
                                self.assertEqual(feat.context["last_rx_age_seconds"], age)
                                self.assertIn("unavailable", signal.top_reasons[0])

    def test_an_unrelated_reading_does_not_invalidate_optics_or_hide_flaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "export").mkdir()
            (root / "export" / "optical.json").write_text(json.dumps({
                "generated_at": NOW - 600, "rows": [{"device": "leaf", "interface": "swp1",
                    "health": "critical", "rx_power_dbm": -30, "link_margin_db": -16}]}))
            (root / "export" / "flap.json").write_text(json.dumps({
                "generated_at": NOW, "rows": [{"device": "leaf", "interface": "swp1",
                    "flaps_1h": 6, "flaps_24h": 25}]}))
            feat, = self.extractor.extract_physical(NFASnapshotLoader().load(root, now=NOW))
            self.assertTrue(feat.context["has_optical"])
            (root / "export" / "optical.json").write_text(json.dumps({
                "generated_at": NOW, "rows": [{"device": "leaf", "interface": "swp1", "health": "unknown"}]}))
            feat, = self.extractor.extract_physical(NFASnapshotLoader().load(root, now=NOW))
            signal, = self.model.predict_features([feat])
            self.assertFalse(feat.context["has_optical"])
            self.assertNotEqual(signal.severity, "INFO")
            self.assertIn("link carrier instability", signal.top_reasons[0])


if __name__ == "__main__":
    unittest.main()
