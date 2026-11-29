#!/usr/bin/env python3
"""Analyzer results that disagreed with the switches they describe.

Each case was seen on a live fabric: weighted ECMP groups read as no ECMP,
FEC and autoneg never collected yet shown as clean, flapping BGP sessions
counted healthy, journal lines without an age, an rsyslog notice read as a
fabric failure, and the BGP unnumbered next hop counted as failed DHCP.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import process_log_data
from bgp_analyzer import BGPAnalyzer, BGPHealth, BGPNeighbor, BGPState
from duplicate_analyzer import DuplicateAnalyzer
import test_fabric_check_fec

FABRIC_SCAN = (SCRIPT_DIR / "fabric-scan.sh").read_text(encoding="utf-8")
CHECK_LLDP = (SCRIPT_DIR / "check-lldp.sh").read_text(encoding="utf-8")


def fabric_scan_parser():
    """The device parser fabric-scan.sh pipes into python3."""
    start = FABRIC_SCAN.index('"$hostname" "$ip" <<\'PYEOF\'\n')
    start = FABRIC_SCAN.index("\n", start) + 1
    return FABRIC_SCAN[start:FABRIC_SCAN.index("\nPYEOF", start)]


class WeightedEcmpGroupTests(unittest.TestCase):
    def routes(self, group):
        raw = "\n".join((
            "===NEXTHOPS===",
            "id 95 via 169.254.0.1 dev swp1 scope link proto zebra onlink",
            "id 96 via 169.254.0.1 dev swp2 scope link proto zebra onlink",
            "id 500 group %s proto zebra" % group,
            "===ROUTES===",
            "VRF:default",
            "10.1.0.0/24 nhid 500 proto bgp metric 20",
        )) + "\n"
        with tempfile.TemporaryDirectory() as tmp:
            raw_file, output = Path(tmp) / "raw", Path(tmp) / "out.json"
            raw_file.write_text(raw, encoding="utf-8")
            subprocess.run(
                [sys.executable, "-c", fabric_scan_parser(), str(raw_file),
                 str(output), "leaf1", "192.0.2.1"],
                check=True, capture_output=True, text=True, timeout=30)
            return json.loads(output.read_text())["routes"]["default"]

    def test_weighted_and_plain_groups_resolve_to_the_same_next_hops(self):
        expected = [{"ip": "169.254.0.1", "interface": "swp1"},
                    {"ip": "169.254.0.1", "interface": "swp2"}]
        for group in ("95/96", "95,255/96,255", "95,1/96,3"):
            with self.subTest(group=group):
                route = self.routes(group)[0]
                self.assertEqual(route["nexthop"], "ECMP")
                self.assertEqual(route.get("ecmp_nexthops"), expected)


class EthtoolLookupTests(unittest.TestCase):
    """A non-interactive SSH session on Cumulus has no /usr/sbin in PATH."""

    def resolve(self, installed):
        lines = [line.strip().replace('\\$', '$').replace('\\"', '"')
                 for line in CHECK_LLDP.splitlines() if "nfa_ethtool=" in line
                 and "autoneg=" not in line and "fec=" not in line]
        self.assertEqual(len(lines), 3, lines)
        with tempfile.TemporaryDirectory() as tmp:
            script = "\n".join(lines).replace("/usr/sbin/ethtool", tmp + "/usr-sbin/ethtool") \
                .replace("/sbin/ethtool", tmp + "/sbin/ethtool")
            for name in installed:
                tool = Path(tmp) / name / "ethtool"
                tool.parent.mkdir(parents=True)
                tool.write_text("#!/bin/sh\n")
                tool.chmod(0o755)
            result = subprocess.run(
                ["/bin/sh", "-c", script + '\nprintf "%s" "$nfa_ethtool"'],
                env={"PATH": tmp + "/empty"}, capture_output=True, text=True, timeout=10)
            return result.stdout.replace(tmp, "")

    def test_ethtool_outside_path_is_still_found(self):
        self.assertEqual(self.resolve(["usr-sbin"]), "/usr-sbin/ethtool")
        self.assertEqual(self.resolve(["sbin"]), "/sbin/ethtool")
        self.assertEqual(self.resolve([]), "")

    def test_the_collector_runs_the_tool_it_found(self):
        self.assertIn('autoneg=\\$(\\"\\$nfa_ethtool\\" \\"\\$port_name\\"', CHECK_LLDP)
        self.assertIn('fec=\\$(\\"\\$nfa_ethtool\\" --show-fec', CHECK_LLDP)


class UncomparedCheckCardTests(unittest.TestCase):
    def cards(self, ports):
        analyzer = test_fabric_check_fec.FabricCheckFecTests()._analyze(ports)
        with tempfile.TemporaryDirectory() as tmp:
            output = os.path.join(tmp, "fabric-check-analysis.html")
            analyzer.export_html(output)
            report = Path(output).read_text(encoding="utf-8")
        found = re.findall(
            r"<div class='summary-card ([a-z-]+)[^>]*><div class='metric'>([^<]*)</div>"
            r"<div class='metric-label'>([^<]*)</div>", report)
        return {label: (cls, value) for cls, value, label in found}

    @staticmethod
    def port(**extra):
        return dict({"oper": "UP", "speed": 100000, "mtu": 9216}, **extra)

    def test_a_check_that_compared_nothing_is_not_shown_as_clean(self):
        cards = self.cards({"leaf1": {"swp1": self.port()}, "leaf2": {"swp1": self.port()}})
        self.assertEqual(cards["FEC MISMATCHES"], ("card-info", "N/A"))
        self.assertEqual(cards["AUTONEG MISMATCHES"], ("card-info", "N/A"))
        self.assertEqual(cards["MTU MISMATCHES"], ("card-excellent", "0"))

    def test_compared_checks_keep_their_verdict(self):
        cards = self.cards({
            "leaf1": {"swp1": self.port(fec="RS", autoneg="on")},
            "leaf2": {"swp1": self.port(fec="RS", autoneg="off")}})
        self.assertEqual(cards["FEC MISMATCHES"], ("card-excellent", "0"))
        self.assertEqual(cards["AUTONEG MISMATCHES"], ("card-warning", "1"))


class FlappingSessionHealthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.analyzer = BGPAnalyzer(tmp.name)

    @staticmethod
    def neighbor(**extra):
        return BGPNeighbor(**dict({
            "hostname": "border-02", "neighbor_name": "swp6", "neighbor_ip": "swp6",
            "version": 4, "asn": 65002, "messages_received": 100, "messages_sent": 100,
            "table_version": 0, "in_queue": 0, "out_queue": 0, "uptime": "00:05:09",
            "state": BGPState.ESTABLISHED, "prefixes_received": 5, "prefixes_sent": 5,
            "description": "peer"}, **extra))

    def test_established_session_that_flapped_this_hour_is_not_healthy(self):
        self.assertEqual(self.analyzer.assess_neighbor_health(self.neighbor()), BGPHealth.HEALTHY)
        flapped = self.neighbor(flaps_1h=1)
        self.assertEqual(self.analyzer.assess_neighbor_health(flapped), BGPHealth.WARNING)
        self.assertIn("session_flaps", self.analyzer.established_neighbor_issues(flapped))

    def test_the_flap_warning_threshold_decides(self):
        self.analyzer.thresholds["bgp_flaps_warning"] = 3
        self.analyzer.thresholds["bgp_flaps_critical"] = 6
        self.assertEqual(
            self.analyzer.assess_neighbor_health(self.neighbor(flaps_1h=2)), BGPHealth.HEALTHY)
        self.assertEqual(
            self.analyzer.assess_neighbor_health(self.neighbor(flaps_1h=3)), BGPHealth.WARNING)

    def test_only_the_last_hour_counts_towards_health(self):
        now = 1_800_000_000.0
        self.analyzer.flap_events["border-02"] = [
            {"ts": now - 7200, "vrf": "default", "neighbor": "swp6", "count": 4},
            {"ts": now - 600, "vrf": "default", "neighbor": "swp6", "count": 2},
        ]
        day = self.analyzer.neighbor_flap_stats("border-02", "default", "swp6", now=now)
        hour = self.analyzer.neighbor_flap_stats(
            "border-02", "default", "swp6", now=now, window_seconds=3600)
        self.assertEqual((day[0], hour[0]), (6, 2))


class LogAgeAndSeverityTests(unittest.TestCase):
    def setUp(self):
        self.analyzer = process_log_data.LogAnalyzer()
        self.clock = datetime(2026, 11, 29, 16, 20, 1, tzinfo=timezone(timedelta(hours=4)))

    def test_journal_lines_get_an_age_from_the_device_clock(self):
        line = "Nov 29 16:14:54 border-02 kernel: bond_fw01: link status definitely down"
        self.assertIsNone(self.analyzer.parse_timestamp_to_datetime(line))
        self.assertEqual(
            self.analyzer.parse_timestamp_to_datetime(line, self.clock),
            datetime(2026, 11, 29, 16, 14, 54, tzinfo=timezone(timedelta(hours=4))))

    def test_a_december_line_read_in_january_is_last_year(self):
        clock = datetime(2027, 1, 1, 0, 5, tzinfo=timezone.utc)
        parsed = self.analyzer.parse_timestamp_to_datetime("Dec 31 23:58:00 leaf1 frr: up", clock)
        self.assertEqual(parsed, datetime(2026, 12, 31, 23, 58, tzinfo=timezone.utc))

    def test_a_date_inside_the_message_is_not_the_timestamp(self):
        line = "leaf1 nvued: config saved on Nov 29 16:14:54 by admin"
        self.assertIsNone(self.analyzer.parse_timestamp_to_datetime(line, self.clock))

    def test_iso_offsets_without_a_colon_are_read(self):
        parsed = self.analyzer.parse_timestamp_to_datetime("2026-11-29T16:14:54+0000 leaf1 x")
        self.assertEqual(parsed, datetime(2026, 11, 29, 16, 14, 54, tzinfo=timezone.utc))

    def test_the_clock_marker_is_metadata_not_an_event(self):
        self.assertTrue(self.analyzer._record_device_clock(
            "leaf1", "__NFA_LOG_CLOCK__:2026-11-29T16:20:01+0400"))
        self.assertEqual(self.analyzer.device_clocks["leaf1"], self.clock)
        self.assertFalse(self.analyzer._record_device_clock("leaf1", "kernel: clock skew"))

    def test_the_collector_reports_the_device_clock(self):
        monitor = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
        self.assertIn('printf "__NFA_LOG_CLOCK__:%s\\n" "$(date +%Y-%m-%dT%H:%M:%S%z)"', monitor)

    def test_rsyslog_forwarding_notice_is_an_error_not_a_fabric_failure(self):
        line = ("Nov 29 16:10:01 leaf1 rsyslogd: omfwd: remote server at 192.168.200.1:514 "
                "seems to have closed connection. This often happens when the remote peer "
                "(or an interim system like a load balancer or firewall) shuts down or "
                "aborts a connection.")
        self.assertEqual(self.analyzer.categorize_log_line(line), "error")
        self.assertEqual(
            self.analyzer.categorize_log_line("swp1: link down, peer unreachable"), "critical")


class UnnumberedNextHopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.analyzer = DuplicateAnalyzer(tmp.name)

    def test_bgp_unnumbered_next_hop_is_not_a_failed_dhcp_endpoint(self):
        self.analyzer._parse_neigh("ns-leaf-05", "\n".join(
            "169.254.0.1 dev swp%ds0 lladdr 48:b0:2d:00:00:%02x PERMANENT proto zebra" % (port, port)
            for port in (41, 42, 43, 44)))
        summary = self.analyzer.summary()
        self.assertEqual((summary["apipa_total"], summary["apipa_sightings"]), (0, 0))

    def test_a_learned_link_local_endpoint_is_still_counted(self):
        self.analyzer._parse_neigh("tor-a", "\n".join((
            "169.254.0.1 dev swp1 lladdr 48:b0:2d:00:00:01 PERMANENT proto zebra",
            "169.254.10.7 dev vlan8 lladdr aa:bb:cc:dd:ee:07 REACHABLE",
            "169.254.10.8 dev vlan8 lladdr aa:bb:cc:dd:ee:08 extern_learn NOARP proto zebra")))
        summary = self.analyzer.summary()
        self.assertEqual((summary["apipa_total"], summary["apipa_sightings"]), (2, 2))


if __name__ == "__main__":
    unittest.main()
