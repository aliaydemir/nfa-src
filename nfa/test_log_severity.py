#!/usr/bin/env python3
"""Tests for log severity classification and age reporting.

Two defects made the Logs page misreport real incidents: the syslog priority
was matched anywhere in the message text (so "local-priority: 1" read as
Critical, and a kernel panic carrying "priority = 7" read as Info), and events
were demoted by age, which moved genuine failures out of the Critical count.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import process_log_data


def analyzer(data_dir="monitor-results"):
    return process_log_data.LogAnalyzer(data_dir)


class SyslogPriorityFieldTests(unittest.TestCase):
    def setUp(self):
        self.analyzer = analyzer()

    def test_lines_of_a_healthy_switch(self):
        """Every leaf with bonds was critical after each start, and every switch with NTP had an error a day."""
        head = "Jan  2 03:04:05 leaf01 "
        for line, severity in (
                ("kernel: bond1: (slave swp1): Enslaving as a backup interface with a down link", "info"),
                ("kernel: bond1: (slave swp1): Enslaving as an active interface with an up link", "info"),
                ("kernel: sxd_kernel: [0000:01:00.0] reset-flow: set bridge link DOWN", "info"),
                # A port without a disk says so at a start, and the disk of a running switch that is gone as well. That one has a second line
                ("kernel: ata3: SATA link down (SStatus 0 SControl 300)", "info"),
                ("kernel: ata1: SATA link down (SStatus 1 SControl 300)", "critical"),
                ("kernel: ata1.00: disabled", "critical"),
                ("kernel: ata1: exception Emask 0x10 SAct 0x0 SErr 0x4050000 action 0xe frozen", "critical"),
                ("kernel: ata1.00: exception Emask 0x0 SAct 0x1 SErr 0x0 action 0x0", "error"),
                ("kernel: ata1.00: disable device", "critical"),
                ("ntpd[912]: CLOCK: leapsecond file ('/usr/share/zoneinfo/leap-seconds.list'): expired less than 5 days ago", "info"),
                ("ntpd[912]: CLOCK: leapsecond file ('/usr/share/zoneinfo/leap-seconds.list'): will expire in less than 20 days", "info"),
                ("ntpd[912]: CLOCK: leapsecond file ('/usr/share/zoneinfo/leap-seconds.list'): stat failed: No such file or directory", "error"),
                ("ptp4l[812]: [1184.123] port 12 (swp12): link down", "info"),
                ("ptp4l[812]: [1184.123] port 12: link down", "info"),
                ("sshd[4711]: fatal: Timeout before authentication for 192.0.2.5 port 41234", "info"),
                ("sshd[4711]: error: kex_exchange_identification: Connection closed by remote host", "info"),
                ("sshd[4711]: fatal: Cannot bind any address.", "critical"),
                ("sudo[4711]:     snmp : command not allowed ; TTY=unknown ; PWD=/ ; USER=root ; COMMAND=/usr/cumulus/bin/poectl -j -a", "info"),
                ("sudo[4711]:  cumulus : command not allowed ; TTY=pts/0 ; PWD=/ ; USER=root ; COMMAND=/usr/bin/vtysh", "error"),
                ("smond[900]: [2027-01-02T03:04:05.123456] ERROR: ServicesStatus initial state is BAD: Failed services: frr, nvued", "info"),
                ("smond[900]: [2027-01-02T03:04:05.123456] ERROR: ServicesStatus state changed from OK to BAD: Failed services: frr", "error"),
                ("rsyslogd[700]: create UDP socket bound to device failed: No such device [v8.2302.0]", "info"),
                ("rsyslogd[700]: No UDP socket could successfully be initialized, some functionality may be disabled. [v8.2302.0]", "info"),
                ("kernel: mlxsw_minimal 2-0048: Reg cmd access failed (reg_id=900a(mtmp),type=query)", "info"),
                ("kernel: mlxsw_minimal 2-0048: Reg cmd access failed (reg_id=1002(mgir),type=query)", "error")):
            with self.subTest(line):
                self.assertEqual(self.analyzer.categorize_log_line(head + line, "JOURNALCTL_PRIORITY_LOGS" if severity != "critical" else None), severity)
        # The kernel writes that one as a warning
        for line, severity in (("kernel: ata1.00: disable device", "critical"), ("kernel: ata1.00: failed to enable AA (error_mask=0x1)", "warning")):
            self.assertEqual(self.analyzer.categorize_log_line(head + line, "JOURNALCTL_WARNING_LOGS"), severity)

    def test_message_text_is_not_read_as_a_priority_field(self):
        for line in (
            "frr[1]: local-priority: 1 route installed ok",
            "mstpd: port swp5 priority=0 role designated",
            "qos: switch-priority: 2 mapped to traffic-class 2",
            "nvued: set priority = 1 on interface swp3",
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    self.analyzer.categorize_log_line(line),
                    "info",
                    "a priority mentioned in message text is not a severity",
                )

    def test_a_real_critical_is_not_masked_by_the_word_priority(self):
        line = "qos: traffic-class priority = 7 ... kernel panic imminent"
        self.assertEqual(self.analyzer.categorize_log_line(line), "critical")

    def test_journald_priority_field_is_authoritative(self):
        expected = {
            "0": "critical", "1": "critical", "2": "critical",
            "3": "error", "4": "warning", "5": "info", "6": "info",
            "7": "info",
        }
        for value, severity in expected.items():
            with self.subTest(priority=value):
                line = f"PRIORITY={value} switchd reported something"
                self.assertEqual(
                    self.analyzer.categorize_log_line(line), severity
                )

    def test_syslog_pri_prefix_is_decoded(self):
        # <11> is facility 1, severity 3 (error).
        self.assertEqual(
            self.analyzer.categorize_log_line("<11>frr session dropped"),
            "error",
        )
        # <14> is facility 1, severity 6 (info).
        self.assertEqual(
            self.analyzer.categorize_log_line("<14>frr session established"),
            "info",
        )

    def test_out_of_range_pri_prefix_is_ignored(self):
        self.assertEqual(
            self.analyzer.categorize_log_line("<999>some vendor prefix here"),
            "info",
        )

    def test_a_debug_line_of_nvued_is_no_finding_by_the_words_in_it(self):
        # What `nv config diff` leaves, the nightly Fabric Scan runs it on every switch
        journal, own_file = "Dec 28 03:33:39 leaf-01 nvued[3441]:", "2026-12-28T03:33:39.856752+00:00 leaf-01 nvued:"
        for level, text, severity in (
            ("  DEBUG", "JobsThread nos.funits.cue_switchd_v1.lifecycle lifecycle.py:120 "
                        "{'configured': True, 'state': 'disabled', 'timeout': 600}", "info"),
            ("  DEBUG", "JobsThread audit safe_sh.py:262 <Finished: 'mv a.log b.log'> error=None", "info"),
            (" WARNING", "JobsThread cue_config_v1 apply took long", "warning"),
            ("WARNING", "Thread-7 cue_platform_v1.translated translated.py:3133 Failed to get leakage sensors", "warning"),
            ("  ERROR", "JobsThread cue_platform_v1.native decode-syseeprom failed", "error"),
            ("  ERROR", "Thread-7 cue_platform_v1.translated translated.py:546 Fatal error in environment_get: 'psu'", "error"),
            ("  ERROR", "Thread-7 cue_platform_v1.native native.py:641 Critical firmware initialization failure: 0x5", "critical"),
            ("   INFO", "JobsThread cue_config_v1.apply_config Applying 99: apply_fail", "info"),
            ("   INFO", "JobsThread cue_config_v1.apply_config commit failed", "error"),
        ):
            for head in (journal, own_file):
                with self.subTest(level=level, text=text, head=head):
                    self.assertEqual(self.analyzer.categorize_log_line(f"{head} {level}: {text}", "NVUE_CONFIG_LOGS"), severity)
        # Another program that says "debug" is still read by its words
        self.assertEqual(self.analyzer.categorize_log_line("ptmd[7]: DEBUG: neighbor timeout on swp1"), "warning")

    def test_a_command_run_with_sudo_is_no_finding_by_the_words_in_it(self):
        start = "Dec 29 04:29:30 leaf-01 sudo[128369]:  ops : "
        for command in ("PWD=/home/ops ; USER=root ; COMMAND=/usr/bin/systemctl reset-failed collector.service",
                        "TTY=pts/0 ; PWD=/ ; USER=root ; COMMAND=/usr/bin/grep -i 'link down' /var/log/syslog",
                        "PWD=/ ; USER=root ; COMMAND=/usr/bin/journalctl PRIORITY=2 -n 5",
                        "PWD=/home/ops/failed-update ; USER=root ; COMMAND=/usr/bin/ls",
                        "(command continued) ; echo failed; exit 1"):
            with self.subTest(command=command):
                self.assertEqual(self.analyzer.categorize_log_line(start + command, "AUTH_SECURITY_LOGS"), "info")
        # What sudo refuses is one, whatever was to be run.
        for refused in ("user NOT in sudoers ; TTY=pts/0 ; PWD=/home/ops ; USER=root ; COMMAND=/usr/bin/id",
                        "command not allowed ; TTY=pts/0 ; PWD=/home/ops ; USER=root ; COMMAND=/usr/bin/id",
                        "3 incorrect password attempts ; TTY=pts/0 ; PWD=/ ; USER=root ; COMMAND=/usr/bin/id"):
            with self.subTest(refused=refused):
                self.assertEqual(self.analyzer.categorize_log_line(start + refused, "AUTH_SECURITY_LOGS"), "error")
        self.assertEqual(self.analyzer.categorize_log_line(
            "Dec 29 04:29:30 leaf-01 sudo[7]: pam_unix(sudo:auth): authentication failure; user=ops"), "error")
        # The commands of the collection itself are not even counted.
        self.assertIsNone(self.analyzer.categorize_log_line(
            "Dec 29 04:29:30 leaf-01 sudo[7]:  cumulus : PWD=/home/cumulus ; USER=root ; COMMAND=/usr/sbin/ethtool -m swp1"))

    def test_what_clagd_says_about_an_mlag(self):
        # Its own words. A switch that came back wrote "Conflict cleared" for
        # every bond, each a critical line; the loss of the peer was information.
        for message, severity in (
                ("The peer switch is no longer active", "critical"),
                ("Peer link is down; checking if the peer switch is alive.", "critical"),
                ("Conflict (bond1): matching clag-id (1) not configured on peer", "critical"),
                ("Conflict: Anycast IP mismatch between clag peers", "critical"),
                ("Conflict reset (all-interfaces): peer connectivity lost", "critical"),
                ("Peer communication timeout. No data has been received from the peer for 20 seconds.", "warning"),
                ("bond1 is no longer dual connected.", "warning"),
                ("HealthCheck: backup connection lost; no response from the peer", "warning"),
                ("Conflict cleared (bond1): matching clag-id (1) detected on peer", "info"),
                ("Conflict cleared (bond1): vni-vlan mapping is no longer mismatched between clag peers", "info"),
                ("Conflict cleared: Peerlink vlans no longer mismatched between clag peers", "info"),
                ("Conflict ignored: Peerlink MTU mismatch between clag peers", "info"),
                ("The peer switch is active.", "info"),
                ("bond1 is now dual connected.", "info"),
                ("Peerlink: role is now primary; elected", "info")):
            with self.subTest(message=message):
                self.assertEqual(self.analyzer.categorize_log_line(
                    "Dec 29 04:29:30 leaf-01 clagd[1717]: " + message, "CLAGD_MLAG_LOGS"), severity)

    def test_the_level_that_switchd_writes_itself(self):
        # The place in its source, then CRIT, ERR or WARN; nothing for information
        expected = (
            ("critical", "sync_bond.c:812 CRIT [event] Maximum number of bonds exceeded, max is 100"),
            ("critical", "hal_mlx_qos.c:4410 CRIT [event] TC 3 of interface swp1 steps into PFC Storm DEADLOCK state"),
            ("error", "sync_port.c:2235 ERR swp1: init ports failed"),
            ("warning", "sync_port.c:1036 WARN swp1: set port fec=0x2 failed. err=1"),
            ("warning", "backend/mlx/hal_mlx_port.c:571 WARN Port profile: apply FAILED; 8 members fall back"),
            ("warning", "sync_route.c:5120 WARN [event] IPv4 route table exceeded 90% usage (29000 entries of maximum 32000)"),
            ("info", "sync_port.c:1144 swp1: APSU/PRECODING: Interface is admin down, no flap needed"),
            ("info", "sync_route.c:10232 VLAN Summary : 2 Added, 0 Deleted, 0 Updated in 95 usecs"),
            ("info", "hal_mlx_port.c:8285 Port profile apply: apply trap trigger=swp1 width=8 status=0 db_copy_fail=0 apply_done=8 failed=0"),
            ("critical", "hal_mlx_lag.c:512 ERR SPC6: CRITICAL - no room for the distributor list, this will cause bond operation failures"),
            ("error", "hal_mlx_issu.c:77 ERR Failed to back up the LAG file (non-critical)"),
        )
        for severity, text in expected:
            with self.subTest(text=text):
                self.assertEqual(self.analyzer.categorize_log_line(
                    "Dec 29 05:00:00 leaf01 switchd[1234]: " + text, "SWITCHD_LOGS"), severity)

    def test_a_port_that_switchd_took_down_and_a_restart_of_it(self):
        for severity, text in (
            # since 5.9 without a level, up to then as an error
            ("error", "sync_link.c:540 swp5: [event] link for interface swp5 flapped more than 5 times in the last 10 seconds, setting protodown"),
            ("error", "sync_link.c:540 ERR swp5 link flapped more than 5 times in the last 10 seconds, setting protodown"),
            ("warning", "switchd.c:2210 SIGTERM received. Switchd terminating."),
            ("warning", "switchd.c:2210 [event] SIGTERM signal received. Switchd terminating"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.analyzer.categorize_log_line(
                    "Dec 29 05:00:00 leaf01 switchd[1234]: " + text, "SWITCHD_LOGS"), severity)

    def test_a_part_of_frr_is_not_a_bgp_session(self):
        head = "Dec 29 05:00:00 leaf01 "
        for severity, text in (
            ("info", "watchfrr[812]: [HRKMN-MNDAA] [BGP-LLDP] service_state_handler: hostapd state down (delete op=1)"),
            ("info", "zebra[850]: [PVNN0-ZXNF1] [BGP-LLDP] send_state: hostapd UP not sent to bgpd, another service is still down"),
            ("critical", "bgpd[900]: [M59KS-A3ZXZ] %ADJCHANGE: neighbor swp1(spine01) in vrf default Down Interface down"),
            ("critical", "watchfrr[812]: [YFT0P-5Q5YX] bgpd state -> down : read returned EOF"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.analyzer.categorize_log_line(head + text, "FRR_ROUTING_LOGS"), severity)

    def test_what_the_switch_says_about_its_own_resources(self):
        # sysmonitor files the end of a memory shortage as critical, too
        for text, severity in (("/ filesystem critically full: 96% in use", "error"), ("/ filesystem nearly full: 91% in use", "error"),
                               ("Critically low free memory: 96% in use", "error"), ("High CPU use: 89%", "error"),
                               ("Free memory no longer critically low: 71% in use", "info"), ("Free memory no longer low: 60% in use", "info")):
            with self.subTest(text=text):
                self.assertEqual(self.analyzer.categorize_log_line("Dec 29 07:22:01 leaf01 sysmonitor[77]: " + text, "JOURNALCTL_PRIORITY_LOGS"), severity)

    def test_what_the_hardware_monitor_calls_critical(self):
        for message in ("Fan direction mismatch! (3 B2F fans, 1 F2B fans)", "System shutting down due to thermal event",
                        "PSU1: power consumption exceeded critical threshold: 1180W / 1100W"):
            self.assertEqual(self.analyzer.categorize_log_line(
                "Dec 29 04:29:30 leaf-01 smond[912]: " + message, "JOURNALCTL_PRIORITY_LOGS"), "critical")

    def test_a_usb_port_of_the_switch_is_no_port_of_the_fabric(self):
        for text, severity in (("usb usb2-port2: connect-debounce failed, port 2 disabled", "info"),
                               ("usb 1-1.4-port2: connect-debounce failed", "info"),
                               ("mlxsw_spectrum: port swp2 init failed", "critical")):
            with self.subTest(text=text):
                self.assertEqual(self.analyzer.categorize_log_line(
                    "Dec 29 07:22:01 leaf01 kernel: [    7.453789] " + text, "JOURNALCTL_PRIORITY_LOGS"), severity)

    def test_a_question_for_the_installed_images_is_no_warning(self):
        # Two lines on each switch, for everybody who asks NVUE for them
        for text, severity in (("sda5: Can't mount, would change RO state", "info"), ("[ 412.103377] vda5: Can't mount, would change RO state", "info"),
                               ("EXT4-fs (sda5): Remounting filesystem read-only", "error")):
            with self.subTest(text=text):
                self.assertEqual(self.analyzer.categorize_log_line("Dec 31 09:19:43 leaf01 kernel: " + text, "JOURNALCTL_PRIORITY_LOGS"), severity)

    def test_a_question_that_frr_has_no_answer_for_is_no_warning(self):
        # Two lines for each, on every switch that a program reads through NVUE
        for text, severity in ((" native.py:837 Unable to parse vtysh output:", "info"), (" native.py:838 ", "info"), (" native.py:838", "info"),
                               (" native.py:838 % BGP instance not found", "info"), (" native.py:412 Unable to reload FRR: exit code 1", "warning")):
            with self.subTest(text=text):
                self.assertEqual(self.analyzer.categorize_log_line("Jan 01 02:12:20 leaf01 nvued[3806]: WARNING: Thread-241725 cue_frr_v1.native" + text, "NVUE_CONFIG_LOGS"), severity)

    def test_the_end_of_a_maintenance_is_no_error(self):
        for text, severity in (("[KQD45-Z6EQB] FRRCSM: ....... Got start mode cold (converted to cold start), state up", "info"),
                               ("[KQD45-Z6EQB] FRRCSM: Failed to send load complete, error -1", "error")):
            with self.subTest(text=text):
                self.assertEqual(self.analyzer.categorize_log_line("Dec 31 23:10:31 leaf01 zebra[8639]: " + text, "JOURNALCTL_PRIORITY_LOGS"), severity)

    def test_a_login_while_the_file_of_logins_is_turned_over_is_no_error(self):
        for text, severity in (("pam_lastlog(sshd:session): unable to open /var/log/btmp: No such file or directory", "info"),
                               ("pam_lastlog(sshd:session): unable to open /var/log/btmp: Read-only file system", "error")):
            with self.subTest(text=text):
                self.assertEqual(self.analyzer.categorize_log_line("Jan 01 00:00:01 leaf01 sshd[2988935]: " + text, "JOURNALCTL_PRIORITY_LOGS"), severity)

    def test_the_start_of_the_time_service_is_no_error(self):
        """Six errors for each switch that starts: ntpsec drops two words of the configuration that NVUE writes."""
        for text, severity in (("CONFIG: restrict notrap ignored", "info"), ("CONFIG: restrict nopeer ignored", "info"),
                               ("statistics directory /var/log/ntpsec/ does not exist or is unwriteable, error No such file or directory", "info"),
                               ("CONFIG: line 12 column 9 syntax error, unexpected T_String", "error")):
            with self.subTest(text=text):
                self.assertEqual(self.analyzer.categorize_log_line("Jan 01 09:11:08 leaf01 ntpd[4087361]: " + text, "JOURNALCTL_PRIORITY_LOGS"), severity)

    def test_a_process_that_ends_while_pidof_looks_is_no_error(self):
        line = "Jan 01 11:09:34 leaf01 pidof[2816415]: can't read from 2816419/stat"
        self.assertEqual(self.analyzer.categorize_log_line(line, "JOURNALCTL_PRIORITY_LOGS"), "info")

    def test_a_bond_that_loses_a_link_is_a_warning(self):
        """A server that restarts: critical for three hours, with a message at once. The line of its last link was information."""
        for line in ("kernel: [93.1] bond7: (slave swp7): link status definitely down, disabling slave",
                     "kernel: [93.2] bond7: now running without any active interface!",
                     "kernel: [93.1] bond7: link status definitely down for interface swp7, disabling it"):
            self.assertEqual(self.analyzer.categorize_log_line("2027-01-02T03:04:05.678+00:00 leaf01 " + line), "warning", line)
        self.assertEqual(self.analyzer.categorize_log_line("2027-01-02T03:04:05.678+00:00 leaf01 kernel: interface swp7 is down"), "critical")
        # No server writes those of a peerlink, and one that is back before the next scan has no other witness
        for text in ("peerlink: (slave swp49): link status definitely down, disabling slave", "peerlink: now running without any active interface!"):
            self.assertEqual(self.analyzer.categorize_log_line("2027-01-02T03:04:05.678+00:00 leaf01 kernel: [93.1] " + text), "critical", text)

    def test_the_first_reading_of_a_healthy_sensor_is_no_warning(self):
        # smond files every change as a warning, and after a start each sensor "changes"
        for text, severity in (("Fan1(Fan Tray 1, Fan 1): state changed from UNKNOWN to OK", "info"),
                               ("PSU2: state changed from UNKNOWN to BAD", "warning"),
                               ("PSU2: state changed from BAD to OK", "warning")):
            with self.subTest(text=text):
                self.assertEqual(self.analyzer.categorize_log_line(
                    "Dec 29 05:00:00 leaf01 smond[912]: " + text, "JOURNALCTL_WARNING_LOGS"), severity)

    def test_known_critical_patterns_still_classify(self):
        line = "kernel: Out of memory: Killed process 900 (switchd)"
        self.assertEqual(self.analyzer.categorize_log_line(line), "critical")


class SectionFloorTests(unittest.TestCase):
    def setUp(self):
        self.analyzer = analyzer()

    def test_priority_filtered_sections_are_at_least_error(self):
        line = "nvued: configuration commit applied"
        for section in ("SYSTEM_CRITICAL_LOGS", "JOURNALCTL_PRIORITY_LOGS"):
            with self.subTest(section=section):
                self.assertEqual(
                    self.analyzer.categorize_log_line(line, section), "error"
                )

    def test_warning_section_lines_are_warnings_whatever_they_say(self):
        # Collected with journalctl --priority=4..4; the short output format
        # drops the priority, and words like "error" would raise the line.
        for line in ("frr[900]: [EC 100] error reading from socket, retrying",
                     "systemd[1]: ptp4l.service failed to start, restarting",
                     "switchd[800]: sync queue is filling up"):
            with self.subTest(line=line):
                self.assertEqual(
                    self.analyzer.categorize_log_line(line, "JOURNALCTL_WARNING_LOGS"),
                    "warning",
                )

    def test_warning_section_is_a_known_section_and_its_placeholder_is_skipped(self):
        self.assertIn("JOURNALCTL_WARNING_LOGS", self.analyzer.section_names)
        self.assertTrue(self.analyzer._is_placeholder_line("No warning journal logs"))

    def test_other_sections_keep_the_pattern_verdict(self):
        line = "nvued: configuration commit applied"
        self.assertEqual(
            self.analyzer.categorize_log_line(line, "FRR_LOGS"), "info"
        )

    def test_a_line_keeps_the_highest_verdict_of_its_sections(self):
        # The section of the daemon comes first and goes by the words of the line. The same line
        # among the errors of the switch was passed over there, and shown as information.
        lines = {"error": "Dec 29 07:00:01 leaf01 clagd[1717]: The system ID of the peer does not match our system ID",
                 "warning": "Dec 29 07:00:02 leaf01 clagd[1717]: host-01: peer LACP partner MAC mismatch",
                 "critical": "Dec 29 07:00:03 leaf01 clagd[1717]: The peer switch is no longer active",
                 "info": "Dec 29 07:00:04 leaf01 clagd[1717]: Role is now primary; elected"}
        # The section of the ports goes by the words, too: a warning of the switch stays one
        port = "Dec 29 07:00:05 leaf01 lldpd[1717]: unable to send packet on real device for swp3: No buffer space available"
        with tempfile.TemporaryDirectory() as folder:
            log_file = os.path.join(folder, "leaf01_logs.txt")
            Path(log_file).write_text("\n".join([
                "CLAGD_MLAG_LOGS:", *lines.values(), lines["error"], "JOURNALCTL_PRIORITY_LOGS:", lines["error"], lines["error"],
                "JOURNALCTL_WARNING_LOGS:", lines["warning"], lines["critical"], port, "NETWORK_INTERFACE_LOGS:", port, ""]), encoding="utf-8")
            instance = analyzer(folder)
            self.assertTrue(instance.process_device_logs("leaf01", log_file))
        found = {severity: [row["message"] for row in rows] for severity, rows in instance.log_analysis["leaf01"].items() if rows}
        self.assertEqual({severity: sorted(rows) for severity, rows in found.items()},
                         {"error": [lines["error"]] * 2, "warning": [lines["warning"], port], "critical": [lines["critical"]], "info": [lines["info"]]})
        self.assertEqual({severity: count for severity, count in instance.log_counts["leaf01"].items() if count},
                         {"error": 2, "warning": 2, "critical": 1, "info": 1})

    def test_floor_never_lowers_a_higher_severity(self):
        line = "kernel: Out of memory: Killed process 900 (switchd)"
        self.assertEqual(
            self.analyzer.categorize_log_line(line, "SYSTEM_CRITICAL_LOGS"),
            "critical",
        )


class AgeBucketTests(unittest.TestCase):
    def setUp(self):
        self.analyzer = analyzer()

    def _ago(self, minutes):
        return datetime.now(timezone.utc) - timedelta(minutes=minutes)

    def test_buckets_follow_the_documented_boundaries(self):
        self.assertEqual(self.analyzer.age_bucket(self._ago(5)), "recent")
        self.assertEqual(self.analyzer.age_bucket(self._ago(60)), "aging")
        self.assertEqual(self.analyzer.age_bucket(self._ago(300)), "historical")

    def test_missing_or_naive_timestamps_are_unknown_not_assumed(self):
        self.assertEqual(self.analyzer.age_bucket(None), "unknown")
        self.assertEqual(
            self.analyzer.age_bucket(datetime(2026, 1, 1, 12, 0, 0)), "unknown"
        )

    def test_future_timestamps_do_not_produce_a_stale_bucket(self):
        future = datetime.now(timezone.utc) + timedelta(hours=3)
        self.assertEqual(self.analyzer.age_bucket(future), "recent")

    def test_severity_helper_no_longer_exists(self):
        self.assertFalse(
            hasattr(self.analyzer, "adjust_severity_by_age"),
            "age must not be folded back into severity",
        )


class ARackThatGoesDarkTests(unittest.TestCase):
    def counts(self, *lines):
        """*lines*: (minute, bond, port)."""
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "leaf01_logs.txt"
            log.write_text("DMESG_HARDWARE_LOGS:\n" + "".join(
                f"2027-01-02T{3 + minute // 60:02}:{minute % 60:02}:07.{port:03}+00:00 leaf01 kernel: [ 93.1] bond{bond}: (slave swp{port}): link status definitely down, disabling slave\n"
                for minute, bond, port in lines))
            report = analyzer(folder)
            self.assertTrue(report.process_device_logs("leaf01", str(log)))
            return report.log_counts["leaf01"]["critical"], report.log_counts["leaf01"]["warning"]

    def test_it_is_critical_and_a_server_that_restarts_is_not(self):
        """Servers that the plan does not have are on no other page."""
        self.assertEqual(self.counts(*((number // 4, number, number) for number in range(1, 13))), (12, 0))
        # Three servers with one cable each to this switch, and with two
        self.assertEqual(self.counts(*((number // 2, number, number) for number in range(1, 4))), (3, 0))
        self.assertEqual(self.counts(*((0, 1 + number // 2, number) for number in range(6))), (6, 0))
        # Servers that are updated one after the other
        self.assertEqual(self.counts(*((6 * number, number, number) for number in range(1, 8))), (0, 7))
        # Two servers with four cables each, and nine servers over a night
        self.assertEqual(self.counts(*((0, 1 + number // 4, number) for number in range(8))), (0, 8))
        self.assertEqual(self.counts(*((31 * number, number, number) for number in range(1, 10))), (0, 9))
        # One restarted an hour before: that stays what it is
        self.assertEqual(self.counts((0, 20, 20), *((70, number, number) for number in range(1, 10))), (9, 1))


class AgeDoesNotChangeCountsTests(unittest.TestCase):
    """End-to-end: an old critical event stays in the Critical count."""

    def test_hours_old_kernel_panic_is_still_counted_critical(self):
        old = datetime.now(timezone.utc) - timedelta(hours=6)
        stamp = old.strftime("%Y-%m-%dT%H:%M:%S+00:00")
        content = (
            "SYSTEM_CRITICAL_LOGS:\n"
            f"{stamp} leaf01 kernel: Out of memory: Killed process 900 (switchd)\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            log_file = os.path.join(tmp, "leaf01_logs.txt")
            with open(log_file, "w", encoding="utf-8") as handle:
                handle.write(content)

            instance = analyzer(tmp)
            self.assertTrue(instance.process_device_logs("leaf01", log_file))

            counts = instance.log_counts["leaf01"]
            self.assertEqual(counts["critical"], 1, f"counts were {dict(counts)}")
            self.assertEqual(counts["info"], 0)

            entry = instance.log_analysis["leaf01"]["critical"][0]
            self.assertEqual(entry["severity"], "critical")
            self.assertEqual(entry["age"], "historical")
            self.assertNotIn("original_severity", entry)


class ClockOfTheSwitchTests(unittest.TestCase):
    """A switch without NTP says what time it has; its lines are as old as they are there."""

    def test_a_clock_that_is_hours_off_does_not_change_the_age(self):
        for off in (-5, 0, 7):
            clock = datetime.now(timezone.utc) + timedelta(hours=off)
            lines = [(clock - timedelta(minutes=age)).strftime("%b %d %H:%M:%S") + f" leaf01 switchd[1]: ERROR number {age}"
                     for age in (5, 60, 600)]
            with self.subTest(off=off), tempfile.TemporaryDirectory() as tmp:
                log_file = os.path.join(tmp, "leaf01_logs.txt")
                with open(log_file, "w", encoding="utf-8") as handle:
                    handle.write("\n".join([f"__NFA_LOG_CLOCK__:{clock:%Y-%m-%dT%H:%M:%S%z}", "SYSTEM_CRITICAL_LOGS:", *lines, ""]))
                instance = analyzer(tmp)
                self.assertTrue(instance.process_device_logs("leaf01", log_file))
                found = [entry["age"] for entries in instance.log_analysis["leaf01"].values() for entry in entries]
                self.assertEqual(found, ["recent", "aging", "historical"])


    def test_the_timeline_shows_when_it_happened_and_once(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        happened = now - timedelta(minutes=9)
        with tempfile.TemporaryDirectory() as tmp:
            # Seconds until the sample is here: a switch that answers slowly is
            # not one whose clock is behind, and its line stands there once
            for scan, late in enumerate((1, 110, 240, 130)):
                instance = analyzer(tmp)
                for host, off in (("leaf01", -7 * 3600), ("leaf02", 0), ("leaf03", 93)):
                    clock = now + timedelta(minutes=10 * scan, seconds=off)
                    log_file = os.path.join(tmp, host + "_logs.txt")
                    with open(log_file, "w", encoding="utf-8") as handle:
                        handle.write(f"__NFA_LOG_CLOCK__:{clock:%Y-%m-%dT%H:%M:%S%z}\nSYSTEM_CRITICAL_LOGS:\n"
                                     f"{happened + timedelta(seconds=off):%b %d %H:%M:%S} {host} switchd[1]: ERROR in the port\n")
                    arrived = now.timestamp() + 600 * scan + late
                    os.utime(log_file, (arrived, arrived))
                    self.assertTrue(instance.process_device_logs(host, log_file))
                instance.save_summary_data()
            with open(os.path.join(tmp, "events", "log.json"), encoding="utf-8") as handle:
                events = json.load(handle)["events"]
            self.assertEqual(sorted(event["device"].casefold() for event in events), ["leaf01", "leaf02", "leaf03"], events)
            off = {event["device"].casefold(): event["ts"] - happened.timestamp() for event in events}
            self.assertEqual((off["leaf02"], off["leaf03"]), (0, 93))       # small offsets move nothing
            self.assertLessEqual(abs(off["leaf01"]), 2)
            with open(os.path.join(tmp, "log_summary.json"), encoding="utf-8") as handle:
                self.assertEqual(list(json.load(handle)["clock_off"]), ["leaf01"])


    def test_a_clock_near_a_limit_does_not_go_on_repeating_a_line(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        happened = now - timedelta(minutes=9)
        for off in (-598, 121):     # behind and ahead by about as much as is let pass
            with self.subTest(off=off), tempfile.TemporaryDirectory() as tmp:
                for scan, late in enumerate((4, 0, 3, 1, 5)):
                    instance = analyzer(tmp)
                    clock = now + timedelta(minutes=10 * scan, seconds=off)
                    log_file = os.path.join(tmp, "leaf01_logs.txt")
                    with open(log_file, "w", encoding="utf-8") as handle:
                        handle.write(f"__NFA_LOG_CLOCK__:{clock:%Y-%m-%dT%H:%M:%S%z}\nSYSTEM_CRITICAL_LOGS:\n"
                                     f"{happened + timedelta(seconds=off):%b %d %H:%M:%S} leaf01 switchd[1]: ERROR in the port\n")
                    arrived = now.timestamp() + 600 * scan + late
                    os.utime(log_file, (arrived, arrived))
                    self.assertTrue(instance.process_device_logs("leaf01", log_file))
                    instance.save_summary_data()
                # Once more when the limit is passed the first time, not at every turn
                with open(os.path.join(tmp, "events", "log.json"), encoding="utf-8") as handle:
                    self.assertLessEqual(len(json.load(handle)["events"]), 2)


class CsvExportContractTests(unittest.TestCase):
    """The CSV export must exclude rows the table-filter funnels hid.

    table-filter.js hides rows via the tf-hidden class, never via
    style.display, so the downloadCSV row predicate must check that class
    (alongside the log-details exclusion) or the export silently includes
    devices — and their full message dumps — the operator filtered out.
    """

    def test_the_download_predicate_excludes_tf_hidden_rows(self):
        source = (SCRIPT_DIR / "process_log_data.py").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "if (row.style.display !== 'none' &&\n"
            "                        !row.classList.contains('tf-hidden') &&\n"
            "                        !row.classList.contains('log-details')) {",
            source,
        )


if __name__ == "__main__":
    unittest.main()
