#!/usr/bin/env python3
"""BGP page: the timers a session runs with and why it was last reset.

The summary NFA collected says nothing about timers. A fabric whose BGP
timers were changed kept half of its sessions on the old ones (BGP agrees on
them when a session comes up) and nothing on the page told which. The
collector now sends the neighbor detail too, cut down on the switch to the
lines the analyzer reads; each row shows keepalive/hold, a session that
still runs with the timers of an older configuration is marked, and the row
details and the flap events name the reason of the last reset.
"""

import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import process_bgp_data  # noqa: E402
from bgp_analyzer import BGPAnalyzer  # noqa: E402

MONITOR = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")

SUMMARY = """
IPv4 Unicast Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
{name:<15} 4      65002     100     100        0    0    0 01:02:03            5        5 uplink
"""


def summary(name="swp1"):
    return SUMMARY.format(name=name)


def summary_json(dropped, established, peer="swp1"):
    return json.dumps({"default": {"ipv4Unicast": {"vrfName": "default", "peers": {peer: {
        "remoteAs": 65002, "state": "Established", "peerUptime": "01:02:03", "peerUptimeMsec": 3723000,
        "connectionsDropped": dropped, "connectionsEstablished": established}}}}})


def peer(hostname="spine-a", keepalive=10, hold=30, configured=(10, 30), reset="Hold Timer Expired",
         reset_age=3600, notification=None, bfd=True, state="Established", description=None):
    """One neighbor as FRR prints it, with fields the analyzer does not read."""
    entry = {
        "remoteAs": 65002,
        "localAs": 65001,
        "nbrExternalLink": True,
        **({"nbrDesc": description} if description else {}),
        "hostname": hostname,
        "peerGroup": "underlay",
        "bgpState": state,
        "bgpTimerUpMsec": 3723000,
        "bgpTimerLastRead": 1000,
        "bgpTimerHoldTimeMsecs": hold * 1000,
        "bgpTimerKeepAliveIntervalMsecs": keepalive * 1000,
        "neighborCapabilities": {"4byteAs": "advertisedAndReceived",
                                 "multiprotocolExtensions": {"ipv4Unicast": {"advertisedAndReceived": True}}},
        "messageStats": {"depthInq": 0, "opensSent": 4, "totalRecv": 100},
        "addressFamilyInfo": {"ipv4Unicast": {"peerGroupMember": "underlay", "acceptedPrefixCounter": 5}},
        "connectionsEstablished": 4,
        "connectionsDropped": 3,
    }
    if configured:
        entry["bgpTimerConfiguredKeepAliveIntervalMsecs"] = configured[0] * 1000
        entry["bgpTimerConfiguredHoldTimeMsecs"] = configured[1] * 1000
    if reset:
        entry["lastResetTimerMsecs"] = reset_age * 1000
        entry["lastResetDueTo"] = reset
    if notification:
        entry["lastNotificationReason"] = notification
        entry["lastErrorCodeSubcode"] = "0604"
    if bfd:
        entry["peerBfdInfo"] = {"type": "single hop", "status": bfd if isinstance(bfd, str) else "Up", "lastUpdate": "0:00:10:00",
                                **({"bfdLastUpdateEpoch": 1798726220} if isinstance(bfd, str) else {})}
    entry["connectRetryTimer"] = 10  # the last member, so a kept one is followed by a dropped one
    return entry


def frr_output(vrfs):
    """show bgp vrf all neighbors json: one pretty document per VRF, a comma line between them."""
    blocks = []
    for index, (vrf, peers) in enumerate(vrfs.items()):
        block = {"vrfId": index, "vrfName": vrf}
        block.update(peers)
        body = json.dumps({vrf: block}, indent=2)
        blocks.append(body[body.index("\n") + 1:body.rindex("\n")])
    return "{\n" + "\n,\n".join(blocks) + "\n}\n"


def collector_filter(text):
    """The text as the grep of the collector on the switch leaves it."""
    start = MONITOR.index('echo "===BGP_NEIGHBORS_START==="')
    line = next(line for line in MONITOR[start:].splitlines() if line.strip().startswith("grep -E "))
    pattern = re.search(r'grep -E "(.*)" \\$', line).group(1)
    pattern = pattern.replace('\\"', '"').replace("\\$", "$")
    return subprocess.run(["grep", "-E", pattern], input=text, capture_output=True, text=True, check=True).stdout


def detail(vrfs):
    return collector_filter(frr_output(vrfs))


