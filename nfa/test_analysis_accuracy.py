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
import unittest.mock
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



class FlapEventFoldingTests(unittest.TestCase):
    """A host that flaps a lot must not lose the older part of its 24h count."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.analyzer = BGPAnalyzer(tmp.name)
        self.now = 1_800_000_000.0
        # Two sessions, a drop every four minutes for 20 hours: 300 events.
        self.events = [
            {"ts": self.now - 72000 + index * 240, "vrf": "default",
             "neighbor": "swp%d" % (1 + index % 2), "count": 1}
            for index in range(300)]

    def test_counts_inside_the_window_survive_the_cap(self):
        bounded = self.analyzer._bounded_flap_events(list(self.events))
        self.assertLessEqual(len(bounded), self.analyzer.FLAP_EVENTS_MAX_PER_HOST)
        self.assertEqual(sum(event["count"] for event in bounded), 300)
        self.assertEqual(bounded, sorted(bounded, key=lambda event: event["ts"]))
        self.analyzer.flap_events["border-02"] = bounded
        for neighbor in ("swp1", "swp2"):
            self.assertEqual(self.analyzer.neighbor_flap_stats(
                "border-02", "default", neighbor, now=self.now)[0], 150)

    def test_folding_again_changes_nothing(self):
        once = self.analyzer._bounded_flap_events(list(self.events))
        twice = self.analyzer._bounded_flap_events([dict(event) for event in once])
        self.assertEqual(once, twice)

    def test_a_short_list_is_left_as_recorded(self):
        self.assertEqual(self.analyzer._bounded_flap_events(self.events[:50]), self.events[:50])

    def test_drops_in_same_wall_hour_expire_at_different_rolling_cutoffs(self):
        events = [
            {"ts": self.now + 600, "vrf": "default", "neighbor": "swp1", "count": 2},
            {"ts": self.now + 2400, "vrf": "default", "neighbor": "swp1", "count": 1},
        ] + [{"ts": self.now + 3000, "vrf": "default", "neighbor": f"p{i}", "count": 1}
             for i in range(199)]
        self.analyzer.flap_events["leaf"] = self.analyzer._bounded_flap_events(
            events, self.now + 3000)
        for minute, count in ((50, 3), (80, 1), (110, 0)):
            self.assertEqual(self.analyzer.neighbor_flap_stats(
                "leaf", "default", "swp1", now=self.now + minute * 60, window_seconds=3600
            )[0], count)


def interface_log_block():
    """The interface section of the remote log collection in monitor.sh."""
    monitor = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
    start = monitor.index('        echo "NETWORK_INTERFACE_LOGS:"')
    end = monitor.index('        echo "===LOG_DATA_END==="', start)
    block = monitor[start:end].rstrip()
    assert block.endswith("fi"), block[-40:]
    return block[:block.rindex("fi")]          # the scope guard around all sections


class InterfaceLogCollectionTests(unittest.TestCase):
    KERNEL = "Nov 29 16:31:45 border-02 kernel: bond_fw01: (slave swp10): link status definitely down"
    NOISE = ("Nov 29 18:50:07 border-02 sudo[812]:     nvue : PWD=/var/lib/nvue ; USER=root ; "
             "COMMAND=/sbin/ethtool --json -S swp1")

    def collect(self, kernel, daemons, status=0):
        # The helpers of the log section that read the journal newest first;
        # in monitor.sh they stand inside a single-quoted remote script.
        monitor = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
        start = monitor.index('        _nfa_log_noise=')
        helpers = monitor[start:monitor.index('        # FRR Routing Logs', start)]
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        script = "\n".join((
            '_nfa_run_bounded() { "$@"; }', 'sudo() { "$@"; }',
            '_nfa_log_status() { echo "STATUS:$1:$2"; }',
            '_nfa_snapshot_dir=%s' % scratch.name, helpers.replace("'\\''", "'"),
            'journalctl() { case " $* " in *" -k "*) printf "%s\\n" "$KERNEL"; return "$KERNEL_RC";; '
            '*) printf "%s\\n" "$DAEMONS"; return "$DAEMON_RC";; esac; }',
            interface_log_block()))
        empty = "-- No entries --"
        env = dict(os.environ, KERNEL=kernel or empty, DAEMONS=daemons or empty,
                   KERNEL_RC=str(status if kernel else 1), DAEMON_RC=str(status if daemons else 1))
        return subprocess.run(["bash", "-c", script], env=env, capture_output=True,
                              text=True, timeout=10).stdout.splitlines()

    def test_kernel_link_events_are_not_pushed_out_by_collection_noise(self):
        lines = self.collect(self.KERNEL, "\n".join([self.NOISE] * 40))
        self.assertIn("STATUS:NETWORK_INTERFACE:OK", lines)
        self.assertIn(self.KERNEL, lines)
        self.assertFalse([line for line in lines if "COMMAND=" in line])

    def test_no_matching_entries_is_a_clean_result_not_an_error(self):
        lines = self.collect("", "")
        self.assertEqual(lines, ["NETWORK_INTERFACE_LOGS:", "STATUS:NETWORK_INTERFACE:OK",
                                 "No interface state changes"])

    def test_a_failing_journal_read_is_still_an_error(self):
        lines = self.collect("journal unreadable", "", status=1)
        self.assertIn("STATUS:NETWORK_INTERFACE:ERROR", lines)

    def test_sudo_audit_lines_of_the_collection_are_not_events(self):
        analyzer = process_log_data.LogAnalyzer()
        self.assertIsNone(analyzer.categorize_log_line(self.NOISE))
        self.assertIsNone(analyzer.categorize_log_line(
            "Nov 29 18:50:07 leaf1 sudo:  cumulus : PWD=/home/cumulus ; USER=root ; "
            "COMMAND=/sbin/ethtool -m swp1"))


class PredictiveScopeTests(unittest.TestCase):
    def analyze(self, counts, inventory, live=None, devices_changed=()):
        import predictive_analyzer
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "monitor-results"
        root.mkdir()
        now = datetime.now()
        (root / "log_summary.json").write_text(json.dumps({
            "generated_at": datetime.now(timezone.utc).isoformat(), "device_counts": counts}))
        for path, names in ((root / ".pipeline-inputs/assets.ini", inventory), (root.parent / "assets.ini", live)):
            if names is None:
                continue
            path.parent.mkdir(exist_ok=True)
            path.write_text(
                "Created on %s\n\n%s\n%s\n" % (
                    now.strftime("%Y-%m-%d %H-%M-%S"),
                    " ".join(("DEVICE-NAME", "IP", "ETH0-MAC", "SERIAL", "MODEL", "RELEASE",
                              "UPTIME", "STATUS", "LAST-SEEN")),
                    "\n".join("%s 192.0.2.%d aa:bb:cc:dd:ee:%02x SN%d VX 5.18.0 up-1-day OK %s"
                              % (name, index, index, index, now.strftime("%Y-%m-%d_%H-%M-%S"))
                              for index, name in enumerate(names, 1))))
        if devices_changed:
            devices = root.parent / "devices.yaml"
            devices.write_text("devices:\n" + "".join(f"  192.0.2.{i}: {name}\n" for i, name in enumerate(devices_changed, 1)))
            os.utime(devices, (now.timestamp() + 60, now.timestamp() + 60))
        with unittest.mock.patch.dict(os.environ, clear=False) as env:
            env.pop("NFA_ASSETS_FILE", None)
            env.pop("NFA_DEVICES_FILE", None)
            predictive_analyzer.analyze_monitor_results(root, min_risk=0.0, include_info=True,
                                                        current_collection=live is not None)
        rows = json.loads((root / "export" / "predictive.json").read_text())["rows"]
        return {row["device"]: row for row in rows}

    def test_a_device_outside_the_inventory_is_not_scored(self):
        counts = {"leaf1": {"critical": 0, "error": 40, "warning": 0},
                  "retired-fw": {"critical": 3, "error": 40, "warning": 0}}
        self.assertEqual(set(self.analyze(counts, ["leaf1"])), {"leaf1"})
        self.assertEqual(set(self.analyze(counts, None)), {"leaf1", "retired-fw"})

    def test_a_collection_scores_the_devices_of_its_own_inventory(self):
        # The frozen inventory is still the one of the run before.
        counts = {name: {"critical": 0, "error": 40, "warning": 0} for name in ("leaf1", "new-leaf", "retired-fw")}
        self.assertEqual(set(self.analyze(counts, ["leaf1", "retired-fw"], live=["leaf1", "new-leaf"])),
                         {"leaf1", "new-leaf"})

    def test_a_device_list_saved_during_the_run_brings_no_retired_device_back(self):
        # The live inventory is older than devices.yaml and is refused; the one
        # of the run before still has the switch that was taken out just now.
        counts = {name: {"critical": 0, "error": 40, "warning": 0} for name in ("leaf1", "new-leaf", "retired-fw")}
        self.assertEqual(set(self.analyze(counts, ["leaf1", "retired-fw"], live=["leaf1", "retired-fw"],
                                          devices_changed=["leaf1", "new-leaf"])), {"leaf1", "new-leaf"})
        self.assertEqual(set(self.analyze(counts, None, live=["leaf1"], devices_changed=["leaf1"])), {"leaf1"})

    def test_the_log_reason_names_what_was_seen(self):
        rows = self.analyze({"leaf1": {"critical": 0, "error": 40, "warning": 0},
                             "leaf2": {"critical": 2, "error": 40, "warning": 0}}, None)
        self.assertIn("elevated syslog error / service restart volume", rows["leaf1"]["top_reasons"])
        self.assertIn("elevated critical syslog (2)", rows["leaf2"]["top_reasons"])
        for row in rows.values():
            if row["severity"] in ("WARNING", "CRITICAL"):
                self.assertFalse(row["recommended_action"].lower().startswith("no action"), row)



class BgpPeerAddressTests(unittest.TestCase):
    """"host(swp1)" names an interface, "host(192.0.2.1)" the peer's address."""

    SUMMARY = """
IPv4 Unicast Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor                V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
leaf01(swp1)            4      65002     100     100        0    0    0 01:02:03            5        5 leaf01
fw01(10.99.101.4)       4      65099     100     100        0    0    0 01:02:03            6       33 fw01
"""

    def test_a_numbered_peer_shows_its_address_not_an_interface(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        analyzer = BGPAnalyzer(tmp.name)
        analyzer.update_bgp_stats("border-02", self.SUMMARY)
        analyzer.export_bgp_data_for_web(str(Path(tmp.name) / "bgp-analysis.html"))
        rows = json.loads((Path(tmp.name) / "export" / "bgp.json").read_text())["rows"]
        by_neighbor = {row["neighbor"]: (row["neighbor_ip"], row["interface"]) for row in rows}
        self.assertEqual(by_neighbor["fw01(10.99.101.4)"], ("10.99.101.4", "N/A"))
        self.assertEqual(by_neighbor["leaf01(swp1)"], ("leaf01", "swp1"))

if __name__ == "__main__":
    unittest.main()
