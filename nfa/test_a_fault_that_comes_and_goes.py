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
import random
import re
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

    recovery = "true"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root, self.start, self.sent, self.titles = Path(temporary.name), time.time(), [], []
        (self.root / "monitor-results/summary").mkdir(parents=True)
        (self.root / "monitor-results/hardware-data").mkdir()

    def scan(self, minute, reports=None, mode="summary", stats=None, unreachable=(), stopped=None, monday=None):
        """The messages of the scan: [(minute, severity, the lines or the text)]; *monday*: the weekly report is due"""
        (self.root / "notifications.yaml").write_text(
            "notifications: {enabled: true, slack: {enabled: true, webhook: 'https://example.invalid/x'}}\n"
            f"alert_strategy: {{mode: {mode}}}\nfrequency: {{min_interval_minutes: 30, retry_interval_minutes: 5, send_recovery: {self.recovery}}}\n")
        now = self.start + 60 * minute
        for name, report in {**QUIET, **(reports or {})}.items():
            (self.root / f"monitor-results/summary/{name}-summary.json").write_text(json.dumps({"collection_status": "current", "generated_at": now, **report}))
        for name in LEAVES:
            (self.root / f"monitor-results/hardware-data/{name}_hardware.txt").write_text(services.sample(**(stopped or {}).get(name, {})))
        checker = check_alerts.NFAAlerts(self.root)
        checker.run_manifest, checker.get_inventory_devices = None, lambda: list(LEAVES)
        before, clock = len(self.sent), itertools.count()       # it does not stand still during a scan
        checker.send_notification = lambda title, message, severity, device, alert_type="": (self.titles.append(title) or self.sent.append(
            (minute, severity, message.partition("Open Issues:\n")[2].splitlines() if "Total Devices" in message else message)) or True)
        checker.due_summary_slot, checker.due_weekly_slot = lambda: None, lambda: monday
        with mock.patch("time.time", lambda: now + next(clock) / 1000), contextlib.redirect_stdout(io.StringIO()):
            if mode in ("immediate", "fabric", "duplicate", "lldp"):
                checker.get_duplicate_stats = lambda: defaultdict(int, coverage_current=8, coverage_expected=8, **(stats or {}).get("duplicate", {}))
                checker.get_lldp_stats_from_ini = lambda: {"total": 20, "failed": 0, "warnings": 0, "no_info": 0, **(stats or {}).get("lldp", {})}
                self.assertTrue({"immediate": checker.check_vni_alerts, "fabric": checker.check_fabric_check_alerts, "duplicate": checker.check_duplicate_alerts,
                                 "lldp": checker.check_lldp_alerts}[mode]())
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
                    self.assertTrue(checker.send_summary_alert(list(LEAVES), include_schedule=bool(monday), evaluate_change_thresholds=mode == "change_only"))
        return self.sent[before:]


