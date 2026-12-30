#!/usr/bin/env python3
"""Counters that span hours do not say what a port does now.

Seen on a fabric of 572 switches whose collections were hours apart. A
night of load ran over 26,778 ports and was over before the next
collection. The rate of a PFC/ECN sample is its count divided by the time
the counters span, so that collection read 8.5 hours of pause frames as
"14 frames a second":

- every loaded port had "elevated RX PFC pause rate" and "accelerating PFC
  pause onset": 16,006 warnings on 276 switches, for load that had ended;
- nine minutes later the fabric was quiet again, but 64 ports had not been
  read the time before (the per-switch time budget ran out), so their
  counters now spanned 8.6 hours. The 21 of one spine stood out against
  109 quiet ports of the same switch and were 8 critical and 13 warning.

A sample that spans more than two hours is an average over that time. The
port is not scored on it, it is no peer of ports read over minutes, and it
is no point of a pause or ECN trend. The PFC/ECN report shows what the
counters added up to.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from predictive_engine import (  # noqa: E402
    CongestionPortSample,
    FeatureExtractor,
    NFASnapshot,
    NFASnapshotLoader,
    PredictiveRiskModel,
)
from predictive_engine import features  # noqa: E402

NOW = 1_796_616_000.0
# Collections of the day before, hours apart; the port was quiet in each.
QUIET_AGES = [76000.0, 70800.0, 67500.0, 45000.0, 37600.0, 36700.0, 30960.0]
NIGHT = 30964.0          # 8.6 hours of counters
MINUTES = 523.0          # the collection nine minutes after the one before
LOAD = {"rx_pause_rate": 120.0, "tx_pause_rate": 9.0, "ecn_marked_rate": 1550.0,
        "ecn_share_percent": 11.54, "rx_pause_delta": 3715680, "tx_pause_delta": 278676,
        "ecn_marked_delta": 47985090, "signal": "combined"}
NOT_NOW = "an average over that time, not what the port does now"


def sample(port, age, span, load=None):
    return CongestionPortSample(device="spine01", port=port, timestamp=NOW - age,
                                sample_duration_seconds=span, **(load or {}))


def history(port, newest_span, loaded):
    """A port that was quiet all day and whose newest sample spans `newest_span`."""
    return [sample(port, age, 900.0) for age in QUIET_AGES] + [
        sample(port, 0.0, newest_span, LOAD if loaded else None)]


class LongSampleTests(unittest.TestCase):
    """Twelve ports of one switch; swp1 is the one looked at."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def score(self, series_by_port):
        snapshot = NFASnapshot(timestamp=NOW)
        for port, series in series_by_port.items():
            snapshot.congestion[f"spine01:{port}"] = series
        feats = self.extractor.extract_congestion(snapshot)
        signals = {s.port: s for s in self.model.predict_features(feats)}
        return signals, {f.port: f for f in feats}

    def switch(self, loaded_ports, loaded_span, quiet_span=MINUTES):
        return self.score({
            f"swp{n}": history(f"swp{n}", loaded_span if n <= loaded_ports else quiet_span,
                               loaded=n <= loaded_ports)
            for n in range(1, 13)})

    def test_a_night_of_load_read_hours_later_is_not_congestion_now(self):
        signals, _feats = self.switch(loaded_ports=12, loaded_span=NIGHT)
        for port, signal in signals.items():
            with self.subTest(port=port):
                self.assertEqual(signal.severity, "INFO")
                self.assertEqual(signal.tier_scores["tier1_physics"], 0.0)
        self.assertIn("PFC/ECN counters span 8.6 h", signals["swp1"].top_reasons[0])
        self.assertIn(NOT_NOW, signals["swp1"].top_reasons[0])
        self.assertFalse([r for r in signals["swp1"].top_reasons if "pause rate" in r or "onset" in r])

    def test_the_same_counts_over_ten_minutes_are_a_finding(self):
        signals, _feats = self.switch(loaded_ports=12, loaded_span=600.0)
        self.assertEqual({signal.severity for signal in signals.values()}, {"WARNING"})
        self.assertTrue(any("elevated RX PFC pause rate (120.0 frames/s" in r
                            for r in signals["swp1"].top_reasons))

    def test_ports_read_a_collection_late_do_not_stand_out_against_quiet_ones(self):
        signals, feats = self.switch(loaded_ports=3, loaded_span=NIGHT)
        self.assertEqual({signal.severity for signal in signals.values()}, {"INFO"})
        self.assertIn(NOT_NOW, signals["swp1"].top_reasons[0])
        self.assertEqual(feats["swp1"].peer_zscore, 0.0)
        self.assertEqual(feats["swp1"].context["sample_span_seconds"], NIGHT)
        # The nine quiet ports are judged among themselves.
        self.assertEqual(feats["swp9"].peer_group_size, 9)
        self.assertNotIn(NOT_NOW, " ".join(signals["swp9"].top_reasons))

    def test_three_ports_that_pause_now_among_quiet_ones_still_stand_out(self):
        signals, feats = self.switch(loaded_ports=3, loaded_span=600.0, quiet_span=600.0)
        self.assertEqual([signals[f"swp{n}"].severity for n in (1, 2, 3)], ["WARNING"] * 3)
        self.assertGreater(signals["swp1"].risk_score, 65.0)
        self.assertGreater(feats["swp1"].peer_zscore, 3.0)
        self.assertEqual(feats["swp1"].peer_group_size, 12)
        self.assertEqual({signals[f"swp{n}"].severity for n in range(4, 13)}, {"INFO"})

    def test_two_hours_of_counters_are_still_a_reading(self):
        limit = features.CONGESTION_SAMPLE_MAX_SPAN_SECONDS
        self.assertEqual(limit, 7200.0)
        self.assertFalse(features.spans_too_long(sample("swp1", 0.0, limit)))
        self.assertTrue(features.spans_too_long(sample("swp1", 0.0, limit + 1.0)))
        signals, _feats = self.switch(loaded_ports=12, loaded_span=limit)
        self.assertEqual(signals["swp1"].severity, "WARNING")
        signals, _feats = self.switch(loaded_ports=12, loaded_span=limit + 1.0)
        self.assertEqual(signals["swp1"].severity, "INFO")

    def test_a_long_sample_is_no_point_of_a_trend(self):
        # Ten-minute collections after the night: the port is quiet again.
        after = [sample("swp1", age, 600.0) for age in (1200.0, 600.0, 0.0)]
        quiet_day = [sample("swp1", 30960.0 + age, 900.0) for age in QUIET_AGES]
        night = sample("swp1", 1800.0, NIGHT, LOAD)
        with_night = self.score({"swp1": quiet_day + [night] + after})[1]["swp1"]
        without = self.score({"swp1": quiet_day + after})[1]["swp1"]
        self.assertEqual(with_night.slope_metrics, without.slope_metrics)
        self.assertEqual(with_night.values, without.values)
        self.assertEqual(with_night.slope_metrics["rx_pause_log_slope_per_1h"], 0.0)
        self.assertEqual(with_night.slope_metrics["pfc_pause_accel"], 0.0)

    def test_a_port_that_pauses_now_is_judged_without_its_night(self):
        # The night's average is neither the start of a climb nor the level to fall from.
        day = [sample("swp1", 30960.0 + age, 900.0) for age in QUIET_AGES]
        night = sample("swp1", 1800.0, NIGHT, LOAD)
        now = [sample("swp1", age, 600.0, LOAD) for age in (1200.0, 600.0, 0.0)]
        with_night = self.score({"swp1": day + [night] + now})
        without = self.score({"swp1": day + now})
        self.assertEqual(with_night[1]["swp1"].values, without[1]["swp1"].values)
        self.assertEqual(with_night[0]["swp1"].severity, without[0]["swp1"].severity)
        self.assertNotIn(NOT_NOW, " ".join(with_night[0]["swp1"].top_reasons))


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def iso(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).isoformat()


