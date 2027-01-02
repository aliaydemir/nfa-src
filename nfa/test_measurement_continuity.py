"""Measurement gaps and transient storage errors must not certify a recovery."""

import builtins
import contextlib
import errno
import io
import json
import os
from pathlib import Path
import sys
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from duplicate_analyzer import DuplicateAnalyzer, IP_EVIDENCE_TTL_SEC
from process_optical_data import process_optical_data_files
from test_audit_beralert_alerts import AlertSiteTestCase, BUSY, HOST
from test_audit_beralert_ber import l1_show
from test_optical_history_shards import DOM_SAMPLE


@contextlib.contextmanager
def read_error(path, persistent=False):
    real_open = builtins.open
    failures = []

    def interrupted(filename, mode="r", *args, **kwargs):
        if (str(filename) == str(path) and "r" in mode
                and (persistent or not failures)):
            failures.append(filename)
            raise OSError(errno.EIO, "simulated read error")
        return real_open(filename, mode, *args, **kwargs)

    with mock.patch("builtins.open", interrupted):
        yield
    assert failures


class MeasurementTests(AlertSiteTestCase):
    def setUp(self):
        super().setUp()
        for domain in ("ber", "optical"):
            (self.results / (domain + "-history")).mkdir()
            (self.results / (domain + "-data")).mkdir()

    def ber(self, cycle, symbols):
        phy = self.results / "ber-data" / f"{HOST}_l1_show.txt"
        if symbols is None:
            phy.unlink(missing_ok=True)
        else:
            phy.write_text(l1_show({"swp1": (1, -9, symbols)}))
        self.collect_ber({"swp1": (BUSY * cycle, BUSY * cycle, 0, 0)})
        return self.immediate()

    def test_missing_symbol_delta_cannot_clear_an_incident(self):
        shard = self.results / "ber-history" / f"{HOST}.json"
        self.ber(1, 120)
        with read_error(shard):
            fault = self.ber(2, 4010)
        self.assertEqual(fault.delivered[0][1], "BER Critical")
        for cycle, symbols in [(3, None), (4, None), (5, 23)]:
            gap = self.ber(cycle, symbols)
            self.assertEqual(gap.delivered, [])
            self.assertEqual(gap.get_alert_state(HOST, "ber_health"), "CRITICAL")
        self.assertEqual(self.ber(6, 23).delivered[0][1], "BER Recovered")

    def test_pre_pending_phy_shard_does_not_close_incident_on_missing_l1(self):
        self.ber(1, 120)
        self.ber(2, 4010)
        shard = self.results / "ber-history" / f"{HOST}.json"
        doc = json.loads(shard.read_text())
        for record in (doc["history"][HOST + ":swp1"][-1], doc["current"][HOST + ":swp1"]):
            del record["pending_phy"]
        shard.write_text(json.dumps(doc))
        self.assertEqual(self.ber(3, None).get_alert_state(HOST, "ber_health"), "CRITICAL")
        self.assertEqual(self.ber(4, 4010).delivered[0][1], "BER Recovered")

    def test_l1_read_retries_without_advancing_failed_baselines(self):
        phy = self.results / "ber-data" / f"{HOST}_l1_show.txt"
        self.ber(1, 120)
        baseline = self.results / "ber_baseline.json"
        before = baseline.read_bytes()
        with read_error(phy, persistent=True), self.assertRaises(OSError):
            self.ber(2, 4010)
        self.assertEqual(baseline.read_bytes(), before)
        with read_error(phy):
            self.assertEqual(self.ber(3, 4010).delivered[0][1], "BER Critical")

    def optics(self, cycle, diagnostics):
        path = self.results / "optical-data" / f"{HOST}_optical.txt"
        path.write_text(
            "=== OPTICAL DIAGNOSTICS ===\n--- Interface: swp1\nInterface state: up\n"
            + diagnostics + "\n--- Interface: swp2\nInterface state: up\n" + DOM_SAMPLE)
        # Idempotence is based on the source mtime, even on coarse filesystems.
        os.utime(path, (time.time() - 10 + cycle,) * 2)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(process_optical_data_files(str(path.parent)))
        return self.immediate()

    def test_unmeasured_temperature_waits_for_a_reading(self):
        raw = self.results / "optical-data" / f"{HOST}_optical.txt"
        shard = self.results / "optical-history" / f"{HOST}.json"
        self.optics(1, DOM_SAMPLE)
        with read_error(raw):
            fault = self.optics(2, DOM_SAMPLE.replace("31.50", "90.50"))
        self.assertEqual(fault.delivered[0][1], "Optical Critical")
        for cycle, text in enumerate(("diagnostics-status          : N/A",
                                      DOM_SAMPLE.replace("31.50", "N/A"),
                                      DOM_SAMPLE.replace("31.50", "N/A")), 3):
            with read_error(shard):
                alert = self.optics(cycle, text)
            self.assertEqual(alert._optical_port_health[HOST]["swp1"], "unknown")
            self.assertFalse(any(s == "RECOVERED" for s, *_ in alert.delivered))
        self.assertEqual(self.optics(6, DOM_SAMPLE).delivered[0][1], "Optical Recovered")

    def test_missing_faulty_lane_cannot_be_cleared_by_another_lane(self):
        extra = "".join(line.replace("Channel 1", "Channel 2") + "\n"
                        for line in DOM_SAMPLE.splitlines() if "Channel 1" in line)
        fault = extra.replace("0.6982 mW / -1.56", "0.0010 mW / -30.00")
        self.optics(1, DOM_SAMPLE + fault)
        for i, reading in enumerate(("", extra.replace("0.6982 mW / -1.56 dBm", "N/A")), 2):
            alert = self.optics(i, DOM_SAMPLE + reading)
            self.assertEqual(alert._optical_port_health[HOST]["swp1"], "unknown")
        self.assertEqual(self.optics(4, DOM_SAMPLE + extra).delivered[0][1], "Optical Recovered")

    def test_rx_alarm_does_not_forget_temperature_warning(self):
        hot = DOM_SAMPLE.replace("31.50", "65.50")
        self.optics(1, hot)
        self.optics(2, hot.replace("0.6982 mW / -1.56", "0.0010 mW / -30.00"))
        gap = self.optics(3, DOM_SAMPLE.replace("31.50", "N/A"))
        self.assertEqual(gap._optical_port_health[HOST]["swp1"], "unknown")
        self.assertEqual(self.optics(4, DOM_SAMPLE).delivered[0][1], "Optical Recovered")

    def test_persistent_read_errors_leave_previous_shards_intact(self):
        self.ber(1, 120)
        self.optics(1, DOM_SAMPLE)
        for domain in ("ber", "optical"):
            shard = self.results / f"{domain}-history" / f"{HOST}.json"
            before = shard.read_bytes()
            with read_error(shard, persistent=True), self.assertRaises(OSError):
                if domain == "ber":
                    self.ber(2, 4010)
                else:
                    self.optics(2, DOM_SAMPLE)
            self.assertEqual(shard.read_bytes(), before)
        raw = self.results / "optical-data" / f"{HOST}_optical.txt"
        with read_error(raw, persistent=True), self.assertRaises(OSError):
            self.optics(3, DOM_SAMPLE)
        self.assertEqual(shard.read_bytes(), before)


