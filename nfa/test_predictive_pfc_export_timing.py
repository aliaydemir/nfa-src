"""The PFC report and its history describe one measurement per collection."""

import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import process_pfc_ecn_data as pfc
from predictive_engine import FeatureExtractor, NFASnapshotLoader, PredictiveRiskModel
from test_pfc_ecn_priority import payload_for

NOW = 1_800_000_000
ECN = dict(tx_frames=1_000_000, ecn_marked_frames=200_000, rx_pause_frames=240_000, tx_pause_frames=240_000)


class ExportTimingTests(unittest.TestCase):
    def collect(self, lag, interval, increments, *, partial=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "monitor-results"
        raw = root / "pfc-ecn-data" / "leaf_pfc_ecn.txt"
        raw.parent.mkdir(parents=True)
        ages = (interval, 600, 0) if partial else (interval, 0)
        for age in ages:
            stamp = NOW - lag - age
            data = payload_for(3)
            for counter, (group, field) in pfc.COUNTER_PATHS.items():
                data["interface"]["swp1"]["counters"]["qos"][group]["3"][field] = (
                    10000 + (0 if age else increments.get(counter, 0))
                )
            if partial and age == 600:
                del data["interface"]["swp1"]["counters"]["qos"]["pfc-stats"]
            raw.write_text("\n".join([
                "__NFA_PFC_ECN_INVENTORY_STATUS__:OK:1", "__NFA_PFC_ECN_PORT_START__:swp1",
                json.dumps(data), "__NFA_PFC_ECN_PORT_STATUS__:swp1:OK:0",
                "__NFA_PFC_ECN_PORT_END__:swp1", "",
            ]))
            os.utime(raw, (stamp, stamp))
            with (mock.patch.object(pfc.time, "time", return_value=stamp + lag),
                  mock.patch.dict(os.environ, {"PFC_ECN_PRIORITY": "3", "PFC_ECN_SHARD_MAX_PARALLEL": "1"})):
                self.assertTrue(pfc.process_pfc_ecn_data_files(str(raw.parent)))
        return root

    def score(self, root, lag):
        with tempfile.TemporaryFile() as spool:
            snapshot = NFASnapshotLoader().load(root, now=NOW, port_spool=spool)
            self.assertEqual(len(snapshot.congestion["leaf:swp1"]), 2)
            feat, = FeatureExtractor().extract_congestion(snapshot)
            self.assertEqual(feat.timestamp, NOW - lag)
            signal, = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json").predict_features([feat])
            return feat.context, signal

    def test_publishing_late_cannot_change_the_ecn_score(self):
        scores = []
        for lag in (120, 121, 420):
            with self.subTest(lag=lag):
                root = self.collect(lag, 600, ECN)
                context, signal = self.score(root, lag)
                self.assertEqual(context["ecn_share_percent"], 20)
                self.assertEqual(signal.severity, "WARNING")
                scores.append(signal.risk_score)
                row, = json.loads((root / "export/pfc-ecn.json").read_text())["rows"]
                self.assertEqual(row["timestamp"], NOW - lag)
                self.assertEqual(row["sample_duration_seconds"], 600)
                self.assertEqual(row["ecn_share_percent"], 20)
        self.assertEqual(len(set(scores)), 1)

    def test_a_long_loss_only_sample_is_excluded_even_without_a_pause_rate(self):
        root = self.collect(420, 30000, {"tx_uc_buffer_discards": 5000})
        context, signal = self.score(root, 420)
        self.assertEqual(context["sample_span_seconds"], 30000)
        self.assertEqual(signal.tier_scores["tier1_physics"], 0)
        self.assertEqual(context["loss_delta"], 0)

    def test_only_congestion_readings_advance_the_congestion_series(self):
        root = self.collect(420, 600, dict(
            ECN, tx_pause_frames=600_000, rx_pause_frames=600_000,
            tx_uc_buffer_discards=5000, wred_discards=2,
        ))
        _, reference = self.score(root, 420)
        self.assertEqual(reference.severity, "CRITICAL")
        telemetry = root / "telemetry-series.json"
        for offset in (120, 121, 420):
            stamp = NOW - 420 + offset
            for rates in ({"crc_errors_rate": 0}, {"fcs_errors_rate": 15},
                          {"tx_wait_rate": None}, {"egress_hoq_rate": "NaN"}):
                with self.subTest(offset=offset, rates=rates):
                    telemetry.write_text(json.dumps({"ports": {
                        "leaf:swp1": [{"timestamp": stamp, **rates}]
                    }}))
                    _, signal = self.score(root, 420)
                    self.assertEqual(signal.risk_score, reference.risk_score)
            for metric in ("if_out_octets", "ether_stats_crc_align_errors"):
                with self.subTest(offset=offset, metric=metric):
                    telemetry.write_text(json.dumps({"data": {"result": [{
                        "metric": {"__name__": "cumulus_nvswitch_interface_" + metric,
                                   "net_host_name": "leaf", "interface": "swp1"},
                        "value": [stamp, "0"],
                    }]}}))
                    _, signal = self.score(root, 420)
                    self.assertEqual(signal.risk_score, reference.risk_score)

        # A reported zero *is* an observation of that family.
        telemetry.write_text(json.dumps({"ports": {
            "leaf:swp1": [{"timestamp": NOW, "crc_errors_rate": 2, "tx_wait_rate": 0}]
        }}))
        snap = NFASnapshotLoader().load(root, now=NOW)
        self.assertEqual(snap.congestion["leaf:swp1"][-1].timestamp, NOW)
        self.assertEqual(snap.congestion["leaf:swp1"][-1].tx_wait_rate, 0)
        self.assertEqual(snap.physical["leaf:swp1"][-1].crc_errors_rate, 2)

    def test_an_older_export_matches_the_history_only_with_the_same_counters(self):
        for interval, increments in ((600, ECN), (30000, {"tx_uc_buffer_discards": 5000})):
            with self.subTest(interval=interval):
                root = self.collect(420, interval, increments)
                export = root / "export/pfc-ecn.json"
                payload = json.loads(export.read_text())
                row, = payload["rows"]
                for key in ("timestamp", "sample_duration_seconds", "ecn_share_percent"):
                    row.pop(key, None)
                export.write_text(json.dumps(payload))
                context, _ = self.score(root, 420)
                self.assertEqual(context["sample_span_seconds"], interval)
                self.assertEqual(context["ecn_share_percent"], 20 if increments == ECN else 0)
                if increments == ECN:
                    row["rx_pause_rate"] /= 2
                    export.write_text(json.dumps(payload))
                    newer = NFASnapshotLoader().load(root, now=NOW).congestion["leaf:swp1"][-1]
                    self.assertEqual(newer.timestamp, NOW)
                    row["rx_pause_rate"] *= 2
                row["loss_delta"] = 17
                export.write_text(json.dumps(payload))
                newer = NFASnapshotLoader().load(root, now=NOW).congestion["leaf:swp1"][-1]
                self.assertEqual(newer.timestamp, NOW)
                self.assertEqual(newer.loss_delta, 17)

    def test_returning_pause_counters_keep_their_own_measurement_intervals(self):
        for interval in (1200, 3600, 7200, 7201):
            root = self.collect(0, interval, dict(
                tx_pause_frames=2400, rx_pause_frames=2400, ecn_marked_frames=600,
            ), partial=True)
            export = root / "export" / "pfc-ecn.json"
            row, = json.loads(export.read_text())["rows"]
            self.assertEqual(row["sample_duration_seconds"], 600)
            self.assertAlmostEqual(row["rx_pause_rate"], 2400 / interval)
            shard = root / "pfc-ecn-history" / "leaf.json"
            history = json.loads(shard.read_text())
            for inputs in ("both", "history", "old-history-and-export"):
                with self.subTest(interval=interval, inputs=inputs):
                    if inputs == "history":
                        saved = export.read_text()
                        export.unlink()
                    if inputs == "old-history-and-export":
                        export.write_text(saved)
                        history["history"]["leaf:swp1"][-1].pop("rates", None)
                        shard.write_text(json.dumps(history))
                    with tempfile.TemporaryFile() as spool:
                        snap = NFASnapshotLoader().load(root, now=NOW, port_spool=spool)
                        sample = snap.congestion["leaf:swp1"][-1]
                        self.assertAlmostEqual(sample.rx_pause_rate, 2400 / interval)
                        self.assertAlmostEqual(sample.tx_pause_rate, 2400 / interval)
                        self.assertEqual(sample.ecn_marked_rate, 1)
                        self.assertAlmostEqual(sample.sample_duration_seconds, interval)
                        feat, = FeatureExtractor().extract_congestion(snap)
                        self.assertAlmostEqual(feat.context["rx_pause_rate"],
                                               2400 / interval if interval <= 7200 else 0)

    def test_loss_components_are_counted_once_with_or_without_history(self):
        root = self.collect(420, 600, dict(
            ECN, tx_pause_frames=0, rx_pause_frames=0,
            tx_uc_buffer_discards=3, wred_discards=2,
        ))

        def loss_score(expected):
            snap = NFASnapshotLoader().load(root, now=NOW)
            feature, = FeatureExtractor().extract_congestion(snap)
            self.assertEqual(feature.context["loss_delta"], expected)
            index = feature.feature_names.index("loss_delta_log1p")
            self.assertAlmostEqual(math.expm1(feature.values[index]), expected)
            signal, = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json").predict_features([feature])
            return signal.severity, signal.risk_score

        baseline = loss_score(5)
        self.assertEqual(baseline[0], "INFO")
        shard = root / "pfc-ecn-history" / "leaf.json"
        data = json.loads(shard.read_text())
        shard.unlink()
        self.assertEqual(loss_score(5), baseline)
        (root / "export" / "pfc-ecn.json").unlink()
        latest = data["history"]["leaf:swp1"][-1]
        del latest["loss_delta"]
        shard.write_text(json.dumps(data))
        self.assertEqual(loss_score(5), baseline)
        # A reported total takes precedence over any component counters.
        latest["loss_delta"] = 0
        shard.write_text(json.dumps(data))
        loss_score(0)


if __name__ == "__main__":
    unittest.main()
