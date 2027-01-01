#!/usr/bin/env python3
"""A BGP session that is up and brings nothing any more was one green row among hundreds.

A route-map that took everything left leaf-08 with three spines of four. The page had a 0 beside
HEALTHY; no count, no message and no event said a word. It is told when a second scan sees it.
"""

import contextlib
import io
import json
import os
import re
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import bgp_analyzer  # noqa: E402
import process_bgp_data  # noqa: E402
import test_a_fault_that_comes_and_goes as faults  # noqa: E402
import test_alert_delivery_rules as rules  # noqa: E402

SUMMARY = """
{family} Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
{rows}
Total number of neighbors {count}
"""
LEAF = "leaf-08"
GOOD = {"spine-01": 103, "spine-02": 103, "firewall": 0}
LOST = {**GOOD, "spine-02": 0}


class PrefixTests(rules.AlertSite):
    def setUp(self):
        super().setUp()
        self.results = self.root / "monitor-results"
        for folder in ("bgp-data", "evpn-data"):
            (self.results / folder).mkdir()
        self.clock = 1_750_000_000

    def scan(self, *families, minutes=10, unread=False, again=False, up="01:00:00", number=65211, names=("IPv4 Unicast", "L2VPN EVPN")):
        """families: {neighbor: prefixes, or a state} for IPv4 and, if given, for EVPN. Returns who is told, with the number before.
        The spines are switches of the inventory; the other neighbors have the AS *number*."""
        self.clock += 60 * minutes
        path = self.results / f"bgp-data/{LEAF}_bgp.txt"
        if not again:
            path.write_text("".join(SUMMARY.format(family=family, count=len(peers), rows="".join(
                f"{name}(swp{port}) 4 {65000 if 'spine' in name else number} 100 100 0 0 0 {up} {prefixes} 5 up\n" for port, (name, prefixes) in enumerate(peers.items(), 1)))
                for family, peers in zip(names, families)))
            os.utime(path, (self.clock, self.clock))
        with contextlib.redirect_stdout(io.StringIO()), mock.patch("time.time", lambda: self.clock), \
                mock.patch.object(process_bgp_data, "read_asset_snapshot", return_value=({LEAF: "FAILED" if unread else "OK", "spine-01.dc1": "OK", "Spine-02": "OK"}, 1.0, True)), \
                mock.patch.object(process_bgp_data, "asset_snapshot_is_valid", return_value=True), \
                mock.patch.object(process_bgp_data, "asset_snapshot_is_authoritative", return_value=True), \
                mock.patch.object(process_bgp_data, "is_current_collection", return_value=True), \
                mock.patch.object(process_bgp_data, "get_collection_problem", side_effect=lambda *a, **k: unread and "x"):
            self.assertIsNotNone(process_bgp_data.process_bgp_data_files(str(self.results / "bgp-data")))
        self.page = (self.results / "bgp-analysis.html").read_text()
        self.summary = json.loads((self.results / "summary/bgp-summary.json").read_text())
        self.stats = json.loads((self.results / "bgp_history.json").read_text())["current_bgp_stats"][LEAF]
        export = json.loads((self.results / "export/bgp.json").read_text())
        rows = export["rows"]
        told = {(row["neighbor"].partition("(")[0], row["address_family"].partition(" ")[0]): row["prefixes_before"]
                for row in rows if row["health"] == "WARNING"}
        # The start page names them, and a session of two address families once
        self.assertEqual(self.summary["warning_names"], sorted({f"{row['device']} → {row['neighbor'].partition('(')[0]}" for row in rows if row["health"] == "WARNING"}))
        self.assertFalse([key for key in export["counts"] if "names" in key])
        if not unread:
            self.assertEqual([len(told)] * 3, [self.summary["warning_neighbors"], self.stats["warning_neighbors"], self.page.count("BGP_NO_PREFIXES") or
                             self.page.count("brings no prefixes any more")])
            self.assertEqual(len(told), len(re.findall(r'<td><span class="badge badge-orange" title="No prefixes any more, \d+ before">0</span>/5</td>', self.page)))
        return {name if len(families) == 1 else f"{name} {family}": before for (name, family), before in told.items()}

    def events(self):
        return [(event["ts"] - 1_750_000_000, event["severity"], event["detail"]) for event in sorted(
            json.loads((self.results / "events/bgp.json").read_text())["events"], key=lambda event: event["ts"]) if "prefixes" in event["kind"]]

    def test_told_when_a_second_scan_sees_it(self):
        self.assertEqual([self.scan(GOOD), self.scan(LOST), self.scan(LOST), self.scan(LOST), self.scan(GOOD)],
                         [{}, {}, {"spine-02": 103}, {"spine-02": 103}, {}])
        self.assertEqual(self.events(), [(1200, "warning", "no prefixes any more from spine-02(swp2) (103 before)"),
                                         (3000, "info", "prefixes again from spine-02(swp2) (103)")])
        self.assertNotIn("prefixes_before", json.dumps(self.stats["neighbors"]))

    def test_one_scan_is_nothing(self):
        for peers in (GOOD, LOST, GOOD, LOST, GOOD):
            self.assertEqual(self.scan(peers), {})
        self.assertEqual(self.events(), [])

    def test_one_reading_is_one_scan_however_often_it_is_analyzed(self):
        self.scan(GOOD)
        self.assertEqual([self.scan(LOST), self.scan(LOST, again=True), self.scan(LOST, again=True)], [{}] * 3)
        self.assertEqual(self.scan(LOST), {"spine-02": 103})
        self.assertEqual(self.scan(LOST, again=True), {"spine-02": 103})

    def test_a_session_that_never_brought_any(self):
        self.assertEqual([self.scan(LOST) for _ in range(4)], [{}] * 4)
        # It brought one, and lost it
        self.scan({**LOST, "spine-02": 1})
        self.assertEqual([self.scan(LOST), self.scan(LOST)], [{}, {"spine-02": 1}])

    def test_routes_that_exist_only_while_something_is_wrong(self):
        """A leaf of a multiplane fabric announces in "IPv6 Unreachability" the ports that are down: when the servers were back, each leaf had a warning for a week."""
        for family in ("IPv6 Unreachability", "IPv4 Flowspec"):
            self.assertEqual([self.scan(GOOD, peers, names=("IPv4 Unicast", family)) for peers in (GOOD, LOST, LOST, LOST)], [{}] * 4, family)
        self.assertEqual(self.events(), [])

    def test_a_session_that_comes_back_empty(self):
        self.scan(GOOD)
        self.scan({**GOOD, "spine-02": "Active"})
        self.assertEqual((self.stats["down_neighbors"], self.stats["warning_neighbors"] + self.stats["critical_neighbors"]), (1, 1))
        self.assertEqual([self.scan(LOST), self.scan(LOST)], [{}, {"spine-02": 103}])
        # Down again: that is told, and no end of the other
        self.scan({**GOOD, "spine-02": "Active"})
        self.assertEqual([detail for _ts, _severity, detail in self.events()], ["no prefixes any more from spine-02(swp2) (103 before)"])

    def test_two_scans_in_a_row(self):
        """The owner's words: not one before and one after a scan that did not read the switch, however long ago."""
        self.scan(GOOD)
        self.scan(LOST)
        self.scan(LOST, unread=True)
        self.assertEqual([self.scan(LOST), self.scan(LOST)], [{}, {"spine-02": 103}])
        # What was told stays told while nobody knows better
        self.scan(LOST, unread=True)
        self.assertEqual(self.scan(LOST), {"spine-02": 103})

    def test_two_looks_at_one_moment_are_one(self):
        """"Run Analysis" a minute after the scan that fell into the change of a configuration."""
        self.scan(GOOD)
        self.assertEqual([self.scan(LOST), self.scan(LOST, minutes=1), self.scan(LOST, minutes=9)], [{}, {}, {"spine-02": 103}])

    def test_a_session_that_came_up_a_moment_ago_waits_for_its_routes(self):
        """A leaf that starts twice in an upgrade, and both scans see it before its EVPN routes are there."""
        self.scan(GOOD)
        self.assertEqual([self.scan(LOST, up="00:01:30"), self.scan(LOST, up="00:02:10"), self.scan(LOST), self.scan(LOST)], [{}, {}, {}, {"spine-02": 103}])
        # One that was told is told all the same after a reset between two scans
        self.assertEqual(self.scan(LOST, up="00:00:40"), {"spine-02": 103})

    def test_another_neighbor_on_the_port(self):
        """The key of an unnumbered session is its port: a firewall that never brought any had the 6 of leaf-12."""
        self.scan({"spine-01": 103, "leaf-12": 6})
        self.assertEqual([self.scan({"spine-01": 103, "fw1": 0}) for _ in range(3)], [{}] * 3)
        self.scan({"spine-01": 103, "fw1": 9})
        self.scan({"spine-01": 103, "fw1": "Idle"})
        self.assertEqual([self.scan({"spine-01": 103, "fw1": 0}) for _ in range(2)], [{}, {"fw1": 9}])

    def test_of_servers_and_firewalls_one_announces(self):
        """Pods that move to other nodes, and the second one of a pair: 11 open warnings in a cluster of 20 nodes where nothing was wrong."""
        nodes = lambda **more: {"spine-01": 103, "node-1": 1, "node-2": 0, "node-3": 0, **{name.replace("_", "-"): count for name, count in more.items()}}
        self.scan(nodes())
        self.assertEqual([self.scan(nodes(node_1=0, node_3=1)) for _ in range(3)], [{}] * 3)
        self.assertIn('"prefixes_note": ", another neighbor of AS 65211 brings some"', self.page)
        # Nobody of the cluster is left: the service is gone, or a filter takes all of it
        self.assertEqual([self.scan(nodes(node_1=0)) for _ in range(3)], [{}, {"node-1": 1, "node-3": 1}, {"node-1": 1, "node-3": 1}])
        self.assertEqual(self.scan(nodes(node_1=0, node_2=1)), {})

    def test_a_route_server_that_does_not_speak_the_family_any_more(self):
        """Two spines of one AS that are not in the inventory. EVPN was taken away on one of them, and as the other brings the routes nobody was told."""
        both = {"core-a": 412, "core-b": 412}
        self.scan(both, both)
        self.assertEqual(self.scan(both, {**both, "core-b": "NoNeg"}), {})
        for _ in range(3):
            self.assertEqual(self.scan(both, {**both, "core-b": "NoNeg"}), {"core-b L2VPN": 412})
        # One that speaks it and announces nothing may be as it should be, and one that never spoke it has lost nothing
        self.assertEqual(self.scan(both, {**both, "core-b": 412}), {})
        self.assertEqual([self.scan(both, {**both, "core-b": 0}) for _ in range(3)], [{}] * 3)
        self.assertNotIn("not_spoken", self.stats["neighbors"][0])

    def test_the_firewall_of_a_switch_that_is_dead(self):
        """border-02 waits for its replacement. fw2 behind it "brought some" for days, and nobody heard that fw1 gave nothing any more."""
        rows = {"neighbors": [{"neighbor_name": "fw2(swp9)", "vrf": "default", "address_family": "IPv4 Unicast", "asn": 65211, "prefixes_received": 12}]}
        ago = lambda minutes: {"data_status": "stale", "neighbors": [], "last_known_stats": {**rows, "captured_ns": int((time.time() - 60 * minutes) * 1e9)}}
        for stats, brings in ((rows, True), (ago(10), True), (ago(70), False), ({"last_known_stats": rows}, False)):
            analyzer = bgp_analyzer.BGPAnalyzer(str(self.root))
            analyzer.note_the_others({"border-02": stats}, ["border-01", "border-02"])
            self.assertEqual(bool(analyzer.bringing), brings, stats)

    def test_a_spine_counts_though_the_others_bring_theirs(self):
        self.scan({**GOOD, "spine-03": 0})
        self.assertEqual([self.scan(LOST), self.scan(LOST)], [{}, {"spine-02": 103}])

    def test_two_address_families_are_one_event(self):
        self.scan(GOOD, GOOD)
        self.scan(LOST, LOST)
        self.assertEqual(self.scan(LOST, LOST), {"spine-02 IPv4": 103, "spine-02 L2VPN": 103})
        self.assertEqual(self.scan(GOOD, LOST), {"spine-02 L2VPN": 103})
        self.assertEqual(self.scan(GOOD, GOOD), {})
        self.assertEqual([detail for _ts, _severity, detail in self.events()],
                         ["no prefixes any more from spine-02(swp2) (103 before)", "prefixes again from spine-02(swp2) IPv4 Unicast (103)", "prefixes again from spine-02(swp2) (103)"])

    def test_one_address_family_is_named(self):
        self.scan(GOOD, {**GOOD, "spine-02": 2400})
        self.scan(GOOD, LOST)
        self.scan(GOOD, LOST)
        self.assertEqual([detail for _ts, _severity, detail in self.events()], ["no prefixes any more from spine-02(swp2) L2VPN EVPN (2400 before)"])

    def test_after_a_week_that_is_how_it_is(self):
        """A cluster took its last service off, and the session with its node stays."""
        self.scan(GOOD)
        self.scan(LOST)
        self.assertEqual(self.scan(LOST, minutes=6 * 1440), {"spine-02": 103})
        self.assertEqual([self.scan(LOST, minutes=1441), self.scan(LOST)], [{}, {}])
        self.assertRegex(self.page, '"prefixes_before": 103, .*"prefixes_note": ", no longer counted after a week"')      # the panel of the row has it all the same
        # Its server starts anew once a month, and that is no new week
        self.scan({**GOOD, "spine-02": "Active"}, minutes=30 * 1440)
        self.assertEqual([self.scan(LOST) for _ in range(3)], [{}] * 3)
        self.scan(GOOD)
        self.assertEqual([self.scan(LOST), self.scan(LOST)], [{}, {"spine-02": 103}])
        self.assertEqual([severity for _ts, severity, _detail in self.events()], ["info", "warning"])       # over, and begun again; the first one is a month old

    def test_one_that_drops_every_few_days_has_its_week_too(self):
        self.scan(GOOD)
        for _ in range(3):
            self.assertEqual([self.scan(LOST), self.scan(LOST), self.scan({**GOOD, "spine-02": "Idle"}, minutes=3 * 1440)][:2], [{}, {"spine-02": 103}])
        self.assertEqual([self.scan(LOST) for _ in range(3)], [{}] * 3)

    # ── the messages ────────────────────────────────────────────────────────
    def message(self, peers, **more):
        self.scan(peers, **more)
        checker = self.alerts()
        checker.send_notification = lambda title, message, severity, device, alert_type="": (
            self.sent.append((severity, title, message)) if "BGP" in title else None) or True
        before = len(self.sent)
        with mock.patch("time.time", lambda: self.clock):
            checker.check_network_alerts(LEAF)
        self.age_delivery(LEAF, "bgp_neighbors", 7 * 86400)
        return self.sent[before:]

    def test_the_message_names_the_neighbor(self):
        warning = ("WARNING", "BGP Neighbor Warning", "leaf-08 gets no prefixes any more from spine-02 (swp2), 103 before. "
                   "The session is up: look at the route filters on both ends")
        self.assertEqual([self.message(GOOD), self.message(LOST), self.message(LOST), self.message(LOST)], [[], [], [warning], []])
        self.assertEqual(self.message(GOOD), [("RECOVERED", "BGP Neighbors Recovered", "All BGP neighbors established")])
        self.message(LOST)
        self.assertEqual(self.message(LOST), [warning])
        self.assertEqual(self.message(LOST, minutes=7 * 1440), [("RECOVERED", "BGP Neighbors Recovered", "All BGP neighbors established. "
                         "After a week no longer counted: no prefixes from spine-02 (swp2), 103 before")])
        # A month later nobody wants to hear of it
        self.message({**LOST, "spine-01": "Active"}, minutes=30 * 1440)
        self.assertEqual(self.message(LOST), [("RECOVERED", "BGP Neighbors Recovered", "All BGP neighbors established")])

    def test_a_warning_that_stands_hides_no_other(self):
        """A leaf with a silent server, and then its two spines."""
        good, server = {**GOOD, "server-7": 1}, {"server-7": 0}
        for _ in range(2):
            self.message(good)
        self.assertEqual([len(self.message({**good, **server})) for _ in range(3)], [0, 1, 0])
        self.message({**LOST, **server})
        [(_severity, _title, text)] = self.message({**LOST, **server})
        self.assertRegex(text, r"^leaf-08 gets no prefixes any more from spine-02 \(swp2\), 103 before; server-7 \(swp4\), 1 before\.")
        self.message({**LOST, **server, "spine-01": 0})
        [(_severity, _title, text)] = self.message({**LOST, **server, "spine-01": 0})
        self.assertRegex(text, r"^leaf-08 gets no prefixes any more from spine-01 \(swp1\), \d+ before; spine-02 \(swp2\)")

    def test_beside_a_neighbor_that_is_down(self):
        self.message({**GOOD, "spine-03": 9})
        self.message({**LOST, "spine-03": 9})
        [(severity, title, text)] = self.message({**LOST, "spine-03": "Active"}, minutes=60)
        self.assertRegex(text, r"^leaf-08 lost spine-03 \(swp4\), down for 60 minutes\. It gets no prefixes any more from spine-02 \(swp2\), 103 before$")


