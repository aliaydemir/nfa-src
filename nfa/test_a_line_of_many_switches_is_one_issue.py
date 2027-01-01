#!/usr/bin/env python3
"""A line that every switch writes at once is one open issue.

The log server restarted, and each of 55 switches wrote the same two lines. "Open Issues"
said 111 for three hours, with nothing wrong in the network.
"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from process_log_data import LogAnalyzer  # noqa: E402

CLOSED = "2026-12-30T10:28:{second:02}.{number}+00:00 {name} rsyslogd[{number}]: error: remote server at 192.0.2.50:514 seems to have closed connection"
AGAIN = "Dec 30 10:28:{second:02} {name} rsyslogd[{number}]: error: cannot connect to 192.0.2.50:514 [try {number}]"


class SharedLineTests(unittest.TestCase):
    def summary(self, logs):
        """log_summary.json for {switch: its lines}."""
        with tempfile.TemporaryDirectory() as folder:
            analyzer = LogAnalyzer(folder)
            for name, lines in logs.items():
                path = Path(folder) / f"{name}_logs.txt"
                path.write_text("JOURNALCTL_PRIORITY_LOGS:\n" + "\n".join(lines) + "\n")
                self.assertTrue(analyzer.process_device_logs(name, str(path)))
            with contextlib.redirect_stdout(io.StringIO()):
                analyzer.save_summary_data()
            return json.loads((Path(folder) / "log_summary.json").read_text())

    @staticmethod
    def lines(count, *texts, first=1):
        names = [f"leaf-{number:02}.dc1" if number % 2 else f"Border{number}" for number in range(first, first + count)]
        return {name: [text.format(name=name, number=1000 + 7 * index, second=index % 60) for text in texts]
                for index, name in enumerate(names)}

    def test_two_lines_of_55_switches_are_two_issues(self):
        summary = self.summary(self.lines(55, CLOSED, AGAIN))
        self.assertEqual((summary["totals"]["error"], summary["issues"]), (110, {"critical": 0, "warning": 0, "error": 2}))
        self.assertEqual([(line["severity"], line["devices"]) for line in summary["shared_lines"]], [("error", 55)] * 2)
        self.assertEqual(sorted(line["message"].partition(" error: ")[2][:13] for line in summary["shared_lines"]), ["cannot connec", "remote server"])

    def test_five_switches_are_five_issues_and_six_are_one(self):
        self.assertEqual([self.summary(self.lines(count, CLOSED))["issues"]["error"] for count in (5, 6)], [5, 1])

    def test_what_one_switch_says_is_counted_as_before(self):
        logs = self.lines(8, CLOSED)
        logs["Border2"].append("2026-12-30T10:20:00+00:00 Border2 kernel: error: the fan of this one is broken")
        logs["Border2"].append("2026-12-30T10:21:00+00:00 Border2 smond[7]: thermal event")
        # Written twice there: the same line all the same
        logs["leaf-01.dc1"].append(CLOSED.format(name="leaf-01.dc1", number=9999, second=58))
        summary = self.summary(logs)
        self.assertEqual((summary["totals"]["error"], summary["issues"]["error"]), (10, 2))
        self.assertEqual((summary["totals"]["critical"], summary["issues"]["critical"]), (1, 1))
        # And the start page names who wrote something else, which the line of many switches hid
        self.assertEqual(summary["other_writers"], {"critical": ["Border2"], "error": ["Border2"], "warning": []})

    def test_an_address_or_a_port_makes_another_line(self):
        for text in ("the peer 192.0.2.{index} does not answer", "swp{index} failed"):
            with self.subTest(text):
                logs = {name: [f"2026-12-30T10:20:00+00:00 {name} app[1]: error: " + text.format(index=index)]
                        for index, name in enumerate(self.lines(9))}
                summary = self.summary(logs)
                self.assertEqual((summary["issues"]["error"], summary["shared_lines"]), (9, []))


if __name__ == "__main__":
    unittest.main()
