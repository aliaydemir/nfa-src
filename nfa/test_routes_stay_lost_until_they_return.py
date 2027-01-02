#!/usr/bin/env python3
"""A VRF without its BGP routes is critical until some of them are back.

It was critical in the one scan that saw the loss. Ten minutes later its row
said "current" in green, with 0 routes.
"""

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_alerts  # noqa: E402
import process_routes_data as routes  # noqa: E402

DAY = 86400


class LostRoutesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "fabric-tables").mkdir()
        self.start = int(time.time()) - 20 * DAY
        self.switches, self.blue, self.messages = ["leaf-01"], 1, []

    def scan(self, minute, again=False, status="current", **vrfs):
        """The rows after a scan at that minute: {vrf: (severity, BGP routes, note)}."""
        stamp = datetime.fromtimestamp(self.start + 60 * minute, timezone.utc).isoformat()
        (self.root / "fabric-tables/leaf-01.json").write_text(json.dumps({
            "routes": {vrf: [{"prefix": f"10.{number}.0.0/16", "protocol": "bgp"} for number in range(bgp)]
                       + [{"prefix": "192.0.2.0/24", "protocol": "kernel"}] for vrf, bgp in vrfs.items()},
            "_collection": {"status": status, "last_success": stamp}}) if status == "current" else
            (self.root / "fabric-tables/leaf-01.json").read_text().replace('"status": "current"', '"status": "stale"'))
        for other in self.switches[1:]:
            path = self.root / f"fabric-tables/{other}.json"
            blue = self.blue.get(other) if isinstance(self.blue, dict) else self.blue
            path.write_text(json.dumps({
                "routes": {"blue": [{"prefix": "10.9.0.0/16", "protocol": "bgp" if blue else "kernel"}]},
                "_collection": {"status": "current", "last_success": stamp}}) if blue is not None else
                path.read_text().replace('"status": "current"', '"status": "stale"'))
        (self.root / "fabric-tables/summary.json").write_text(json.dumps({"timestamp": stamp}))
        with mock.patch.object(routes, "load_managed_devices", return_value=self.switches):
            analyzer = routes.RoutesAnalyzer(str(self.root), now=self.start + 60 * minute + 5 + 60 * again)
        with contextlib.redirect_stdout(io.StringIO()):
            analyzer.analyze()
            analyzer.save_state()
        self.events = len(analyzer.events)
        counts = analyzer.summary_counts()
        self.counted, self.open = counts["route_drops_24h"], (counts["route_drops_open"], counts["vrfs_disappeared_open"])
        return {row["vrf"]: (row["severity"], row["bgp"], row["note"]) for row in analyzer.rows}

    def test_until_a_route_is_back(self):
        self.scan(0, red=9, blue=4)
        self.assertEqual(self.scan(10, red=0, blue=4), {
            "blue": ("ok", 4, ""), "red": ("critical", 0, "all BGP routes lost (9 → 0, total 10 → 1)")})
        for minute, ago in ((20, "10 min"), (60, "50 min"), (190, "3 h"), (10 + 3 * 1440, "3 d")):
            for again in (False, True):         # "Run Analysis" on the same tables
                self.assertEqual(self.scan(minute, again, red=0, blue=4)["red"],
                                 ("critical", 0, f"all BGP routes lost {ago} ago (9 → 0)"))
                self.assertEqual((self.counted, self.open), (1, (1, 0)))    # no "Route Tables Stable" after a day
        self.assertEqual(self.events, 1)
        self.assertEqual(self.scan(5000, red=1, blue=4)["red"], ("ok", 1, ""))
        self.assertEqual(self.counted, 0)
        self.assertEqual(self.scan(5010, red=0, blue=4)["red"][2], "all BGP routes lost (1 → 0, total 2 → 1)")
        self.assertEqual(self.events, 2)

    def test_a_loss_that_is_over_is_no_open_one(self):
        self.scan(0, red=9, blue=4, wide=100)
        self.assertEqual((self.scan(10, red=0, wide=40)["blue"][0], self.open), ("critical", (2, 1)))
        # The switch is not read: nothing is over
        self.scan(20, status="stale")
        self.assertEqual(self.open, (2, 1))
        self.scan(30, red=1, blue=4, wide=60)
        self.assertEqual((self.counted, self.open), (2, (1, 0)))        # 60 of 101 routes
        self.scan(40, red=1, blue=4, wide=85)
        self.assertEqual((self.counted, self.open), (2, (0, 0)))
        self.scan(50, red=1, blue=4, wide=75)                           # no fifth less than before
        self.assertEqual((self.counted, self.open), (2, (0, 0)))
        self.scan(20 + 1440, red=1, blue=4, wide=100)
        self.assertEqual((self.counted, self.open, self.events), (0, (0, 0), 3))

    def test_the_page_says_when_a_loss_is_over(self):
        """The card stayed red for a day, and nothing said that the routes were back: "Current 0"."""
        def page(minute, **vrfs):
            self.scan(minute, **vrfs)
            with mock.patch.object(routes, "load_managed_devices", return_value=self.switches):
                analyzer = routes.RoutesAnalyzer(str(self.root), now=self.start + 60 * minute + 5)
            with contextlib.redirect_stdout(io.StringIO()):
                analyzer.analyze()
                analyzer.export_html(str(self.root / "routes-analysis.html"))
            return (self.root / "routes-analysis.html").read_text()
        card = lambda text: re.search(r"summary-card (card-\w+)'[^>]*><div class='metric'>\d+</div><div class='metric-label'>ROUTE ANOMALIES", text)[1]
        page(0, red=9)
        lost = page(10, red=0)
        self.assertEqual((card(lost), "BGP routes lost (9 → 0)</td>" in lost), ("card-critical", True))
        back = page(20, red=9)
        self.assertEqual(card(back), "card-warning")
        self.assertRegex(back, r"BGP routes lost \(9 → 0\), over since ")
        page(30, red=0)
        worse = page(40)                                                # "over since" the minute in which it got worse
        self.assertIn("BGP routes lost (9 → 0), then the VRF disappeared</td>", worse)
        self.assertRegex(page(50, red=9), r"VRF disappeared, over since ")
        self.assertIn("<th>Previous</th><th>Then</th>", back)

    def test_the_timeline_says_when_a_loss_is_over(self):
        """It had "BGP routes 9 → 0" at 02:20 and nothing after it: who came at 08:00 looked for a loss that was over."""
        def timeline():
            events = json.loads((self.root / "events/routes.json").read_text())["events"]
            return [((event["ts"] - self.start) // 60, event["severity"], event["object"], event["kind"], event["detail"]) for event in events]
        self.scan(0, red=9, blue=4, wide=100, old=3)
        self.scan(10, red=0, wide=40)                                   # blue and old are gone as well
        lost = timeline()
        self.assertEqual({row[3] for row in lost}, {"route-drop", "vrf-disappeared"})
        self.scan(20, status="stale")
        self.scan(30, red=1, blue=4, wide=60)
        back = [(30, "info", "blue", "vrf-back", "routes 0 → 5"), (30, "info", "red", "routes-back", "BGP routes 0 → 1")]
        self.assertEqual(sorted(timeline()), sorted(lost + back))
        self.scan(30, True, red=1, blue=4, wide=60)                     # "Run Analysis" on the same tables
        self.assertEqual(sorted(timeline()), sorted(lost + back))
        self.scan(40, red=1, blue=4, wide=85)
        back.append((40, "info", "wide", "routes-back", "routes 41 → 86"))
        self.scan(50, red=1, blue=4, wide=85)
        self.assertEqual(sorted(timeline()), sorted(lost + back))
        # A table whose VRF is deleted has no routes back
        self.scan(60, red=0, blue=4, wide=85)
        self.scan(70, blue=4, wide=85)
        self.assertEqual([row[2:4] for row in timeline() if row[0] >= 59], [("red", "route-drop"), ("red", "vrf-disappeared")])

    def test_a_loss_that_was_over_before_the_update_is_not_over_since_it(self):
        """0.1.85 kept no end of a loss, and 0.1.86 gave each the time of its own first scan: "Routes back" at the minute of the update, for one of last week."""
        self.scan(0, red=9, blue=4)
        self.scan(10, red=0, blue=0)
        self.scan(20, red=9, blue=0)
        self.scan(30, red=9, blue=0)
        path = self.root / "routes_events.json"
        old = json.loads(path.read_text())
        for event in old["events"]:
            for word in ("over", "back", "gone"):
                event.pop(word, None)
        long_ago = {**old["events"][0], "vrf": "red", "ts": old["events"][0]["ts"] - 5 * DAY, "sample_time": old["events"][0]["sample_time"] - 5 * DAY}
        for by_way_of in ({}, {"over": self.start + 60 * 30}):          # 0.1.85, and 0.1.86 since the scan before
            path.write_text(json.dumps({**old, "events": [{**long_ago, **by_way_of}, *({**event, **(by_way_of if event["vrf"] == "red" else {})} for event in old["events"])]}))
            self.scan(40, red=9, blue=0)
            events = {(event["vrf"], event["ts"] == long_ago["ts"]): event for event in json.loads(path.read_text())["events"]}
            minutes = lambda event: event.get("over") and (event["over"] - self.start) // 60
            self.assertEqual([(minutes(events[key]), events[key].get("back")) for key in (("red", False), ("red", True), ("blue", False))], [(20, 9), (0, None), (None, None)])
            back = [(event["ts"] - self.start) // 60 for event in json.loads((self.root / "events/routes.json").read_text())["events"] if event["kind"] == "routes-back"]
            self.assertEqual(back, [20])
        # A VRF that was gone and had come back before the update: its row on the report and on the Timeline never ended
        for minute, green in ((60, 5), (70, None), (80, 5), (90, 5)):
            self.scan(minute, red=9, blue=0, **({"green": green} if green else {}))
        state = json.loads(path.read_text())
        for event in state["events"]:
            if event["vrf"] == "green":
                self.assertEqual((event.pop("over") - self.start) // 60, 80)
                event.pop("back")
        path.write_text(json.dumps(state))
        self.scan(100, red=9, blue=0, green=5)
        self.assertEqual([((event["over"] - self.start) // 60, event["back"]) for event in json.loads(path.read_text())["events"] if event["vrf"] == "green"], [(80, 6)])
        # One that is open for longer than the samples go back ends when it ends
        for minute in range(110, 110 + 3 * 1440, 240):
            self.scan(minute, red=9, blue=0)
        self.scan(5000, red=9, blue=4)
        self.assertEqual([(event["over"] - self.start) // 60 for event in json.loads(path.read_text())["events"] if event["vrf"] == "blue"], [5000])

    def test_an_end_from_a_clock_that_was_ahead_is_moved_with_its_beginning(self):
        now = int(time.time())
        (self.root / "routes_events.json").write_text(json.dumps({"version": 1, "last_update": now + 7200, "events": [
            {"ts": now + 5400, "host": "leaf-01", "vrf": "red", "kind": "route-drop", "prev": 9, "current": 0, "over": now + 6600, "back": 9},
            {"ts": now - 5400, "host": "leaf-01", "vrf": "blue", "kind": "route-drop", "prev": 9, "current": 0, "over": now - 600}]}))
        with mock.patch.object(routes, "load_managed_devices", return_value=self.switches):
            events = routes.RoutesAnalyzer(str(self.root), now=now).events
        self.assertEqual([(event["ts"] - now, event["over"] - now) for event in events], [(-1800, -600), (-5400, -600)])

    def test_one_route_of_a_hundred_is_not_the_table(self):
        self.scan(0, red=100)
        self.scan(10, red=0)
        self.assertEqual(self.scan(20, red=1)["red"][0], "ok")
        self.assertEqual(self.open, (1, 0))
        self.scan(25, status="stale")
        self.assertEqual(self.open, (1, 0))
        self.scan(30, red=81)
        self.assertEqual(self.open, (0, 0))
        self.scan(35, status="stale")
        self.assertEqual(self.open, (0, 0))
        self.scan(40, red=0)
        self.assertEqual(self.open, (1, 0))
        self.scan(50, blue=1)           # the VRF is gone: that is one loss, not two
        self.assertEqual(self.open, (0, 1))

    def alerts(self, *story):
        """What Slack is told: [(minute, title)] for scans of (minute, {vrf: routes} or None where the switch
        is not read, the BGP routes of the other switches: one number, or {switch: number}, missing where not read)."""
        site = self.root / "site"
        if not site.exists():
            site.mkdir()
            (site / "monitor-results").symlink_to(self.root)
        (site / "notifications.yaml").write_text(
            "notifications: {enabled: true, slack: {enabled: true, webhook: 'https://example.invalid/x'}}\n"
            "alert_strategy: {mode: immediate}\n")
        sent = []
        for minute, vrfs, *others in story:
            self.blue = others[0] if others else 1
            self.scan(minute, status="current" if vrfs is not None else "stale", **(vrfs or {}))
            now = self.start + 60 * minute + 65
            with mock.patch.object(routes, "load_managed_devices", return_value=self.switches), \
                    mock.patch("time.time", lambda: now), contextlib.redirect_stdout(io.StringIO()):
                analyzer = routes.RoutesAnalyzer(str(self.root), now=now)
                analyzer.analyze()
                analyzer.export_html(str(self.root / "routes-analysis.html"))
                checker = check_alerts.NFAAlerts(str(site))
                checker.send_notification = lambda title, message, severity, device, alert_type="": (
                    sent.append((minute, severity, title)) or self.messages.append(message) or True)
                self.assertTrue(checker.check_routes_alerts() or vrfs is None)
            if minute == 10 and vrfs == {"red": 0, "blue": 4}:
                rows = re.findall(r"<td class='mono'>(\w+)</td><td><span class='badge badge-(\w+)", (self.root / "routes-analysis.html").read_text())
                self.assertEqual(rows, [("red", "red"), ("blue", "green")])
        return [(minute, title) for minute, _severity, title in sent]

    def test_the_alert_is_told_once_and_ends_with_the_loss(self):
        day, lost, stable = 1440, "Route Table Anomalies", "Route Tables Stable"
        self.assertEqual(self.alerts(
            (0, {"red": 9, "blue": 4}), (10, {"red": 0, "blue": 4}), (20, {"red": 0, "blue": 4}),
            (day + 20, {"red": 0, "blue": 4}), (2 * day, {"red": 0, "blue": 0}), (2 * day + 10, {"red": 0, "blue": 4}),
            (3 * day + 20, {"red": 0, "blue": 4}), (4 * day, {"red": 9, "blue": 4}), (4 * day + 10, {"red": 9, "blue": 4}),
        ), [(10, lost), (2 * day, lost), (4 * day, stable)])

    def test_the_end_is_told_when_the_routes_are_back_and_not_a_day_later(self):
        lost, stable, up = "Route Table Anomalies", "Route Tables Stable", {"red": 9, "blue": 4}
        # Half an hour lies between two messages about one thing
        self.assertEqual(self.alerts((0, up), (10, {"red": 0, "blue": 0}), (20, up), (30, up), (50, up), (90, up),
                                     (100, {"blue": 4}), (140, {"blue": 4}), (150, up), (200, up)),
                         [(10, lost), (50, stable), (100, lost), (150, stable)])
        told = [message.partition(";" if "No VRF" in message else "; stale")[0] for message in self.messages]
        self.assertEqual(told, ["2 VRFs without their BGP routes (leaf-01 blue, leaf-01 red)", "No VRF is without its routes",
                                "1 VRF disappeared (leaf-01 red)", "No VRF is without its routes"])
        page = (self.root / "routes-analysis.html").read_text()
        self.assertIn('data-route-drops-24h="2" data-vrfs-disappeared-24h="1" data-route-losses-open="0"', page)

    def test_what_is_given_up_is_not_called_back(self):
        day, up = 1440, {"red": 9, "blue": 4, "wide": 100}
        self.assertEqual(self.alerts((0, up), (10, {"blue": 4, "wide": 100}), (day, {"blue": 4, "wide": 100}), (day + 20, {"blue": 4, "wide": 100}),
                                     (3 * day, up), (3 * day + 10, {**up, "blue": 0}), (10 * day + 20, {**up, "blue": 0}), (10 * day + 60, {**up, "blue": 0}),
                                     (12 * day, {**up, "blue": 0, "wide": 0}), (12 * day + 40, {**up, "blue": 0, "wide": 1}), (12 * day + 80, {**up, "blue": 0})),
                         [(10, "Route Table Anomalies"), (day + 20, "Route Table Anomalies Cleared"),
                          (3 * day + 10, "Route Table Anomalies"), (10 * day + 20, "Route Table Anomalies Cleared"),
                          (12 * day, "Route Table Anomalies"), (12 * day + 80, "Route Tables Stable")])
        self.assertEqual([message.partition("; stale")[0] for message in self.messages], [
            "1 VRF disappeared (leaf-01 red)", "Not back and no longer counted: 1 gone for a day (leaf-01 red)",
            "1 VRF without its BGP routes (leaf-01 blue)", "Not back and no longer counted: 1 without BGP routes for a week (leaf-01 blue)",
            "1 VRF without its BGP routes (leaf-01 wide)", "No VRF is without its routes"])

    def test_a_vrf_that_loses_its_routes_every_other_scan_is_told_once(self):
        up, story = {"red": 9, "blue": 4}, [(0, {"red": 9, "blue": 4})]
        for scan in range(1, 30):
            story.append((10 * scan, {**up, "red": 0} if scan % 2 else up))
        # Last seen in the scan of 290; another VRF is another fault. Red comes and goes as far as
        # anybody knows: its second end waits for an hour as well
        self.assertEqual(self.alerts(*story, *((minute, up) for minute in range(300, 380, 10)), (420, {**up, "red": 0}), (430, up), (440, {**up, "blue": 0}),
                                     (470, up), (480, up)),
                         [(10, "Route Table Anomalies"), (350, "Route Tables Stable"), (420, "Route Table Anomalies"),
                          (440, "Route Table Anomalies"), (480, "Route Tables Stable")])

    def test_the_newest_loss_is_named_first(self):
        up = {vrf: 5 for vrf in ("a", "b", "c", "d", "e")}
        self.alerts((0, up), (10, {**up, "a": 0, "b": 0, "c": 0}), (60, {**up, "a": 0, "b": 0, "c": 0, "e": 0}))
        self.assertEqual(self.messages[-1].partition("; stale")[0], "4 VRFs without their BGP routes (leaf-01 e, leaf-01 a, leaf-01 b (+1 more))")

    def test_routes_that_come_back_one_after_the_other_are_no_new_alarm(self):
        day, up, down = 1440, {"red": 9, "blue": 4, "green": 5}, {"red": 0, "blue": 0, "green": 0}
        self.assertEqual(self.alerts(
            (0, up), (10, down), (60, {**down, "red": 9}), (day + 20, {**down, "red": 9}), (day + 60, {**up, "blue": 0}),
            (day + 70, {**up, "blue": 0}), (day + 120, up)), [(10, "Route Table Anomalies"), (day + 120, "Route Tables Stable")])

    def test_an_outage_that_grows_is_told_and_its_parts_end_in_silence(self):
        # Three losses within the half hour between two messages
        day, up = 1440, {"red": 9, "blue": 4, "green": 5, "pink": 6}
        gone = lambda *names: {**up, **dict.fromkeys(names, 0)}
        self.assertEqual(self.alerts(
            (0, up), (10, gone("red")), (20, gone("red", "blue")), (30, gone("red", "blue", "green")), (45, gone("red", "blue", "green")),
            (day + 60, gone("red", "blue", "green")), (day + 100, gone("red", "blue")), (day + 140, gone("red")),
            (day + 180, gone("red", "pink")), (day + 220, up), (2 * day + 200, up)),
            [(10, "Route Table Anomalies"), (45, "Route Table Anomalies"), (day + 180, "Route Table Anomalies"),
             (day + 220, "Route Tables Stable")])

    def test_a_switch_that_is_not_read_does_not_have_its_routes_back(self):
        day, lost = 1440, "Route Table Anomalies"
        self.switches = ["leaf-01", "leaf-02"]
        self.assertEqual(self.alerts(
            (0, {"red": 9}), (10, {"red": 0}), (3 * day, {"red": 0}), (3 * day + 10, None), (3 * day + 20, {"red": 0}),
            (4 * day, {"red": 9})), [(10, lost), (4 * day, "Route Tables Stable")])
        # After two days without the switch nobody waits any more
        self.assertEqual(self.alerts(
            (5 * day, {"red": 0}), (6 * day, None), (7 * day - 10, None), (7 * day + 10, None)),
            [(5 * day, lost), (7 * day + 10, "Route Table Anomalies Cleared")])
        # When it is read again with its loss, another one has been told since
        self.assertEqual(self.alerts(
            (7 * day + 50, None, 0), (7 * day + 90, {"red": 0}, 0), (7 * day + 130, {"red": 0}),
            (8 * day + 60, {"red": 0}), (9 * day, {"red": 9})),
            [(7 * day + 50, lost), (7 * day + 90, lost), (9 * day, "Route Tables Stable")])

    def test_switches_that_come_back_one_by_one_with_their_loss_are_told_each(self):
        day, lost, stable = 1440, "Route Table Anomalies", "Route Tables Stable"
        self.switches = ["leaf-01", "leaf-02", "leaf-03", "leaf-04"]
        up, first, both = {"leaf-04": 1}, {"leaf-04": 1, "leaf-02": 0}, {"leaf-04": 1, "leaf-02": 0, "leaf-03": 0}
        self.assertEqual(self.alerts(
            (0, {"red": 9}), (10, {"red": 0}, both), (20, None, up), (2 * day + 30, None, up), (3 * day, {"red": 0}, up),
            (3 * day + 60, {"red": 0}, first), (3 * day + 70, {"red": 0}, first), (3 * day + 120, {"red": 0}, both),
            (3 * day + 200, {"red": 0}, both), (3 * day + 240, {"red": 0}), (4 * day, {"red": 9})),
            [(10, lost), (2 * day + 30, "Route Table Anomalies Cleared"), (3 * day, lost), (3 * day + 60, lost),
             (3 * day + 120, lost), (4 * day, stable)])

    def test_a_corrected_clock_tells_no_known_loss_again(self):
        self.assertEqual(self.alerts((0, {"red": 9}), (10, {"red": 0}), (50, {"red": 0})), [(10, "Route Table Anomalies")])
        self.start -= 7200
        self.assertEqual(self.alerts((60, {"red": 0}), (100, {"red": 0}), (200, {"red": 0})), [])
        self.assertEqual(self.alerts((300, {"red": 9}), (1700, {"red": 9})), [(300, "Route Tables Stable")])

    def test_a_loss_older_than_the_kept_samples_is_known_when_the_vrf_was_away(self):
        self.scan(0, red=9, blue=4)
        self.scan(10, red=0, blue=4)
        shard = self.root / "routes-history/leaf-01.json"
        self.scan(2 * 1440, red=0, blue=4)
        document = json.loads(shard.read_text())
        document["history"] = document["history"][-1:]
        shard.write_text(json.dumps(document))
        self.assertEqual(self.scan(2 * 1440 + 10, blue=4)["red"][0], "critical")
        self.assertEqual(self.scan(2 * 1440 + 20, red=0, blue=4)["red"], ("critical", 0, "all BGP routes lost 2 d ago (9 → 0)"))
        self.assertEqual((self.events, self.counted), (2, 1))

    def test_a_loss_that_the_last_sample_does_not_know(self):
        self.scan(0, red=9, blue=4)
        self.scan(10, red=0, blue=4)
        # A release up to 0.1.83 made the last scan
        shard = self.root / "routes-history/leaf-01.json"
        document = json.loads(shard.read_text())
        self.assertEqual(document["history"][-1]["vrfs"]["red"].pop("lost")["bgp"], 9)
        shard.write_text(json.dumps(document))
        self.assertEqual(self.scan(20, red=0, blue=4)["red"], ("critical", 0, "all BGP routes lost 10 min ago (9 → 0)"))
        # The VRF was removed and made again
        self.assertEqual(self.scan(30, blue=4)["red"][0], "critical")
        self.assertEqual(self.scan(40, red=0, blue=4)["red"], ("critical", 0, "all BGP routes lost 30 min ago (9 → 0)"))
        self.assertEqual((self.scan(50, red=2, blue=4)["red"][0], self.scan(60, blue=4)["red"][0]), ("ok", "critical"))
        self.assertEqual(self.scan(70, red=0, blue=4)["red"], ("critical", 0, "all BGP routes lost (2 → 0)"))
        self.assertEqual((self.scan(80, red=0, blue=4)["red"][2], self.counted), ("all BGP routes lost 10 min ago (2 → 0)", 2))
        self.assertEqual(self.events, 4)            # two losses, and gone twice

    def test_a_vrf_that_never_had_a_route_is_none_that_lost_them(self):
        for minute in (0, 10, 20):
            self.assertEqual(self.scan(minute, red=0), {"red": ("ok", 0, "")})

    def test_what_stays_so_for_a_week_was_meant(self):
        self.scan(0, red=9)
        self.scan(10, red=0)
        self.assertEqual(self.scan(10 + 7 * 1440 - 10, red=0)["red"][0], "critical")
        self.assertEqual(self.scan(10 + 7 * 1440, red=0)["red"], ("ok", 0, ""))
        self.assertEqual(self.counted, 0)
        self.assertEqual(self.scan(20 + 7 * 1440, red=0)["red"], ("ok", 0, ""))

    def test_a_vrf_that_is_gone_is_shown_for_a_day(self):
        self.scan(0, red=9, blue=4)
        self.assertEqual(self.scan(10, blue=4)["red"], ("critical", 0, "VRF disappeared (had 10 routes)"))
        self.assertEqual(self.scan(130, blue=4)["red"], ("critical", 0, "VRF disappeared 2 h ago (had 10 routes)"))
        self.assertEqual(self.events, 1)
        self.assertEqual(self.scan(140, red=9, blue=4)["red"], ("ok", 9, ""))
        self.scan(150, blue=4)
        self.assertNotIn("red", self.scan(150 + 1440, blue=4))
        self.assertEqual(self.events, 2)

    def test_the_history_of_an_older_version_is_read(self):
        self.scan(0, red=9)
        shard = self.root / "routes-history/leaf-01.json"
        document = json.loads(shard.read_text())
        self.assertEqual(document["history"][-1]["vrfs"], {"red": {"total": 10, "bgp": 9, "hosts": 0}})
        del document["history"][-1]["vrfs"]["red"]["hosts"]
        shard.write_text(json.dumps(document))
        self.scan(10, red=0)
        document = json.loads(shard.read_text())
        self.assertEqual(document["history"][-1]["vrfs"]["red"]["lost"], {"bgp": 9, "at": self.start + 600})


class TenantTests(unittest.TestCase):
    """In the VRF of a tenant EVPN has a route for each host behind another switch, and one for its VTEP."""

    LEAVES = ["leaf-01", "leaf-02", "leaf-03"]

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "monitor-results"
        (self.root / "fabric-tables").mkdir(parents=True)
        (self.root / "summary").mkdir()
        self.start = int(time.time()) - 20 * DAY

    def scan(self, minute, tables, networks=(), files=None, files_at=None, neighbors={}):
        """*tables*: {leaf: (hosts behind others, hosts of its own) in the VRF blue, or None where it has no such VRF}. What is told."""
        at = self.start + 60 * minute
        stamp = datetime.fromtimestamp(at, timezone.utc).isoformat()
        for leaf, table in tables.items():
            bgp = lambda prefix, via: {"prefix": prefix, "nexthop": via, "interface": "vlan4001_l3", "protocol": "bgp"}
            routes_of = {"default": [{"prefix": f"10.0.0.{number}", "nexthop": "ECMP", "protocol": "bgp"} for number in range(3)]}
            if table is not None:
                routes_of["blue"] = [bgp(f"10.1.{host >> 8}.{host & 255}", "10.0.0.9") for host in table[0]] + [bgp("10.0.0.9", "10.0.0.9")] * bool(table[0]) \
                    + [bgp(network, "ECMP") for network in networks] + [{"prefix": "10.1.0.0/16", "protocol": "kernel"}]
            (self.root / f"fabric-tables/{leaf}.json").write_text(json.dumps({
                "routes": routes_of, "arp": [{"ip": f"10.1.{host >> 8}.{host & 255}", "mac": f"02:00:00:00:00:{host:02x}", "vrf": "blue", "state": "REACHABLE"}
                                             for host in (table or ((), ()))[1]] + list(neighbors.get(leaf, ())),
                "mac": [{"mac": f"02:00:00:00:00:{host:02X}", "interface": f"swp{host}", "vlan": "10"} for host in (table or ((), ()))[1]] + [
                    {"mac": "02:00:00:00:00:15", "interface": "vxlan48", "vlan": "10", "remote": True}],
                "_collection": {"status": "current", "last_success": stamp}}))
        (self.root / "fabric-tables/summary.json").write_text(json.dumps({"timestamp": stamp}))
        if files is not None:
            (self.root.parent / "lldp-results").mkdir(exist_ok=True)
            sidecar = self.root.parent / "lldp-results/lldp_neighbors.json"
            sidecar.write_text(json.dumps({"version": 1, "file_vrfs": files}))
            os.utime(sidecar, (at + (files_at or 0),) * 2)
        with mock.patch.object(routes, "load_managed_devices", return_value=self.LEAVES):
            analyzer = routes.RoutesAnalyzer(str(self.root), now=at + 5)
        with contextlib.redirect_stdout(io.StringIO()):
            analyzer.analyze()
            analyzer.save_state()
        self.told = [(event["host"], event["vrf"], event["kind"], event["prev"], event["current"]) for event in analyzer.events]
        self.given_up = analyzer.given_up
        self.open_losses = [event["host"] for event in analyzer._open_events()]
        return {row["host"]: row["note"] for row in analyzer.rows if row["severity"] == "critical"}

    def test_the_last_host_behind_another_leaf_is_switched_off(self):
        """Critical for a week on every leaf of the VRF, for a server that somebody had shut down."""
        # Host 1 is behind leaf-01, host 2 behind leaf-02. Leaf-03 has none of its own
        self.assertEqual(self.scan(0, {"leaf-01": ([2], [1]), "leaf-02": ([1], [2]), "leaf-03": ([1, 2], [])}), {})
        for minute in (10, 20, 1440):
            self.assertEqual(self.scan(minute, {"leaf-01": ([], [1]), "leaf-02": ([1], []), "leaf-03": ([1], [])}), {})
        for minute in (1450, 1460):
            self.assertEqual(self.scan(minute, {"leaf-01": ([], []), "leaf-02": ([], []), "leaf-03": ([], [])}), {})
        self.assertEqual(self.told, [])
        # It comes back, and leaf-03 does not hear of it
        for minute, expected in ((1470, {}), (1480, {"leaf-03": "all BGP routes lost (2 → 0)"}), (1490, {"leaf-03": "all BGP routes lost 10 min ago (2 → 0)"})):
            self.assertEqual(self.scan(minute, {"leaf-01": ([2], [1]), "leaf-02": ([1], [2]), "leaf-03": ([], [])}), expected)

    def test_a_vrf_without_hosts_for_weeks(self):
        self.scan(0, {leaf: ([2], [1]) for leaf in self.LEAVES})
        for day in (0, 1, 3, 6, 7, 8, 9, 20):
            self.assertEqual(self.scan(10 + 1440 * day, {leaf: ([], []) for leaf in self.LEAVES}), {}, day)
        self.assertEqual(self.told, [])

    def test_a_leaf_that_lost_the_routes_of_hosts_that_are_there(self):
        good = {"leaf-01": ([2], [1]), "leaf-02": ([1], [2]), "leaf-03": ([1, 2], [])}
        bad = {**good, "leaf-03": ([], [])}
        self.scan(0, good)
        self.assertEqual(self.scan(10, bad), {})            # the others may not have been read at the same moment
        self.assertEqual(self.scan(20, bad), {"leaf-03": "all BGP routes lost (3 → 0)"})
        self.assertEqual(self.told, [("leaf-03", "blue", "route-drop", 4, 1)])
        self.assertEqual(self.scan(30, good), {})
        # A second site has the same VRF, and its hosts never were in reach
        (self.root / "summary/evpn-summary.json").write_text(json.dumps({"peers": {"leaf-01": ["spine-a"], "leaf-02": ["spine-a"], "leaf-03": ["spine-b"]}}))
        for minute in (40, 50):
            self.assertEqual(self.scan(minute, bad), {})
        # The default route went as well: that is no host
        self.scan(60, good, networks=["0.0.0.0/0"])
        self.assertEqual(self.scan(70, bad), {leaf: note for leaf, note in {"leaf-03": "all BGP routes lost (4 → 0, total 5 → 1)"}.items()})

    def test_a_tenant_in_two_racks(self):
        """When they lose each other nobody has a route to any of its hosts, and nobody was told."""
        good, lost = {"leaf-01": ([21, 22], [11, 12]), "leaf-02": ([11, 12], [21, 22])}, {"leaf-01": ([], [11, 12]), "leaf-02": ([], [21, 22])}
        both = {"leaf-01": "all BGP routes lost (3 → 0)", "leaf-02": "all BGP routes lost (3 → 0)"}
        one = {"leaf-01": both["leaf-01"]}
        scan = lambda minute, tables, **more: self.scan(minute, {**tables, "leaf-03": None}, **more)
        self.assertEqual([scan(0, good), scan(10, lost), scan(20, lost)], [{}, {}, both])
        self.assertEqual([scan(30, good), scan(40, {**good, "leaf-01": lost["leaf-01"]}), scan(50, {**good, "leaf-01": lost["leaf-01"]})], [{}, {}, one])
        # The hosts of the other rack are switched off: what is left there does not count
        # The kernel keeps a neighbor for weeks, and its port has no MAC address any more
        for state in ({"mac": "", "state": "FAILED"}, {"mac": "02:00:00:00:00:0b", "state": "NOARP", "extern_learn": True}, {"mac": "02:00:00:00:00:15", "state": "STALE"}):
            gone = {"leaf-02": [{"ip": f"10.1.0.{host}", "vrf": "blue", **state} for host in (21, 22)]}
            off = {"leaf-01": ([], [11, 12]), "leaf-02": ([11, 12], [])}
            self.assertEqual([scan(60, good), scan(70, off, neighbors=gone), scan(80, off, neighbors=gone)], [{}] * 3, state)
        # Nor does a neighbor to which no other leaf ever had a route, in a VLAN of that leaf alone
        alone = {"leaf-02": [{"ip": "10.9.0.1", "mac": "02:00:00:00:00:09", "vrf": "blue", "state": "REACHABLE"}]}
        self.assertEqual([scan(90, good, neighbors=alone), scan(100, off, neighbors=alone), scan(110, off, neighbors=alone)], [{}] * 3)
        # The hosts are kept for the next two scans and not for the 288 of the history
        kept = [sample["vrfs"]["blue"].get("names") for sample in json.loads((self.root / "routes-history/leaf-02.json").read_text())["history"]]
        self.assertEqual((kept[:-2], kept[-2:]), ([None] * (len(kept) - 2), [["10.1.0.11", "10.1.0.12"]] * 2))

    def test_a_third_of_the_hosts_is_switched_off_each_evening(self):
        day, night = list(range(1, 201)), list(range(1, 131))
        for minute, hosts in ((0, day), (600, night), (1400, day), (2000, night)):
            self.assertEqual(self.scan(minute, {leaf: (hosts, []) for leaf in self.LEAVES}), {})
        # The networks of the provider are not hosts
        provider = [f"172.16.{number}.0/24" for number in range(100)]
        self.scan(2010, {leaf: (night, []) for leaf in self.LEAVES}, networks=provider)
        self.assertEqual(self.scan(2020, {leaf: (day, []) for leaf in self.LEAVES}, networks=provider[:60]), {leaf: "route count dropped 101 → 61" for leaf in self.LEAVES})
        self.assertEqual(self.scan(2030, {leaf: ([], []) for leaf in self.LEAVES}, networks=provider[:85]), {})

    def test_a_few_networks_among_many_hosts(self):
        """60 routes fell to 4, and nobody was told: without the 47 hosts the table was too small to be judged."""
        hosts, networks = list(range(1, 48)), [f"172.16.{number}.0/24" for number in range(11)]
        tables = lambda many: {"leaf-01": (hosts, []), "leaf-02": (hosts, []), "leaf-03": (hosts[:many], [])}
        self.assertEqual(self.scan(0, tables(47), networks=networks), {})
        self.assertEqual(self.scan(10, tables(0), networks=networks), {})                   # only the hosts went
        self.scan(20, tables(47), networks=networks)
        self.assertEqual(self.scan(30, tables(47), networks=networks[:5]), {})              # only some networks
        self.assertEqual((self.told, self.open_losses), ([], []))
        self.scan(40, tables(47), networks=networks)
        self.assertEqual(self.scan(50, {leaf: ([], []) for leaf in self.LEAVES}, networks=networks[:3]), {leaf: "route count dropped 60 → 4" for leaf in self.LEAVES})
        self.assertEqual(self.told, [(leaf, "blue", "route-drop", 60, 4) for leaf in self.LEAVES])
        # It is over with the networks, not with the hosts
        self.scan(60, {leaf: (hosts, []) for leaf in self.LEAVES}, networks=networks[:3])
        self.assertEqual(self.open_losses, self.LEAVES)
        self.scan(70, {leaf: ([], []) for leaf in self.LEAVES}, networks=networks)
        self.assertEqual((self.open_losses, len(self.told)), ([], 3))

    def test_the_hosts_of_others_behind_a_default_route(self):
        """One leaf lost its routes to sixty hosts and kept the default route: the networks were the same, and nobody was told."""
        hosts, networks = list(range(1, 61)), ["0.0.0.0/0"]
        tables = lambda *fewer, left=(), others=hosts: {leaf: (list(left) if leaf in fewer else others, []) for leaf in self.LEAVES}
        scan = lambda minute, *fewer, **more: self.scan(minute, tables(*fewer, **more), networks=networks)
        self.assertEqual([scan(0), scan(10, "leaf-01"), scan(20, "leaf-01")], [{}, {}, {"leaf-01": "route count dropped 63 → 2"}])
        self.assertEqual((self.told, self.open_losses), ([("leaf-01", "blue", "route-drop", 63, 2)], ["leaf-01"]))
        self.assertEqual((scan(30, "leaf-01"), self.open_losses, len(self.told)), ({}, ["leaf-01"], 1))
        self.assertEqual((scan(40), self.open_losses, len(self.told)), ({}, [], 1))
        # A third of them is enough. In the evening they are off for everybody
        self.assertEqual([scan(50, "leaf-02", left=range(1, 41)), scan(60, "leaf-02", left=range(1, 41))], [{}, {"leaf-02": "route count dropped 63 → 43"}])
        scan(70)
        self.assertEqual([scan(minute, others=list(range(1, 11))) for minute in (80, 90, 600)], [{}] * 3)
        # In the morning they are back, for two of the three leaves
        self.assertEqual([scan(700, "leaf-03", left=range(1, 11)), scan(710, "leaf-03", left=range(1, 11))][1], {"leaf-03": "route count dropped 63 → 13"})
        kept = [sorted({*sample["vrfs"]["blue"]} & {"names", "fewer"}) for sample in json.loads((self.root / "routes-history/leaf-03.json").read_text())["history"]]
        self.assertEqual(kept[:-2], [[]] * (len(kept) - 2))

    def test_a_vrf_that_was_deleted_on_purpose(self):
        """It had "disappeared" for a day, on every leaf."""
        here, gone = {leaf: ([2], [1]) for leaf in self.LEAVES}, dict.fromkeys(self.LEAVES)
        files = lambda *vrfs: {leaf: ["mgmt", *vrfs] for leaf in self.LEAVES}
        self.scan(0, here, files=files("blue"))
        self.assertEqual(self.scan(10, gone, files=files(), files_at=3), {})
        self.assertEqual((self.told, {kind for _host, _vrf, kind in self.given_up}, len(self.given_up)), ([], {"vrf-deleted"}, 3))
        self.assertEqual(self.scan(20, gone, files=files()), {})
        # Somebody took it away by hand: its file still has it. Or the file was read before, or not at all
        for minute, more in ((40, {"files": files("blue")}), (60, {"files": files(), "files_at": -60}), (80, {"files": {}})):
            self.scan(minute, here)
            self.assertEqual(self.scan(minute + 10, gone, **more), {leaf: "VRF disappeared (had 3 routes)" for leaf in self.LEAVES})
        # Its file follows
        self.assertEqual(self.scan(100, gone, files=files()), {})
        # On one leaf alone: a rollout that was wrong, and its hosts are cut off until it is back
        one, lost = {**files("blue"), "leaf-02": ["mgmt"]}, "VRF disappeared%s (had 3 routes)"
        self.scan(120, here, files=files("blue"))
        for minute, since in ((130, ""), (140, " 10 min ago"), (600, " 7 h ago")):
            self.assertEqual(self.scan(minute, {**here, "leaf-02": None}, files=one, files_at=3), {"leaf-02": lost % since})
        self.assertEqual(self.given_up, [])
        # Another site has the same VRF: that says nothing
        (self.root / "summary/evpn-summary.json").write_text(json.dumps({"peers": {"leaf-01": ["spine-a"], "leaf-02": ["spine-b"], "leaf-03": ["spine-a"]}}))
        self.assertEqual(self.scan(610, {**here, "leaf-02": None}, files=one, files_at=3), {})


if __name__ == "__main__":
    unittest.main()
