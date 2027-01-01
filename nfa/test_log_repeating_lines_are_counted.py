#!/usr/bin/env python3
"""A line that comes again and again does not fill a section of the log sample.

Seen on a fabric of 572 switches, once every section held the newest lines
of its window:

- On 60 switches a proxy that had run out of connections wrote two warning
  lines every four seconds. The 60 lines of their warning section were the
  last two minutes of it: 3,579 of the 5,527 warning lines collected.
- A leaf and its spine, whose BGP session failed to come up once a second,
  filled the 200 lines of their routing section in under two minutes.
- Every NVUE apply left about 35 lines, most of them the same from one apply
  to the next: 8,238 lines where there had been 8.

Of the lines that differ only in their numbers a section keeps the newest
three. After the newest of them the collector writes how many more the
window held; the analysis keeps that count with the line (the report shows
"+7,197 more like this", the export has it as ``repeats``) and tells the sum
beside what else was left out. An interface name and an address are no
numbers: a line about swp3 and one about swp4 are not alike, nor are lines
about two neighbours.
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import process_log_data  # noqa: E402
from predictive_engine import NFASnapshotLoader  # noqa: E402
from test_log_sections_take_the_newest_lines import collect, section, stamp  # noqa: E402

MONITOR = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
MORE = "__NFA_LOG_MORE__:"


def retry(index, neighbour="fd00::1"):
    return ("frr.service", 3, "%s leaf01 bgpd[3100]: [NQGZV-Y1W2X][EC 33554456] bgp_connect_success: "
            "bgp_getsockname(): failed for peer %s, fd %d" % (stamp(index), neighbour, 20 + index % 40))


def proxy(index):
    closing = ("nv-umf-proxyd.service", 4,
               "%s leaf01 nv-umf-proxyd[1500]: WARN receiver.go:210 Closing oldest tracked "
               "connection due to capacity limit (100)" % stamp(index))
    closed = ("nv-umf-proxyd.service", 4,
              "%s leaf01 nv-umf-proxyd[1500]: WARN receiver.go:185 Connection closed unexpectedly: "
              "remote address 127.0.0.1:%d" % (stamp(index), 40000 + index))
    return [closing, closed]


def text(row):
    return row[2]


class CollectorTests(unittest.TestCase):
    def test_a_line_that_repeats_is_kept_three_times_and_counted(self):
        journal = [retry(index) for index in range(7200)]
        lines, _asked = collect(self, journal)
        self.assertEqual(section(lines, "FRR_ROUTING_LOGS"), [
            "__NFA_LOG_SOURCE_STATUS__:FRR:OK",
            text(journal[7197]), text(journal[7198]), text(journal[7199]), MORE + "7197"])

    def test_what_was_written_before_them_is_in_the_section_again(self):
        down = ("frr.service", 3, "%s leaf01 bgpd[3100]: [PXVXG-TFNNT] %%ADJCHANGE: neighbor "
                "fd00::9(spine04) in vrf default Down BGP Notification send" % stamp(5))
        journal = [down] + [retry(60 + index) for index in range(7000)]
        lines, _asked = collect(self, journal)
        got = section(lines, "FRR_ROUTING_LOGS")
        self.assertEqual(got[1], text(down))
        self.assertEqual(len(got), 6)
        self.assertEqual(got[-1], MORE + "6997")

    def test_the_proxy_does_not_fill_the_warning_section(self):
        others = [("frr.service", 4, "%s leaf01 zebra[3000]: 10.0.0.%d stale route warning"
                   % (stamp(index), index)) for index in range(5)]
        journal = others + [row for index in range(2700) for row in proxy(100 + index)]
        lines, _asked = collect(self, journal)
        got = section(lines, "JOURNALCTL_WARNING_LOGS")
        self.assertEqual(got[1:6], [text(row) for row in others])
        self.assertEqual(len([line for line in got if "Closing oldest" in line]), 3)
        self.assertEqual(len([line for line in got if "closed unexpectedly" in line]), 3)
        self.assertEqual([line for line in got if line.startswith(MORE)], [MORE + "2697", MORE + "2697"])
        # 5 other lines, 3 and 3 of the proxy, 2 counts, the status: not 60 of the proxy.
        self.assertEqual(len(got), 14)

    def test_the_count_follows_the_newest_line_of_those_alike(self):
        journal = [row for index in range(10) for row in proxy(index)]
        lines, _asked = collect(self, journal)
        got = section(lines, "JOURNALCTL_WARNING_LOGS")
        newest_closing, newest_closed = text(journal[-2]), text(journal[-1])
        self.assertEqual(got[got.index(newest_closing) + 1], MORE + "7")
        self.assertEqual(got[got.index(newest_closed) + 1], MORE + "7")
        self.assertEqual(got[-1], MORE + "7")

    def test_three_lines_alike_say_nothing(self):
        journal = [retry(index) for index in range(3)]
        lines, _asked = collect(self, journal)
        self.assertEqual(section(lines, "FRR_ROUTING_LOGS"),
                         ["__NFA_LOG_SOURCE_STATUS__:FRR:OK"] + [text(row) for row in journal])

    def test_lines_about_two_neighbours_are_not_alike(self):
        journal = [retry(index, "fd00::%x" % (index % 2 + 1)) for index in range(40)]
        lines, _asked = collect(self, journal)
        got = section(lines, "FRR_ROUTING_LOGS")
        self.assertEqual(len([line for line in got if "peer fd00::1," in line]), 3)
        self.assertEqual(len([line for line in got if "peer fd00::2," in line]), 3)
        self.assertEqual([line for line in got if line.startswith(MORE)], [MORE + "17", MORE + "17"])

    def test_lines_about_two_ports_are_not_alike(self):
        journal = [("switchd.service", 5,
                    "%s leaf01 switchd[900]: nic.c:412 port: swp%ds0: (index %d, hal-port %d): "
                    "setting kernel carrier: down" % (stamp(index), index + 1, 40 + index, 30 + index))
                   for index in range(45)]
        lines, _asked = collect(self, journal)
        got = section(lines, "SWITCHD_LOGS")
        self.assertEqual(got[1:], [text(row) for row in journal])

    def test_a_port_that_flaps_all_day_is_three_lines_of_its_own(self):
        flaps = [("switchd.service", 5,
                  "%s leaf01 switchd[900]: nic.c:412 port: swp7s0: (index 46, hal-port 37): "
                  "setting kernel carrier: down" % stamp(index)) for index in range(300)]
        other = ("switchd.service", 5,
                 "%s leaf01 switchd[900]: nic.c:412 port: swp9s0: (index 48, hal-port 39): "
                 "setting kernel carrier: down" % stamp(1))
        lines, _asked = collect(self, [other] + flaps)
        got = section(lines, "SWITCHD_LOGS")
        self.assertEqual(got[1:], [text(other)] + [text(row) for row in flaps[-3:]] + [MORE + "297"])

    def test_vpd_errors_are_left_out_only_on_a_virtual_switch(self):
        # Every "nv show platform environment" of the collection leaves one.
        self.left_out_on_a_virtual_switch("cue_platform_v1.native native.py:2493 Failed to read VPD data")

    def test_so_is_what_just_happened_which_it_does_not_have(self):
        self.left_out_on_a_virtual_switch("cue_wjh_v1.native native.py:40 run_nv_wjh_cli(getchannels): ")

    def left_out_on_a_virtual_switch(self, words):
        vpd = [("nvued.service", 3, "%s leaf01 nvued[3809]:   ERROR: Thread-%d %s" % (stamp(index), 100 + index, words)) for index in range(9)]
        other = ("nvued.service", 3, "%s leaf01 nvued[3809]:   ERROR: Thread-7 cue_acl_v1 "
                 "commit failed: invalid rule" % stamp(20))
        sections = ("NVUE_CONFIG_LOGS", "SYSTEM_CRITICAL_LOGS", "JOURNALCTL_PRIORITY_LOGS")
        lines, _asked = collect(self, vpd + [other], virt="kvm")
        for name in sections:
            with self.subTest(section=name, on="a virtual switch"):
                self.assertEqual(section(lines, name)[1:], [text(other)])
        # A switch without a readable VPD is a fault, and one that cannot say
        # what it runs on is taken for hardware.
        for virt in ("none", ""):
            lines, _asked = collect(self, vpd + [other], virt=virt)
            for name in sections:
                with self.subTest(section=name, virt=virt):
                    self.assertEqual(section(lines, name)[1:],
                                     [text(row) for row in vpd[-3:]] + [MORE + "6", text(other)])

    def test_an_apply_is_in_the_section_once_not_once_an_apply(self):
        steps = ("nvued[600]:   DEBUG: Thread-%d audit safe_sh.py:88 <Running: git -C /var/lib/nvue/config checkout applied>",
                 "nvued[600]:   DEBUG: Thread-%d audit safe_sh.py:91 <Finished: git -C /var/lib/nvue/config checkout applied>",
                 "nvued[600]:    INFO: Thread-%d core.funits.cue_versions_v1.db db.py:412 git commit all output:",
                 "nvued[600]:   DEBUG: Thread-%d audit safe_sh.py:88 <Running: git -C /var/lib/nvue/config commit -a>")
        journal = [("nvued.service", 6, "%s leaf01 %s" % (stamp(apply * 600 + number), step % (10 + apply)))
                   for apply in range(9) for number, step in enumerate(steps)]
        lines, _asked = collect(self, journal)
        got = section(lines, "NVUE_CONFIG_LOGS")
        # Three of each of the four lines and their counts, not all 36.
        self.assertEqual(len([line for line in got if "nvued[600]" in line]), 12)
        self.assertEqual([line for line in got if line.startswith(MORE)], [MORE + "6"] * 4)

    def test_the_time_of_day_and_the_date_are_numbers(self):
        journal = [("frr.service", 3,
                    "%s leaf01 bgpd[3100]: [EC 1] session to peer fd00::1 reset at 2026-12-07T%02d:%02d:%02d.%03d"
                    % (stamp(index), 11 + index // 3600, index // 60 % 60, index % 60, index))
                   for index in range(50)]
        lines, _asked = collect(self, journal)
        got = section(lines, "FRR_ROUTING_LOGS")
        self.assertEqual(got[1:], [text(row) for row in journal[-3:]] + [MORE + "47"])

    def test_a_quiet_section_says_what_it_said(self):
        lines, _asked = collect(self, [("cron.service", 6, "%s leaf01 cron[1]: tick" % stamp(1))])
        self.assertFalse([line for line in lines if line.startswith(MORE)])
        self.assertIn("No recent FRR routing issues", lines)

    def test_the_port_counter_lines_are_counted_as_before(self):
        noise = [("sx_sdk.service", 3,
                  "%s leaf01 sx_sdk[2211]: ERROR   BULK_COUNTER: client_pid=%d, Parallel port counter "
                  "sessions cannot have any port overlap, cannot proceed" % (stamp(index), 5000 + index))
                 for index in range(500)]
        lines, _asked = collect(self, noise + [retry(600 + index) for index in range(10)])
        got = section(lines, "JOURNALCTL_PRIORITY_LOGS")
        self.assertIn("__NFA_LOG_LEFT_OUT__:PORT_COUNTER_SESSIONS:500", got)
        self.assertIn(MORE + "7", got)
        self.assertFalse([line for line in got if "BULK_COUNTER" in line])


class AwkTests(unittest.TestCase):
    """The same program on the awks a switch can have."""

    def program(self):
        start = MONITOR.index("-v alike=\"$_nfa_log_alike\" '\\''") + len("-v alike=\"$_nfa_log_alike\" '\\''")
        return MONITOR[start:MONITOR.index("'\\''", start)]

    def run_awk(self, awk, lines, keep=50):
        ran = subprocess.run(
            [awk, "-v", "keep=%d" % keep, "-v", "count=", "-v", "noise=BULK_COUNTER: never", "-v", "want=",
             "-v", "skip=", "-v", "alike=3", self.program()],
            input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(ran.returncode, 0, ran.stderr[-400:])
        return ran.stdout.splitlines()

    def test_every_awk_keeps_and_counts_the_same(self):
        # Newest first, as the journal is read.
        lines = [
            "Dec 07 18:09:20 leaf01 nv-umf-proxyd[1500]: WARN receiver.go:185 Connection closed unexpectedly: remote address 127.0.0.1:40112",
            "Dec 07 18:09:16 leaf01 nv-umf-proxyd[1500]: WARN receiver.go:185 Connection closed unexpectedly: remote address 127.0.0.1:54321",
            "Dec 07 18:09:13 leaf01 bgpd[55]: [P1Z2-FP3GJ][EC 100663299] fd00:10::1b:a3: nexthop_set failed, local: [fd00:10::1]:179 remote: [fd00:10::1b:a3]:52311",
            "Dec 07 18:09:12 leaf01 bgpd[55]: [P1Z2-FP3GJ][EC 100663299] fd00:10::1b:a3: nexthop_set failed, local: [fd00:10::1]:179 remote: [fd00:10::1b:a3]:52309",
            "Dec 07 18:09:11 leaf01 bgpd[55]: [P1Z2-FP3GJ][EC 100663299] fd00:10::1b:a4: nexthop_set failed, local: [fd00:10::1]:179 remote: [fd00:10::1b:a4]:41000",
            "Dec 07 18:09:10 leaf01 nv-umf-proxyd[1500]: WARN receiver.go:185 Connection closed unexpectedly: remote address 127.0.0.1:40001",
            "Dec 07 18:09:09 leaf01 nv-umf-proxyd[1500]: WARN receiver.go:185 Connection closed unexpectedly: remote address 127.0.0.1:40000",
            "Dec 07 18:09:08 leaf01 app[9]: took 12:34:56.789 from aa:bb:cc:dd:ee:01 at 10.1.2.3/24 on vlan120",
            "Dec 07 18:09:07 leaf01 app[9]: took 01:02:03.004 from aa:bb:cc:dd:ee:01 at 10.1.2.3/24 on vlan120",
            "Dec 07 18:09:06 leaf01 app[9]: took 01:02:03.004 from aa:bb:cc:dd:ee:02 at 10.1.2.3/24 on vlan120",
            "Dec 07 18:09:05 leaf01 app[9]: took 01:02:03.004 from aa:bb:cc:dd:ee:01 at 10.1.2.4/24 on vlan120",
            "Dec 07 18:09:04 leaf01 app[9]: took 01:02:03.004 from aa:bb:cc:dd:ee:01 at 10.1.2.3/24 on vlan121",
            "Dec 07 18:09:03 leaf01 nv-umf-proxyd[1500]: WARN receiver.go:185 Connection closed unexpectedly: remote address 127.0.0.1:39999",
        ]
        # Oldest first: the three that differ in an interface, an address
        # and a MAC from the two above them, which differ in a time of day;
        # the three newest of the proxy with the two more of it.
        expected = [lines[11], lines[10], lines[9], lines[8], lines[7], lines[5], lines[4], lines[3], lines[2],
                    lines[1], lines[0], MORE + "2"]
        tried = []
        for name in ("awk", "gawk", "mawk", "original-awk"):
            awk = shutil.which(name)
            if not awk:
                continue
            tried.append(name)
            with self.subTest(awk=name):
                self.assertEqual(self.run_awk(awk, lines), expected)
        self.assertIn("awk", tried)

    def test_a_full_section_still_counts_the_lines_it_holds(self):
        # Room for four lines: three of the first, one of the second. The
        # count of a line that is in the sample goes on after the section is
        # full; a line whose like is not in it is passed over as before.
        lines = ["Dec 07 18:10:%02d leaf01 a[1]: first swp1 %d" % (59 - index, index) for index in range(10)]
        lines += ["Dec 07 18:09:%02d leaf01 a[1]: second swp2 %d" % (59 - index, index) for index in range(10)]
        lines += ["Dec 07 18:08:%02d leaf01 a[1]: third swp3 %d" % (59 - index, index) for index in range(10)]
        got = self.run_awk(shutil.which("awk"), lines, keep=4)
        self.assertEqual(got, [lines[10], MORE + "9", lines[2], lines[1], lines[0], MORE + "7"])

    def test_the_program_has_what_the_remote_script_can_carry(self):
        program = self.program()
        # The remote script is one single-quoted string, and the patterns
        # are spelled so that every awk reads them alike.
        self.assertNotIn("'", program)
        self.assertNotIn("\\", program)
        self.assertIn('_nfa_log_alike=3', MONITOR)


class AnalyzerTests(unittest.TestCase):
    RETRY = ("Dec 07 07:44:%02d leaf01 bgpd[3100]: [NQGZV] bgp_connect_success: bgp_getsockname(): "
             "failed for peer fd00::1, fd %d")
    DOWN = ("Dec 07 06:35:01 leaf01 bgpd[3100]: [PXVXG-TFNNT] %ADJCHANGE: neighbor fd00::9(spine04) "
            "in vrf default Down BGP Notification send")

    def analyze(self, per_device):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        analyzer = process_log_data.LogAnalyzer(tmp.name)
        for device, content in per_device.items():
            log_file = os.path.join(tmp.name, device + "_logs.txt")
            with open(log_file, "w", encoding="utf-8") as handle:
                handle.write(content)
            self.assertTrue(analyzer.process_device_logs(device, log_file))
        with open(os.devnull, "w") as quiet:
            stdout, sys.stdout = sys.stdout, quiet
            try:
                analyzer.save_summary_data()
                analyzer.generate_html_report()
            finally:
                sys.stdout = stdout
        root = Path(tmp.name)
        summary = json.loads((root / "log_summary.json").read_text(encoding="utf-8"))
        report = (root / "log-analysis.html").read_text(encoding="utf-8")
        export = json.loads((root / "export" / "log.json").read_text(encoding="utf-8"))
        return summary, report, export, root

    def test_the_export_says_that_a_switch_is_missing(self):
        """README: "current when every switch was read". Logs was current with a leaf that did not answer, the other exports partial."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stdout", new=open(os.devnull, "w")):
            log_file = os.path.join(tmp, "leaf01_logs.txt")
            Path(log_file).write_text(self.sample(), encoding="utf-8")
            for expected, status in (({"leaf01"}, "current"), ({"leaf01", "leaf02"}, "partial")):
                analyzer = process_log_data.LogAnalyzer(tmp)
                self.assertTrue(analyzer.process_device_logs("leaf01", log_file))
                analyzer.expected_devices, analyzer.current_devices = expected, {"leaf01"}
                analyzer.save_summary_data()
                self.assertEqual(json.loads((Path(tmp) / "export/log.json").read_text())["collection_status"], status)

    def sample(self, more=None, routing_more=None):
        retries = "".join(self.RETRY % (57 + index, 40 + index) + "\n" for index in range(3))
        note = "" if more is None else "%s%d\n" % (MORE, more)
        routing_note = "" if routing_more is None else "%s%d\n" % (MORE, routing_more)
        return ("__NFA_LOG_CLOCK__:2026-12-07T07:45:00+0000\n"
                "FRR_ROUTING_LOGS:\n__NFA_LOG_SOURCE_STATUS__:FRR:OK\n" + self.DOWN + "\n" + retries + routing_note
                + "JOURNALCTL_PRIORITY_LOGS:\n__NFA_LOG_SOURCE_STATUS__:JOURNAL_PRIORITY:OK\n" + retries + note)

    def rows(self, export):
        return {row["message"]: row for row in export["rows"]}

    def test_identical_messages_in_one_second_survive_overlapping_sections(self):
        for count in (1, 3, 10, 100):
            with self.subTest(count=count):
                event = retry(7)
                lines, _ = collect(self, [event] * count)
                # The same occurrences were read in the routing and priority sections.
                for name in ("FRR_ROUTING_LOGS", "JOURNALCTL_PRIORITY_LOGS"):
                    self.assertEqual(section(lines, name).count(text(event)), min(count, 3))
                summary, _, export, _ = self.analyze({"leaf01": "\n".join(lines)})
                rows = [r for r in export["rows"] if r["message"] == text(event)]
                self.assertEqual(len(rows), min(count, 3))
                self.assertEqual(sum(1 + r["repeats"] for r in rows), count)
                self.assertEqual(summary["device_counts"]["leaf01"]["error"], min(count, 3))

    def test_a_shorter_sample_in_another_section_does_not_inflate_the_total(self):
        partial = self.DOWN + "\n" + MORE + "9\n"
        full = (self.DOWN + "\n") * 3 + MORE + "7\n"
        for first, second in ((partial, full), (full, partial)):
            content = "FRR_ROUTING_LOGS:\n" + first + "JOURNALCTL_PRIORITY_LOGS:\n" + second
            _, _, export, _ = self.analyze({"leaf01": content})
            self.assertEqual([r["repeats"] for r in export["rows"]], [0, 0, 7])

    def test_partial_priority_window_keeps_the_routing_total_with_varying_timestamps(self):
        for other_lines in (72, 73, 74, 75):
            with self.subTest(other_lines=other_lines):
                journal = [retry(i) for i in range(10)]
                journal.extend(("daemon.service", 3, "%s leaf01 daemon: ERROR swp%d failed"
                                % (stamp(30 + i), i + 1)) for i in range(other_lines))
                lines, _ = collect(self, journal)
                _, _, export, _ = self.analyze({"leaf01": "\n".join(lines)})
                rows = [r for r in export["rows"] if "peer fd00::1" in r["message"]]
                self.assertEqual(len(rows), 3)
                self.assertEqual(sum(r["repeats"] + 1 for r in rows), 10)

    def test_priority_read_after_a_burst_does_not_add_the_old_hidden_rows_again(self):
        # Older collectors read the service first. With three new messages
        # even the two retained tails may not have any rows in common.
        def tail(count, peer):
            return "".join(text(retry(i, peer)) + "\n" for i in range(count - 3, count)) + MORE + str(count - 3) + "\n"

        for count in (10, 100):
            for added in (0, 1, 3):
                with self.subTest(count=count, added=added):
                    content = ("FRR_ROUTING_LOGS:\n" + tail(count, "fd00::1") +
                               "JOURNALCTL_PRIORITY_LOGS:\n" + tail(count + added, "fd00::1") +
                               tail(5, "fd00::2"))
                    _, _, export, _ = self.analyze({"leaf01": content})
                    for peer, expected in (("fd00::1", count + added), ("fd00::2", 5)):
                        rows = [r for r in export["rows"] if peer in r["message"]]
                        self.assertEqual(sum(1 + r["repeats"] for r in rows), expected)

    def test_the_newest_line_carries_how_many_more_there_were(self):
        _summary, _report, export, _root = self.analyze({"leaf01": self.sample(routing_more=7197)})
        rows = self.rows(export)
        self.assertEqual(rows[self.RETRY % (59, 42)]["repeats"], 7197)
        self.assertEqual(rows[self.RETRY % (58, 41)]["repeats"], 0)
        self.assertEqual(rows[self.RETRY % (57, 40)]["repeats"], 0)
        self.assertEqual(rows[self.DOWN]["repeats"], 0)

    def test_disjoint_priority_ranges_keep_both_totals(self):
        content = ""
        for offset, name in ((0, "PRIORITY"), (10, "WARNING")):
            content += "JOURNALCTL_" + name + "_LOGS:\n"
            content += "".join(text(retry(i + offset)) + "\n" for i in range(3)) + MORE + "7\n"
        _, _, export, _ = self.analyze({"leaf01": content})
        self.assertEqual(sum(r["repeats"] + 1 for r in export["rows"]), 20)

    def test_a_line_read_in_two_windows_carries_the_larger_count(self):
        # Two hours of the routing section, three of the error priorities.
        for routing, priority in ((7197, 10797), (10797, 7197), (None, 10797), (7197, None)):
            with self.subTest(routing=routing, priority=priority):
                _summary, _report, export, _root = self.analyze(
                    {"leaf01": self.sample(more=priority, routing_more=routing)})
                rows = self.rows(export)
                self.assertEqual(len(export["rows"]), 4)
                self.assertEqual(rows[self.RETRY % (59, 42)]["repeats"], max(routing or 0, priority or 0))

    def test_the_summary_and_the_report_tell_the_sum(self):
        summary, report, _export, _root = self.analyze({
            "leaf01": self.sample(routing_more=7197),
            "leaf02": self.sample(routing_more=12).replace("leaf01", "leaf02"),
            "leaf03": self.sample().replace("leaf01", "leaf03")})
        self.assertEqual(summary["left_out"], {"repeated_lines": {"lines": 7209, "devices": 2}})
        self.assertEqual(summary["device_repeats"], {
            "leaf01": {"critical": 0, "warning": 0, "error": 7197, "info": 0},
            "leaf02": {"critical": 0, "warning": 0, "error": 12, "info": 0}})
        self.assertIn('<div class="sample-note">Not in the sample: 7,209 repeats of a line below, '
                      "which says how many there were, on 2 device(s).", report)

    def test_the_counts_are_the_lines_of_the_sample(self):
        with_note, _report, with_export, _root = self.analyze({"leaf01": self.sample(routing_more=7197)})
        without, _report, without_export, _root = self.analyze({"leaf01": self.sample()})
        self.assertEqual(with_note["device_counts"], without["device_counts"])
        self.assertEqual(with_note["totals"], without["totals"])
        self.assertEqual(len(with_export["rows"]), len(without_export["rows"]))
        self.assertEqual(with_export["counts"], without_export["counts"])
        self.assertFalse([m for messages in with_note["recent_messages"].values() for m in messages if "MORE" in m])
        self.assertEqual(without["device_repeats"], {})
        self.assertEqual(without["left_out"], {})

    def test_the_report_shows_the_count_beside_the_line(self):
        _summary, report, _export, _root = self.analyze({"leaf01": self.sample(routing_more=7197)})
        self.assertRegex(report, r'"repeats":\s*7197\b')
        self.assertIn("more.className = 'log-repeats'", report)
        self.assertIn("more like this", report)
        self.assertIn(".log-repeats {", report)
        self.assertNotIn(MORE, report)

    def test_the_csv_has_the_count_too(self):
        _summary, _report, _export, root = self.analyze({"leaf01": self.sample(routing_more=7197)})
        with open(root / "export" / "log.csv", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(list(rows[0])[-2:], ["message", "repeats"])
        self.assertEqual({row["message"]: row["repeats"] for row in rows}[self.RETRY % (59, 42)], "7197")

    def test_a_count_with_no_line_before_it_is_no_line_and_no_count(self):
        cases = {
            "at the start of a section": "FRR_ROUTING_LOGS:\n%s5\n%s\n" % (MORE, self.DOWN),
            "after a status": "FRR_ROUTING_LOGS:\n__NFA_LOG_SOURCE_STATUS__:FRR:OK\n%s5\n%s\n" % (MORE, self.DOWN),
            "after another count": "FRR_ROUTING_LOGS:\n%s\n%s0\n%s5\n" % (self.DOWN, MORE, MORE),
            "after a line that is no finding": "FRR_ROUTING_LOGS:\nNo recent FRR routing issues\n%s5\n%s\n" % (MORE, self.DOWN),
            "of nothing": "FRR_ROUTING_LOGS:\n%s\n%s0\n" % (self.DOWN, MORE),
        }
        for name, content in cases.items():
            with self.subTest(case=name):
                summary, report, export, _root = self.analyze(
                    {"leaf01": "__NFA_LOG_CLOCK__:2026-12-07T07:45:00+0000\n" + content})
                self.assertEqual([row["repeats"] for row in export["rows"]], [0])
                self.assertEqual(summary["left_out"], {})
                self.assertNotIn(MORE, json.dumps(export) + json.dumps(summary))

    def test_a_marker_of_the_sum_is_not_taken_from_a_switch(self):
        content = self.sample().replace(
            "JOURNALCTL_PRIORITY_LOGS:\n", "JOURNALCTL_PRIORITY_LOGS:\n__NFA_LOG_LEFT_OUT__:REPEATED_LINES:99\n")
        summary, report, _export, _root = self.analyze({"leaf01": content})
        self.assertEqual(summary["left_out"], {})
        self.assertNotIn("REPEATED_LINES", report)


class PredictedVolumeTests(unittest.TestCase):
    """What a line stands for is error volume of the device."""

    def hardware(self, summary):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "monitor-results"
            root.mkdir()
            (root / "log_summary.json").write_text(json.dumps(summary), encoding="utf-8")
            snapshot = NFASnapshotLoader().load(root, now=1_796_630_000.0)
        return {device: max(samples, key=lambda sample: sample.timestamp)
                for device, samples in snapshot.hardware_control.items()}

    COUNTS = {"leaf01": {"critical": 1, "error": 12, "warning": 4, "info": 9},
              "leaf02": {"critical": 0, "error": 30, "warning": 0, "info": 0}}

    def test_a_switch_that_repeats_an_error_is_louder_than_its_sample(self):
        hardware = self.hardware({
            "timestamp": "2026-12-07T18:12:00+00:00", "device_counts": self.COUNTS,
            "device_repeats": {"leaf01": {"critical": 2, "error": 7197, "warning": 5000, "info": 40}}})
        self.assertEqual(hardware["leaf01"].log_error_count, 7209)
        self.assertEqual(hardware["leaf01"].log_critical_count, 3)
        self.assertEqual(hardware["leaf01"].log_warning_count, 5004)
        self.assertEqual(hardware["leaf01"].log_error_velocity, 7215.0)
        # Thirty different lines are thirty.
        self.assertEqual(hardware["leaf02"].log_error_count, 30)
        self.assertEqual(hardware["leaf02"].log_error_velocity, 30.0)

    def test_a_summary_without_the_counts_reads_as_before(self):
        for summary in ({"timestamp": "2026-12-07T18:12:00+00:00", "device_counts": self.COUNTS},
                        {"timestamp": "2026-12-07T18:12:00+00:00", "device_counts": self.COUNTS,
                         "device_repeats": "none"},
                        {"timestamp": "2026-12-07T18:12:00+00:00", "device_counts": self.COUNTS,
                         "device_repeats": {"leaf01": 7}}):
            with self.subTest(repeats=summary.get("device_repeats")):
                hardware = self.hardware(summary)
                self.assertEqual(hardware["leaf01"].log_error_count, 12)
                self.assertEqual(hardware["leaf01"].log_critical_count, 1)
                self.assertEqual(hardware["leaf01"].log_error_velocity, 14.0)


if __name__ == "__main__":
    unittest.main()
