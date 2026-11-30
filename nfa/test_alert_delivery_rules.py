#!/usr/bin/env python3
"""When an alert is sent, repeated or held back.

Each case was seen by running the alert logic over two collection cycles of a
live, unstable fabric with the sender replaced: the summary went out on every
cycle, "BGP Neighbors Down" never cleared, the first enabled run sent hundreds
of "recovered" messages, and one unreachable switch sent nothing at all.
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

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

    def bgp_history(self, neighbors, **stats):
        payload = {"current_bgp_stats": {HOST: {
            "data_status": "current", "neighbors": neighbors,
            "critical_neighbors": 0, "warning_neighbors": 0, "down_neighbors": 0,
            **stats,
        }}, "flap_events": {}, "update_storms": {}}
        (self.root / "monitor-results" / "bgp_history.json").write_text(json.dumps(payload))


class BaselineTests(AlertSite):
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
        self.assertIn("int(log_stats['errors'] > 0)", signature)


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
    def test_a_session_that_only_flapped_is_not_a_neighbor_down(self):
        # The analyzer grades it critical; that is the flap alert's business.
        self.bgp_history([neighbor(flaps_1h=4), neighbor()], critical_neighbors=1)
        self.assertEqual(self.alerts().get_device_bgp_status(HOST), "established")

    def test_a_neighbor_down_past_the_threshold_is_critical(self):
        self.bgp_history([neighbor("idle"), neighbor(flaps_1h=4)],
                         critical_neighbors=2, down_neighbors=1)
        self.assertEqual(self.alerts().get_device_bgp_status(HOST), "critical")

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


class FlapBypassTests(AlertSite):
    def flaps(self, count):
        payload = {"current_bgp_stats": {HOST: {"data_status": "current", "neighbors": []}},
                   "flap_events": {HOST: [{"ts": time.time() - 60, "vrf": "default",
                                           "neighbor": "swp1", "count": count}]} if count else {},
                   "update_storms": {}}
        (self.root / "monitor-results" / "bgp_history.json").write_text(json.dumps(payload))

    def bypass(self):
        self.alerts()._check_bgp_session_flaps_alert(HOST, critical_only=True)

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


class ReachabilityTests(AlertSite):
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

    def test_a_total_outage_is_left_to_the_fabric_alert(self):
        self.run_check({"leaf-01": "unreachable", "leaf-02": "unreachable"})
        self.assertEqual(self.sent, [])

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

    def payload(self, device):
        from unittest import mock
        posted = []

        def post(url, json=None, timeout=None):
            posted.append(json)
            return mock.Mock(status_code=200)

        instance = check_alerts.NFAAlerts(self.root)
        instance.config.setdefault("notifications", {})["server_url"] = "https://nfa.example/"
        with mock.patch.object(check_alerts.requests, "post", post):
            self.assertTrue(instance.send_slack_message(
                "title", "text", "#FF0000", device, "2026-01-01 00:00:00",
                {"webhook": "https://hooks.invalid/x"}))
        return posted[0]["attachments"][0]["actions"][0]

    def test_a_device_alert_links_to_its_device_page(self):
        action = self.payload("leaf-01(a)")
        self.assertEqual(action["text"], "View Details")
        self.assertEqual(action["url"], "https://nfa.example/device.html?device=leaf-01%28a%29")

    def test_the_summary_links_to_the_dashboard_not_to_a_device(self):
        # "_fabric" is the name fabric-wide alerts (routes, availability,
        # configuration changes) are sent under.
        for name in ("Network Summary", "_fabric"):
            with self.subTest(name=name):
                self.assertEqual(self.payload(name), {
                    "type": "button", "text": "View Dashboard",
                    "url": "https://nfa.example"})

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


if __name__ == "__main__":
    unittest.main()