class CollectorTest(unittest.TestCase):
    def test_filtered_detail_is_much_smaller_and_reads_as_the_document(self):
        vrfs = {"default": {"swp1": peer(description="uplink to a"), "swp2": peer(hostname="spine-b", reset=None)},
                "red": {"192.0.2.1": peer(hostname="fw", configured=None, bfd=False,
                                          reset="BGP Notification received",
                                          notification="Cease/Administrative Reset")}}
        full = frr_output(vrfs)
        self.assertEqual(json.loads(full)["red"]["192.0.2.1"]["hostname"], "fw")  # the fixture is valid JSON
        sent = detail(vrfs)
        self.assertLess(len(sent), len(full))
        for dropped in ("depthInq", "nbrExternalLink", "acceptedPrefixCounter", "connectRetryTimer"):
            self.assertNotIn(dropped, sent)
        with self.assertRaises(ValueError):
            json.loads(sent)  # a comma is left in front of closing braces
        records = BGPAnalyzer(tempfile.mkdtemp()).parse_bgp_neighbor_details(sent)
        self.assertEqual(sorted(records), ["default|swp1", "default|swp2", "red|192.0.2.1"])
        self.assertEqual(records["default|swp1"], {
            "keepalive": 10, "hold_time": 30, "configured_keepalive": 10, "configured_hold_time": 30,
            "last_reset": "Hold Timer Expired", "last_reset_age": 3600, "peer_hostname": "spine-a", "bfd": True,
            "bfd_state": "up", "bfd_since": None, "description": "uplink to a"})
        self.assertEqual(records["default|swp2"]["last_reset"], None)
        self.assertEqual(records["red|192.0.2.1"], {
            "keepalive": 10, "hold_time": 30, "configured_keepalive": None, "configured_hold_time": None,
            "last_reset": "BGP Notification received (Cease/Administrative Reset)", "last_reset_age": 3600,
            "peer_hostname": "fw", "bfd": False, "bfd_state": None, "bfd_since": None, "description": ""})

    def test_unfiltered_and_single_vrf_documents_are_read_too(self):
        analyzer = BGPAnalyzer(tempfile.mkdtemp())
        records = analyzer.parse_bgp_neighbor_details(frr_output({"default": {"swp1": peer()}}))
        self.assertEqual(records["default|swp1"]["hold_time"], 30)
        records = analyzer.parse_bgp_neighbor_details(json.dumps({"swp1": peer(keepalive=3, hold=9)}))
        self.assertEqual(records["default|swp1"]["keepalive"], 3)

    def test_unusable_detail_is_none(self):
        analyzer = BGPAnalyzer(tempfile.mkdtemp())
        for text in (None, "", "  \n", "% Unknown command", "[1, 2]", "{"):
            with self.subTest(text=text):
                self.assertIsNone(analyzer.parse_bgp_neighbor_details(text))

    def test_collector_asks_for_the_detail_inside_the_bgp_section(self):
        start = MONITOR.index('echo "===BGP_DATA_START==="')
        section = MONITOR[start:MONITOR.index('echo "===BGP_DATA_END==="', start)]
        self.assertIn('echo "===BGP_NEIGHBORS_START==="', section)
        self.assertIn('echo "===BGP_NEIGHBORS_END==="', section)
        self.assertIn('echo "__NFA_BGP_NEIGHBORS_ERROR__"', section)
        self.assertIn('vtysh -c "show bgp vrf all neighbors json"', MONITOR)
        # The remote script is one single-quoted argument of ssh
        self.assertNotIn("'", section)


class SplitTest(unittest.TestCase):
    def raw(self, body):
        return (summary() + "===BGP_JSON_START===\n" + summary_json(0, 1) + "\n===BGP_JSON_END===\n"
                + "===BGP_NEIGHBORS_START===\n" + body + "===BGP_NEIGHBORS_END===\n")

    def test_detail_is_split_out_and_never_left_in_the_summary(self):
        raw = self.raw(detail({"default": {"swp1": peer()}}))
        rest, text = process_bgp_data.split_bgp_neighbor_details(raw)
        self.assertIn("bgpTimerHoldTimeMsecs", text)
        self.assertNotIn("BGP_NEIGHBORS", rest)
        for source in (raw, rest):
            text_summary, json_text = process_bgp_data.split_bgp_sections(source)
            self.assertNotIn("bgpTimerHoldTimeMsecs", text_summary)
            self.assertNotIn("===", text_summary)
            self.assertIn("swp1", text_summary)
            self.assertEqual(json.loads(json_text)["default"]["ipv4Unicast"]["peers"]["swp1"]["remoteAs"], 65002)

    def test_error_marker_empty_section_and_older_raw_file(self):
        for body in ("__NFA_BGP_NEIGHBORS_ERROR__\n", ""):
            rest, text = process_bgp_data.split_bgp_neighbor_details(self.raw(body))
            self.assertIsNone(text)
            self.assertNotIn("BGP_NEIGHBORS", rest)
        self.assertEqual(process_bgp_data.split_bgp_neighbor_details(summary()), (summary(), None))


class AnalyzerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.analyzer = BGPAnalyzer(self.tmp.name)

    def update(self, host, peers, name="swp1", **kwargs):
        self.analyzer.update_bgp_stats(host, summary(name), bgp_neighbors_data=detail({"default": peers}), **kwargs)
        self.analyzer.current_bgp_stats[host]["data_status"] = "current"
        return self.analyzer.current_bgp_stats[host]["neighbors"][0]

    def report(self):
        output = Path(self.tmp.name) / "bgp-analysis.html"
        self.analyzer.export_bgp_data_for_web(str(output))
        return output.read_text(encoding="utf-8")

    def details(self, report):
        return json.loads(re.search(r"const bgpRowDetails = (\{.*?\});\n", report, re.S).group(1))

    def test_neighbor_carries_timers_and_last_reset(self):
        before = time.time()
        neighbor = self.update("leaf-a", {"swp1": peer(reset_age=600)})
        self.assertEqual((neighbor["keepalive"], neighbor["hold_time"]), (10, 30))
        self.assertEqual((neighbor["configured_keepalive"], neighbor["configured_hold_time"]), (10, 30))
        self.assertEqual(neighbor["last_reset"], "Hold Timer Expired")
        self.assertAlmostEqual(neighbor["last_reset_at"], before - 600, delta=5)
        self.assertEqual((neighbor["peer_hostname"], neighbor["bfd"]), ("spine-a", True))

    def test_unnumbered_neighbor_named_with_its_host_is_matched(self):
        neighbor = self.update("leaf-a", {"swp1": peer(keepalive=3, hold=9)}, name="spine-a(swp1)")
        self.assertEqual((neighbor["keepalive"], neighbor["hold_time"]), (3, 9))

    def test_host_without_detail_has_no_timers(self):
        self.analyzer.update_bgp_stats("leaf-a", summary())
        neighbor = self.analyzer.current_bgp_stats["leaf-a"]["neighbors"][0]
        self.assertIsNone(neighbor["hold_time"])
        self.assertIsNone(neighbor["last_reset"])
        report = self.report()
        self.assertIn("<td>0</td>\n            <td>—</td>\n        </tr>", report)
        self.assertNotIn('id="timers-pending-banner"', report)

    def test_page_shows_the_timers_in_each_row_and_the_reset_in_the_details(self):
        self.update("leaf-a", {"swp1": peer(reset_age=600)})
        report = self.report()
        self.assertIn(">Keepalive/Hold <span", report)
        self.assertIn("<td>0</td>\n            <td>10/30</td>\n        </tr>", report)
        self.assertNotIn('id="timers-pending-banner"', report)
        self.assertIn("'Keepalive/Hold'\n", report)  # the CSV of the page has the column
        self.assertEqual(report.count('colspan="12"'), 1)
        row = self.details(report)["0"]
        self.assertEqual((row["timers"], row["timers_configured"], row["timers_pending"]), ("10/30", "10/30", False))
        # The page writes the time of the reset on the clock of its viewer.
        self.assertEqual(row["last_reset"], "Hold Timer Expired")
        self.assertAlmostEqual(row["last_reset_at"], time.time() - 600, delta=5)
        self.assertIs(row["bfd"], True)

    def test_a_session_that_is_up_without_its_bfd(self):
        """A firewall rule dropped the BFD of an uplink: the session came back without it, and its details went on saying "BFD: on"."""
        self.update("leaf-a", {"swp1": peer(bfd="Down")})
        self.update("leaf-b", {"swp1": peer()})
        report = self.report()
        lost, well = (next(row for row in self.details(report).values() if row["device"] == name) for name in ("leaf-a", "leaf-b"))
        self.assertEqual([(row["bfd"], row["bfd_lost"], row["bfd_since"]) for row in (lost, well)], [(True, "down", 1798726220), (True, None, None)])
        line = re.search(r"kvRow\('BFD', (.*?)\) \+\n +kvRow\(", report, re.S).group(1)
        said = subprocess.run(["node", "-e", "const bgpTime = at => 'T' + at; for (const d of JSON.parse(process.argv[1])) console.log(" + line + ")",
                               json.dumps([lost, well, {"bfd": False}, {}])], capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(said, ["on, but down since T1798726220: a dead neighbor is noticed after the hold time only", "on", "off", "n/a"])
        # The export has a fixed set of columns
        self.assertNotIn("bfd", (Path(self.tmp.name) / "export/bgp.json").read_text())

    def test_each_row_names_the_device_a_map_can_show_for_the_peer(self):
        def named(name, peers):
            self.update("leaf-a", peers, name=name)
            return re.search(r'<td data-map-device="([^"]*)">', self.report()).group(1)

        self.assertEqual(named("swp1", {"swp1": peer(hostname="spine-a")}), "spine-a")
        self.assertEqual(named("spine-b(swp1)", {}), "spine-b")
        self.assertEqual(named("spine-b(192.0.2.1)", {}), "spine-b")
        self.assertEqual(named("swp1", {}), "")
        self.assertEqual(named("192.0.2.1", {}), "")

    def test_the_name_of_a_neighbor_can_get_its_display_alias(self):
        # p2p-alias.js gives an alias to a whole element only. The Device column
        # showed the alias, the neighbor in the same row the other name.
        def cell(name, vrf="default"):
            self.update("leaf-a", {}, name=name)
            self.analyzer.current_bgp_stats["leaf-a"]["neighbors"][0]["vrf"] = vrf
            return re.search(r'<td data-map-device="[^"]*">(.*?)</td>', self.report()).group(1)

        self.assertEqual(cell("spine-b(swp1)"), "<span>spine-b</span>(swp1)")
        self.assertEqual(cell("spine-b(192.0.2.1)", "RED"), "RED / <span>spine-b</span>(192.0.2.1)")
        self.assertEqual(cell("a<b(swp1)"), "<span>a&lt;b</span>(swp1)")
        self.assertEqual(cell("swp1"), "swp1")

    def test_machine_export_keeps_its_columns(self):
        self.update("leaf-a", {"swp1": peer()})
        self.analyzer.current_bgp_stats["leaf-a"]["neighbors"][0]["down_since"] = 1796757003
        report = self.report()  # raises ExportContractError for a key outside the registry
        exported = json.loads((Path(self.tmp.name) / "export" / "bgp.json").read_text())
        self.assertNotIn("timers", json.dumps(exported))
        # Its times stay the text they were; the page has the epoch as well.
        self.assertEqual([row["down_since"] for row in exported["rows"]],
                         [time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(1796757003))])
        self.assertEqual(self.details(report)["0"]["down_since_at"], 1796757003)

    def test_flap_event_names_the_reason_of_the_reset(self):
        self.update("leaf-a", {"swp1": peer()}, bgp_json_data=summary_json(0, 1))
        self.analyzer.cycle_events.clear()
        self.update("leaf-a", {"swp1": peer(reset="BGP Notification send", notification="Hold Timer Expired")},
                    bgp_json_data=summary_json(2, 3))
        flaps = [event for event in self.analyzer.cycle_events if event["kind"] == "bgp-session-flap"]
        self.assertEqual(len(flaps), 1)
        self.assertEqual(flaps[0]["detail"], "BGP session flap: leaf-a vrf default swp1 (2 drops); "
                                             "last reset: BGP Notification send (Hold Timer Expired)")

    def test_flap_event_without_detail_reads_as_before(self):
        self.analyzer.update_bgp_stats("leaf-a", summary(), bgp_json_data=summary_json(0, 1))
        self.analyzer.cycle_events.clear()
        self.analyzer.update_bgp_stats("leaf-a", summary(), bgp_json_data=summary_json(1, 2))
        flaps = [event for event in self.analyzer.cycle_events if event["kind"] == "bgp-session-flap"]
        self.assertEqual(flaps[0]["detail"], "BGP session flap: leaf-a vrf default swp1 (1 drop)")


