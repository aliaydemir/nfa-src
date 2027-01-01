#!/usr/bin/env python3
"""A line that is a page long is kept up to a thousand characters.

Seen on a fabric of 572 switches. A daemon wrote the whole reply of a failed
request into the journal (``nv-umf-contractd ... Failed ManageSubscriptions
request: <rpc error ...>``), up to 38,235 characters a line, and no two of
them the same beyond their numbers. Of 14,333 lines in the sample 423 were
longer than 1,000 characters, on 151 switches: they were 76% of its bytes.
The samples of 122 switches were about 165 KB each, the report of that
collection 16 MB and the log export 15 MB.

The collector keeps a line up to 1,000 characters and writes after them how
many more it had. Lines that are alike that far are alike: what is left of
them looks the same, and the newest says how many more there were.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import process_log_data  # noqa: E402
from test_log_sections_take_the_newest_lines import collect, section, stamp  # noqa: E402

MONITOR = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
MORE = "__NFA_LOG_MORE__:"
LIMIT = 1000
HEAD = "%s leaf01 nv-umf-contractd[1700]: WARN contract_service.go:311 Failed ManageSubscriptions request: <rpc error: code = Canceled desc = "


def cut(line):
    """A line as the collector keeps it."""
    if len(line) <= LIMIT:
        return line
    return "%s ... [+%d more characters]" % (line[:LIMIT], len(line) - LIMIT)


def reply(index, length, tail="path"):
    """A warning of ``length`` characters whose reply names other paths each time."""
    head = HEAD % stamp(index)
    body = " ".join("%s=/interfaces/interface[name=swp%d]/state/counters" % (tail, index * 100 + number)
                    for number in range(length // 40 + 2))
    line = (head + "x" * (LIMIT - len(head)) + " " + body)[:length]
    assert len(line) == length, (len(line), length)
    return ("nv-umf-contractd.service", 4, line)


def warnings(lines):
    return [line for line in section(lines, "JOURNALCTL_WARNING_LOGS") if not line.startswith("__NFA_LOG_SOURCE")]


class CollectorTests(unittest.TestCase):
    def test_a_line_of_a_page_is_kept_to_a_thousand_characters(self):
        long_line = reply(1, 38235)
        lines, _asked = collect(self, [long_line])
        self.assertEqual(warnings(lines), [cut(long_line[2])])
        self.assertEqual(len(warnings(lines)[0]), LIMIT + len(" ... [+37235 more characters]"))
        self.assertTrue(warnings(lines)[0].endswith(" ... [+37235 more characters]"))

    def test_a_line_up_to_the_limit_is_whole(self):
        for length in (400, 999, 1000):
            with self.subTest(length=length):
                line = reply(1, length)
                lines, _asked = collect(self, [line])
                self.assertEqual(warnings(lines), [line[2]])

    def test_one_character_more_is_cut_and_said(self):
        line = reply(1, 1001)
        lines, _asked = collect(self, [line])
        self.assertEqual(warnings(lines), [line[2][:LIMIT] + " ... [+1 more characters]"])

    def test_lines_alike_up_to_the_cut_are_alike(self):
        # Forty replies, each with other paths beyond the first thousand characters.
        journal = [reply(index, 6000 + index) for index in range(40)]
        lines, _asked = collect(self, journal)
        self.assertEqual(warnings(lines), [cut(row[2]) for row in journal[-3:]] + [MORE + "37"])

    def test_lines_that_differ_before_the_cut_are_not_alike(self):
        def about(index, neighbour):
            unit, priority, line = reply(index, 6000)
            return (unit, priority, line.replace("desc = ", "desc = neighbour %s " % neighbour, 1)[:6000])
        journal = [about(index, "fd00::%x" % (index % 2 + 1)) for index in range(12)]
        lines, _asked = collect(self, journal)
        got = warnings(lines)
        self.assertEqual(len([line for line in got if "neighbour fd00::1 " in line]), 3)
        self.assertEqual(len([line for line in got if "neighbour fd00::2 " in line]), 3)
        self.assertEqual([line for line in got if line.startswith(MORE)], [MORE + "3", MORE + "3"])

    def test_a_line_is_chosen_by_all_of_it(self):
        # The interface of this change is named beyond the cut: the line is
        # in the section of interface changes all the same, cut.
        head = "%s leaf01 switchd[900]: sync of the ports that changed: " % stamp(5)
        line = head + "y" * 1500 + " swp7 carrier down, port disabled"
        lines, _asked = collect(self, [("switchd.service", 5, line)])
        self.assertIn(cut(line), section(lines, "NETWORK_INTERFACE_LOGS"))

    def test_short_lines_are_not_touched(self):
        journal = [("frr.service", 4, "%s leaf01 zebra[3000]: 10.0.0.%d stale route warning" % (stamp(index), index))
                   for index in range(20)]
        lines, _asked = collect(self, journal)
        self.assertEqual(warnings(lines), [row[2] for row in journal])

    def test_the_limit_is_one_number_of_the_collector(self):
        self.assertEqual(MONITOR.count("_nfa_log_long=1000"), 1)
        self.assertIn('-v long="$_nfa_log_long"', MONITOR)


class AwkTests(unittest.TestCase):
    """The same cut on the awks a switch can have."""

    def program(self):
        marker = "-v alike=\"$_nfa_log_alike\" '\\''"
        start = MONITOR.index(marker) + len(marker)
        return MONITOR[start:MONITOR.index("'\\''", start)]

    def test_every_awk_cuts_the_same(self):
        lines = [reply(index, 3000 + 7 * index)[2] for index in range(6)] + [reply(9, 800)[2]]
        newest_first = list(reversed(lines))
        expected = [cut(lines[3]), cut(lines[4]), cut(lines[5]), MORE + "3", lines[6]]
        tried = []
        for name in ("awk", "gawk", "mawk", "original-awk"):
            awk = shutil.which(name)
            if not awk:
                continue
            tried.append(name)
            with self.subTest(awk=name):
                ran = subprocess.run(
                    [awk, "-v", "keep=50", "-v", "count=", "-v", "noise=BULK_COUNTER: never", "-v", "want=",
                     "-v", "skip=", "-v", "long=%d" % LIMIT, "-v", "alike=3", self.program()],
                    input="\n".join(newest_first) + "\n", capture_output=True, text=True, timeout=60, check=False,
                    env={"LC_ALL": "C", "PATH": os.environ.get("PATH", "/usr/bin:/bin")})
                self.assertEqual(ran.returncode, 0, ran.stderr[-400:])
                self.assertEqual(ran.stdout.splitlines(), expected)
        self.assertIn("awk", tried)

    def test_without_a_limit_nothing_is_cut(self):
        line = reply(1, 5000)[2]
        ran = subprocess.run(
            [shutil.which("awk"), "-v", "keep=50", "-v", "count=", "-v", "noise=BULK_COUNTER: never", "-v", "want=",
             "-v", "skip=", "-v", "alike=3", self.program()],
            input=line + "\n", capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(ran.stdout.splitlines(), [line])


class AnalyzerTests(unittest.TestCase):
    def analyze(self, content):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        analyzer = process_log_data.LogAnalyzer(tmp.name)
        log_file = os.path.join(tmp.name, "leaf01_logs.txt")
        with open(log_file, "wb") as handle:
            handle.write(content)
        self.assertTrue(analyzer.process_device_logs("leaf01", log_file))
        with open(os.devnull, "w") as quiet:
            stdout, sys.stdout = sys.stdout, quiet
            try:
                analyzer.save_summary_data()
                analyzer.generate_html_report()
            finally:
                sys.stdout = stdout
        root = Path(tmp.name)
        return (json.loads((root / "export" / "log.json").read_text(encoding="utf-8")),
                (root / "log-analysis.html").read_text(encoding="utf-8"))

    def sample(self, *lines):
        return ("__NFA_LOG_CLOCK__:2026-12-08T04:45:00+0000\nJOURNALCTL_WARNING_LOGS:\n"
                "__NFA_LOG_SOURCE_STATUS__:JOURNAL_WARNING:OK\n").encode() + b"\n".join(lines) + b"\n"

    def test_the_export_and_the_report_have_the_cut_line(self):
        kept = cut(reply(1, 38235)[2])
        export, report = self.analyze(self.sample(kept.encode(), (MORE + "37").encode()))
        self.assertEqual([row["message"] for row in export["rows"]], [kept])
        self.assertEqual(export["rows"][0]["repeats"], 37)
        self.assertLess(len(export["rows"][0]["message"]), 1100)
        self.assertIn("[+37235 more characters]", report)

    def test_the_export_shows_no_secret_of_a_command(self):
        """It needs no login, and a switch writes down what somebody types: "nv action upload ... scp://ops:PASSWORD@server"."""
        prefix = "Dec 08 04:%02d:00 leaf01 "
        cases = (("nv-cli: ERROR ops nv set system snmp-server readonly-community Example-1 access any", "readonly-community [hidden]"),
                 ("nv-cli: ERROR ops nv action upload system config files startup.yaml scp://ops:Exam@ple-1@192.0.2.9/a.yaml", "scp://[hidden]@192.0.2.9/a.yaml"),
                 ("nv-cli: ERROR ops nv action decrypt system config files startup.yaml passphrase Example-1", "passphrase [hidden]"),
                 ('nvued[3901]: ERROR: werkzeug "PATCH /nvue_v1/system/snmp-server/readonly-community/Example-1/access/any?rev=5"', "readonly-community/[hidden]/access/any?rev=5\""),
                 ("sudo[9]: ops : 1 incorrect password attempt ; COMMAND=/usr/bin/snmpwalk -v2c -c Example-1 192.0.2.1", "COMMAND=/usr/bin/snmpwalk [hidden]"),
                 ("sudo[9]: ops : 1 incorrect password attempt ; COMMAND=/usr/bin/nv set system aaa tacacs server 1 secret Example-1", "server 1 secret [hidden]"),
                 ("sshd[77]: error: Failed password for ops from 192.0.2.7 port 22 ssh2", "Failed password for ops from 192.0.2.7 port 22 ssh2"),
                 # Typed where the name is asked for
                 ("sshd[77]: error: Failed password for invalid user Example 1 from 192.0.2.7 port 22 ssh2", "for invalid user [hidden] from 192.0.2.7 port 22 ssh2"),
                 ("sshd[77]: error: Connection closed by invalid user Example-1 192.0.2.7 port 22 [preauth]", "by invalid user [hidden] 192.0.2.7 port 22 [preauth]"),
                 ("sshd[77]: error: PAM: Authentication failure for illegal user Example-1 from 192.0.2.7", "for illegal user [hidden] from 192.0.2.7"),
                 ("passwd[9]: error: pam_unix(passwd:chauthtok): password not changed for ops", "pam_unix(passwd:chauthtok): password not changed for ops"),
                 # The body of a request, and the settings of other programs
                 ('nv-api: ERROR PATCH /nvue_v1/?rev=5 {"readonly-community": {"Example-1": {"access": {}}, "Example-2": {}}}', '"readonly-community": [hidden]'),
                 ('nv-api: ERROR PATCH /nvue_v1/vrf?rev=5 {"password": "a \\"b\\", Example-1", "remote-as": "external"}', '{"password": [hidden], "remote-as": "external"}'),
                 ("nvued[3901]: ERROR: werkzeug GET /nvue_v1/?pointers=%22%2Fsystem%2Fsnmp-server%2Freadonly-community%2FExample-1%22%2C%22%2Fqos%22",
                  "%2Freadonly-community%2F[hidden]%22%2C%22%2Fqos%22"),
                 ("nvued[3901]: ERROR: usermod -p $6$Example$Example.1/2 ops", "usermod -p [hidden] ops"),
                 ("agent[5]: error: api_key=Example-1 was refused", "api_key=[hidden] was refused"),
                 ('agent[5]: error: body "{\\"password\\": \\"Example 1\\"}" refused', 'body "{\\"password\\": [hidden]}" refused'),
                 ("agent[5]: error: headers Authorization: Bearer Example-1", "headers Authorization: Bearer [hidden]"),
                 ("agent[5]: error: cannot read http://192.0.2.9/image.bin?sig=Example-1 (403)", "http://192.0.2.9/image.bin?[hidden] (403)"),
                 ("bgpd[7]: error: vty[3]@(config-router)# neighbor 192.0.2.1 password Example-1", "neighbor 192.0.2.1 password [hidden]"),
                 ("sudo[9]: ops : command not allowed ; USER=root ; ENV=COMMUNITY=Example-1 ; COMMAND=/usr/bin/env", "ENV=[hidden] ; COMMAND=/usr/bin/env"),
                 ("sudo[9]: ops : 3 incorrect password attempts ; COMMAND=/usr/bin/nv --color=off set system aaa tacacs server 1 secret Example-1",
                  "nv --color=off set system aaa tacacs server 1 secret [hidden]"),
                 ("sudo[9]: ops : 2 incorrect password attempts ; COMMAND=/usr/bin/systemctl stop lldpd", "COMMAND=/usr/bin/systemctl stop lldpd"))
        export, report = self.analyze(self.sample(*((prefix % (20 + number) + text).encode() for number, (text, _end) in enumerate(cases))))
        shown = sorted(row["message"] for row in export["rows"])
        self.assertEqual(len(shown), len(cases))
        for message, (_text, end) in zip(shown, cases):
            self.assertTrue(message.endswith(end), message)
            self.assertNotIn("Exam", message)
        self.assertIn("Example-1", report)          # the page needs one

    def test_a_cut_through_a_character_does_not_stop_the_analysis(self):
        # An awk that counts bytes can cut a character of several in two.
        whole = (HEAD % "Dec 08 04:44:59") + "é" * 600
        kept = whole.encode()[:LIMIT] + b" ... [+%d more characters]" % (len(whole.encode()) - LIMIT)
        self.assertNotEqual(kept[:LIMIT].decode("utf-8", errors="ignore").encode(), kept[:LIMIT])
        export, _report = self.analyze(self.sample(kept))
        self.assertEqual(len(export["rows"]), 1)
        self.assertTrue(export["rows"][0]["message"].endswith("more characters]"))


if __name__ == "__main__":
    unittest.main()
