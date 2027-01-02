#!/usr/bin/env python3
"""A line that a switch writes all day long does not fill the Timeline.

A switch whose neighbor is shut writes the same error every ten seconds. The collector keeps the
newest three of a kind, so each scan had three rows more for the Timeline: 432 a day for one
session. The Timeline keeps 2,000 of a kind, and those of every other switch were pushed out.
"""
import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_log_data  # noqa: E402

START = int(datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc).timestamp())
ERROR = "leaf01 bgpd[3100]: [H4B4J-DCW2R][EC 33554455] %s [Error] bgp_read_packet error: Connection reset by peer"


def stamped(at, text):
    return time.strftime("%b %d %H:%M:%S ", time.gmtime(at)) + text


class LineThatKeepsComingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def scan(self, at, sections, device="leaf01"):
        """One scan at that second: {section: its lines}."""
        text = time.strftime("__NFA_LOG_CLOCK__:%Y-%m-%dT%H:%M:%S+0000\n", time.gmtime(at))
        text += "".join(f"{name}:\n" + "".join(line + "\n" for line in lines) for name, lines in sections.items())
        log_file = self.root / f"{device}_logs.txt"
        log_file.write_text(text, encoding="utf-8")
        with mock.patch("time.time", return_value=at), mock.patch("builtins.print"):
            analyzer = process_log_data.LogAnalyzer(str(self.root))
            self.assertTrue(analyzer.process_device_logs(device, str(log_file)))
            analyzer.arrived[device] = at
            analyzer.save_summary_data()

    def rows(self, word=""):
        events = json.loads((self.root / "events/log.json").read_text(encoding="utf-8"))["events"]
        return [event for event in events if word in event["detail"]]

    def day(self, lines_of):
        for minute in range(10, 24 * 60, 10):
            at = START + minute * 60
            self.scan(at, {"FRR_ROUTING_LOGS": lines_of(at)})

    def test_one_error_for_a_whole_day(self):
        """432 rows, and the one that matters was the 433rd."""
        self.day(lambda at: [stamped(at - back, ERROR % "10.0.0.1") for back in (25, 15, 5)])
        rows = self.rows("bgp_read_packet")
        self.assertEqual([row["ts"] - START for row in rows[:6]], [575, 585, 595, 1175, 1185, 1195])
        self.assertLessEqual(len(rows), 6 + 24)
        later = [row["ts"] for row in rows[5:]]
        self.assertTrue(all(3600 <= b - a <= 4200 for a, b in zip(later, later[1:])), later)
        self.assertGreater(later[-1], START + 23 * 3600 - 600)
        # The rows say that the line did not come once an hour
        self.assertEqual({row["detail"].endswith(" (keeps coming, at most one row an hour)") for row in rows[6:]}, {True})
        self.assertEqual({"keeps coming" in row["detail"] for row in rows[:6]}, {False})

    def test_other_lines_of_the_same_switch_stay(self):
        """Another session, another port and another message are other lines."""
        def lines(at):
            other = [] if (at - START) % 7200 else [
                stamped(at - 3, ERROR % "10.0.0.2"),
                stamped(at - 2, "leaf01 kernel: swp7: Error: link failed")]
            return [stamped(at - back, ERROR % "10.0.0.1") for back in (25, 15, 5)] + other
        self.day(lines)
        self.assertEqual(len(self.rows("10.0.0.2")), 11)
        self.assertEqual(len(self.rows("swp7")), 11)

    def test_another_part_of_the_same_kind_is_another_line(self):
        """Psu2 went bad while the line of Psu1, ordered since this morning, kept coming: it never stood there."""
        bad = "leaf01 smond[900]: Error: %s: state changed from OK to BAD"
        for first, second in (("Psu1", "Psu2"), ("Fan 3", "Fan 4")):
            self.day(lambda at: [stamped(at - 20, bad % first)] + ([stamped(at - 10, bad % second)] if at - START == 14 * 3600 else []))
            self.assertEqual([row["ts"] - START for row in self.rows(second)], [14 * 3600 - 10])
            self.assertLessEqual(len(self.rows(first)), 6 + 24)
        # The port of a login is no part: another number each time
        self.day(lambda at: [stamped(at - 20, f"leaf01 sshd[77]: error: kex_exchange_identification: 192.0.2.7 port {40000 + at % 20000}: Connection reset")])
        self.assertLessEqual(len(self.rows("kex_exchange")), 6 + 24)

    def test_a_session_that_goes_down_a_few_times_has_each_of_them(self):
        down = "leaf01 bgpd[3100]: [PXVXG-TFNNT] %ADJCHANGE: neighbor 10.0.0.1(spine01) in vrf default Down Interface down"
        for number in range(6):
            at = START + 600 * (number + 1)
            self.scan(at, {"FRR_ROUTING_LOGS": [stamped(at - 30, down)]})
        self.assertEqual(len(self.rows("ADJCHANGE")), 6)

    def test_a_line_that_comes_back_after_a_quiet_day_is_told_anew(self):
        for day in (0, 3):
            for number in range(1, 5):
                at = START + day * 86400 + number * 600
                self.scan(at, {"FRR_ROUTING_LOGS": [stamped(at - back, ERROR % "10.0.0.1") for back in (25, 15, 5)]})
        rows = self.rows()
        self.assertEqual(len(rows), 12)
        self.assertFalse([row for row in rows if "keeps coming" in row["detail"]])

    def test_a_line_that_is_read_again_stands_there_once(self):
        """Newer lines push it out of the section of its daemon, and it is still in the next one."""
        line = stamped(START + 300, ERROR % "10.0.0.1")
        self.scan(START + 600, {"FRR_ROUTING_LOGS": [line], "JOURNALCTL_PRIORITY_LOGS": [line]})
        self.scan(START + 1200, {"JOURNALCTL_PRIORITY_LOGS": [line]})
        self.assertEqual([row["object"] for row in self.rows()], ["FRR_ROUTING_LOGS"])

    def test_a_long_line_is_known_again(self):
        long = "leaf01 nvued[3441]: ERROR: request failed " + "x" * 400
        for number in range(1, 9):
            at = START + number * 600
            self.scan(at, {"NVUE_CONFIG_LOGS": [stamped(at - back, long) for back in (25, 15, 5)]})
        rows = self.rows("request failed")
        self.assertEqual(len(rows), 7)
        self.assertTrue(rows[-1]["detail"].endswith("(keeps coming, at most one row an hour)"))
        self.assertLessEqual(max(len(row["detail"]) for row in rows), 300)

    def test_a_file_of_events_that_cannot_be_read(self):
        (self.root / "events").mkdir()
        for content in ("{", "[]", '{"events": [{"ts": "soon"}]}', '{"events": null}', ""):
            with self.subTest(content=content):
                (self.root / "events/log.json").write_text(content, encoding="utf-8")
                self.scan(START + 600, {"FRR_ROUTING_LOGS": [stamped(START + 300, ERROR % "10.0.0.1")]})
                self.assertEqual(len(self.rows()), 1)


if __name__ == "__main__":
    unittest.main()
