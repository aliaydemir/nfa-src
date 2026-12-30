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
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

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

    def scan(self, *families, minutes=10, unread=False, again=False):
        """families: {neighbor: prefixes, or a state} for IPv4 and, if given, for EVPN. Returns who is told, with the number before."""
        self.clock += 60 * minutes
        path = self.results / f"bgp-data/{LEAF}_bgp.txt"
        if not again:
            path.write_text("".join(SUMMARY.format(family=family, count=len(peers), rows="".join(
                f"{name}(swp{number}) 4 65000 100 100 0 0 0 01:00:00 {prefixes} 5 up\n" for number, (name, prefixes) in enumerate(peers.items(), 1)))
                for family, peers in zip(("IPv4 Unicast", "L2VPN EVPN"), families)))
            os.utime(path, (self.clock, self.clock))
        with contextlib.redirect_stdout(io.StringIO()), mock.patch("time.time", lambda: self.clock), \
                mock.patch.object(process_bgp_data, "read_asset_snapshot", return_value=({LEAF: "FAILED" if unread else "OK"}, 1.0, True)), \
                mock.patch.object(process_bgp_data, "asset_snapshot_is_valid", return_value=True), \
                mock.patch.object(process_bgp_data, "asset_snapshot_is_authoritative", return_value=True), \
                mock.patch.object(process_bgp_data, "is_current_collection", return_value=True), \
                mock.patch.object(process_bgp_data, "get_collection_problem", side_effect=lambda *a, **k: unread and "x"):
            self.assertIsNotNone(process_bgp_data.process_bgp_data_files(str(self.results / "bgp-data")))
        self.page = (self.results / "bgp-analysis.html").read_text()
        self.summary = json.loads((self.results / "summary/bgp-summary.json").read_text())
        self.stats = json.loads((self.results / "bgp_history.json").read_text())["current_bgp_stats"][LEAF]
        rows = json.loads((self.results / "export/bgp.json").read_text())["rows"]
        told = {(row["neighbor"].partition("(")[0], row["address_family"].partition(" ")[0]): row["prefixes_before"]
                for row in rows if row["health"] == "WARNING"}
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

    def test_a_session_that_comes_back_empty(self):
        self.scan(GOOD)
        self.scan({**GOOD, "spine-02": "Active"})
        self.assertEqual((self.stats["down_neighbors"], self.stats["warning_neighbors"] + self.stats["critical_neighbors"]), (1, 1))
        self.assertEqual([self.scan(LOST), self.scan(LOST)], [{}, {"spine-02": 103}])
        # Down again: that is told, and no end of the other
        self.scan({**GOOD, "spine-02": "Active"})
        self.assertEqual([detail for _ts, _severity, detail in self.events()], ["no prefixes any more from spine-02(swp2) (103 before)"])

    def test_a_switch_that_was_not_read_in_between(self):
        self.scan(GOOD)
        self.scan(LOST)
        self.scan(LOST, unread=True)
        self.assertEqual(self.scan(LOST), {"spine-02": 103})

    def test_two_address_families_are_one_event(self):
        self.scan(GOOD, GOOD)
        self.scan(LOST, LOST)
        self.assertEqual(self.scan(LOST, LOST), {"spine-02 IPv4": 103, "spine-02 L2VPN": 103})
        self.assertEqual(self.scan(GOOD, LOST), {"spine-02 L2VPN": 103})
        self.assertEqual([detail for _ts, _severity, detail in self.events()],
                         ["no prefixes any more from spine-02(swp2) (103 before)", "prefixes again from spine-02(swp2) (103)"])

    def test_after_a_week_that_is_how_it_is(self):
        """A cluster took its last service off, and the session with its node stays."""
        self.scan(GOOD)
        self.scan(LOST)
        self.assertEqual(self.scan(LOST, minutes=6 * 1440), {"spine-02": 103})
        self.assertEqual([self.scan(LOST, minutes=1441), self.scan(LOST)], [{}, {}])
        self.assertIn('"prefixes_before": 103', self.page)      # the panel of the row has it all the same
        self.scan(GOOD)
        self.assertEqual([self.scan(LOST), self.scan(LOST)], [{}, {"spine-02": 103}])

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
        self.assertEqual(self.message(LOST, minutes=8 * 1440), [("RECOVERED", "BGP Neighbors Recovered", "All BGP neighbors established. "
                         "After a week no longer counted: no prefixes from spine-02 (swp2), 103 before")])

    def test_beside_a_neighbor_that_is_down(self):
        self.message({**GOOD, "spine-03": 9})
        self.message({**LOST, "spine-03": 9})
        [(severity, title, text)] = self.message({**LOST, "spine-03": "Active"}, minutes=60)
        self.assertRegex(text, r"^leaf-08 lost spine-03 \(swp4\), down for 60 minutes\. It gets no prefixes any more from spine-02 \(swp2\), 103 before$")


class SummaryTests(faults.Site):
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