class SummaryTests(faults.Site):
    def test_a_warning_that_stands_hides_no_other(self):
        """Only "none or some" counted: one neighbor that an operator shut, and nothing was said of twenty leaves."""
        def scan(minute, *silent):
            (self.root / "monitor-results/bgp_history.json").write_text(json.dumps({"current_bgp_stats": {leaf: {"neighbors": [
                {"neighbor_name": f"{name}(swp2)", "state": "established", "address_family": "IPv4 Unicast", "prefixes_received": 0, "prefixes_before": 103,
                 "no_prefixes_since": since, "no_prefixes": True}]} for leaf, name, since in silent}}))
            return [line for _minute, _severity, lines in self.scan(minute, stats={"bgp": {"warnings": 1 + len(silent)}}) for line in lines if "BGP" in line]
        self.assertEqual(scan(0), ["[WARNING] BGP: 1 warning-state neighbors"])
        two = [("leaf-02", "server-7", 5), ("leaf-08", "spine-02", 9)]
        self.assertEqual(scan(60, *two[:1]), ["[WARNING] BGP: 2 warning-state neighbors (no prefixes any more: leaf-02 from server-7)"])
        self.assertEqual(scan(120, *two), ["[WARNING] BGP: 3 warning-state neighbors (no prefixes any more: leaf-08 from spine-02, leaf-02 from server-7)"])
        self.assertEqual(scan(180, *two), [])

    def test_the_summary_names_them(self):
        history = lambda count: json.dumps({"current_bgp_stats": {LEAF: {"neighbors": [
            {"neighbor_name": f"spine-0{number}(swp{number})", "state": "established", "address_family": family, "prefixes_received": 0,
             "prefixes_before": 103, "no_prefixes_since": 1, "no_prefixes": number <= count}
            for number in range(1, 6) for family in ("IPv4 Unicast", "L2VPN EVPN")]}}})
        for count, said in ((1, "leaf-08 from spine-01"), (4, "leaf-08 from spine-01, leaf-08 from spine-02, leaf-08 from spine-03 (+1 more)")):
            for path in (self.root / "alert-states").glob("*"):
                path.unlink()
            (self.root / "monitor-results/bgp_history.json").write_text(history(count))
            [(_minute, severity, lines)] = self.scan(0, stats={"bgp": {"warnings": 2 * count}})
            self.assertEqual((severity, [line for line in lines if "BGP" in line]),
                             ("WARNING", [f"[WARNING] BGP: {2 * count} warning-state neighbors (no prefixes any more: {said})"]))


if __name__ == "__main__":
    import unittest
    unittest.main()