class IndependentTelemetryTests(unittest.TestCase):
    """A PFC collection gap must not hide a live reading from another collector."""

    def score(self, lag, *, on_disk, native, status="analyzed"):
        rates = {"rx_buffer_full_rate": 100, "egress_hoq_rate": 20,
                 "egress_hoq_stall_rate": 20, "tx_wait_rate": 1000, "if_out_discards_rate": 2000}
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile() as spool:
            root = Path(tmp)
            if lag is not None:
                # Nonzero stale counters must not leak into the live score either.
                write_json(root / "pfc-ecn-history" / "leaf.json", {"history": {"leaf:swp1": [{
                    "timestamp": NOW - lag, "sample_duration_seconds": NIGHT if status == "analyzed" else MINUTES,
                    "sample_status": status, "signal": "combined", "loss_delta": 99,
                    "deltas": {"tx_pause_frames": 300000}, "ecn_share_percent": 75,
                }]}})
            if native:
                names = ["rx_buffer_full", "discards_egress_hoq", "discards_egress_hoq_stall",
                         "tx_wait", "if_out_discards"]
                write_json(root / "prometheus_telemetry.json", {"data": {"result": [
                    {"metric": {"__name__": name, "host": "leaf", "interface": "swp1"},
                     "value": [NOW, str(value)]} for name, value in zip(names, rates.values())
                ]}})
            else:
                write_json(root / "otel_telemetry.json", {"ports": {"leaf:swp1": [{"timestamp": NOW, **rates}]}})
            snapshot = NFASnapshotLoader().load(root, now=NOW, port_spool=spool if on_disk else None)
            feat, = FeatureExtractor().extract_congestion(snapshot)
            signal, = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json").predict_features([feat])
            self.assertEqual(signal.severity, "CRITICAL")
            self.assertEqual(feat.domains, ["prometheus_otel"])
            self.assertEqual(feat.sample_count, 1)
            self.assertEqual(feat.context["loss_delta"], 0)
            return signal.risk_score, signal.top_reasons, feat.values

    def test_live_telemetry_keeps_its_score_across_the_merge_boundary(self):
        baseline = self.score(None, on_disk=False, native=False)
        for on_disk in (False, True):
            for native in (False, True):
                for lag in (0, 120, 121, -10):
                    with self.subTest(on_disk=on_disk, native=native, lag=lag):
                        self.assertEqual(self.score(lag, on_disk=on_disk, native=native), baseline)
        for status in ("first_sample", "collection_error"):
            with self.subTest(status=status):
                self.assertEqual(self.score(0, on_disk=True, native=False, status=status), baseline)


