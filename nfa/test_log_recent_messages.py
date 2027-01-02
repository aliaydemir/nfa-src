#!/usr/bin/env python3
"""The lines the log summary hands on as the recent ones of a device.

Ask-AI reads them, and it reported errors of two to three hours ago as what
the fabric was doing. The collection reads the journal in sections that
overlap: one lists the last two hours newest first, the next the last three
hours oldest first, and a line is kept where it is read first. The entries of
a device therefore ended with the oldest hour of the widest section, and "the
last ten" were the ten oldest lines the summary could have chosen.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import process_log_data


def error_line(hour, minute, host="leaf01", thread=0):
    return ("Dec 04 %02d:%02d:07 %s agentd[1185]:   ERROR: Thread-%d platform.native "
            "native.py:1735 Failed to read the board data" % (hour, minute, host, 437000 + thread))


def clocks(lines):
    return [line.split()[3][:5] for line in lines]


class RecentMessagesTests(unittest.TestCase):
    def summary(self, content, device="leaf01", cables=None, inventory=()):
        """*cables*: {port: who is at its other end}, as the last LLDP check has them."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for folder in ("monitor-results", "lldp-results"):
            os.mkdir(os.path.join(tmp.name, folder))
        with open(os.path.join(tmp.name, "lldp-results", "lldp_neighbors.json"), "w", encoding="utf-8") as handle:
            json.dump({"neighbors": {device: {port: {"device": name, "port": "swp1"} for port, name in (cables or {}).items()}}}, handle)
        results = os.path.join(tmp.name, "monitor-results")
        log_file = os.path.join(results, device + "_logs.txt")
        with open(log_file, "w", encoding="utf-8") as handle:
            handle.write(content)
        analyzer = process_log_data.LogAnalyzer(results)
        analyzer.expected_devices = {device, *inventory}
        self.assertTrue(analyzer.process_device_logs(device, log_file))
        with open(os.devnull, "w") as quiet:
            stdout, sys.stdout = sys.stdout, quiet
            try:
                analyzer.save_summary_data()
            finally:
                sys.stdout = stdout
        with open(os.path.join(results, "log_summary.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def collection(self):
        """One device as the collector writes it at 20:40: a line every five
        minutes, the last two hours newest first, then the last three hours
        oldest first."""
        minutes = [(17 + (40 + step * 5) // 60, (40 + step * 5) % 60) for step in range(37)]
        lines = [error_line(hour, minute, thread=index) for index, (hour, minute) in enumerate(minutes)]
        two_hours = [line for line, (hour, minute) in zip(lines, minutes) if (hour, minute) >= (18, 40)]
        return (
            "__NFA_LOG_CLOCK__:2026-12-04T20:40:09+0000\n"
            "SYSTEM_CRITICAL_LOGS:\n" + "\n".join(reversed(two_hours)) + "\n"
            "JOURNALCTL_PRIORITY_LOGS:\n" + "\n".join(lines) + "\n"
        )

    def test_the_recent_lines_of_a_device_are_the_ones_logged_last(self):
        summary = self.summary(self.collection())
        self.assertEqual(summary["device_counts"]["leaf01"]["error"], 37)
        recent = summary["recent_messages"]["leaf01"]
        self.assertEqual(len(recent), 10)
        self.assertTrue(all(line.startswith("[ERROR] Dec 04 ") for line in recent))
        self.assertEqual(clocks(recent), [
            "19:55", "20:00", "20:05", "20:10", "20:15", "20:20", "20:25", "20:30", "20:35", "20:40"])

    def test_critical_lines_are_chosen_the_same_way(self):
        lines = ["Dec 04 %02d:%02d:07 leaf01 kernel: Out of memory: Killed process %d (switchd)"
                 % (17 + index // 12, (index % 12) * 5, 900 + index) for index in range(30)]
        content = ("__NFA_LOG_CLOCK__:2026-12-04T20:40:09+0000\n"
                   "SYSTEM_CRITICAL_LOGS:\n" + "\n".join(reversed(lines)) + "\n")
        recent = self.summary(content)["recent_messages"]["leaf01"]
        self.assertEqual(len(recent), 20)
        self.assertTrue(all(line.startswith("[CRITICAL] ") for line in recent))
        self.assertEqual(clocks(recent), clocks(["x " + line for line in lines[10:]]))

    def test_the_newest_of_each_kind_is_among_them(self):
        # switchd was killed, and 24 bonds went down in the seconds after it
        cause = "Dec 04 20:30:01 leaf01 kernel: Out of memory: Killed process 77 (switchd)"
        links = ["Dec 04 20:30:%02d leaf01 kernel: bond%d: (slave swp%d): link status definitely down" % (2 + index, index, index) for index in range(24)]
        content = "__NFA_LOG_CLOCK__:2026-12-04T20:40:09+0000\nSYSTEM_CRITICAL_LOGS:\n" + "\n".join(reversed([cause, *links])) + "\n"
        summary = self.summary(content)
        with_it, at = summary["recent_messages"]["leaf01"], summary["recent_at"]["leaf01"]
        self.assertEqual([second - at[0] for second in at], [0, *range(5, 25)])       # when each of them was written
        self.assertEqual(with_it, ["[CRITICAL] " + line for line in [cause, *links[4:]]])
        # Three hours later the cause is no longer in the log: no old line may take its place, it would be told as a new one
        without = self.summary(content.replace(cause + "\n", ""))["recent_messages"]["leaf01"]
        self.assertEqual(without, with_it[1:])

    def test_the_bond_to_other_switches_that_was_gone_for_a_moment(self):
        """Back before the scan, no page tells of it. The same lines of a bond to a server are an everyday thing."""
        lost = ["bond9: (slave swp51): link status definitely down, disabling slave", "bond9: (slave swp52): link status definitely down, disabling slave",
                "bond9: now running without any active interface!"]
        counts = lambda texts, **more: self.summary("__NFA_LOG_CLOCK__:2026-12-04T20:40:09+0000\nSYSTEM_CRITICAL_LOGS:\n" + "\n".join(
            f"Dec 04 20:30:0{second} leaf01 kernel: [93.{second}] {text}" for second, text in enumerate(texts)) + "\n", **more)
        uplink = {"swp51": "Spine-01.dc1", "swp52": "spine-02"}
        for texts, cables, inventory, critical in ((lost, uplink, ("spine-01", "spine-02"), 3), (lost[:1], uplink, ("spine-01", "spine-02"), 0),       # one of its cables: an upgrade of the spine
                                                   (lost, {"swp51": "server-7", "swp52": "server-7"}, ("spine-01",), 0), (lost, None, ("spine-01",), 0)):
            summary = counts(texts, cables=cables, inventory=inventory)
            found = summary["totals"]
            self.assertEqual((found["critical"], found["warning"] + found["error"]), (critical, len(texts) - critical), (texts, cables))
            # For those no message goes out
            self.assertEqual(sum(summary["everyday"].get("leaf01", {}).values()), len(texts) - critical, (texts, cables))

    def test_the_newest_warnings_follow_the_errors(self):
        # A fabric whose only finding is a warning reached Ask-AI as a count
        # without a text.
        warnings = ["Dec 04 20:%02d:07 leaf01 smond[912]: WARNING: the reading of sensor %d is late" % (minute, minute)
                    for minute in range(8)]
        content = ("__NFA_LOG_CLOCK__:2026-12-04T20:40:09+0000\n"
                   "JOURNALCTL_WARNING_LOGS:\n" + "\n".join(reversed(warnings)) + "\n")
        summary = self.summary(content)
        self.assertEqual(summary["totals"], {"critical": 0, "warning": 8, "error": 0, "info": 0})
        self.assertEqual(summary["recent_messages"], {"leaf01": ["[WARNING] " + line for line in warnings[3:]]})

        summary = self.summary(content + "JOURNALCTL_PRIORITY_LOGS:\n" + error_line(20, 30) + "\n")
        self.assertEqual(summary["recent_messages"]["leaf01"],
                         ["[ERROR] " + error_line(20, 30)] + ["[WARNING] " + line for line in warnings[3:]])

    def test_they_have_no_secret(self):
        # They go to Slack and to the AI; the page has the lines as they are
        content = ("__NFA_LOG_CLOCK__:2026-12-04T20:40:09+0000\n"
                   "JOURNALCTL_WARNING_LOGS:\n__NFA_LOG_SOURCE_STATUS__:JOURNAL_WARNING:OK\n"
                   "Dec 04 20:39:01 leaf01 sudo[9]: ops : 1 incorrect password attempt ; COMMAND=/usr/bin/curl -u ops:Example-1 https://192.0.2.9/a\n"
                   "Dec 04 20:39:02 leaf01 sshd[7]: error: PAM: Authentication failure for illegal user Example-1 from 192.0.2.7\n"
                   # Cut at 200 characters, before the "@" that tells the password
                   "Dec 04 20:39:03 leaf01 nvued[3]: ERROR: upload failed: nv action upload system config files startup.yaml " + "x" * 75 + " scp://ops:Example-1" + "y" * 40 + "@192.0.2.9/\n")
        handed_on = self.summary(content)["recent_messages"]["leaf01"]
        self.assertEqual(len(handed_on), 3)
        self.assertNotIn("Example", str(handed_on))
        self.assertTrue(all("[hidden]" in line for line in handed_on), handed_on)

    def test_lines_without_a_readable_time_keep_the_order_they_were_read_in(self):
        # No clock from the device: a syslog stamp has no year and no zone,
        # and is not guessed at.
        lines = [error_line(18, minute, thread=minute) for minute in (50, 40, 30, 20, 10)]
        content = "SYSTEM_CRITICAL_LOGS:\n" + "\n".join(lines) + "\n"
        recent = self.summary(content)["recent_messages"]["leaf01"]
        self.assertEqual(clocks(recent), ["18:50", "18:40", "18:30", "18:20", "18:10"])

    def test_an_undated_line_does_not_push_out_a_dated_one_and_is_kept_when_there_is_room(self):
        dated = [error_line(19, minute, thread=minute) for minute in range(0, 45, 5)]
        content = ("__NFA_LOG_CLOCK__:2026-12-04T20:40:09+0000\n"
                   "SYSTEM_CRITICAL_LOGS:\n" + "\n".join(reversed(dated)) + "\n"
                   "agentd: ERROR: the board data could not be read at all\n")
        recent = self.summary(content)["recent_messages"]["leaf01"]
        self.assertEqual(len(recent), 10)
        self.assertEqual(recent[0], "[ERROR] agentd: ERROR: the board data could not be read at all")
        self.assertEqual(clocks(recent[1:]), ["19:%02d" % minute for minute in range(0, 45, 5)])


if __name__ == "__main__":
    unittest.main()
