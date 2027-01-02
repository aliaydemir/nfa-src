#!/usr/bin/env python3
"""Since when? A night watch that knew nothing found 18 of 18 faults, and had no answer for five kinds.

A broken MLAG pair, two cables that were swapped and a port that the switch had shut stood on
their pages and not on the Timeline, and neither did an optic that got worse or discards.
"""

import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import problem_events  # noqa: E402
from process_fabric_check_data import has_lossless_class  # noqa: E402

LEAVES = ("leaf-01", "leaf-02")
MTU = {"check": "mtu-mismatch", "severity": "critical", "device_a": "leaf-01", "port_a": "swp1", "value_a": "1500",
       "device_b": "leaf-02", "port_b": "swp2", "value_b": "9216", "detail": "running MTU differs between link ends"}
VLAN = {"check": "vlan-missing", "severity": "critical", "device_a": "leaf-02", "port_a": "swp1", "value_a": "none",
        "device_b": None, "port_b": None, "value_b": "102", "detail": "VLAN 102 of its configuration is not on the port"}
CABLES = {("leaf-01", "swp1"): ("spine-01", "swp1"), ("leaf-01", "swp2"): ("spine-02", "swp1"), ("leaf-02", "swp1"): ("spine-01", "swp2")}


class TimelineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.results, self.lldp = self.root / "monitor-results", self.root / "lldp-results"
        for folder in (self.results / "summary", self.results / "export", self.lldp):
            folder.mkdir(parents=True)
        self.start = int(time.time()) - 86400
        self.minute = 0

    def scan(self, pair=None, read=LEAVES, cables=None, shut=None, optics=None, lost=None, links=(), waiting=(), inventory=LEAVES, down=(), once=(), routed=(), least=None, since=None, signal="loss"):
        """One scan ten minutes after the last; what is not named is well. Returns the events that it adds."""
        self.minute += 10
        now = self.start + self.minute * 60
        write = lambda path, document: path.write_text(json.dumps({"generated_at": now, **document}))
        write(self.results / "summary/evpn-mh-summary.json", {"mlag_read": list(read), "mlag_open": [
            {"switches": [name for name in LEAVES if name in read], "severity": pair[0], "cause": pair[1]}] if pair else []})
        lines = [f"Created on {time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(now))}+00:00"]
        for leaf in LEAVES:
            lines += [f"======= {leaf} =======", "Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status"]
            for (device, port), wanted in CABLES.items():
                if device == leaf:
                    status, seen, state = (cables or {}).get((device, port), ("Pass", wanted, "UP"))
                    lines.append(" ".join((port, status, *wanted, *seen, state)))
        (self.lldp / "lldp_results.ini").write_text("\n".join(lines) + "\n")
        (self.lldp / "lldp_neighbors.json").write_text(json.dumps({"ports": {leaf: {
            f"swp{port}": {"oper": "DOWN" if (leaf, f"swp{port}") in down else "UP",
                           **({"shut_by": shut[leaf, f"swp{port}"]} if (leaf, f"swp{port}") in (shut or {}) else {})}
            for port in (1, 2, 9)} for leaf in read}, "bridge_vlans": {leaf: {
                "ports": [port for port in ("swp1", "swp2", "swp9", "bond22") if (leaf, port) not in routed],
                "checked": [port for port in ("swp1", "swp2", "swp9", "bond22") if (leaf, port) not in {*down, *routed}], "missing": {}} for leaf in read}, "neighbors": {} if down else {
                leaf: {port: {"device": other, "port": theirs}} for leaf, port, other, theirs in (("leaf-01", "swp1", "leaf-02", "swp2"), ("leaf-02", "swp2", "leaf-01", "swp1")) if leaf in read}}))
        os.utime(self.lldp / "lldp_neighbors.json", (now, now))
        write(self.results / "export/optical.json", {"rows": [{"device": leaf, "interface": "swp1", "health": health, "anomalies": why}
              for leaf in read for health, why in [(optics or {}).get(leaf, ("excellent", ""))]]})
        write(self.results / "export/pfc-ecn.json", {"rows": [{"device": leaf, "interface": "swp1", "signal": signal, "loss_delta": (lost or {}).get(leaf, 0), "loss_minimum": (least or {}).get(leaf)} for leaf in read]})
        ends = lambda row: sorted([row[f"device_{end}"].casefold(), row[f"port_{end}"]] for end in "ab" if row.get(f"device_{end}"))
        write(self.results / "summary/fabric-check-summary.json", {"open_checks": [[row["check"], ends(row)] for row in (*links, *waiting)],
                                                                   "open_since": [[row["check"], ends(row), (since or {}).get(row["port_a"], now)] for row in (*links, *waiting)],
                                                                   "vlans_seen": [[*ends(row)[0], now] for row in once]})
        write(self.results / "export/fabric-check.json", {"rows": list(links)})
        before = self.events()
        problem_events.run(self.results, self.lldp, inventory)
        after = self.events()
        return [(event["ts"] - self.start, event["severity"], event["device"], event["object"], event["kind"], event["detail"])
                for event in after if event not in before]

    def events(self):
        return [event for path in sorted((self.results / "events").glob("*.json")) for event in json.loads(path.read_text())["events"]]

    def test_each_begins_once_and_ends_once(self):
        swapped = {("leaf-01", "swp1"): ("Fail", ("spine-02", "swp1"), "UP"), ("leaf-01", "swp2"): ("Fail", ("spine-01", "swp1"), "UP")}
        for fault, began, ended in (
                ({"pair": ("critical", "peer is not alive")},
                 [("critical", leaf, "pair", "mlag-broken", "leaf-01 / leaf-02: peer is not alive") for leaf in LEAVES],
                 [("info", leaf, "pair", "mlag-recovered", "the MLAG pair is all right again") for leaf in LEAVES]),
                ({"cables": swapped},
                 [("warning", "leaf-01", "swp1", "cable-wrong", "swp1 goes to spine-02 swp1, the design says spine-01 swp1"),
                  ("warning", "leaf-01", "swp2", "cable-wrong", "swp2 goes to spine-01 swp1, the design says spine-02 swp1")],
                 [("info", "leaf-01", port, "cable-right", f"{port} is all right again") for port in ("swp1", "swp2")]),
                ({"shut": {("leaf-02", "swp9"): "bpduguard"}},
                 [("critical", "leaf-02", "swp9", "port-shut", "swp9 was shut by the switch: bpduguard")],
                 [("info", "leaf-02", "swp9", "port-open", "swp9 is all right again")]),
                ({"links": [MTU]},
                 [("critical", "leaf-01", "swp1", "link-differs", "swp1 has MTU 1500, leaf-02 swp2 has 9216"),
                  ("critical", "leaf-02", "swp2", "link-differs", "swp2 has MTU 9216, leaf-01 swp1 has 1500")],
                 [("info", leaf, port, "link-matches", f"the MTU of {port} is all right again") for leaf, port in (("leaf-01", "swp1"), ("leaf-02", "swp2"))]),
                ({"links": [VLAN]},
                 [("critical", "leaf-02", "swp1", "vlan-missing", "swp1: VLAN 102 of its configuration is not on the port")],
                 [("info", "leaf-02", "swp1", "vlan-back", "swp1 is all right again")]),
                ({"optics": {"leaf-01": ("warning", "Rx power low")}},
                 [("warning", "leaf-01", "swp1", "optics-degraded", "swp1: Rx power low")],
                 [("info", "leaf-01", "swp1", "optics-recovered", "swp1 is all right again")]),
                ({"lost": {"leaf-02": 1200}},
                 [("critical", "leaf-02", "swp1", "discards", "swp1 discarded 1,200 packets")],
                 [("info", "leaf-02", "swp1", "discards-ended", "swp1: no more discards, it is all right again")])):
            with self.subTest(began[0][3]):
                self.assertEqual(self.scan(), [])
                at = (self.minute + 10) * 60
                self.assertCountEqual(self.scan(**fault), [(at, *event) for event in began])
                self.assertEqual(self.scan(**fault), [])
                for _calm in range(2 * ("lost" in fault)):
                    self.assertEqual(self.scan(), [])
                at = (self.minute + 10) * 60
                self.assertCountEqual(self.scan(), [(at, *event) for event in ended])

    def test_what_was_wrong_before_the_first_scan_began_at_an_unknown_time(self):
        self.assertEqual(self.scan(shut={("leaf-01", "swp1"): "linkflap"}), [])
        self.assertEqual([event[4] for event in self.scan()], ["port-open"])
        # A VLAN counts at the second look, a port that MLAG holds after five minutes, and a link when both ends were read: weeks
        # old, all three "began" in the second scan after the update
        held = {"shut": {("leaf-02", "swp9"): "MLAG"}}
        for first, then, began, ended in (({"once": [VLAN]}, {"links": [VLAN]}, "vlan-missing", "vlan-back"), (held, held, "port-shut", "port-open"),
                                          ({"waiting": [MTU]}, {"links": [MTU]}, "link-differs", "link-matches")):
            with self.subTest(ended):
                self.setUp()
                self.assertEqual([self.scan(**first), self.scan(**then), self.scan(**then)], [[]] * 3)
                self.assertEqual({(event[2], event[4]) for event in self.scan()}, {(leaf, ended) for leaf in ("leaf-02", *("leaf-01",)[:ended == "link-matches"])})
                self.assertEqual({event[4] for _scan in range(2) for event in self.scan(**then)}, {began})
        # What was missing in the first scan alone is on no page: it has no end either
        self.setUp()
        self.assertEqual([self.scan(once=[VLAN]), self.scan(), self.scan()], [[]] * 3)

    def test_a_link_that_goes_down_and_comes_back(self):
        """The port of a server or of a pair of switches without BGP on it: the Timeline had no trace of it."""
        gone = {("leaf-01", "swp1"): ("Fail", ("None", "None"), "DOWN")}
        link = lambda events: [(event[0], *event[1:]) for event in events if event[4].startswith("link-")]
        # Down in the first scan: nobody knows since when, or no cable was ever there
        self.assertEqual([self.scan(cables=gone) for _scan in range(3)], [[]] * 3)
        self.assertEqual(self.scan(), [])
        # One scan is a server that starts again
        self.assertEqual([self.scan(cables=gone), self.scan()], [[], []])
        self.assertEqual(self.scan(cables=gone), [])
        first = self.minute * 60
        self.assertEqual(link(self.scan(cables=gone)), [(first, "warning", "leaf-01", "swp1", "link-down", "swp1 is down, the design has spine-01 swp1 there")])
        # The switch is silent, then it answers and the link is still down
        silent = {("leaf-01", port): ("No-Info", ("None", "None"), "N/A") for port in ("swp1", "swp2")}
        self.assertEqual([self.scan(cables=silent), self.scan(cables=gone), self.scan(cables=gone)], [[]] * 3)
        # With another cable in it the port is up again: that one is an event of its own
        wrong = {("leaf-01", "swp1"): ("Fail", ("spine-09", "swp1"), "UP")}
        self.assertEqual([(event[0], event[1], event[4], event[5]) for event in self.scan(cables=wrong)],
                         [(self.minute * 60, "warning", "cable-wrong", "swp1 goes to spine-09 swp1, the design says spine-01 swp1"),
                          (self.minute * 60, "info", "link-up", "swp1 is up again")])
        self.scan()
        # A port that its switch holds down has its own event, and is not down a second time
        held = {"cables": gone, "shut": {("leaf-01", "swp1"): "BPDU guard"}}
        self.assertEqual([[event[4] for event in self.scan(**held)] for _scan in range(3)], [["port-shut"], [], []])

    def test_a_vlan_is_missing_since_the_first_look(self):
        """It counts at the second one, and stood ten minutes behind what broke after it. Fabric Check had the right time."""
        self.scan()
        self.scan(once=[VLAN])
        first = self.minute * 60
        self.assertEqual([(event[0], event[4]) for event in self.scan(links=[VLAN], since={"swp1": self.start + first})], [(first, "vlan-missing")])
        self.assertEqual([(event[0], event[4]) for event in self.scan()], [(self.minute * 60, "vlan-back")])
        # Seven ports are one event: of the earliest. One that an older version found has no time
        several = [{**VLAN, "port_a": f"bond{number}"} for number in range(7)]
        when = {"bond3": self.start + first + 1200, **{f"bond{number}": 0 for number in (1, 2)}}
        self.assertEqual([(event[0], event[3]) for event in self.scan(links=several, since=when)], [(first + 1200, "7 ports")])

    def test_a_switch_or_a_port_without_a_reading_ends_nothing(self):
        self.scan()
        wrong = {("leaf-02", "swp1"): ("Fail", ("spine-09", "swp1"), "UP")}
        self.assertEqual(len(self.scan(pair=("critical", "peer is not alive"), cables=wrong, optics={"leaf-02": ("critical", "x")}, lost={"leaf-02": 5})), 5)
        silent = {("leaf-02", "swp1"): ("No-Info", ("None", "None"), "N/A")}
        for _scan in range(4):
            self.assertEqual(self.scan(pair=("critical", "peer is not alive"), read=("leaf-01",), cables=silent), [])
        down = {("leaf-02", "swp1"): ("Fail", ("None", "None"), "DOWN")}
        self.assertEqual({event[4] for event in self.scan(cables=down, optics={"leaf-02": ("down", "")}, lost={"leaf-02": None})}, {"mlag-recovered"})
        self.assertEqual({event[4] for _scan in range(3) for event in self.scan()}, {"cable-right", "optics-recovered", "discards-ended"})

    def test_a_link_that_waits_for_a_reading_goes_on(self):
        """Fabric Check keeps it open, and lists it without its values."""
        self.scan()
        self.assertEqual(len(self.scan(links=[MTU])), 2)
        self.assertEqual([self.scan(waiting=[MTU]) for _scan in range(4)], [[]] * 4)
        self.assertEqual([event[4] for event in self.scan()], ["link-matches"] * 2)
        # Another MTU of the same link is no new event, another kind of difference is one
        self.scan(links=[MTU])
        self.assertEqual(self.scan(links=[{**MTU, "value_a": "1400"}]), [])
        speed = {**MTU, "check": "speed-mismatch", "value_a": "25G", "value_b": "100G"}
        self.assertEqual([event[2:] for event in self.scan(links=[MTU, speed])], [
            ("leaf-01", "swp1", "link-differs", "swp1 has speed 25G, leaf-02 swp2 has 100G"), ("leaf-02", "swp2", "link-differs", "swp2 has speed 100G, leaf-01 swp1 has 25G")])

    def test_nobody_repaired_what_cannot_be_compared(self):
        """A server that is switched off at night: "VLAN back on the port". A spine that died: "all right again"."""
        self.scan()
        bond = {**VLAN, "port_a": "bond22"}         # a server with two cables: the ports of the report are swp ports only
        self.assertEqual(len(self.scan(links=[MTU, VLAN, bond])), 4)
        ends = [("leaf-01", "swp1"), ("leaf-02", "swp1"), ("leaf-02", "swp2"), ("leaf-02", "bond22")]
        self.assertEqual([self.scan(down=ends), self.scan(read=("leaf-01",)), self.scan(down=ends), self.scan(links=[MTU], once=[VLAN, bond]), self.scan(links=[MTU, VLAN, bond])], [[]] * 5)
        self.assertEqual(sorted(event[4] for event in self.scan()), ["link-matches", "link-matches", "vlan-back", "vlan-back"])

    def test_a_port_that_is_taken_out_of_the_bridge(self):
        """Its event stayed open, and a week later the same fault for another server was no event any more."""
        port = [("leaf-02", "swp1")]
        for down in ((), port):     # the server is still there, or its cable is out as well
            with self.subTest(down=down):
                self.scan()
                self.assertEqual([event[4] for event in self.scan(links=[VLAN])], ["vlan-missing"])
                gone = [event[4:] for _scan in range(4) for event in self.scan(routed=port, down=down)]
                self.assertEqual([(kind, "is no longer reported" in text) for kind, text in gone], [("vlan-back", True)])
                self.scan()
                self.assertEqual([event[4] for event in self.scan(links=[VLAN])], ["vlan-missing"])
                self.scan()

    def test_two_differences_of_one_link(self):
        """Of two that began in one scan the Timeline had one, and with the first repair the link was all right."""
        speed = {**MTU, "check": "speed-mismatch", "severity": "warning", "value_a": "25G", "value_b": "100G"}
        self.scan()
        self.assertEqual([event[1:] for event in self.scan(links=[MTU, speed]) if event[2] == "leaf-01"],
                         [("critical", "leaf-01", "swp1", "link-differs", "swp1 has MTU 1500, leaf-02 swp2 has 9216; swp1 has speed 25G, leaf-02 swp2 has 100G")])
        self.assertEqual([event[4:] for event in self.scan(links=[speed]) if event[2] == "leaf-01"], [("link-matches", "the MTU of swp1 is all right again")])
        self.assertEqual([event[4:] for event in self.scan() if event[2] == "leaf-01"], [("link-matches", "the speed of swp1 is all right again")])

    def test_a_port_that_drops_a_packet_now_and_then_discards_all_day(self):
        """It was an event in every scan, half of them critical."""
        self.scan()
        kinds = [event[4] for scan in range(100) for event in self.scan(lost={"leaf-01": scan % 2 + scan % 3})]
        self.assertEqual(kinds, ["discards"])
        self.assertEqual([[event[4] for event in self.scan()] for _scan in range(4)], [[], [], ["discards-ended"], []])

    def test_packets_that_were_discarded_since_a_reboot(self):
        """The counter began again, so nobody knows the difference: the report and the start page counted the port, the Timeline had nothing."""
        self.scan()
        self.assertEqual([event[2:] for event in self.scan(lost={"leaf-02": None}, least={"leaf-02": 5000})], [("leaf-02", "swp1", "discards", "swp1 discarded at least 5,000 packets")])
        self.assertEqual([self.scan(lost={"leaf-02": None}), self.scan(lost={"leaf-02": None}, least={"leaf-02": 0})], [[], []])
        self.assertEqual([[event[4] for event in self.scan()] for _scan in range(3)], [[], [], ["discards-ended"]])

    def test_a_class_that_is_not_lossless_may_drop_packets(self):
        """Without RoCE, and in its lossy modes, a full buffer does it as it is meant to: no fault, no message."""
        configs = self.root / "configs"
        configs.mkdir()
        every = "nv set system hostname leaf-01\n"
        with mock.patch.dict(os.environ, {"NFA_FABRIC_CHECK_CONFIGS_DIR": str(configs)}):
            for text, found in ((every, 0), (every + "nv set qos roce state enabled\nnv set qos roce mode lossy\n", 0), (every + "nv set qos roce mode lossy-multi-tc\n", 0), (every + "nv set qos roce enable off\n", 0),
                                (every + "nv set qos roce state enabled\nnv set qos roce mode lossless\n", 1), (every + "nv set qos roce\n", 1), (every + "nv set qos roce enable on\n", 1),
                                (every + "nv set qos pfc default-global switch-priority 3\n", 1), (every + "nv set qos link-pause default-global rx enable\n", 1),
                                ("# a switch without NVUE\n", 1), (None, 1)):
                with self.subTest(text):
                    (configs / "leaf-01.txt").unlink(missing_ok=True)
                    if text is not None:
                        (configs / "leaf-01.txt").write_text(text)
                    self.assertEqual(has_lossless_class("leaf-01"), bool(found))
                    self.scan()
                    self.assertEqual(len(self.scan(lost={"leaf-01": 1200}, signal="loss" if found else "quiet")), found)
                    for _ in range(problem_events.CALM.get("discards", 1) + 1):
                        self.scan()

    def test_the_ports_that_a_switch_holds_back_after_its_start(self):
        """FRR does so for 180 seconds with EVPN multihoming, clagd with MLAG. A planned reboot was 64 events."""
        held = {("leaf-01", f"swp{port}"): "FRR" for port in (1, 2, 9)}
        self.scan()
        self.assertEqual([self.scan(shut=held), self.scan(), self.scan(shut=held)], [[], [], []])
        self.assertEqual([event[4:] for event in self.scan(shut=held)], [("port-shut", f"swp{port} was shut by the switch: FRR") for port in (1, 2, 9)])
        self.assertEqual(self.scan(shut=held), [])
        self.assertEqual([event[4] for event in self.scan()], ["port-open"] * 3)

    def test_many_ports_of_one_switch_are_one_event(self):
        part = lambda number: (f"cable swp{number}", "warning", f"swp{number} goes to nothing, the design says server-{number} eth0")
        events = problem_events._events("leaf-01", "cable-wrong", "cable-right", "{port}", 60.5, [part(number) for number in range(1, 7)]
                                        + [(f"cable swp{number}", "", "is all right again") for number in range(11, 16)])
        self.assertEqual([(event["object"], event["kind"], event["detail"]) for event in events], [
            ("6 ports", "cable-wrong", "swp1 goes to nothing, the design says server-1 eth0; swp2 goes to nothing, the design says server-2 eth0; "
                                       "swp3 goes to nothing, the design says server-3 eth0 (+3 more)"),
            *((f"swp{number}", "cable-right", f"swp{number} is all right again") for number in range(11, 16))])

    def test_a_cable_where_the_design_has_none(self):
        self.scan()
        self.assertEqual(self.scan(cables={("leaf-02", "swp1"): ("Fail", ("None", "None"), "UP")})[0][5], "swp1 goes to nothing, the design says spine-01 swp2")

    def test_without_the_report_of_a_kind(self):
        """Optics are switched off, and there is no MLAG: the page says "no data" for one and 0 for the other."""
        self.scan()
        for name in ("export/optical.json", "events/optical.json"):
            (self.results / name).unlink()
        (self.results / "summary/evpn-mh-summary.json").write_text(json.dumps({"generated_at": self.start, "mlag_read": [], "mlag_open": []}))
        problem_events.run(self.results, self.lldp, LEAVES)
        self.assertEqual({path.name for path in (self.results / "events").iterdir()}, {"cables.json", "evpn-mh.json", "fabric-check.json", "mlag.json", "pfc-ecn.json"})

    def test_the_page_knows_every_kind_and_the_scan_runs_it(self):
        page = (SCRIPT_DIR.parent / "html/timeline.html").read_text(encoding="utf-8")
        for domain, _read, kinds, _name in problem_events.KINDS:
            self.assertRegex(page, rf"domain: '{domain}',")
            self.assertIn(f".card-{domain} {{", page)
            for kind in (*kinds, "vni-isolated", "vni-recovered"):
                self.assertRegex(page, rf"'{kind}': '")
        script = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
        self.assertLess(script.index("\n    if ! write_current_manifest; then"), script.index('python3 "$SCRIPT_DIR/problem_events.py"'))
        self.assertLess(script.index('python3 "$SCRIPT_DIR/problem_events.py"'), script.index("\npublication_start=$(date +%s)"))
        self.assertEqual(len(re.findall(r"problem_events\.py\"; then", script)), 1)


if __name__ == "__main__":
    unittest.main()
