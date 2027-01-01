#!/usr/bin/env python3
"""Analysis pages: results that did not match the fabric.

BGP summary lines that were misread, a small routing table that could lose
everything without an alarm, counters that included a header line, exports
that ignored the column filter, an auth log query that matched no login
failure, and empty states that read as "healthy".
"""

import json
import os
import re
import socket
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from bgp_analyzer import BGPAnalyzer, BGPHealth, BGPState  # noqa: E402
import process_routes_data as routes  # noqa: E402

MONITOR = (ROOT / "nfa/monitor.sh").read_text(encoding="utf-8")

SUMMARY = """
IPv4 Unicast Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
swp1            4      65002     100     100        0    0    0 01:02:03            5        5 leaf01
swp2            4      65003       0       0        0    0    0 10:00:00 Idle (Admin)        0 fw-maintenance
swp3            4      65004      40      40        0    0    0 00:20:00 Idle (PfxCt)        0 tenant-rtr
*10.1.1.9       4      65005     100     100        0    0    0 01:02:03            7        7 dyn-peer
"""


class BgpSummaryParsingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.analyzer = BGPAnalyzer(self.tmp.name)
        self.neighbors = {n.neighbor_name: n for n in self.analyzer.parse_bgp_output(SUMMARY)}

    def test_admin_shutdown_is_read_as_such(self):
        shut = self.neighbors["swp2"]
        self.assertEqual(shut.state, BGPState.IDLE)
        self.assertTrue(shut.admin_down)
        self.assertEqual(shut.description, "fw-maintenance")
        self.assertEqual(shut.prefixes_sent, 0)

    def test_a_session_shut_on_purpose_is_not_a_critical_outage(self):
        # Down for ten hours, far past the five minute limit.
        self.assertEqual(self.analyzer.assess_neighbor_health(self.neighbors["swp2"]),
                         BGPHealth.WARNING)

    def test_other_idle_reasons_keep_the_description_intact(self):
        limited = self.neighbors["swp3"]
        self.assertFalse(limited.admin_down)
        self.assertEqual(limited.description, "tenant-rtr")
        self.assertEqual(self.analyzer.assess_neighbor_health(limited), BGPHealth.CRITICAL)

    def test_dynamic_neighbor_is_named_as_the_json_summary_names_it(self):
        self.assertIn("10.1.1.9", self.neighbors)
        self.assertNotIn("*10.1.1.9", self.neighbors)
        # Its host reboots, and it is out of the list: the messages must know that nobody configured it
        self.assertEqual([name for name, neighbor in self.neighbors.items() if neighbor.dynamic], ["10.1.1.9"])
        self.assertEqual(self.neighbors["10.1.1.9"].prefixes_received, 7)

    def test_a_neighbor_that_somebody_takes_out_is_remembered(self):
        """For as long as the log names it: bgpd writes "Neighbor deleted" of a provider, and of each host of a "listen range" that reboots."""
        less = "\n".join(line for line in SUMMARY.splitlines() if not line.startswith(("swp3", "*10.1.1.9")))
        begun, before = 1_798_000_000, []
        for minutes, text in ((0, SUMMARY), (10, less), (20, less), (249, less), (251, less), (260, SUMMARY)):
            with mock.patch("time.time", return_value=begun + 60 * minutes):
                self.analyzer.update_bgp_stats("leaf-01", text)
            before.append(self.analyzer.current_bgp_stats["leaf-01"]["configured_before"])
        self.assertEqual(before, [{}, *[{"swp3": begun + 600}] * 3, {}, {}])


