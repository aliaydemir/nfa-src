#!/usr/bin/env python3
"""Every section of the log sample holds the newest lines of its window.

Seen on a fabric of 572 switches. The sections asked the journal for a
window and a number of lines:

    journalctl -u frr --since="2 hours ago" --lines=200

The systemd of those switches answers that with the first 200 lines of the
window, not the last. A backend leaf and its spine had a BGP session that
failed to come up once a second: all 200 lines of their routing section were
from two hours before the collection, and the warning section of 27 switches
ended two and a half hours before it. Only the two sections of error
priorities, which were already read newest first, showed what a switch had
just written.

Every journal read of the log section goes newest first now. A read that
only turned round would have filled a section with the trail this
collection leaves on the switch (a sudo line for every port it reads, the
lines nvued writes for every nv show), so what a section does not show is
passed over before its lines are counted.
"""

from __future__ import annotations

import atexit
from datetime import datetime
import functools
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import test_audit_col_inventory as collector  # noqa: E402  (remote script harness)
from test_log_sample_keeps_room_for_real_lines import section  # noqa: E402

MONITOR = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")

# journalctl as the systemd of those switches answers: the journal is a file
# of "<unit>\t<priority>\t<line>", oldest first. With --lines and no
# --reverse it gives the FIRST lines of the window; with --reverse the
# newest ones, newest first. --grep exits 1 when nothing matched.
JOURNAL_STAND_IN = r"""#!/bin/sh
case " $* " in
    *" journalctl "*) ;;
    *" systemctl is-active "*)
        for unit do :; done
        case " $NFA_STOPPED " in *" $unit "*) exit 3 ;; esac
        exit 0 ;;
    *" sudo -n cat /"*) for file do :; done; exec cat "$file" ;;
    *" dmesg --level"*) if [ -n "$NFA_OLD_TOOLS" ]; then exec dmesg "--${*#*dmesg --}"; fi; exec "$NFA_HARNESS_TIMEOUT" "$@" ;;
    *) exec "$NFA_HARNESS_TIMEOUT" "$@" ;;
esac
unit="" kernel="" low="" high="" pattern="" lines="" reverse="" tags="" quiet="" previous=""
seen=""
for value do
    # timeout has a -k of its own: only what follows journalctl is its own.
    if [ "$value" = journalctl ]; then seen=yes; previous=""; continue; fi
    [ -n "$seen" ] || continue
    case "$previous" in
        -u) unit=$value ;;
        -t) tags=yes ;;
    esac
    case "$value" in
        --priority=*) low=${value#--priority=}; high=${low##*..}; low=${low%%..*} ;;
        --grep=*) pattern=${value#--grep=} ;;
        --lines=*) lines=${value#--lines=} ;;
        --reverse) reverse=reverse ;;
        --quiet) quiet=quiet ;;
        -k) kernel=kernel ;;
    esac
    previous=$value
done
printf '%s %s %s\n' "${unit:-${kernel:-${tags:+auth}}}${low:+priority $low..$high}" \
    "${lines:-all}" "${reverse:-forward}" >> "$NFA_JOURNAL_CALLS"
[ -z "$NFA_JOURNAL_FAIL" ] || exit "$NFA_JOURNAL_FAIL"
[ -z "$tags" ] || [ -n "$NFA_OLD_TOOLS" ] || exit 1
if [ -n "$pattern" ] && [ -n "$NFA_OLD_TOOLS" ]; then
    echo "Compiled without pattern matching support" >&2
    exit 1
fi
case "$pattern" in *[A-Z]*) fold="" ;; *) fold=-i ;; esac
# The header of Debian 10, the start of the switch (a row of the unit "boot")
# and the further lines of an entry ("\n" in its row) as journalctl prints them.
[ -z "$NFA_OLD_TOOLS$quiet" ] || [ -n "$quiet" ] || echo "-- Logs begin at Mon 2026-12-07 09:23:09 UTC, end at Mon 2026-12-07 12:43:13 UTC. --"
[ -n "$quiet" ] || awk -F '\t' '$1 == "boot" { print $3 }' "$NFA_JOURNAL"
found=$(awk -F '\t' -v unit="$unit" -v kernel="$kernel" -v low="$low" -v high="$high" '
        $1 == "boot" { next }
        unit != "" && $1 != unit ".service" { next }
        kernel != "" && $1 != "kernel" { next }
        low != "" && ($2 + 0 < low + 0 || $2 + 0 > high + 0) { next }
        { print $3 }' "$NFA_JOURNAL" |
    if [ -n "$pattern" ]; then grep $fold -E "$pattern"; else cat; fi |
    if [ -n "$reverse" ]; then
        awk '{ line[NR] = $0 } END { for (i = NR; i >= 1; i--) print line[i] }'
    else
        cat
    fi | head -n "${lines:-1000000}")
if [ -n "$found" ]; then
    printf '%s\n' "$found" | sed 's/\\n/\n                             /g'
    exit 0
fi
[ -n "$quiet" ] || echo "-- No entries --"
[ -z "$pattern" ] || exit 1
exit 0
"""


