#!/usr/bin/env python3
"""BGP session flap detection (counter deltas + uptime fallback).

A session that drops and re-establishes BETWEEN 10-minute samples looks
Established at both reads; only the monotonic connectionsDropped counter
(or, on counterless FRR builds, an uptime regression) makes it visible.
The flap sidecar keys in bgp_history.json must stay slim: 3 ints per peer
baseline, sparse events only, and counters-only history snapshots.
"""

import json
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(SCRIPT_DIR.parent / "html"))

import ai_correlate
import check_alerts
import process_bgp_data
from bgp_analyzer import BGPAnalyzer

ESTABLISHED_SUMMARY = """
IPv4 Unicast Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
swp1            4      65002     100     100        0    0    0 01:02:03            5        5 leaf01
"""

DOWN_SUMMARY = """
IPv4 Unicast Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
swp1            4      65002     100     100        0    0    0    never       Active        0 leaf01
"""


def summary_json(state="Established", uptime="01:02:03", uptime_msec=3723000,
                 dropped=None, established=None, vrf="default", peer="swp1",
                 msg_rcvd=None):
    entry = {
        "remoteAs": 65002,
        "state": state,
        "peerUptime": uptime,
        "peerUptimeMsec": uptime_msec,
    }
    if dropped is not None:
        entry["connectionsDropped"] = dropped
    if established is not None:
        entry["connectionsEstablished"] = established
    if msg_rcvd is not None:
        entry["msgRcvd"] = msg_rcvd
    return json.dumps({
        vrf: {
            "ipv4Unicast": {
                "routerId": "10.0.0.1",
                "as": 65001,
                "vrfName": vrf,
                "peers": {peer: entry},
                "totalPeers": 1,
            },
        },
    })


class SplitBgpSectionsTests(unittest.TestCase):
    def test_pre_upgrade_raw_file_has_no_json(self):
        summary, json_text = process_bgp_data.split_bgp_sections(
            ESTABLISHED_SUMMARY)
        self.assertEqual(ESTABLISHED_SUMMARY, summary)
        self.assertIsNone(json_text)

    def test_json_sub_section_is_split_out_of_the_summary(self):
        raw = (
            ESTABLISHED_SUMMARY
            + "===BGP_JSON_START===\n"
            + summary_json(dropped=0, established=1) + "\n"
            + "===BGP_JSON_END===\n"
        )
        summary, json_text = process_bgp_data.split_bgp_sections(raw)
        self.assertNotIn("===BGP_JSON_START===", summary)
        self.assertNotIn("connectionsDropped", summary)
        self.assertIn("swp1            4", summary)
        self.assertEqual(0, json.loads(json_text)["default"]["ipv4Unicast"]
                         ["peers"]["swp1"]["connectionsDropped"])

    def test_error_marker_and_empty_section_yield_none(self):
        for body in ("__NFA_BGP_JSON_ERROR__\n", ""):
            raw = (
                ESTABLISHED_SUMMARY
                + "===BGP_JSON_START===\n" + body + "===BGP_JSON_END===\n"
            )
            summary, json_text = process_bgp_data.split_bgp_sections(raw)
            self.assertIsNone(json_text)
            self.assertIn("swp1            4", summary)


class BgpFlapDetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.analyzer = BGPAnalyzer(self.tmp.name)

    def test_flapping_established_peer_cannot_clear_another_peers_outage(self):
        site = Path(self.tmp.name)
        (site / "notifications.yaml").write_text(
            "notifications: {enabled: true}\nthresholds: {network: {bgp_flaps_critical: 3}}\n"
        )
        analyzer = BGPAnalyzer(str(site / "monitor-results"))
        for drops, age in ((0, "00:25:00"), (3, "01:05:00")):
            report = ESTABLISHED_SUMMARY + (
                f"swp2 4 65003 100 100 0 0 0 {age} Idle 0 leaf02\n"
            )
            data = json.loads(summary_json(dropped=drops, established=drops + 1))
            af = data["default"]["ipv4Unicast"]
            af["peers"]["swp2"] = {
                "remoteAs": 65003, "state": "Idle", "peerUptime": age,
                "connectionsDropped": 1, "connectionsEstablished": 0,
            }
            af["totalPeers"] = 2
            analyzer.update_bgp_stats("tor-a", report, bgp_json_data=json.dumps(data))
            analyzer.save_bgp_history()
            stats = analyzer.current_bgp_stats["tor-a"]
            self.assertEqual(stats["critical_neighbors"], 1)
            self.assertEqual(stats["flap_only_warnings"], int(drops > 0))
            alerts = check_alerts.NFAAlerts(site)
            self.assertEqual(alerts.get_device_bgp_status("tor-a"), "critical")

    def test_text_only_and_baseline_only_do_not_confirm_counter_recovery(self):
        site = Path(self.tmp.name)
        (site / "notifications.yaml").write_text(
            "notifications: {enabled: true, slack: {enabled: true}}\n")
        a = BGPAnalyzer(str(site / "monitor-results"))
        start = int(time.time())
        def poll(minute, drops=None, messages=None):
            with mock.patch("time.time", return_value=start + minute * 60):
                doc = None if drops is None else summary_json(
                    dropped=drops, established=drops+1, msg_rcvd=messages)
                a.update_bgp_stats("leaf", ESTABLISHED_SUMMARY, bgp_json_data=doc)
                a.save_bgp_history()
                checker = check_alerts.NFAAlerts(site)
                return (checker.get_device_bgp_flap_counts("leaf"),
                        checker.get_device_bgp_update_storms("leaf"))

        self.assertEqual(poll(0, 0, 100), (None, None))
        self.assertTrue(poll(10, 3, 5000)[0])
        poll(20, 3, 5010)
        self.assertTrue(poll(30, 3, 25000)[1])
        self.assertEqual(poll(80), (None, {"default/swp1": 1998.0}))
        self.assertEqual(poll(100), (None, None))
        self.assertEqual(poll(110, 3), ({}, None))
        self.assertEqual(poll(120, 3, 25100), ({}, None))
        self.assertEqual(poll(130, 3, 25110), ({}, None))
        self.assertEqual(poll(140, 3, 25120), ({}, {}))

    def test_counter_delta_records_flap_event_and_anomaly(self):
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=0, established=1))
        # First sight establishes the baseline without any flap.
        self.assertNotIn("tor-a", self.analyzer.flap_events)
        self.assertEqual(
            {"dropped": 0, "established": 1},
            {key: value for key, value in
             self.analyzer.flap_baselines["tor-a"]["default|swp1"].items()
             if key != "ts"},
        )

        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=2, established=3))
        (event,) = self.analyzer.flap_events["tor-a"]
        self.assertEqual(2, event["count"])
        self.assertEqual("default", event["vrf"])
        self.assertEqual("swp1", event["neighbor"])
        self.assertNotIn("estimated", event)

        neighbor = self.analyzer.current_bgp_stats["tor-a"]["neighbors"][0]
        self.assertEqual(2, neighbor["flaps_24h"])
        self.assertFalse(neighbor["flaps_estimated"])
        self.assertEqual(
            2, self.analyzer.bgp_history["tor-a"][-1]["flap_count"])

        anomalies = [a for a in self.analyzer.detect_bgp_anomalies()
                     if a["type"] == "BGP_SESSION_FLAPS"]
        (anomaly,) = anomalies
        self.assertEqual("tor-a", anomaly["device"])
        self.assertEqual("swp1", anomaly["neighbor"])
        self.assertEqual("default", anomaly["details"]["vrf"])
        self.assertEqual(2, anomaly["details"]["count"])
        # Default thresholds: warning at 1/h, critical at 3/h.
        self.assertEqual("warning", anomaly["severity"])

        timeline = [e for e in self.analyzer.cycle_events
                    if e["kind"] == "bgp-session-flap"]
        (timeline_event,) = timeline
        self.assertEqual("tor-a", timeline_event["device"])
        self.assertIn("BGP session flap: tor-a vrf default swp1 (2 drops)",
                      timeline_event["detail"])

    def test_same_capture_correction_replaces_delta_and_counter_baseline(self):
        start = int(time.time()) - 4500

        def poll(offset, count):
            analyzer = BGPAnalyzer(self.tmp.name)
            analyzer.update_bgp_stats(
                "leaf", ESTABLISHED_SUMMARY, collection_id=str(offset),
                captured_ns=(start + offset) * 10**9,
                bgp_json_data=summary_json(dropped=count, established=count + 1))
            analyzer.save_bgp_history()
            return [entry["flap_count"] for entry in analyzer.bgp_history["leaf"]]

        self.assertEqual(poll(0, 0), [0])
        self.assertEqual(poll(600, 3), [0, 3])
        self.assertEqual(poll(600, 3), [0, 3])
        self.assertEqual(poll(600, 0), [0, 0])
        self.assertEqual(poll(1200, 3), [0, 0, 3])
        analyzer = BGPAnalyzer(self.tmp.name)
        self.assertEqual(analyzer.neighbor_flap_stats(
            "leaf", "default", "swp1", now=start + 4500, window_seconds=3600), (3, False))
        self.assertEqual([e["ts"] for e in analyzer.flap_events["leaf"]], [start + 1200])

    def test_counter_delta_at_critical_threshold(self):
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=0, established=1))
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=3, established=4))
        (anomaly,) = [a for a in self.analyzer.detect_bgp_anomalies()
                      if a["type"] == "BGP_SESSION_FLAPS"]
        self.assertEqual("critical", anomaly["severity"])

    def test_a_session_that_stays_down_did_not_come_back(self):
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY, bgp_json_data=summary_json(dropped=0, established=1))
        for text, state, back in ((DOWN_SUMMARY, "Active", False), (ESTABLISHED_SUMMARY, "Established", True)):
            with self.subTest(state=state):
                self.analyzer.update_bgp_stats(
                    "tor-a", text, bgp_json_data=summary_json(state=state, dropped=1, established=1 + back))
                # The page shows the name of the peer beside its address or port.
                self.analyzer.current_bgp_stats["tor-a"]["neighbors"][0]["neighbor_name"] = "spine-1(swp1)"
                (flap,) = [a for a in self.analyzer.detect_bgp_anomalies() if a["type"] == "BGP_SESSION_FLAPS"]
                self.assertEqual("re-established" in flap["action"], back, flap["action"])
        # A neighbor that was removed after it had flapped is in no state at all.
        self.analyzer.current_bgp_stats["tor-a"]["neighbors"] = []
        (flap,) = [a for a in self.analyzer.detect_bgp_anomalies() if a["type"] == "BGP_SESSION_FLAPS"]
        self.assertNotIn("re-established", flap["action"])

    def test_long_gap_before_a_stable_session_is_daily_history_only(self):
        site = Path(self.tmp.name)
        (site / "notifications.yaml").write_text("notifications: {enabled: true}\n")
        analyzer = BGPAnalyzer(str(site / "monitor-results"))
        start = int(time.time()) - 3 * 3600
        analyzer.update_bgp_flap_stats("leaf", summary_json(dropped=0), now=start)
        analyzer.update_bgp_stats(
            "leaf", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=3, uptime="02:00:00", uptime_msec=7200000))
        analyzer.save_bgp_history()
        peer, = analyzer.current_bgp_stats["leaf"]["neighbors"]
        self.assertEqual((peer["flaps_24h"], peer["flaps_1h"]), (3, 0))
        self.assertFalse(any(row["type"] == "BGP_SESSION_FLAPS"
                             for row in analyzer.detect_bgp_anomalies()))
        alerts = check_alerts.NFAAlerts(site)
        self.assertEqual(alerts.get_device_bgp_flap_counts("leaf"), {})
        self.assertEqual(alerts.get_device_bgp_flap_counts("leaf", 86400), {"default/swp1": 3})

    def test_counter_reset_rebaselines_without_flap(self):
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=5, established=6))
        # FRR restart / clear bgp: dropped decreases -> re-baseline only.
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=1, established=1))
        self.assertNotIn("tor-a", self.analyzer.flap_events)
        self.assertEqual(
            1, self.analyzer.flap_baselines["tor-a"]["default|swp1"]["dropped"])
        self.assertEqual(
            0, self.analyzer.bgp_history["tor-a"][-1]["flap_count"])

        # The rebased counter keeps working for real flaps afterwards.
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=2, established=2))
        (event,) = self.analyzer.flap_events["tor-a"]
        self.assertEqual(1, event["count"])

    def test_uptime_fallback_records_estimated_flap(self):
        # Counterless FRR build: no connections* fields in the JSON.
        baseline_time = time.time() - 600
        self.analyzer.update_bgp_flap_stats(
            "tor-a",
            summary_json(uptime="02:00:00", uptime_msec=7200000),
            now=baseline_time)
        self.assertNotIn("dropped",
                         self.analyzer.flap_baselines["tor-a"]["default|swp1"])

        # Established at both samples, but uptime (120s) is far shorter than
        # the elapsed 600s poll interval: at least one reset happened.
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(uptime="00:02:00", uptime_msec=120000))
        (event,) = self.analyzer.flap_events["tor-a"]
        self.assertEqual(1, event["count"])
        self.assertTrue(event["estimated"])
        neighbor = self.analyzer.current_bgp_stats["tor-a"]["neighbors"][0]
        self.assertEqual(1, neighbor["flaps_24h"])
        self.assertTrue(neighbor["flaps_estimated"])

    def test_uptime_fallback_skew_margin_prevents_false_flap(self):
        baseline_time = time.time() - 600
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(uptime="02:00:00", uptime_msec=7200000),
            now=baseline_time)
        # Uptime within (elapsed - 60s skew margin): not a reset.
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(uptime="00:09:30", uptime_msec=570000))
        self.assertNotIn("tor-a", self.analyzer.flap_events)

    def test_admin_down_and_never_established_are_skipped(self):
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=0, established=1))
        # Admin shutdown increments dropped, but admin actions are not flaps:
        # the baseline advances silently.
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(
                state="Idle (Admin)", uptime="never", uptime_msec=0,
                dropped=1, established=1))
        self.assertNotIn("tor-a", self.analyzer.flap_events)
        # Re-enable: no delta against the silently advanced baseline.
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=1, established=2))
        self.assertNotIn("tor-a", self.analyzer.flap_events)

        # A peer that never established cannot flap.
        for _ in range(2):
            self.analyzer.update_bgp_stats(
                "tor-b", ESTABLISHED_SUMMARY,
                bgp_json_data=summary_json(
                    state="Active", uptime="never", uptime_msec=0,
                    dropped=0, established=0))
        self.assertNotIn("tor-b", self.analyzer.flap_events)

    def test_first_run_new_peer_and_absent_json_do_not_flap(self):
        # Rolling upgrade: raw file without the JSON section.
        self.analyzer.update_bgp_stats("tor-a", ESTABLISHED_SUMMARY)
        self.assertNotIn("tor-a", self.analyzer.flap_events)
        self.assertNotIn("tor-a", self.analyzer.flap_baselines)

        # First JSON sighting of a peer only records the baseline, even with
        # a non-zero lifetime drop counter.
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=7, established=8))
        self.assertNotIn("tor-a", self.analyzer.flap_events)

        # A later cycle without JSON must not advance the baseline.
        before = dict(self.analyzer.flap_baselines["tor-a"]["default|swp1"])
        self.analyzer.update_bgp_stats("tor-a", ESTABLISHED_SUMMARY)
        self.assertEqual(
            before, self.analyzer.flap_baselines["tor-a"]["default|swp1"])

    def test_disappeared_peer_baselines_are_pruned(self):
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=0, established=1))
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY.replace("swp1", "swp9"),
            bgp_json_data=summary_json(dropped=0, established=1, peer="swp9"))
        self.assertEqual(["default|swp9"],
                         list(self.analyzer.flap_baselines["tor-a"]))

    def test_retirement_requires_distinct_samples_and_survives_skipped_alert(self):
        def poll(generation, text, doc):
            self.analyzer.update_bgp_stats(
                "leaf", text + "Total number of neighbors 1\n",
                bgp_json_data=doc, collection_id=generation)
            return self.analyzer.current_bgp_stats["leaf"]

        poll("a", DOWN_SUMMARY, summary_json(state="Active"))
        other = ESTABLISHED_SUMMARY.replace("swp1", "swp2"), summary_json(peer="swp2")
        for _ in range(2):
            self.assertTrue(poll("b", *other)["unresolved_neighbors"])
        self.assertEqual(poll("c", *other)["retired_down_neighbors"], 1)
        saved = poll("d", *other)
        self.assertTrue(saved["removed_sessions"])
        self.assertEqual(saved["retired_down_neighbors"], 0)
        restored = poll("e", ESTABLISHED_SUMMARY, summary_json())
        self.assertFalse(restored["removed_sessions"])

    def test_missing_down_neighbor_is_not_a_recovery(self):
        def poll(text, doc):
            self.analyzer.cycle_events.clear()
            self.analyzer.update_bgp_stats(
                "leaf", text + "Total number of neighbors 1\n", bgp_json_data=doc)
            return [e['kind'] for e in self.analyzer.cycle_events]

        down = summary_json(state="Active")
        other = ESTABLISHED_SUMMARY.replace("swp1", "swp2")
        poll(DOWN_SUMMARY, down)
        original = self.analyzer.current_bgp_stats["leaf"]["neighbors"][0]["down_since"]
        self.assertEqual(poll(other, down), [])
        self.assertEqual(poll(ESTABLISHED_SUMMARY, down), [])
        self.assertEqual(poll(DOWN_SUMMARY, down), [])
        self.assertEqual(self.analyzer.current_bgp_stats["leaf"]["neighbors"][0]["down_since"],
                         original)
        self.assertEqual(poll(ESTABLISHED_SUMMARY, summary_json()), ["bgp-neighbors-recovered"])
        poll(DOWN_SUMMARY, down)
        self.assertEqual(poll(other, summary_json(peer="swp2")), [])
        self.assertEqual(poll(other, summary_json(peer="swp2")), ["bgp-neighbors-removed"])
        self.assertFalse(self.analyzer.current_bgp_stats["leaf"]["unresolved_neighbors"])

    def test_inconsistent_json_keeps_readable_down_peer_and_blocks_recovery(self):
        poll = self.analyzer.update_bgp_stats
        poll("leaf", DOWN_SUMMARY, bgp_json_data=summary_json(state="Active"))
        doc = json.loads(summary_json())
        af = doc["default"]["ipv4Unicast"]
        af["totalPeers"] = 3
        extra = json.loads(summary_json(peer="swp2", state="Active"))
        af["peers"].update(extra["default"]["ipv4Unicast"]["peers"])
        poll("leaf", ESTABLISHED_SUMMARY, bgp_json_data=json.dumps(doc))
        stats = self.analyzer.current_bgp_stats["leaf"]
        self.assertFalse(stats["neighbor_inventory_complete"])
        self.assertEqual({n["neighbor_name"] for n in stats["unresolved_neighbors"]},
                         {"swp1", "swp2"})
        self.assertFalse(self.analyzer.cycle_events)
        poll("leaf", ESTABLISHED_SUMMARY, bgp_json_data=summary_json())
        self.assertEqual([e["kind"] for e in self.analyzer.cycle_events],
                         ["bgp-neighbors-recovered"])

    def test_inventory_confirmation_needs_two_matching_complete_polls(self):
        def poll(peer, json_peer, count=1):
            self.analyzer.update_bgp_stats(
                "leaf", ESTABLISHED_SUMMARY.replace("swp1", peer)
                + f"Total number of neighbors {count}\n",
                bgp_json_data=summary_json(peer=json_peer, dropped=0))
            return self.analyzer.current_bgp_stats["leaf"]["inventory_confirmed"]

        self.assertFalse(poll("swp1", "swp1"))
        self.assertFalse(poll("swp2", "swp2"))
        self.assertFalse(poll("swp2", "swp1"))
        self.assertFalse(poll("swp2", "swp2"))
        self.assertFalse(poll("swp2", "swp2", count=2))
        self.assertFalse(poll("swp2", "swp2"))
        self.assertTrue(poll("swp2", "swp2"))

    def test_equal_subsecond_phases_preserve_exact_message_rate_thresholds(self):
        for limit, severity in ((30, "warning"), (120, "critical")):
            for counter in (0, None):
                host = f"tor-{limit}-{counter}"
                for minute, value in ((0, 100), (10, 110), (20, 120 + 10 * limit)):
                    self.analyzer.update_bgp_flap_stats(
                        host, summary_json(dropped=counter, msg_rcvd=value),
                        now=1000.9 + 60 * minute)
                event, = self.analyzer.update_storms[host]
                self.assertEqual((event["above_quiet"], event["severity"]), (limit, severity))

    def test_fractional_quiet_rate_at_exact_storm_boundary(self):
        for quiet, limit, severity in ((23, 30, "warning"), (82, 120, "critical")):
            for offset in (-1, 0, 1):
                host = f"tor-{limit}-{offset}"
                for minute, value in ((0, 100), (10, 100 + quiet),
                                      (20, 100 + 2 * quiet + 10 * limit + offset)):
                    self.analyzer.update_bgp_flap_stats(
                        host, summary_json(dropped=0, msg_rcvd=value),
                        now=1000 + 60 * minute)
                events = self.analyzer.update_storms.get(host, [])
                if offset < 0 and limit == 30:
                    self.assertFalse(events)
                else:
                    self.assertEqual(events[0]["severity"], "warning" if offset < 0 else severity)
                    self.assertAlmostEqual(events[0]["above_quiet"], limit + offset / 10)

    def test_zero_neighbor_message_needs_matching_json_twice(self):
        empty = json.loads(summary_json())
        empty["default"]["ipv4Unicast"].update(peers={}, totalPeers=0)

        def poll(text, doc):
            self.analyzer.update_bgp_stats("leaf", text, bgp_json_data=doc)
            return self.analyzer.current_bgp_stats["leaf"]["inventory_confirmed"]

        text = "No BGP neighbors found\n"
        self.assertFalse(poll(text, summary_json()))
        self.assertFalse(poll(text, json.dumps(empty)))
        self.assertTrue(poll(text, json.dumps(empty)))
        self.assertFalse(poll("unavailable", json.dumps(empty)))

        # FRR's own words: one line and one empty object per VRF.
        text = "% No BGP neighbors found in VRF default\n% No BGP neighbors found in VRF RED\n"
        self.assertFalse(poll(text, '{"default": {}, "RED": {}}'))
        self.assertTrue(poll(text, '{"default": {}, "RED": {}}'))
        for other, doc in ((text, "{}"), (text, '{"default": {}, "warning": "not ready"}'),
                           (text + "bgpd is not running\n", '{"default": {}}')):
            self.assertFalse(poll(other, doc))

    def test_unusable_json_cannot_erase_a_visible_peer_baseline(self):
        update = self.analyzer.update_bgp_stats
        update("tor-a", ESTABLISHED_SUMMARY, bgp_json_data=summary_json(dropped=0))
        empty = {"default": {"ipv4Unicast": {"peers": {}, "totalPeers": 0}}}
        for document in ({}, {"warning": "not ready"}, empty,
                         {"default": {"ipv4Unicast": {"peers": {}, "totalPeers": 1}}}):
            update("tor-a", ESTABLISHED_SUMMARY, bgp_json_data=json.dumps(document))
            self.assertIn("default|swp1", self.analyzer.flap_baselines["tor-a"])
            self.assertFalse(self.analyzer.current_bgp_stats["tor-a"]["flaps_compared"])
        update("tor-a", ESTABLISHED_SUMMARY, bgp_json_data=summary_json(dropped=3))
        self.assertEqual(self.analyzer.flap_events["tor-a"][0]["count"], 3)
        update("tor-a", "Total number of neighbors 0", bgp_json_data=json.dumps(empty))
        self.assertEqual(self.analyzer.flap_baselines["tor-a"], {})

    def test_flap_events_pruned_to_window_and_capped(self):
        now = time.time()
        self.analyzer.bgp_history["tor-a"] = [{
            "timestamp": now, "total_neighbors": 1,
            "established_count": 1, "down_count": 0,
        }]
        self.analyzer.flap_events["tor-a"] = (
            [{"ts": now - 25 * 3600, "vrf": "default",
              "neighbor": "swp1", "count": 1}]
            + [{"ts": now - 300 + index * 0.001, "vrf": "default",
                "neighbor": "swp1", "count": 1} for index in range(250)]
        )
        self.analyzer.flap_baselines["gone-host"] = {
            "default|swp1": {"dropped": 1, "established": 1, "ts": int(now)},
        }
        self.analyzer.cleanup_old_history()

        events = self.analyzer.flap_events["tor-a"]
        self.assertLessEqual(len(events), 200)
        self.assertTrue(all(now - event["ts"] <= 24 * 3600
                            for event in events))
        # Past the cap older events are folded, so no drop in the window is lost.
        self.assertEqual(250, sum(event["count"] for event in events))
        # Baselines for hosts whose history expired are dropped with them.
        self.assertNotIn("gone-host", self.analyzer.flap_baselines)

    def test_slim_contract_history_snapshots_stay_counters_only(self):
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=0, established=1))
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=2, established=3))
        for entry in self.analyzer.bgp_history["tor-a"]:
            self.assertNotIn("neighbors", entry)
            self.assertEqual(
                {"timestamp", "total_neighbors", "established_count",
                 "down_count", "warning_neighbors", "critical_neighbors",
                 "flap_count"},
                set(entry),
            )
            self.assertIsInstance(entry["flap_count"], int)
        # Baselines stay at 3 small scalars per peer, fabric-wide.
        baseline = self.analyzer.flap_baselines["tor-a"]["default|swp1"]
        self.assertEqual({"dropped", "established", "ts"}, set(baseline))
        self.assertTrue(all(isinstance(value, int)
                            for value in baseline.values()))

        self.analyzer.save_bgp_history()
        saved = json.loads(
            (Path(self.tmp.name) / "bgp_history.json").read_text())
        self.assertEqual(baseline, saved["flap_baselines"]["tor-a"]["default|swp1"])
        self.assertEqual(1, len(saved["flap_events"]["tor-a"]))

        # Reload round-trip: flaps_24h stays visible for the web/alert side.
        reloaded = BGPAnalyzer(self.tmp.name)
        self.assertEqual(
            2, reloaded.current_bgp_stats["tor-a"]["neighbors"][0]["flaps_24h"])

    def test_web_export_renders_flap_column_and_respects_registry(self):
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=0, established=1))
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=3, established=4))
        output_file = str(Path(self.tmp.name) / "bgp-analysis.html")
        # Must not raise ExportContractError: flaps_24h stays out of the
        # machine-export rows (the registry has no such column).
        self.analyzer.export_bgp_data_for_web(output_file)

        report = Path(output_file).read_text(encoding="utf-8")
        self.assertIn("Flaps (24h)", report)
        self.assertIn('data-type="flaps"', report)
        # Three flaps in the last hour: red, like the Health column.
        self.assertIn(
            '<span class="badge badge-red" title="3 in the last hour">3</span>',
            report)
        self.assertIn('id="bgp-flaps-24h">3<', report)
        self.assertIn("1 sessions, one row per address family", report)
        # CSV: comment block first, then the column header.
        self.assertLess(report.index("csvContent += `# BGP Analysis Summary Report"),
                        report.index("csvContent += headers.join(',')"))

        export = json.loads(
            (Path(self.tmp.name) / "export" / "bgp.json").read_text())
        self.assertEqual(1, export["row_count"])
        self.assertNotIn("flaps_24h", export["rows"][0])
        self.assertEqual(3, export["counts"]["flaps_24h"])

    def test_flaps_from_earlier_today_are_history_not_an_alarm(self):
        # The hourly thresholds were applied to the 24 hour count: four
        # flaps this morning stayed red next to a HEALTHY verdict.
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=0, established=1))
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=4, established=5))
        for event in self.analyzer.flap_events["tor-a"]:
            event["ts"] = int(time.time() - 6 * 3600)
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=4, established=5))
        output_file = str(Path(self.tmp.name) / "bgp-analysis.html")
        self.analyzer.export_bgp_data_for_web(output_file)
        report = Path(output_file).read_text(encoding="utf-8")
        self.assertIn(
            '<span class="badge badge-gray" title="0 in the last hour">4</span>',
            report)
        self.assertNotIn('badge badge-red" title=', report)

    def test_hostname_wrapped_text_neighbor_matches_json_key(self):
        wrapped = ESTABLISHED_SUMMARY.replace(
            "swp1     ", "leaf01(swp1)")
        self.analyzer.update_bgp_stats(
            "tor-a", wrapped,
            bgp_json_data=summary_json(dropped=0, established=1))
        self.analyzer.update_bgp_stats(
            "tor-a", wrapped,
            bgp_json_data=summary_json(dropped=1, established=2))
        neighbor = self.analyzer.current_bgp_stats["tor-a"]["neighbors"][0]
        self.assertEqual("leaf01(swp1)", neighbor["neighbor_name"])
        self.assertEqual(1, neighbor["flaps_24h"])

    def test_inverted_flap_thresholds_are_clamped(self):
        # flap_severity checks critical first: an inverted config
        # (warning > critical) would silently kill the warning tier.
        config = Path(self.tmp.name) / "notifications.yaml"
        config.write_text(
            "thresholds:\n  network:\n"
            "    bgp_flaps_warning: 5\n"
            "    bgp_flaps_critical: 2\n",
            encoding="utf-8")
        with mock.patch.dict(
            "os.environ", {"NFA_NOTIFICATIONS_FILE": str(config)}
        ):
            analyzer = BGPAnalyzer(self.tmp.name)
        self.assertEqual(5, analyzer.thresholds["bgp_flaps_warning"])
        self.assertEqual(5, analyzer.thresholds["bgp_flaps_critical"])
        # The Thresholds window of the page did not name the two limits that grade most sessions
        page = Path(self.tmp.name) / "bgp-analysis.html"
        analyzer.export_bgp_data_for_web(str(page))
        self.assertIn("<td>Session Flaps</td><td>5+ warning, 5+ critical</td>", page.read_text(encoding="utf-8"))
        analyzer.thresholds.update(bgp_update_storm_warning=0, bgp_update_storm_critical=0)
        analyzer.export_bgp_data_for_web(str(page))
        self.assertIn("<td>Update Storm</td><td>Disabled</td>", page.read_text(encoding="utf-8"))
        self.assertIsNone(analyzer.flap_severity(4))
        self.assertEqual("critical", analyzer.flap_severity(5))

    def test_thresholds_match_history_timeline_and_notifications(self):
        for warning, critical, expected in ((0, 0, None), (5, 2, None),
                                             (0, 2, "critical"), (1, 0, "warning")):
            with self.subTest(warning=warning, critical=critical), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "notifications.yaml").write_text(
                    "notifications: {enabled: true, slack: {enabled: true}}\n"
                    "thresholds:\n  network:\n"
                    f"    bgp_flaps_warning: {warning}\n"
                    f"    bgp_flaps_critical: {critical}\n"
                    f"    bgp_update_storm_warning: {warning}\n"
                    f"    bgp_update_storm_critical: {critical}\n")
                analyzer = BGPAnalyzer(str(root / "monitor-results"))
                for drops in (0, 2):
                    analyzer.update_bgp_stats(
                        "leaf", ESTABLISHED_SUMMARY,
                        bgp_json_data=summary_json(dropped=drops, established=drops + 1))
                analyzer.save_bgp_history()
                self.assertIsNone(analyzer.storm_severity(0))
                self.assertEqual(analyzer.storm_severity(2), expected)
                self.assertEqual(analyzer.flap_severity(2), expected)
                self.assertEqual(analyzer.cycle_events[-1]["severity"], expected or "info")
                sent = []
                checker = check_alerts.NFAAlerts(root)
                checker.send_notification = lambda _, msg, severity, *args: sent.append(severity) or True
                checker._check_bgp_session_flaps_alert("leaf")
                self.assertEqual(sent, [expected.upper()] if expected else [])

    def test_inverted_storm_thresholds_are_clamped(self):
        # storm_severity checks critical first: an inverted config
        # (warning > critical) would silently kill the warning tier.
        config = Path(self.tmp.name) / "notifications.yaml"
        config.write_text(
            "thresholds:\n  network:\n"
            "    bgp_update_storm_warning: 80\n"
            "    bgp_update_storm_critical: 40\n",
            encoding="utf-8")
        with mock.patch.dict(
            "os.environ", {"NFA_NOTIFICATIONS_FILE": str(config)}
        ):
            analyzer = BGPAnalyzer(self.tmp.name)
        self.assertEqual(80, analyzer.thresholds["bgp_update_storm_warning"])
        self.assertEqual(80, analyzer.thresholds["bgp_update_storm_critical"])
        self.assertIsNone(analyzer.storm_severity(79))
        self.assertEqual("critical", analyzer.storm_severity(80))