class SmallRouteTableTests(unittest.TestCase):
    def snapshot(self, tmp, bgp_routes, epoch):
        tables = Path(tmp) / "monitor-results" / "fabric-tables"
        tables.mkdir(parents=True, exist_ok=True)
        connected = [{"prefix": "10.99.%d.0/29" % i, "nexthop": "", "interface": "vlan%d" % i,
                      "protocol": "kernel", "metric": ""} for i in range(4)]
        learned = [{"prefix": "10.%d.0.0/24" % i, "nexthop": "10.0.0.1", "interface": "swp1",
                    "protocol": "bgp", "metric": "20"} for i in range(bgp_routes)]
        (tables / "Border1.json").write_text(json.dumps({
            "arp": [], "routes": {"default": connected + learned},
            "_collection": {"status": "current", "error": None,
                            "last_success": datetime.fromtimestamp(
                                epoch, tz=timezone.utc).isoformat()},
        }))
        stamp = datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (tables / "summary.json").write_text(json.dumps({"timestamp": stamp}))

    def run_analyzer(self, tmp, now):
        analyzer = routes.RoutesAnalyzer(os.path.join(tmp, "monitor-results"), now=now)
        analyzer.managed_devices = ["Border1"]
        analyzer.analyze()
        analyzer.export_html(os.path.join(tmp, "monitor-results", "routes-analysis.html"))
        analyzer.save_state()
        return analyzer

    def test_a_table_under_the_floor_alarms_when_all_bgp_routes_go(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.snapshot(tmp, 34, 2_000_000_000)          # 38 routes: under the floor of 50
            self.assertEqual(self.run_analyzer(tmp, 2_000_000_000)
                             .summary_counts()["route_drops_24h"], 0)
            self.snapshot(tmp, 0, 2_000_000_600)           # only the connected routes remain
            second = self.run_analyzer(tmp, 2_000_000_600)
            self.assertEqual(second.summary_counts()["route_drops_24h"], 1)
            (row,) = [row for row in second.rows if row["vrf"] == "default"]
            self.assertEqual(row["severity"], "critical")
            self.assertIn("all BGP routes lost (34 → 0", row["note"])

    def test_anomaly_card_shows_the_tables_of_its_events(self):
        # The card counts 24 hours of events; one sample after a drop no row
        # is critical any more and the filter used to blank the table.
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            self.snapshot(tmp, 34, 2_000_000_000)
            self.run_analyzer(tmp, 2_000_000_000)
            page = (Path(tmp) / "monitor-results" / "routes-analysis.html").read_text()
        self.assertIn("hit[key] || r.getAttribute('data-severity')==='critical'", page)
        scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
        self.assertTrue(scripts)
        for script in scripts:
            check = subprocess.run(["node", "--check", "-"], input=script,
                                   capture_output=True, text=True, check=False)
            self.assertEqual(check.returncode, 0, check.stderr[:400])

    def test_a_small_table_that_loses_some_routes_stays_quiet(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.snapshot(tmp, 34, 2_000_000_000)
            self.run_analyzer(tmp, 2_000_000_000)
            self.snapshot(tmp, 20, 2_000_000_600)
            second = self.run_analyzer(tmp, 2_000_000_600)
            self.assertEqual(second.summary_counts()["route_drops_24h"], 0)


class CollectorTests(unittest.TestCase):
    def test_evpn_route_counts_skip_the_output_legend(self):
        # "EVPN type-2 prefix: [2]:[EthTag]:..." has the marker of a route line.
        block = MONITOR[MONITOR.index('echo "=== EVPN TYPE COUNTS ==="'):]
        block = block[:block.index("__NFA_EVPN_ROUTE_COUNT__:5")]
        self.assertIn("/^EVPN type-/ { next }", block)
        self.assertLess(block.index("/^EVPN type-/ { next }"), block.index('index($0, "[2]:")'))

    def auth_query(self):
        start = MONITOR.index('echo "AUTH_SECURITY_LOGS:"')
        return MONITOR[start:MONITOR.index("_nfa_log_status AUTH ERROR", start)]

    def test_auth_log_query_can_match_a_failed_login(self):
        query = self.auth_query()
        pattern = re.search(r'_nfa_auth_pattern="([^"]+)"', query).group(1)
        self.assertIn('--grep="$_nfa_auth_pattern"', query)
        # journalctl matches case-insensitively only when the pattern has no
        # upper-case letter.
        self.assertEqual(pattern, pattern.lower())
        for line in ("Failed password for invalid user admin from 192.0.2.9 port 4022 ssh2",
                     "Invalid user oracle from 192.0.2.9 port 4022",
                     "pam_unix(sshd:auth): authentication failure; logname= uid=0",
                     "cumulus : 3 incorrect password attempts ; TTY=pts/0"):
            with self.subTest(line=line):
                self.assertRegex(line.lower(), pattern)

    def test_auth_log_query_reads_login_programs_only(self):
        query = self.auth_query()
        self.assertIn("-t sshd -t sudo -t su -t login", query)
        # An empty match is not a collection error.
        self.assertIn('if [ -z "$_source_output" ] || [ "$_source_output" = "-- No entries --" ]; then _source_status=0; fi', query)
        # Older systemd prints a "-- Logs begin at ..." header on stdout.
        self.assertIn("--no-pager --quiet --reverse --lines=300", query)
        self.assertRegex(query, r'res=success\)" \| head -n 50 \| tac')


    def test_warnings_are_collected_apart_from_errors(self):
        # The Warning column of the Logs page was always 0: only priority
        # 0..3 was read.
        start = MONITOR.index('echo "JOURNALCTL_WARNING_LOGS:"')
        block = MONITOR[start:MONITOR.index("_nfa_log_status JOURNAL_WARNING ERROR", start)]
        self.assertIn("--priority=4..4 --no-pager --quiet", block)
        # An empty window is not a collection error.
        self.assertIn("_nfa_log_none_is_ok", block)
        self.assertIn('echo "No warning journal logs"', block)


class VirtualPlatformTests(unittest.TestCase):
    """A virtual switch answers every congestion counter with zero."""

    def test_virtual_hosts_are_read_from_the_hardware_samples(self):
        import process_pfc_ecn_data as pfc
        with tempfile.TemporaryDirectory() as tmp:
            hardware = Path(tmp) / "monitor-results" / "hardware-data"
            hardware.mkdir(parents=True)
            (hardware / "vx-1_hardware.txt").write_text("PLATFORM_VIRT: kvm\n")
            (hardware / "sn-1_hardware.txt").write_text("PLATFORM_VIRT: none\n")
            previous = os.getcwd()
            os.chdir(tmp)
            try:
                self.assertEqual(pfc.virtual_hosts(["vx-1", "sn-1", "missing"]), ["vx-1"])
            finally:
                os.chdir(previous)

    def test_the_page_says_that_zero_is_not_a_measurement_there(self):
        source = (ROOT / "nfa/process_pfc_ecn_data.py").read_text(encoding="utf-8")
        self.assertIn("virtual_devices=virtual_hosts(hosts_with_ports),", source)
        self.assertIn('so "no congestion" there is not a', source)
        self.assertIn("{virtual_banner}", source)


class HardwareMemoryTests(unittest.TestCase):
    """free -h rounds to whole GiB from 10 GiB up."""

    SAMPLE = (
        "MEMORY_INFO:\n__NFA_HARDWARE_SOURCE_STATUS__:MEMORY:OK\n"
        "               total        used        free      shared  buff/cache   available\n"
        "Mem:            15Gi       3.9Gi       9.9Gi       286Mi       2.1Gi        11Gi\n"
        "%sCPU_INFO:\n0.10 0.20 0.30 1/100 999\n"
    )

    def usage(self, exact_line):
        import generate_hardware_html as hardware
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "monitor-results" / "hardware-data"
            data.mkdir(parents=True)
            (data / "sw1_hardware.txt").write_text(self.SAMPLE % exact_line)
            previous = os.getcwd()
            os.chdir(tmp)
            try:
                return hardware.parse_resources_from_hardware_file("sw1")["memory_usage"]
            finally:
                os.chdir(previous)

    def test_exact_figures_are_used_when_the_collector_sends_them(self):
        # 16303108 kB total, 11923456 kB available: 26.9 % in use; the
        # rounded row says 1 - 11/15 = 26.7 %, and worse on other sizes.
        self.assertAlmostEqual(self.usage("MEM_KB: 16303108 11923456\n"), 26.86, places=1)

    def test_older_samples_fall_back_to_the_rounded_row(self):
        self.assertAlmostEqual(self.usage(""), (1 - 11 / 15) * 100, places=1)

    def test_collector_reads_proc_meminfo(self):
        self.assertIn("printf \\\"MEM_KB: %d %d\\n\\\", t, a}\" /proc/meminfo", MONITOR)


class DiscoveryProbeTests(unittest.TestCase):
    def test_ssh_port_probe_finishes_the_identification_exchange(self):
        """A bare connect/close is logged by sshd as an error on every switch,
        and so was a probe that left before a busy one had sent its banner."""
        source = (ROOT / "html/provision-api.sh").read_text(encoding="utf-8")
        for name in ("tcp_one", "tcp22_one"):
            for delay in (0, 1.2):
                with self.subTest(probe=name, delay=delay), socket.create_server(("127.0.0.1", 0)) as server:
                    heard = []

                    def sshd():
                        conn, _ = server.accept()
                        with conn:
                            time.sleep(delay)
                            conn.sendall(b"SSH-2.0-OpenSSH_9.2\r\n")
                            conn.settimeout(5)
                            heard.append(conn.recv(256))
                    thread = threading.Thread(target=sshd)
                    thread.start()
                    start = source.index("    def %s(ip):\n" % name)
                    scope = {"socket": mock.Mock(create_connection=lambda _where, timeout: socket.create_connection(
                        server.getsockname(), timeout=timeout))}
                    exec(textwrap.dedent(re.match(r"    def .*\n(?:(?: {8}.*)?\n)+", source[start:])[0]), scope)
                    self.assertEqual(scope[name]("192.0.2.1"), ("192.0.2.1", True))
                    thread.join(10)
                    self.assertEqual(heard, [b"SSH-2.0-NFA_probe\r\n"])


class PageExportAndEmptyStateTests(unittest.TestCase):
    def test_bgp_csv_leaves_out_rows_hidden_by_a_column_filter(self):
        source = (ROOT / "nfa/bgp_analyzer.py").read_text(encoding="utf-8")
        self.assertIn("row.style.display !== 'none' && !row.classList.contains('tf-hidden')", source)
        self.assertIn("tbody.querySelector('tr.tf-hidden') !== null", source)

    def test_evpn_mh_csv_leaves_out_rows_hidden_by_a_column_filter(self):
        source = (ROOT / "nfa/process_evpn_mh_data.py").read_text(encoding="utf-8")
        self.assertIn("row.classList.contains('tf-hidden')||!visibleByLifecycle(row)", source)

    def test_predictive_load_failure_is_not_shown_as_no_risk(self):
        page = (ROOT / "html/predictive.html").read_text(encoding="utf-8")
        self.assertIn("trEmpty.className = loadFailed || nothingRead ? 'empty-row' : 'empty-row ok';", page)
        self.assertIn("Predictive results could not be loaded", page)

    def test_hardware_detail_rounds_the_memory_percentage(self):
        # 24.32432432432433% was printed as computed.
        source = (ROOT / "nfa/generate_hardware_html.py").read_text(encoding="utf-8")
        self.assertIn("Math.round(d.memory * 10) / 10", source)

    def test_transceiver_empty_state_says_how_the_inventory_is_collected(self):
        page = (ROOT / "html/transceiver.html").read_text(encoding="utf-8")
        self.assertNotIn("will be available after the next monitor run", page)
        self.assertIn("starts the scan with Run Analysis", page)


if __name__ == "__main__":
    unittest.main()
