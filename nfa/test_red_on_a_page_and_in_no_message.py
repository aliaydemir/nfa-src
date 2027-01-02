#!/usr/bin/env python3
"""Three faults that a page counts in red and no message told.

A port that its switch has shut and that is in no design (BPDU guard at the port of a server), a
port that discards packets of the lossless class, and a flood of BGP updates, which only the
immediate mode told, switch by switch. Who does not walk through the pages learned of none of them.
Each is one line of the summary once two scans in a row have seen it.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import bgp_thresholds  # noqa: E402
import check_alerts  # noqa: E402
import problem_events  # noqa: E402
import process_bgp_data  # noqa: E402
import test_a_fault_that_comes_and_goes as faults  # noqa: E402
from bgp_analyzer import BGPAnalyzer  # noqa: E402
from test_bgp_flap_detection import summary_json  # noqa: E402

LLDP = """Created on 2027-01-01 12-00-00
======= leaf-01 =======
Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status
swp1 {status} spine-01 swp1 spine-01 swp1 {state}
"""


class SummaryTests(faults.Site):
    def setUp(self):
        super().setUp()
        (self.root / "lldp-results").mkdir()
        (self.root / "monitor-results/export").mkdir()

    def look(self, minute, shut=None, lost=None, read=faults.LEAVES, storms=None, mode="summary"):
        """One scan: what the switches say, the Timeline, the messages. ``shut``: {(leaf, port): who shut it}, ``lost``: {(leaf, port): packets}."""
        at, shut, lost = self.start + 60 * minute, shut or {}, lost or {}
        (self.root / "lldp-results/lldp_results.ini").write_text(LLDP.format(status="Fail" if ("leaf-01", "swp1") in shut else "Pass", state="DOWN" if ("leaf-01", "swp1") in shut else "UP"))
        neighbors = self.root / "lldp-results/lldp_neighbors.json"
        neighbors.write_text(json.dumps({"ports": {leaf: {
            **{f"swp{port}": {"oper": "UP"} for port in range(1, 9)}, **{port: {"oper": "DOWN", "shut_by": why} for (device, port), why in shut.items() if device == leaf}} for leaf in read}}))
        os.utime(neighbors, (at, at))
        (self.root / "monitor-results/export/pfc-ecn.json").write_text(json.dumps({"generated_at": at, "rows": [
            {"device": leaf, "interface": f"swp{port}", "signal": "loss", "loss_delta": lost.get((leaf, f"swp{port}"), 0)} for leaf in read for port in (5, 6)]}))
        problem_events.run(self.root / "monitor-results", self.root / "lldp-results", set(faults.LEAVES))
        reports = {"bgp": {"update_storms": storms}}
        if mode == "summary":
            return [line for _minute, _severity, lines in self.scan(minute, reports) for line in lines]
        sent = []
        (self.root / "notifications.yaml").write_text("notifications: {enabled: true, slack: {enabled: true, webhook: 'https://example.invalid/x'}}\nfrequency: {min_interval_minutes: 0, send_recovery: true}\n")
        checker = check_alerts.NFAAlerts(self.root)
        checker.get_inventory_devices = lambda: list(faults.LEAVES)
        checker.send_notification = lambda title, message, severity, device, alert_type="": (sent.append((severity, title, message)) or True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(checker.check_shut_port_alerts() and checker.check_discard_alerts())
        return sent

    def test_a_port_that_its_switch_has_shut(self):
        guard = {("leaf-03", "swp7"): "bpduguard"}
        said = [self.look(minute, shut) for minute, shut in ((0, {}), (10, guard), (20, guard), (30, guard), (40, {**guard, ("leaf-03", "swp8"): "bpduguard"}), (80, {**guard, ("leaf-03", "swp8"): "bpduguard"}))]
        self.assertEqual(said, [[], [], ["[CRITICAL] Shut by the switch itself: leaf-03 swp7 (bpduguard)"], [], [],
                                ["[CRITICAL] Shut by the switch itself: leaf-03 swp8 (bpduguard); leaf-03 swp7 (bpduguard)"]])

    def test_a_port_of_the_design_is_a_failed_cable_already(self):
        shut = {("leaf-01", "swp1"): "link flap protection"}
        self.look(0)
        self.assertEqual([self.look(minute, shut) for minute in (10, 20, 30)], [[]] * 3)

    def test_all_ports_of_a_leaf_are_one(self):
        """Its uplinks are gone, and link tracking has shut every port of its servers."""
        shut = {("leaf-04", f"swp{port}"): "link tracking" for port in range(2, 9)}
        self.look(0)
        said = [self.look(minute, shut) for minute in (10, 20, 30)]
        self.assertEqual(said[2] or said[1], ["[CRITICAL] Shut by the switch itself: leaf-04 swp2, swp3, swp4 (+4 more) (link tracking)"])

    def test_discards_are_none_or_some(self):
        one, two = {("leaf-05", "swp5"): 1200}, {("leaf-05", "swp5"): 30, ("leaf-06", "swp6"): 8}
        self.look(0)
        self.assertEqual([self.look(10, lost=one), self.look(20), self.look(30, lost=one)], [[]] * 3)        # never two scans in a row
        self.assertEqual(self.look(40, lost=two), ["[CRITICAL] PFC/ECN: packets discarded at 1 port (leaf-05 swp5)"])
        self.assertEqual([self.look(50, lost=two), self.look(60, lost=two)], [[], []])                     # one port more is no news

    def test_a_storm_of_bgp_updates(self):
        storm = {"switches": {"leaf-01": 8, "leaf-02": 4, "leaf-03": 4, "leaf-04": 2}, "sessions": 18, "rate": 60, "severity": "warning"}
        self.look(0)
        self.assertEqual(self.look(10, storms=storm), ["[WARNING] BGP: update storm on leaf-01, leaf-02, leaf-03 (+1 more): 18 sessions, up to 60 messages a minute more than usual"])
        self.assertEqual(self.look(20, storms={**storm, "sessions": 31, "rate": 70, "source": {"routes": [["172.31.79.0/31", "leaf-06"]], "count": 1}}), [])
        self.assertEqual(self.look(60, storms={**storm, "severity": "critical", "rate": 400, "source": {"routes": [["172.31.79.0/31", "leaf-06"]], "count": 1}}),
                         ["[CRITICAL] BGP: update storm on leaf-01, leaf-02, leaf-03 (+1 more): 18 sessions, up to 400 messages a minute more than usual; 172.31.79.0/31 from leaf-06 comes and goes"])

    def test_the_messages_of_the_immediate_mode(self):
        guard, lost = {("leaf-03", "swp7"): "bpduguard"}, {("leaf-05", "swp5"): 1200}
        told = [self.look(minute, shut, drops, mode="immediate") for minute, shut, drops in ((0, {}, {}), (10, guard, lost), (20, guard, lost), (30, guard, lost))]
        self.assertEqual(told, [[], [], [
            ("CRITICAL", "Port Shut by the Switch", "The switch itself has shut leaf-03 swp7 (bpduguard). See the Timeline page."),
            ("CRITICAL", "RoCE Packets Discarded", "Packets of the lossless class are discarded at 1 port (leaf-05 swp5). See the PFC/ECN page.")], []])

    def test_a_switch_that_was_not_read_is_not_over(self):
        guard = {("leaf-03", "swp7"): "bpduguard"}
        for minute in (0, 10, 20):
            self.look(minute, guard if minute else {}, mode="immediate")
        self.assertEqual(self.look(30, read=faults.LEAVES[:2], mode="immediate"), [])
        self.assertEqual(self.look(40, mode="immediate"), [("RECOVERED", "Ports Open Again", "No port is shut by its switch any more. See the Timeline page.")])


class StormTests(unittest.TestCase):
    def test_what_the_summary_gets(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        analyzer, received, said = BGPAnalyzer(folder.name), 0, []
        now = time.time() - 9000
        for step, rate in enumerate((2, 2, 60, 61, 200, 3, 60, 3, 2)):
            received += rate * 10
            analyzer.update_bgp_flap_stats("tor-a", summary_json(dropped=0, established=1, msg_rcvd=received), now=now + step * 600)
            analyzer.current_bgp_stats = {"tor-a": {"data_status": "current"}}
            storm = analyzer.open_storms()
            said.append(storm and (storm["switches"], storm["sessions"], storm["rate"], storm["severity"]))
        # From the second scan on; a quiet one in between is a breath, and the second of them its end
        self.assertEqual(said, [None, None, None, ({"tor-a": 1}, 1, 59, "warning"), ({"tor-a": 1}, 1, 198, "critical"), ({"tor-a": 1}, 1, 198, "critical"),
                                ({"tor-a": 1}, 1, 58, "critical"), ({"tor-a": 1}, 1, 58, "critical"), None])
        analyzer.current_bgp_stats = {"tor-a": {"data_status": "stale"}}
        self.assertIsNone(analyzer.open_storms())


def path(network, version, origin="4200000006", peer="10.254.0.40", neighbor="spine-01"):
    """One path as FRR prints it in the table of a switch."""
    return {"valid": True, "bestpath": True, "pathFrom": "external", "prefix": network.partition("/")[0], "prefixLen": 31, "network": network, "version": version, "weight": 0,
            "peerId": peer, "path": f"4201000000 {origin}" if origin else "", "origin": "incomplete", "nexthops": [{"ip": peer, "hostname": neighbor, "afi": "ipv4", "used": True}]}


def table(*paths):
    routes = {}
    for one in paths:
        routes.setdefault(one["network"], []).append(one)
    body = "\n,".join(f'"{network}": {json.dumps(found, separators=(",", ":"))}' for network, found in routes.items())
    return f'{{\n"default":{{\n "vrfId": 0,\n "routes": {{ {body} }} }}\n}}\n'


class SourceTests(unittest.TestCase):
    """64 sessions of 12 switches, and the counters of all of them alike: which route it is and who sends it says the table."""

    STILL = [path(f"172.16.{number}.0/31", 100 + number) for number in range(30)]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def ask(self, *tables, asked="true"):
        """The part of the collector, with a vtysh that has another table each time; "" for one that does not answer."""
        script = (SCRIPT_DIR / "monitor.sh").read_text()
        start, end = '        # Which route comes and goes: the table four times', '            echo "===BGP_CHANGES_END==="\n        fi\n'
        part = script[script.index(start):script.index(end) + len(end)]
        for number, text in enumerate(tables, 1):
            (self.root / f"table-{number}").write_text(text)
        (self.root / "sudo").write_text(f'#!/bin/sh\ncase "$*" in *ipv6*) exit 0 ;; esac\nn=$(($(cat {self.root}/asked 2>/dev/null || echo 0) + 1)); echo $n > {self.root}/asked; cat {self.root}/table-$n\n')
        (self.root / "sudo").chmod(0o755)
        text = f'_nfa_run_bounded() {{ "$@"; }}; sleep() {{ :; }}; _nfa_snapshot_dir={self.root}; STORM_ASKED={asked}\n{part}'
        answer = subprocess.run(["bash", "-c", text], capture_output=True, text=True, env={**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}"})
        self.assertEqual(answer.stderr, "")
        for path_ in self.root.glob("bgp-look-*"):
            path_.unlink()
        (self.root / "asked").unlink(missing_ok=True)
        return answer.stdout

    def source(self, text, **switches):
        """What the analysis makes of it; switches: {name: its AS}."""
        rest, changes = process_bgp_data.split_bgp_changes("summary\n" + text + "rest\n")
        self.assertEqual(rest.split(), ["summary", "rest"])
        analyzer = BGPAnalyzer(str(self.root))
        analyzer.current_bgp_stats = {name.replace("_", "-"): {"local_as": number} for name, number in {"leaf_06": "4200000006", "spine_01": "4201000000", **switches}.items()}
        analyzer.storm_changes = {"spine-01": changes}
        return analyzer.storm_source()

    def test_the_route_that_comes_and_goes(self):
        away, there = table(*self.STILL), lambda version: table(*self.STILL, path("172.31.79.0/31", version))
        text = self.ask(there(2078), away, there(2084), away)
        self.assertEqual(text.count("172.31.79.0/31"), 2)
        self.assertNotIn("172.16.", text)
        source = self.source(text)
        self.assertEqual(source, {"routes": [["172.31.79.0/31", "leaf-06"]], "count": 1})
        self.assertEqual(bgp_thresholds.source_text(source), "172.31.79.0/31 from leaf-06 comes and goes")

    def test_a_look_that_failed_is_none(self):
        """With an empty answer among the four each route was "away" once."""
        away, there = table(*self.STILL), table(*self.STILL, path("172.31.79.0/31", 7))
        self.assertEqual(self.source(self.ask(there, "", away, there))["routes"], [["172.31.79.0/31", "leaf-06"]])
        self.assertEqual(self.ask("", "", there, ""), "===BGP_CHANGES_START===\n===BGP_CHANGES_END===\n")
        self.assertEqual(self.ask(there, there, there, there), "===BGP_CHANGES_START===\nLOOKS 1234\n===BGP_CHANGES_END===\n")

    def test_which_looks_had_it(self):
        away, there = table(*self.STILL), lambda version: table(*self.STILL, path("172.31.79.0/31", version))
        lines = self.ask(there(7), "", there(8), there(8)).splitlines()
        self.assertEqual((lines[1], [line.split()[0] for line in lines[2:-1]]), ("LOOKS 134", ["1", "34"]))
        self.assertEqual([line.split()[0] for line in self.ask(there(7), away, there(7), away).splitlines()[2:-1]], ["13"])

    def storms(self, *scans, rate=60):
        """What the summary has after each: the texts of ask(), None where no switch was asked."""
        flooded, found = {"leaf-01": {"swp1": {"storm": "warning", "storm_scans": 2, "storm_rate": rate}}}, []
        for text in scans:
            analyzer = BGPAnalyzer(str(self.root))
            analyzer.current_bgp_stats = {"leaf-01": {"data_status": "current"}, "leaf-06": {"local_as": "4200000006"}}
            analyzer.flap_baselines = flooded if text != "over" else {}
            analyzer.storm_changes = {"leaf-01": process_bgp_data.split_bgp_changes(text)[1]} if text not in (None, "over") else {}
            analyzer.ask_one_of_a_storm()
            analyzer.save_bgp_history()
            storm = analyzer.open_storms()
            (self.root / "summary").mkdir(exist_ok=True)
            (self.root / "summary/bgp-summary.json").write_text(json.dumps({"update_storms": storm}))
            found.append(storm and (storm.get("source") or {}).get("count", 0))
        return found

    def test_a_busy_hour_is_forgotten_everywhere(self):
        """The messages of the immediate mode, the page and the AI read each sample of a storm."""
        busy = [self.ask(*(table(*self.STILL, *(path(f"10.20.{20 * step + number}.1/32", 1) for number in range(count))) for count in (3, 5, 5, 9))) for step in range(6)]
        flaps = self.ask(*(table(*self.STILL, *([path("172.31.79.0/31", look)] if look % 2 else [])) for look in range(4)))
        for looks, kept in ((busy, [1, 0, 0, 0]), ([flaps] * 6, [1, 2, 3, 4])):
            with self.subTest(kept):
                for left in ("bgp_history.json", "events/bgp.json"):
                    (self.root / left).unlink(missing_ok=True)
                received, samples, now = 0, [], time.time() - 9000
                for step, rate in enumerate((6, 6, 60, 61, 62, 60)):
                    received += rate * 10
                    with mock.patch("time.time", lambda: now + step * 600):
                        analyzer = BGPAnalyzer(str(self.root))
                        analyzer.current_bgp_stats, analyzer.bgp_history = {"tor-a": {"data_status": "current"}}, {"tor-a": [{"timestamp": time.time()}]}
                        analyzer.update_bgp_flap_stats("tor-a", summary_json(dropped=0, established=1, msg_rcvd=received), now=now + step * 600)
                        # The scan after the first of it is the first that looks at the table
                        analyzer.storm_changes = {"tor-a": process_bgp_data.split_bgp_changes(looks[step])[1]} if step > 2 else {}
                        analyzer.ask_one_of_a_storm()
                        analyzer.save_bgp_history()
                    samples.append(len(json.loads((self.root / "bgp_history.json").read_text())["update_storms"].get("tor-a", ())))
                self.assertEqual(samples, [0, 0, *kept])
                # Nor has the Timeline a line for each session of each switch on such a morning
                lines = json.loads((self.root / "events/bgp.json").read_text())["events"]
                self.assertEqual([event["kind"] for event in lines], ["bgp-update-storm"] if kept[-1] else [])

    def test_many_routes_that_change_once_are_no_storm(self):
        """Two thousand desktops start between half past seven and half past eight, or the machines of a hypervisor move."""
        def morning(first):
            """Two looks with the routes of *first* machines, two with six more; the next scan has others."""
            return self.ask(*(table(*self.STILL, *(path(f"10.20.{first // 200}.{first % 200 + number}/32", 1) for number in range(count))) for count in (3, 5, 5, 9)))
        moved = self.ask(*(table(*self.STILL, path("10.20.9.9/32", version)) for version in (5, 5, 6, 6)))
        self.assertEqual(self.storms(morning(0), morning(40), moved, self.ask(*[table(*self.STILL)] * 4), None), [None] * 5)
        # The same route in two scans, or another one at each look
        flaps = self.ask(table(*self.STILL), table(*self.STILL, path("172.31.79.0/31", 8)), table(*self.STILL), table(*self.STILL))
        self.assertEqual(self.storms("over", flaps, flaps, None, morning(0), "over", None), [None, None, 1, 1, None, None, 0])
        fast = self.ask(*(table(*self.STILL, *([path("172.31.79.0/31", look)] if look % 2 else [])) for look in range(4)))
        self.assertEqual(self.storms("over", fast, None), [None, 1, 1])

    def test_a_storm_that_the_looks_do_not_show(self):
        """A MAC address moved back and forth, 400 messages a minute for hours. Each scan one host came up within the ten seconds: "updates are normal again"."""
        def up(*hosts):
            return self.ask(table(*self.STILL), table(*self.STILL), *[table(*self.STILL, *(path(f"10.20.0.{host}/32", 1) for host in hosts))] * 2)
        self.assertEqual(self.storms(up(1), up(2), None, up(3, 4, 5), rate=400), [0] * 4)
        # Nor is a host the source of it. The route that was seen before is
        fast = self.ask(*(table(*self.STILL, *([path("172.31.79.0/31", look)] if look % 2 else [])) for look in range(4)))
        self.assertEqual(self.storms("over", fast, up(1), up(2), rate=400), [None, 1, 1, 1])
        # As many as make that rate. Near the line the verdict does not change with each scan
        self.assertEqual(self.storms("over", up(*range(20)), up(*range(20, 40)), rate=400), [None] * 3)
        self.assertEqual(self.storms("over", up(*range(12)), up(*range(20, 23)), up(*range(30, 42)), up(*range(50, 62)), up(*range(70, 110)), rate=400), [None, None, 0, 0, 0, None])

    def test_who_was_not_chosen_is_not_asked(self):
        self.assertEqual(self.ask(asked=""), "")
        self.assertEqual(process_bgp_data.split_bgp_changes("summary\n"), ("summary\n", None))

    def test_who_sends_it(self):
        for changed, switches, origin in (
                (path("10.0.0.0/31", 1), {"leaf_05": "4200000006"}, "leaf-05/leaf-06"),                                       # a pair with one AS
                (path("10.0.0.0/31", 1), {"leaf_04": "4200000006", "leaf_05": "4200000006"}, "AS 4200000006 by way of spine-01"),  # all leaves have one
                (path("10.0.0.0/31", 1, origin="65500"), {}, "AS 65500 by way of spine-01"),                                   # a firewall, a provider
                (path("10.0.0.0/31", 1, origin="", peer="(unspec)"), {}, "spine-01"),                                          # its own
                (path("10.0.0.0/31", 1, origin="", neighbor="rr-1"), {}, "rr-1")):                                              # iBGP has no path
            with self.subTest(origin):
                self.assertEqual(self.source(self.ask(table(*self.STILL, changed), table(*self.STILL), table(*self.STILL), table(*self.STILL)), **switches)["routes"], [["10.0.0.0/31", origin]])

    def test_many_routes_are_three_and_their_number(self):
        gone = [path(f"10.9.{number}.0/31", number) for number in range(40)]
        source = self.source(self.ask(table(*self.STILL, *gone), table(*self.STILL), table(*self.STILL), table(*self.STILL)))
        self.assertEqual((len(source["routes"]), source["count"]), (3, 40))
        self.assertEqual(bgp_thresholds.source_text(source), "40 routes come and go, such as 10.9.0.0/31 from leaf-06")

    def test_one_switch_of_the_storm_is_asked_and_nobody_after_it(self):
        analyzer, asked = BGPAnalyzer(str(self.root)), self.root / "bgp-storm-asked"
        analyzer.current_bgp_stats = {name: {"data_status": "current"} for name in ("leaf-01", "leaf-02", "leaf-03")} | {"leaf-04": {"data_status": "stale"}}
        analyzer.flap_baselines = {"leaf-01": {"a": {"storm": "warning"}}, "leaf-02": {"a": {}}, "leaf-03": {"a": {"storm": "warning"}}, "leaf-04": {"a": {"storm": "warning"}}}
        # With the table of an Internet provider bgpd would do nothing else for a minute, in the middle of a storm
        analyzer.flap_baselines["border-01"] = {"a": {"storm": "warning"}}
        analyzer.current_bgp_stats["border-01"] = {"data_status": "current", "neighbors": [{"prefixes_received": 30_000}, {"prefixes_received": 20_001}]}
        analyzer.current_bgp_stats["leaf-01"]["neighbors"] = [{"prefixes_received": 25_000}, {"prefixes_received": 25_000}, {"prefixes_received": None}]
        names = set()
        for scan in range(4):
            with mock.patch("time.time", lambda: 1_800_000_000 + 600 * scan):
                analyzer.ask_one_of_a_storm()
            names.add(asked.read_text())
        self.assertEqual(names, {"leaf-01\n", "leaf-03\n"})
        analyzer.flap_baselines = {"leaf-01": {"a": {"storm": "warning", "calm": 1}}}
        analyzer.ask_one_of_a_storm()
        self.assertFalse(asked.exists())

    def test_what_the_scan_before_found_stays_while_the_storm_goes_on(self):
        (self.root / "summary").mkdir()
        (self.root / "summary/bgp-summary.json").write_text(json.dumps({"update_storms": {"switches": {"leaf-01": 1}, "source": {"routes": [["10.0.0.0/31", "leaf-06"]], "count": 1}}}))
        analyzer = BGPAnalyzer(str(self.root))
        for changes in ({}, {"leaf-01": "\n"}):        # nobody was asked, or it kept still for these ten seconds
            analyzer.storm_changes = changes
            self.assertEqual(analyzer.storm_source()["routes"], [["10.0.0.0/31", "leaf-06"]])


if __name__ == "__main__":
    unittest.main()
