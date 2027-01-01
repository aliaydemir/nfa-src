#!/usr/bin/env python3
"""System watchdog: reboot and service-restart blind-spot detection.

A switch that reboots and returns within the 10-minute cycle triggers
nothing else — carrier_transitions and BGP counters reset and their
analyzers silently re-baseline.  The SYS_WATCHDOG sub-section (nested
inside HARDWARE_DATA; collection_bundle.py validates a fixed top-level
layout) carries /proc/uptime and systemd NRestarts so the hardware-side
processor can surface those events.
"""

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
import check_alerts
import collection_bundle
import generate_hardware_html as ghh


def watchdog_section(uptime="900000.42", services=(("frr.service", 2),
                                                   ("switchd.service", 0)),
                     uptime_error=False, services_error=False):
    lines = ["===SYS_WATCHDOG_START==="]
    if uptime_error:
        lines.append("__NFA_SYS_WATCHDOG_ERROR__:UPTIME")
    else:
        lines.append(f"UPTIME_SECONDS:{uptime}")
    if services_error:
        lines.append("__NFA_SYS_WATCHDOG_ERROR__:SERVICES")
    else:
        lines.append("SERVICE_RESTARTS:")
        blocks = [
            f"Id={unit}\nNRestarts={count}" for unit, count in services
        ]
        lines.append("\n\n".join(blocks))
    lines.append("===SYS_WATCHDOG_END===")
    return "\n".join(lines) + "\n"


RAW_SAMPLE = (
    "HARDWARE_HEALTH:\n"
    "__NFA_HARDWARE_SOURCE_STATUS__:SENSORS:OK\n"
    "fan1: 5000 RPM\n"
    "CPU_CORES: 4\n"
    + watchdog_section()
)


class ParseSysWatchdogTests(unittest.TestCase):
    def test_pre_upgrade_raw_file_has_no_section(self):
        self.assertIsNone(ghh.parse_sys_watchdog("HARDWARE_HEALTH:\nMem: x\n"))

    def test_uptime_and_service_blocks_are_parsed(self):
        sample = ghh.parse_sys_watchdog(RAW_SAMPLE)
        self.assertAlmostEqual(900000.42, sample["uptime_seconds"])
        self.assertEqual(
            {"frr.service": 2, "switchd.service": 0}, sample["services"])

    def test_error_markers_leave_fields_none(self):
        sample = ghh.parse_sys_watchdog(watchdog_section(uptime_error=True))
        self.assertIsNone(sample["uptime_seconds"])
        self.assertEqual({"frr.service": 2, "switchd.service": 0},
                         sample["services"])

        sample = ghh.parse_sys_watchdog(watchdog_section(services_error=True))
        self.assertAlmostEqual(900000.42, sample["uptime_seconds"])
        self.assertIsNone(sample["services"])

    def test_malformed_uptime_is_ignored(self):
        sample = ghh.parse_sys_watchdog(watchdog_section(uptime="broken"))
        self.assertIsNone(sample["uptime_seconds"])

    def test_missing_units_simply_produce_absent_entries(self):
        sample = ghh.parse_sys_watchdog(
            watchdog_section(services=(("frr.service", 1),)))
        self.assertEqual({"frr.service": 1}, sample["services"])


class WatchdogDetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_path = str(Path(self.tmp.name) / "watchdog-state.json")

    def _update(self, samples, expected=None):
        return ghh.update_system_watchdog(
            samples,
            expected if expected is not None else set(samples),
            state_path=self.state_path,
        )

    def test_first_sight_baselines_without_events(self):
        now = time.time()
        hosts, timeline = self._update({
            "leaf1": ({"uptime_seconds": 120.0,
                       "services": {"frr.service": 5}}, now),
        })
        self.assertEqual([], timeline)
        self.assertEqual([], hosts["leaf1"]["events"])
        self.assertEqual(120.0, hosts["leaf1"]["uptime_seconds"])
        self.assertEqual({"frr.service": 5}, hosts["leaf1"]["services"])

    def test_reboot_detected_and_service_events_suppressed(self):
        now = time.time()
        self._update({
            "leaf1": ({"uptime_seconds": 90000.0,
                       "services": {"frr.service": 3}}, now - 600),
        })
        # Uptime 120s < elapsed 600s - 120s skew: the box restarted, and the
        # boot-reset NRestarts delta must be subsumed by the reboot event.
        hosts, timeline = self._update({
            "leaf1": ({"uptime_seconds": 120.0,
                       "services": {"frr.service": 5}}, now),
        })
        kinds = [event["kind"] for event in hosts["leaf1"]["events"]]
        self.assertEqual(["reboot"], kinds)
        (event,) = timeline
        self.assertEqual("device-reboot", event["kind"])
        self.assertEqual("warning", event["severity"])
        self.assertIn("uptime 2m", event["detail"])
        self.assertIn(
            "counter resets expected (carrier/BGP/service baselines)",
            event["detail"])
        # The service baseline still advances for the next cycle.
        self.assertEqual({"frr.service": 5}, hosts["leaf1"]["services"])

    def test_skew_margin_prevents_false_reboot(self):
        now = time.time()
        self._update({"leaf1": ({"uptime_seconds": 100.0,
                                 "services": {}}, now - 600)})
        # Uptime within (elapsed - 120s): clock skew, not a restart.
        hosts, timeline = self._update({
            "leaf1": ({"uptime_seconds": 500.0, "services": {}}, now),
        })
        self.assertEqual([], timeline)
        self.assertEqual([], hosts["leaf1"]["events"])

    def test_a_switch_that_came_up_right_after_the_last_sample(self):
        now = time.time()
        for uptime, seconds, kinds in ((590.0, 600, ["device-reboot"]), (89999.5, 1, []),
                                       (89400.0, -600, [])):    # a sample that is older than the last one
            with self.subTest(uptime=uptime):
                if os.path.exists(self.state_path):
                    os.unlink(self.state_path)
                self._update({"leaf1": ({"uptime_seconds": 90000.0, "services": {}}, now - 600)})
                _hosts, timeline = self._update({
                    "leaf1": ({"uptime_seconds": uptime, "services": {}}, now - 600 + seconds)})
                self.assertEqual(kinds, [event["kind"] for event in timeline])

    def _twice(self, first_uptime, second_uptime, step, ran=600,
               boots=("a", "a")):
        """Two samples, ``ran`` seconds of this server apart, while its clock
        moved on by ``ran + step`` seconds."""
        now = time.time()
        kinds = []
        for uptime, at, boot, up in (
                (first_uptime, now - ran - step, boots[0], 5000.0),
                (second_uptime, now, boots[1], 5000.0 + ran)):
            with mock.patch.object(ghh, "_server_uptime",
                                   return_value=boot and (boot, up)):
                hosts, timeline = ghh.update_system_watchdog(
                    {"leaf1": ({"uptime_seconds": uptime,
                                "services": {"frr.service": 1}}, at)},
                    {"leaf1"}, state_path=self.state_path, now=at)
            kinds = [event["kind"] for event in timeline]
        return kinds, hosts["leaf1"]

    def test_corrected_clock_of_the_server_is_no_reboot(self):
        # The clock was a year behind and is right again; the switch ran on
        # for the same ten minutes as this server.
        year = 365 * 24 * 3600
        kinds, state = self._twice(90000.0, 90600.0, year)
        self.assertEqual([], kinds)
        self.assertEqual(["frr.service"], state["services_compared"])
        # Some seconds between the two ways to count do not matter.
        os.unlink(self.state_path)
        self.assertEqual([], self._twice(90000.0, 90680.0, year)[0])

    def test_reboot_is_seen_while_the_clock_is_corrected(self):
        year = 365 * 24 * 3600
        self.assertEqual(["device-reboot"], self._twice(90000.0, 200.0, year)[0])
        # Rebooted again soon after a boot: older than before, but by less
        # than the time that passed.
        os.unlink(self.state_path)
        self.assertEqual(["device-reboot"], self._twice(60.0, 400.0, year)[0])
        os.unlink(self.state_path)
        self.assertEqual(["device-reboot"], self._twice(60.0, 400.0, 0)[0])

    def test_uptime_of_the_server_counts_within_one_boot_only(self):
        # A power cut of the whole site restarts this server and the switches:
        # both are younger by the same amount.
        for boots in (("a", "b"), ("a", None), (None, "b"), (None, None)):
            with self.subTest(boots=boots):
                if os.path.exists(self.state_path):
                    os.unlink(self.state_path)
                self.assertEqual(["device-reboot"], self._twice(
                    5000.0, 300.0, 9400, ran=-4700, boots=boots)[0])

    def test_server_that_was_paused_goes_by_its_clock(self):
        # A virtual machine stood still for three hours and its clock was put
        # right; the switch rebooted an hour ago.
        self.assertEqual(["device-reboot"], self._twice(100.0, 3600.0, 3 * 3600)[0])
        # ... and one that did not reboot is older by the three hours too.
        os.unlink(self.state_path)
        self.assertEqual([], self._twice(
            90000.0, 90000.0 + 600 + 3 * 3600, 3 * 3600)[0])

    def test_uptime_of_this_server_is_read(self):
        server = ghh._server_uptime()
        if not os.path.exists("/proc/sys/kernel/random/boot_id"):
            self.assertIsNone(server)
            return
        self.assertRegex(server[0], r"^[0-9a-f-]{36}$")
        with open("/proc/uptime", encoding="ascii") as handle:
            self.assertAlmostEqual(
                float(handle.read().split()[0]), server[1], delta=5)

    def test_absent_uptime_never_produces_or_advances(self):
        now = time.time()
        self._update({"leaf1": ({"uptime_seconds": 90000.0,
                                 "services": {}}, now - 600)})
        hosts, timeline = self._update({
            "leaf1": ({"uptime_seconds": None, "services": {}}, now),
        })
        self.assertEqual([], timeline)
        # The uptime baseline keeps the previous sample's wall clock, so a
        # real reboot is still caught on the next good sample.
        self.assertEqual(int(now - 600), hosts["leaf1"]["wall_ts"])

    def test_stale_host_keeps_baselines_untouched(self):
        now = time.time()
        first, _ = self._update({
            "leaf1": ({"uptime_seconds": 90000.0,
                       "services": {"frr.service": 3}}, now - 600),
        }, expected={"leaf1", "leaf2"})
        # leaf1 produced no current sample this cycle (unreachable/stale):
        # nothing about it may move.
        hosts, timeline = self._update(
            {}, expected={"leaf1", "leaf2"})
        self.assertEqual(first["leaf1"], hosts["leaf1"])
        self.assertEqual([], timeline)

    def test_retired_host_is_pruned_from_state(self):
        now = time.time()
        self._update({
            "leaf1": ({"uptime_seconds": 1.0, "services": {}}, now),
            "gone": ({"uptime_seconds": 1.0, "services": {}}, now),
        })
        hosts, _ = self._update(
            {"leaf1": ({"uptime_seconds": 2.0, "services": {}}, now)},
            expected={"leaf1"},
        )
        self.assertNotIn("gone", hosts)
        saved = json.loads(Path(self.state_path).read_text())
        self.assertNotIn("gone", saved["hosts"])

    def test_empty_expected_set_never_wipes_baselines(self):
        now = time.time()
        self._update({
            "leaf1": ({"uptime_seconds": 1.0, "services": {}}, now),
        })
        # A broken inventory view for one cycle must not drop every
        # baseline (that would re-baseline the fabric and miss detections).
        hosts, _ = self._update({}, expected=set())
        self.assertIn("leaf1", hosts)

    def test_service_restart_delta_and_decrease(self):
        now = time.time()
        self._update({
            "leaf1": ({"uptime_seconds": 90000.0,
                       "services": {"frr.service": 3, "nvued.service": 1}},
                      now - 600),
        })
        hosts, timeline = self._update({
            "leaf1": ({"uptime_seconds": 90600.0,
                       "services": {"frr.service": 5, "nvued.service": 2}},
                      now),
        })
        events = {e["object"]: e for e in timeline}
        self.assertEqual(2, len(events))
        self.assertEqual("critical", events["frr.service"]["severity"])
        self.assertIn("frr.service x2", events["frr.service"]["detail"])
        self.assertEqual("warning", events["nvued.service"]["severity"])

        # delta < 0 (package reinstall / systemd reload): re-baseline only.
        hosts, timeline = self._update({
            "leaf1": ({"uptime_seconds": 91200.0,
                       "services": {"frr.service": 1, "nvued.service": 2}},
                      now + 600),
        })
        self.assertEqual([], timeline)
        self.assertEqual(1, hosts["leaf1"]["services"]["frr.service"])

    def test_new_unit_is_baselined_silently(self):
        now = time.time()
        self._update({
            "leaf1": ({"uptime_seconds": 90000.0,
                       "services": {"frr.service": 3}}, now - 600),
        })
        hosts, timeline = self._update({
            "leaf1": ({"uptime_seconds": 90600.0,
                       "services": {"frr.service": 3, "clagd.service": 7}},
                      now),
        })
        self.assertEqual([], timeline)
        self.assertEqual(7, hosts["leaf1"]["services"]["clagd.service"])

    def test_state_round_trip_and_permission_floor(self):
        now = time.time()
        self._update({
            "leaf1": ({"uptime_seconds": 5.0,
                       "services": {"frr.service": 1}}, now),
        })
        mode = os.stat(self.state_path).st_mode & 0o777
        # Web-served results tree: never below the nginx-readable floor.
        self.assertEqual(0o644, mode & 0o644)
        saved = json.loads(Path(self.state_path).read_text())
        self.assertEqual(1, saved["version"])
        self.assertEqual(
            {"frr.service": 1}, saved["hosts"]["leaf1"]["services"])
        # A reload sees the same baseline (round trip through JSON).
        hosts, timeline = self._update({
            "leaf1": ({"uptime_seconds": 305.0,
                       "services": {"frr.service": 1}}, now + 300),
        })
        self.assertEqual([], timeline)

    def test_corrupt_state_file_is_rebuilt(self):
        Path(self.state_path).write_text("{not json", encoding="utf-8")
        hosts, timeline = self._update({
            "leaf1": ({"uptime_seconds": 5.0, "services": {}}, time.time()),
        })
        self.assertEqual([], timeline)
        self.assertIn("leaf1", hosts)

    def test_annotations_from_recent_events(self):
        now = time.time()
        host_state = {"events": [
            {"ts": now - 600, "kind": "reboot", "uptime_seconds": 120.0},
            {"ts": now - 600, "kind": "service-restart",
             "unit": "frr.service", "count": 2},
            {"ts": now - 25 * 3600, "kind": "service-restart",
             "unit": "clagd.service", "count": 9},
        ]}
        reboot_text, restarts_text = ghh.sys_watchdog_annotations(
            host_state, now=now)
        self.assertEqual("Rebooted 12m ago", reboot_text)   # up for 2 minutes when a scan saw it, 10 minutes ago
        self.assertEqual("frr.service x2", restarts_text)

        self.assertEqual(
            (None, None), ghh.sys_watchdog_annotations({"events": []}))
        self.assertEqual((None, None), ghh.sys_watchdog_annotations(None))


