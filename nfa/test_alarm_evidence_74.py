"""Guard alarm transitions when a collection is incomplete or processed twice."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_audit_beralert_alerts import AlertSiteTestCase, HOST, BUSY, process_ber_data


class BerEvidenceTests(AlertSiteTestCase):
    def setUp(self):
        super().setUp()
        (self.results / "optical-history").mkdir()
        self.collect_ber({"swp1": (0, 0, 0, 0)})
        self.collect_ber({"swp1": (BUSY, BUSY, 200000, 0)})
        self.assertEqual(self.immediate().get_alert_state(HOST, "ber_health"), "CRITICAL")

    def shard(self):
        return json.loads((self.results / "ber-history" / f"{HOST}.json").read_text())

    def test_replaying_the_critical_file_cannot_establish_idle(self):
        state = self.shard()
        baseline = (self.results / "ber_baseline.json").read_bytes()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(process_ber_data.process_ber_data_files(str(self.results / "ber-data")))
        self.assertEqual(self.shard()["current"], state["current"])
        self.assertEqual(self.shard()["history"], state["history"])
        self.assertEqual((self.results / "ber_baseline.json").read_bytes(), baseline)
        self.assertFalse(self.immediate().delivered)
        self.assertEqual(self.checker().get_alert_state(HOST, "ber_health"), "CRITICAL")
        self.collect_ber({"swp1": (BUSY, BUSY, 200000, 0)})
        self.assertEqual(self.immediate().delivered[0][0], "RECOVERED")

    def test_rx_errors_without_packets_cannot_be_cleared_by_clean_tx(self):
        self.collect_ber({"swp1": (BUSY, 2 * BUSY, 400000, 0)})
        row = self.shard()["current"][f"{HOST}:swp1"]
        self.assertEqual(row["delta_rx_errors"], 200000)
        self.assertIsNone(row["ber_value"])
        self.assertEqual(row["effective_grade"], "unknown")
        self.assertFalse(self.immediate().delivered)
        self.assertEqual(self.checker().get_alert_state(HOST, "ber_health"), "CRITICAL")
        self.collect_ber({"swp1": (2 * BUSY, 3 * BUSY, 400000, 0)})
        self.assertEqual(self.immediate().delivered[0][0], "RECOVERED")

    def test_tx_errors_without_packets_cannot_be_cleared_by_clean_rx(self):
        self.collect_ber({"swp1": (2 * BUSY, BUSY, 200000, 200000)})
        self.assertIsNone(self.shard()["current"][f"{HOST}:swp1"]["ber_value"])
        self.assertFalse(self.immediate().delivered)


class OpticalEvidenceTests(AlertSiteTestCase):
    def setUp(self):
        super().setUp()
        (self.results / "ber-history").mkdir()
        from test_optical_history_shards import OpticalShardAnalyzerRunTests
        self.worker = OpticalShardAnalyzerRunTests()
        self.worker.result_dir = self.results
        self.worker.data_dir = self.results / "optical-data"
        self.worker.data_dir.mkdir(exist_ok=True)

    def collect(self, content, *, notify=True):
        files = {HOST: content} if content is not None else {}
        self.assertTrue(self.worker._run({HOST: "OK"}, files))
        if notify:
            return self.immediate()

    def test_unplugged_port_survives_a_missing_inventory_and_replay(self):
        from test_optical_history_shards import LEAF1_FILE

        sibling = LEAF1_FILE.replace("swp1", "swp2")
        both = LEAF1_FILE + sibling.partition("\n")[2]
        empty = (LEAF1_FILE.partition("--- Interface: swp1\n")[0] +
                 "--- Interface: swp1\nInterface state: down\nNo transceiver data available\n" +
                 sibling.partition("\n")[2])
        self.collect(both)
        self.assertEqual(self.collect(empty).delivered[0][0], "WARNING")
        for content in (sibling, None):
            self.assertFalse(self.collect(content).delivered)
            report = json.loads((self.results / "summary" / "optical-summary.json").read_text())
            self.assertEqual((report["collection_status"], report["unknown"]), ("partial", 1))
        checker = self.collect(empty)
        self.assertEqual(checker.get_alert_state(HOST, "optical_health"), "UNPLUGGED")
        self.assertFalse(checker.delivered)
        self.assertEqual(self.collect(both).delivered[0][0], "RECOVERED")

    def test_a_healthy_module_missing_once_is_still_expected(self):
        from test_optical_history_shards import LEAF1_FILE

        sibling = LEAF1_FILE.replace("swp1", "swp2")
        self.collect(LEAF1_FILE + sibling.partition("\n")[2])
        self.assertFalse(self.collect(sibling).delivered)
        empty = (sibling + "--- Interface: swp1\nInterface state: down\n"
                 "No transceiver data available\n")
        self.assertEqual(self.collect(empty).delivered[0][0], "WARNING")
        self.collect(sibling, notify=False)
        checker = self.collect(sibling)
        self.assertFalse(checker.delivered)
        self.assertEqual(checker.get_alert_state(HOST, "optical_health"), "OK")

    def test_a_new_module_can_alert_even_if_no_empty_inventory_was_checked(self):
        from test_optical_history_shards import LEAF1_FILE

        hot = LEAF1_FILE.replace("31.50", "90.50")
        empty = ("=== OPTICAL DIAGNOSTICS ===\n--- Interface: swp2\n"
                 "Interface state: down\nNo transceiver data available\n")
        self.assertEqual(self.collect(hot).delivered[0][0], "CRITICAL")
        self.assertFalse(self.collect(empty).delivered)
        self.collect(empty, notify=False)
        self.collect(empty, notify=False)
        self.assertEqual(self.collect(hot.replace("swp1", "swp3")).delivered[0][0], "CRITICAL")
        self.assertFalse(self.collect(None).delivered)

    def test_new_fault_on_the_poll_confirming_retirement_starts_an_incident(self):
        from test_optical_history_shards import LEAF1_FILE

        hot = LEAF1_FILE.replace("31.50", "90.50")
        empty = ("=== OPTICAL DIAGNOSTICS ===\n--- Interface: swp2\n"
                 "Interface state: down\nNo transceiver data available\n")
        replacement = hot.replace("swp1", "swp3")
        self.assertEqual(self.collect(hot).delivered[0][0], "CRITICAL")
        self.collect(empty, notify=False)
        self.assertEqual(self.collect(replacement).delivered[0][0], "CRITICAL")
        self.assertFalse(self.collect(replacement).delivered)

    def test_retiring_one_of_two_faulty_ports_does_not_repeat_the_other(self):
        from test_optical_history_shards import LEAF1_FILE

        hot = LEAF1_FILE.replace("31.50", "90.50")
        sibling = hot.replace("swp1", "swp3")
        self.assertEqual(self.collect(hot + sibling.partition("\n")[2]).delivered[0][0],
                         "CRITICAL")
        self.assertFalse(self.collect(sibling).delivered)
        self.assertFalse(self.collect(sibling).delivered)


class FlapDeliveryTests(AlertSiteTestCase):
    def check(self, counts, *, complete=True, deliver=True):
        checker = self.checker(min_interval=30)
        checker.get_device_bgp_status = lambda *a, **k: "stale"
        checker.get_device_bgp_flap_counts = lambda *a, **k: None
        checker.get_device_bgp_update_storms = lambda *a, **k: None
        checker.check_processed_network_alerts = lambda *a, **k: True
        checker.get_device_flap_counts = lambda *a, **k: counts
        checker.get_device_flap_day_warnings = lambda *a, **k: {}
        checker._flap_unavailable_devices = set() if complete else {HOST}
        checker.send_slack_message = lambda *a: deliver
        with contextlib.redirect_stdout(io.StringIO()):
            checker.check_network_alerts(HOST)
        return checker

    def test_throttling_cannot_move_the_delivery_to_another_port(self):
        self.check({"swp1": 21, "swp2": 0})
        self.check({"swp1": 21, "swp2": 12}, complete=False)
        checker = self.check({"swp2": 12})
        self.assertFalse(checker.delivered)
        self.assertEqual(checker.get_alert_state(HOST, "link_flaps"), "OK")
        self.assertEqual(checker._flap_incident_ports(HOST), {"swp1"})
        checker._alert_marker_file(HOST, "link_flaps", "timestamp").write_text("0")
        checker = self.check({"swp2": 0})
        self.assertFalse(checker.delivered)
        self.assertEqual(checker.get_alert_state(HOST, "link_flaps"), "OK")

    def test_new_critical_port_requires_a_successful_delivery(self):
        self.check({"swp1": 21})
        checker = self.check({"swp2": 22}, deliver=False)
        self.assertEqual(checker._flap_incident_ports(HOST), {"swp1"})
        checker = self.check({"swp2": 22})
        self.assertEqual(checker.delivered[0][0], "CRITICAL")
        self.assertIn("swp2", checker.delivered[0][2])
        self.assertEqual(checker._flap_incident_ports(HOST), {"swp2"})
        self.assertFalse(self.check({"swp2": 22}).delivered)


class BgpEvidenceTests(AlertSiteTestCase):
    def setUp(self):
        super().setUp()
        self.raw = self.results / "bgp-data" / f"{HOST}_bgp.txt"
        self.raw.parent.mkdir()
        evpn = self.results / "evpn-data" / f"{HOST}_evpn.txt"
        evpn.parent.mkdir()
        evpn.write_text("=== EVPN VNI SUMMARY ===\n=== EVPN TYPE COUNTS ===\n")

    def capture(self, port, *, queued=False, down=False, uptime=3723, captured=None, **counters):
        from test_bgp_flap_detection import ESTABLISHED_SUMMARY, DOWN_SUMMARY, summary_json

        text = DOWN_SUMMARY if down else ESTABLISHED_SUMMARY
        if queued:
            text = text.replace("0    0    0", "0   11    0")
        stamp = time.strftime("%H:%M:%S", time.gmtime(uptime))
        text = text.replace("01:02:03", stamp).replace("swp1", port)
        json_summary = summary_json(state="Active" if down else "Established", peer=port,
                                    uptime=stamp, uptime_msec=uptime * 1000, **counters)
        self.raw.write_text(text + "Total number of neighbors 1\n===BGP_JSON_START===\n"
                            + json_summary + "\n===BGP_JSON_END===\n")
        if captured is not None:
            os.utime(self.raw, (captured, captured))
        return self.run_analysis()

    def run_analysis(self):
        from test_bgp_flap_detection import process_bgp_data

        with contextlib.redirect_stdout(io.StringIO()):
            process_bgp_data.process_bgp_data_files(self.raw.parent)
            checker = self.checker()
            checker.get_device_flap_counts = lambda *a, **k: None
            checker.check_processed_network_alerts = lambda *a, **k: True
            checker.check_network_alerts(HOST)
        self.history = json.loads((self.results / "bgp_history.json").read_text())
        self.stats = self.history["current_bgp_stats"][HOST]
        return checker

    def test_a_missing_established_peer_cannot_clear_its_queue_warning(self):
        self.assertEqual(self.capture("swp1", queued=True).delivered[0][0], "WARNING")
        self.assertFalse(self.capture("swp2").delivered)
        self.assertEqual(self.stats["unresolved_neighbors"][0]["neighbor_issues"], ["high_queue"])
        self.assertFalse(self.capture("swp1", queued=True).delivered)
        self.assertEqual(self.capture("swp1").delivered[0][0], "RECOVERED")

    def test_bgp_health_stays_partial_when_a_failed_neighbor_is_unmeasured(self):
        self.capture("swp1", down=True)
        checker = self.capture("swp2")
        report = json.loads((self.results / "summary" / "bgp-summary.json").read_text())
        self.assertEqual(report["coverage_current"], report["coverage_expected"])
        self.assertEqual(report["collection_status"], "partial")
        self.assertEqual(report["unresolved_neighbors"], 1)
        self.assertIsNone(report["health_percent"])
        self.assertEqual(report["measured_health_percent"], 100)
        self.assertEqual(checker.get_stats_from_html("bgp-analysis.html")["unresolved"], 1)
        self.assertEqual(self.summary(real=("bgp",))[0][0], "WARNING")

    def test_replaying_an_uptime_cannot_create_flaps(self):
        start = time.time()
        self.capture("swp1", uptime=60, captured=start)
        before = self.history
        for elapsed in (300, 600, 900):
            with patch("time.time", return_value=start + elapsed):
                self.assertFalse(self.run_analysis().delivered)
            self.assertTrue(self.stats["replayed"])
            for key in ("bgp_history", "flap_events", "flap_baselines"):
                self.assertEqual(self.history[key], before[key])

    def test_replay_cannot_shorten_a_constant_rate_interval(self):
        start = time.time()
        for elapsed in (0, 300, 600, 900):
            with patch("time.time", return_value=start + elapsed):
                if elapsed == 600:
                    checker = self.run_analysis()
                else:
                    checker = self.capture("swp1", uptime=7200 + elapsed, captured=start + elapsed,
                                           dropped=0, established=1, msg_rcvd=100 + elapsed * 40)
                self.assertFalse(checker.delivered)
        self.assertEqual(self.stats["neighbors"][0]["msg_rcvd_per_min"], 2400)
        self.assertFalse(self.history["update_storms"])
