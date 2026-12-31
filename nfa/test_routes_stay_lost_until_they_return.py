#!/usr/bin/env python3
"""A VRF without its BGP routes is critical until some of them are back.

It was critical in the one scan that saw the loss. Ten minutes later its row
said "current" in green, with 0 routes.
"""

import contextlib
import io
import json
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
        self.assertEqual(document["history"][-1]["vrfs"], {"red": {"total": 10, "bgp": 9}})
        self.scan(10, red=0)
        document = json.loads(shard.read_text())
        self.assertEqual(document["history"][-1]["vrfs"]["red"]["lost"], {"bgp": 9, "at": self.start + 600})


if __name__ == "__main__":
    unittest.main()