class CollectionBundleNestingTests(unittest.TestCase):
    """The nested sub-markers must survive the strict bundle validation."""

    def test_watchdog_lines_stay_inside_hardware_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle_lines = []
            outputs = {}
            for section in collection_bundle.SECTIONS:
                bundle_lines.append(f"==={section}_START===")
                if section == "HARDWARE_DATA":
                    bundle_lines.append(RAW_SAMPLE.rstrip("\n"))
                    # The private failure marker must not fail the bundle
                    # the way a __NFA_COLLECTION_ERROR__ line would.
                    bundle_lines.append("__NFA_SYS_WATCHDOG_ERROR__:UPTIME")
                bundle_lines.append(f"==={section}_END===")
                outputs[section] = os.path.join(tmp, f"{section}.txt")
            raw = os.path.join(tmp, "bundle.raw")
            Path(raw).write_text("\n".join(bundle_lines) + "\n",
                                 encoding="utf-8")
            collection_bundle.split_collection_bundle(raw, outputs)
            hardware = Path(outputs["HARDWARE_DATA"]).read_text()
            self.assertIn("===SYS_WATCHDOG_START===", hardware)
            self.assertIn("UPTIME_SECONDS:900000.42", hardware)
            self.assertIn("__NFA_SYS_WATCHDOG_ERROR__:UPTIME", hardware)


