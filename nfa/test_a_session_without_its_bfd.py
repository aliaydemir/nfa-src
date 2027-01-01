#!/usr/bin/env python3
"""A BGP session that came back without its BFD was one green row among hundreds.

A firewall rule dropped the packets of BFD on one uplink. bgpd ended the session, it came back
without BFD, and when the cable really broke its traffic was lost for the whole hold time. Only the
details of the row knew. It is a warning when a second scan sees it, with the neighbor by its name.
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
from test_bgp_timers_and_last_reset import detail, peer  # noqa: E402

SUMMARY = """
IPv4 Unicast Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
{rows}
Total number of neighbors {count}
"""
LEAF = "leaf-08"
GOOD = {"spine-01": "Up", "spine-02": "Up", "firewall": None}
LOST = {**GOOD, "spine-02": "Down"}


class BfdTests(rules.AlertSite):
    def setUp(self):
        super().setUp()
        self.results = self.root / "monitor-results"
        for folder in ("bgp-data", "evpn-data"):
            (self.results / folder).mkdir()
        self.start = self.clock = 1_750_000_000

    def scan(self, peers, minutes=10, unread=False, again=False, epoch=True, reset="Hold Timer Expired"):
        """peers: {neighbor: "Up" or "Down", None for one without BFD, "Active" for a session that is down}. Returns who is a warning.
        The spines are switches of the inventory. *epoch*: what FRR says of the time, from version 10 on; it went down 200 seconds ago."""
        self.clock += 60 * minutes
        path = self.results / f"bgp-data/{LEAF}_bgp.txt"
        if not again:
            entries = {}
            for port, (name, bfd) in enumerate(peers.items(), 1):
                entry = entries[f"swp{port}"] = peer(hostname=name, hold=9, bfd=bfd if bfd in ("Up", "Down") else False, reset=reset, state="Active" if bfd == "Active" else "Established")
                if "peerBfdInfo" in entry:
                    entry["peerBfdInfo"].pop("bfdLastUpdateEpoch", None)
                    if epoch:
                        entry["peerBfdInfo"]["bfdLastUpdateEpoch"] = self.clock - 200
            path.write_text(SUMMARY.format(count=len(peers), rows="".join(
                f"{name}(swp{port}) 4 65002 100 100 0 0 0 01:00:00 {'Active' if bfd == 'Active' else 5} 5 up\n" for port, (name, bfd) in enumerate(peers.items(), 1)))
                + "===BGP_NEIGHBORS_START===\n" + detail({"default": entries}) + "===BGP_NEIGHBORS_END===\n")
            os.utime(path, (self.clock, self.clock))
        with contextlib.redirect_stdout(io.StringIO()), mock.patch("time.time", lambda: self.clock), \
                mock.patch.object(process_bgp_data, "read_asset_snapshot", return_value=({LEAF: "FAILED" if unread else "OK", "spine-01": "OK", "Spine-02.dc1": "OK"}, 1.0, True)), \
                mock.patch.object(process_bgp_data, "asset_snapshot_is_valid", return_value=True), \
                mock.patch.object(process_bgp_data, "asset_snapshot_is_authoritative", return_value=True), \
                mock.patch.object(process_bgp_data, "is_current_collection", return_value=True), \
                mock.patch.object(process_bgp_data, "get_collection_problem", side_effect=lambda *a, **k: unread and "x"):
            self.assertIsNotNone(process_bgp_data.process_bgp_data_files(str(self.results / "bgp-data")))
        self.page = (self.results / "bgp-analysis.html").read_text()
        self.stats = json.loads((self.results / "bgp_history.json").read_text())["current_bgp_stats"][LEAF]
        told = [row["neighbor"].partition("(")[0] for row in json.loads((self.results / "export/bgp.json").read_text())["rows"] if row["health"] == "WARNING"]
        if not unread:
            badge = r'<td><span class="[^"]*">ESTABLISHED</span> <span class="badge badge-orange" title="The session is up without its BFD: [^"]* of 9 seconds only">BFD DOWN</span></td>'
            self.assertEqual([len(told)] * 2, [len(re.findall(badge, self.page)), self.page.count("The session is up, but its BFD is down: a dead neighbor is noticed after the hold time of 9 seconds only")])
        return told

    def events(self):
        return [(event["ts"] - self.start, event["severity"], event["detail"]) for event in sorted(
            json.loads((self.results / "events/bgp.json").read_text())["events"], key=lambda event: event["ts"]) if "-bfd-" in event["kind"]]

    def test_told_when_a_second_scan_sees_it(self):
        self.assertEqual([self.scan(GOOD), self.scan(LOST), self.scan(LOST), self.scan(LOST), self.scan(GOOD)], [[], [], ["spine-02"], ["spine-02"], []])
        # Since when: as FRR says it in the scan that tells it
        self.assertEqual(self.events(), [(1600, "warning", "the session is up, and BFD is down with spine-02(swp2)"), (3000, "info", "BFD is up again with spine-02(swp2)")])
        self.assertNotIn("bfd_d", json.dumps(self.stats["neighbors"]))

    def test_an_frr_that_does_not_say_since_when(self):
        for peers in (GOOD, LOST, LOST, GOOD):
            self.scan(peers, epoch=False)
        self.assertEqual([(when, severity) for when, severity, _text in self.events()], [(1200, "warning"), (2400, "info")])        # the first scan that saw it

    def test_one_scan_is_nothing_and_one_reading_is_one_scan(self):
        for peers in (GOOD, LOST, GOOD, LOST, GOOD):
            self.assertEqual(self.scan(peers), [])
        self.assertEqual([self.scan(LOST), self.scan(LOST, again=True, minutes=1), self.scan(LOST, minutes=1)], [[]] * 3)
        self.assertEqual(self.events(), [])
        self.assertEqual(self.scan(LOST), ["spine-02"])

    def test_two_scans_in_a_row(self):
        self.scan(GOOD)
        self.scan(LOST)
        self.scan(LOST, unread=True)
        self.assertEqual([self.scan(LOST), self.scan(LOST)], [[], ["spine-02"]])
        # What was told stays told while nobody knows better
        self.scan(LOST, unread=True)
        self.assertEqual(self.scan(LOST), ["spine-02"])
        self.assertEqual(len(self.events()), 1)

    def test_a_session_that_drops_in_between(self):
        """The cable broke after all. The end is told when BFD is there again, and not before."""
        for peers in (GOOD, LOST, LOST, {**GOOD, "spine-02": "Active"}, LOST, LOST):
            self.scan(peers)
        self.assertEqual(len(self.events()), 1)
        self.scan(GOOD)
        self.assertEqual([severity for _ts, severity, _text in self.events()], ["warning", "info"])

    def test_who_never_had_it(self):
        """A server or a firewall that does not speak BFD, in a peer group that has it: nobody lost anything."""
        never = {"spine-01": "Up", "server-7": "Down"}
        self.assertEqual([self.scan(never) for _ in range(4)], [[]] * 4)
        self.assertIn('"bfd_lost": "down"', self.page)      # the details of the row say it all the same
        # It had it once, and NFA saw that or the last reset says so
        self.scan({**never, "server-7": "Up"})
        self.assertEqual([self.scan(never), self.scan(never)], [[], ["server-7"]])
        for path in (self.results / "bgp_history.json", self.results / "events/bgp.json"):
            path.unlink()
        self.assertEqual([self.scan(never, reset="BFD down received", epoch=False) for _ in range(2)], [[], ["server-7"]])
        self.assertEqual(self.events(), [])     # since when it is so nobody knows

    def test_another_server_at_the_port(self):
        """The one before had BFD, this one never did. The port was without any for a scan."""
        self.scan({"spine-01": "Up", "server-7": "Up"})
        self.scan({"spine-01": "Up"})
        self.assertEqual([self.scan({"spine-01": "Up", "server-9": "Down"}) for _ in range(3)], [[]] * 3)
        self.assertEqual([self.scan({"spine-01": "Up", "server-9": "Up"}), *(self.scan({"spine-01": "Up", "server-9": "Down"}) for _ in range(2))], [[], [], ["server-9"]])

    def test_a_server_that_is_without_it_for_a_week(self):
        """Somebody has installed it anew and did not want BFD. Between two switches it stays a warning."""
        gone = {"spine-01": "Down", "server-7": "Down"}
        self.scan({"spine-01": "Up", "server-7": "Up"}, epoch=False)
        self.assertEqual([self.scan(gone, epoch=False) for _ in range(2)], [[], ["spine-01", "server-7"]])
        self.assertEqual(self.scan(gone, epoch=False, minutes=6 * 1440), ["spine-01", "server-7"])
        self.assertEqual(self.scan(gone, epoch=False, minutes=1440), ["spine-01"])
        # It has BFD again, and loses it
        self.scan({"spine-01": "Down", "server-7": "Up"}, epoch=False)
        self.assertEqual([self.scan(gone, epoch=False) for _ in range(2)], [["spine-01"], ["spine-01", "server-7"]])

    def test_between_two_switches_it_is_one_from_the_first_look_on(self):
        self.assertEqual([self.scan(LOST), self.scan(LOST)], [[], ["spine-02"]])
        self.assertEqual(self.events(), [(1000, "warning", "the session is up, and BFD is down with spine-02(swp2)")])

    def test_a_rule_that_takes_it_from_all_uplinks_is_one_event(self):
        good = {f"spine-0{number}": "Up" for number in range(1, 6)}
        self.scan(good)
        self.scan(dict.fromkeys(good, "Down"))
        self.assertEqual(len(self.scan(dict.fromkeys(good, "Down"))), 5)
        self.assertEqual([text for _ts, _severity, text in self.events()], ["the session is up, and BFD is down with spine-01(swp1), spine-02(swp2), spine-03(swp3) (+2 more)"])

    def test_nobody_configured_it_any_more(self):
        for peers in (GOOD, LOST, LOST):
            self.scan(peers)
        self.assertEqual([self.scan({**GOOD, "spine-02": None}) for _ in range(2)], [[], []])

    def test_the_timeline_has_a_name_for_both(self):
        page = (Path(__file__).resolve().parent.parent / "html/timeline.html").read_text()
        for kind in ("'bgp-bfd-down': '", "'bgp-bfd-up': '"):
            self.assertIn(kind, page)

    # ── the messages ────────────────────────────────────────────────────────
    def message(self, peers, **more):
        self.scan(peers, **more)
        checker = self.alerts()
        checker.send_notification = lambda title, message, severity, device, alert_type="": (
            self.sent.append((severity, title, message)) if "BGP Neighbor" in title else None) or True
        before = len(self.sent)
        with mock.patch("time.time", lambda: self.clock):
            checker.check_network_alerts(LEAF)
        self.age_delivery(LEAF, "bgp_neighbors", 7 * 86400)
        return self.sent[before:]

    def test_the_message_names_the_neighbor(self):
        warning = ("WARNING", "BGP Neighbor Warning", "leaf-08 has lost BFD with spine-02 (swp2). The session is up, but a dead neighbor is noticed after the hold time of 9 seconds only: "
                   "look at what drops the packets of BFD between the two")
        self.assertEqual([self.message(GOOD), self.message(LOST), self.message(LOST), self.message(LOST)], [[], [], [warning], []])
        self.assertEqual(self.message(GOOD), [("RECOVERED", "BGP Neighbors Recovered", "All BGP neighbors established")])

    def test_an_end_that_does_not_have_it_configured(self):
        """Nothing drops a packet there."""
        self.scan(LOST)
        self.scan(LOST)
        checker, theirs = self.alerts(), {"neighbor_name": f"{LEAF}(swp8)", "state": "established", "peer_hostname": LEAF}
        for bfd, said in (({}, "leaf-08 has no BFD with spine-02 (swp2): the other end does not have it configured. The session is up, but a dead neighbor is noticed after the hold time of 9 seconds only"),
                          ({"bfd": True, "bfd_state": "down"}, "leaf-08 has lost BFD with spine-02 (swp2). The session is up, but a dead neighbor is noticed after the hold time of 9 seconds only: look at what drops the packets of BFD between the two")):
            checker._bgp_current_stats = {LEAF: self.stats, "spine-02": {"neighbors": [{**theirs, **bfd}]}}
            self.assertEqual(checker._bgp_neighbors_text(LEAF, "WARNING"), said)

    def test_a_second_one_beside_it_is_told(self):
        both = {**LOST, "spine-01": "Down"}
        self.assertEqual([len(self.message(peers)) for peers in (GOOD, LOST, LOST, both, both, both)], [0, 0, 1, 0, 1, 0])
        self.assertRegex(self.sent[-1][2], r"^leaf-08 has lost BFD with spine-01 \(swp1\); spine-02 \(swp2\)\. ")

    def test_beside_a_neighbor_that_is_down(self):
        for peers in (GOOD, LOST, LOST):
            self.message(peers)
        [(severity, _title, text)] = self.message({**LOST, "spine-01": "Active"}, minutes=60)
        self.assertRegex(text, r"^leaf-08 lost spine-01 \(swp1\), down for \d+ minutes\. BFD is down with spine-02 \(swp2\)$")


class SummaryTests(faults.Site):
    def test_the_summary_names_them(self):
        def scan(minute, *without):
            (self.root / "monitor-results/bgp_history.json").write_text(json.dumps({"current_bgp_stats": {leaf: {"neighbors": [
                {"neighbor_name": f"{name}(swp2)", "state": "established", "address_family": family, "prefixes_received": 9, "bfd_down": True, "bfd_since": since}
                for family in ("IPv4 Unicast", "L2VPN EVPN")]} for leaf, name, since in without}}))
            return [line for _minute, _severity, lines in self.scan(minute, stats={"bgp": {"warnings": 1 + 2 * len(without)}}) for line in lines if "BGP" in line]
        self.assertEqual(scan(0), ["[WARNING] BGP: 1 warning-state neighbors"])
        two = [("leaf-02", "spine-01", 5), ("leaf-08", "spine-02", 9)]
        self.assertEqual(scan(60, *two[:1]), ["[WARNING] BGP: 3 warning-state neighbors (BFD down: leaf-02 with spine-01)"])
        self.assertEqual(scan(120, *two), ["[WARNING] BGP: 5 warning-state neighbors (BFD down: leaf-02 with spine-01, leaf-08 with spine-02)"])
        self.assertEqual(scan(180, *two), [])


if __name__ == "__main__":
    import unittest
    unittest.main()