class ExportRowTests(unittest.TestCase):
    """The newest sample of a port is its export row when the switch was
    read more than two minutes before the export was written. The row has
    counts and rates but not the length of its sample."""

    def load(self, read_before_export):
        read_at = NOW - read_before_export
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json(root / "pfc-ecn-history" / "spine01.json", {"history": {
                "spine01:swp1": [
                    {"timestamp": read_at - NIGHT, "sample_duration_seconds": 6013.3,
                     "sample_status": "analyzed", "signal": "quiet", "deltas": {}},
                    {"timestamp": read_at, "sample_duration_seconds": NIGHT,
                     "sample_status": "analyzed", "signal": "combined", "ecn_share_percent": 11.54,
                     "deltas": {"rx_pause_frames": 391676, "tx_pause_frames": 28740,
                                "ecn_marked_frames": 47985090}}],
                "spine01:swp2": [
                    {"timestamp": read_at - MINUTES, "sample_duration_seconds": NIGHT,
                     "sample_status": "analyzed", "signal": "quiet", "deltas": {}},
                    {"timestamp": read_at, "sample_duration_seconds": MINUTES,
                     "sample_status": "analyzed", "signal": "quiet", "deltas": {}}],
            }})
            write_json(root / "export" / "pfc-ecn.json", {"generated_at": iso(NOW), "rows": [
                {"device": "spine01", "interface": "swp1", "status": "combined", "signal": "combined",
                 "sample_status": "analyzed", "rx_pause_delta": 391676,
                 "rx_pause_rate": 391676 / NIGHT, "tx_pause_delta": 28740,
                 "tx_pause_rate": 28740 / NIGHT, "ecn_marked_delta": 47985090,
                 "ecn_marked_rate": 47985090 / NIGHT, "loss_delta": 0},
                {"device": "spine01", "interface": "swp2", "status": "quiet", "signal": "quiet",
                 "sample_status": "analyzed", "rx_pause_delta": 0, "rx_pause_rate": 0.0,
                 "tx_pause_delta": 0, "tx_pause_rate": 0.0, "ecn_marked_delta": 0,
                 "ecn_marked_rate": 0.0, "loss_delta": 0},
            ]})
            return NFASnapshotLoader().load(root, now=NOW)

    def test_a_count_divided_by_its_rate_is_the_length_of_the_sample(self):
        self.assertAlmostEqual(features._rate_span_seconds(
            {"rx_pause_delta": 391676, "rx_pause_rate": 391676 / NIGHT}), NIGHT, places=6)
        # The longest of the counters that have a rate decides.
        self.assertAlmostEqual(features._rate_span_seconds(
            {"rx_pause_delta": 100, "rx_pause_rate": 100 / 600.0,
             "ecn_marked_delta": 5000, "ecn_marked_rate": 5000 / NIGHT}), NIGHT, places=6)
        for row in ({}, {"rx_pause_delta": 0, "rx_pause_rate": 0.0},
                    {"rx_pause_delta": 12, "rx_pause_rate": None},
                    {"rx_pause_delta": None, "rx_pause_rate": 3.0}):
            with self.subTest(row=row):
                self.assertEqual(features._rate_span_seconds(row), 0.0)

    def test_the_row_of_a_switch_read_minutes_before_the_export_knows_its_span(self):
        for read_before_export in (38.0, 123.0, 400.0):
            with self.subTest(read_before_export=read_before_export):
                snapshot = self.load(read_before_export)
                newest = snapshot.congestion["spine01:swp1"][-1]
                self.assertAlmostEqual(newest.sample_duration_seconds, NIGHT, places=3)
                self.assertTrue(features.spans_too_long(newest))
                quiet = snapshot.congestion["spine01:swp2"][-1]
                self.assertFalse(features.spans_too_long(quiet))
                signals = {s.port: s for s in PredictiveRiskModel.load(
                    SCRIPT_DIR / "predictive_model.json").predict_features(
                        FeatureExtractor().extract_congestion(snapshot))}
                self.assertEqual(signals["swp1"].severity, "INFO")
                self.assertIn(NOT_NOW, signals["swp1"].top_reasons[0])
                self.assertEqual(signals["swp2"].severity, "INFO")
                self.assertNotIn(NOT_NOW, " ".join(signals["swp2"].top_reasons))


if __name__ == "__main__":
    unittest.main()