class WatchdogDeliveryTests(unittest.TestCase):
    """Run the real producer and stateful alert checker across independent polls."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.t0 = int(time.time())
        (self.root / "monitor-results").mkdir()
        (self.root / "notifications.yaml").write_text(
            "notifications:\n  enabled: true\n  slack:\n    enabled: true\n"
            "    webhook: https://example.invalid/alerts\n"
            "frequency:\n  min_interval_minutes: 30\n  retry_interval_minutes: 5\n")
        self.sent = []

    def poll(self, minute, frr=0, switchd=0, delivery=True, uptime=True, services=True):
        now = self.t0 + minute * 60
        with mock.patch("time.time", return_value=now):
            raw = watchdog_section(
                uptime=str(80000 + minute * 60), uptime_error=not uptime,
                services=(("frr.service", frr), ("switchd.service", switchd)),
                services_error=not services)
            ghh.update_system_watchdog(
                {"leaf1": (ghh.parse_sys_watchdog(raw), now)}, ["leaf1"],
                state_path=self.root / "monitor-results/system-watchdog-state.json")
            checker = check_alerts.NFAAlerts(self.root)
            checker.send_slack_message = lambda title, msg, *_: (
                self.sent.append((minute, title, msg)) or delivery)
            checker.check_system_watchdog_alerts("leaf1")
            return checker

    def test_retry_after_sample_advances_then_recover_once(self):
        self.poll(0)
        failed = self.poll(10, 1, delivery=False)
        self.assertTrue(failed.had_error)
        self.assertEqual("OK", failed.get_alert_state("leaf1", "service_restart"))
        for minute in (11, 20, 30, 60, 70):
            self.poll(minute, 1)
        self.assertEqual([10, 20, 60], [r[0] for r in self.sent])
        self.assertIn("frr.service x1", self.sent[1][2])
        self.assertEqual("Services Stable", self.sent[-1][1])

    def test_unavailable_counters_never_mean_stable(self):
        self.poll(0)
        self.poll(10, 1)
        for minute in (20, 30, 40, 50, 60):
            self.poll(minute, services=False)
        self.assertEqual([10], [r[0] for r in self.sent])
        self.poll(70, 1)
        self.assertEqual((70, "Services Stable"), self.sent[-1][:2])

    def test_valid_restart_does_not_require_uptime(self):
        self.poll(0, uptime=False)
        self.poll(10, 1, uptime=False)
        self.poll(20, 1)
        self.assertEqual([10], [r[0] for r in self.sent])
        self.assertIn("frr.service x1", self.sent[0][2])

    def test_partial_service_sample_keeps_baseline_and_open_unit(self):
        self.poll(0)
        self.poll(10, 1)
        self.poll(40, None, 1)
        partial = self.poll(80, None, 1)
        self.assertEqual([10, 40], [r[0] for r in self.sent])
        self.assertIn("frr.service", partial.get_alert_state("leaf1", "service_restart"))
        current = self.poll(90, 3, 1)
        with mock.patch("time.time", return_value=self.t0 + 90 * 60):
            events = current.get_device_watchdog_events("leaf1", "service-restart")
        self.assertEqual([("frr.service", 2)], [(e["unit"], e["count"]) for e in events])
        self.assertNotIn("Services Stable", [r[1] for r in self.sent])
        self.poll(120, 3, 1)
        self.assertEqual("Services Stable", self.sent[-1][1])

    def test_reboot_discards_missing_units_old_counters(self):
        previous = {"services": {"frr.service": 1}, "wall_ts": 100}
        reboot, _ = ghh.evaluate_sys_watchdog_sample(
            previous, {"uptime_seconds": 2, "services": None}, 1000)
        _, events = ghh.evaluate_sys_watchdog_sample(
            reboot, {"uptime_seconds": 602, "services": {"frr.service": 3}}, 1600)
        self.assertEqual(events, [])

    def test_distinct_critical_service_not_hidden_by_same_severity(self):
        self.poll(0)
        for minute in (10, 20, 30, 40):
            self.poll(minute, minute // 10)
        self.poll(50, 4, 1)
        self.poll(50, 4, 1)
        self.assertEqual([10, 50], [r[0] for r in self.sent])
        self.assertIn("switchd.service x1", self.sent[-1][2])

    def test_new_unit_inside_throttle_is_deferred(self):
        self.poll(0)
        self.poll(10, 1)
        self.poll(20, 1, 1)
        self.poll(40, 1, 1)
        self.assertEqual([10, 40], [r[0] for r in self.sent])
        self.assertIn("switchd.service x1", self.sent[-1][2])

    def test_same_unit_restarts_after_two_stable_polls(self):
        for minute, count in ((0, 0), (10, 1), (20, 1), (30, 1), (40, 2), (40, 2)):
            self.poll(minute, count)
        self.assertEqual([10, 40], [r[0] for r in self.sent])
        self.assertTrue(all("frr.service x1" in row[2] for row in self.sent))


class WatchdogAlertTests(unittest.TestCase):
    def _checker(self, tmp, host_state, config_overrides=None):
        checker = object.__new__(check_alerts.NFAAlerts)
        checker.monitor_results = Path(tmp)
        checker.state_dir = Path(tmp)
        checker.had_error = False
        checker.config = {
            "alert_types": {"system_alerts": True},
            "frequency": {"send_recovery": True},
        }
        if config_overrides:
            checker.config.update(config_overrides)
        checker._watchdog_loaded = False
        checker._watchdog_hosts = None
        checker._watchdog_error = None
        if host_state is not None:
            (Path(tmp) / "system-watchdog-state.json").write_text(
                json.dumps({"version": 1, "hosts": {"leaf1": host_state}}),
                encoding="utf-8")
        return checker

    def _run(self, checker, last_state="OK"):
        sent = []

        def capture(title, message, severity, device, key, new_state, after=None):
            sent.append({"title": title, "message": message,
                         "severity": severity, "device": device,
                         "key": key, "state": new_state})
            if after:
                after(True)
            return True

        silent = []

        def record_silent(device, key, new_state):
            silent.append({"device": device, "key": key,
                           "state": new_state})
            return True

        with (
            mock.patch.object(checker, "get_alert_state",
                              return_value=last_state),
            mock.patch.object(checker, "should_send_alert",
                              return_value=True),
            mock.patch.object(checker, "send_stateful_notification",
                              side_effect=capture),
            mock.patch.object(checker, "record_state_without_delivery",
                              side_effect=record_silent),
        ):
            checker.check_system_watchdog_alerts("leaf1")
        return sent, silent

    def test_reboot_is_one_shot_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            checker = self._checker(tmp, {
                "wall_ts": now - 60,
                "events": [{"ts": now - 60, "kind": "reboot",
                            "uptime_seconds": 130.0}],
            })
            sent, _ = self._run(checker)
            (reboot,) = [a for a in sent if a["key"] == "device_reboot"]
            self.assertEqual("WARNING", reboot["severity"])
            self.assertIn("Device rebooted (uptime 2m)", reboot["message"])
            self.assertIn(
                "counter resets expected (carrier/BGP/service baselines)",
                reboot["message"])
            # Next clean cycle transitions back through the state machine.
            (recovered,) = [a for a in sent
                            if a["key"] == "service_restart"]
            self.assertEqual("RECOVERED", recovered["severity"])

    def test_frr_restart_is_critical_nvued_is_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            checker = self._checker(tmp, {
                "wall_ts": now - 60,
                "events": [
                    {"ts": now - 60, "kind": "service-restart",
                     "unit": "frr.service", "count": 2},
                    {"ts": now - 60, "kind": "service-restart",
                     "unit": "nvued.service", "count": 1},
                ],
            })
            sent, _ = self._run(checker)
            (restart,) = [a for a in sent if a["key"] == "service_restart"]
            self.assertEqual("CRITICAL", restart["severity"])
            self.assertIn("frr.service x2", restart["message"])
            self.assertIn("nvued.service x1", restart["message"])

            checker = self._checker(tmp, {
                "wall_ts": now - 60,
                "events": [{"ts": now - 60, "kind": "service-restart",
                            "unit": "nvued.service", "count": 1}],
            })
            sent, _ = self._run(checker)
            (restart,) = [a for a in sent if a["key"] == "service_restart"]
            self.assertEqual("WARNING", restart["severity"])

    def test_a_restart_after_a_crash_says_so(self):
        """"lldpd.service x1": a crash on a switch of the lab, and nobody looked for its cl-support."""
        failed = "Jan 01 05:11:17 leaf1 systemd[1]: lldpd.service: Failed with result '{}'.\n"
        first = "Jan 01 05:11:17 leaf1 lldpd[3836374]: service failed for the first time, collecting cl-support.\n"
        later = "Jan 01 07:20:01 leaf1 lldpd: service failed, skipping cl-support as it was collected on first failure. Failure #2, status: \"Result=core-dump\"\n"
        for log, text in ((failed.format("core-dump") + first, "lldpd.service x1 (crashed; a cl-support is on the switch)"),
                          (failed.format("exit-code") + failed.format("core-dump") + later, "lldpd.service x1 (crashed; a cl-support is on the switch)"),
                          (failed.format("watchdog"), "lldpd.service x1 (hung)"), (first, "lldpd.service x1 (a cl-support is on the switch)"),
                          (failed.format("something-new"), "lldpd.service x1"), (None, "lldpd.service x1"),
                          # The crash of another program is not its own
                          ((failed.format("core-dump") + first).replace("lldpd", "xlldpd"), "lldpd.service x1")):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                now = time.time()
                checker = self._checker(tmp, {"wall_ts": now - 60, "events": [
                    {"ts": now - 60, "kind": "service-restart", "unit": "lldpd.service", "count": 1}]})
                if log is not None:
                    (Path(tmp) / "log-data").mkdir()
                    (Path(tmp) / "log-data/leaf1_logs.txt").write_text(log)
                sent, _ = self._run(checker)
                self.assertEqual([a["message"] for a in sent if a["key"] == "service_restart"], ["Service restarts detected: " + text])

    def test_previous_cycle_events_auto_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            # wall_ts advanced past the events: they belonged to an already
            # alerted cycle, so both alert types return to OK/RECOVERED.
            checker = self._checker(tmp, {
                "wall_ts": now - 60,
                "events": [{"ts": now - 660, "kind": "reboot",
                            "uptime_seconds": 130.0}],
            })
            self.assertEqual([], checker.get_device_watchdog_events("leaf1"))
            sent, _ = self._run(checker, last_state="WARNING")
            self.assertEqual(
                {"RECOVERED"}, {a["severity"] for a in sent})

    def test_new_alert_types_baseline_silently(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            checker = self._checker(tmp, {"wall_ts": now - 60, "events": []})
            sent, silent = self._run(checker, last_state="UNKNOWN")
            self.assertEqual([], sent)
            self.assertEqual(
                {"device_reboot", "service_restart"},
                {item["key"] for item in silent})

    def test_stale_state_asserts_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            checker = self._checker(tmp, {
                "wall_ts": now - 7200,
                "events": [{"ts": now - 7200, "kind": "reboot",
                            "uptime_seconds": 130.0}],
            })
            self.assertIsNone(checker.get_device_watchdog_events("leaf1"))
            sent, silent = self._run(checker)
            self.assertEqual([], sent)
            self.assertEqual([], silent)
            self.assertFalse(checker.had_error)

    def test_pre_upgrade_installation_without_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = self._checker(tmp, None)
            self.assertIsNone(checker.get_device_watchdog_events("leaf1"))
            sent, silent = self._run(checker)
            self.assertEqual([], sent)
            self.assertFalse(checker.had_error)


class AiCorrelateWatchdogTests(unittest.TestCase):
    def test_fresh_events_surface_and_stale_are_gated(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            (Path(tmp) / "system-watchdog-state.json").write_text(
                json.dumps({"version": 1, "hosts": {
                    "leaf1": {"wall_ts": now - 300, "events": [
                        {"ts": now - 300, "kind": "reboot",
                         "uptime_seconds": 240.0},
                        {"ts": now - 300, "kind": "service-restart",
                         "unit": "frr.service", "count": 2},
                        {"ts": now - 3 * 3600, "kind": "service-restart",
                         "unit": "clagd.service", "count": 5},
                    ]},
                }}), encoding="utf-8")
            anomalies = ai_correlate._collect_system_watchdog(tmp, now)
            by_metric = {(a["metric"], a["port"]): a for a in anomalies}
            self.assertEqual(2, len(anomalies))
            reboot = by_metric[("reboot", None)]
            self.assertEqual("leaf1", reboot["device"])
            self.assertIn("uptime 4m", reboot["detail"])
            restart = by_metric[("service_restart", "frr.service")]
            self.assertEqual(2, restart["value"])
            for anomaly in anomalies:
                # The module never invents CRITICAL for a condition that
                # already recovered (device back up, service running).
                self.assertEqual(
                    "WARNING", ai_correlate.severity_for(anomaly))

    def test_absent_state_file_contributes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                [], ai_correlate._collect_system_watchdog(tmp, time.time()))


if __name__ == "__main__":
    unittest.main()