class BgpStaleRecoveryCarryoverTests(unittest.TestCase):
    """down_since must survive a stale/missed collection cycle.

    mark_collection_unavailable publishes a placeholder with neighbors=[]
    and the real prior stats under last_known_stats; on the recovery cycle
    process_bgp_data_files passes that placeholder as previous_stats, so
    update_bgp_stats must unwrap it or a still-down neighbor gets
    down_since re-stamped to now (CRITICAL downgraded to WARNING).
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.analyzer = BGPAnalyzer(self.tmp.name)

    def test_the_last_good_collection_is_shown_on_the_clock_of_the_reader(self):
        """The page of a switch that had just gone silent said
        "last successful update: 2026-12-29T02:26:11.744973+00:00"."""
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY, bgp_json_data=summary_json())
        process_bgp_data.mark_collection_unavailable(
            self.analyzer, "tor-a",
            self.analyzer.current_bgp_stats["tor-a"], "collection_missing")
        page = Path(self.tmp.name) / "bgp-analysis.html"
        self.analyzer.export_bgp_data_for_web(str(page))
        meta = re.search(r'<p class="anomaly-meta">.*collection_missing</p>', page.read_text(encoding="utf-8"))[0]
        self.assertRegex(meta, r'last update <nfa-time at="\d{10}">[-0-9 :]{19}</nfa-time> &middot; error: collection_missing')
        self.assertNotRegex(page.read_text(encoding="utf-8"), r"BGP collection is stale[^<]*T\d\d:")

    def test_down_since_survives_stale_collection_gap(self):
        # Cycle 1: neighbor down; shift down_since past the bgp_down_minutes
        # boundary so the neighbor is due CRITICAL on the recovery cycle.
        self.analyzer.update_bgp_stats("tor-a", DOWN_SUMMARY)
        t0 = time.time() - 600
        self.analyzer.current_bgp_stats["tor-a"]["neighbors"][0][
            "down_since"] = t0

        # Cycle 2: collection missed; a stale placeholder replaces the stats.
        process_bgp_data.mark_collection_unavailable(
            self.analyzer, "tor-a",
            self.analyzer.current_bgp_stats["tor-a"], "collection_stale")
        placeholder = self.analyzer.current_bgp_stats["tor-a"]
        self.assertEqual("stale", placeholder["data_status"])
        self.assertEqual([], placeholder["neighbors"])

        # Cycle 3 (recovery): the placeholder is what process_bgp_data_files
        # passes as previous_stats; down_since must carry over from
        # last_known_stats and the neighbor must grade CRITICAL, not the
        # transient WARNING a re-stamped down_since would produce.
        self.analyzer.update_bgp_stats("tor-a", DOWN_SUMMARY, placeholder)
        stats = self.analyzer.current_bgp_stats["tor-a"]
        self.assertEqual(t0, stats["neighbors"][0]["down_since"])
        self.assertEqual(1, stats["critical_neighbors"])
        self.assertEqual(0, stats["warning_neighbors"])


class BgpUpdateStormTests(unittest.TestCase):
    """Update storms extend the flap baselines with an optional msg_rcvd."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.analyzer = BGPAnalyzer(self.tmp.name)

    def _baseline(self, msg_rcvd=100, age=600, **kwargs):
        self.analyzer.update_bgp_flap_stats(
            "tor-a",
            summary_json(dropped=0, established=1, msg_rcvd=msg_rcvd,
                         **kwargs),
            now=time.time() - age)

    def _quiet_sample(self, msg_rcvd, age=600):
        """A later sample of the same session; its rate becomes the floor."""
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=0, established=1, msg_rcvd=msg_rcvd),
            now=time.time() - age)

    def test_rate_over_warning_records_storm_and_anomaly(self):
        # Seen quiet first (1 msg/min: 60 s keepalives), then 360 messages
        # over ~10 minutes = ~36/min: 35 above quiet, over warning (30),
        # under critical (120).
        self._baseline(msg_rcvd=100, age=1200)
        self._quiet_sample(110)
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=0, established=1,
                                       msg_rcvd=470))
        (storm,) = self.analyzer.update_storms["tor-a"]
        self.assertEqual("warning", storm["severity"])
        self.assertAlmostEqual(36.0, storm["rate"], delta=0.5)
        self.assertAlmostEqual(35.0, storm["above_quiet"], delta=0.5)
        self.assertEqual("default", storm["vrf"])
        self.assertEqual("swp1", storm["neighbor"])

        (anomaly,) = [a for a in self.analyzer.detect_bgp_anomalies()
                      if a["type"] == "BGP_UPDATE_STORM"]
        self.assertEqual("tor-a", anomaly["device"])
        self.assertEqual("swp1", anomaly["neighbor"])
        self.assertEqual("warning", anomaly["severity"])
        self.assertEqual("default", anomaly["details"]["vrf"])
        self.assertEqual(30, anomaly["details"]["storm_warning"])
        self.assertEqual(120, anomaly["details"]["storm_critical"])

        # The Timeline waits for the next scan, as the summary does
        self.assertEqual([], [e for e in self.analyzer.cycle_events
                              if e["kind"] == "bgp-update-storm"])

        # The per-neighbor rate reaches the row-details panel only.
        neighbor = self.analyzer.current_bgp_stats["tor-a"]["neighbors"][0]
        self.assertAlmostEqual(36.0, neighbor["msg_rcvd_per_min"], delta=0.5)

    def test_rate_over_critical(self):
        self._baseline(msg_rcvd=0, age=1200)
        self._quiet_sample(200)                        # 20 msgs/min
        # 1500 messages over 10 minutes = 150/min: 130 above the session's
        # quiet rate, over the 120/min default.
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=0, established=1,
                                       msg_rcvd=1700))
        (storm,) = self.analyzer.update_storms["tor-a"]
        self.assertEqual("critical", storm["severity"])
        (anomaly,) = [a for a in self.analyzer.detect_bgp_anomalies()
                      if a["type"] == "BGP_UPDATE_STORM"]
        self.assertEqual("critical", anomaly["severity"])

    def test_history_keeps_rates_on_the_correct_side_of_a_threshold(self):
        start = int(time.time()) - 1201
        for elapsed, messages in ((0, 100), (600, 110), (1200.7, 1321)):
            self.analyzer.update_bgp_flap_stats(
                "tor-a", summary_json(dropped=0, established=1, msg_rcvd=messages),
                now=start + elapsed)
        self.analyzer.save_bgp_history()
        reloaded = BGPAnalyzer(self.tmp.name)
        storm, = reloaded.update_storms["tor-a"]
        self.assertEqual(storm["severity"], "warning")
        self.assertAlmostEqual(storm["above_quiet"], 119.95888, places=4)
        self.assertEqual(reloaded.storm_severity(storm["above_quiet"]), "warning")

    def test_keepalive_noise_stays_quiet(self):
        self._baseline(msg_rcvd=100, age=600)
        # ~0.2 msgs/min keepalive noise: rate recorded, no storm.
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=0, established=1, msg_rcvd=102))
        self.assertNotIn("tor-a", self.analyzer.update_storms)
        self.assertAlmostEqual(
            0.2, self.analyzer.cycle_msg_rates["tor-a"]["default|swp1"],
            delta=0.1)

    def test_keepalives_of_a_3_second_timer_are_not_a_storm(self):
        # Cumulus sessions idle at 20 msgs/min; ordinary churn on top of
        # that (here 12/min) used to cross the 30 msgs/min threshold.
        self._baseline(msg_rcvd=1000, age=1200)
        self._quiet_sample(1200)                       # 20 msgs/min
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=0, established=1, msg_rcvd=1520))
        self.assertNotIn("tor-a", self.analyzer.update_storms)
        self.assertAlmostEqual(
            32.0, self.analyzer.cycle_msg_rates["tor-a"]["default|swp1"],
            delta=0.5)
        self.assertAlmostEqual(
            20.0,
            self.analyzer.flap_baselines["tor-a"]["default|swp1"]["msg_floor"],
            delta=0.5)

    def test_a_storm_on_a_3_second_timer_session_is_still_seen(self):
        self._baseline(msg_rcvd=1000, age=1200)
        self._quiet_sample(1200)                       # 20 msgs/min
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=0, established=1, msg_rcvd=1850))
        (storm,) = self.analyzer.update_storms["tor-a"]  # 65/min, 45 above
        self.assertEqual("warning", storm["severity"])

    def play(self, rates):
        """One sample every ten minutes at these rates; the steps of those that are a storm."""
        now, received, storms = time.time() - 600 * len(rates), 0, []
        self._baseline(msg_rcvd=0, age=600 * len(rates) + 600)
        for step, rate in enumerate(rates):
            received += round(rate * 10)
            before = len(self.analyzer.update_storms.get("tor-a") or ())
            self.analyzer.update_bgp_flap_stats(
                "tor-a", summary_json(dropped=0, established=1, msg_rcvd=received), now=now + step * 600)
            if len(self.analyzer.update_storms.get("tor-a") or ()) > before:
                storms.append(step)
        return storms

    def test_a_session_with_many_routes_is_never_as_quiet_as_it_once_was(self):
        # The table of an Internet provider: some 130 updates a minute, one
        # hour half of that and the next one twice. It was an update storm
        # in nearly every sample, above the lowest rate it ever had.
        feed = [130 * (1, 0.8, 0.5, 1.3, 2, 1.1, 0.7, 1.2, 0.6, 2.2)[step * 7 % 10] for step in range(140)]
        self.assertEqual(self.play(feed), [])

    def test_a_busy_session_is_in_no_storm_that_never_ends(self):
        # The same by day and a third of it at night. One high rate was the
        # beginning of a storm, and the lowest rate of the night kept it alive:
        # critical in the summary in more than half of all scans, for good.
        day, wave = [35] * 60 + [100] * 84, (1, 0.8, 0.5, 1.3, 2, 1.1, 0.7, 1.2, 0.6, 1.9)
        feed = [day[step % 144] * wave[step * 7 % 10] for step in range(4 * 144)] + [700] * 6 + [100] * 3
        self.analyzer.flap_baselines.clear(), self.analyzer.update_storms.clear()
        self._baseline(msg_rcvd=0, age=600 * len(feed) + 600)
        now, received, told = time.time() - 600 * len(feed), 0, []
        for step, rate in enumerate(feed):
            received += round(rate * 10)
            self.analyzer.update_bgp_flap_stats(
                "tor-a", summary_json(dropped=0, established=1, msg_rcvd=received), now=now + step * 600)
            session = self.analyzer.flap_baselines["tor-a"]["default|swp1"]
            told.append(bool(session.get("storm")) and session["storm_scans"] > 1)
        first, *later = [sum(told[start:start + 144]) for start in range(0, 576, 144)]
        self.assertEqual(later, [0, 0, 0])
        self.assertLess(first, 12)          # while its usual rate is learned
        # Seven times as many are one, from the second scan to the second calm one
        self.assertEqual(told[576:], [False, True, True, True, True, True, True, False, False])

    def test_a_storm_goes_on_for_as_long_as_it_lasts(self):
        # A route that comes and goes every second, on a session with six
        # keepalives a minute: it does not become the usual rate in a day.
        self.assertEqual(self.play([6] * 10 + [60] * 130), list(range(10, 140)))
        usual, seen = self.analyzer.flap_baselines["tor-a"]["default|swp1"]["msg_usual"]
        self.assertTrue(6 < usual < 20 and seen == 140, (usual, seen))

    def test_a_flap_forgets_the_quiet_rate(self):
        self._baseline(msg_rcvd=1000, age=1200)
        self._quiet_sample(1010)
        self.assertIn(
            "msg_floor", self.analyzer.flap_baselines["tor-a"]["default|swp1"])
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=1, established=2, msg_rcvd=1100))
        self.assertNotIn(
            "msg_floor", self.analyzer.flap_baselines["tor-a"]["default|swp1"])

    def test_a_session_that_is_down_does_not_teach_a_quiet_rate_of_zero(self):
        # A neighbor rebooting for longer than one cycle measured 0 msgs/min;
        # with that as the floor, keepalives plus ordinary churn were a
        # storm on every cycle after it came back.
        now = time.time()
        self._baseline(msg_rcvd=1000, age=1800)
        for age in (1200, 600):
            self.analyzer.update_bgp_flap_stats(
                "tor-a",
                summary_json(state="Active", dropped=1, established=1, msg_rcvd=1000),
                now=now - age)
        self.assertNotIn(
            "msg_floor", self.analyzer.flap_baselines["tor-a"]["default|swp1"])
        # Back up: the first rate it is measured at (30 msgs/min) is its
        # quiet rate, not the 0 of its outage.
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=1, established=2, msg_rcvd=1300))
        self.assertNotIn("tor-a", self.analyzer.update_storms)
        self.assertAlmostEqual(
            30.0,
            self.analyzer.flap_baselines["tor-a"]["default|swp1"]["msg_floor"],
            delta=0.5)

    def test_a_session_that_always_runs_fast_is_not_in_a_storm(self):
        # What a fabric had: 792 sessions at a steady 82 msgs/min, each one
        # an "update storm" in every collection, 62 above the 20 msgs/min
        # that were assumed for a session until it fell under them.
        now = time.time()
        self._baseline(msg_rcvd=0, age=2400)
        received = 0
        for age, rate in ((1800, 82.1), (1200, 80.6), (600, 80.9), (0, 81.4)):
            received += int(rate * 10)
            self.analyzer.update_bgp_flap_stats(
                "tor-a",
                summary_json(dropped=0, established=1, msg_rcvd=received),
                now=now - age)
            self.assertNotIn("tor-a", self.analyzer.update_storms, age)
        self.assertEqual(
            [], [e for e in self.analyzer.cycle_events
                 if e["kind"] == "bgp-update-storm"])
        self.assertAlmostEqual(
            80.6,
            self.analyzer.flap_baselines["tor-a"]["default|swp1"]["msg_floor"],
            delta=0.2)

    def test_a_storm_is_on_the_timeline_when_it_begins_and_when_it_is_over(self):
        def told(*rates):
            now, received, lines = time.time(), 0, []
            self.analyzer.flap_baselines.clear(), self.analyzer.update_storms.clear()
            self._baseline(msg_rcvd=0, age=9600)
            for step, rate in enumerate(rates):
                received += rate * 10
                self.analyzer.cycle_events.clear()
                self.analyzer.update_bgp_flap_stats(
                    "tor-a", summary_json(dropped=0, established=1, msg_rcvd=received), now=now - 9000 + step * 600)
                lines += [(step, e["kind"], e["severity"]) for e in self.analyzer.cycle_events]
            return lines
        #                     quiet storm       worse     a breath again over    quiet
        self.assertEqual(told(2, 2, 60, 61, 62, 200, 190, 3, 60, 200, 3, 2, 2, 2),
                         [(3, "bgp-update-storm", "warning"), (5, "bgp-update-storm", "critical"), (11, "bgp-updates-quiet", "info")])
        # The report and the messages still have each sample of it
        self.assertEqual(len(self.analyzer.update_storms["tor-a"]), 7)
        # One scan alone has no beginning, and so no end
        self.assertEqual(told(2, 2, 200, 2, 2, 2), [])
        self.assertEqual(told(2, 2, 200, 60, 2, 2), [(3, "bgp-update-storm", "critical"), (5, "bgp-updates-quiet", "info")])

    def test_a_storm_in_which_the_session_drops_once(self):
        """The first rate of the new session was its quiet one, and the Timeline said "storm over" with 320 messages a minute."""
        now, received, lines = time.time(), 0, []
        self.analyzer.flap_baselines.clear(), self.analyzer.update_storms.clear()
        self._baseline(msg_rcvd=0, age=9600)
        for step, rate in enumerate((2, 2, 320, 320, 320, None, 320, 320, 320, 320, 2, 2, 2)):
            dropped = int(step >= 5)
            received = received + rate * 10 if rate else 100        # the counters begin again with the session
            self.analyzer.cycle_events.clear()
            self.analyzer.update_bgp_flap_stats(
                "tor-a", summary_json(dropped=dropped, established=1 + dropped, msg_rcvd=received), now=now - 9000 + step * 600)
            lines += [(step, event["kind"]) for event in self.analyzer.cycle_events]
        self.assertEqual(lines, [(3, "bgp-update-storm"), (5, "bgp-session-flap"), (11, "bgp-updates-quiet")])

    def test_the_first_rate_measured_only_sets_the_quiet_rate(self):
        # 150 msgs/min in the first interval: there is nothing of the
        # session's own to hold that against, so it is no storm.
        self._baseline(msg_rcvd=0, age=600)
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=0, established=1, msg_rcvd=1500))
        self.assertNotIn("tor-a", self.analyzer.update_storms)
        self.assertAlmostEqual(
            150.0,
            self.analyzer.flap_baselines["tor-a"]["default|swp1"]["msg_floor"],
            delta=0.5)
        self.assertAlmostEqual(
            150.0, self.analyzer.cycle_msg_rates["tor-a"]["default|swp1"],
            delta=0.5)

    def test_a_fast_session_that_storms_is_seen_against_its_own_rate(self):
        now = time.time()
        self._baseline(msg_rcvd=0, age=2400)
        self._quiet_sample(820, age=1800)              # 82 msgs/min
        self._quiet_sample(1640, age=1200)             # 82 msgs/min
        for received, age in ((4140, 600), (6640, 0)):
            self.analyzer.update_bgp_flap_stats(
                "tor-a", summary_json(dropped=0, established=1, msg_rcvd=received),
                now=now - age)                         # 250 msgs/min
        _first, storm = self.analyzer.update_storms["tor-a"]
        self.assertEqual("critical", storm["severity"])
        self.assertAlmostEqual(250.0, storm["rate"], delta=0.5)
        self.assertAlmostEqual(168.0, storm["above_quiet"], delta=0.5)
        self.assertAlmostEqual(82.0, storm["quiet"], delta=0.5)
        (timeline_event,) = [e for e in self.analyzer.cycle_events
                             if e["kind"] == "bgp-update-storm"]
        # The timeline says which quiet rate the storm was held against.
        told = re.search(
            r"\((\d+\.\d) msgs/min received, (\d+\.\d) above its quiet rate "
            r"of (\d+\.\d)\)$", timeline_event["detail"])
        self.assertIsNotNone(told, timeline_event["detail"])
        rate, above, quiet = (float(number) for number in told.groups())
        self.assertAlmostEqual(82.0, quiet, delta=0.5)
        self.assertAlmostEqual(rate - above, quiet, delta=0.11)

    def test_a_quiet_rate_an_older_version_wrote_is_measured_again(self):
        # msg_quiet could be the 20 msgs/min older versions assumed, so it
        # is not read: the session's next rate is its quiet rate.
        self.analyzer.flap_baselines["tor-a"] = {
            "default|swp1": {"dropped": 0, "established": 1, "msg_rcvd": 1000,
                             "msg_quiet": 20.0, "ts": int(time.time() - 600)},
        }
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=0, established=1, msg_rcvd=1820))
        self.assertNotIn("tor-a", self.analyzer.update_storms)
        baseline = self.analyzer.flap_baselines["tor-a"]["default|swp1"]
        self.assertNotIn("msg_quiet", baseline)
        self.assertAlmostEqual(82.0, baseline["msg_floor"], delta=0.5)

    def test_active_storm_peaks_survive_the_detail_limit_and_reload(self):
        now = int(time.time())
        rows = [{"ts": now, "vrf": "default", "neighbor": f"swp{i}",
                 "rate": 41, "above_quiet": 40, "quiet": 1}
                for i in range(201)]
        rows[0].update(rate=151, above_quiet=150)
        for entries in (rows, rows[::-1]):
            self.analyzer.update_storms["tor-a"] = entries[:]
            self.analyzer.update_bgp_flap_stats("tor-a", summary_json(), now=now)
            self.analyzer.save_bgp_history()
            reloaded = BGPAnalyzer(self.tmp.name)
            saved = reloaded.update_storms["tor-a"]
            self.assertEqual(len(saved), 201)
            self.assertEqual([e["neighbor"] for e in saved if e["above_quiet"] == 150],
                             ["swp0"])
        # An older peak expires before a later, lower reading.
        peaks = [dict(rows[0], ts=now-3500), dict(rows[0], ts=now-600, above_quiet=90)]
        bounded = self.analyzer._bounded_storm_events(peaks + rows[1:], now)
        self.assertEqual(bounded[:2], peaks)
        self.assertEqual(self.analyzer._bounded_storm_events(bounded, now+200)[0],
                         peaks[1])

    def test_storms_judged_against_the_assumed_rate_are_forgotten_on_load(self):
        now = int(time.time())
        assumed = {"ts": now - 600, "vrf": "default", "neighbor": "swp1",
                   "rate": 81.1, "above_quiet": 61.1, "severity": "warning"}
        measured_then = {"ts": now - 600, "vrf": "default", "neighbor": "swp2",
                         "rate": 75.0, "above_quiet": 55.8,
                         "severity": "warning"}
        measured_now = {"ts": now - 600, "vrf": "default", "neighbor": "swp3",
                        "rate": 60.0, "above_quiet": 40.0, "quiet": 20.0,
                        "severity": "warning"}
        before_quiet = {"ts": now - 600, "vrf": "default", "neighbor": "swp4",
                        "rate": 75.0, "severity": "warning"}
        (Path(self.tmp.name) / "bgp_history.json").write_text(json.dumps({
            "bgp_history": {"tor-a": [{
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "total_neighbors": 4, "established_count": 4, "down_count": 0,
            }]},
            "current_bgp_stats": {"tor-a": {"neighbors": []}},
            "update_storms": {
                "tor-a": [assumed, measured_then, measured_now, before_quiet],
                "tor-b": [dict(assumed, neighbor="swp9")],
            },
        }), encoding="utf-8")
        analyzer = BGPAnalyzer(self.tmp.name)
        analyzer.load_bgp_history()
        self.assertEqual(
            ["swp2", "swp3", "swp4"],
            [event["neighbor"] for event in analyzer.update_storms["tor-a"]])
        # A device left with none loses its entry.
        self.assertNotIn("tor-b", analyzer.update_storms)

    def test_which_storms_an_older_version_judged_against_its_assumption(self):
        judged = BGPAnalyzer.storm_judged_against_assumed_rate
        self.assertTrue(judged({"rate": 81.1, "above_quiet": 61.1}))
        self.assertTrue(judged({"rate": 50.0, "above_quiet": 30.0}))
        # Rounded apart by a tenth.
        self.assertTrue(judged({"rate": 81.2, "above_quiet": 61.1}))
        # Against a rate the session had shown.
        self.assertFalse(judged({"rate": 75.0, "above_quiet": 55.8}))
        self.assertFalse(judged({"rate": 36.0, "above_quiet": 35.0}))
        # Written since: the quiet rate is recorded, whatever it is.
        self.assertFalse(
            judged({"rate": 60.0, "above_quiet": 40.0, "quiet": 20.0}))
        # Before a quiet rate was tracked at all, and what is not an event.
        self.assertFalse(judged({"rate": 75.0}))
        self.assertFalse(judged({"rate": "?", "above_quiet": 61.1}))
        self.assertFalse(judged(None))

    def test_storms_recorded_before_the_quiet_rate_are_judged_against_20(self):
        now = time.time()
        self.analyzer.current_bgp_stats["tor-a"] = {"neighbors": []}
        self.analyzer.update_storms["tor-a"] = [
            {"ts": int(now), "vrf": "default", "neighbor": "swp1",
             "rate": 36.0, "severity": "warning"},
            {"ts": int(now), "vrf": "default", "neighbor": "swp2",
             "rate": 75.0, "severity": "warning"},
        ]
        storms = [a for a in self.analyzer.detect_bgp_anomalies()
                  if a["type"] == "BGP_UPDATE_STORM"]
        self.assertEqual(["swp2"], [a["neighbor"] for a in storms])

    def test_flap_cycle_skips_storm_evaluation(self):
        self._baseline(msg_rcvd=100, age=600)
        # The flap consumed the interval; a huge delta is session churn,
        # not a storm rate, and only re-baselines msg_rcvd.
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=2, established=3, msg_rcvd=9000))
        self.assertIn("tor-a", self.analyzer.flap_events)
        self.assertNotIn("tor-a", self.analyzer.update_storms)
        self.assertEqual(
            9000,
            self.analyzer.flap_baselines["tor-a"]["default|swp1"]["msg_rcvd"])

    def test_short_uptime_resets_the_rate_even_with_identical_counters(self):
        self._baseline(msg_rcvd=100, age=1200)
        self._quiet_sample(110)
        compared = {"flaps": set(), "storms": set()}
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=0, established=1, msg_rcvd=4210,
                                  uptime="00:00:41", uptime_msec=41000),
            comparisons=compared)
        self.assertNotIn("tor-a", self.analyzer.update_storms)
        self.assertFalse(compared["storms"])
        baseline = self.analyzer.flap_baselines["tor-a"]["default|swp1"]
        self.assertEqual(baseline["msg_rcvd"], 4210)
        self.assertNotIn("msg_floor", baseline)

    def test_counter_reset_rebaselines_without_storm(self):
        self._baseline(msg_rcvd=5000, age=600)
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=0, established=1, msg_rcvd=10))
        self.assertNotIn("tor-a", self.analyzer.update_storms)
        self.assertEqual(
            10,
            self.analyzer.flap_baselines["tor-a"]["default|swp1"]["msg_rcvd"])

    def test_counter_reset_discards_quiet_floor_even_when_messages_increased(self):
        now = time.time()
        for index, (drops, received) in enumerate([(7, 100), (7, 110), (0, 5000)]):
            self.analyzer.update_bgp_flap_stats(
                "tor-a", summary_json(dropped=drops, established=drops + 1,
                                      msg_rcvd=received),
                now=now + index * 600)
        self.assertNotIn("tor-a", self.analyzer.update_storms)
        baseline = self.analyzer.flap_baselines["tor-a"]["default|swp1"]
        self.assertNotIn("msg_floor", baseline)
        self.assertEqual(5000, baseline["msg_rcvd"])

    def test_short_elapsed_window_skips_evaluation(self):
        self._baseline(msg_rcvd=100, age=60)
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=0, established=1, msg_rcvd=5000))
        self.assertNotIn("tor-a", self.analyzer.update_storms)
        self.assertNotIn("tor-a", self.analyzer.cycle_msg_rates)

    def test_first_sight_and_pre_upgrade_baseline_skip(self):
        # First sight: baseline only, even with a huge lifetime counter.
        self.analyzer.update_bgp_flap_stats(
            "tor-a", summary_json(dropped=0, established=1, msg_rcvd=999999))
        self.assertNotIn("tor-a", self.analyzer.update_storms)

        # Pre-upgrade baseline without msg_rcvd: self-describing skip, the
        # key is added for the next cycle.
        self.analyzer.flap_baselines["tor-b"] = {
            "default|swp1": {"dropped": 0, "established": 1,
                             "ts": int(time.time() - 600)},
        }
        self.analyzer.update_bgp_flap_stats(
            "tor-b", summary_json(dropped=0, established=1, msg_rcvd=99999))
        self.assertNotIn("tor-b", self.analyzer.update_storms)
        self.assertEqual(
            99999,
            self.analyzer.flap_baselines["tor-b"]["default|swp1"]["msg_rcvd"])

    def test_threshold_defaults_when_notification_keys_absent(self):
        # Setup UI may drop unknown notification keys: code defaults must
        # match the shipped notifications.yaml values.
        config = Path(self.tmp.name) / "notifications.yaml"
        config.write_text(
            "thresholds:\n  network:\n    bgp_down_minutes: 5\n",
            encoding="utf-8")
        with mock.patch.dict(
            "os.environ", {"NFA_NOTIFICATIONS_FILE": str(config)}
        ):
            analyzer = BGPAnalyzer(self.tmp.name)
        self.assertEqual(30, analyzer.thresholds["bgp_update_storm_warning"])
        self.assertEqual(
            120, analyzer.thresholds["bgp_update_storm_critical"])

    def test_configured_thresholds_are_loaded(self):
        config = Path(self.tmp.name) / "notifications.yaml"
        config.write_text(
            "thresholds:\n  network:\n"
            "    bgp_update_storm_warning: 5\n"
            "    bgp_update_storm_critical: 50\n",
            encoding="utf-8")
        with mock.patch.dict(
            "os.environ", {"NFA_NOTIFICATIONS_FILE": str(config)}
        ):
            analyzer = BGPAnalyzer(self.tmp.name)
        self.assertEqual(5, analyzer.thresholds["bgp_update_storm_warning"])
        self.assertEqual(50, analyzer.thresholds["bgp_update_storm_critical"])

    def test_storms_survive_save_and_stay_out_of_export_rows(self):
        self._baseline(msg_rcvd=0, age=1200)
        self._quiet_sample(200)
        self.analyzer.update_bgp_stats(
            "tor-a", ESTABLISHED_SUMMARY,
            bgp_json_data=summary_json(dropped=0, established=1,
                                       msg_rcvd=1700))
        self.analyzer.save_bgp_history()
        saved = json.loads(
            (Path(self.tmp.name) / "bgp_history.json").read_text())
        self.assertEqual(1, len(saved["update_storms"]["tor-a"]))

        output_file = str(Path(self.tmp.name) / "bgp-analysis.html")
        # Must not raise ExportContractError: the storm rate stays out of
        # the machine-export rows (the registry has no such column).
        self.analyzer.export_bgp_data_for_web(output_file)
        report = Path(output_file).read_text(encoding="utf-8")
        self.assertIn("Messages RX (msgs/min, keepalives included)", report)
        export = json.loads(
            (Path(self.tmp.name) / "export" / "bgp.json").read_text())
        self.assertNotIn("msg_rate_per_min", export["rows"][0])


