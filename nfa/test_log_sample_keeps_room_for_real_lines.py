#!/usr/bin/env python3
"""Lines about port-counter sessions do not fill the log sample of a switch.

Seen on a fabric of 572 switches. Each time two readers ask the switch SDK
for the port counters at once it writes two lines at error priority:

    sx_sdk[...]: ERROR   BULK_COUNTER: client_pid=..., Parallel port counter
    sessions cannot have any port overlap, cannot proceed
    sx_sdk[...]: ERROR   BULK_COUNTER: client_pid=..., failed to select port
    session (Resource is in use)

NFA's own L1 read draws about 24 of them a switch, and a second reader on
the switches kept them coming between collections. The collection takes the
newest 50 and 75 error lines of a switch, so 42,580 of the 46,145 lines it
brought back were these, and the 157 lines of BGP sessions that had dropped
an hour before were mostly gone from the sample.

The collector counts these lines and leaves them out before it takes the
newest ones; the analysis tells how many were left out, on how many
devices, in the summary and on the report. They are no events of a device.

A first rule read the newest 2000 lines of the journal and took the newest
50 and 75 of what was left. On that fabric 364 switches had written more
than 2000 such lines in three hours: their read was nothing else, and the
lines of a switch that mattered were as far out of reach as before. The
journal is now read newest first and the lines are passed over one by one,
so no number of them stands between the collector and the others.
"""

from __future__ import annotations

import functools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import atexit
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import process_log_data  # noqa: E402
import test_audit_col_inventory as collector  # noqa: E402  (remote script harness)

MONITOR = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")

OVERLAP = ("Dec 07 %s leaf01 sx_sdk[2211]: ERROR   BULK_COUNTER: client_pid=%d, "
           "Parallel port counter sessions cannot have any port overlap, cannot proceed")
IN_USE = ("Dec 07 %s leaf01 sx_sdk[2211]: ERROR   BULK_COUNTER: client_pid=%d, "
          "failed to select port session (Resource is in use)")
BGP_DOWN = ("Dec 07 06:35:%02d leaf01 bgpd[3100]: [PXVXG-TFNNT] %%ADJCHANGE: neighbor "
            "swp%ds0(spine01) in vrf default Down BGP Notification send ERROR")
OTHER_SDK = ("Dec 07 07:00:01 leaf01 sx_sdk[2211]: ERROR   BULK_COUNTER: client_pid=4100, "
             "failed to read the counters of port 0x1a100 (Driver Error)")
LEFT_OUT = "__NFA_LOG_LEFT_OUT__:PORT_COUNTER_SESSIONS:"

# journalctl as the log section calls it: the error priorities come from a
# file, newest last, through --grep and --lines; every other source is empty.
JOURNAL_STAND_IN = r"""#!/bin/sh
case " $* " in
    *" journalctl "*) ;;
    *" systemctl is-active "*) exit 0 ;;
    *) exec "$NFA_HARNESS_TIMEOUT" "$@" ;;
esac
priority="" pattern="" lines="" reverse=""
for value do
    case "$value" in
        --priority=*) priority=${value#--priority=} ;;
        --grep=*) pattern=${value#--grep=} ;;
        --lines=*) lines=${value#--lines=} ;;
        --reverse) reverse=reverse ;;
        -u|-k|-t) priority=none ;;
    esac
done
[ "$priority" = 0..3 ] || exit 0
printf '%s %s\n' "${lines:-all}" "${reverse:-forward}" >> "$NFA_JOURNAL_CALLS"
[ -z "$NFA_JOURNAL_FAIL" ] || exit 1
if [ -n "$pattern" ]; then grep -E "$pattern" "$NFA_JOURNAL"; else cat "$NFA_JOURNAL"; fi |
    tail -n "${lines:-1000000}" |
    if [ -n "$reverse" ]; then
        awk '{ line[NR] = $0 } END { for (i = NR; i >= 1; i--) print line[i] }'
    else
        cat
    fi
exit 0
"""


@functools.lru_cache(maxsize=None)
def stand_in_bin():
    temporary = tempfile.TemporaryDirectory()
    atexit.register(temporary.cleanup)
    root = Path(temporary.name)
    (root / "timeout").write_text(JOURNAL_STAND_IN, encoding="utf-8")
    (root / "timeout").chmod(0o755)
    return root