@functools.lru_cache(maxsize=None)
def stand_in_bin():
    temporary = tempfile.TemporaryDirectory()
    atexit.register(temporary.cleanup)
    root = Path(temporary.name)
    (root / "timeout").write_text(JOURNAL_STAND_IN, encoding="utf-8")
    (root / "timeout").chmod(0o755)
    # What the switch runs on: "none" on hardware.
    (root / "systemd-detect-virt").write_text(
        '#!/bin/sh\necho "$NFA_VIRT"\n[ "$NFA_VIRT" != none ]\n', encoding="utf-8")
    (root / "systemd-detect-virt").chmod(0o755)
    return root


# journalctl and dmesg of Debian 10, which Cumulus had before 5.9.
OLD_TOOLS = {
    "journalctl": "#!/bin/sh\necho 'systemd 241 (241)'\necho '+PAM +SECCOMP -PCRE2 default-hierarchy=hybrid'\n",
    "dmesg": """#!/bin/sh
case "$*" in
    *--help*) echo " -l, --level <list>  restrict output to defined levels"; exit 0 ;;
    *--since*) echo "dmesg: unrecognized option '--since=3 hours ago'" >&2; exit 1 ;;
esac
awk '{ printf "[%12.6f] swp1: too old\\n[%12.6f] switch-asic: fan of the last hour\\n", $1 - 20000, $1 - 60 }' /proc/uptime
""",
}


def collect(test, journal, fail="", virt="none", old_tools=False, stopped=None):
    """The log section of the collector over this journal: (lines, how the
    journal was asked: "<what> <--lines> <reverse|forward>" per read). stopped:
    {unit: the lines of its file} for services that do not run."""
    temporary = tempfile.TemporaryDirectory()
    test.addCleanup(temporary.cleanup)
    root = Path(temporary.name)
    (root / "journal").write_text("".join("%s\t%d\t%s\n" % row for row in journal),
                                  encoding="utf-8")
    (root / "calls").write_text("", encoding="utf-8")
    (root / "clock").write_text("1000\n", encoding="utf-8")
    (root / "ip-link.txt").write_text(collector.ip_link_sample(["swp1"]), encoding="utf-8")
    (root / "dom").mkdir()
    (root / "ethtool.calls").write_text("", encoding="utf-8")
    harness = collector.stand_in_bin()
    (root / "tools").mkdir()
    for name, text in OLD_TOOLS.items() if old_tools else ():
        (root / "tools" / name).write_text(text, encoding="utf-8")
        (root / "tools" / name).chmod(0o755)
    script = collector.remote_script("logs")
    for unit, lines in (stopped or {}).items():
        test.assertIn(f"/var/log/{unit}.log", script)
        script = script.replace(f"/var/log/{unit}.log", str(root / f"{unit}.log"))
        (root / f"{unit}.log").write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    ran = subprocess.run(
        ["/bin/sh"], input=script,
        env={"PATH": os.pathsep.join((str(root / "tools"), str(stand_in_bin()), str(harness), "/usr/bin:/bin")),
             "NFA_OLD_TOOLS": "yes" if old_tools else "", "NFA_STOPPED": " ".join(stopped or ()),
             "NFA_HARNESS_TIMEOUT": str(harness / "timeout"),
             "NFA_JOURNAL": str(root / "journal"), "NFA_JOURNAL_CALLS": str(root / "calls"),
             "NFA_CLOCK": str(root / "clock"), "NFA_IP_LINK": str(root / "ip-link.txt"),
             "NFA_DOM": str(root / "dom"), "NFA_ETHTOOL_CALLS": str(root / "ethtool.calls"),
             "NFA_SNAPSHOT_BLOCKED": "", "NFA_JOURNAL_FAIL": fail, "NFA_VIRT": virt},
        check=False, capture_output=True, text=True, timeout=120)
    test.assertEqual(ran.returncode, 0, ran.stderr[-600:])
    out = ran.stdout
    block = out[out.index("===LOG_DATA_START==="):out.index("===LOG_DATA_END===")]
    return block.splitlines(), (root / "calls").read_text(encoding="utf-8").splitlines()


