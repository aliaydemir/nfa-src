#!/usr/bin/env python3
"""Regression tests for the per-device PFC/ECN history shard store."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(SCRIPT_DIR.parent / "html"))

import ai_correlate
import ai_insights
import analysis_sidecar
import process_pfc_ecn_data as analyzer
import validate_analysis_json


RAW_PORT = """\
__NFA_PFC_ECN_INVENTORY_STATUS__:OK:1
__NFA_PFC_ECN_PORT_START__:swp1
__NFA_PFC_ECN_PORT_STATUS__:swp1:ERROR:124
PFC/ECN command timed out
__NFA_PFC_ECN_PORT_END__:swp1
"""


class PfcEcnHistoryShardTests(unittest.TestCase):
    def setUp(self):
        # Deterministic, spawn-free test runs.
        self._env = mock.patch.dict(
            os.environ, {"PFC_ECN_SHARD_MAX_PARALLEL": "1"}
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def _run(self, result_dir: Path, statuses):
        data_dir = result_dir / "pfc-ecn-data"
        snapshot = (dict(statuses), 0.0, True)
        with (
            mock.patch.object(analyzer, "read_asset_snapshot", return_value=snapshot),
            mock.patch.object(analyzer, "asset_snapshot_is_valid", return_value=True),
            mock.patch.object(
                analyzer, "asset_snapshot_is_authoritative", return_value=True
            ),
            mock.patch.object(analyzer, "is_current_collection", return_value=True),
        ):
            return analyzer.process_pfc_ecn_data_files(str(data_dir))

    def _result_tree(self, hosts):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        result_dir = Path(temporary.name) / "monitor-results"
        data_dir = result_dir / "pfc-ecn-data"
        data_dir.mkdir(parents=True)
        for hostname in hosts:
            (data_dir / f"{hostname}_pfc_ecn.txt").write_text(
                RAW_PORT, encoding="utf-8"
            )
        return result_dir

    def test_fresh_run_writes_per_device_shards_with_sidecars(self):
        result_dir = self._result_tree(["leaf1", "leaf2"])
        self.assertTrue(self._run(result_dir, {"leaf1": "OK", "leaf2": "OK"}))

        shard_dir = result_dir / "pfc-ecn-history"
        self.assertFalse((result_dir / "pfc_ecn_history.json").exists())
        for hostname in ("leaf1", "leaf2"):
            shard = shard_dir / f"{hostname}.json"
            state = json.loads(shard.read_text(encoding="utf-8"))
            self.assertEqual(state["host"], hostname)
            self.assertEqual(len(state["history"][f"{hostname}:swp1"]), 1)
            self.assertTrue(analysis_sidecar.sidecar_matches(shard))

        # The whole shard directory validates as one contract entry.
        results = validate_analysis_json.validate_json_files(
            result_dir, ["pfc-ecn-history/"], max_workers=1
        )
        self.assertIsNone(results[0][2])

    def test_second_run_appends_to_existing_shard(self):
        result_dir = self._result_tree(["leaf1"])
        raw_file = result_dir / "pfc-ecn-data" / "leaf1_pfc_ecn.txt"
        later = time.time()
        os.utime(raw_file, (later - 5, later - 5))
        self.assertTrue(self._run(result_dir, {"leaf1": "OK"}))
        # A fresh collection carries a newer raw-file mtime.
        os.utime(raw_file, (later, later))
        self.assertTrue(self._run(result_dir, {"leaf1": "OK"}))
        shard = result_dir / "pfc-ecn-history" / "leaf1.json"
        state = json.loads(shard.read_text(encoding="utf-8"))
        self.assertEqual(len(state["history"]["leaf1:swp1"]), 2)

    def test_change_of_priority_starts_a_separate_sample_window(self):
        result = self._result_tree(["leaf1"])
        raw = result / "pfc-ecn-data/leaf1_pfc_ecn.txt"
        qos = {}
        for group, field in analyzer.COUNTER_PATHS.values():
            for priority, value in (("3", 0), ("4", 3000)):
                qos.setdefault(group, {}).setdefault(priority, {})[field] = value
        raw.write_text(RAW_PORT.replace("ERROR:124", "OK:0").replace(
            "PFC/ECN command timed out", json.dumps({"qos": qos})))
        start = time.time() - 300
        for i, (priority, signal) in enumerate([("3", "first_sample"),
                                                 ("4", "first_sample"), ("4", "quiet")]):
            os.environ["PFC_ECN_PRIORITY"] = priority
            stamp = start + 60 * i
            os.utime(raw, (stamp, stamp))
            self.assertTrue(self._run(result, {"leaf1": "OK"}))
            row, = json.loads((result / "export/pfc-ecn.json").read_text())["rows"]
            self.assertEqual(row["signal"], signal)
        shard = json.loads((result / "pfc-ecn-history/leaf1.json").read_text())
        self.assertEqual(shard["priority"], "4")
        self.assertEqual(len(shard["history"]["leaf1:swp1"]), 2)

    def test_untagged_counters_require_a_matching_previous_report(self):
        for old in ("4", None, "3"):
            with self.subTest(previous=old):
                result = self._result_tree(["leaf1"])
                raw = result / "pfc-ecn-data/leaf1_pfc_ecn.txt"
                qos = {}
                for group, field in analyzer.COUNTER_PATHS.values():
                    qos.setdefault(group, {}).setdefault("3", {})[field] = 100
                raw.write_text(RAW_PORT.replace("ERROR:124", "OK:0").replace(
                    "PFC/ECN command timed out", json.dumps({"qos": qos})))
                os.environ["PFC_ECN_PRIORITY"] = "3"
                if old:
                    (result / "pfc-ecn-analysis.html").write_text(
                        f'<th title="Cumulative TC{old} ECN-marked frames">ECN Total</th>')
                prev = {"timestamp": time.time() - 300, "counters": {
                    key: 0 for key in analyzer.COUNTER_PATHS}}
                (result / "pfc_ecn_baseline.json").write_text(
                    json.dumps({"ports": {"leaf1:swp1": prev}}))
                self.assertTrue(self._run(result, {"leaf1": "OK"}))
                row, = json.loads((result / "export/pfc-ecn.json").read_text())["rows"]
                self.assertEqual(row["signal"], "loss" if old == "3" else "first_sample")

    def test_rerun_without_new_collection_does_not_double_append(self):
        result_dir = self._result_tree(["leaf1"])
        self.assertTrue(self._run(result_dir, {"leaf1": "OK"}))
        # Re-analysis (or a broken-pool retry) over the same raw file must
        # recognize the already-merged shard by its source_mtime.
        self.assertTrue(self._run(result_dir, {"leaf1": "OK"}))
        shard = result_dir / "pfc-ecn-history" / "leaf1.json"
        state = json.loads(shard.read_text(encoding="utf-8"))
        self.assertEqual(len(state["history"]["leaf1:swp1"]), 1)

    def _collect_loss(self, partial=False):
        os.environ["PFC_ECN_PRIORITY"] = "3"
        result = self._result_tree(["leaf1"])
        raw = result / "pfc-ecn-data/leaf1_pfc_ecn.txt"
        start = time.time() - 620
        for index in range(3):
            qos = {}
            for group, field in analyzer.COUNTER_PATHS.values():
                if partial and field == "wred-discards":
                    continue
                value = 1000 + (index * 200 if field == "tx-uc-buffer-discards" else 0)
                qos.setdefault(group, {}).setdefault("3", {})[field] = value
            raw.write_text(RAW_PORT.replace("ERROR:124", "OK:0").replace(
                "PFC/ECN command timed out", json.dumps({"qos": qos})))
            stamp = start + index * 300
            os.utime(raw, (stamp, stamp))
            self.assertTrue(self._run(result, {"leaf1": "OK"}))
        return result

    def test_reanalysis_preserves_active_loss_without_counting_it_twice(self):
        for partial in (False, True):
            with self.subTest(partial=partial):
                result = self._collect_loss(partial)
                export = result / "export/pfc-ecn.json"
                shard = result / "pfc-ecn-history/leaf1.json"
                rows = json.loads(export.read_text())["rows"]
                self.assertEqual(rows[0]["signal"], "loss")
                self.assertEqual(rows[0]["loss_minimum"], 200)
                history = shard.read_bytes()
                for _ in range(2):
                    self.assertTrue(self._run(result, {"leaf1": "OK"}))
                    self.assertEqual(json.loads(export.read_text())["rows"], rows)
                    self.assertEqual(shard.read_bytes(), history)
                    summary = json.loads((result / "summary/pfc-ecn-summary.json").read_text())
                    self.assertEqual(summary["ready_ports"], 1)
                    self.assertEqual(summary["discard_active_ports"], 1)

    def test_partial_discard_evidence_reaches_history_timeline_and_correlation(self):
        result = self._collect_loss(partial=True)
        directory = result / "pfc-ecn-history"
        shard = json.loads((directory / "leaf1.json").read_text())
        for record in shard["history"]["leaf1:swp1"][1:]:
            self.assertIsNone(record["loss_delta"])
            self.assertEqual(record["loss_minimum"], 200)
        now = time.time()
        events, _ = ai_insights._extract_congestion(directory, now - 900, now, 1200)
        self.assertEqual([event["severity"] for event in events], ["warning", "warning"])
        for event in events:
            self.assertIn("at least 200", event["summary"])
        anomaly, = ai_correlate._collect_pfc_ecn(str(result), now=now)
        self.assertIn("at least 200", anomaly["detail"])

    def _write_sample(self, result, stamp, discard, *, issue=None, pause=None):
        os.environ["PFC_ECN_PRIORITY"] = "3"
        qos = {}
        for group, field in analyzer.COUNTER_PATHS.values():
            if issue == "missing" and "discard" not in field:
                continue
            value = discard if field == "tx-uc-buffer-discards" else 1000
            if issue == "counter_reset" and field == "ecn-marked-frames":
                value = 0
            if pause and field == pause[0]:
                value = pause[1]
            qos.setdefault(group, {}).setdefault("3", {})[field] = value
        raw = result / "pfc-ecn-data/leaf1_pfc_ecn.txt"
        raw.write_text(RAW_PORT.replace("ERROR:124", "OK:0").replace(
            "PFC/ECN command timed out", json.dumps({"qos": qos})))
        os.utime(raw, (stamp, stamp))
        self.assertTrue(self._run(result, {"leaf1": "OK"}))
        row, = json.loads((result / "export/pfc-ecn.json").read_text())["rows"]
        return row

    def test_valid_discard_survives_independent_counter_issue(self):
        now = time.time()
        for issue in ("missing", "counter_reset"):
            result = self._result_tree(["leaf1"])
            self._write_sample(result, now - 300, 1000)
            row = self._write_sample(result, now - 60, 1200, issue=issue)
            self.assertEqual((row["sample_status"], row["signal"], row["loss_delta"]),
                             (issue, "loss", 200))
            summary = json.loads((result / "summary/pfc-ecn-summary.json").read_text())
            self.assertEqual(summary["discard_active_ports"], 1)
            self.assertEqual(summary["interval_status"], "partial")
            report = (result / "pfc-ecn-analysis.html").read_text()
            self.assertIn("Discards · " + issue.replace("_", " "), report)
            self.assertIn('data-attention="1"', report)
            events, _ = ai_insights._extract_congestion(
                result / "pfc-ecn-history", now - 900, now, 1200)
            self.assertEqual([event["severity"] for event in events], ["warning"])
            self.assertEqual(len(ai_correlate._collect_pfc_ecn(str(result), now=now)), 1)

    def test_pause_frames_tell_that_somebody_counts_on_the_class(self):
        """The collected configuration gives no lossless class. A file of the switch may, or the other switches have one and this one was
        forgotten: its discards were no finding."""
        now = time.time()
        fields = [analyzer.COUNTER_PATHS[name][1] for name in ("tx_pause_frames", "rx_pause_frames")]
        for pause, signal, active in ((None, "quiet", 0), ((fields[0], 1001), "loss", 1), ((fields[1], 1001), "loss", 1), ((fields[1], 7), "loss", 1), ((fields[1], 0), "counter_reset", 0)):
            with self.subTest(pause):
                result = self._result_tree(["leaf1"])
                (result / "configs").mkdir()
                (result / "configs/leaf1.txt").write_text("nv set system hostname leaf1\n")
                with mock.patch.dict(os.environ, {"NFA_FABRIC_CHECK_CONFIGS_DIR": str(result / "configs")}):
                    self._write_sample(result, now - 300, 1000)
                    row = self._write_sample(result, now - 60, 1200, pause=pause)
                    summary = json.loads((result / "summary/pfc-ecn-summary.json").read_text())
                    self.assertEqual((row["signal"], row["loss_delta"], summary["discard_active_ports"]), (signal, 200, active))
                    # The same file once more, as after "Run Analysis"
                    self.assertEqual(self._write_sample(result, now - 60, 1200, pause=pause), row)

    def test_future_capture_and_legacy_future_baseline_cannot_block_loss(self):
        result = self._result_tree(["leaf1"])
        start = time.time() - 660
        self._write_sample(result, start, 1000)
        gap = self._write_sample(result, start + 86400, 1000)
        self.assertEqual(gap["sample_status"], "collection_error")
        self.assertEqual(self._write_sample(result, start + 180, 1200)["loss_delta"], 200)
        path = result / "pfc_ecn_baseline.json"
        state = json.loads(path.read_text())
        port = state["ports"]["leaf1:swp1"]
        state["source_mtimes"]["leaf1"] = start + 86400
        state["ports"]["leaf1:swp1"] = analyzer._advance_baseline(
            port, "leaf1", "swp1", {"tx_uc_buffer_discards": 9999}, start + 86400)
        analyzer._atomic_json(path, state)
        self.assertEqual(self._write_sample(result, start + 360, 1400)["loss_delta"], 200)

    def test_corrected_capture_replaces_quiet_point_and_older_file_is_ignored(self):
        result = self._result_tree(["leaf1"])
        start = time.time() - 660
        self._write_sample(result, start, 1000)
        self._write_sample(result, start + 360, 1000)
        self._write_sample(result, start + 360, 1200)
        shard = result / "pfc-ecn-history/leaf1.json"
        corrected = shard.read_bytes()
        history = json.loads(corrected)["history"]["leaf1:swp1"]
        self.assertEqual([r["loss_delta"] for r in history], [None, 200])
        self._write_sample(result, start + 360, 1200)
        self.assertEqual(shard.read_bytes(), corrected)
        gap = self._write_sample(result, start + 180, 1000)
        self.assertEqual(gap["sample_status"], "collection_error")
        self.assertEqual(shard.read_bytes(), corrected)
        latest = self._write_sample(result, start + 540, 1200)
        self.assertEqual(latest["loss_delta"], 0)
        history = json.loads(shard.read_text())["history"]["leaf1:swp1"]
        self.assertEqual([r["loss_delta"] for r in history], [None, 200, 0])

    def test_legacy_monolith_migrates_into_shards(self):
        result_dir = self._result_tree(["leaf1"])
        legacy_record = {
            "timestamp": time.time() - 60,
            "sample_status": "analyzed",
            "signal": "none",
            "deltas": {},
        }
        (result_dir / "pfc-ecn-analysis.html").write_text(
            '<th title="Cumulative TC3 ECN-marked frames">ECN Total</th>')
        (result_dir / "pfc_ecn_history.json").write_text(
            json.dumps({
                "version": 1,
                "history": {
                    "leaf1:swp1": [legacy_record],
                    # leaf2 was collected in the past but is absent from this
                    # run; its shard must still be created by the migration.
                    "leaf2:swp7": [dict(legacy_record)],
                    # A host no longer in the inventory must be dropped.
                    "ghost:swp9": [dict(legacy_record)],
                },
            }),
            encoding="utf-8",
        )
        self.assertTrue(self._run(result_dir, {"leaf1": "OK", "leaf2": "OK"}))

        shard_dir = result_dir / "pfc-ecn-history"
        self.assertFalse((result_dir / "pfc_ecn_history.json").exists())
        leaf1 = json.loads((shard_dir / "leaf1.json").read_text(encoding="utf-8"))
        self.assertEqual(len(leaf1["history"]["leaf1:swp1"]), 2)
        leaf2 = json.loads((shard_dir / "leaf2.json").read_text(encoding="utf-8"))
        self.assertEqual(len(leaf2["history"]["leaf2:swp7"]), 1)
        self.assertFalse((shard_dir / "ghost.json").exists())

    def test_retired_host_shard_is_removed(self):
        result_dir = self._result_tree(["leaf1"])
        shard_dir = result_dir / "pfc-ecn-history"
        shard_dir.mkdir()
        (shard_dir / "retired.json").write_text(
            json.dumps({"version": 1, "host": "retired", "history": {}}),
            encoding="utf-8",
        )
        self.assertTrue(self._run(result_dir, {"leaf1": "OK"}))
        self.assertFalse((shard_dir / "retired.json").exists())
        self.assertTrue((shard_dir / "leaf1.json").exists())

    def test_old_samples_age_out_of_shards(self):
        result_dir = self._result_tree(["leaf1"])
        shard_dir = result_dir / "pfc-ecn-history"
        shard_dir.mkdir()
        (shard_dir / "leaf1.json").write_text(
            json.dumps({
                "version": 1,
                "priority": "3",
                "host": "leaf1",
                "history": {
                    "leaf1:swp1": [
                        {"timestamp": time.time() - 2 * analyzer.HISTORY_SECONDS},
                        {"timestamp": time.time() - 60},
                    ],
                },
            }),
            encoding="utf-8",
        )
        self.assertTrue(self._run(result_dir, {"leaf1": "OK"}))
        state = json.loads(
            (shard_dir / "leaf1.json").read_text(encoding="utf-8")
        )
        stamps = [
            entry["timestamp"] for entry in state["history"]["leaf1:swp1"]
        ]
        self.assertEqual(len(stamps), 2)
        self.assertTrue(
            all(stamp >= time.time() - analyzer.HISTORY_SECONDS - 1 for stamp in stamps)
        )

    def test_baseline_pruning_is_host_local_and_keeps_failed_port_reads(self):
        result_dir = self._result_tree(["leaf1", "leaf10"])
        original = {
            key: {"timestamp": 1000, "counters": {"rx_pause": 12}}
            for key in (
                "leaf1:swp1", "leaf1:swp2", "leaf10:swp1", "leaf10:swp2",
                "missing:swp1", "inventory_error:swp1", "retired:swp1",
            )
        }
        (result_dir / "pfc_ecn_baseline.json").write_text(json.dumps({"priority": "3", "ports": original}))
        (result_dir / "pfc-ecn-data" / "inventory_error_pfc_ecn.txt").write_text(
            "__NFA_PFC_ECN_INVENTORY_STATUS__:ERROR:0\n")
        self.assertTrue(self._run(result_dir, {
            "leaf1": "OK", "leaf10": "OK", "missing": "OK", "inventory_error": "OK",
        }))
        baselines = json.loads((result_dir / "pfc_ecn_baseline.json").read_text())["ports"]
        self.assertEqual(baselines, {
            key: original[key]
            for key in ("leaf1:swp1", "leaf10:swp1", "missing:swp1", "inventory_error:swp1")
        })


if __name__ == "__main__":
    unittest.main()