class PendingTimersTest(AnalyzerTest):
    """Which sessions still run with the timers of an older configuration."""

    def pair(self, leaf, spine):
        """A session between leaf-a and spine-a, each end as its device reports it."""
        self.update("leaf-a", {"swp1": peer(hostname="spine-a", **leaf)})
        self.update("spine-a", {"swp1": peer(hostname="leaf-a", **spine)})
        count = self.analyzer.mark_pending_timers()
        flags = [self.analyzer.current_bgp_stats[host]["neighbors"][0]["timers_pending"]
                 for host in ("leaf-a", "spine-a")]
        return count, flags

    def test_both_ends_reconfigured_session_not_reset(self):
        old = dict(keepalive=3, hold=9, configured=(10, 30))
        self.assertEqual(self.pair(old, old), (2, [True, True]))

    def test_session_that_runs_with_what_is_configured(self):
        new = dict(keepalive=10, hold=30, configured=(10, 30))
        self.assertEqual(self.pair(new, new), (0, [False, False]))

    def test_far_end_configured_lower_is_what_bgp_agrees_on(self):
        self.assertEqual(self.pair(dict(keepalive=3, hold=9, configured=(10, 30)),
                                   dict(keepalive=3, hold=9, configured=(3, 9))), (0, [False, False]))

    def test_far_end_was_raised_after_the_session_came_up(self):
        # Both ends are at 10/30 now, the session came up when the spine had 3/9
        self.assertEqual(self.pair(dict(keepalive=3, hold=9, configured=(10, 30)),
                                   dict(keepalive=3, hold=9, configured=(10, 30))), (2, [True, True]))

    def test_far_end_was_lowered_after_the_session_came_up(self):
        self.assertEqual(self.pair(dict(keepalive=10, hold=30, configured=(10, 30)),
                                   dict(keepalive=10, hold=30, configured=(3, 9))), (2, [True, True]))

    def test_far_end_outside_the_collection(self):
        # A lower hold time may be what the far end asked for: not marked
        self.update("leaf-a", {"swp1": peer(hostname="fw", keepalive=3, hold=9, configured=(10, 30))})
        self.assertEqual(self.analyzer.mark_pending_timers(), 0)
        # A hold time above the configured one cannot be agreed on
        self.update("leaf-a", {"swp1": peer(hostname="fw", keepalive=60, hold=180, configured=(10, 30))})
        self.assertEqual(self.analyzer.mark_pending_timers(), 1)

    def test_session_without_configured_timers_or_down_is_not_judged(self):
        self.update("leaf-a", {"swp1": peer(keepalive=3, hold=9, configured=None)})
        self.assertEqual(self.analyzer.mark_pending_timers(), 0)
        self.update("leaf-a", {"swp1": peer(keepalive=60, hold=180, configured=(10, 30))})
        self.analyzer.current_bgp_stats["leaf-a"]["neighbors"][0]["state"] = "active"
        self.assertEqual(self.analyzer.mark_pending_timers(), 0)

    def test_session_with_two_address_families_counts_once(self):
        two = SUMMARY.format(name="swp1") + "\nL2VPN EVPN Summary:\n" + SUMMARY.format(name="swp1").split("\n\n", 1)[1]
        old = dict(keepalive=60, hold=180, configured=(10, 30))
        self.analyzer.update_bgp_stats("leaf-a", two, bgp_neighbors_data=detail({"default": {"swp1": peer(**old)}}))
        self.analyzer.current_bgp_stats["leaf-a"]["data_status"] = "current"
        neighbors = self.analyzer.current_bgp_stats["leaf-a"]["neighbors"]
        self.assertEqual(len(neighbors), 2)
        self.assertEqual(self.analyzer.mark_pending_timers(), 1)
        self.assertEqual([item["timers_pending"] for item in neighbors], [True, True])

    def test_page_marks_the_row_and_says_how_many(self):
        old = dict(keepalive=3, hold=9, configured=(10, 30))
        self.update("leaf-a", {"swp1": peer(hostname="spine-a", **old)})
        self.update("spine-a", {"swp1": peer(hostname="leaf-a", **old)})
        report = self.report()
        self.assertIn('id="timers-pending-banner">2 sessions still run with the timers of an older configuration',
                      report)
        self.assertEqual(report.count('<span class="badge badge-orange" title="Configured: 10/30. '
                                      'Applies after the session is reset.">3/9</span>'), 2)
        row = self.details(report)["0"]
        self.assertEqual((row["timers"], row["timers_configured"], row["timers_pending"]), ("3/9", "10/30", True))


if __name__ == "__main__":
    unittest.main()
