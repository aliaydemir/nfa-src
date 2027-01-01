#!/usr/bin/env python3
"""A BGP drop stands on the Timeline at the time FRR gives for it.

It had the time of the next scan: a session that dropped at 18:52 stood at
19:00:08, minutes away from the log lines of the same drop.
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bgp_analyzer import BGPAnalyzer  # noqa: E402

START = int(time.time()) - 4000


def clock(seconds):
    return "%02d:%02d:%02d" % (seconds // 3600, seconds // 60 % 60, seconds % 60)


class EventTimeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.analyzer = BGPAnalyzer(temporary.name)

    def scan(self, second, sessions, details=True):
        """A collection at that second: {port: (state, for how long, drops so far, last drop how long ago)}."""
        lines, peers, neighbors = [], {}, {}
        for port, (state, age, dropped, reset_age) in sessions.items():
            up = state == "Established"
            lines.append(f"{port:<15} 4 65002 100 100 0 0 0 {clock(age)} {5 if up else state} {5 if up else 0} uplink")
            peers[port] = {"remoteAs": 65002, "state": state, "peerUptime": clock(age), "peerUptimeMsec": age * 1000,
                           "connectionsDropped": dropped, "connectionsEstablished": dropped + up}
            neighbors[port] = {"remoteAs": 65002, "bgpState": state, "lastResetTimerMsecs": reset_age * 1000,
                               "lastResetDueTo": "Hold Timer Expired"}
        self.analyzer.cycle_events.clear()
        self.analyzer.update_bgp_stats(
            "leaf-01",
            "\nIPv4 Unicast Summary:\nBGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0\n\n"
            "Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc\n"
            + "\n".join(lines) + f"\n\nTotal number of neighbors {len(sessions)}\n",
            bgp_json_data=json.dumps({"default": {"ipv4Unicast": {
                "vrfName": "default", "peers": peers, "totalPeers": len(peers)}}}),
            bgp_neighbors_data=json.dumps({"default": {"vrfName": "default", **neighbors}}) if details else None,
            captured_ns=(START + second) * 10 ** 9)
        self.analyzer.current_bgp_stats["leaf-01"]["data_status"] = "current"
        return {event["kind"]: event["ts"] - START for event in self.analyzer.cycle_events}

    UP = ("Established", 90000, 0, 90000)

    def test_a_session_that_dropped_and_is_back(self):
        self.scan(0, {"swp1": self.UP, "swp2": self.UP})
        # Dropped at second 130, up again at 180, read at 600
        self.assertEqual(self.scan(600, {"swp1": ("Established", 420, 1, 470), "swp2": self.UP}),
                         {"bgp-session-flap": 130})
        # The flap itself still counts from the scan that saw it
        self.assertEqual([event["ts"] - START for event in self.analyzer.flap_events["leaf-01"]], [600])

    def test_sessions_that_go_down_and_come_back_later(self):
        fabric = {f"swp{port}": self.UP for port in range(1, 4)}
        # One was down long before
        self.scan(0, {**fabric, "swp9": ("Active", 5000, 3, 5000)})
        self.assertEqual(self.scan(600, {
            **fabric, "swp1": ("Active", 400, 1, 400), "swp2": ("Active", 395, 1, 395),
            "swp9": ("Active", 5600, 3, 5600)}), {"bgp-session-flap": 205, "bgp-neighbors-down": 200})
        self.assertEqual(self.scan(1200, {
            **fabric, "swp1": ("Established", 300, 1, 1000), "swp2": ("Established", 120, 1, 995),
            "swp9": ("Active", 6200, 3, 6200)}), {"bgp-neighbors-recovered": 1080})

    def test_who_went_down_and_who_came_back(self):
        """"down neighbors 0 → 1 (of 4)", and nobody knew which."""
        def told(second, down, ports=5):
            sessions = {f"swp{port}": ("Active", 60, 1, 60) if port in down else self.UP if second < 1000 else ("Established", 30, 1, 90)
                        for port in range(1, ports + 1)}
            self.scan(second, sessions)
            return [event["detail"] for event in self.analyzer.cycle_events if event["kind"].startswith("bgp-neighbors")]

        self.assertEqual(told(0, [5]), [])
        self.assertEqual(told(600, [5, 2]), ["down neighbors 1 → 2 (of 5): swp2"])      # not the one that was down before
        self.assertEqual(told(900, [1, 2, 3, 4, 5]), ["down neighbors 2 → 5 (of 5): swp1, swp3, swp4"])
        self.assertEqual(told(1500, [5]), ["down neighbors 5 → 1 (of 5): swp1, swp2, swp3 (+1 more)"])
        # A new one that never came up, and one that is gone from the configuration
        self.assertEqual(told(2100, [5, 6], ports=6), ["down neighbors 1 → 2 (of 6): swp6"])

    def test_without_the_detail_a_session_that_is_down_tells_the_time_itself(self):
        self.scan(0, {"swp1": self.UP}, details=False)
        self.assertEqual(self.scan(600, {"swp1": ("Active", 90, 1, 0)}, details=False),
                         {"bgp-session-flap": 510, "bgp-neighbors-down": 510})

    def test_a_reset_longer_ago_than_a_day_on_the_releases_that_leave_out_the_days(self):
        hour = 3600
        # NFA was away for 50 hours. The session dropped 47 hours ago and was back after a minute
        for printed in (47 * hour, 23 * hour):
            with self.subTest(printed=printed):
                self.setUp()
                self.scan(0, {"swp1": self.UP})
                told = self.scan(50 * hour, {"swp1": ("Established", 47 * hour - 60, 1, printed)})
                self.assertEqual(told["bgp-session-flap"], 3 * hour)
                (neighbor,) = self.analyzer.current_bgp_stats["leaf-01"]["neighbors"]
                self.assertEqual(neighbor["last_reset_at"] - START, 3 * hour)
        for printed, since, established, age in (
                (600, 5 * 86400, True, 5 * 86400 + 600), (5 * 86400 + 9, 5 * 86400, True, 5 * 86400 + 9),
                (5 * 86400 - 1, 5 * 86400, True, 5 * 86400 - 1), (600, 500, True, 600), (600, None, True, 600),
                (600, 2 * 86400, False, None), (90000, 2 * 86400, False, 90000), (600, 5000, False, 600), (None, 5, True, None)):
            self.assertEqual(self.analyzer.reset_age(printed, since, established), age, (printed, since, established))

    def test_a_session_that_was_never_up_is_no_error(self):
        # FRR gives the reset timer for it as well; its uptime reads as no time at all
        self.scan(0, {"swp1": self.UP, "swp2": ("Idle", 0, 0, 500)})
        self.scan(600, {"swp1": self.UP, "swp2": ("Idle", 0, 0, 1100)})
        neighbors = {row["neighbor_name"]: row for row in self.analyzer.current_bgp_stats["leaf-01"]["neighbors"]}
        self.assertEqual(neighbors["swp2"]["last_reset_at"] - START, -500)

    def test_a_time_outside_the_interval_is_not_believed(self):
        self.scan(0, {"swp1": self.UP})
        # The counter rose, but the last drop FRR tells of is older than the last scan
        self.assertEqual(self.scan(600, {"swp1": ("Established", 90600, 1, 90600)}), {"bgp-session-flap": 600})


if __name__ == "__main__":
    unittest.main()
