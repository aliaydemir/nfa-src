#!/usr/bin/env python3
"""What comes and goes is one fault, and a message says what is new.

A VNI that was isolated in every second scan sent a critical message every twenty minutes, 72 a
day, and never said that it was over. The summary, which is what NFA is installed with, listed
five issues: on a network with five old ones it went out because a VRF had lost its routes, or a
switch had gone dark, and did not say so. "Hardware: 1 devices with critical issues" was a switch
whose FRR had stopped.

What was told is known by name, for as long as it is there and an hour more. What is not known is
news, whatever else is open or comes and goes.
"""

import contextlib
import io
import itertools
import json
import sys
import tempfile
import time
import unittest
from collections import defaultdict
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_alerts  # noqa: E402
import test_a_service_that_does_not_run as services  # noqa: E402

LEAVES = [f"leaf-{number:02}" for number in range(1, 9)]
QUIET = {"routes": {"open_losses": []}, "fabric-check": {"open_checks": []}, "evpn": {"isolated_vnis": [], "vnis_read": LEAVES},
         "duplicate": {"open_loops": [], "loops_read": LEAVES}, "evpn-mh": {"mlag_open": [], "mlag_read": LEAVES, "es_open": [], "es_read": LEAVES}}


def isolated(*leaves):
    return {"evpn": {"isolated_vnis": [{"device": leaf, "vnis": [100102], "vlans": [102], "others": ["leaf-08"], "others_total": 1} for leaf in leaves],
                     "vnis_read": LEAVES}}


