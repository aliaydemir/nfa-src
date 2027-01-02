#!/usr/bin/env python3
"""Fabric-wide stateful alerts for the local analyzers
(config-drift / routes / fabric-check) and their AI-context wiring."""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import check_alerts


def _checker(tmp):
    checker = object.__new__(check_alerts.NFAAlerts)
    checker.monitor_results = Path(tmp)
    checker.state_dir = Path(tmp) / "alert-states"
    checker.state_dir.mkdir(exist_ok=True)
    checker.had_error = False
    checker.config = {"frequency": {"send_recovery": True}}
    return checker


def _write_summary(tmp, name, payload):
    summary_dir = Path(tmp) / "summary"
    summary_dir.mkdir(exist_ok=True)
    (summary_dir / name).write_text(
        json.dumps({"collection_status": "current", **payload}), encoding="utf-8")


class LocalAnalyzerAlertTests(unittest.TestCase):
    def _run(self, checker, method, *, state="UNKNOWN", should_send=True):
        sent = {}

        def capture(title, message, severity, device, key, new_state, after=None):
            sent.update(title=title, message=message, severity=severity,
                        device=device, key=key, state=new_state)
            return True

        recorded = {}

        def record(device, key, new_state):
            recorded.update(device=device, key=key, state=new_state)
            return True

        with (
            # Fabric Check has a second one, for what the switches do otherwise than their configuration
            mock.patch.object(checker, "get_alert_state", create=True,
                              side_effect=lambda _device, key: "UNKNOWN" if key == "fabric_switches" else state),
            mock.patch.object(checker, "should_send_alert",
                              create=True, return_value=should_send),
            mock.patch.object(checker, "send_stateful_notification",
                              create=True, side_effect=capture),
            mock.patch.object(checker, "record_state_without_delivery",
                              create=True, side_effect=record),
        ):
            result = method()
        return result, sent, recorded

    def test_unrelated_coverage_change_does_not_repeat_delivered_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = _checker(tmp)
            for domain, method, state, sample in (
                    ("routes", checker.check_routes_alerts, "CRITICAL:1:0:0",
                     {"route_drops_open": 1, "devices_stale": 1}),
                    ("config-drift", checker.check_config_drift_alerts, "WARNING:1:0",
                     {"changed_24h": 1, "devices_missing": 1})):
                _write_summary(tmp, domain + "-summary.json",
                               dict(sample, latest_event_id="batch"))
                ok, sent, _ = self._run(checker, method, state=state + ":batch")
                self.assertTrue(ok)
                self.assertFalse(sent)
                ok, sent, _ = self._run(checker, method, state=state + ":older")
                self.assertTrue(sent)

    def test_route_drops_alert_critical(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_summary(tmp, "routes-summary.json", {
                "route_drops_open": 2, "vrfs_disappeared_open": 1,
                "devices_stale": 0, "total_routes": 60973,
                "open_losses": [{"device": "leaf-01", "vrf": "red", "kind": "bgp-lost"},
                                {"device": "leaf-02", "vrf": "default", "kind": "route-drop"},
                                *({"device": f"leaf-{number}", "vrf": "blue", "kind": "vrf-disappeared"} for number in range(1, 6))],
            })
            checker = _checker(tmp)
            ok, sent, _ = self._run(checker, checker.check_routes_alerts)
            self.assertTrue(ok)
            self.assertEqual(sent["severity"], "CRITICAL")
            self.assertEqual(sent["key"], "routes")
            self.assertIn("1 VRF without its BGP routes (leaf-01 red); 5 VRFs disappeared (leaf-1 blue, leaf-2 blue, "
                          "leaf-3 blue (+2 more)); 1 route table shrank within 24h (leaf-02 default); stale", sent["message"])

    def test_route_ok_first_run_baselines_silently(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_summary(tmp, "routes-summary.json", {
                "route_drops_24h": 3, "route_drops_open": 0, "vrfs_disappeared_open": 0,
                "devices_stale": 0, "total_routes": 100,
            })
            checker = _checker(tmp)
            ok, sent, recorded = self._run(
                checker, checker.check_routes_alerts, state="UNKNOWN")
            self.assertTrue(ok)
            self.assertEqual(sent, {})
            self.assertEqual(recorded["key"], "routes")

    def test_config_drift_alert_warns_and_never_sends_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_summary(tmp, "config-drift-summary.json", {
                "changed_24h": 3, "devices_missing": 1,
            })
            checker = _checker(tmp)
            ok, sent, _ = self._run(checker, checker.check_config_drift_alerts)
            self.assertTrue(ok)
            self.assertEqual(sent["severity"], "WARNING")
            self.assertIn("Configuration changed on 3 device(s)",
                          sent["message"])

            _write_summary(tmp, "config-drift-summary.json", {
                "changed_24h": 0, "devices_missing": 0,
            })
            ok, sent, recorded = self._run(
                checker, checker.check_config_drift_alerts, state="WARNING:3:1")
            self.assertTrue(ok)
            self.assertEqual(sent, {}, "config drift must not send recovery")
            self.assertEqual(recorded["key"], "config_drift")

    def test_fabric_check_severity_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_summary(tmp, "fabric-check-summary.json", {
                "mtu_mismatches": 0, "speed_mismatches": 0,
                "fec_mismatches": 1, "autoneg_mismatches": 0,
                "config_mtu_mismatches": 2,
            })
            checker = _checker(tmp)
            ok, sent, _ = self._run(checker, checker.check_fabric_check_alerts)
            self.assertTrue(ok)
            self.assertEqual(sent["severity"], "CRITICAL")
            self.assertTrue(sent["message"].startswith("1 FEC mismatch; 2 ports with another MTU than configured. See "), sent["message"])

            _write_summary(tmp, "fabric-check-summary.json", {
                "mtu_mismatches": 0, "speed_mismatches": 0,
                "fec_mismatches": 0, "autoneg_mismatches": 1,
                "config_mtu_mismatches": 0,
            })
            ok, sent, _ = self._run(checker, checker.check_fabric_check_alerts)
            self.assertTrue(ok)
            self.assertEqual(sent["severity"], "WARNING")

    def test_fabric_check_identity_moves_with_the_fault(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = _checker(tmp)
            states = []
            for port in ("swp1", "swp2", "swp2"):
                _write_summary(tmp, "fabric-check-summary.json", {
                    "mtu_mismatches": 1, "open_checks": [
                        ["mtu-mismatch", [["leaf", port], ["spine", port]]]]})
                ok, sent, _ = self._run(checker, checker.check_fabric_check_alerts)
                self.assertTrue(ok)
                self.assertIn("leaf/" + port, sent["message"])
                states.append(sent["state"])
            self.assertNotEqual(states[0], states[1])
            self.assertEqual(states[1], states[2])

    def test_partial_warning_does_not_downgrade_unverified_critical_mtu(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = _checker(tmp)
            _write_summary(tmp, "fabric-check-summary.json", {
                "collection_status": "partial", "config_mtu_mismatches": 1,
                "unverified_checks": 1, "open_checks": [
                    ["mtu-mismatch", [["leaf", "swp1"], ["spine", "swp1"]]],
                    ["config-mtu-mismatch", [["leaf", "swp2"]]]]})
            ok, sent, _ = self._run(checker, checker.check_fabric_check_alerts,
                                     state="CRITICAL:1:0:0:0:0")
            self.assertTrue(ok)
            self.assertEqual(sent["severity"], "CRITICAL")
            self.assertIn("await recheck", sent["message"])

    def test_retired_fabric_check_closes_without_claiming_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = _checker(tmp)
            _write_summary(tmp, "fabric-check-summary.json", {"checks_retired": True})
            ok, sent, recorded = self._run(
                checker, checker.check_fabric_check_alerts, state="CRITICAL:1:0:0:0:0")
            self.assertTrue(ok)
            self.assertFalse(sent)
            self.assertTrue(recorded["state"].startswith("OK:"))

    def test_missing_summary_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = _checker(tmp)
            ok, _, _ = self._run(checker, checker.check_routes_alerts)
            self.assertFalse(ok)
            self.assertTrue(checker.had_error)

    def test_incomplete_coverage_never_clears_an_existing_alarm(self):
        for domain, method_name, reporting in (
            ("routes", "check_routes_alerts", "devices_reporting"),
            ("fabric-check", "check_fabric_check_alerts", "devices_covered"),
        ):
            for status in ("partial", "stale", "unavailable", None):
                with self.subTest(domain=domain, status=status), tempfile.TemporaryDirectory() as tmp:
                    _write_summary(tmp, f"{domain}-summary.json", {
                        "collection_status": status,
                        "devices_expected": 2, reporting: 1,
                    })
                    checker = _checker(tmp)
                    ok, sent, recorded = self._run(
                        checker, getattr(checker, method_name), state="CRITICAL")
                    self.assertFalse(ok)
                    self.assertEqual(sent, {})
                    self.assertEqual(recorded, {})
                    self.assertTrue(checker.had_error)

    def test_coverage_counts_override_an_incorrect_current_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_summary(tmp, "routes-summary.json", {
                "devices_expected": 2, "devices_reporting": 1,
            })
            checker = _checker(tmp)
            ok, sent, recorded = self._run(
                checker, checker.check_routes_alerts, state="CRITICAL")
            self.assertFalse(ok)
            self.assertEqual((sent, recorded), ({}, {}))

    def test_stale_or_invalid_summary_timestamp_never_recovers(self):
        for stamp in (time.time() - 86400, time.time() + 3600, "invalid", float("nan")):
            with self.subTest(stamp=stamp), tempfile.TemporaryDirectory() as tmp:
                _write_summary(tmp, "fabric-check-summary.json", {"generated_at": stamp})
                checker = _checker(tmp)
                ok, sent, recorded = self._run(
                    checker, checker.check_fabric_check_alerts, state="CRITICAL")
                self.assertFalse(ok)
                self.assertEqual((sent, recorded), ({}, {}))

    def test_partial_coverage_preserves_observed_findings(self):
        for domain, method_name, finding in (
            ("routes", "check_routes_alerts", "route_drops_open"),
            ("fabric-check", "check_fabric_check_alerts", "mtu_mismatches"),
        ):
            with self.subTest(domain=domain), tempfile.TemporaryDirectory() as tmp:
                _write_summary(tmp, f"{domain}-summary.json", {
                    "collection_status": "partial", finding: 1,
                })
                checker = _checker(tmp)
                ok, sent, _ = self._run(checker, getattr(checker, method_name))
                self.assertTrue(ok)
                self.assertEqual(sent["severity"], "CRITICAL")

    def test_complete_coverage_can_recover(self):
        for domain, method_name in (
            ("routes", "check_routes_alerts"),
            ("fabric-check", "check_fabric_check_alerts"),
        ):
            with self.subTest(domain=domain), tempfile.TemporaryDirectory() as tmp:
                _write_summary(tmp, f"{domain}-summary.json", {})
                checker = _checker(tmp)
                ok, sent, _ = self._run(
                    checker, getattr(checker, method_name), state="CRITICAL")
                self.assertTrue(ok)
                self.assertEqual(sent["severity"], "RECOVERED")


class ImmediateAlertGatingTests(unittest.TestCase):
    def test_local_analyzers_gate_on_the_manifest(self):
        source = (SCRIPT_DIR / "check_alerts.py").read_text(encoding="utf-8")
        for domain, method in (
                ("config-drift", "check_config_drift_alerts"),
                ("routes", "check_routes_alerts"),
                ("fabric-check", "check_fabric_check_alerts")):
            self.assertIn(f'("{domain}", self.{method}),', source)
        # Absent from a (pre-upgrade / scoped) manifest is not an error.
        self.assertIn("if not self._domain_ran(domain):", source)
        self.assertIn("if domain in manifest_skipped:", source)


class AiContextWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (SCRIPT_DIR.parent / "html" / "ai-api.sh").read_text(
            encoding="utf-8")

    def test_summary_sections_for_the_local_analyzers(self):
        self.assertIn("CONFIG DRIFT:", self.source)
        self.assertIn("RECENT CONFIG CHANGES (", self.source)
        self.assertIn("ROUTES:", self.source)
        self.assertIn("RECENT ROUTE EVENTS:", self.source)
        self.assertIn("FABRIC CHECK:", self.source)

    def test_source_freshness_entries(self):
        for key, filename in (
                ("config_drift", "config-drift-summary.json"),
                ("routes", "routes-summary.json"),
                ("fabric_check", "fabric-check-summary.json")):
            self.assertIn(f"'{key}': _source_freshness(", self.source)
            self.assertIn(filename, self.source)


if __name__ == "__main__":
    unittest.main()