def stamp(index):
    return "Dec 07 %02d:%02d:%02d" % (11 + index // 3600, index // 60 % 60, index % 60)


def bgp(index):
    # A neighbour of its own each: lines that differ only in their numbers
    # are alike, and a section keeps three of those
    # (test_log_repeating_lines_are_counted).
    return ("frr.service", 3, "%s leaf01 bgpd[3100]: [NQGZV] bgp_connect_success: "
            "bgp_getsockname(): failed for peer fd00::%x, fd %d" % (stamp(index), index + 1, index))


def sudo_trail(index, priority=5):
    return ("session-12.scope", priority,
            "%s leaf01 sudo[%d]:  cumulus : TTY=unknown ; PWD=/home/cumulus ; USER=root ; "
            "COMMAND=/usr/sbin/ethtool -m swp%d" % (stamp(index), 7000 + index, index % 64 + 1))


def numbers(lines, marker):
    return [int(line.rsplit(" ", 1)[-1]) for line in lines if marker in line]


class NewestLinesTests(unittest.TestCase):
    def test_the_routing_section_holds_what_the_switch_wrote_last(self):
        lines, _asked = collect(self, [bgp(index) for index in range(7200)])
        got = numbers(section(lines, "FRR_ROUTING_LOGS"), "bgp_connect_success")
        # The last 200 of two hours, oldest first; the first 200 were shown before.
        self.assertEqual(got, list(range(7000, 7200)))
        self.assertIn("__NFA_LOG_SOURCE_STATUS__:FRR:OK", lines)

    def test_each_daemon_section_holds_its_newest_lines(self):
        cases = (("switchd", "SWITCHD_LOGS", "switchd[900]: port swp%d link down event %d"),
                 ("mstpd", "MSTPD_STP_LOGS", "mstpd[700]: port swp%d state change %d"),
                 ("clagd", "CLAGD_MLAG_LOGS", "clagd[800]: Peer bond%d backup check %d"),
                 ("nvued", "NVUE_CONFIG_LOGS", "nvued[600]: config apply of swp%d revision %d"))
        journal = []
        for index in range(250):
            for unit, _name, text in cases:
                journal.append((unit + ".service", 6,
                                "%s leaf01 %s" % (stamp(index), text % (index, index))))
        lines, _asked = collect(self, journal)
        for unit, name, text in cases:
            with self.subTest(section=name):
                got = numbers(section(lines, name), text.split("[")[0] + "[")
                # clagd has a line for every bond when the other switch is gone
                self.assertEqual(got, list(range(50 if unit == "clagd" else 200, 250)))

    def test_what_is_no_entry_is_no_error(self):
        # An entry of several lines, the header of an older journalctl, a restart.
        boot = ("boot", 0, "-- Boot 3f2a5b6c7d8e9f00112233445566778f --")
        crash = ("any.service", 3, "%s leaf01 agent[7]: Unhandled ERROR in poll\\nTraceback (most recent call last):\\n"
                 "  File \"/opt/agent.py\", line 9, in poll\\nKeyError: 'swp1'" % stamp(5))
        for old_tools in (False, True):
            for journal, expected in (([boot], []), ([boot, crash], [crash[2].split("\\n")[0]])):
                with self.subTest(old_tools=old_tools, journal=len(journal)):
                    lines, _asked = collect(self, journal, old_tools=old_tools)
                    for name, nothing in (("SYSTEM_CRITICAL_LOGS", "No system critical logs"),
                                          ("JOURNALCTL_PRIORITY_LOGS", "No high priority journal logs")):
                        self.assertEqual([line for line in section(lines, name) if not line.startswith("__NFA_")],
                                         expected or [nothing])

    def test_ports_that_the_switch_shuts_and_a_restart_of_switchd_are_kept(self):
        # mstpd files its errors as information and starts them with "error, "
        for unit, name, kept, other in (
            ("mstpd", "MSTPD_STP_LOGS", [
                "error, MSTP_IN_rx_bpdu: br_default:swp5 Recvd BPDU on BPDU Guard Port - Port Down",
                "error, PISM_run: br_default:swp6:0 Bridge assurance inconsistent",
                "PVRST_IN_rx_bpdu: PVRST Port swp7 is suspended due to vlan inconsistencies on peer. Deleting the PTP for vlan 10"],
             "clag_send_stp_dump: ClagD Dump Done"),
            ("switchd", "SWITCHD_LOGS", ["switchd.c:2210 SIGTERM received. Switchd terminating."], "switchd.c:4773 Startup complete."),
        ):
            with self.subTest(daemon=unit):
                journal = [(unit + ".service", 6, "%s leaf01 %s[700]: %s" % (stamp(index), unit, text))
                           for index, text in enumerate(kept + [other])]
                lines, _asked = collect(self, journal)
                self.assertEqual([line.split("]: ")[1] for line in section(lines, name) if unit + "[" in line], kept)

    def test_the_last_words_of_a_service_that_is_stopped(self):
        # Then its file is read. rsyslog of the switch writes the first form.
        said = ["switchd[7806]: hal_mlx_platform.c:812 CRIT [event] Firmware boot failure returned from the SDK (5)",
                "switchd[7806]: switchd.c:5470 Startup complete.", "switchd[7806]: switchd.c:2210 [event] SIGTERM signal received. Switchd terminating"]
        three_hours_ago = datetime.fromtimestamp(time.time() - 3 * 3600)  # its day is that of the switch, yesterday right after midnight
        for now, before in (("%Y-%m-%dT05:00:00.123456+00:00", "2020-01-01T05:00:00.123456+00:00"), ("%b %d 05:00:00", "Jan 99 05:00:00")):
            with self.subTest(form=now):
                now = three_hours_ago.strftime(now)
                lines, _asked = collect(self, [], stopped={"switchd": [f"{before} leaf01 switchd[1]: a.c:1 CRIT of long ago"] + [f"{now} leaf01 {text}" for text in said]})
                self.assertEqual([line.split("leaf01 ")[1] for line in section(lines, "SWITCHD_LOGS") if "switchd[" in line], [said[0], said[2]])

    def test_what_the_collection_leaves_in_the_file_of_a_stopped_nvued(self):
        # The file has no process number: "nvued:   ERROR:". A virtual switch has no VPD, and every collection asks for it.
        now = datetime.fromtimestamp(time.time() - 3 * 3600).strftime("%Y-%m-%dT05:00:00.123456+00:00")
        failed = f"{now} leaf01 nvued:   ERROR: Thread-3 cue_acl_v1 commit failed: invalid rule"
        vpd = f"{now} leaf01 nvued:   ERROR: Thread-9 cue_platform_v1.native native.py:2493 Failed to read VPD data"
        for virt, expected in (("kvm", [failed]), ("none", [vpd] * 30)):
            with self.subTest(virt=virt):
                lines, _asked = collect(self, [], virt=virt, stopped={"nvued": [failed] + [vpd] * 40})
                self.assertEqual([line for line in section(lines, "NVUE_CONFIG_LOGS") if "leaf01" in line], expected)

    def test_what_clagd_says_about_the_other_switch_is_kept(self):
        # Its messages are in small letters, and no bond has to be named "bond"
        kept = ["Peer link is down; checking if the peer switch is alive.", "The peer switch is no longer active",
                "Role is now secondary; sent goodbye to peer", "host-01 is no longer dual connected.",
                "HealthCheck: backup connection lost; timeout", "Conflict (host-01): Allowed vlan mismatch"]
        journal = [("clagd.service", 6, "%s leaf01 clagd[1717]: %s" % (stamp(index), text))
                   for index, text in enumerate(kept + ["Initial config loaded", "clean exit"])]
        lines, _asked = collect(self, journal)
        self.assertEqual([line.split("]: ")[1] for line in section(lines, "CLAGD_MLAG_LOGS") if "clagd[" in line], kept)

    def test_an_error_is_kept_whatever_words_it_uses(self):
        # Only lines with one of seven words were kept, of what the switch itself had filed as an error.
        kept = [(2, "smond[912]: Fan direction mismatch! (3 B2F fans, 1 F2B fans)"),
                (2, "smond[912]: System shutting down due to thermal event"),
                (3, "clagd[1717]: vni 10 not configured on peer"),
                (3, "sysmonitor[77]: High load average: 9.5 (4.0)")]
        journal = [("any.service", priority, "%s leaf01 %s" % (stamp(index), text)) for index, (priority, text) in enumerate(kept)]
        lines, _asked = collect(self, journal + [("any.service", 5, "%s leaf01 any[1]: all is well" % stamp(9))])
        self.assertEqual([line.split(" leaf01 ")[1] for line in section(lines, "JOURNALCTL_PRIORITY_LOGS") if " leaf01 " in line],
                         [text for _priority, text in kept])
        lines, _asked = collect(self, [])
        self.assertIn("No high priority journal logs", section(lines, "JOURNALCTL_PRIORITY_LOGS"))

    def test_what_a_section_does_not_show_does_not_use_up_its_room(self):
        # A commit an hour ago, then what nvued writes for the nv show calls
        # of this collection: 400 lines the section never showed.
        journal = [("nvued.service", 6,
                    "%s leaf01 nvued[600]: config commit of revision 41" % stamp(0))]
        journal += [("nvued.service", 6,
                     "%s leaf01 nvued[600]: GET /nvue_v1/interface/swp%d/qos/counters %d"
                     % (stamp(3600 + index), index % 64 + 1, index)) for index in range(400)]
        lines, _asked = collect(self, journal)
        self.assertEqual(section(lines, "NVUE_CONFIG_LOGS"), [
            "__NFA_LOG_SOURCE_STATUS__:NVUE:OK",
            "%s leaf01 nvued[600]: config commit of revision 41" % stamp(0)])

    def test_the_trail_of_the_collection_does_not_fill_the_interface_section(self):
        kernel = ("kernel", 6, "%s leaf01 kernel: swp7: Link is Down" % stamp(10))
        daemon = ("switchd.service", 5,
                  "%s leaf01 switchd[900]: swp7 carrier down, port disabled" % stamp(11))
        journal = [kernel, daemon] + [sudo_trail(3600 + index) for index in range(400)]
        lines, _asked = collect(self, journal)
        got = section(lines, "NETWORK_INTERFACE_LOGS")
        self.assertIn("__NFA_LOG_SOURCE_STATUS__:NETWORK_INTERFACE:OK", got)
        self.assertIn(kernel[2], got)
        self.assertIn(daemon[2], got)
        self.assertFalse([line for line in got if "COMMAND=" in line])

    def test_the_interface_section_holds_the_newest_changes(self):
        journal = [("kernel", 6, "%s leaf01 kernel: swp%d: Link is Down %d" % (stamp(index), index + 1, index))
                   for index in range(100)]
        lines, _asked = collect(self, journal)
        got = numbers(section(lines, "NETWORK_INTERFACE_LOGS"), "Link is Down")
        self.assertEqual(got, list(range(60, 100)))

    def test_a_warning_of_the_kernel_about_a_port_is_one_event(self):
        # It came with the read of the kernel and again with that of all programs.
        warning = "%s leaf01 kernel: bond3: Warning: No 802.3ad response from the link partner" % stamp(10)
        daemon = "%s leaf01 ifreload[812]: swp7: the kernel: link is not up" % stamp(11)
        lines, _asked = collect(self, [("kernel", 4, warning), ("networking.service", 5, daemon)])
        got = section(lines, "NETWORK_INTERFACE_LOGS")
        self.assertEqual((got.count(warning), got.count(daemon)), (1, 1), got)
        # Nor do the lines of a spine that starts again push a notice out
        notice = "%s leaf01 kernel: swp7: link training failed, port disabled" % stamp(5)
        journal = [("kernel", 5, notice)] + [
            ("kernel", 6, "%s leaf01 kernel: swp%d: Link is Up" % (stamp(20 + index), index)) for index in range(1, 49)]
        lines, _asked = collect(self, journal)
        self.assertEqual(section(lines, "NETWORK_INTERFACE_LOGS").count(notice), 1)

    def test_the_warning_section_holds_the_newest_warnings(self):
        journal = []
        for index in range(200):
            journal.append(("frr.service", 4,
                            "%s leaf01 zebra[3000]: 10.0.0.%d stale route warning %d"
                            % (stamp(index), index, index)))
            journal.append(sudo_trail(index, priority=4))
        lines, _asked = collect(self, journal)
        got = section(lines, "JOURNALCTL_WARNING_LOGS")
        self.assertEqual(numbers(got, "stale route warning"), list(range(140, 200)))
        self.assertFalse([line for line in got if "COMMAND=" in line])

    def test_two_logins_at_the_same_moment_are_no_warning(self):
        # NFA's own logins, or NFA's and another tool's, at the full minute.
        locked = ("ssh.service", 4, "%s leaf01 sshd[2725990]: pam_lastlog(sshd:session): "
                  "file /var/log/lastlog is locked/write" % stamp(60))
        full = ("ssh.service", 4, "%s leaf01 sshd[2725991]: pam_lastlog(sshd:session): "
                "unable to open /var/log/lastlog: No space left on device" % stamp(61))
        lines, _asked = collect(self, [locked, full])
        got = section(lines, "JOURNALCTL_WARNING_LOGS")
        self.assertEqual(got, ["__NFA_LOG_SOURCE_STATUS__:JOURNAL_WARNING:OK", full[2]])

    def test_every_read_goes_backwards_from_the_newest_line(self):
        _lines, asked = collect(self, [bgp(1)])
        self.assertEqual(len(asked), 11)
        self.assertEqual([call for call in asked if not call.endswith(" reverse")], [])
        self.assertEqual([call for call in asked if " 200000 " not in call], ["auth 300 reverse"])

    def test_every_section_looks_back_as_far_as_the_page_says(self):
        # Seven of them read two hours: a BGP drop left the page after two of
        # its "last 3 hours", and its other lines changed from error to warning.
        windows = re.findall(r'--since="?([^" ]+ hours) ago"', MONITOR)
        self.assertGreaterEqual(len(windows), 13)
        self.assertEqual(set(windows), {"3 hours"})
        self.assertIn("Log Summary, last 3 hours", (SCRIPT_DIR / "process_log_data.py").read_text(encoding="utf-8"))

    def test_no_journal_read_counts_from_the_start_of_its_window(self):
        start = MONITOR.index('echo "=== COMPREHENSIVE SYSTEM LOGS ==="')
        block = MONITOR[start:MONITOR.index('echo "===LOG_DATA_END==="', start)]
        reads = [line for line in block.splitlines()
                 if "sudo journalctl" in line and not line.lstrip().startswith("#")]
        self.assertEqual(len(reads), 12)  # the logins twice: old tools choose the lines behind the read
        self.assertEqual([line.strip()[:60] for line in reads if "--reverse" not in line], [])
        # _nfa_log_read_newest adds --until itself; systemd 241 needs it
        self.assertEqual([line.strip()[:60] for line in reads
                          if "--until" not in line and "_nfa_log_read_newest" not in line], [])


@unittest.skipUnless(sys.platform == "linux", "/proc/uptime")
class OldToolsTests(unittest.TestCase):
    """Cumulus 5.0 to 5.8: journalctl has no --grep and dmesg no --since.

    journalctl exits 1 there, as it does when nothing matched. Failed logins,
    the changes of the ports and the critical lines of a switch were "none",
    and its hardware log could not be read in any collection.
    """

    def test_the_pattern_is_looked_for_behind_the_read(self):
        login = ("auth.service", 6, "%s leaf01 sshd[77]: Failed password for invalid user x from 192.0.2.9" % stamp(5))
        trail = ("auth.service", 6, "%s leaf01 sudo[78]: cumulus : COMMAND=/usr/bin/true" % stamp(6))
        port = ("kernel", 6, "%s leaf01 kernel: swp7: Link is Down" % stamp(7))
        other = ("kernel", 6, "%s leaf01 kernel: a new device" % stamp(8))
        fault = ("switchd.service", 3, "%s leaf01 switchd[9]: ERROR no route table" % stamp(9))
        # The message alone is matched: "kernel" and "bond" are the program and the host here
        quiet = ("kernel", 3, "%s bond-kernel-01 kernel: nothing of note" % stamp(10))
        lines, asked = collect(self, [login, trail, port, other, fault, quiet], old_tools=True)
        for name, source, found, left in (("AUTH_SECURITY_LOGS", "AUTH", login, trail),
                                          ("NETWORK_INTERFACE_LOGS", "NETWORK_INTERFACE", port, other),
                                          ("SYSTEM_CRITICAL_LOGS", "SYSTEM_CRITICAL", fault, quiet)):
            with self.subTest(section=name):
                got = section(lines, name)
                self.assertIn("__NFA_LOG_SOURCE_STATUS__:%s:OK" % source, got)
                self.assertIn(found[2], got)
                self.assertNotIn(left[2], got)
        self.assertNotIn(quiet[2], section(lines, "NETWORK_INTERFACE_LOGS"))
        self.assertEqual([call for call in asked if " 200000 " not in call], [])

    def test_the_hardware_log_is_cut_by_the_uptime(self):
        got = section(collect(self, [], old_tools=True)[0], "DMESG_HARDWARE_LOGS")
        self.assertEqual(got[0], "__NFA_LOG_SOURCE_STATUS__:DMESG:OK")
        self.assertEqual([line.split("] ")[1] for line in got[1:]], ["switch-asic: fan of the last hour"])


class StatusTests(unittest.TestCase):
    SECTIONS = {"FRR": "No recent FRR routing issues", "SWITCHD": "No recent switchd issues",
                "NVUE": "No recent NVUE config issues", "MSTPD": "No recent STP issues",
                "CLAGD": "No recent MLAG issues", "JOURNAL_WARNING": "No warning journal logs",
                "SYSTEM_CRITICAL": "No system critical logs",
                "NETWORK_INTERFACE": "No interface state changes"}

    def test_a_quiet_switch_is_a_clean_read(self):
        lines, _asked = collect(self, [("cron.service", 6, "%s leaf01 cron[1]: tick" % stamp(1))])
        for name, nothing in self.SECTIONS.items():
            with self.subTest(source=name):
                self.assertIn("__NFA_LOG_SOURCE_STATUS__:%s:OK" % name, lines)
                self.assertIn(nothing, lines)
        for name in ("FRR_ROUTING_LOGS", "SWITCHD_LOGS", "NVUE_CONFIG_LOGS", "MSTPD_STP_LOGS",
                     "CLAGD_MLAG_LOGS", "JOURNALCTL_WARNING_LOGS", "NETWORK_INTERFACE_LOGS", "SYSTEM_CRITICAL_LOGS"):
            with self.subTest(section=name):
                self.assertFalse([line for line in section(lines, name) if "No entries" in line])

    def test_a_read_that_ran_out_of_time_is_a_failed_source(self):
        # timeout exits 124. Nothing came back, and nothing is no clean read:
        # the interface section used to say OK here.
        lines, _asked = collect(self, [bgp(1)], fail="124")
        for name, nothing in self.SECTIONS.items():
            with self.subTest(source=name):
                self.assertIn("__NFA_LOG_SOURCE_STATUS__:%s:ERROR" % name, lines)
                self.assertNotIn(nothing, lines)


if __name__ == "__main__":
    unittest.main()
