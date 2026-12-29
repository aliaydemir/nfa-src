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

    def test_gap_cannot_make_the_same_file_a_new_idle_capture(self):
        history = self.shard()["history"]
        data = self.results / "ber-data"
        assets = self.root / "assets.ini"
        self.checker()._alert_marker_file(HOST, "ber_health", "timestamp").write_text(
            str(time.time() - 31 * 60))
        for status in ("UNREACHABLE", "OK"):
            assets.write_text(time.strftime("Created on %Y-%m-%d %H-%M-%S\n") +
                              "DEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME STATUS LAST-SEEN\n"
                              f"{HOST} 192.0.2.4 aa S1 M1 R1 2d {status} now\n")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(process_ber_data.process_ber_data_files(str(data)))
            checker = self.immediate(min_interval=30)
            self.assertFalse(checker.delivered)
            self.assertEqual(checker.get_alert_state(HOST, "ber_health"), "CRITICAL")
            self.assertFalse(self.shard()["current"])
            self.assertEqual(self.shard()["history"], history)
        self.collect_ber({"swp1": (2 * BUSY, 2 * BUSY, 200000, 0)})
        self.assertEqual(self.immediate(min_interval=30).delivered[0][0], "RECOVERED")
        self.assertFalse(self.immediate().delivered)

    def test_rx_errors_without_packets_cannot_be_cleared_by_clean_tx(self):
        self.collect_ber({"swp1": (BUSY, 2 * BUSY, 400000, 0)})
        row = self.shard()["current"][f"{HOST}:swp1"]
        self.assertEqual(row["delta_rx_errors"], 200000)
        self.assertIsNone(row["ber_value"])
        self.assertEqual(row["effective_grade"], "critical")  # that of the sample before
        self.assertFalse(self.immediate().delivered)
        self.assertEqual(self.checker().get_alert_state(HOST, "ber_health"), "CRITICAL")
        self.collect_ber({"swp1": (2 * BUSY, 3 * BUSY, 400000, 0)})
        self.assertEqual(self.immediate().delivered[0][0], "RECOVERED")

    def test_malformed_faulty_port_leaves_visible_partial_coverage(self):
        from test_audit_beralert_alerts import proc_net_dev

        self.collect_ber({"swp1": (2 * BUSY, 2 * BUSY, 400000, 0),
                          "swp2": (BUSY, BUSY, 0, 0)})
        data = self.results / "ber-data"
        raw = proc_net_dev({"swp2": (2 * BUSY, 2 * BUSY, 0, 0)})
        (data / f"{HOST}_interface_errors.txt").write_text(
            raw + " swp1: 10000 10 invalid 0 0 0 0 0 10000 10 0 0 0 0 0 0\n")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(process_ber_data.process_ber_data_files(str(data)))
        report = json.loads((self.results / "summary/ber-summary.json").read_text())
        self.assertEqual(report["collection_status"], "partial")
        self.assertEqual(report["unreadable_ports"], 1)
        self.assertEqual(report["excellent"], 1)
        self.assertEqual(self.summary(real=("ber",))[0][0], "WARNING")
        self.assertEqual(self.immediate().get_alert_state(HOST, "ber_health"), "CRITICAL")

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

    def test_changed_temperature_at_same_file_time_updates_summary_and_alarm(self):
        from test_optical_history_shards import LEAF1_FILE

        self.collect(LEAF1_FILE)
        raw = self.worker.data_dir / f"{HOST}_optical.txt"
        stamp = raw.stat().st_mtime_ns
        raw.write_text(LEAF1_FILE.replace("31.50", "90.50"))
        os.utime(raw, ns=(stamp, stamp))
        for attempt in range(2):
            self.assertTrue(self.worker._run({HOST: "OK"}, {}))
            alert = self.immediate()
            self.assertEqual([d[0] for d in alert.delivered], [] if attempt else ["CRITICAL"])
            report = json.loads((self.results / "summary/optical-summary.json").read_text())
            shard = json.loads((self.results / "optical-history" / f"{HOST}.json").read_text())
            self.assertEqual(report["critical"], 1)
            self.assertEqual(shard["current"][f"{HOST}:swp1"]["temperature_c"], 90.5)
            self.assertEqual(len(shard["history"][f"{HOST}:swp1"]), 2)

    def test_a_module_at_a_limit_is_told_once(self):
        from test_optical_history_shards import LEAF1_FILE

        def scans(old, new, *values):
            seen = []
            for value in values:
                told = [title for _severity, title, _text in self.collect(LEAF1_FILE.replace(old, new % value)).delivered]
                seen.append((value, self.shard_health(), *told))
            return seen
        # Received power, warning below -11 dBm: over when it is half a decibel better
        self.assertEqual(scans("0.6982 mW / -1.56 dBm", "0.0800 mW / %s dBm", "-10.80", "-11.10", "-10.90", "-11.20", "-10.60", "-10.40", "-10.90"), [
            ("-10.80", "good"), ("-11.10", "warning", "Optical Warning"), ("-10.90", "warning"), ("-11.20", "warning"),
            ("-10.60", "warning"), ("-10.40", "good", "Optical Recovered"), ("-10.90", "good")])
        # Temperature, critical above 70 degrees and a warning above 60: three degrees
        self.assertEqual(scans("31.50", "%s", "70.50", "68.00", "66.50", "58.00", "56.50"), [
            ("70.50", "critical", "Optical Critical"), ("68.00", "critical"), ("66.50", "warning", "Optical Warning"),
            ("58.00", "warning"), ("56.50", "good", "Optical Recovered")])
        # Voltage, critical above 3.6 volts: three hundredths
        self.assertEqual(scans("3.2800", "%s", "3.6100", "3.5900", "3.6050", "3.5800", "3.5600"), [
            ("3.6100", "critical", "Optical Critical"), ("3.5900", "critical"), ("3.6050", "critical"), ("3.5800", "critical"),
            ("3.5600", "good", "Optical Recovered")])

    def shard_health(self, key="health_status"):
        (shard,) = (self.results / "optical-history").glob("*.json")
        (port,) = json.loads(shard.read_text())["current"].values()
        return port[key]

    def test_only_the_reading_that_gave_a_grade_holds_it(self):
        from test_optical_history_shards import LEAF1_FILE

        def scan(rx=-1.56, temperature=31.5, maker="ACME", light=True):
            text = LEAF1_FILE.replace("-1.56", str(rx)).replace("31.50", str(temperature)).replace("ACME", maker)
            if not light:
                text = "".join(line for line in text.splitlines(True) if "Receiver signal" not in line)
            told = [title for _severity, title, _text in self.collect(text).delivered]
            return self.shard_health(), *told
        # The fiber is cleaned; the module stays warm, two degrees below its limit
        self.assertEqual([scan(-12.5, 58), scan(-2, 58), scan(-2, 58)],
                         [("warning", "Optical Warning"), ("good", "Optical Recovered"), ("good",)])
        # A kept grade has its cause, and a scan without the reading is no recovery
        self.assertEqual([scan(-11.2), scan(-10.9)], [("warning", "Optical Warning"), ("warning",)])
        self.assertEqual(self.shard_health("health_causes"), ["rx_power"])
        self.assertEqual([scan(light=False), scan(-11.1), scan(-2)],
                         [("unknown", "Optical Warning"), ("warning", "Optical Warning"), ("excellent", "Optical Recovered")])
        # Another module does not take the grade over
        self.assertEqual([scan(temperature=71), scan(temperature=68), scan(temperature=58, maker="OTHER")],
                         [("critical", "Optical Critical"), ("critical",), ("good", "Optical Recovered")])

    def test_a_margin_that_the_administrator_lowered_ends_the_grade_of_the_old_one(self):
        """3 dB of margin became 2.5: a module with 2.7 was near the new limit, and a warning for ever."""
        from optical_analyzer import OpticalAnalyzer
        from test_optical_history_shards import LEAF1_FILE

        def scan(margin, rx, temperature=31.5):
            text = LEAF1_FILE.replace("0.6982 mW / -1.56", "0.0800 mW / %s" % rx).replace("31.50", str(temperature))
            with patch.object(OpticalAnalyzer, "_load_network_thresholds",
                              lambda analyzer: analyzer.thresholds.update(link_margin_min_db=margin)):
                return self.shard_health() if self.collect(text) else None
        self.assertEqual([scan(3, -11.3), scan(3, -10.9), scan(2.5, -11.3), scan(2.5, -11.6), scan(2.5, -11.3)],
                         ["warning", "warning", "good", "warning", "warning"])
        # A temperature has nothing to do with it
        self.assertEqual([scan(2.5, -2, 71), scan(3, -2, 68)], ["critical", "critical"])

    def test_every_lane_holds_the_grade_it_gave(self):
        import test_audit_opt2_fixtures as optics

        def scan(*rx):
            module = optics.qsfp(connector="0x0c (MPO Parallel Optic)", types=["100G Ethernet: 100G Base-SR4"],
                                 technology="0x00 (850 nm VCSEL)", rx=[*rx, -1, -1], tx=[-0.8] * 4, bias=[6.7] * 4)
            self.collect(optics.device_file([("swp1", "up", module)]))
            return self.shard_health()
        # Lane 1 is repaired; lane 2 was near its critical limit, not below it
        self.assertEqual([scan(-16, -13.8), scan(-1, -13.8), scan(-1, -1)], ["critical", "warning", "excellent"])
        # Lane 1 is 0.1 dB inside while another lane gives the grade, and afterwards
        self.assertEqual([scan(*rx) for rx in ((-11.1, -1), (-10.9, -11.1), (-10.9, -10.4), (-10.4, -10.4))],
                         ["warning", "warning", "warning", "good"])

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

    def test_first_timeout_needs_same_port_evidence(self):
        from test_optical_history_shards import LEAF1_FILE

        sibling = LEAF1_FILE.replace("swp1", "swp2")
        self.assertEqual(self.collect(sibling + "--- Interface: swp1\n"
            "__NFA_COLLECTION_ERROR__:OPTICAL_TIMEOUT:swp1\n").delivered[0][0], "WARNING")
        self.assertFalse(self.collect(sibling).delivered)
        summary = json.loads((self.results / "summary/optical-summary.json").read_text())
        self.assertEqual((summary["collection_status"], summary["unknown"]), ("partial", 1))
        self.assertEqual(self.collect(sibling + LEAF1_FILE.partition("\n")[2]).delivered[0][0],
                         "RECOVERED")

    def test_missing_device_does_not_count_as_a_missing_module_inventory(self):
        from test_optical_history_shards import LEAF1_FILE

        sibling = LEAF1_FILE.replace("swp1", "swp2")
        self.collect(LEAF1_FILE + sibling.partition("\n")[2])
        (self.worker.data_dir / f"{HOST}_optical.txt").unlink()
        self.assertFalse(self.collect(None).delivered)
        self.assertFalse(self.collect(sibling).delivered)
        checker = self.collect(sibling + "--- Interface: swp1\nInterface state: down\n"
                               "No transceiver data available\n")
        self.assertEqual(checker.get_alert_state(HOST, "optical_health"), "UNPLUGGED")
        self.assertEqual(checker.delivered[0][0], "WARNING")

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

    def test_reused_timestamp_cannot_hide_a_changed_session(self):
        from test_bgp_flap_detection import DOWN_SUMMARY, summary_json

        self.capture("swp1", dropped=0)
        stamp = self.raw.stat().st_mtime_ns
        self.raw.write_text(
            DOWN_SUMMARY.replace("never", "00:50:00") +
            "Total number of neighbors 1\n===BGP_JSON_START===\n" +
            summary_json(state="Active", dropped=20) + "\n===BGP_JSON_END===\n")
        os.utime(self.raw, ns=(stamp, stamp))
        checker = self.run_analysis()
        self.assertEqual([d[0] for d in checker.delivered], ["CRITICAL"])
        self.assertEqual(self.stats["critical_neighbors"], 1)
        self.assertFalse(self.stats["flaps_compared"])
        self.assertFalse(self.run_analysis().delivered)
        self.assertTrue(self.stats["replayed"])
        self.assertFalse(self.capture("swp1", captured=stamp / 1e9 - 0.1).delivered)
        self.assertEqual(self.stats["collection_error"], "collection_out_of_order")
        self.assertEqual(self.stats["last_known_stats"]["critical_neighbors"], 1)
        self.assertEqual(self.capture("swp1", captured=stamp / 1e9 + 1).delivered[0][0],
                         "RECOVERED")

    def test_a_missing_established_peer_cannot_clear_its_queue_warning(self):
        self.assertEqual(self.capture("swp1", queued=True).delivered[0][0], "WARNING")
        self.assertFalse(self.capture("swp2").delivered)
        self.assertEqual(self.stats["unresolved_neighbors"][0]["neighbor_issues"], ["high_queue"])
        self.assertFalse(self.capture("swp1", queued=True).delivered)
        self.assertEqual(self.capture("swp1").delivered[0][0], "RECOVERED")

    def test_text_and_json_disagreement_after_a_healthy_poll_is_unresolved(self):
        from test_bgp_flap_detection import DOWN_SUMMARY, ESTABLISHED_SUMMARY, summary_json

        for text, state in ((ESTABLISHED_SUMMARY, "Active"), (DOWN_SUMMARY, "Established")):
            self.capture("swp1")
            self.raw.write_text(text + "Total number of neighbors 1\n===BGP_JSON_START===\n"
                                + summary_json(state=state) + "\n===BGP_JSON_END===\n")
            self.assertFalse(self.run_analysis().delivered)
            report = json.loads((self.results / "summary/bgp-summary.json").read_text())
            self.assertEqual(report["collection_status"], "partial")
            self.assertEqual(report["unresolved_neighbors"], 1)
            self.assertIsNone(report["health_percent"])
            self.assertFalse(self.capture("swp1").delivered)
            self.assertFalse(self.stats["unresolved_neighbors"])

    def test_new_peer_in_one_summary_cannot_clear_an_existing_alarm(self):
        from test_bgp_flap_detection import ESTABLISHED_SUMMARY, summary_json

        self.capture("swp1", down=True)
        for peer, family in (("swp2", "ipv4Unicast"), ("swp1", "ipv6Unicast")):
            data = json.loads(summary_json())
            extra = json.loads(summary_json(peer=peer, state="Active"))["default"]["ipv4Unicast"]
            if family in data["default"]:
                data["default"][family]["peers"].update(extra["peers"])
                data["default"][family]["totalPeers"] = 2
            else:
                data["default"][family] = extra
            self.raw.write_text(ESTABLISHED_SUMMARY + "Total number of neighbors 1\n"
                                "===BGP_JSON_START===\n" + json.dumps(data) + "\n===BGP_JSON_END===\n")
            self.assertFalse(self.run_analysis().delivered)
            unresolved, = self.stats["unresolved_neighbors"]
            self.assertEqual(unresolved["neighbor_name"], peer)
            self.assertEqual(unresolved["address_family"], family.lower())
            report = json.loads((self.results / "summary/bgp-summary.json").read_text())
            self.assertEqual(report["collection_status"], "partial")
            self.assertIsNone(report["health_percent"])
        self.assertEqual(self.capture("swp1").delivered[0][0], "RECOVERED")

    def test_bgp_timeline_does_not_treat_a_conflict_as_a_recovery_and_outage(self):
        from test_bgp_flap_detection import DOWN_SUMMARY, ESTABLISHED_SUMMARY, summary_json
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "html"), *sys.path]):
            import ai_insights

        def events():
            # These scans are all of one second, "before the first sample" is none of them
            now = time.time()
            with patch.object(ai_insights, "_add_earlier_events", return_value=False):
                return ai_insights._extract_bgp(
                    self.results / "bgp_history.json", now - 1800, now, 1800)[0]

        down = DOWN_SUMMARY.replace("never", "00:50:00")
        for text in (down, ESTABLISHED_SUMMARY, down):
            self.raw.write_text(text + "Total number of neighbors 1\n===BGP_JSON_START===\n"
                                + summary_json(state="Active") + "\n===BGP_JSON_END===\n")
            self.run_analysis()
            self.assertEqual(events(), [])
        self.assertEqual(self.capture("swp1").delivered[0][0], "RECOVERED")
        recovery, = events()
        self.assertIn("down 1→0", recovery["summary"])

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