def collect(test, journal_lines, fail=False):
    """The log section of the collector over this journal: (lines, how the
    journal was asked: "<--lines> <reverse|forward>" per read)."""
    temporary = tempfile.TemporaryDirectory()
    test.addCleanup(temporary.cleanup)
    root = Path(temporary.name)
    (root / "journal").write_text("\n".join(journal_lines) + "\n", encoding="utf-8")
    (root / "calls").write_text("", encoding="utf-8")
    (root / "clock").write_text("1000\n", encoding="utf-8")
    (root / "ip-link.txt").write_text(collector.ip_link_sample(["swp1"]), encoding="utf-8")
    (root / "dom").mkdir()
    (root / "ethtool.calls").write_text("", encoding="utf-8")
    harness = collector.stand_in_bin()
    ran = subprocess.run(
        ["/bin/sh"], input=collector.remote_script("logs"),
        env={"PATH": os.pathsep.join((str(stand_in_bin()), str(harness), "/usr/bin:/bin")),
             "NFA_HARNESS_TIMEOUT": str(harness / "timeout"),
             "NFA_JOURNAL": str(root / "journal"), "NFA_JOURNAL_CALLS": str(root / "calls"),
             "NFA_CLOCK": str(root / "clock"), "NFA_IP_LINK": str(root / "ip-link.txt"),
             "NFA_DOM": str(root / "dom"), "NFA_ETHTOOL_CALLS": str(root / "ethtool.calls"),
             "NFA_SNAPSHOT_BLOCKED": "", "NFA_JOURNAL_FAIL": "1" if fail else ""},
        check=False, capture_output=True, text=True, timeout=120)
    test.assertEqual(ran.returncode, 0, ran.stderr[-600:])
    out = ran.stdout
    block = out[out.index("===LOG_DATA_START==="):out.index("===LOG_DATA_END===")]
    return block.splitlines(), (root / "calls").read_text(encoding="utf-8").splitlines()


def section(lines, name):
    """The lines of one section of the log block."""
    start = lines.index(name + ":") + 1
    end = next((i for i in range(start, len(lines))
                if lines[i].endswith("_LOGS:") and " " not in lines[i]), len(lines))
    return lines[start:end]