class Site(unittest.TestCase):
    """One scan after the other, each at its minute; the program of the alerts is the real one."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root, self.start, self.sent = Path(temporary.name), time.time(), []
        (self.root / "monitor-results/summary").mkdir(parents=True)
        (self.root / "monitor-results/hardware-data").mkdir()

    def scan(self, minute, reports=None, mode="summary", stats=None, unreachable=(), stopped=None):
        """The messages of the scan: [(minute, severity, the lines or the text)]"""
        (self.root / "notifications.yaml").write_text(
            "notifications: {enabled: true, slack: {enabled: true, webhook: 'https://example.invalid/x'}}\n"
            f"alert_strategy: {{mode: {mode}}}\nfrequency: {{min_interval_minutes: 30, retry_interval_minutes: 5, send_recovery: true}}\n")
        now = self.start + 60 * minute
        for name, report in {**QUIET, **(reports or {})}.items():
            (self.root / f"monitor-results/summary/{name}-summary.json").write_text(json.dumps({"collection_status": "current", "generated_at": now, **report}))
        for name in LEAVES:
            (self.root / f"monitor-results/hardware-data/{name}_hardware.txt").write_text(services.sample(**(stopped or {}).get(name, {})))
        checker = check_alerts.NFAAlerts(self.root)
        checker.run_manifest, checker.get_inventory_devices = None, lambda: list(LEAVES)
        before, clock = len(self.sent), itertools.count()       # it does not stand still during a scan
        checker.send_notification = lambda title, message, severity, device, alert_type="": (self.sent.append(
            (minute, severity, message.partition("Open Issues:\n")[2].splitlines() if "Total Devices" in message else message)) or True)
        with mock.patch("time.time", lambda: now + next(clock) / 1000), contextlib.redirect_stdout(io.StringIO()):
            if mode in ("immediate", "fabric"):
                self.assertTrue(checker.check_vni_alerts() if mode == "immediate" else checker.check_fabric_check_alerts())
            else:
                checker.run_manifest = {"pipeline_complete": True, "skipped": ["optical"], "analyses": ["routes", "fabric-check"]}
                zero = lambda name: defaultdict(int, total=2, **(stats or {}).get(name, {}))
                checker.get_stats_from_html = lambda name: zero(name.partition("-analysis")[0])
                checker.get_log_stats_from_json = lambda: zero("log")
                checker.get_lldp_stats_from_ini = lambda: zero("lldp")
                checker.get_duplicate_stats = lambda: zero("duplicate")
                checker.get_asset_stats = lambda *_: defaultdict(int, successful=8 - len(unreachable), failed=len(unreachable), unreachable=len(unreachable),
                                                                 statuses=dict.fromkeys(unreachable, "unreachable"))
                with mock.patch.object(check_alerts, "read_stable_pipeline_file", lambda path, manifest=None: path.read_text()):
                    self.assertTrue(checker.send_summary_alert(list(LEAVES), include_schedule=False))
        return self.sent[before:]


class ComesAndGoesTests(Site):
    def test_every_second_scan_of_a_day(self):
        for mode, first, last in (("immediate", "CRITICAL", "RECOVERED"), ("summary", "CRITICAL", "INFO")):
            with self.subTest(mode):
                self.sent.clear()
                self.scan(0, mode=mode)
                for scan in range(1, 145):
                    self.scan(10 * scan, isolated("leaf-03") if scan % 2 else None, mode)
                for minute in range(1450, 1510, 10):
                    self.scan(minute, mode=mode)
                told = [(minute, severity) for minute, severity, _text in self.sent if minute]
                # Last seen in the scan of 1430: its end is told when it has stayed away for an hour
                self.assertEqual(told, [(10, first), (1490, last)])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_what_comes_back_after_an_hour_is_told_again(self):
        self.scan(0, mode="immediate")
        self.assertEqual([len(self.scan(minute, isolated(*names), "immediate")) for minute, names in (
            (10, ["leaf-03"]), (20, []), (30, ["leaf-03"]), (50, []), (80, []), (90, []))], [1, 0, 0, 0, 0, 1])
        # Its end was told, so its return is news. It may come and go: that is the last word until it stays away
        self.assertEqual([len(self.scan(minute, isolated(*names), "immediate")) for minute, names in (
            (100, ["leaf-03"]), (110, []), (140, ["leaf-03"]), (150, []), (180, ["leaf-03"]), (190, []))], [1, 0, 0, 0, 0, 0])
        # Another switch is another fault, at once
        self.assertEqual([len(self.scan(minute, isolated(*names), "immediate")) for minute, names in (
            (200, ["leaf-05"]), (230, []), (240, []))], [1, 0, 1])

    def test_a_fault_of_an_hour_ends_at_once(self):
        for mode, last in (("immediate", "RECOVERED"), ("summary", "INFO")):
            with self.subTest(mode):
                for minute in range(0, 70, 10):
                    self.scan(minute, isolated("leaf-03") if minute else None, mode)
                self.assertEqual([severity for _minute, severity, _text in self.scan(70, mode=mode)], [last])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_what_comes_and_goes_beside_an_old_issue_is_told(self):
        """The summary that said it was over waited for the next time, and so did the one that would have named it."""
        old, lost = SummarySaysWhatIsNewTests.LINK, SummarySaysWhatIsNewTests.LOST
        for every, begin, more, line in ((2, 10, {"reports": {**old, **lost}}, "[CRITICAL] Routes: 1 VRF without its BGP routes (leaf-04 infra)"),
                                         (3, 20, {"unreachable": ["leaf-07"]}, "[CRITICAL] Assets: 1 devices unreachable (leaf-07)"),
                                         (3, 10, {"stats": {"lldp": {"failed": 1, "issue_signature": "a" * 64, "issue_grades": {"leaf-02/swp7": 2}}}},
                                          "[CRITICAL] 🔗 LLDP Topology: 1 failed connections")):
            with self.subTest(line):
                self.sent.clear()
                self.scan(0, old)
                for minute in range(10, 1450, 10):
                    self.scan(minute, **{"reports": old, **(more if minute >= begin and not (minute - begin) % (10 * every) else {})})
                self.assertEqual([lines[0] for _minute, _severity, lines in self.sent[1:]], [line])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_one_that_stays_and_one_that_comes_and_goes(self):
        for mode in ("immediate", "summary"):
            with self.subTest(mode):
                self.sent.clear()
                self.scan(0, mode=mode)
                for scan in range(1, 145):
                    self.scan(10 * scan, isolated(*["leaf-03", "leaf-05"][:2 - scan % 2]), mode)
                self.assertEqual([severity for minute, severity, _text in self.sent if minute], ["CRITICAL"] * 2)
                # The one that comes and goes stays away. The summary says so after an hour, the other one is still there
                self.sent.clear()
                for minute in range(1450, 1530, 10):
                    self.scan(minute, isolated("leaf-03"), mode)
                self.assertEqual([minute for minute, *_ in self.sent], [1500] * (mode == "summary"))
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_two_that_come_and_go_by_turns(self):
        turns = (["leaf-03", "leaf-05"], [], ["leaf-03"], [], ["leaf-05"], [])
        for mode, most in (("immediate", 2), ("summary", 6)):       # 48 and 71
            self.sent.clear()
            for scan in range(145):
                self.scan(10 * scan, isolated(*turns[scan % 6]), mode)
            self.assertLessEqual(len(self.sent), most, mode)
            for path in (self.root / "alert-states").iterdir():
                path.unlink()

    def test_what_was_there_for_long_and_comes_back_is_told(self):
        """Hours between two looks are no hour in which it was away."""
        for mode in ("immediate", "summary"):
            with self.subTest(mode):
                self.scan(0, mode=mode)
                self.assertEqual([len(self.scan(minute, isolated(*names), mode)) for minute, names in (
                    (10, ["leaf-03", "leaf-05"]), (500, ["leaf-03", "leaf-05"]), (1000, ["leaf-05"]), (1070, ["leaf-03", "leaf-05"]))],
                    [1, 0, int(mode == "summary"), 1])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_a_scheduled_summary_does_not_wait_for_it(self):
        self.scan(0, isolated("leaf-03"))
        checker = check_alerts.NFAAlerts(self.root)
        checker.due_summary_slot, checker.due_weekly_slot = lambda: "2026-12-31 09:00", lambda: None
        with mock.patch("time.time", lambda: self.start + 3600):
            self.assertEqual([checker.should_send_summary_alert("other", due=due, include_schedule=schedule) for due in (True, False) for schedule in (True, False)],
                             [True, True, True, False])

    def test_one_of_two_that_is_well_again_is_no_alarm(self):
        self.assertEqual([len(self.scan(minute, isolated(*names), "immediate")) for minute, names in (
            (0, []), (10, ["leaf-03", "leaf-05"]), (60, ["leaf-05"]), (120, ["leaf-05"]), (180, []))], [0, 1, 0, 0, 1])
        self.assertEqual(self.sent[-1][1], "RECOVERED")


class SummarySaysWhatIsNewTests(Site):
    OLD = {"hardware": {"critical": 1, "warnings": 2}, "log": {"critical": 4}, "bgp": {"critical": 1, "down": 1}, "ber": {"critical": 2},
           "link-flap": {"critical": 1}, "duplicate": {"active": 3}}
    LINK = {"fabric-check": {"open_checks": [["mtu-mismatch", [["leaf-01", "swp1"], ["spine-01", "swp3"]]]]}}
    LOST = {"routes": {"open_losses": [{"device": "leaf-04", "vrf": "infra", "kind": "bgp-lost"}]}}

    def test_the_new_one_stands_first(self):
        self.assertEqual(len(self.scan(0, self.LINK, stats=self.OLD)), 1)
        ((_minute, _severity, lines),) = self.scan(60, {**self.LINK, **self.LOST}, stats=self.OLD)
        self.assertEqual(lines[:2], ["[CRITICAL] Routes: 1 VRF without its BGP routes (leaf-04 infra)",
                                     "[CRITICAL] Fabric Check: 1 MTU mismatch (leaf-01/swp1 ↔ spine-01/swp3)"])
        self.assertEqual(lines[2], "[CRITICAL] 🔥 Hardware: 1 devices with critical issues")      # the counts of the blocks above come last
        ((_minute, _severity, lines),) = self.scan(120, {**self.LINK, **self.LOST}, stats=self.OLD, unreachable=["leaf-07"])
        self.assertEqual(lines[0], "[CRITICAL] Assets: 1 devices unreachable (leaf-07)")

    def test_fifteen_lines(self):
        everything = {name: {"critical": 1, "warnings": 1, "unknown": 1, "errors": 1, "down": 1, "stale": 1, "coverage_partial": 1}
                      for name in ("hardware", "log", "bgp", "ber", "link-flap", "optical")}
        ((_minute, _severity, lines),) = self.scan(0, {**self.LINK, **self.LOST}, stats=everything)
        self.assertEqual(len(lines), 16)
        self.assertRegex(lines[-1], r"^\.\.\. and \d+ more issues$")

    def test_a_service_is_named_and_each_one_counts(self):
        hot = {"hardware": {"warnings": 1}}
        self.assertEqual(self.scan(0, stats=hot)[0][2], ["[WARNING] Hardware: 1 devices with warnings"])
        nvued = {"leaf-04": {"nvued": services.STOPPED}}
        self.assertEqual(self.scan(60, stats={"hardware": {"warnings": 2}}, stopped=nvued)[0][2],
                         ["[WARNING] nvued is not running on leaf-04", "[WARNING] Hardware: 2 devices with warnings"])
        self.assertEqual(self.scan(120, stats={"hardware": {"warnings": 2}}, stopped=nvued), [])
        two = {**nvued, "leaf-05": {"nvued": services.STOPPED, "frr": services.STOPPED}}
        self.assertEqual(self.scan(180, stats={"hardware": {"warnings": 1, "critical": 1}}, stopped=two)[0][2],
                         ["[CRITICAL] frr is not running on leaf-05", "[CRITICAL] 🔥 Hardware: 1 devices with critical issues",
                          "[WARNING] nvued is not running on leaf-04, leaf-05", "[WARNING] Hardware: 1 devices with warnings"])


if __name__ == "__main__":
    unittest.main()