class DuplicateContinuityTests(AlertSiteTestCase):
    def poll(self, host, seq, missing=()):
        analyzer = DuplicateAnalyzer(str(self.results))
        expected = {"tor-a", "tor-b"}
        analyzer.coverage.update(expected=expected, current=expected.difference(missing))
        if host is not None:
            counter = f" {seq}/{seq-1}" if seq is not None else ""
            analyzer._parse_arp_dup(host, [
                "VNI 100008 #ARP (IPv4 and IPv6, local and remote) 1",
                f"10.2.240.88 local active 00:11:22:33:44:55{counter}",
            ])
        analyzer._finalize()
        return analyzer.ip_dups.get(("100008", "10.2.240.88"))

    def test_same_observer_survives_partial_poll_and_read_error(self):
        path = self.results / "dup-data" / "dup_seq_state.json"
        self.poll("tor-a", 5)
        self.poll(None, None, missing=["tor-a"])
        with read_error(path):
            returned = self.poll("tor-a", 6)
        self.assertEqual((returned["delta"], returned["severity"]), (1, "CRITICAL"))
        self.assertEqual(self.poll("tor-a", 6)["delta"], 0)
        before = path.read_bytes()
        with read_error(path, persistent=True), self.assertRaises(OSError):
            self.poll("tor-a", 7)
        self.assertEqual(path.read_bytes(), before)

    def test_present_dad_row_without_counter_keeps_original_baseline_and_age(self):
        path = self.results / "dup-data" / "dup_seq_state.json"
        self.poll("tor-a", 20)
        key = "ip:100008|10.2.240.88"
        before = json.loads(path.read_text())[key]
        self.assertIsNone(self.poll("tor-a", None)["delta"])
        self.assertEqual(json.loads(path.read_text())[key], before)
        self.assertEqual(self.poll("tor-a", 21)["delta"], 1)
        self.poll(None, None)
        self.assertIsNone(self.poll("tor-a", 22)["delta"])

    def test_mobility_counter_is_never_an_authoritative_dad_baseline(self):
        self.poll("tor-a", 20)
        analyzer = DuplicateAnalyzer(str(self.results))
        analyzer.coverage.update(expected={"tor-a", "tor-b"}, current={"tor-a", "tor-b"})
        analyzer._parse_ip_mobility("tor-b", [
            "VNI 100008 #ARP (IPv4 and IPv6, local and remote) 1",
            "10.2.240.88 local active 00:11:22:33:44:55 10/9",
        ])
        analyzer._finalize()
        key = "100008|10.2.240.88"
        self.assertIn("ip-mobility:" + key, analyzer.new_state)
        self.assertNotIn("ip:" + key, analyzer.new_state)
        self.assertIsNone(self.poll("tor-a", 20)["delta"])
        # A versioned old file with an ambiguous IP row must also start fresh.
        analyzer.new_state["ip:" + key] = analyzer.new_state.pop("ip-mobility:" + key)
        analyzer._save_state()
        self.assertIsNone(self.poll("tor-a", 20)["delta"])

    def test_no_delta_for_different_expired_or_retired_observer(self):
        path = self.results / "dup-data" / "dup_seq_state.json"
        self.poll("tor-a", 5)
        self.assertIsNone(self.poll("tor-b", 100, missing=["tor-a"])["delta"])
        doc = json.loads(path.read_text())
        previous = doc["ip:100008|10.2.240.88"]["observers"]
        previous["tor-a"]["observed_at"] -= IP_EVIDENCE_TTL_SEC + 1
        path.write_text(json.dumps(doc))
        self.assertIsNone(self.poll("tor-a", 6)["delta"])
        self.poll(None, None)
        self.assertIsNone(self.poll("tor-a", 7)["delta"])

    def test_write_error_aborts_before_republishing_same_move(self):
        self.poll("tor-a", 5)
        path = self.results / "dup-data" / "dup_seq_state.json"
        before = path.read_bytes()
        with mock.patch("duplicate_analyzer._atomic_write", side_effect=OSError(errno.EIO, "write")):
            with self.assertRaises(OSError):
                self.poll("tor-a", 6)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.poll("tor-a", 6)["delta"], 1)
        self.assertEqual(self.poll("tor-a", 6)["delta"], 0)

    def test_carried_port_keeps_last_real_time(self):
        path = self.results / "dup-data" / "dup_ip_state.json"
        path.parent.mkdir()
        now = time.time()
        path.write_text(json.dumps({"100008|10.2.240.88": {
            "ports": {"tor-b": "swp1"}, "ts": now}}))
        with mock.patch("time.time", return_value=now + 3600):
            self.assertIn("tor-b:swp1", self.poll("tor-a", 5)["ports"])
        with mock.patch("time.time", return_value=now + IP_EVIDENCE_TTL_SEC + 1):
            self.assertNotIn("tor-b:swp1", self.poll("tor-a", 5)["ports"])


