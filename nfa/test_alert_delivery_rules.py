#!/usr/bin/env python3
"""When an alert is sent, repeated or held back.

Each case was seen by running the alert logic over two collection cycles of a
live, unstable fabric with the sender replaced: the summary went out on every
cycle, "BGP Neighbors Down" never cleared, the first enabled run sent hundreds
of "recovered" messages, and one unreachable switch sent nothing at all.
"""

from collections import defaultdict
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import backup_import  # noqa: E402
import check_alerts  # noqa: E402

HOST = "leaf-01"
CONFIG = (
    "notifications:\n  enabled: true\n  slack:\n    enabled: true\n"
    "    webhook: https://hooks.example.invalid/services/T000/B000/XXXX\n"
    "frequency:\n  min_interval_minutes: 30\n  retry_interval_minutes: 5\n"
    "  send_recovery: true\n"
    "thresholds:\n  network:\n    bgp_flaps_warning: 1\n    bgp_flaps_critical: 3\n"
    "    bgp_update_storm_warning: 30\n    bgp_update_storm_critical: 120\n"
    "    link_flaps_per_hour: 10\n    link_flaps_critical: 20\n"
)


class AlertSite(unittest.TestCase):
    """A throwaway installation whose sender records instead of sending."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "notifications.yaml").write_text(CONFIG, encoding="utf-8")
        (self.root / "monitor-results").mkdir()
        self.sent = []

    def alerts(self):
        """A fresh run over the same state directory."""
        instance = check_alerts.NFAAlerts(self.root)
        instance.send_notification = (
            lambda title, message, severity, device, alert_type="":
            self.sent.append((severity, title, device)) or True
        )
        return instance

    def age_delivery(self, device, alert_type, seconds):
        marker = self.root / "alert-states" / f"{device}_{alert_type}.timestamp"
        marker.write_text(str(time.time() - seconds))

    def age_known(self, device, alert_type, minutes):
        """What was told by name was seen so much earlier, and looked at the last time."""
        marker = self.root / "alert-states" / f"{device}_{alert_type}.known"
        last, said, rows = json.loads(marker.read_text())
        marker.write_text(json.dumps([last - 60 * minutes, said, [[*key, seen - 60 * minutes, back and back - 60 * minutes]
                                                                   for *key, seen, back in rows]]))

    def pass_time(self, device, alert_type, minutes):
        """All that is kept of its messages is older by so much."""
        self.age_known(device, alert_type, minutes)
        for name in ("attempt", "rearmed", "timestamp"):
            marker = self.root / "alert-states" / f"{device}_{alert_type}.{name}"
            if marker.is_file():
                marker.write_text(str(float(marker.read_text()) - 60 * minutes))

    def bgp_history(self, neighbors, **stats):
        payload = {"current_bgp_stats": {HOST: {
            "data_status": "current", "neighbors": neighbors,
            "critical_neighbors": 0, "warning_neighbors": 0, "down_neighbors": 0,
            **stats,
        }}, "flap_events": {}, "update_storms": {}}
        (self.root / "monitor-results" / "bgp_history.json").write_text(json.dumps(payload))


class HardwareDeliveryTests(AlertSite):
    def setUp(self):
        super().setUp()
        directory = self.root / "monitor-results" / "hardware-data"
        directory.mkdir()
        self.raw = directory / f"{HOST}_hardware.txt"

    def sample(self, text, bypass=False):
        self.raw.write_text(text)
        checker = self.alerts()
        if bypass:
            checker.config["alert_strategy"] = {
                "always_immediate": ["cpu_temp_critical", "asic_temp_critical"],
            }
            checker.check_always_immediate_alerts([HOST])
        else:
            checker.check_hardware_alerts(HOST)
        self.assertFalse(checker.had_error)
        return checker

    def check_sensor_transition(self, bypass):
        normal = "CPU ACPI temp: +60.0°C\nAmbient ASIC Temp: +70.0°C\n"
        self.sample(normal + "CPU-Package-Sensor 97.0 OK\nAsic-Temp-Sensor 109.0 OK\n", bypass)
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL", "CRITICAL"])
        for key in ("cpu_temp", "asic_temp"):
            self.age_delivery(HOST, key, 3600)
        checker = self.sample("CPU ACPI temp: +0.0°C\nAmbient ASIC Temp: +0.0°C\n", bypass)
        self.assertEqual(len(self.sent), 2)
        for key in ("cpu_temp", "asic_temp"):
            self.assertEqual(checker.get_alert_state(HOST, key), "CRITICAL")
        # A positive ASIC reading resolves its own alert. A cool ACPI
        # reading cannot establish that the package returned to normal.
        checker = self.sample(normal, bypass)
        self.assertEqual(checker.get_alert_state(HOST, "cpu_temp"), "CRITICAL")
        self.sample(normal + "CPU-Package-Sensor 55.0 OK\n", bypass)
        self.sample(normal + "CPU-Package-Sensor 55.0 OK\n", bypass)
        self.assertEqual([s for s, *_ in self.sent[2:]], ["RECOVERED", "RECOVERED"])

    def test_partial_platform_can_open_but_cannot_resolve_a_fault(self):
        failed = "__NFA_HARDWARE_SOURCE_STATUS__:PLATFORM_ENVIRONMENT:ERROR\n"
        ok = failed.replace("ERROR", "OK")
        for marker in [failed, ok]:
            self.sample(marker + "CPU-Package-Sensor 98\nAsic-Temp-Sensor 110\n")
            for key in ("cpu_temp", "asic_temp"):
                self.age_delivery(HOST, key, 3600)
            self.sample("Core 0: +50°C\n")
            checker = self.sample(failed + "CPU-Package-Sensor 50\nAsic-Temp-Sensor 65\n")
            for key in ("cpu_temp", "asic_temp"):
                self.assertEqual(checker.get_alert_state(HOST, key), "CRITICAL")
            self.sample(ok + "CPU-Package-Sensor 50\nAsic-Temp-Sensor 65\n")
            for key in ("cpu_temp", "asic_temp"):
                self.pass_time(HOST, key, 24 * 60)
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL"] * 2 + ["RECOVERED"] * 2
                         + ["CRITICAL"] * 2 + ["RECOVERED"] * 2)

    def test_cool_sibling_on_another_socket_does_not_resolve(self):
        first = "coretemp-isa-0000\nCore 1: +98°C\n"
        second = "coretemp-isa-0001\nCore 1: +56°C\n"
        self.sample(first + second)
        self.age_delivery(HOST, "cpu_temp", 3600)
        self.sample(second)
        self.assertEqual(len(self.sent), 1)
        self.sample(first.replace("98", "52") + second)
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL", "RECOVERED"])

    def test_pre_upgrade_core_number_can_still_clear(self):
        checker = self.sample("Core 1: +98°C\n")
        self.assertEqual(checker.get_alert_state(HOST, "cpu_fault_cores"), "1")
        self.age_delivery(HOST, "cpu_temp", 3600)
        self.sample("coretemp-isa-0000\nCore 1: +50°C\n")
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL", "RECOVERED"])

    def test_hot_package_must_be_observed_again(self):
        cold = "Core 0: +50°C\nPackage id 1: +50°C\n"
        self.sample(cold + "Package id 0: +97°C\n")
        self.age_delivery(HOST, "cpu_temp", 3600)
        for missing in ("", "Package id 0: +0°C\n"):
            checker = self.sample(cold + missing)
            self.assertEqual(checker.get_alert_state(HOST, "cpu_temp"), "CRITICAL")
        self.sample(cold + "Package id 0: +55°C\n")
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL", "RECOVERED"])

    def test_bypass_waits_for_normal_and_rearms_after_a_downgrade(self):
        critical = "CPU ACPI temp: +97°C\nAmbient ASIC Temp: +110°C\n"
        warning = "CPU ACPI temp: +92°C\nAmbient ASIC Temp: +100°C\n"
        normal = "CPU ACPI temp: +60°C\nAmbient ASIC Temp: +70°C\n"
        for _ in range(2):
            self.sample(critical, True)
            for key in ("cpu_temp", "asic_temp"):
                self.age_delivery(HOST, key, 3600)
            checker = self.sample(warning, True)
            for key in ("cpu_temp", "asic_temp"):
                self.assertEqual(checker.get_alert_state(HOST, key), "WARNING")
                # Within an hour it would be the same fault
                self.pass_time(HOST, key, 71)
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL"] * 4)
        self.sample(normal, True)
        self.sample(normal, True)
        self.assertEqual([s for s, *_ in self.sent[4:]], ["RECOVERED"] * 2)

    def slack_sample(self, text, enabled):
        checker = check_alerts.NFAAlerts(self.root)
        checker.config["notifications"]["slack"]["enabled"] = enabled
        checker.send_slack_message = lambda title, *args: self.sent.append(title) or True
        self.raw.write_text(text)
        checker.check_hardware_alerts(HOST)
        self.assertFalse(checker.had_error)
        return checker

    def test_unmuting_sends_an_ongoing_incident_once(self):
        critical = "CPU ACPI temp: +97°C\nAmbient ASIC Temp: +110°C\n"
        normal = "CPU ACPI temp: +60°C\nAmbient ASIC Temp: +70°C\n"
        for _ in range(2):
            checker = self.slack_sample(critical, False)
        self.assertFalse(self.sent)
        self.assertFalse(list(checker.state_dir.glob("*.timestamp")))
        self.assertFalse(list(checker.state_dir.glob("*.attempt")))
        self.slack_sample(critical, True)
        self.slack_sample(critical, True)
        self.assertEqual(self.sent, ["🔥 Critical CPU Temperature", "🔥 Critical ASIC Temperature"])
        for key in ("cpu_temp", "asic_temp"):
            self.age_delivery(HOST, key, 3600)
        self.slack_sample(normal, True)
        self.assertEqual(self.sent[2:], ["CPU Temperature Recovered", "ASIC Temperature Recovered"])

    def test_incident_seen_only_while_muted_has_no_recovery(self):
        self.slack_sample("CPU ACPI temp: +97°C", False)
        self.age_delivery(HOST, "cpu_temp", 3600)
        self.slack_sample("CPU ACPI temp: +60°C", True)
        self.assertFalse(self.sent)

    def test_recovery_requires_a_good_reading_from_the_hot_core(self):
        for bypass in (False, True):
            self.sent.clear()
            self.sample("Core 0: +95°C\nCore 1: +62°C", bypass)
            self.age_delivery(HOST, "cpu_temp", 3600)
            self.sample("Core 0: +0°C\nCore 1: +62°C", bypass)
            self.sample("Core 1: +62°C", bypass)
            self.assertEqual([s for s, *_ in self.sent], ["CRITICAL"])
            self.sample("Core 0: +60°C\nCore 1: +62°C", bypass)
            self.assertEqual([s for s, *_ in self.sent], ["CRITICAL", "RECOVERED"])
            self.pass_time(HOST, "cpu_temp", 24 * 60)

    def test_unconfirmed_legacy_active_state_is_announced_once(self):
        a = self.alerts()
        a.set_alert_state(HOST, "cpu_temp", "CRITICAL")
        a.set_alert_state(HOST, "asic_temp", "CRITICAL")
        for key in ("cpu_temp", "asic_temp"):
            self.age_delivery(HOST, key, 3600)
        for _ in range(2):
            self.sample("Core 1: +95°C\nAmbient ASIC Temp: +60°C")
        # The ASIC cooled down meanwhile. Nobody else would say that the
        # alert of the older version is over.
        self.assertEqual([(s, title) for s, title, _ in self.sent], [
            ("CRITICAL", "🔥 Critical CPU Temperature"),
            ("INFO", "ASIC Temperature Recovered")])
        self.age_delivery(HOST, "cpu_temp", 3600)
        self.sample("Core 1: +60°C")
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL", "INFO", "RECOVERED"])

    def test_memory_alert_needs_a_valid_recovery_sample(self):
        normal = "MEM_KB: 1000000 500000\n"
        high = "MEM_KB: 1000000 50000\n"
        rounded = "Mem: 16Gi 8Gi 7Gi 0B 1Gi 8Gi\n"
        self.sample(normal)
        self.sample(rounded + high)
        self.sample(high)
        self.assertEqual(self.sent, [("CRITICAL", "Critical Memory Usage", HOST)])
        self.age_delivery(HOST, "memory_usage", 3600)
        for invalid in ("", "__NFA_HARDWARE_SOURCE_STATUS__:MEMORY:ERROR\n" + normal,
                        rounded + "MEM_KB: 0 0", "MEM_KB: 100 110", "MEM_KB: 100 invalid",
                        "Mem: 16Gi 8Gi 7Gi 0B 1Gi unknown", high + normal):
            with self.subTest(invalid=invalid):
                checker = self.sample(invalid)
                self.assertEqual(checker.get_alert_state(HOST, "memory_usage"), "CRITICAL")
        self.sample(normal)
        self.sample(normal)
        self.assertEqual(self.sent[1:], [("RECOVERED", "Memory Usage Recovered", HOST)])

    def test_memory_uses_custom_boundaries_and_legacy_free_samples(self):
        (self.root / "notifications.yaml").write_text(CONFIG +
            "  hardware:\n    memory_usage_warning: '60'\n    memory_usage_critical: 75\n")
        self.sample("MEM_KB: 100 40")
        self.sample("Mem: 16Gi 12Gi 3Gi 0B 1Gi 4096Mi")
        self.assertEqual([s for s, *_ in self.sent], ["WARNING", "CRITICAL"])

    def test_memory_silent_recovery_still_rearms_an_incident(self):
        (self.root / "notifications.yaml").write_text(
            CONFIG.replace("send_recovery: true", "send_recovery: false"))
        self.sample("MEM_KB: 100 0")
        checker = self.sample("MEM_KB: 100 50")
        self.assertEqual(checker.get_alert_state(HOST, "memory_usage"), "OK")
        # The same fault within an hour, and a new one after that
        self.sample("MEM_KB: 100 3")
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL"])
        self.sample("MEM_KB: 100 50")
        self.age_known(HOST, "memory_usage", 71)
        self.sample("MEM_KB: 100 3")
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL", "CRITICAL"])

    def test_deferred_recovery_rearms_an_independent_incident(self):
        for bypass in (False, True):
            with self.subTest(bypass=bypass):
                self.sent.clear()
                for temperature in (97, 60, 60, 97, 60):
                    self.sample(f"Core 0: +{temperature}°C", bypass)
                self.assertEqual([s for s, *_ in self.sent], ["CRITICAL"])      # within an hour it is one
                self.age_known(HOST, "cpu_temp", 71)
                for temperature in (97, 97):
                    self.sample(f"Core 0: +{temperature}°C", bypass)
                self.assertEqual([s for s, *_ in self.sent], ["CRITICAL"] * 2)
                self.pass_time(HOST, "cpu_temp", 24 * 60)
                self.sample("Core 0: +60°C", bypass)
                self.sample("Core 0: +60°C", bypass)
                self.assertEqual(self.sent[-1][0], "RECOVERED")
                self.pass_time(HOST, "cpu_temp", 24 * 60)

    def test_hottest_sensor_and_no_false_recovery_on_zero(self):
        self.check_sensor_transition(False)

    def test_bypass_hottest_sensor_and_no_false_recovery_on_zero(self):
        self.check_sensor_transition(True)


class BaselineTests(AlertSite):
    def test_duplicate_ip_recovery_requires_an_incident(self):
        def sample(count, active=0, partial=False):
            checker = self.alerts()
            checker.get_duplicate_stats = lambda: {
                "active": active, "quiesced": 0, "coverage_current": count,
                "coverage_expected": count + int(partial), "coverage_partial": partial,
            }
            self.assertTrue(checker.check_duplicate_alerts())

        for n in (2, 3, 1):
            sample(n)
        self.assertFalse(self.sent)
        sample(1, partial=True)
        self.age_delivery("_fabric", "duplicate_ip", 3600)
        sample(2)
        self.assertEqual(self.sent[-1][1], "Duplicate IP Coverage Restored")
        sample(2, active=1)
        self.age_delivery("_fabric", "duplicate_ip", 3600)
        sample(2)
        self.assertEqual(self.sent[-1][1], "Duplicate IP Conflicts Cleared")

    def test_valid_empty_lldp_export_cannot_clear_an_open_incident(self):
        alerts = self.alerts()
        report = self.root / "monitor-results" / "lldp_results.ini"
        report.write_text(time.strftime("Created on %Y-%m-%d %H-%M-%S\n")
                          + "===== leaf-a =====\n"
                          + "Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n"
                          + "# NFA LLDP complete: 0 rows\n")
        alerts.set_alert_state("_fabric", "lldp_topology", "CRITICAL:1:0:0")
        self.assertTrue(alerts.check_lldp_alerts())
        self.assertFalse(alerts.had_error)
        self.assertEqual(self.sent, [])
        self.assertEqual(alerts.get_alert_state("_fabric", "lldp_topology"), "CRITICAL:1:0:0")
        report.write_text(report.read_text().split("# NFA")[0])
        self.assertFalse(alerts.check_lldp_alerts())  # Truncated, no completion marker.

    def lldp_scan(self, minute, unread=(), down=(), dead=()):
        """What the scan says about its cables: [(title, text)], and the statistics that the summary gets."""
        when, sent, report = self.start + 60 * minute, [], self.root / "monitor-results" / "lldp_results.ini"
        lines = [time.strftime("Created on %Y-%m-%d %H-%M-%S", time.localtime(when))]
        for leaf in ("leaf-a", "leaf-b"):
            lines += [f"===== {leaf} =====", "Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status"]
            lines += [f"{port} " + ("No-Info spine-1 swp1 None None N/A" if leaf in unread else "Fail spine-1 swp1 None None DOWN" if f"{leaf}/{port}" in down
                                    else "Pass spine-1 swp1 spine-1 swp1 UP") for port in ("swp1", "swp2")]
        report.write_text("\n".join([*lines, ""]))
        os.utime(report, (when, when))
        with mock.patch("time.time", return_value=when + 5):
            alerts = self.alerts()
            alerts.send_notification = lambda title, message, *_args: sent.append((title, message)) or True
            alerts.get_asset_stats = lambda *_: {"statuses": {leaf: "unreachable" if leaf in dead else "successful" for leaf in ("leaf-a", "leaf-b")}}
            self.assertTrue(alerts.check_lldp_alerts())
            stats = alerts.get_lldp_stats_from_ini()        # asked once more in the same scan
        self.assertFalse(alerts.had_error)
        return sent, stats

    def test_a_switch_that_one_scan_did_not_read_is_no_news_about_its_cables(self):
        """"LLDP Topology Warning" and "Recovered" half an hour later: 57 messages a day of two switches that do not always answer."""
        self.start = time.time()
        for scan in range(9):       # none, one, none, the other ...
            sent, stats = self.lldp_scan(10 * scan, unread=[[], ["leaf-a"], [], ["leaf-b"]][scan % 4])
            self.assertEqual((sent, stats["no_info"], stats.get("issue_ports")), ([], 0, None), scan)
            self.assertEqual(stats["no_info_once"], 2 * (scan % 2))
        # Two in a row: said once, and that it is over once half an hour has passed
        said = [self.lldp_scan(minute, unread=["leaf-a"] if minute < 120 else [])[0] for minute in range(90, 170, 10)]
        self.assertEqual([[title for title, _text in sent] for sent in said], [[], ["LLDP Topology Warning"], [], [], ["LLDP Topology Recovered"], [], [], []])
        self.assertIn("without current information: 2. Affected ports: leaf-a/swp1, leaf-a/swp2", said[1][0][1])

    def test_a_port_that_is_down_beside_a_switch_that_was_not_read(self):
        self.start = time.time()
        self.assertEqual(self.lldp_scan(0)[0], [])
        (title, text), = self.lldp_scan(10, unread=["leaf-a"], down=["leaf-b/swp1"])[0]
        self.assertEqual((title, text), ("LLDP Topology Failures", "Failed connections: 1; warning connections: 0; "
                                         "connections without current information: 2. Affected ports: leaf-b/swp1"))
        # Its own switch is not read: still open, and no news; "Failed connections: 0" stood there, and ten minutes later the failure again
        self.assertEqual([self.lldp_scan(minute, down=["leaf-b/swp1"])[0] for minute in range(20, 70, 10)], [[]] * 5)
        sent, stats = self.lldp_scan(70, unread=["leaf-b"])
        self.assertEqual((sent, stats["failed"], stats["no_info"], stats["no_info_once"], stats["issue_ports"]), ([], 1, 0, 1, "leaf-b/swp1"))
        self.assertEqual(self.lldp_scan(80, down=["leaf-b/swp1"])[0], [])
        self.assertEqual([title for minute in (90, 100, 110) for title, _text in self.lldp_scan(minute)[0]], ["LLDP Topology Recovered"])

    def test_the_cables_of_a_dead_switch_are_told_with_it(self):
        """They waited for the second report: a leaf died at 02:04, and 02:53 brought the words of 02:13 once more."""
        self.start = time.time()
        self.lldp_scan(0)
        said = [self.lldp_scan(minute, unread=["leaf-a"], down=["leaf-b/swp1"], dead=["leaf-a"])[0] for minute in range(10, 130, 10)]
        self.assertEqual([len(sent) for sent in said], [1] + [0] * 11)
        self.assertRegex(said[0][0][1], r"without current information: 2\. Affected ports: .*leaf-a/swp1.*leaf-b/swp1|without current information: 2\. Affected ports: .*leaf-b/swp1.*leaf-a/swp1")

    def test_the_first_report_of_all_has_nothing_before_it(self):
        self.start = time.time()
        self.assertEqual([title for title, _text in self.lldp_scan(0, unread=["leaf-a"])[0]], ["LLDP Topology Warning"])

    def test_a_healthy_first_reading_is_a_baseline_not_a_recovery(self):
        alerts = self.alerts()
        self.assertFalse(alerts.should_send_alert(HOST, "bgp_session_flaps", "OK"))
        self.assertEqual(alerts.get_alert_state(HOST, "bgp_session_flaps"), "OK")

    def test_a_fault_on_the_first_reading_is_still_sent(self):
        self.assertTrue(self.alerts().should_send_alert(HOST, "bgp_session_flaps", "CRITICAL"))

    def test_a_marker_in_the_future_does_not_silence_an_alert(self):
        # The clock was set back after a delivery.
        alerts = self.alerts()
        alerts.set_alert_state(HOST, "ber_health", "WARNINGS")
        self.age_delivery(HOST, "ber_health", -7200)
        self.assertTrue(alerts.should_send_alert(HOST, "ber_health", "OK"))
        self.assertFalse(check_alerts.NFAAlerts._within(None, 60))
        self.assertTrue(check_alerts.NFAAlerts._within(time.time() - 10, 60))


class SummaryCoverageTests(AlertSite):
    def test_empty_wiring_does_not_hide_other_alerts(self):
        alerts = self.alerts()
        alerts.run_manifest = {"pipeline_complete": True, "skipped": ["optical", "duplicate"]}
        alerts.get_stats_from_html = lambda *_: defaultdict(int, total=1)
        alerts.get_log_stats_from_json = lambda: defaultdict(int, critical=2)
        alerts.get_asset_stats = lambda *_: defaultdict(int, statuses={})
        alerts.get_lldp_stats_from_ini = lambda: defaultdict(int, total=0)
        messages = []
        alerts.send_notification = lambda title, body, *args: messages.append(body) or True
        self.assertTrue(alerts.send_summary_alert([HOST], include_schedule=False))
        self.assertIn("2 critical log entries", messages[0])
        self.assertIn("No connections were checked", messages[0])

    def report(self, names=(), metrics=None):
        alerts = self.alerts()
        alerts.run_manifest = {"pipeline_complete": True, "skipped": ["optical", "duplicate"]}
        clean = lambda *args: defaultdict(int, total=3)
        alerts.get_stats_from_html = clean
        alerts.get_log_stats_from_json = clean
        alerts.get_lldp_stats_from_ini = clean
        alerts.get_asset_stats = lambda *_: defaultdict(
            int, successful=3-len(names), failed=len(names), unreachable=len(names),
            statuses={name: "unreachable" for name in names})
        if metrics is not None:
            alerts._collect_change_metrics = lambda *_: metrics
        alerts.send_summary_alert(["a", "b", "c"], include_schedule=False,
                                  evaluate_change_thresholds=metrics is not None)
        self.assertFalse(alerts.had_error)
        return alerts

    def test_new_metric_gets_its_own_silent_baseline(self):
        def poll(**readings):
            return self.report(metrics={"online_devices": 3, "devices": {"a": readings}})
        poll(asic_temp=50)
        self.age_delivery("network_summary", "last_summary", 3600)
        b = poll(asic_temp=54, cpu_temp=40)
        self.assertEqual(b._read_change_metrics_baseline()["devices"]["a"],
                         {"asic_temp": 50, "cpu_temp": 40})
        self.assertEqual(len(self.sent), 1)
        poll(asic_temp=54, cpu_temp=65)
        self.age_delivery("network_summary", "last_summary", 3600)
        poll(asic_temp=54, cpu_temp=50)
        self.assertEqual(len(self.sent), 3)

    def test_unreachable_identity_changes_but_order_does_not(self):
        self.report(["a", "b"])
        self.age_delivery("network_summary", "last_summary", 3600)
        self.report(["b", "a"])
        self.report(["b", "c"])
        self.assertEqual(len(self.sent), 2)


class SummaryThrottleTests(AlertSite):
    def deliver(self, alerts, signature, rank):
        alerts.record_alert_delivery("network_summary", "last_summary", signature)
        alerts.set_alert_state("network_summary", "last_summary_rank", str(rank))

    def test_a_changed_summary_waits_out_the_minimum_interval(self):
        alerts = self.alerts()
        self.deliver(alerts, "sig-1", 1)
        self.assertFalse(alerts.should_send_summary_alert(
            "sig-2", include_schedule=False, severity_rank=1))
        self.age_delivery("network_summary", "last_summary", 31 * 60)
        self.assertTrue(alerts.should_send_summary_alert(
            "sig-2", include_schedule=False, severity_rank=1))

    def test_a_worse_summary_is_sent_at_once(self):
        alerts = self.alerts()
        self.deliver(alerts, "sig-1", 1)
        self.assertTrue(alerts.should_send_summary_alert(
            "sig-2", include_schedule=False, severity_rank=2))

    def test_an_unchanged_summary_is_not_repeated(self):
        alerts = self.alerts()
        self.deliver(alerts, "sig-1", 2)
        self.age_delivery("network_summary", "last_summary", 3 * 3600)
        self.assertFalse(alerts.should_send_summary_alert(
            "sig-1", include_schedule=False, severity_rank=2))

    def test_signature_ignores_what_changes_every_cycle(self):
        source = (SCRIPT_DIR / "check_alerts.py").read_text(encoding="utf-8")
        start = source.index('summary_signature = "_".join(map(str, (')
        signature = source[start:source.index("summary_rank =", start)]
        for volatile in ("log_stats['critical'],", "log_stats['warnings'],",
                         "bgp_stats['established']", "flap_stats['stable']",
                         "asset_stats['successful']", "lldp_stats['successful']"):
            with self.subTest(volatile=volatile):
                self.assertNotIn(volatile, signature)
        self.assertIn("int(log_stats['errors'] > log_stats.get('everyday_errors', 0))", signature)


class WindowedCountTests(unittest.TestCase):
    def test_an_event_leaving_the_window_is_not_news(self):
        decreased = check_alerts.NFAAlerts._only_counts_decreased
        self.assertTrue(decreased("CRITICAL:3:1:0", "CRITICAL:2:1:0"))
        self.assertTrue(decreased("WARNING:55:0", "WARNING:54:0"))
        self.assertFalse(decreased("CRITICAL:2:1:0", "CRITICAL:3:1:0"))   # a new drop
        self.assertFalse(decreased("CRITICAL:2:1:0", "CRITICAL:1:2:0"))   # one down, one up
        self.assertFalse(decreased("CRITICAL:1:0:0", "OK:0:0:0"))         # a recovery
        self.assertFalse(decreased("UNKNOWN", "CRITICAL:1:0:0"))
        self.assertFalse(decreased("CRITICAL:1:0:0", "CRITICAL:1:0:0"))


def neighbor(state="established", flaps_1h=0):
    return {"state": state, "flaps_1h": flaps_1h, "neighbor_name": "swp1"}


class BgpNeighborStateTests(AlertSite):
    def bgp_bypass(self):
        checker = self.alerts()
        checker.config["alert_strategy"] = {"always_immediate": ["bgp_neighbors_down"]}
        checker.check_always_immediate_alerts([HOST])
        self.assertFalse(checker.had_error)
        return checker

    def test_bypass_waits_until_the_last_idle_neighbor_is_back(self):
        for _ in range(2):
            self.bgp_history([neighbor("idle")], critical_neighbors=1, down_neighbors=1)
            self.bgp_bypass()
            self.age_delivery(HOST, "bgp_neighbors", 3600)
            self.bgp_history([neighbor("idle")], warning_neighbors=1, down_neighbors=1)
            self.bgp_bypass()
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL"])      # one that is down all the time, whatever its grade
        self.bgp_history([neighbor()])
        self.bgp_bypass()
        self.bgp_bypass()
        self.assertEqual(self.sent[1:], [("RECOVERED", "BGP Neighbors Recovered", HOST)])

    def test_recovery_needs_a_complete_current_set_of_established_peers(self):
        for peers, stats in (
            ([], {}), ([neighbor("idle")], {}), ([neighbor()], {"total_neighbors": 2}),
            ([neighbor()], {"established_neighbors": 0}), ([neighbor()], {"data_status": "stale"}),
        ):
            with self.subTest(peers=peers, stats=stats):
                self.alerts().record_alert_delivery(HOST, "bgp_neighbors", "CRITICAL")
                self.age_delivery(HOST, "bgp_neighbors", 3600)
                self.bgp_history(peers, **stats)
                self.assertEqual(self.bgp_bypass().get_alert_state(HOST, "bgp_neighbors"), "CRITICAL")
        self.bgp_history([neighbor()], total_neighbors=1, established_neighbors=1)
        self.bgp_bypass()
        self.assertEqual(self.sent, [("RECOVERED", "BGP Neighbors Recovered", HOST)])

    def test_a_session_that_only_flapped_is_not_a_neighbor_down(self):
        # A legacy file may count a flap as critical.
        self.bgp_history([neighbor(flaps_1h=4), neighbor()], critical_neighbors=1)
        self.assertEqual(self.alerts().get_device_bgp_status(HOST), "established")

    def test_a_neighbor_gets_critical_between_the_analysis_and_the_alerts(self):
        """The alerts counted the five minutes by themselves. With "warning" they noted it as told, and nobody ever heard "critical"."""
        row = {**neighbor("idle"), "peer_hostname": "spine-02", "down_since": time.time() - 310}
        for health, stats in (("warning", {"warning_neighbors": 1}), ("critical", {"critical_neighbors": 1}), ("critical", {"critical_neighbors": 1})):
            self.bgp_history([{**row, "health": health}], down_neighbors=1, **stats)
            self.alerts().check_network_alerts(HOST)
        self.assertEqual([severity for severity, title, _device in self.sent if "BGP Neighbor" in title], ["WARNING", "CRITICAL"])

    def test_short_drops_after_an_outage_are_a_warning(self):
        """spine-02 was down twice, and after that for two minutes now and then: "critical" was the last word for days."""
        for minutes in (10, 20, None, 10, *[None, 2] * 6):
            row = {**neighbor("idle" if minutes else "established"), "peer_hostname": "spine-02"}
            if minutes:
                row.update(down_since=time.time() - 60 * minutes, health="critical" if minutes > 5 else "warning")
            self.bgp_history([row], down_neighbors=int(bool(minutes)), critical_neighbors=int((minutes or 0) > 5), warning_neighbors=int(minutes == 2),
                             total_neighbors=1, established_neighbors=int(not minutes))
            self.alerts().check_network_alerts(HOST)
            self.pass_time(HOST, "bgp_neighbors", 10)
        self.assertEqual([severity for severity, title, _device in self.sent if "BGP Neighbor" in title], ["CRITICAL", "WARNING"])

    def test_a_neighbor_down_past_the_threshold_is_critical(self):
        self.bgp_history([neighbor("idle"), neighbor(flaps_1h=4)],
                         critical_neighbors=2, down_neighbors=1)
        self.assertEqual(self.alerts().get_device_bgp_status(HOST), "critical")

    def test_legacy_flap_cannot_downgrade_an_idle_peer(self):
        self.bgp_history([neighbor("idle"), neighbor(flaps_1h=4)],
                         critical_neighbors=1, warning_neighbors=1, down_neighbors=1)
        self.assertEqual(self.alerts().get_device_bgp_status(HOST), "critical")

    def test_policy_warning_on_flapping_peer_survives(self):
        self.bgp_history([neighbor(flaps_1h=4)], warning_neighbors=1, flap_only_warnings=0)
        self.assertEqual(self.alerts().get_device_bgp_status(HOST), "warning")
        self.bgp_history([neighbor(flaps_1h=4)], warning_neighbors=1, flap_only_warnings=1)
        self.assertEqual(self.alerts().get_device_bgp_status(HOST), "established")

    def test_neighbors_down_clears_when_the_neighbor_is_back_but_flapped(self):
        self.bgp_history([neighbor("idle")], critical_neighbors=1, down_neighbors=1)
        self.alerts().check_network_alerts(HOST)
        self.assertIn(("CRITICAL", "BGP Neighbors Down", HOST), self.sent)

        # Back up; the flap keeps it "warning" on the BGP page for an hour.
        self.bgp_history([neighbor(flaps_1h=1)], warning_neighbors=1)
        self.age_delivery(HOST, "bgp_neighbors", 3600)
        self.alerts().check_network_alerts(HOST)
        self.assertIn(("RECOVERED", "BGP Neighbors Recovered", HOST), self.sent)

        # The next outage is reported again.
        self.bgp_history([neighbor("idle")], critical_neighbors=1, down_neighbors=1)
        self.alerts().check_network_alerts(HOST)
        self.assertEqual(
            [title for _, title, _ in self.sent].count("BGP Neighbors Down"), 2)


class NeighborsNobodyConfiguredTests(AlertSite):
    def test_both_lines_of_a_server_that_restarts_are_everyday_lines(self):
        """An evening of rolling restarts: the second one was a line of its own for each bond, and a red summary went out every half hour."""
        said = lambda text: self.alerts()._everyday("kernel: [93.1] " + text, {HOST})
        self.assertEqual([said(text) for text in ("bond7: (slave swp7): link status definitely down, disabling slave", "bond7: now running without any active interface!",
                                                  "peerlink: (slave swp49): link status definitely down, disabling slave", "peerlink: now running without any active interface!")],
                         ["links", "links", None, None])

    def test_the_host_of_a_listen_range_is_an_everyday_line(self):
        """FRR writes its session like that of a provider, and has it in no list once the host is gone: 33 red summaries a day for 44 nodes that reboot."""
        down = "bgpd[7]: %ADJCHANGE: neighbor {} in vrf default Down BFD down initiated"
        everyday = lambda peer: (lambda alerts: alerts._everyday(down.format(peer), {HOST}, lambda: alerts._configured_peers(HOST)))(self.alerts())
        self.assertIsNone(everyday("10.0.0.2(node-2)"))       # no report says who is configured
        neighbors = [{"neighbor_name": "isp-a(192.0.2.5)"}, {"neighbor_name": "192.0.2.9"}, {"neighbor_name": "node-1(10.0.0.1)", "dynamic": True}, {"neighbor_name": "2001:db8::5"}]
        self.bgp_history(neighbors)
        self.assertEqual([everyday(peer) for peer in ("10.0.0.1(node-1)", "10.0.0.2(node-2)", "10.0.0.2(Unknown)", "2001:db8::7(node-7)")], ["sessions with hosts"] * 4)
        self.assertEqual([everyday(peer) for peer in ("192.0.2.5(isp-a)", "192.0.2.9(Unknown)", "2001:db8::5(isp-b)", f"192.0.2.5({HOST}.example.com)")], [None] * 4)
        # No listen range makes a neighbor on an interface: there the words tell that somebody took it out
        gone = [self.alerts()._everyday(f"bgpd[7]: %ADJCHANGE: neighbor {peer} in vrf INTERNET Down Neighbor deleted", {HOST}, lambda: {"192.0.2.5"})
                for peer in ("swp49(dci-rtr-1)", "vlan100(fw-01)", "swp49.300(isp-c)", "10.0.0.2(node-2)")]
        self.assertEqual(gone, [None, None, None, "sessions with hosts"])
        self.bgp_history([])          # nothing but the listen range
        self.assertEqual(everyday("10.0.0.2(node-2)"), "sessions with hosts")
        # The provider that somebody took out of the configuration by mistake was in no message
        self.bgp_history(neighbors[1:], configured_before={"isp-a(192.0.2.5)": 1})
        self.assertEqual([everyday("192.0.2.5(isp-a)"), everyday("10.0.0.2(node-2)")], [None, "sessions with hosts"])
        self.bgp_history([], data_status="stale", last_known_stats={"neighbors": neighbors, "data_status": "current"})      # not read in this scan
        self.assertEqual([everyday("10.0.0.2(node-2)"), everyday("192.0.2.5(isp-a)")], ["sessions with hosts", None])
        for unsure in ({"data_status": "stale"}, {"neighbor_inventory_complete": False}):
            self.bgp_history(neighbors, **unsure)
            self.assertIsNone(everyday("10.0.0.2(node-2)"))


class FlapBypassTests(AlertSite):
    def test_expired_incident_of_retired_peer_cannot_promote_another_warning(self):
        key = "bgp_session_flaps"
        self.flaps(3)
        obj = self.alerts()
        stats, _ = obj._load_bgp_current_stats()
        stats[HOST]["compared_sessions"] = {"flaps": ["default/swp1"]}
        obj._check_bgp_session_flaps_alert(HOST)
        self.age_delivery(HOST, key, 4200)
        for count in (0, 1):
            self.flaps(count)
            obj = self.alerts()
            stats, _ = obj._load_bgp_current_stats()
            stats[HOST].update(inventory_confirmed=True, compared_sessions={
                "flaps": ["default/swp2"], "inventory": ["default/swp2"]})
            if count:
                obj._bgp_flap_events[HOST][0]["neighbor"] = "swp2"
            obj._check_bgp_session_flaps_alert(HOST)
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL", "WARNING"])

    def test_missing_critical_peer_does_not_inherit_a_different_peers_warning(self):
        key = "bgp_session_flaps"
        self.flaps(3)
        a = self.alerts()
        stats, _ = a._load_bgp_current_stats()
        stats[HOST]["compared_sessions"] = {"flaps": ["default/swp1"]}
        a._check_bgp_session_flaps_alert(HOST)
        self.age_delivery(HOST, key, 4200)
        for peers in (["default/swp2"], ["default/swp2"],
                      ["default/swp1", "default/swp2"]):
            self.flaps(1)
            a = self.alerts()
            stats, _ = a._load_bgp_current_stats()
            stats[HOST]["compared_sessions"] = {"flaps": peers}
            a._bgp_flap_events[HOST][0]["neighbor"] = "swp2"
            a._check_bgp_session_flaps_alert(HOST)
            if len(peers) == 1:
                self.assertEqual(a.get_alert_state(HOST, key), "CRITICAL")
                self.assertEqual(a._read_bgp_incident(HOST, key),
                                 {"default/swp1": "CRITICAL", "default/swp2": "WARNING"})
            self.age_delivery(HOST, key, 4200)
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL", "CRITICAL", "WARNING"])
        self.assertEqual(a._read_bgp_incident(HOST, key), {"default/swp2": "WARNING"})

    def test_pre_upgrade_delivery_recovers_its_original_sessions(self):
        self.flaps(3)
        self.bypass()
        self.assertFalse((self.root / "alert-states" / f"{HOST}_bgp_session_flaps.peers").exists())
        self.age_delivery(HOST, "bgp_session_flaps", 4200)
        self.flaps(3)
        a = self.alerts()
        stats, _ = a._load_bgp_current_stats()
        stats[HOST].update(flaps_compared=False, compared_sessions={"flaps": ["default/swp1"]})
        a._bgp_flap_events[HOST][0]["ts"] = time.time() - 4250
        a._check_bgp_session_flaps_alert(HOST, critical_only=True)
        self.flaps(3)
        self.bypass()
        self.assertEqual([s for s, *_ in self.sent], ["CRITICAL", "RECOVERED", "CRITICAL"])

    def test_recovery_checks_affected_vrf_even_with_a_permanently_idle_peer(self):
        def poll(count, measured):
            self.flaps(count)
            a = self.alerts()
            stats, _ = a._load_bgp_current_stats()
            stats[HOST].update(flaps_compared=False, compared_sessions={"flaps": [measured]})
            a._check_bgp_session_flaps_alert(HOST, critical_only=True)

        poll(3, "default/swp1")
        self.age_delivery(HOST, "bgp_session_flaps", 3600)
        poll(0, "red/swp1")
        self.assertEqual(len(self.sent), 1)
        poll(0, "default/swp1")
        poll(3, "default/swp1")
        self.assertEqual([row[0] for row in self.sent], ["CRITICAL", "RECOVERED", "CRITICAL"])

    def flaps(self, count):
        payload = {"current_bgp_stats": {HOST: {"data_status": "current", "neighbors": []}},
                   "flap_events": {HOST: [{"ts": time.time() - 60, "vrf": "default",
                                           "neighbor": "swp1", "count": count}]} if count else {},
                   "update_storms": {}}
        (self.root / "monitor-results" / "bgp_history.json").write_text(json.dumps(payload))

    def bypass(self):
        self.alerts()._check_bgp_session_flaps_alert(HOST, critical_only=True)

    def test_a_session_that_flaps_again_beside_one_that_never_stopped(self):
        """The settings NFA comes with: swp10 drops two or three times an hour. swp1 was repaired, began again five hours later, and nobody was told."""
        def scan(**counts):
            before = len(self.sent)
            (self.root / "monitor-results" / "bgp_history.json").write_text(json.dumps({
                "current_bgp_stats": {HOST: {"data_status": "current", "neighbors": [], "flaps_compared": True,
                                             "compared_sessions": {"flaps": ["default/swp1", "default/swp10"]}}}, "update_storms": {}, "flap_events": {HOST: [
                    {"ts": time.time() - 60, "vrf": "default", "neighbor": name, "count": count} for name, count in counts.items() if count]}}))
            self.bypass()
            if (self.root / "alert-states" / f"{HOST}_bgp_session_flaps.known").is_file():
                self.pass_time(HOST, "bgp_session_flaps", 10)
            return [severity for severity, *_ in self.sent[before:]]

        self.assertEqual([scan(swp1=6), scan(swp1=6, swp10=3)], [["CRITICAL"], ["CRITICAL"]])     # the second one at once
        self.assertEqual(sum((scan(swp10=2 + turn % 2) for turn in range(30)), []), [])
        self.assertEqual(sum((scan(swp1=6, swp10=2 + turn % 2) for turn in range(12)), []), ["CRITICAL"])

    def test_a_warning_beside_a_critical_session_that_was_not_compared(self):
        """The old message came once more without the new session, which counted as told."""
        def scan(compared, **counts):
            (self.root / "monitor-results" / "bgp_history.json").write_text(json.dumps({
                "current_bgp_stats": {HOST: {"data_status": "current", "neighbors": [], "flaps_compared": False, "compared_sessions": {"flaps": compared}}},
                "update_storms": {}, "flap_events": {HOST: [{"ts": time.time() - 60, "vrf": "default", "neighbor": name, "count": count} for name, count in counts.items()]}}))
            checker, told = self.alerts(), []
            checker.send_notification = lambda title, message, *_more: told.append(message) or True
            checker._check_bgp_session_flaps_alert(HOST)
            self.pass_time(HOST, "bgp_session_flaps", 40)
            return told

        self.assertEqual([scan(["default/swp1", "default/swp10"], swp1=6), scan(["default/swp10"], swp1=6, swp10=1)], [
            ["Sessions with excessive flaps: default/swp1: 6"], ["Sessions with excessive flaps: default/swp1: 6; with a warning: default/swp10: 1"]])

    def test_a_session_that_flaps_is_named(self):
        """The firmware of a server was updated, four restarts within the hour: "default/swp5: 3" on both of its leaves."""
        (self.root / "monitor-results" / "bgp_history.json").write_text(json.dumps({
            "current_bgp_stats": {HOST: {"data_status": "current", "flaps_compared": True, "compared_sessions": {"flaps": ["default/swp1", "default/swp2"]}, "neighbors": [
                {"neighbor_name": "gpu-07(swp1)", "interface": "swp1", "vrf": "default", "state": "established"}, {"neighbor_name": "swp2", "interface": "swp2", "vrf": "default", "state": "established"}]}},
            "update_storms": {}, "flap_events": {HOST: [{"ts": time.time() - 60, "vrf": "default", "neighbor": name, "count": 6} for name in ("swp1", "swp2")]}}))
        checker, told = self.alerts(), []
        checker.send_notification = lambda title, message, *_more: told.append(message) or True
        checker._check_bgp_session_flaps_alert(HOST)
        self.assertEqual(told, ["Sessions with excessive flaps: default/swp1 (gpu-07): 6, default/swp2: 6"])

    def test_the_summary_bypass_sends_critical_and_its_recovery_only(self):
        self.flaps(1)
        self.bypass()
        self.assertEqual(self.sent, [])            # a warning waits for the summary
        self.flaps(5)
        self.bypass()
        self.assertEqual([title for _, title, _ in self.sent],
                         ["⚡ Critical BGP Session Flapping"])
        self.flaps(1)
        self.age_delivery(HOST, "bgp_session_flaps", 3600)
        self.bypass()
        self.assertEqual(len(self.sent), 1)        # down from critical, not quiet yet
        self.flaps(0)
        self.bypass()
        self.assertEqual(self.sent[-1][:2], ("RECOVERED", "BGP Sessions Stabilized"))

    def test_muted_summary_warning_does_not_consume_immediate_delivery(self):
        self.flaps(1)
        muted = self.alerts()
        muted.config["notifications"]["slack"]["enabled"] = False
        muted._check_bgp_session_flaps_alert(HOST, critical_only=True)
        self.alerts()._check_bgp_session_flaps_alert(HOST)
        self.assertEqual([row[0] for row in self.sent], ["WARNING"])

    def test_warning_rearms_next_flap_escalation(self):
        """A number near its limit is one fault for an hour: a session that flaps every twenty minutes sent 72 messages a day."""
        for count in (3, 4, 1, 3, 1, 3, 1):
            self.flaps(count)
            self.bypass()
        self.assertEqual([row[0] for row in self.sent], ["CRITICAL"])
        self.age_known(HOST, "bgp_session_flaps", 71)
        self.flaps(3)
        self.bypass()
        self.assertEqual([row[0] for row in self.sent], ["CRITICAL", "CRITICAL"])

    def test_aged_out_flaps_below_custom_threshold_still_need_a_valid_sample(self):
        self.flaps(3)
        self.bypass()
        self.age_delivery(HOST, "bgp_session_flaps", 3600)
        self.flaps(1)
        a = self.alerts()
        a.config["thresholds"]["network"]["bgp_flaps_warning"] = 2
        stats, _ = a._load_bgp_current_stats()
        stats[HOST]["flaps_compared"] = False
        a._check_bgp_session_flaps_alert(HOST, critical_only=True)
        self.assertEqual([row[0] for row in self.sent], ["CRITICAL"])

    def test_a_zero_threshold_switches_the_grade_off(self):
        source = (SCRIPT_DIR / "check_alerts.py").read_text(encoding="utf-8")
        self.assertIn("if flap_critical > 0 and flap_count >= flap_critical:", source)
        self.assertIn("if critical > 0 and any(count >= critical", source)


class UpdateStormTests(AlertSite):
    def storms(self, events):
        payload = {"current_bgp_stats": {HOST: {"data_status": "current", "neighbors": []}},
                   "flap_events": {}, "update_storms": {HOST: events}}
        (self.root / "monitor-results" / "bgp_history.json").write_text(json.dumps(payload))

    def test_storms_are_graded_above_the_quiet_rate(self):
        now = time.time()
        self.storms([
            {"ts": now, "vrf": "default", "neighbor": "swp1", "rate": 130.0, "above_quiet": 110.0},
            {"ts": now, "vrf": "default", "neighbor": "swp2", "rate": 35.0},     # before the fix
            {"ts": now, "vrf": "default", "neighbor": "swp3", "rate": 75.0},     # before the fix
        ])
        rates = self.alerts().get_device_bgp_update_storms(HOST)
        self.assertEqual(rates, {"default/swp1": 110.0, "default/swp2": 15.0, "default/swp3": 55.0})


class LinkFlapTests(AlertSite):
    def scan(self, **flaps):
        checker = self.alerts()
        checker.config["frequency"] = {"min_interval_minutes": 30, "send_recovery": True}
        checker._flap_unavailable_devices = set()
        checker.get_device_bgp_status = lambda _device: "unknown"
        checker.get_device_flap_counts = lambda *_args, **_more: {"swp1": 0, "swp2": 0, **flaps}
        checker.get_device_flap_day_warnings, checker.check_processed_network_alerts = lambda _device: {}, lambda _device: True
        before = len(self.sent)
        send = checker.send_notification
        checker.send_notification = lambda title, message, *more: setattr(self, "text", message) or send(title, message, *more)
        checker.check_network_alerts(HOST)
        if (self.root / "alert-states" / f"{HOST}_link_flaps.known").is_file():
            self.pass_time(HOST, "link_flaps", 10)
        return [severity for severity, *_ in self.sent[before:]]

    def test_a_port_that_flaps_now_and_then(self):
        """A message each time, and one that it is over each time: 72 a day."""
        self.scan()
        self.assertEqual([self.scan(swp1=0 if turn % 2 else 12) for turn in range(144)], [["WARNING"], *[[]] * 143])
        # Another port is another fault, and the same one gets worse
        self.assertEqual([self.scan(swp1=12, swp2=15), self.scan(swp1=12, swp2=15), self.scan(swp1=30), self.scan(swp1=30)], [["WARNING"], [], ["CRITICAL"], []])
        # Its end is told when nothing flapped for an hour
        self.assertEqual([self.scan() for _ in range(8)], [*[[]] * 5, ["RECOVERED"], [], []])

    def test_a_port_that_flaps_again_beside_one_that_never_stopped(self):
        """swp1 waits for a spare part. swp2 was repaired, flapped again five hours later, and nobody was told, for a day."""
        for flaps in (12, 30):
            with self.subTest(flaps):
                self.scan()
                self.assertEqual(sum([self.scan(swp1=flaps, swp2=flaps), *(self.scan(swp1=flaps) for _ in range(30))], []), ["WARNING" if flaps == 12 else "CRITICAL"])
                self.assertEqual(len(sum((self.scan(swp1=flaps, swp2=flaps) for _ in range(12)), [])), 1)
                self.assertIn("swp2", self.text)
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_a_second_port_is_told_at_once_and_by_name(self):
        self.scan()
        self.assertEqual([self.scan(swp1=30), self.scan(swp1=30, swp2=30), self.scan(swp1=30, swp2=30)], [["CRITICAL"], ["CRITICAL"], []])
        for path in (self.root / "alert-states").iterdir():
            path.unlink()
        # A milder one waits for half an hour, and stands in the message then: it had the first port alone, once more
        self.scan()
        self.assertEqual([self.scan(swp1=30), *(self.scan(swp1=30, swp2=12) for _ in range(4))], [["CRITICAL"], [], [], ["CRITICAL"], []])
        self.assertEqual(self.text, "Interfaces with excessive flaps: swp1: 30; with a warning: swp2: 12")


class LogLineTests(AlertSite):
    OOM = "[CRITICAL] Dec 31 03:41:41 leaf-01 kernel: Out of memory: Killed process {} (switchd)"
    DISK = "[CRITICAL] 2026-12-31T03:50:00.1+00:00 leaf-01 smartd[812]: Device: /dev/sda, FAILED SMART self-check on {}"

    def scan(self, *lines, warnings=0, errors=0, written=(), others=(), slack=True, critical=0, everyday=0):
        (self.root / "monitor-results/log_summary.json").write_text(json.dumps({
            "recent_at": {HOST: list(written)}, **({"everyday": {HOST: {"warning": everyday, "error": 0}}} if everyday else {}),
            "collection_status": "current", "device_counts": {HOST: {"critical": critical or len(lines), "warning": warnings + len(others), "error": errors, "info": 3}},
            "recent_messages": {HOST: [*lines, *others, *["[ERROR] Dec 31 03:00:00 leaf-01 zebra[7]: not installed"] * errors, *["[WARNING] Dec 31 03:00:00 leaf-01 snmpd[1]: x"] * warnings]}}))
        texts, checker = [], self.alerts()
        checker.send_notification = lambda title, message, *_more: slack and (texts.append(f"{title}: {message}") or True)
        checker.check_log_alerts(HOST)
        self.assertFalse(checker.had_error)
        if (self.root / "alert-states" / f"{HOST}_system_logs.known").is_file():
            self.pass_time(HOST, "system_logs", 10)
        return texts

    def test_the_line_stands_in_the_message(self):
        """"Found 1 critical log entries", and nobody was told of a second kind while the first one was in the log."""
        self.assertEqual(self.scan(warnings=2, errors=1), ["System Log Warning: Found 1 error and 2 warning log entries: zebra[7]: not installed, snmpd[1]: x"])
        self.assertEqual(self.scan(self.OOM.format(4242), warnings=2), ["Critical System Logs: Found 1 critical log entries: kernel: Out of memory: Killed process 4242 (switchd)"])
        # The same with another process number, then another line; within half an hour of a message it waits
        same = self.OOM.format(77), self.OOM.format(4242)
        self.assertEqual([self.scan(*same, warnings=2), self.scan(self.DISK.format("swp"), *same), self.scan(self.DISK.format("swp"), *same)], [[], [], [
            "Critical System Logs: Found 3 critical log entries: smartd[812]: Device: /dev/sda, FAILED SMART self-check on swp, kernel: Out of memory: Killed process 4242 (switchd)"]])

    def test_a_server_that_restarts_is_no_message(self):
        """Two lines for each of its bonds, a warning since they are not critical any more: two messages for each switch, as before."""
        bond = ["[WARNING] Dec 31 03:00:00 leaf-01 kernel: bond7: (slave swp7): link status definitely down, disabling slave",
                "[WARNING] Dec 31 03:00:00 leaf-01 kernel: bond7: now running without any active interface!"]
        self.scan()
        self.assertEqual([self.scan(others=bond, everyday=2) for _ in range(3)], [[]] * 3)
        # Beside another warning they are only counted, and what is left when that is over is said
        self.assertEqual(self.scan(others=bond, warnings=1, everyday=2), ["System Log Warning: Found 0 error and 3 warning log entries: snmpd[1]: x"])
        self.assertEqual([text for _ in range(8) for text in self.scan(others=bond, everyday=2)], [
            "System Logs Clear: No critical, error, or warning log entries detected, but 2 of bonds that lost a link, as with a server that restarts"])
        self.assertEqual(self.scan(), [])

    def test_a_line_says_when_it_was_written(self):
        """It stays for three hours, and a message can wait for Slack: "Down" was read as one of now."""
        self.scan()
        at = 1_798_000_000
        self.assertEqual(self.scan(self.OOM.format(4242), written=[at]),
                         [f"Critical System Logs: Found 1 critical log entries: {time.strftime('%H:%M', time.localtime(at))} kernel: Out of memory: Killed process 4242 (switchd)"])

    def test_why_it_broke_stands_before_what_followed(self):
        """switchd was killed, its bonds went down with it: "Out of memory" stood behind "(+8 more)", in no message of the night."""
        link = "[CRITICAL] Dec 31 03:00:0{0} leaf-01 kernel: bond{0}: (slave swp{0}): link status definitely down"
        self.scan()
        self.assertRegex(self.scan(self.OOM.format(4242), *map(link.format, range(1, 9)))[0],
                         r"^Critical System Logs: Found 9 critical log entries: kernel: Out of memory: Killed process 4242 \(switchd\), kernel: bond1: ")

    def test_two_lines_about_one_thing(self):
        """A line of the kernel is in the journal and in its own log, and FRR writes two when a session goes down: they took both places of a message."""
        self.scan()
        dmesg = self.OOM.format(4242).replace("Dec 31 03:41:41 leaf-01 kernel: ", "[86400.12] ")
        self.assertEqual(self.scan(self.OOM.format(4242), dmesg), ["Critical System Logs: Found 2 critical log entries: kernel: Out of memory: Killed process 4242 (switchd)"])
        frr = "[CRITICAL] Dec 31 03:42:0{} leaf-01 bgpd[7]: {}"
        down = [frr.format(0, "%NOTIFICATION: sent to neighbor 10.0.0.1 6/10 (Cease/BFD Down) 0 bytes"), frr.format(0, "%ADJCHANGE: neighbor 10.0.0.1(spine-01) in vrf default Down BFD down initiated")]
        self.pass_time(HOST, "system_logs", 40)
        said = self.scan(self.OOM.format(4242), *down)[0]
        self.assertIn(": bgpd[7]: %ADJCHANGE: neighbor 10.0.0.1(spine-01) in vrf default Down BFD down initiated, kernel: Out of memory", said)
        # Why it does not come back is a line of its own
        refused = frr.format(5, "%NOTIFICATION: received from neighbor 10.0.0.1 2/2 (OPEN Message Error/Bad Peer AS) 2 bytes")
        self.pass_time(HOST, "system_logs", 40)
        self.assertIn(": bgpd[7]: %NOTIFICATION: received from neighbor 10.0.0.1 2/2 (OPEN Message Error/Bad Peer AS)", self.scan(self.OOM.format(4242), *down, refused)[0])

    def test_the_cause_among_lines_that_are_there_once(self):
        """leaf-02 lost its MLAG peer and one firewall as well, once each: of equals the newest stood first, and the cause in no message of 28 hours."""
        after = [f"[CRITICAL] Dec 31 03:41:5{second} leaf-01 {line}" for second, line in enumerate((
            "clagd[9]: Peer link is down; checking if the peer switch is alive.", "bgpd[7]: neighbor peerlink.4094(leaf-02) Down Interface down", "bgpd[7]: neighbor 192.0.2.1(fw-01) Down Interface down"))]
        self.scan()
        self.assertRegex(self.scan(self.OOM.format(4242), *after)[0], r": kernel: Out of memory: Killed process 4242 \(switchd\), clagd\[9\]: Peer link is down")

    def test_a_line_with_other_numbers_is_the_same_line(self):
        """The whole line of the kernel has six, and a power supply says how much it gives: 36 messages a day."""
        killed = "[CRITICAL] Dec 31 03:41:41 leaf-01 kernel: [{0}.42] Out of memory: Killed process {0} (nvued) total-vm:{0}kB, anon-rss:{0}kB, UID:0"
        for line, text in ((killed, "kernel: Out of memory: Killed process 7001 (nvued) total-vm:7001kB, anon-rss:7001kB, UID:0"),
                           ("[CRITICAL] 2026-12-31T03:50:00.1+00:00 leaf-01 smond[912]: PSU1: power consumption exceeded critical threshold: {}W / 1100W",
                            "smond[912]: PSU1: power consumption exceeded critical threshold: 7001W / 1100W")):
            with self.subTest(text):
                self.scan()     # then one every forty minutes, and the report has those of three hours
                self.assertEqual([said for last in range(7001, 7100) for said in self.scan(*(line.format(number) for number in range(max(7001, last - 17), last + 1)
                                                                                            if number % 4 == 1))],
                                 [f"Critical System Logs: Found 1 critical log entries: {text}"])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_what_makes_two_lines_two_things(self):
        """The load of PSU1 was told, and nobody heard of that of PSU2: "PSU#"."""
        for line, same, other in (
                ("smond[912]: {}: power consumption exceeded critical threshold: 1133W / 1100W", (), ("PSU1", "PSU2")),
                ("bgpd[1]: neighbor 10.1.1.1(fw-01) in vrf {} Down", (), ("tenant1", "tenant2")),
                ("bgpd[1]: neighbor {}(ew-p2-leaf-04) Down", (), ("swp1", "swp10", "swp1s0", "swp1s0.4001", "swp1s0.4002", "bond_stor02", "bond_stor03", "10.0.0.1", "10.0.0.2", "fe80::1", "fe80::2")),
                ("bgpd[1]: neighbor swp3({}) Down", (), ("ew-p2-leaf-04", "ew-p2-leaf-05", "ew-p1-leaf-04")),
                ("bridge: {} moves", (), ("c5:d6:e7:00:00:12", "c5:d6:e7:00:00:13", "00:d6:e7:00:0a:c5", "00:d6:e7:00:0a:c6", "vlan4001", "vlan4002")),
                ("kernel: bgpd[{}] general protection fault", ("2232", "99"), ()), ("nvued: {} failed", ("Thread-17", "Thread-201264"), ()),
                ("kernel: fault ip:{} in bgpd", ("55d0c1a2b3c4", "5601c1a2b3c5"), ()), ("kernel: page fault for address: {}", ("0xffffb1c2", "0x10"), ()),
                ("job {} failed", ("550e8400-e29b-41d4-a716-446655440000", "6ba7b810-9dad-11d1-80b4-00c04fd430c8"), ()),
                ("kernel: {} blocked for more than 120 seconds", ("kworker/u16:3", "kworker/u16:11"), ()), ("PSU1: {}W / 1100W", ("1133", "990"), ())):
            with self.subTest(line):
                self.assertLessEqual(len({check_alerts.kind_of_line(line.format(word)) for word in same}), 1)
                self.assertEqual(len({check_alerts.kind_of_line(line.format(word)) for word in other}), len(other))

    def test_a_line_that_was_cut_is_the_same_line(self):
        """The report keeps 200 characters, with longer numbers one more letter of the end is missing: told again each time."""
        line = "[CRITICAL] " + "Dec 31 03:41:41 AMS01-ROW11-RACK42-LEAF-A01 kernel: Out of memory: Killed process {0} (switchd) total-vm:{0}kB, anon-rss:{0}kB, file-rss:{0}kB, shmem-rss:{0}kB, UID:0 pgtables:{0}kB oom_score_adj:0"
        cut = lambda number: line.format(number)[:211]
        self.assertGreater(len({cut(number)[-9:] for number in (99, 123456)}), 1)
        self.scan()
        self.assertEqual([len(self.scan(cut(number))) for number in (99, 123456, 7, 1234567, 88)], [1, 0, 0, 0, 0])

    def test_a_warning_that_comes_and_goes_does_not_hide_another_one(self):
        """A job that fails every few hours was known to come and go, and with it every other warning and error."""
        job = "[WARNING] Dec 31 03:{:02}:00 leaf-01 systemd[1]: port-maint.service: Failed with result 'exit-code'."
        route = "[WARNING] Dec 31 09:00:00 leaf-01 switchd[2211]: ERR route add 10.1.7.0/24 failed: No more resources"
        self.scan()
        sent = [text.partition(":")[0] for turn in range(64) for text in self.scan(others=[job.format(turn % 60)] if turn % 22 < 18 else ())]
        self.assertEqual(sent, ["System Log Warning", "System Logs Clear", "System Log Warning"])
        message = "System Log Warning: Found 0 error and 1 warning log entries: switchd[2211]: ERR route add 10.1.7.0/24 failed: No more resources"
        self.assertEqual(self.scan(others=[route], slack=False), [])        # Slack does not take it: it is sent again
        self.assertEqual(self.scan(others=[route]), [message])
        # The job beside it, alone and back again: all of it was told
        self.assertEqual([self.scan(others=others) for others in ([route, job.format(1)], [job.format(2)], (), [job.format(3)])], [[]] * 4)

    def test_a_critical_line_that_is_written_again_is_told_again(self):
        """The kernel killed switchd every 3 h 40 min: from the third time on it was something that comes and goes."""
        def written(age):       # so many scans ago; the report has it for three hours
            return self.scan(self.OOM.format(4242), written=[time.time() - 600 * age - 60])
        self.scan()
        sent = [(turn, text.partition(":")[0]) for turn in range(88) for text in (written(turn % 22) if turn % 22 < 18 else self.scan())]
        self.assertEqual([turn for turn, title in sent if title == "Critical System Logs"], [0, 22, 44, 66])
        # One that others pushed out of the report for a scan was not written again
        self.assertEqual([len(written(age) if age != 5 else self.scan()) for age in range(9)], [1, *[0] * 8])

    def test_what_others_pushed_out_of_the_report_did_not_happen_again(self):
        """Thirty sessions of a leaf that go down all night: the report has room for twenty of them, and each of the other ten was told when it was back."""
        down = "[CRITICAL] Dec 31 03:41:41 leaf-01 bgpd[7]: %ADJCHANGE: neighbor swp{0}(spine-{0}) in vrf default Down Hold Timer Expired"
        self.scan()
        sent = []
        for turn in range(60):
            newest = [(turn * 7 + number) % 30 + 1 for number in range(20)]
            sent += [turn] * len(self.scan(*(down.format(swp) for swp in newest), critical=30, written=[time.time() - 25 * (20 - number) for number in range(20)]))
        self.assertLess(len(sent), 5, sent)

    def test_a_line_that_is_written_again_while_the_switch_is_not_read_is_told(self):
        """The last look had it and so has this one: for NFA it had never been away."""
        for hours, told in ((2, 0), (4, 1)):      # the report keeps a line for three
            with self.subTest(hours=hours):
                self.scan()
                written = [time.time() - 60]
                self.assertEqual([len(self.scan(self.OOM.format(4242), written=written)) for _ in range(3)], [1, 0, 0])
                self.pass_time(HOST, "system_logs", 60 * hours)
                self.assertEqual([len(self.scan(self.OOM.format(77), written=[time.time() - 600])) for _ in range(3)], [told, 0, 0])
                # Read again after another four hours without a new line, which another one has kept in the report
                self.pass_time(HOST, "system_logs", 240)
                self.assertEqual(self.scan(self.OOM.format(77), written=[time.time() - 60 * 300]), [])
                for state in (self.root / "alert-states").iterdir():
                    state.unlink()

    def test_one_that_comes_and_goes_is_told_once(self):
        for lines, warnings, title in (([self.OOM.format(1)], 0, "Critical System Logs"), ([], 1, "System Log Warning")):
            with self.subTest(title):
                self.scan()
                sent = [text for turn in range(72) for text in (self.scan() if turn % 2 else self.scan(*lines, warnings=warnings))]
                self.assertEqual([text.partition(":")[0] for text in sent], [title])
                self.assertEqual([text for _ in range(8) for text in self.scan()], ["System Logs Clear: No critical, error, or warning log entries detected"])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()


class BgpWarningTests(AlertSite):
    def test_a_warning_names_its_neighbors(self):
        """"Processed BGP analysis reports that a neighbor is in a warning state", of a switch with 34 of them."""
        rows = [{"neighbor_name": "old-fw(swp9)", "interface": "swp9", "state": "idle", "admin_down": True, "address_family": family} for family in ("IPv4 Unicast", "L2VPN EVPN")]
        rows += [{"neighbor_name": "spine-01(swp1)", "interface": "swp1", "state": "established", "neighbor_issues": ["high_queue"], "in_queue": 0, "out_queue": 1200},
                 {"neighbor_name": "192.0.2.9", "state": "established", "neighbor_issues": ["low_prefixes"], "prefixes_received": 2, "vrf": "red"},
                 {"neighbor_name": "spine-02(swp2)", "state": "established", "neighbor_issues": [], "prefixes_received": 80}]
        self.bgp_history(rows)
        checker = self.alerts()
        checker._load_bgp_current_stats()
        self.assertEqual(checker._bgp_neighbors_text(HOST, "WARNING"), f"Neighbors of {HOST} with a warning: old-fw (swp9): administratively shut down; "
                         "spine-01 (swp1): 1200 messages in its queue; 192.0.2.9 (VRF red): only 2 prefixes")


class ReachabilityTests(AlertSite):
    def test_legacy_outage_without_receipt_announces_current_status_once(self):
        for key, device, state, title in (
                ("reachability", HOST, "CRITICAL", "Device Reachability Status"),
                ("availability", "_fabric", "OUTAGE", "Fabric Availability Status")):
            with self.subTest(key=key):
                self.sent.clear()
                self.alerts().set_alert_state(device, key, state)
                self.age_delivery(device, key, 60)
                self.alerts()._check_access_recovery(device, key, "Recovered", "Available.")
                self.assertEqual(self.sent, [])
                self.age_delivery(device, key, 2400)
                failed = self.alerts()
                failed.send_notification = lambda *args: False
                self.assertFalse(failed._check_access_recovery(
                    device, key, "Recovered", "Available."))
                failed._clear_alert_attempt(device, key)
                for _ in range(2):
                    self.alerts()._check_access_recovery(device, key, "Recovered", "Available.")
                self.assertEqual(self.sent, [("INFO", title, device)])
                self.assertEqual(self.alerts().get_alert_state(device, key), "OK")

    def test_legacy_muted_outages_require_one_confirmation(self):
        for key, device, state in (("availability", "_fabric", "OUTAGE"),
                                   ("reachability", "leaf-b", "CRITICAL")):
            with self.subTest(key=key):
                a = self.alerts()
                a.set_alert_state(device, key, state)
                self.age_delivery(device, key, 1)
                self.assertEqual(a.get_alert_state(device, key), "UNKNOWN")
                self.assertTrue(a.should_send_alert(device, key, state))
                self.assertTrue(a.record_alert_delivery(device, key, state))
                self.assertFalse(self.alerts().should_send_alert(device, key, state))

    def test_an_outage_that_comes_and_goes_is_told_once(self):
        """A switch that answered in every second scan sent 72 messages a day."""
        for key, device in (("availability", "_fabric"), ("reachability", "leaf-b")):
            with self.subTest(key=key):
                self.sent.clear()
                def poll(down):
                    a = self.alerts()
                    a.get_inventory_devices = lambda: ["leaf-a", "leaf-b"]
                    statuses = {"leaf-a": "successful", "leaf-b": "successful"}
                    if down:
                        statuses["leaf-b"] = "unreachable"
                        if key == "availability":
                            statuses["leaf-a"] = "unreachable"
                    a.get_asset_stats = lambda _: {
                        "successful": list(statuses.values()).count("successful"),
                        "statuses": statuses,
                    }
                    self.assertTrue(a.check_fabric_availability())
                    a.check_device_reachability_alerts(list(statuses))
                poll(False)
                poll(True)
                poll(False)
                self.assertEqual(self.alerts().get_alert_state(device, key), "OK")
                for down in (True, True, False, True, False):
                    self.age_delivery(device, key, 3600)
                    poll(down)
                self.assertEqual([row[0] for row in self.sent], ["CRITICAL"])
                # Its end is told when it has stayed away for an hour
                self.pass_time(device, key, 61)
                poll(False)
                self.assertEqual([row[0] for row in self.sent], ["CRITICAL", "RECOVERED"])
                # It is known to come and go for some hours: its return is told, and its end waits again
                for down in (True, False, True, False):
                    self.age_delivery(device, key, 3600)
                    poll(down)
                self.assertEqual([row[0] for row in self.sent], ["CRITICAL", "RECOVERED", "CRITICAL"])
                # After an hour (and ten minutes) in which it answered it is another one, though the end of the last was not told
                self.age_known(device, key, 71)
                poll(True)
                self.assertEqual([row[0] for row in self.sent], ["CRITICAL", "RECOVERED", "CRITICAL", "CRITICAL"])
                # The next day it is one like any other: its end is told at once
                self.pass_time(device, key, 24 * 60)
                poll(True)
                poll(False)
                self.assertEqual(self.sent[-1][0], "RECOVERED")

    def run_check(self, statuses):
        alerts = self.alerts()
        alerts.get_asset_stats = lambda devices: {
            "successful": sum(1 for status in statuses.values() if status == "successful"),
            "statuses": statuses,
        }
        alerts.check_device_reachability_alerts(sorted(statuses))

    def test_one_unreachable_device_is_reported_and_recovers(self):
        self.run_check({"leaf-01": "successful", "leaf-02": "successful"})
        self.assertEqual(self.sent, [])                      # baseline
        self.run_check({"leaf-01": "successful", "leaf-02": "unreachable"})
        self.assertEqual(self.sent, [("CRITICAL", "Device Unreachable", "leaf-02")])
        self.run_check({"leaf-01": "successful", "leaf-02": "unreachable"})
        self.assertEqual(len(self.sent), 1)                  # not repeated
        self.age_delivery("leaf-02", "reachability", 3600)
        self.run_check({"leaf-01": "successful", "leaf-02": "successful"})
        self.assertEqual(self.sent[-1], ("RECOVERED", "Device Reachable Again", "leaf-02"))

    def test_a_switch_that_its_neighbors_still_see_is_told_so(self):
        """Only its management link had failed: the message sent somebody to the rack to look for its power."""
        alerts = self.alerts()
        alerts.script_dir, texts = self.root / "nfa", []
        (alerts.script_dir / "lldp-results").mkdir(parents=True)
        (alerts.script_dir / "assets.ini").write_text("x")
        alerts.get_asset_stats = lambda _: {"successful": 1, "statuses": {"leaf-01": "successful", "leaf-02": "unreachable", "leaf-03": "unreachable"}}
        alerts.send_stateful_notification = lambda title, text, *rest, **more: texts.append((rest[1], text))
        alerts.should_send_alert = lambda *_args, **_more: True
        (alerts.script_dir / "lldp-results" / "lldp_neighbors.json").write_text(json.dumps({
            "neighbors": {"leaf-01": {"swp1": {"device": "leaf-02", "port": "swp1"}}}, "ports": {"leaf-01": {"swp1": {"oper": "UP"}}}}))
        alerts.check_device_reachability_alerts(["leaf-01", "leaf-02", "leaf-03"])
        plain = "The device did not answer the last asset collection (ping or SSH failed)."
        self.assertEqual(texts, [("leaf-02", plain + " Its neighbors still see it over LLDP: check its management port and its login."), ("leaf-03", plain)])

    def test_a_total_outage_is_left_to_the_fabric_alert(self):
        self.run_check({"leaf-01": "unreachable", "leaf-02": "unreachable"})
        self.assertEqual(self.sent, [])

    def test_first_failed_contact_is_distinct_from_no_evidence(self):
        names = ["leaf-a", "leaf-b"]
        (self.root / "devices.yaml").write_text(
            "devices: {192.0.2.1: leaf-a, 192.0.2.2: leaf-b}\n")
        def poll(status):
            (self.root / "assets.ini").write_text(
                time.strftime("Created on %Y-%m-%d %H-%M-%S\n")
                + "DEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME STATUS LAST-SEEN\n"
                + "leaf-a 192.0.2.1 aa ss switch v1 3d OK 2026-01-01_12:00:00\n"
                + "leaf-b No-Info No-Info No-Info No-Info No-Info No-Info " + status + "\n")
            self.alerts().check_device_reachability_alerts(names)
        poll("NO-INFO Never")
        poll("NO-INFO Never")
        self.assertEqual(self.sent, [("WARNING", "Initial Device Connection Failed", "leaf-b")])
        self.age_delivery("leaf-b", "reachability", 3600)
        poll("OK 2026-01-01_12:00:00")
        self.assertEqual(self.sent[-1], ("RECOVERED", "Device Connected", "leaf-b"))

    def test_unknown_evidence_changes_nothing(self):
        self.run_check({"leaf-01": "successful", "leaf-02": "unknown"})
        self.assertEqual(self.sent, [])


class SecretAndStateTests(unittest.TestCase):
    SOURCE = (SCRIPT_DIR / "check_alerts.py").read_text(encoding="utf-8")

    def test_a_send_failure_does_not_print_the_webhook(self):
        self.assertIn('print(f"❌ Slack notification error: {type(e).__name__}")', self.SOURCE)
        self.assertNotIn('print(f"❌ Slack notification error: {e}")', self.SOURCE)

    def test_an_unreadable_component_state_does_not_end_the_check_for_good(self):
        start = self.SOURCE.index("def check_component_alert(")
        body = self.SOURCE[start:self.SOURCE.index("def check_system_alerts(", start)]
        self.assertIn("previous, failed = 'UNKNOWN', set()", body)


class SlackLinkTests(AlertSite):
    """What the Slack message links to; nothing leaves the test."""

    def payload(self, device, action=0, server_url="https://nfa.example/"):
        from unittest import mock
        posted = []

        def post(url, json=None, timeout=None):
            posted.append(json)
            return mock.Mock(status_code=200)

        instance = check_alerts.NFAAlerts(self.root)
        instance.config.setdefault("notifications", {})["server_url"] = server_url
        with mock.patch.object(check_alerts.requests, "post", post):
            self.assertTrue(instance.send_slack_message(
                "title", "text", "#FF0000", device, "2026-01-01 00:00:00",
                {"webhook": "https://hooks.invalid/x"}))
        return posted[0]["attachments"][0]["actions"][action] if server_url else posted[0]

    def test_without_an_address_there_is_no_link(self):
        for server_url in ("", None):
            for device in ("leaf-01", "Network Summary"):
                message = self.payload(device, server_url=server_url)
                self.assertEqual(message["attachments"][0]["actions"], [])
                self.assertNotIn("|View", json.dumps(message))
        self.assertIn("            if server_url:\n                message += ", Path(check_alerts.__file__).read_text(encoding="utf-8"))

    def test_a_device_alert_links_to_its_device_page(self):
        action = self.payload("leaf-01(a)")
        self.assertEqual(action["text"], "View Details")
        self.assertEqual(action["url"], "https://nfa.example/device.html?device=leaf-01%28a%29")

    def test_a_device_alert_links_to_the_device_on_the_map(self):
        # The device page is for admins only; the map is not.
        action = self.payload("leaf-01(a)", action=1)
        self.assertEqual(action["text"], "Show on Map")
        self.assertEqual(action["url"], "https://nfa.example/topology/v3.html?device=leaf-01%28a%29")
        with self.assertRaises(IndexError):
            self.payload("Network Summary", action=1)

    def test_the_summary_links_to_the_dashboard_not_to_a_device(self):
        # "_fabric" is the name fabric-wide alerts (routes, availability,
        # configuration changes) are sent under.
        for name in ("Network Summary", "_fabric"):
            with self.subTest(name=name):
                self.assertEqual(self.payload(name), {
                    "type": "button", "text": "View Dashboard",
                    "url": "https://nfa.example"})

    def test_the_name_of_a_fabric_wide_alert_is_not_shown(self):
        for name, shown in (("_fabric", "Fabric"), ("leaf-01", "leaf-01"), ("53 switches", "53 switches")):
            self.assertEqual(self.payload(name, server_url="")["attachments"][0]["fields"][0], {"title": "Device", "value": shown, "short": True})

    def test_the_summary_text_uses_the_slack_link_syntax(self):
        source = Path(check_alerts.__file__).read_text(encoding="utf-8")
        self.assertIn("<{server_url}|View Full Dashboard>", source)
        self.assertNotIn("[View Full Dashboard]({server_url})", source)


class TelemetryAlertLabelTests(unittest.TestCase):
    """telemetry/config: Alertmanager groups on labels the rules really carry."""

    def test_grouping_and_inhibition_use_the_metric_labels(self):
        import re
        import yaml
        config = Path(__file__).resolve().parents[1] / "telemetry" / "config"
        manager = yaml.safe_load((config / "alertmanager.yaml").read_text(encoding="utf-8"))
        rules = (config / "alert_rules.yaml").read_text(encoding="utf-8")
        carried = set(re.findall(r"\$labels\.(\w+)", rules)) | {"alertname", "severity"}
        used = set(manager["route"]["group_by"])
        for rule in manager["inhibit_rules"]:
            used.update(rule["equal"])
        # "device" is on no metric: a label missing on both sides counts as
        # equal, so the same port of every switch fell into one group.
        self.assertEqual(used - carried, set())
        self.assertIn("net_host_name", manager["route"]["group_by"])


class SlackKeepsTheScanWaitingTests(AlertSite):
    """A failed spine makes an alert for each of hundreds of switches.

    Each waited ten seconds for a Slack that could not be reached, and the next
    scan waited for all of them.
    """

    DEVICES = [f"leaf-{number:03d}" for number in range(300)]

    def outage(self, answer):
        """One run in which every switch lost a neighbor; returns its requests."""
        clock, requested, self.paused = [1000.0], [], []

        def post(url, json, timeout):
            requested.append(json["attachments"][0]["fields"][0]["value"])
            result = answer(len(requested))
            if result is None:
                clock[0] += timeout
                raise check_alerts.requests.exceptions.ConnectTimeout()
            status, headers = result
            return SimpleNamespace(status_code=status, headers=headers)

        def pause(seconds):
            self.paused.append(seconds)
            clock[0] += seconds

        checker = check_alerts.NFAAlerts(self.root)
        with mock.patch.object(check_alerts.requests, "post", post), \
                mock.patch.object(check_alerts.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(check_alerts.time, "sleep", pause), \
                mock.patch("builtins.print"):
            for device in self.DEVICES:
                if checker.should_send_alert(device, "bgp_neighbors", "CRITICAL"):
                    checker.send_stateful_notification(
                        "BGP Neighbors Down", "text", "CRITICAL", device,
                        "bgp_neighbors", "CRITICAL")
        self.waited = clock[0] - 1000
        return requested

    def delivered(self):
        return {path.name[:-len("_bgp_neighbors.state")]
                for path in (self.root / "alert-states").glob("*_bgp_neighbors.state")}

    def test_slack_that_cannot_be_reached_costs_a_minute(self):
        self.assertEqual(self.DEVICES[:6], self.outage(lambda count: None))
        self.assertEqual(60, self.waited)
        self.assertEqual(set(), self.delivered())
        # Only what was tried has to sit out the time before the next attempt.
        self.assertEqual(self.DEVICES[6:], self.outage(lambda count: (200, {})))
        for marker in (self.root / "alert-states").glob("*.attempt"):
            marker.write_text(str(time.time() - 600))
        self.assertEqual(self.DEVICES[:6], self.outage(lambda count: (200, {})))
        self.assertEqual(set(self.DEVICES), self.delivered())

    def test_one_failed_request_does_not_hold_back_the_others(self):
        requested = self.outage(lambda count: None if count == 1 else (200, {}))
        self.assertEqual(self.DEVICES, requested)
        self.assertEqual(set(self.DEVICES[1:]), self.delivered())

    def test_a_message_is_sent_again_after_the_pause_slack_asks_for(self):
        requested = self.outage(
            lambda count: (429, {"Retry-After": "3"}) if count == 2 else (200, {}))
        self.assertEqual([3], self.paused)
        self.assertEqual(self.DEVICES[1:2] * 2, requested[1:3])
        self.assertEqual(set(self.DEVICES), self.delivered())

    def test_nothing_is_sent_during_a_pause_longer_than_the_run_can_wait(self):
        for headers in ({"Retry-After": "300"}, {"Retry-After": "61"}):
            with self.subTest(headers):
                self.assertEqual(1, len(self.outage(lambda count: (429, headers))))
                self.assertEqual([], self.paused)
        self.assertEqual(set(), self.delivered())

    def test_a_refusal_without_a_time_is_no_reason_to_try_at_once(self):
        for headers in ({}, {"Retry-After": "Mon, 28 Dec 2026 11:00:00 GMT"}):
            with self.subTest(headers):
                requested = self.outage(lambda count: (429, headers))
                self.assertEqual(7, len(requested))
                self.assertEqual([10] * 6, self.paused)


class SummaryTimeTests(AlertSite):
    def test_the_times_of_the_summary_as_people_write_them(self):
        """17:00 without quotation marks is the number 1020 for YAML: that summary never came."""
        import datetime

        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 30, *at)
        for written, at, due in (
                ('["09:00", "17:00"]', (17, 5), "17:00"), ("[09:00, 17:00]", (17, 5), "17:00"),
                ("[09:00, 17:00]", (16, 59), "09:00"), ("[8:30, '9:15']", (9, 20), "09:15"), ("[8:30, '9:15']", (9, 10), "08:30"),
                ("17:00", (17, 0), "17:00"), ("'09:00'", (12, 0), "09:00"), ("[12:30:00, noon, 7.5, true]", (23, 59), None),
                ("[00:10]", (0, 10), "00:10"), ("[]", (9, 0), "09:00"), ("[17:00]", (8, 0), None),
                ("[9, 17]", (0, 30), None), ("[9, 17]", (16, 0), "09:00"), ("[09, 17]", (17, 0), "17:00"), ("[45, 0900]", (23, 59), None)):
            with self.subTest(written, at=at):
                (self.root / "notifications.yaml").write_text(CONFIG + f"alert_strategy:\n  summary_times: {written}\n")
                with mock.patch.object(check_alerts.datetime, "datetime", Clock):
                    slot = self.alerts().due_summary_slot()
                self.assertEqual(slot, due and f"2026-12-30 {due}")


class HandWrittenSettingsTests(AlertSite):
    STEPS = {"summary": "send_summary_alert", "change_only": "check_changes_only", "immediate": "check_immediate_alerts"}

    def test_the_mode_as_people_write_it(self):
        """The mode "Summary" was none: not one alert came, and only the log of the scan said so."""
        import contextlib
        import io
        import os
        import re
        setup = (SCRIPT_DIR.parent / "html/setup-api.sh").read_text(encoding="utf-8")
        page = setup[setup.index("if action == 'get-notifications':"):setup.index("# ─── Action: Write notifications.yaml")]
        for written, mode in (("Summary", "summary"), ("' summary '", "summary"), ("", "summary"), ("IMMEDIATE", "immediate"),
                              ("change-only", "change_only"), ("Change only", "change_only"), ("daily", None)):
            with self.subTest(written):
                text = CONFIG + f"alert_strategy:\n  mode: {written}\n"
                (self.root / "notifications.yaml").write_text(text)
                alerts, ran = self.alerts(), []
                for name in self.STEPS.values():
                    setattr(alerts, name, lambda devices, name=name: ran.append(name) or True)
                with mock.patch.multiple(alerts, monitor_is_stale=lambda: False, load_run_manifest=lambda: {"device_count": 1},
                                         get_inventory_devices=lambda: [HOST], check_always_immediate_alerts=lambda devices: None):
                    self.assertEqual(alerts.check_all_devices(), mode is not None)
                self.assertEqual(ran, [self.STEPS[mode]] if mode else [])
                shown = io.StringIO()
                with contextlib.redirect_stdout(shown), self.assertRaises(SystemExit):
                    exec(page, {"action": "get-notifications", "nfa_dir": str(self.root), "os": os, "re": re, "sys": sys, "json": json,
                                "service_safe_read": lambda path: {"success": True, "exists": True, "content": text, "revision": "1"}})
                self.assertEqual(json.loads(shown.getvalue())["notifications"]["mode"], mode or written)
                with contextlib.nullcontext() if mode else self.assertRaisesRegex(backup_import.BackupImportError, "mode"):
                    self.backup_takes(text)

    def test_an_address_without_http_is_an_address(self):
        for written, address in (("nfa.example.com", "http://nfa.example.com"), ("192.0.2.5:8090", "http://192.0.2.5:8090"),
                                 ("https://nfa.example.com/", "https://nfa.example.com/"), ('""', ""), ("", None),
                                 # The one the file comes with, and what Setup saved when it was opened through an SSH tunnel: no address for anybody else
                                 ("http://100.64.1.1", ""), ("http://100.64.1.10", "http://100.64.1.10"),
                                 ("http://localhost:8080", ""), ("http://127.0.0.1", ""), ('"http://[::1]:8080/"', ""), ("localhost:8080", ""),
                                 ("http://localhost.example.com", "http://localhost.example.com")):
            with self.subTest(written):
                text = CONFIG.replace("  slack:", f"  server_url: {written}\n  slack:")
                (self.root / "notifications.yaml").write_text(text)
                self.assertEqual(self.alerts().config["notifications"]["server_url"], address)
                self.assertTrue(self.backup_takes(text))

    @staticmethod
    def backup_takes(text):
        text = text.replace("hooks.example.invalid", "hooks.slack.com")
        return backup_import.validate_config_for_bundle("notifications.yaml", text.encode(), nfa_dir=str(SCRIPT_DIR))

    def test_a_backup_takes_what_the_alerts_take(self):
        """Setup made no backup at all: "Bundle failed: thresholds must be a mapping", and not of which file."""
        for text in ("thresholds:\nalert_types:\n", "notifications:\n  enabled:\n  slack:\n", "thresholds:\n  hardware:\n  network:\n    bgp_down_minutes:\n",
                     "alert_strategy:\nfrequency:\n  min_interval_minutes:\n", 'alert_strategy:\n  mode: ""\nfrequency:\n  min_interval_minutes: "30"\n',
                     'thresholds:\n  hardware:\n    cpu_temp_critical: "85"\nnotifications:\n  server_url: HTTP://nfa.example.com\n'):
            with self.subTest(text):
                self.assertTrue(self.backup_takes(text))
        for text, problem in (("thresholds: high\n", "notifications.yaml: thresholds must be a mapping"),
                              ("notifications:\n  server_url: ftp://nfa.example.com\n", "notifications.yaml: .*http"),
                              ("notifications:\n  server_url: nfa example\n", "notifications.yaml: .*http"),
                              ('thresholds:\n  hardware:\n    cpu_temp_critical: "8 5"\n', "must be a number"),
                              ('thresholds:\n  hardware:\n    cpu_temp_critical: "900"\n', "between")):
            with self.subTest(text), self.assertRaisesRegex(backup_import.BackupImportError, problem):
                self.backup_takes(text)


if __name__ == "__main__":
    unittest.main()