def night_of_counter_sessions(pairs=400):
    """Three sessions drop at 06:35, then the SDK writes `pairs` line pairs."""
    journal = [BGP_DOWN % (second, second) for second in (1, 2, 3)]
    for index in range(pairs):
        stamp = "%02d:%02d:%02d" % (7 + index // 3600, index // 60 % 60, index % 60)
        journal += [OVERLAP % (stamp, 4000 + index), IN_USE % (stamp, 4000 + index)]
    return journal


class CollectorTests(unittest.TestCase):
    def test_the_lines_that_dropped_bgp_stay_in_the_sample(self):
        lines, asked = collect(self, night_of_counter_sessions())
        for name in ("SYSTEM_CRITICAL_LOGS", "JOURNALCTL_PRIORITY_LOGS"):
            with self.subTest(section=name):
                got = section(lines, name)
                self.assertEqual([line for line in got if "ADJCHANGE" in line],
                                 [BGP_DOWN % (second, second) for second in (1, 2, 3)])
                self.assertFalse([line for line in got if "BULK_COUNTER" in line])
        # Both reads go backwards from the newest line.
        self.assertEqual(asked, ["200000 reverse", "200000 reverse"])

    def test_no_number_of_such_lines_stands_before_the_others(self):
        # 12,000 lines after the sessions dropped: six times the first rule's read.
        lines, _asked = collect(self, night_of_counter_sessions(pairs=6000))
        for name in ("SYSTEM_CRITICAL_LOGS", "JOURNALCTL_PRIORITY_LOGS"):
            with self.subTest(section=name):
                self.assertEqual([line for line in section(lines, name) if "ADJCHANGE" in line],
                                 [BGP_DOWN % (second, second) for second in (1, 2, 3)])
        self.assertIn(LEFT_OUT + "12000", lines)
        self.assertFalse([line for line in lines if "BULK_COUNTER" in line])

    def test_a_read_that_fails_is_a_failed_source(self):
        lines, _asked = collect(self, night_of_counter_sessions(pairs=3), fail=True)
        self.assertIn("__NFA_LOG_SOURCE_STATUS__:JOURNAL_PRIORITY:ERROR", lines)
        self.assertIn("__NFA_LOG_SOURCE_STATUS__:SYSTEM_CRITICAL:ERROR", lines)
        self.assertFalse([line for line in lines if "ADJCHANGE" in line or "LEFT_OUT" in line])
        lines, _asked = collect(self, night_of_counter_sessions(pairs=3))
        self.assertIn("__NFA_LOG_SOURCE_STATUS__:JOURNAL_PRIORITY:OK", lines)
        self.assertIn("__NFA_LOG_SOURCE_STATUS__:SYSTEM_CRITICAL:OK", lines)

    def test_what_was_left_out_is_counted_once(self):
        lines, _asked = collect(self, night_of_counter_sessions(pairs=400))
        self.assertEqual([line for line in lines if line.startswith("__NFA_LOG_LEFT_OUT__")],
                         [LEFT_OUT + "800"])
        # The count stands in the section of the widest read.
        self.assertIn(LEFT_OUT + "800", section(lines, "JOURNALCTL_PRIORITY_LOGS"))

    def test_a_switch_without_such_lines_says_nothing(self):
        lines, _asked = collect(self, [BGP_DOWN % (1, 1)])
        self.assertFalse([line for line in lines if "LEFT_OUT" in line])
        self.assertEqual(section(lines, "SYSTEM_CRITICAL_LOGS")[-1], BGP_DOWN % (1, 1))

    def test_only_the_two_lines_of_a_met_session_are_left_out(self):
        lines, _asked = collect(self, night_of_counter_sessions(pairs=5) + [OTHER_SDK])
        self.assertIn(OTHER_SDK, section(lines, "JOURNALCTL_PRIORITY_LOGS"))
        self.assertIn(OTHER_SDK, section(lines, "SYSTEM_CRITICAL_LOGS"))
        self.assertIn(LEFT_OUT + "10", lines)

    def test_the_newest_lines_are_still_the_ones_kept(self):
        journal = []
        for index in range(100):
            journal.append("Dec 07 05:%02d:%02d leaf01 agentd[900]: ERROR reading the sensor of swp%d"
                           % (index // 60, index % 60, index))
            journal.append(OVERLAP % ("05:%02d:%02d" % (index // 60, index % 60), 5000 + index))
        lines, _asked = collect(self, journal)
        kept = [line for line in section(lines, "JOURNALCTL_PRIORITY_LOGS") if "agentd" in line]
        self.assertEqual(len(kept), 75)
        self.assertEqual(kept[0].rsplit(" ", 1)[-1], "swp25")
        self.assertEqual(kept[-1].rsplit(" ", 1)[-1], "swp99")
        critical = [line for line in section(lines, "SYSTEM_CRITICAL_LOGS") if "agentd" in line]
        self.assertEqual(len(critical), 50)
        self.assertEqual(critical[-1].rsplit(" ", 1)[-1], "swp99")

    def test_a_switch_that_reads_syslog_leaves_them_out_too(self):
        start = MONITOR.index('echo "SYSTEM_CRITICAL_LOGS:"')
        block = MONITOR[start:MONITOR.index("_nfa_log_status SYSTEM_CRITICAL OK", start)]
        self.assertIn('| grep -v -E "$_nfa_log_noise" | tail -50 |', block)


class AnalyzerTests(unittest.TestCase):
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
        with open(os.path.join(tmp.name, "log_summary.json"), encoding="utf-8") as handle:
            summary = json.load(handle)
        report = Path(tmp.name, "log-analysis.html").read_text(encoding="utf-8")
        return summary, report

    def sample(self, left_out=None, host="leaf01"):
        note = "" if left_out is None else "%s%d\n" % (LEFT_OUT, left_out)
        return ("__NFA_LOG_CLOCK__:2026-12-07T07:45:00+0000\n"
                "SYSTEM_CRITICAL_LOGS:\n" + (BGP_DOWN % (1, 1)).replace("leaf01", host) + "\n"
                "JOURNALCTL_PRIORITY_LOGS:\n" + note
                + (BGP_DOWN % (1, 1)).replace("leaf01", host) + "\n")

    def test_the_summary_and_the_report_tell_what_was_left_out(self):
        summary, report = self.analyze({
            "leaf01": self.sample(800), "leaf02": self.sample(46, "leaf02"),
            "leaf03": self.sample(None, "leaf03")})
        self.assertEqual(summary["left_out"],
                         {"port_counter_sessions": {"lines": 846, "devices": 2}})
        self.assertIn('<div class="sample-note">Not in the sample: 846 lines the switch SDK '
                      "wrote when two readers asked for the port counters at once "
                      "(sx_sdk BULK_COUNTER) on 2 device(s).", report)

    def test_the_count_is_no_event_of_the_device(self):
        with_note, _report = self.analyze({"leaf01": self.sample(800)})
        without, _report = self.analyze({"leaf01": self.sample(None)})
        self.assertEqual(with_note["device_counts"], without["device_counts"])
        self.assertEqual(with_note["totals"], without["totals"])
        self.assertFalse([m for m in with_note["recent_messages"].get("leaf01", [])
                          if "LEFT_OUT" in m])

    def test_nothing_left_out_is_no_note(self):
        summary, report = self.analyze({"leaf01": self.sample(None)})
        self.assertEqual(summary["left_out"], {})
        self.assertNotIn('<div class="sample-note">', report)

    def test_a_count_of_a_kind_this_version_does_not_know_is_not_shown_as_a_line(self):
        content = self.sample(None).replace(
            "JOURNALCTL_PRIORITY_LOGS:\n",
            "JOURNALCTL_PRIORITY_LOGS:\n__NFA_LOG_LEFT_OUT__:SOMETHING_NEW:12\n")
        summary, report = self.analyze({"leaf01": content})
        self.assertEqual(summary["left_out"], {})
        self.assertNotIn("SOMETHING_NEW", report)
        self.assertNotIn("SOMETHING_NEW", json.dumps(summary))


if __name__ == "__main__":
    unittest.main()
