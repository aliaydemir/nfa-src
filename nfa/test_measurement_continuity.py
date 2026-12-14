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
            analyzer._parse_arp_dup(host, [
                "VNI 100008 #ARP (IPv4 and IPv6, local and remote) 1",
                f"10.2.240.88 local active 00:11:22:33:44:55 {seq}/{seq-1}",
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
        self.assertEqual(poll(1420, ""), [])
        # A long throttle delays delivery until the next sample. The
        # second drop must still be visible then, even with new_events=0.
        self.assertEqual(poll(1460, "blue", interval=1455), [])
        self.assertEqual(poll(1470, "blue", interval=1455)[0][0], "CRITICAL")
        self.assertEqual(poll(1480, "blue"), [])