class SecondCriticalTests(Site):
    """The settings NFA comes with: critical log lines and flapping ports counted as "some", and a second one was told at nine in the morning."""

    DOWN, OOM = "bgpd[7]: neighbor swp{} Down", "kernel: Out of memory: Killed process {} (switchd)"

    def told(self, minute, lines=None, flaps=None, at=None, clock=False, quiet=False, read=LEAVES):
        """The line about them of the summary that this scan sends, or None. *at*: when each line was written, *clock*: with these
        times; *quiet*: the one about lines that have left the report; *read*: the switches of this scan."""
        lines, flaps = lines or {}, flaps or {}
        recent = {leaf: [f"[CRITICAL] Dec 31 03:0{number}:00 {leaf} {text}" for number, text in enumerate(texts)] for leaf, texts in lines.items()}
        with mock.patch.object(check_alerts.NFAAlerts, "_load_log_summary", lambda _self: {"recent_messages": recent, "recent_at": at or {}, "coverage": {"current_devices": read}}), \
                mock.patch.object(check_alerts.NFAAlerts, "get_device_flap_counts", lambda _self, device, **_more: flaps.get(device, {})):
            sent = self.scan(minute, stats={"log": {"critical": sum(map(len, lines.values()))}, "link-flap": {"critical": sum(map(len, flaps.values()))}})
        return next((line if clock else re.sub(r"\b\d\d:\d\d (?=[a-z]+-\d+: )", "", line) for _minute, _severity, text in sent for line in text if ("Logs:" in line or "Link Flap:" in line) and ("[INFO]" in line) == quiet), "over") if sent else None

    def test_another_line_of_the_log(self):
        self.scan(0)
        one, two = self.DOWN.format(1), self.OOM.format(4242)
        self.assertEqual([self.told(minute, lines) for minute, lines in (
            (10, {"leaf-01": [one]}), (20, {"leaf-01": [one]}), (50, {"leaf-01": [one], "leaf-02": [two]}), (90, {"leaf-01": [one], "leaf-02": [self.OOM.format(77)]}),
            (130, {"leaf-01": [one, self.DOWN.format(2)], "leaf-02": [two]}))], [
                f"[CRITICAL] Logs: 1 critical log entries (leaf-01: {one})", None, f"[CRITICAL] Logs: 2 critical log entries (leaf-02: {two}; leaf-01: {one})", None,
                f"[CRITICAL] Logs: 3 critical log entries (leaf-01: {self.DOWN.format(2)}; leaf-01: {one} (+1 more))"])
        # They leave the last three hours one by one: that the last one is gone is told
        self.assertEqual([self.told(minute, lines) for minute, lines in ((190, {"leaf-01": [self.DOWN.format(2)], "leaf-02": [two]}), (230, {"leaf-02": [two]}), (290, {}), (330, {}))],
                         [None, None, "over", None])
        self.assertEqual(self.told(400, {"leaf-02": [two]}), f"[CRITICAL] Logs: 1 critical log entries (leaf-02: {two})")

    def test_a_line_that_is_written_every_few_hours_is_told_each_time(self):
        """The kernel killed switchd every 3 h 20 min: of seven times the summary told four, one of them hours later, as something that comes and goes."""
        self.scan(0)
        told = []
        for minute in range(10, 1300, 10):
            since = (minute - 10) % 200         # the report has it for three hours
            line = self.told(minute, {"leaf-02": [self.OOM.format(minute)]} if since < 180 else {}, at={"leaf-02": [self.start + 60 * (minute - since) - 30]})
            if line and line.startswith("[CRITICAL]"):
                told.append(minute)
        self.assertEqual(told, [10, 210, 410, 610, 810, 1010, 1210])
        # One that others pushed out of the report for a scan was not written again
        self.told(1500, {})
        disk, at = {"leaf-01": ["smartd[8]: FAILED SMART self-check"]}, {"leaf-01": [self.start + 60 * 1990], "leaf-02": [self.start + 60 * 1990]}
        self.assertEqual([self.told(2000 + 10 * age, disk if age == 5 else {**disk, "leaf-02": [self.OOM.format(7)]}, at=at) is not None for age in range(9)],
                         [True] + [False] * 8)

    def test_a_line_says_when_it_was_written(self):
        """It is in the report for three hours: "neighbor ... (isp-a) Down" stood in the summary of 23:33, of a session that was up again since 22:45."""
        link, now = "kernel: bond{0}: (slave swp{0}): link status definitely down, disabling slave", int(time.time())
        written = lambda ago: time.strftime("%H:%M", time.localtime(now - 60 * ago))
        self.scan(0)
        one = {"leaf-01": [self.DOWN.format(1)], "leaf-02": [link.format(4)], "leaf-03": [link.format(5)]}
        self.assertEqual(self.told(10, one, at={"leaf-01": [now - 60 * 71], "leaf-02": [now - 60 * 40], "leaf-03": [now - 60 * 9]}, clock=True),
                         f"[CRITICAL] Logs: 3 critical log entries ({written(71)} leaf-01: {self.DOWN.format(1)}; 2 links, as {written(9)} leaf-03: {link.format(5)})")
        rack = {**one, "leaf-04": [link.format(number) for number in range(1, 9)]}
        self.assertIn(f"({written(8)} leaf-04: 8+ links, as {link.format(8)}; ",
                      self.told(90, rack, at={"leaf-04": [now - 60 * (9 - number) for number in range(1, 9)]}, clock=True))

    def test_what_has_no_line_any_more_is_not_over(self):
        """A rack went dark at 02:04 and stayed dark, and no other page sees hosts of a "listen range": 05:13 blue, "no open issue", was the last word."""
        link, disk = "kernel: bond{0}: (slave swp{0}): link status definitely down, disabling slave", "smartd[8]: Device: /dev/sda in PSU2 bay, FAILED SMART self-check"
        session = "bgpd[7]: %ADJCHANGE: neighbor 192.0.2.5(isp-a) in vrf default Down BFD down initiated"
        self.scan(0)
        self.told(10, {"leaf-07": [link.format(number) for number in range(1, 10)], "leaf-02": [disk]}, at={"leaf-07": [50000 + number for number in range(9)], "leaf-02": [50100]})
        self.assertEqual(self.told(200, {}, quiet=True), "[INFO] Logs: no new line for three hours, which does not say that it is over: "
                         "links of leaf-07, leaf-02: smartd[#]: Device: /dev/sda in PSU2 bay, FAILED SMART self-check")
        self.assertEqual([self.told(230, {}, quiet=True), self.told(300, {"leaf-01": [session]}, quiet=True)], [None, "over"])       # said once
        self.assertEqual(self.told(500, {}, quiet=True), "over")        # of a session the BGP report knows
        # The switch has died, or was only not read: half an hour after the line nobody knows what else its log says
        self.told(600, {"leaf-02": [disk], "leaf-03": [disk]})
        self.assertEqual(self.told(640, {}, quiet=True, read=LEAVES[2:]), "[INFO] Logs: no new line for three hours, which does not say that it is over: "
                         "leaf-03: smartd[#]: Device: /dev/sda in PSU2 bay, FAILED SMART self-check")

    def test_that_the_last_line_is_old_is_no_news_beside_a_fault(self):
        """A leaf died at 02:04: 05:13 one more red summary, and nothing in it was new."""
        for number, bad in enumerate(({"stats": {"hardware": {"critical": 1}}}, {"unreachable": ("leaf-03",)}, {"stats": {"hardware": {"warnings": 1}}},
                                      {"stats": {"hardware": {"unknown": 2}}})):
            line = {"leaf-01": [self.OOM.format(7)]}
            scan = lambda minute: self.scan(1000 * number + minute, **{**bad, "stats": {"log": {"critical": len(line)}, **bad.get("stats", {})}})
            with self.subTest(bad), mock.patch.object(check_alerts.NFAAlerts, "_load_log_summary", lambda _self: {
                    "recent_messages": {leaf: [f"[CRITICAL] Dec 31 03:00:00 {leaf} {text}" for text in texts] for leaf, texts in line.items()}}):
                self.scan(1000 * number)
                self.assertTrue(scan(10))
                line.clear()
                self.assertEqual(bool(scan(200)), number > 1)       # beside a warning it is, also beside two: that was the last critical thing

    def test_another_port_that_flaps(self):
        self.scan(0)
        self.assertEqual([self.told(minute, flaps=flaps) for minute, flaps in (
            (10, {"leaf-01": {"swp1": 24, "swp2": 3}}), (50, {"leaf-01": {"swp1": 31}, "leaf-03": {"swp9": 40}}), (90, {"leaf-03": {"swp9": 22}}), (180, {}))], [
                "[CRITICAL] Link Flap: 2 problematic ports (leaf-01 swp1: 24 in the last hour)",
                "[CRITICAL] Link Flap: 2 problematic ports (leaf-03 swp9: 40 in the last hour; leaf-01 swp1: 31 in the last hour)", None, "over"])

    def test_the_first_scan_after_an_update_tells_nothing_twice(self):
        """0.1.86 kept no names of them."""
        self.scan(0)
        self.told(10, {"leaf-01": [self.DOWN.format(1)]})
        path = self.root / "alert-states/network_summary_last_summary.known"
        last, said, rows = json.loads(path.read_text())
        path.write_text(json.dumps([last, {name: grade for name, grade in said.items() if "log line" not in name and name != check_alerts.NFAAlerts.NAMED},
                                    [row for row in rows if "log line" not in row[0]]]))
        both = {"leaf-01": [self.DOWN.format(1)], "leaf-02": [self.OOM.format(4)]}
        self.assertEqual([self.told(50, both), self.told(90, both)], [None, None])
        self.assertIn("leaf-03: x[1]: y", self.told(130, {**both, "leaf-03": ["x[1]: y"]}))

    def test_servers_that_reboot_are_no_summary_each(self):
        """In a network where nothing was wrong 44 reboots a day made 34 red summaries: each bond was a line of its own."""
        link = "kernel: bond{0}: (slave swp{0}): link status definitely down, disabling slave"
        self.scan(0)
        sent = [self.told(10 + 40 * number, {f"leaf-0{1 + number % 4}": [link.format(number)], f"leaf-0{1 + (number + 1) % 4}": [link.format(number + 1)]}) for number in range(12)]
        self.assertEqual([bool(line) for line in sent], [True] + [False] * 11)
        # What else is critical is told beside them, and first
        two = {"leaf-01": [self.OOM.format(7), link.format(20), link.format(22)], "leaf-02": [link.format(21)]}
        self.assertIn(f"(leaf-01: {self.OOM.format(7)}; 3 links, as leaf-02: ", self.told(500, two))

    def test_servers_that_speak_bgp(self):
        """Hosts with FRR, and DPUs, have a session with their leaf in place of a bond: 36 red summaries a day."""
        down = "bgpd[7]: [PXVXG-TFNNT] %ADJCHANGE: neighbor {} in vrf default Down BFD down initiated"
        # The last two are neighbors of a "listen range": FRR writes them like any other, and their address is in no configuration
        for peer in ("swp{0}(server-{0})", "swp{0}s1.100(server-{0}.example.com)", "bond{0}(server-{0})", "10.0.0.{0}(node-{0})", "10.0.0.{0}(Unknown)"):
            with self.subTest(peer), mock.patch.object(check_alerts.NFAAlerts, "_configured_peers", lambda _self, _device: {"192.0.2.1", "isp"}):
                self.scan(0)
                self.assertEqual([bool(self.told(10 + 40 * number, {f"leaf-0{1 + number % 4}": [
                    f"bgpd[7]: [HZN6M-XRM1G] %NOTIFICATION: sent to neighbor {peer.format(number).partition('(')[0]} 6/10 (Cease/BFD Down) 0 bytes",
                    down.format(peer.format(number))]})) for number in range(12)], [True] + [False] * 11)
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_a_rack_that_goes_dark(self):
        """48 lines read as one cable. When a server elsewhere had rebooted an hour before there was no message at all."""
        link = "kernel: bond{0}: (slave swp{0}): link status definitely down, disabling slave"
        one, rack = {"leaf-01": [link.format(9)]}, lambda servers, *leaves: {leaf: [link.format(port) for port in range(1, servers + 1)] for leaf in leaves}
        self.scan(0)
        self.assertEqual(self.told(10, one), f"[CRITICAL] Logs: 1 critical log entries (leaf-01: {link.format(9)})")
        dark = {**one, **rack(12, "leaf-07", "leaf-08")}
        self.assertEqual(self.told(50, dark), f"[CRITICAL] Logs: 25 critical log entries (leaf-07: 12+ links, as {link.format(12)}; leaf-08: 12+ links, as {link.format(12)} (+1 more))")
        # Not again, and not when they leave the last three hours; seven of a switch are servers, however many switches there are
        self.assertEqual([self.told(90, dark), self.told(130, {**one, **rack(7, "leaf-02", "leaf-03", "leaf-04", "leaf-05")})], [None] * 2)
        self.assertIn("(leaf-06: 9+ links, as ", self.told(170, {**one, **rack(9, "leaf-06")}))

    def test_what_is_a_rack_and_what_is_a_server(self):
        """Eight lines are two servers with four cables each, or one with a session for each tenant: 12 red summaries a day where nothing was wrong."""
        link = "kernel: bond{0}: (slave swp{1}): link status definitely down, disabling slave"
        session = "bgpd[7]: %ADJCHANGE: neighbor swp{0}.10{1}(server-{0}) in vrf tenant{1} Down BFD down initiated"
        two = {"cables": [link.format(server, 4 * server + cable) for server in (1, 2) for cable in range(4)], "tenants": [session.format(server, tenant) for server in (1, 2) for tenant in range(1, 9)],
               # BGP on each of its cables, and no bond: one GPU server was a rack, 25 red summaries a day
               "ports": [f"bgpd[7]: %ADJCHANGE: neighbor swp{8 * server + port}(server-{server}) in vrf default Down BFD down initiated" for server in (1, 2) for port in range(8)]}
        for what, texts in two.items():
            with self.subTest(what):
                self.scan(0)
                self.told(10, {"leaf-01": [link.format(9, 36), session.format(9, 1)]})
                self.assertIsNone(self.told(50, {"leaf-01": [link.format(9, 36), session.format(9, 1)], "leaf-07": texts}))
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()
        # Five servers with four cables, as many as the report has room for, at once: a rack. Eight servers over a night are none
        link20 = [link.format(server, 4 * server + cable) for server in range(1, 6) for cable in range(4)]
        self.scan(0)
        self.told(10, {"leaf-01": [link.format(9, 36)]})
        self.assertIsNone(self.told(50, {"leaf-01": [link.format(9, 36)], "leaf-07": [link.format(port, port) for port in range(1, 10)]}, at={"leaf-01": [0], "leaf-07": [1200 * number for number in range(9)]}))
        self.assertIn("(leaf-07: 20+ links, as ", self.told(90, {"leaf-01": [link.format(9, 36)], "leaf-07": link20}, at={"leaf-01": [0], "leaf-07": [20000 + number for number in range(20)]}))

    def test_what_is_left_of_a_rack_is_no_news(self):
        """Its lines leave the report one after the other, three hours later: seven of them were "links" again, a name that no message had said."""
        link, times = "kernel: bond{0}: (slave swp{0}): link status definitely down, disabling slave", [50000 + 60 * number for number in range(20)]
        rack = lambda first: ({"leaf-07": [link.format(port) for port in range(first + 1, 21)]}, {"leaf-07": times[first:]})
        self.scan(0)
        self.assertIn("(leaf-07: 20+ links, as ", self.told(10, *rack(0)[:1], at=rack(0)[1]))
        self.assertEqual([self.told(minute, rack(first)[0], at=rack(first)[1]) for minute, first in ((50, 0), (180, 4), (190, 11), (200, 14), (240, 18))], [None] * 5)
        # The servers of a rack that reboot again and again, or one after the other for hours: 36 red summaries a day, all with the same words
        self.told(300)
        sent = []
        for minute in range(400, 1000, 40):
            seen = [number for number in range(60 * (minute - 180), 60 * minute, 150) if number >= 24000]       # one every 150 seconds, in the three hours of the report
            sent.append(self.told(minute, {"leaf-07": [link.format(number // 150 % 16) for number in seen][-16:]} if seen else {}, at={"leaf-07": seen[-16:]}))
        self.assertEqual([line and line.partition(" log entries ")[2][:22] for line in sent], [None, "(leaf-07: 13+ links, a"] + [None] * 13)

    def test_the_provider_beside_a_spine_that_reboots(self):
        """leaf-01 stands for a spine here: its sessions and one with the provider, all in the same ten minutes, and the provider was in no message."""
        down = "bgpd[7]: %ADJCHANGE: neighbor {} in vrf default Down BGP Notification received"
        self.scan(0)
        self.assertIn(f"(leaf-08: {down.format('192.0.2.5(isp-a)')}; ", self.told(10, {
            **{f"leaf-0{leaf}": [down.format("swp1(leaf-01)")] for leaf in range(2, 8)}, "leaf-01": [down.format(f"swp{leaf}(leaf-0{leaf})") for leaf in range(2, 8)],
            "leaf-08": [down.format("192.0.2.5(isp-a)")]}, at={"leaf-08": [500], "leaf-01": [100] * 6, **{f"leaf-0{leaf}": [100] for leaf in range(2, 8)}}))
        # Behind the same leaf as a rack of hosts that are configured by their address
        self.scan(400)
        hosts = [down.format(f"10.0.0.{host}(node-{host})") for host in range(1, 11)]
        with mock.patch.object(check_alerts.NFAAlerts, "_configured_peers", lambda _self, _device: {"192.0.2.5", *(f"10.0.0.{host}" for host in range(1, 11))}):
            self.assertIn(f"(leaf-08: {down.format('192.0.2.5(isp-a)')}; ", self.told(410, {"leaf-08": [*hosts, down.format("192.0.2.5(isp-a)")]}, at={"leaf-08": [100] * 10 + [500]}))
        # Two sessions between switches: each has one place, and not the first one both
        self.scan(800)
        ends = [("leaf-01", "swp1(leaf-03)"), ("leaf-03", "swp1(leaf-01)"), ("leaf-02", "swp2(leaf-04)"), ("leaf-04", "swp2(leaf-02)")]
        self.assertIn(f"(leaf-01: {down.format('swp1(leaf-03)')}; leaf-02: {down.format('swp2(leaf-04)')} (+2 more))"[:100], self.told(
            810, {leaf: [down.format(peer)] for leaf, peer in ends}, at={leaf: [100 + 100 * number] for number, (leaf, _peer) in enumerate(ends)}))

    def test_one_session_does_not_take_both_places(self):
        """A session with BFD dropped twice: four lines that were "there once", and in the same scan a disk began to fail, in no message of 28 hours."""
        self.scan(0)
        disk, down = "smartd[8]: Device: /dev/sda, FAILED SMART self-check", "bgpd[7]: [PXVXG-TFNNT] %ADJCHANGE: neighbor 10.0.0.{}({}) in vrf default Down {}"
        both = {end: [down.format(address, peer, reason) for reason in ("BFD down initiated", "BGP Notification received")]
                for end, address, peer in (("leaf-01", 1, "leaf-08"), ("leaf-08", 2, "leaf-01"))}
        self.assertIn(f"(leaf-07: {disk}; leaf-01: bgpd[7]: ", self.told(
            10, {**both, "leaf-07": [disk]}, at={"leaf-01": [100, 110], "leaf-08": [100, 110], "leaf-07": [500]}))

    def test_the_cause_on_one_switch_and_what_followed_on_another(self):
        """switchd of leaf-08 was killed. Its MLAG peer leaf-01 stands before it in the inventory and wrote two lines of its own: the cause was in no message of 28 hours."""
        self.scan(0)
        after = ["clagd[9]: Peer link is down; checking if the peer switch is alive.", "bgpd[7]: neighbor peerlink.4094 Down BFD down initiated"]
        self.assertIn(f"(leaf-08: {self.OOM.format(7)}; leaf-01: {after[0]} (+1 more))", self.told(
            10, {"leaf-01": after, "leaf-08": [self.OOM.format(7)]}, at={"leaf-01": [1000, 1001], "leaf-08": [998]}))

    def test_what_only_has_the_words_of_an_everyday_line(self):
        """The disk of a leaf fell off its bus, and no message of thirty hours said so: "a link went down" had been told an hour before."""
        everyday = ["kernel: bond9: (slave swp9): link status definitely down, disabling slave", "kernel: bond9: now running without any active interface!", "bgpd[7]: %ADJCHANGE: neighbor swp3(server-3) in vrf default Down Interface down"]
        for line in ("kernel: ata1: SATA link down (SStatus 1 SControl 300)", "kernel: peerlink: (slave swp49): link status definitely down, disabling slave",
                     "kernel: peerlink: now running without any active interface!",
                     "clagd[1690]: Peer link is down; checking if the peer switch is alive.", "bgpd[7]: %ADJCHANGE: neighbor 192.0.2.5(isp-link-2) in vrf default Down BGP Notification send",
                     "bgpd[7]: %ADJCHANGE: neighbor swp1(leaf-02.example.com) in vrf default Down Interface down"):
            with self.subTest(line):
                self.scan(0)
                self.told(10, {"leaf-01": [*everyday, line]})
                self.assertIn(f"leaf-07: {line}"[:119], self.told(50, {"leaf-01": [*everyday, line], "leaf-07": [line]}) or "")
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_why_it_broke_stands_before_what_followed(self):
        """switchd was killed, and seconds later its sessions went down: "10 critical log entries (... swp2 Down; ... swp1 Down (+8 more))"."""
        self.scan(0)
        self.assertIn(f"(leaf-02: {self.OOM.format(4)}; leaf-02: ", self.told(10, {"leaf-02": [self.OOM.format(4), *(self.DOWN.format(port) for port in range(1, 7))]}))
        # Two switches of one age run out of memory in one night: the cause is there twice, and the one line for their links stands for ten
        link = "kernel: bond{0}: (slave swp{0}): link status definitely down, disabling slave"
        both = {leaf: [self.OOM.format(4), *map(link.format, range(1, 6))] for leaf in ("leaf-03", "leaf-04")}
        self.assertIn(f"(leaf-03: {self.OOM.format(4)}; leaf-04: {self.OOM.format(4)} (+", self.told(250, both))
        # A spine dies as well, and the disk of a leaf begins to fail
        disk = "smartd[8]: FAILED SMART self-check"
        self.assertIn(f"(leaf-07: {disk}; ", self.told(500, {"leaf-07": [disk], **{f"leaf-0{leaf}": [self.DOWN.format(leaf)] for leaf in (1, 3, 4, 5, 6, 8)}}))

    def test_the_same_again_after_hours_beside_another(self):
        """The one at eleven at night was told at nine in the morning: the last summary had said the same at six in the evening."""
        line, port = {"leaf-05": ["x[1]: y"]}, {"leaf-05": {"swp5": 30}}
        for other, again in (({"lines": line}, {"lines": {**line, "leaf-02": [self.OOM.format(4)]}}), ({"flaps": port}, {"flaps": {**port, "leaf-01": {"swp1": 24}}})):
            with self.subTest(again):
                self.assertEqual([bool(self.told(minute, **case)) for minute, case in (
                    (0, other), (40, again), (80, again), (120, other), (300, other), (340, again), (350, again))],
                                 [True, True, False, False, False, True, False])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_a_count_that_is_away_is_not_one_of_an_older_version(self):
        """"Comes and goes, not there in this scan: critical link flaps", and the next port that flapped was in no message."""
        port = lambda leaf, name: {"flaps": {leaf: {name: 30}}}
        self.told(0)
        self.assertEqual([self.told(minute, **case) for minute, case in ((10, port("leaf-01", "swp1")), (20, {}), (40, port("leaf-01", "swp1")), (50, {}))][1:], [None] * 3)
        with mock.patch.dict(QUIET, isolated("leaf-03")):       # another fault sends the summary, while the port is quiet
            self.told(60)
            self.assertIn("Comes and goes, not there in this scan: critical link flaps", " ".join(self.sent[-1][2]))
            self.assertIn("leaf-04 swp9: 30 in the last hour", self.told(100, **port("leaf-04", "swp9")) or "nothing")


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

    def test_there_for_a_little_more_than_an_hour(self):
        """Away for ten minutes of every eighty: each end and each begin was told, 36 messages a day."""
        for mode in ("immediate", "summary"):
            with self.subTest(mode):
                self.sent.clear()
                for scan in range(145):
                    self.scan(10 * scan, isolated("leaf-03") if scan % 8 else None, mode)
                self.assertEqual([severity for minute, severity, _text in self.sent if minute], ["CRITICAL", "RECOVERED" if mode == "immediate" else "INFO", "CRITICAL"])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_back_soon_after_its_end_was_told(self):
        """The end is told after an hour, and what was told was known for seventy minutes: nobody heard of it for one hour more."""
        for minute, there in enumerate([1, 0, 0, 1, 0, 0, 1] + [0] * 12 + [1] * 3):
            self.scan(5 * minute, isolated("leaf-03") if there else None)
        self.assertEqual([(minute, severity) for minute, severity, _lines in self.sent], [(0, "CRITICAL"), (90, "INFO"), (95, "CRITICAL")])

    def test_two_that_come_and_go_by_turns(self):
        turns = (["leaf-03", "leaf-05"], [], ["leaf-03"], [], ["leaf-05"], [])
        for mode, most in (("immediate", 2), ("summary", 6)):       # 48 and 71
            self.sent.clear()
            for scan in range(145):
                self.scan(10 * scan, isolated(*turns[scan % 6]), mode)
            self.assertLessEqual(len(self.sent), most, mode)
            for path in (self.root / "alert-states").iterdir():
                path.unlink()

    def test_there_in_one_scan_of_every_hour(self):
        """What a job at :17 of every hour does. The scans come a little early or late, and every second one was news."""
        chance = random.Random(1)
        for minute in range(0, 1440, 10):
            self.scan(minute + chance.uniform(-0.7, 0.7), isolated("leaf-03") if minute % 60 == 10 else None, "immediate")
        self.assertEqual([severity for _minute, severity, _text in self.sent], ["CRITICAL", "RECOVERED", "CRITICAL"])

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

    def test_one_that_was_away_when_the_others_were_told(self):
        """The message about leaf-05 did not name leaf-03, so that was over for its reader. It came back, and stayed."""
        both, first, second = ["leaf-03", "leaf-05"], ["leaf-03"], ["leaf-05"]
        for story, told in (
                ([(10, first), (20, []), (40, second), (50, both), (60, second), (75, both), (85, both), (300, both)], [1, 0, 1, 0, 0, 1, 0, 0]),
                # One that came and went before is told when it has stayed for an hour
                ([(10, first), (20, []), (30, first), (40, []), (50, second), (60, both), (70, second), (80, both), (130, both), (140, both), (150, both)],
                 [1, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0])):
            with self.subTest(story):
                self.scan(0, mode="immediate")
                self.assertEqual([len(self.scan(minute, isolated(*names), "immediate")) for minute, names in story], told)
                self.assertIn("leaf-03", self.sent[-1][2])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_a_summary_names_what_comes_and_goes(self):
        """It went out in a scan in which the routes were there, and said "no open issue" until the evening."""
        link, lost = SummarySaysWhatIsNewTests.LINK, SummarySaysWhatIsNewTests.LOST
        routes, mtu = "[CRITICAL] Routes: 1 VRF without its BGP routes (leaf-04 infra)", "[CRITICAL] Fabric Check: 1 MTU mismatch (leaf-01/swp1 ↔ spine-01/swp3)"
        for later, told in (([(150, {**link, **lost})], {150: [routes, mtu]}),       # there for an hour: that is something else
                            ([(130, link)], {130: [mtu]})):                             # and so is that it is gone for one
            with self.subTest(told):
                self.sent.clear()
                for minute, reports in ((0, {}), (10, lost), (20, {}), (30, lost), (40, {}), (50, lost), (60, link), (70, {**link, **lost}), *(
                        [(80, link), (90, {**link, **lost}), (140, {**link, **lost})] if 150 in told else [(80, link), (120, link)]), *later):
                    self.scan(minute, reports)
                self.assertEqual({minute: lines for minute, _severity, lines in self.sent if minute > 50}, {
                    60: [mtu, "[WARNING] Comes and goes, not there in this scan: routes of leaf-04 infra"], **told})
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_the_names_of_what_comes_and_goes(self):
        ends = [["leaf-01", "swp1"], ["spine-01", "swp3"]]
        for more, name in (
                # What the summary only counts, like a power supply that comes and goes
                ({"stats": {"hardware": {"critical": 2}}}, "critical hardware issues"), ({"stats": {"duplicate": {"active": 1}}}, "duplicate addresses"),
                ({"stats": {"ber": {"critical": 1}, "link-flap": {"warnings": 3}}}, "critical BER, link flaps"),
                ({"reports": isolated("leaf-03")}, "isolated VNIs leaf-03 100102"), ({"unreachable": ["leaf-07"]}, "leaf-07 unreachable"),
                ({"stopped": {"leaf-05": {"frr": services.STOPPED}}}, "frr is not running on leaf-05"),
                ({"reports": {"fabric-check": {"open_checks": [["mtu-mismatch", ends]]}}}, "mtu mismatch leaf-01/swp1 ↔ spine-01/swp3"),
                ({"stats": {"lldp": {"failed": 1, "issue_signature": "a" * 64, "issue_grades": {"leaf-02/swp7": 2}}}}, "LLDP leaf-02/swp7"),
                ({"reports": {"evpn-mh": {**QUIET["evpn-mh"], "mlag_open": [{"switches": ["leaf-01", "leaf-02"], "severity": "critical", "cause": "x"}]}}}, "MLAG leaf-01/leaf-02"),
                ({"reports": {"evpn-mh": {**QUIET["evpn-mh"], "es_open": [{"esi": "03:44:38:39:be:ef:aa:00:00:01", "switches": ["leaf-01", "leaf-02"], "bond": "bond1", "cause": "x"}]}}},
                 "EVPN Multihoming leaf-01/leaf-02 (03:44:38:39:be:ef:aa:00:00:01)"),
                # What was critical stands first
                ({"stats": {"ber": {"warnings": 3}, "link-flap": {"warnings": 3}}, "unreachable": ["leaf-07"]}, "leaf-07 unreachable, BER warnings, link flaps")):
            with self.subTest(name):
                self.sent.clear()
                for minute in range(0, 60, 10):
                    self.scan(minute, **(more if minute // 10 % 2 else {}))
                self.scan(60, stats={"log": {"critical": 1}})
                self.assertEqual(self.sent[-1][2][-1], f"[WARNING] Comes and goes, not there in this scan: {name}")
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_a_neighbor_that_comes_and_goes(self):
        """A warning in its first minutes, critical after them, and well again: two or three summaries in every hour."""
        row = {"neighbor_name": "spine-02(swp2)", "peer_hostname": "spine-02", "interface": "swp2", "address_family": "IPv4 Unicast", "state": "established"}
        shut = {**row, "neighbor_name": "old-fw(swp9)", "peer_hostname": "old-fw", "interface": "swp9", "state": "idle", "admin_down": True}
        for beside in ([], [shut]):
            with self.subTest(beside=len(beside)):
                self.sent.clear()
                for scan in range(145):
                    minutes = 10 * (scan % 6) - 8       # 0 of 6: it is up
                    lost = {**row, "state": "active", "down_since": self.start + 600 * scan - 60 * minutes} if minutes > 0 else row
                    (self.root / "monitor-results/bgp_history.json").write_text(json.dumps({"current_bgp_stats": {"leaf-05": {"neighbors": [lost, *beside]}}}))
                    self.scan(10 * scan, stats={"bgp": {"critical": int(minutes >= 5), "warnings": int(0 < minutes < 5) + len(beside), "down": int(minutes > 0) + len(beside)}})
                self.assertLessEqual(len(self.sent), 6, [(minute, lines) for minute, _severity, lines in self.sent])
                self.assertIn(["[CRITICAL] BGP: 1 critical neighbors (leaf-05 lost spine-02)"], [lines[:1] for _minute, _severity, lines in self.sent])
                self.assertEqual(next(lines for _minute, _severity, lines in self.sent if lines),
                                 ["[WARNING] BGP: 1 warning-state neighbors" + (" (shut down: leaf-05 with old-fw)" if beside else " (leaf-05 lost spine-02)")])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_there_are_fewer_critical_ones_at_this_moment(self):
        """Three ports were critical in every second scan. In that of 9:00 it was one, and the summary said so."""
        ber = lambda count: {"ber": {"critical": count}}
        for minute in range(0, 60, 10):
            self.scan(minute, stats=ber(3 if minute // 10 % 2 else 1))
        self.assertEqual(self.scan(60, stats={**ber(1), "log": {"critical": 1}})[0][2][-1], "[WARNING] Comes and goes, not there in this scan: more critical BER")
        self.assertEqual([len(self.scan(minute, stats={**ber(count), "log": {"critical": 1}})) for minute, count in ((70, 3), (120, 1), (130, 1), (170, 1))],
                         [0, 0, 1, 0])       # an hour without more of them is something else
        self.assertEqual(self.sent[-1][2], ["[CRITICAL] Logs: 1 critical log entries", "[CRITICAL] BER: 1 ports with critical errors"])

    def test_a_neighbor_that_was_told_as_a_warning(self):
        """It was named when it was lost, beside one that is critical. That it is critical now as well was no news."""
        lost = lambda peer, since, vrf="default": {"neighbor_name": f"{peer}(swp{peer[-1]})", "peer_hostname": peer, "interface": f"swp{peer[-1]}", "vrf": vrf,
                                                   "state": "active", "down_since": self.start + 60 * since}
        def told(minute, critical, warnings, *rows):
            (self.root / "monitor-results/bgp_history.json").write_text(json.dumps({"current_bgp_stats": {"leaf-05": {"neighbors": list(rows)}}}))
            return [line for *_message, lines in self.scan(minute, stats={"bgp": {"critical": critical, "warnings": warnings, "down": len(rows)}}) for line in lines]
        rows = lost("spine-01", -90), lost("spine-02", -2)
        self.assertEqual(told(0, 1, 2, *rows), ["[CRITICAL] BGP: 1 critical neighbors (leaf-05 lost spine-01)", "[WARNING] BGP: 2 warning-state neighbors (leaf-05 lost spine-02)"])
        self.assertEqual([told(10, 2, 1, *rows), told(40, 2, 1, *rows)], [[], [
            "[CRITICAL] BGP: 2 critical neighbors (leaf-05 lost spine-02, leaf-05 lost spine-01)", "[WARNING] BGP: 1 warning-state neighbors"]])
        # One firewall in two VRFs
        self.assertEqual(told(90, 2, 0, lost("fw-01", 0, "blue"), lost("fw-01", 0, "red")),
                         ["[CRITICAL] BGP: 2 critical neighbors (leaf-05 lost fw-01 (swp1, VRF blue), leaf-05 lost fw-01 (swp1, VRF red))"])

    def test_another_neighbor_is_another_fault(self):
        """spine-01 is back and spine-02 is lost: one critical neighbor before and after, and no word of it."""
        for minute, spine in ((0, "spine-01"), (60, "spine-02")):
            (self.root / "monitor-results/bgp_history.json").write_text(json.dumps({"current_bgp_stats": {"leaf-05": {"neighbors": [
                {"neighbor_name": f"{spine}(swp1)", "peer_hostname": spine, "interface": "swp1", "state": "active", "down_since": self.start - 3600}]}}}))
            ((_minute, _severity, lines),) = self.scan(minute, stats={"bgp": {"critical": 1, "down": 1}})
            self.assertEqual(lines, [f"[CRITICAL] BGP: 1 critical neighbors (leaf-05 lost {spine})"])

    def test_a_session_that_was_shut_at_the_other_end(self):
        """Somebody had shut it on the leaf, and the message named the spine alone: "spine-03 lost leaf-05"."""
        def rows(leaf, more=()):
            lost = {"neighbor_name": "leaf-05(swp2s0)", "peer_hostname": "leaf-05", "interface": "swp2s0", "state": "active", "down_since": self.start - 3600}
            return {"leaf-08": {"neighbors": [lost, *more]}, "leaf-05": {"neighbors": leaf}}
        shut = {"neighbor_name": "leaf-08(swp43s0)", "interface": "swp43s0", "state": "idle", "admin_down": True}
        # The same over another cable: that one is down because of something else
        second = {**shut, "neighbor_name": "leaf-08(swp44s0)", "interface": "swp44s0", "admin_down": False}
        up = {**second, "state": "established"}
        for leaf, more in (([shut], " (shut down on leaf-05)"), ([shut, up], " (shut down on leaf-05)"), ([shut, second], ""), ([second], ""), ([], ""),
                           ([{**shut, "neighbor_name": "swp43s0"}], ""), ([{**shut, "neighbor_name": "spine-01(swp43s0)"}], "")):
            with self.subTest(leaf=leaf):
                self.sent.clear()
                (self.root / "monitor-results/bgp_history.json").write_text(json.dumps({"current_bgp_stats": rows(leaf)}))
                ((_minute, _severity, lines),) = self.scan(0, stats={"bgp": {"critical": 1, "down": 1}})
                self.assertRegex(lines[0], rf"leaf-08 lost leaf-05{re.escape(more)}[,)]")       # a cable is down for both ends
                checker = check_alerts.NFAAlerts(self.root)
                checker._bgp_current_stats = rows(leaf)
                with mock.patch("time.time", return_value=self.start):
                    self.assertEqual(checker._bgp_neighbors_text("leaf-08", "CRITICAL"), f"leaf-08 lost leaf-05 (swp2s0), down for 60 minutes{more}")
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_the_hardware_of_a_second_switch(self):
        """One had been critical for weeks. That another one was as well, now and then, stood nowhere at 9:00, and a swap was no news."""
        broken = lambda *names: {"stats": {"hardware": {"critical": len(names)}}, "reports": {"hardware": {"critical_devices": sorted(names)}}}
        for minute in range(0, 200, 10):
            self.scan(minute, **broken("leaf-08", *["leaf-02"] * (minute >= 60 and minute // 10 % 2)))
        line = "[CRITICAL] 🔥 Hardware: {} devices with critical issues ({})"
        self.assertEqual([(minute, lines) for minute, _severity, lines in self.sent], [
            (0, [line.format(1, "leaf-08")]), (70, [line.format(2, "leaf-02, leaf-08")])])
        self.scan(200, **{**broken("leaf-08"), "unreachable": ["leaf-07"]})
        self.assertEqual(self.sent[-1][2][-1], "[WARNING] Comes and goes, not there in this scan: critical hardware on leaf-02")
        self.scan(400, **broken("leaf-08"))
        self.scan(440, **broken("leaf-05"))
        self.assertEqual(self.sent[-1][2], [line.format(1, "leaf-05")])

    def test_the_port_with_errors_by_its_name(self):
        """"BER: 1 ports with critical errors" for five days, and no summary said which port; that another one had taken its place was no news."""
        def bad(*names, known=True):
            return {"stats": {"ber": {"critical": len(names)}}, "reports": {"ber": {"critical_names": sorted(names)} if known else {}}}
        line = "[CRITICAL] BER: {} ports with critical errors"
        self.scan(0)
        self.assertEqual(self.scan(10, **bad("leaf-05 swp3", known=False))[0][2], [line.format(1)])         # a report of the version before
        self.assertEqual(self.scan(50, **bad("leaf-05 swp3")), [])                                          # its name is no news
        self.assertEqual(self.scan(90, **bad("leaf-05 swp3", "leaf-07 swp1s0"))[0][2], [line.format(2) + " (leaf-07 swp1s0, leaf-05 swp3)"])        # the new one first
        self.assertEqual(self.scan(130, **bad("leaf-07 swp1s0", "leaf-08 swp9"))[0][2], [line.format(2) + " (leaf-08 swp9, leaf-07 swp1s0)"])
        self.assertEqual(self.scan(170, **bad("leaf-07 swp1s0", "leaf-08 swp9")), [])
        half = bad("leaf-07 swp1s0", "leaf-08 swp9")
        half["reports"]["ber"]["critical_names"].pop()              # the page of one run and the summary of another
        self.assertEqual(self.scan(210, **half)[0][2], [line.format(2)])
        self.assertEqual([len(self.scan(minute)) for minute in (250, 290)], [1, 0])                         # over, and told by its number only

    def test_the_new_one_of_many_stands_first(self):
        """Five ports were critical for weeks, a sixth joined them: a red summary at once, with the three first names of the alphabet and "(+3 more)"."""
        five = LEAVES[:5]
        for what, line, of in (
                ("ber", "BER: 6 ports with critical errors (leaf-08 swp9, ", lambda names: {"stats": {"ber": {"critical": len(names)}}, "reports": {"ber": {"critical_names": [f"{leaf} swp9" for leaf in names]}}}),
                ("hardware", "🔥 Hardware: 6 devices with critical issues (leaf-08, ", lambda names: {"stats": {"hardware": {"critical": len(names)}}, "reports": {"hardware": {"critical_devices": names}}}),
                ("assets", "Assets: 6 devices unreachable (leaf-08, ", lambda names: {"unreachable": names}),
                ("duplicate", "Duplicate IP: 6 active conflicts (leaf-08, ", lambda names: {"stats": {"duplicate": {"active": len(names), "active_ips": names}}})):
            with self.subTest(what):
                self.scan(0)
                self.scan(10, **of(five))
                self.assertIn("[CRITICAL] " + line, "\n".join(self.scan(50, **of([*five, "leaf-08"]))[0][2]))
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_a_silent_switch_that_its_neighbors_still_see(self):
        (self.root / "assets.ini").write_text("x")
        (self.root / "lldp-results").mkdir(exist_ok=True)
        (self.root / "lldp-results" / "lldp_neighbors.json").write_text(json.dumps({
            "neighbors": {"leaf-01": {"swp1": {"device": "leaf-07", "port": "swp1"}}}, "ports": {"leaf-01": {"swp1": {"oper": "UP"}}}}))
        self.scan(0)
        self.assertEqual(self.scan(40, unreachable=["leaf-07"])[0][2][0], "[CRITICAL] Assets: 1 devices unreachable (leaf-07); its neighbors still see it")
        self.assertEqual(self.scan(80, unreachable=["leaf-07", "leaf-08"])[0][2][0], "[CRITICAL] Assets: 2 devices unreachable (leaf-08, leaf-07); their neighbors still see leaf-07")
        # That they see it no longer is no news of its own
        (self.root / "lldp-results" / "lldp_neighbors.json").write_text("{}")
        self.assertEqual(self.scan(120, unreachable=["leaf-07", "leaf-08"]), [])

    def test_duplicate_addresses_that_come_and_go(self):
        """The summary knew one number for all of them: 28 a day for two, 40 for four. And no message named an address."""
        twice = lambda *hosts: {"duplicate": {"active": len(hosts), "active_ips": [f"10.1.0.{host} in VLAN 102" for host in hosts], "active_ip_signature": f"{sum(hosts):064}"}} if hosts else {}
        for mode, line in (("summary", "[CRITICAL] Duplicate IP: 2 active conflicts (10.1.0.7 in VLAN 102, 10.1.0.5 in VLAN 102)"), ("duplicate", "10.1.0.5 in VLAN 102")):
            with self.subTest(mode):
                self.sent.clear()
                for scan in range(1, 145):
                    self.scan(10 * scan, mode=mode, stats=twice(*(host for host, every in ((5, 2), (7, 3)) if scan % every == 0)))
                self.assertLessEqual(len(self.sent), 7)
                self.assertIn(line, str([text for _minute, _severity, text in self.sent]))
                self.sent.clear()
                for minute in range(1450, 1530, 10):
                    self.scan(minute, mode=mode)
                self.assertEqual([severity for _minute, severity, _text in self.sent], ["INFO" if mode == "summary" else "RECOVERED"])
                self.scan(1600, mode=mode, stats=twice(5))
                self.assertEqual(len(self.scan(1640, mode=mode, stats=twice(5, 9))), 1)
                self.assertRegex(str(self.sent[-1][2]), r"conflicts:? (2 )?\(10\.1\.0\.9 in VLAN 102, 10\.1\.0\.5 ")
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_without_messages_about_the_end(self):
        """send_recovery off: the end was noted without a word, and each return sent the message again, 72 a day."""
        self.recovery = "false"
        port = {"failed": 1, "issue_signature": "s1", "issue_grades": {"leaf-01/swp1": 2}}
        address = {"active": 1, "active_ip_signature": "s1", "active_ips": ["10.1.1.9 in VLAN 101"]}
        link = {"open_checks": [["mtu-mismatch", [["leaf-01", "swp1"], ["spine-01", "swp3"]]]], "mtu_mismatches": 1}
        for mode, reports, stats in (("lldp", {}, {"lldp": port}), ("duplicate", {}, {"duplicate": address}), ("immediate", isolated("leaf-03"), {}), ("fabric", {"fabric-check": link}, {})):
            with self.subTest(mode):
                self.sent.clear()
                self.scan(0, mode=mode)
                for minute in range(10, 1440, 10):
                    self.scan(minute, *((reports, mode, stats) if minute // 10 % 2 else (None, mode)))
                self.assertEqual(len(self.sent), 1)

    def test_a_switch_that_comes_and_goes_with_change_only(self):
        """"Online devices changed: 12 -> 11" in every second scan: 49 summaries a day."""
        for minute in range(0, 1440, 10):
            self.scan(minute, mode="change_only", unreachable=["leaf-07"] if minute // 10 % 2 else [])
        self.assertLessEqual(len(self.sent), 4)

    def test_the_warning_that_stays_takes_the_place_of_what_was_critical(self):
        check = lambda *kinds: {"fabric-check": {"open_checks": [[kind, [[f"leaf-0{number}", "swp1"], ["spine-01", "swp3"]]] for number, kind in enumerate(kinds, 1)],
                                                 "autoneg_mismatches": 1, "mtu_mismatches": int("mtu-mismatch" in kinds)}}
        both, one = check("autoneg-mismatch", "mtu-mismatch"), check("autoneg-mismatch")
        self.assertEqual([[severity for _minute, severity, _text in self.scan(minute, reports, "fabric")] for minute, reports in (
            (0, one), (40, both), (75, one), (85, both), (120, one), (125, both), (135, one), (175, one), (190, one), (200, one), (270, {}))],
            [["WARNING"], ["CRITICAL"], ["WARNING"], ["CRITICAL"], [], [], [], [], ["WARNING"], [], ["RECOVERED"]])

    def test_warnings_by_turns_do_not_keep_it_critical(self):
        """An MTU mismatch was repaired while two ports with another autoneg came and went: "critical" for days."""
        link = lambda kind, leaf: [kind, [[leaf, "swp1"], ["spine-01", "swp3"]]]
        for minute in range(0, 420, 10):
            broken = 100 <= minute < 160
            self.scan(minute, {"fabric-check": {"open_checks": [link("autoneg-mismatch", f"leaf-0{1 + minute // 10 % 2}"), *[link("mtu-mismatch", "leaf-03")] * broken],
                                                "autoneg_mismatches": 1, "mtu_mismatches": int(broken)}}, "fabric")
        self.assertEqual([minute for minute, severity, _text in self.sent if severity == "CRITICAL"], [100])
        self.assertEqual([severity for minute, severity, _text in self.sent if minute >= 160], ["WARNING"])
        self.assertLessEqual(self.sent[-1][0], 190)

    def test_a_port_that_loses_more_of_its_vlans(self):
        """It lacked VLAN 102, and a day later its whole trunk: nobody was told."""
        port = lambda lacks: {"fabric-check": {"open_checks": [["vlan-missing", [["leaf-02", "swp21"]]]], "vlans_missing": 1, "vlans_lacking": {"leaf-02 swp21": lacks}}}
        for mode in ("fabric", "summary"):
            with self.subTest(mode):
                self.assertEqual([len(self.scan(60 * hour, port(lacks), mode)) for hour, lacks in enumerate(
                    ("102", "102", "102-103", "102-104", "102-150", "102-150,200,210,220,230,240 (+30 more)", "102-150,200,210,220,230,240 (+60 more)"))],
                    [1, 0, 1, 0, 1, 1, 0])
                self.assertIn("leaf-02/swp21 VLANs 102-150,200,", str(self.sent[-1][2]))
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()

    def test_a_scheduled_summary_does_not_wait_for_it(self):
        self.scan(0, isolated("leaf-03"))
        checker = check_alerts.NFAAlerts(self.root)
        checker.due_summary_slot, checker.due_weekly_slot = lambda: "2026-12-31 09:00", lambda: None
        with mock.patch("time.time", lambda: self.start + 3600):
            self.assertEqual([checker.should_send_summary_alert("other", due=due, include_schedule=schedule) for due in (True, False) for schedule in (True, False)],
                             [True, True, True, False])

    def test_the_third_scan_comes_after_thirty_minutes(self):
        """It ends some seconds earlier or later than the first one. Every second summary waited for the fourth, ten minutes more."""
        for minutes, due in ((20, False), (26, False), (28, True), (29.9, True), (30.1, True)):
            with self.subTest(minutes):
                for path in (self.root / "alert-states").glob("*"):
                    path.unlink()
                self.scan(0, isolated("leaf-03"))
                checker = check_alerts.NFAAlerts(self.root)
                checker.due_summary_slot = checker.due_weekly_slot = lambda: None
                with mock.patch("time.time", lambda: self.start + 60 * minutes):
                    self.assertEqual(checker.should_send_summary_alert("other", due=True, severity_rank=0), due)
                    checker.config["frequency"]["min_interval_minutes"] = 60
                    self.assertFalse(checker.should_send_summary_alert("other", due=True, severity_rank=0))
                    checker.config["frequency"]["min_interval_minutes"] = 0
                    self.assertTrue(checker.should_send_summary_alert("other", due=True, severity_rank=0))

    def test_the_weekly_report_keeps_its_title(self):
        """The routes that come and go were there on Monday at 9:00 and away in the last message, and the report was one of many."""
        for minute in range(0, 70, 10):
            self.scan(minute, isolated("leaf-03") if minute // 10 % 2 else None)
        self.assertEqual(len(self.scan(70, isolated("leaf-03"), monday="2026-W53")), 1)
        self.assertEqual(self.titles[-1], "Network Health Summary (Weekly Report)")
        # That there is something new is what the title of another one says
        self.scan(110, isolated("leaf-03", "leaf-05"), monday="2027-W01")
        self.assertEqual(self.titles[-1], "Network Health Summary")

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

    def test_no_more_lines_than_a_message_has_room_for(self):
        everything = {name: {"critical": 1, "warnings": 1, "unknown": 1, "errors": 1, "down": 1, "stale": 1, "coverage_partial": 1}
                      for name in ("hardware", "log", "bgp", "ber", "link-flap", "optical")}
        self.assertEqual(check_alerts.NFAAlerts.SUMMARY_ISSUES, 25)
        with mock.patch.object(check_alerts.NFAAlerts, "SUMMARY_ISSUES", 15):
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
                          "[WARNING] nvued is not running on leaf-05, leaf-04", "[WARNING] Hardware: 1 devices with warnings"])


if __name__ == "__main__":
    unittest.main()