class BgpFlapAlertTests(unittest.TestCase):
    def _checker(self, tmp, flap_events, data_status="current"):
        checker = object.__new__(check_alerts.NFAAlerts)
        checker.monitor_results = checker.state_dir = Path(tmp)
        checker.had_error = False
        checker.config = {
            "alert_types": {"network_alerts": True},
            "thresholds": {"network": {
                "bgp_flaps_warning": 1, "bgp_flaps_critical": 3}},
            "frequency": {"send_recovery": True},
        }
        checker._bgp_history_loaded = False
        checker._bgp_current_stats = None
        checker._bgp_flap_events = None
        checker._bgp_history_error = None
        (Path(tmp) / "bgp_history.json").write_text(json.dumps({
            "current_bgp_stats": {
                "leaf1": {
                    "neighbors": [], "total_neighbors": 1,
                    "established_neighbors": 1, "down_neighbors": 0,
                    "warning_neighbors": 0, "critical_neighbors": 0,
                    "data_status": data_status,
                },
            },
            "flap_events": flap_events,
        }), encoding="utf-8")
        return checker

    def _run_network_alerts(self, checker):
        sent = []

        def capture(title, message, severity, device, key, new_state, after=None):
            sent.append({"title": title, "message": message,
                         "severity": severity, "device": device,
                         "key": key, "state": new_state})
            return True

        with (
            mock.patch.object(checker, "get_device_bgp_status",
                              create=True, return_value="stale"),
            mock.patch.object(checker, "get_device_flap_counts",
                              create=True, return_value=None),
            mock.patch.object(checker, "check_processed_network_alerts",
                              create=True, return_value=True),
            mock.patch.object(checker, "should_send_alert",
                              create=True, return_value=True),
            mock.patch.object(checker, "send_stateful_notification",
                              create=True, side_effect=capture),
            mock.patch.object(checker, "record_state_without_delivery",
                              create=True, return_value=True),
        ):
            checker.check_network_alerts("leaf1")
        return [item for item in sent if item["key"] == "bgp_session_flaps"]

    def test_critical_threshold_lists_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = self._checker(tmp, {"leaf1": [
                {"ts": time.time() - 120, "vrf": "default",
                 "neighbor": "swp3", "count": 4},
            ]})
            self.assertEqual(
                {"default/swp3": 4},
                checker.get_device_bgp_flap_counts("leaf1"))
            (alert,) = self._run_network_alerts(checker)
            self.assertEqual("CRITICAL", alert["severity"])
            self.assertIn("default/swp3: 4", alert["message"])

    def test_warning_threshold_and_old_events_age_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = self._checker(tmp, {"leaf1": [
                {"ts": time.time() - 120, "vrf": "vrf-red",
                 "neighbor": "swp3", "count": 1},
                {"ts": time.time() - 7200, "vrf": "vrf-red",
                 "neighbor": "swp3", "count": 50},
            ]})
            self.assertEqual(
                {"vrf-red/swp3": 1},
                checker.get_device_bgp_flap_counts("leaf1"))
            (alert,) = self._run_network_alerts(checker)
            self.assertEqual("WARNING", alert["severity"])
            self.assertIn("vrf-red/swp3: 1", alert["message"])

    def test_stale_collection_skips_flap_evaluation(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = self._checker(tmp, {"leaf1": [
                {"ts": time.time() - 120, "vrf": "default",
                 "neighbor": "swp3", "count": 4},
            ]}, data_status="stale")
            self.assertIsNone(checker.get_device_bgp_flap_counts("leaf1"))
            self.assertEqual([], self._run_network_alerts(checker))

    def test_pre_upgrade_history_without_flap_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = self._checker(tmp, {"leaf1": []})
            payload = json.loads(
                (Path(tmp) / "bgp_history.json").read_text())
            del payload["flap_events"]
            (Path(tmp) / "bgp_history.json").write_text(json.dumps(payload))
            self.assertEqual({}, checker.get_device_bgp_flap_counts("leaf1"))
            self.assertFalse(checker.had_error)


class BgpStormAlertTests(unittest.TestCase):
    def _checker(self, tmp, update_storms, data_status="current",
                 thresholds=None):
        checker = object.__new__(check_alerts.NFAAlerts)
        checker.monitor_results = checker.state_dir = Path(tmp)
        checker.had_error = False
        checker.config = {
            "alert_types": {"network_alerts": True},
            "thresholds": {"network": (
                thresholds if thresholds is not None else
                {"bgp_update_storm_warning": 30,
                 "bgp_update_storm_critical": 120}
            )},
            "frequency": {"send_recovery": True},
        }
        checker._bgp_history_loaded = False
        checker._bgp_current_stats = None
        checker._bgp_flap_events = None
        checker._bgp_update_storms = None
        checker._bgp_history_error = None
        (Path(tmp) / "bgp_history.json").write_text(json.dumps({
            "current_bgp_stats": {
                "leaf1": {
                    "neighbors": [], "total_neighbors": 1,
                    "established_neighbors": 1, "down_neighbors": 0,
                    "warning_neighbors": 0, "critical_neighbors": 0,
                    "data_status": data_status,
                },
            },
            "flap_events": {},
            "update_storms": update_storms,
        }), encoding="utf-8")
        return checker

    def _run_network_alerts(self, checker):
        sent = []

        def capture(title, message, severity, device, key, new_state, after=None):
            sent.append({"title": title, "message": message,
                         "severity": severity, "device": device,
                         "key": key, "state": new_state})
            return True

        with (
            mock.patch.object(checker, "get_device_bgp_status",
                              create=True, return_value="stale"),
            mock.patch.object(checker, "get_device_flap_counts",
                              create=True, return_value=None),
            mock.patch.object(checker, "check_processed_network_alerts",
                              create=True, return_value=True),
            mock.patch.object(checker, "should_send_alert",
                              create=True, return_value=True),
            mock.patch.object(checker, "send_stateful_notification",
                              create=True, side_effect=capture),
            mock.patch.object(checker, "record_state_without_delivery",
                              create=True, return_value=True),
        ):
            checker.check_network_alerts("leaf1")
        return [item for item in sent if item["key"] == "bgp_update_storm"]

    def test_critical_rate_lists_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = self._checker(tmp, {"leaf1": [
                {"ts": time.time() - 120, "vrf": "default",
                 "neighbor": "swp3", "rate": 170.0, "above_quiet": 150.0,
                 "severity": "critical"},
            ]})
            # Graded on the rate above the session's quiet rate, as the page.
            self.assertEqual(
                {"default/swp3": 150.0},
                checker.get_device_bgp_update_storms("leaf1"))
            (alert,) = self._run_network_alerts(checker)
            self.assertEqual("CRITICAL", alert["severity"])
            self.assertIn("default/swp3: 150/min above quiet", alert["message"])

    def test_warning_rate_and_old_storms_age_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = self._checker(tmp, {"leaf1": [
                {"ts": time.time() - 120, "vrf": "vrf-red",
                 "neighbor": "swp3", "rate": 65.0, "above_quiet": 45.0,
                 "severity": "warning"},
                {"ts": time.time() - 7200, "vrf": "vrf-red",
                 "neighbor": "swp3", "rate": 500.0, "severity": "critical"},
            ]})
            self.assertEqual(
                {"vrf-red/swp3": 45.0},
                checker.get_device_bgp_update_storms("leaf1"))
            (alert,) = self._run_network_alerts(checker)
            self.assertEqual("WARNING", alert["severity"])
            self.assertIn("vrf-red/swp3: 45/min above quiet", alert["message"])

    def test_a_storm_recorded_before_the_quiet_rate_assumes_keepalives(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = self._checker(tmp, {"leaf1": [
                # 20 keepalives + 15 msgs/min of churn: nothing on the page.
                {"ts": time.time() - 120, "vrf": "default",
                 "neighbor": "swp1", "rate": 35.0, "severity": "warning"},
            ]})
            self.assertEqual(
                {"default/swp1": 15.0},
                checker.get_device_bgp_update_storms("leaf1"))
            self.assertEqual([], [
                alert for alert in self._run_network_alerts(checker)
                if alert["severity"] != "RECOVERED"])

    def test_threshold_defaults_when_config_keys_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = self._checker(tmp, {"leaf1": [
                {"ts": time.time() - 120, "vrf": "default",
                 "neighbor": "swp3", "rate": 65.0, "above_quiet": 45.0,
                 "severity": "warning"},
            ]}, thresholds={})
            (alert,) = self._run_network_alerts(checker)
            # 45/min above quiet sits between the 30/120 code defaults.
            self.assertEqual("WARNING", alert["severity"])

    def test_stale_collection_skips_storm_evaluation(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = self._checker(tmp, {"leaf1": [
                {"ts": time.time() - 120, "vrf": "default",
                 "neighbor": "swp3", "rate": 150.0, "severity": "critical"},
            ]}, data_status="stale")
            self.assertIsNone(checker.get_device_bgp_update_storms("leaf1"))
            self.assertEqual([], self._run_network_alerts(checker))

    def test_pre_upgrade_history_without_update_storms(self):
        with tempfile.TemporaryDirectory() as tmp:
            checker = self._checker(tmp, {"leaf1": []})
            payload = json.loads(
                (Path(tmp) / "bgp_history.json").read_text())
            del payload["update_storms"]
            (Path(tmp) / "bgp_history.json").write_text(json.dumps(payload))
            self.assertEqual(
                {}, checker.get_device_bgp_update_storms("leaf1"))
            self.assertFalse(checker.had_error)


class AiCorrelateFlapTests(unittest.TestCase):
    def test_fresh_flap_events_surface_and_stale_are_gated(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            (Path(tmp) / "bgp_history.json").write_text(json.dumps({
                "current_bgp_stats": {},
                "flap_events": {
                    "leaf1": [
                        {"ts": now - 300, "vrf": "default",
                         "neighbor": "swp3", "count": 2},
                        {"ts": now - 3 * 3600, "vrf": "default",
                         "neighbor": "swp9", "count": 9},
                    ],
                },
            }), encoding="utf-8")
            anomalies = ai_correlate._collect_bgp(tmp, now)
            flaps = [a for a in anomalies if a["metric"] == "session_flaps"]
            (anomaly,) = flaps
            self.assertEqual("leaf1", anomaly["device"])
            self.assertEqual("swp3", anomaly["port"])
            self.assertEqual(2, anomaly["value"])
            self.assertEqual("WARNING", ai_correlate.severity_for(anomaly))


if __name__ == "__main__":
    unittest.main()