class EventIdentityTests(AlertSiteTestCase):
    def test_active_duplicate_identity_includes_vni_and_address_not_order(self):
        def poll(pairs):
            analyzer = DuplicateAnalyzer(str(self.results))
            analyzer.coverage.update(expected={HOST}, current={HOST}, partial=False)
            for vni, ip in pairs:
                row = analyzer._blank_ip(vni, vni, ip)
                row["flagged"] = True
                row["severity"] = "CRITICAL"
                row["authoritative_hosts"].add(HOST)
                analyzer.ip_dups[(vni, ip)] = row
            analyzer.export_html(str(self.results / "duplicate-analysis.html"))
            alerts = self.checker()
            self.assertTrue(alerts.check_duplicate_alerts())
            return alerts.delivered

        one = ("8001", "10.0.20.5")
        two = ("8001", "10.0.20.6")
        (told,) = poll([one, two])
        self.assertEqual(told[0], "CRITICAL")
        self.assertIn("conflicts: 2 (10.0.20.5 in VNI 8001, 10.0.20.6 in VNI 8001);", str(told))
        self.assertEqual(poll([two, one]), [])
        self.assertEqual(poll([two, ("8001", "10.0.20.7")])[0][0], "CRITICAL")
        self.assertEqual(poll([two, ("8002", "10.0.20.7")])[0][0], "CRITICAL")

    def test_new_config_change_retries_when_number_of_devices_stays_constant(self):
        from test_new_analysis_pages import ConfigDriftAnalyzerTests
        test = ConfigDriftAnalyzerTests()
        folder = self.root / "configs"
        folder.mkdir()
        start = int(time.time())

        def poll(minute, host, mtu):
            epoch = start + minute * 60
            with mock.patch("time.time", return_value=epoch):
                (folder / f"{host}.txt").write_text(f"nv set interface swp1 link mtu {mtu}\n")
                test._run(self.root, epoch)
                alerts = self.checker(min_interval=30)
                self.assertTrue(alerts.check_config_drift_alerts())
                return alerts.delivered

        self.assertEqual(poll(0, "Leaf1", 9216), [])
        self.assertEqual(poll(1, "Leaf2", 9216), [])
        self.assertEqual(poll(10, "Leaf1", 1500)[0][0], "WARNING")
        self.assertEqual(poll(20, "Leaf1", 9000), [])
        self.assertEqual(poll(50, "Leaf1", 9000)[0][0], "WARNING")
        self.assertEqual(poll(90, "Leaf1", 9000), [])
        self.assertEqual(poll(1470, "Leaf2", 1500)[0][0], "WARNING")

    def test_lldp_change_at_same_count_and_row_reordering(self):
        path = self.root / "lldp-results" / "lldp_results.ini"
        path.parent.mkdir()

        def poll(failed, order):
            body = time.strftime("Created on %Y-%m-%d %H-%M-%S\n")
            body += ("===== leaf-a =====\n"
                     "Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n")
            for port in order:
                body += (f"swp{port} Fail gpu-{port} eth1 None None DOWN\n"
                         if port == failed
                         else f"swp{port} Pass gpu-{port} eth1 gpu-{port} eth1 UP\n")
            path.write_text(body)
            alerts = self.checker()
            self.assertTrue(alerts.check_lldp_alerts())
            return alerts.delivered

        self.assertIn("leaf-a/swp1", poll(1, [1, 2])[0][2])
        self.assertIn("leaf-a/swp2", poll(2, [1, 2])[0][2])
        self.assertEqual(poll(2, [2, 1]), [])
        self.assertEqual(poll(None, [1, 2])[0][0], "RECOVERED")

    def test_a_port_that_its_switch_has_shut_says_why(self):
        """The message sent somebody to the cable; NFA knew that link flap protection held the port down."""
        folder = self.root / "lldp-results"
        folder.mkdir()
        (folder / "lldp_results.ini").write_text(time.strftime("Created on %Y-%m-%d %H-%M-%S\n") + "===== leaf-a =====\nPort Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n"
                                                 "swp1 Fail gpu-1 eth1 None None DOWN\nswp2 Fail gpu-2 eth1 None None DOWN\n")
        sidecar = {"ports": {"leaf-a": {"swp1": {"oper": "DOWN", "shut_by": "link flap protection"}, "swp2": {"oper": "DOWN"}}}}
        for text, named in ((json.dumps(sidecar), "leaf-a/swp1 (shut by the switch: link flap protection), leaf-a/swp2"), ("[]", "leaf-a/swp1, leaf-a/swp2")):
            (folder / "lldp_neighbors.json").write_text(text)
            alerts = self.checker()
            self.assertEqual(alerts.get_lldp_stats_from_ini()["issue_ports"], named)        # of the summary
            self.assertTrue(alerts.check_lldp_alerts())
            self.assertTrue(alerts.delivered[0][2].endswith("Affected ports: " + named), alerts.delivered)
            for path in alerts.state_dir.iterdir():
                path.unlink()

    def test_two_neighbors_at_a_port_are_no_wrong_one(self):
        """The planned server and another one, behind a switch that nobody manages: "wrong neighbor" sent somebody to change the cable."""
        folder = self.root / "lldp-results"
        folder.mkdir()
        (folder / "lldp_results.ini").write_text(time.strftime("Created on %Y-%m-%d %H-%M-%S\n") + "===== leaf-a =====\nPort Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n"
                                                 "swp1 Fail gpu-1 eth1 Ambiguous local=gpu-1:eth1,gpu-9:eth1 UP\nswp2 Fail gpu-2 eth1 gpu-9 eth1 UP\nswp3 Fail gpu-3 eth1 None None DOWN\n")
        self.assertEqual(self.checker().get_lldp_stats_from_ini()["issue_grades"], {"leaf-a/swp1 (two neighbors)": 1, "leaf-a/swp2 (wrong neighbor)": 1, "leaf-a/swp3": 2})

    def test_an_lldp_port_that_comes_and_goes_is_told_once(self):
        """A cable with a bad contact was a message every half an hour, and the new one stood behind "(+2 more)"."""
        path, start = self.root / "lldp-results" / "lldp_results.ini", time.time()
        path.parent.mkdir()

        def poll(minute, *down, state="DOWN", wrong=()):
            now = start + 60 * minute
            path.write_text(time.strftime("Created on %Y-%m-%d %H-%M-%S\n", time.localtime(now)) + "===== leaf-a =====\nPort Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n"
                            + "".join(f"swp{port} Fail gpu-{port} eth1 None None {state}\n" if port in down else f"swp{port} Fail gpu-{port} eth1 gpu-9 eth1 UP\n" if port in wrong
                                      else f"swp{port} Pass gpu-{port} eth1 gpu-{port} eth1 UP\n" for port in range(1, 7)))
            os.utime(path, (now, now))
            with mock.patch("time.time", return_value=now):
                alerts = self.checker(min_interval=30)
                self.assertTrue(alerts.check_lldp_alerts())
            self.told = alerts.delivered
            return [entry[0] for entry in self.told]

        self.assertEqual([poll(minute, *down) for minute, down in (
            (10, ()), (20, (3,)), (30, ()), (40, (3,)), (50, ()), (60, (3,)), (70, (3, 4)), (80, (4,)), (110, ()), (130, ()))],
            [[], ["CRITICAL"], [], [], [], [], ["CRITICAL"], [], [], ["RECOVERED"]])
        # Wrong is not down: worse is news, and so is another port, which stands first
        self.assertEqual([poll(minute, *down, state=state) for minute, down, state in ((300, (1, 2, 3), "UP"), (340, (1, 2, 3), "UP"), (380, (1, 2, 3), "DOWN"))],
                         [["WARNING"], [], ["CRITICAL"]])
        poll(420, 1, 2, 3, 6)
        self.assertIn("Affected ports: leaf-a/swp6, leaf-a/swp1, leaf-a/swp2 (+1 more)", self.told[0][2])
        # A cable that comes back in the wrong port, beside others that stay down, was told by nobody
        self.assertEqual([poll(minute, 1, 2, 3, wrong=(6,)) for minute in (480, 520)], [["CRITICAL"], []])
        self.assertEqual(poll(600, 1, 2, wrong=(3, 6)), ["CRITICAL"])
        self.assertIn("Affected ports: leaf-a/swp3 (wrong neighbor), leaf-a/swp1, leaf-a/swp2 (+1 more)", self.told[0][2])

    def test_corrected_or_withdrawn_route_drop_does_not_repeat_a_delivery(self):
        from test_new_analysis_pages import RoutesAnalyzerTests
        test = RoutesAnalyzerTests()
        start = int(time.time()) - 600

        def poll(offset, count, fail=False):
            epoch = start + offset
            test._snapshot(self.root, "Leaf1", count, epoch=epoch)
            test._run(self.root, epoch)
            alerts = self.checker()
            if fail:
                alerts.send_slack_message = lambda *args: False
            self.assertEqual(alerts.check_routes_alerts(), not fail)
            return [entry[0] for entry in alerts.delivered]

        self.assertEqual(poll(0, 100), [])
        self.assertEqual(poll(120, 10), ["CRITICAL"])
        self.assertEqual(poll(120, 15), [])
        self.assertEqual(poll(240, 100), ["RECOVERED"])
        self.assertEqual(poll(360, 20, fail=True), ["CRITICAL"])
        self.assertEqual(poll(360, 20), ["CRITICAL"])
        self.assertEqual(poll(360, 100), ["RECOVERED"])
        self.assertEqual(poll(480, 10), ["CRITICAL"])

    def test_new_route_drop_replaces_expired_drop_and_retries(self):
        from test_new_analysis_pages import RoutesAnalyzerTests
        test = RoutesAnalyzerTests()
        start = int(time.time())

        def poll(minute, vrf, interval=0):
            epoch = start + minute * 60
            with mock.patch("time.time", return_value=epoch):
                test._snapshot(self.root, "Leaf1", 100, ("default", "blue"), epoch=epoch)
                path = self.results / "fabric-tables" / "Leaf1.json"
                if vrf:
                    doc = json.loads(path.read_text())
                    doc["routes"][vrf] = doc["routes"][vrf][:40]
                    path.write_text(json.dumps(doc))
                test._run(self.root, epoch)
                alerts = self.checker(min_interval=interval)
                self.assertTrue(alerts.check_routes_alerts())
                return alerts.delivered

        self.assertEqual(poll(0, ""), [])
        self.assertEqual(poll(10, "default")[0][0], "CRITICAL")
        self.assertEqual(poll(1420, "default"), [])
        # A long throttle delays delivery until the next sample. The
        # second drop must still be visible then, even with new_events=0.
        self.assertEqual(poll(1460, "blue", interval=1457), [])
        self.assertEqual(poll(1470, "blue", interval=1457)[0][0], "CRITICAL")
        self.assertEqual(poll(1480, "blue"), [])
