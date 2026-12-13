"""The PFC report and its history describe one measurement per collection."""

import json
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
ECN = dict(tx_frames=1_000_000, ecn_marked_frames=200_000, rx_pause_frames=6000, tx_pause_frames=6000)


class ExportTimingTests(unittest.TestCase):
    def collect(self, lag, interval, increments):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "monitor-results"
        raw = root / "pfc-ecn-data" / "leaf_pfc_ecn.txt"
        raw.parent.mkdir(parents=True)
        for index in (0, 1):
            stamp = NOW - lag - (1 - index) * interval
            data = payload_for(3)
            for counter, (group, field) in pfc.COUNTER_PATHS.items():
                data["interface"]["swp1"]["counters"]["qos"][group]["3"][field] = (
                    10000 + index * increments.get(counter, 0)
                )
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


if __name__ == "__main__":
    unittest.main()
