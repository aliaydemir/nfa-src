#!/usr/bin/env python3
"""What Ask-AI tells the model, beside what the pages of NFA say.

A model can only be as right as the text it gets. It read "LLDP neighbors: 0" for every
switch, asked border-1 for what somebody wanted to know of border-2, took the first 60 of
200 leaves for all of them, and read of every ECN mark as of a degraded link.
"""

import ipaddress
import json
import os
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
sys.path[:0] = [str(SCRIPT_DIR), str(ROOT / "html")]

import ai_audit_packs  # noqa: E402
import ai_correlate  # noqa: E402
import ai_insights  # noqa: E402
import ai_kb  # noqa: E402
from test_ai_api_contract import PYTHON_TEXT  # noqa: E402

PROGRAM = PYTHON_TEXT[:PYTHON_TEXT.index("# ======================== ROUTER ")]


class Site(unittest.TestCase):
    """A site on disk, and the whole program of Ask-AI for it. Nobody is asked."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.results, self.www = self.root / "nfa/monitor-results", self.root / "www"
        for part in ("summary", "export", "events", "fabric-tables", "hardware-data"):
            (self.results / part).mkdir(parents=True)
        for part in ("nfa/lldp-results", "www/configs", "ai"):
            (self.root / part).mkdir(parents=True)
        (self.www / "ai_correlate.py").symlink_to(ai_correlate.__file__)

    def write(self, name, value, base=None):
        path = (base or self.results) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")

    def inventory(self, *names, **health):
        self.devices = {f"192.0.2.{n}": {"hostname": name, "role": name.split("-")[0], "ip": f"192.0.2.{n}"} for n, name in enumerate(names, 1)}
        self.write("devices.yaml", "devices:\n" + "".join(f"  {ip}: {dev['hostname']} @{dev['role']}\n" for ip, dev in self.devices.items()), self.root / "nfa")
        self.health = {name: {"ip": "", "mac": "", "serial": f"SN-{name}", "model": "SN5600", "release": "5.14.0", "uptime": "up-9-days", "status": "ok",
                              "last_seen": "", **health.get(name.replace("-", "_"), {})} for name in names}
        self.write("device-cache.json", self.health, self.www)

    def ai(self):
        settings = {"NFA_DIR": str(self.root / "nfa"), "WEB_ROOT": str(self.www), "AI_STATE_DIR": str(self.root / "ai"), "AI_PROVIDER": "custom", "AI_MODEL": "m",
                    "AI_API_KEY": "", "AI_API_URL": "http://127.0.0.1:9", "ACTION": "none"}
        names = {"__name__": "ask_ai"}
        with mock.patch.dict(os.environ, settings):
            exec(compile(PROGRAM, "ai-api.sh", "exec"), names)
        return names

    def context(self, question, ai=None):
        return (ai or self.ai())["build_context_for_question"](question, self.devices, self.health, set(), set())

    def sessions(self, **devices):
        self.write("bgp_history.json", {"current_bgp_stats": {
            name.replace("_", "-"): {"data_status": "current", "total_neighbors": len(rows), "neighbors": rows} for name, rows in devices.items()}})

    @staticmethod
    def session(name, state="established", uptime="01w3d00h", family="IPv4 Unicast", prefixes=9, **more):
        return {"neighbor_name": name, "state": state, "uptime": uptime, "address_family": family, "prefixes_received": prefixes, "vrf": "default", **more}


class OneSwitch(Site):
    def test_its_cables_sessions_and_tables(self):
        self.inventory("leaf-1", "spine-1", "spine-2")
        self.write("lldp-results/lldp_neighbors.json", {"neighbors": {"leaf-1": {"swp49": {"device": "spine-1", "port": "swp1"}}},
                                                        "ports": {"leaf-1": {"swp49": {"oper": "UP"}, "swp50": {"oper": "DOWN"}}}}, self.root / "nfa")
        self.write("fabric-tables/leaf-1.json", {
            "arp": [{}], "mac": [{}, {}], "bonds": {"bond1": ["swp1", "swp2"]}, "_collection": {"status": "current"},
            "routes": {"default": [{}] * 9, "RED": [{}] * 7}, "vtep": [{"mac": str(n), "remote_vtep": "10.0.0.2"} for n in range(5)]})
        self.sessions(leaf_1=[
            self.session("spine-1(10.0.0.101)", prefixes=0), self.session("spine-1(10.0.0.101)", family="L2VPN EVPN", prefixes=148),
            self.session("10.9.9.9", "active", "02:00:00", vrf="RED"), self.session("swp7", "idle", "never"), self.session("swp8", "idle", "01:00:00", admin_down=True)])
        said = self.context("Is leaf-1 fine?")
        for line in ("ARP: 1 entries, MAC: 2 entries, remote VTEPs: 1\n", "BONDS (1): bond1 (swp1, swp2)", "ROUTES: 16 in 2 VRF(s): default 9, RED 7",
                     "LLDP NEIGHBORS (1; 1 of its 2 ports are up): swp49 → spine-1 swp1", "Serial: SN-leaf-1", "BGP SESSIONS (4, 3 not established):",
                     "10.9.9.9 in VRF RED: active, down for 02:00:00", "swp7: idle, never established", "swp8: idle, shut down on purpose",
                     "spine-1(10.0.0.101): established for 01w3d00h, received 0 IPv4 Unicast prefixes, 148 L2VPN EVPN prefixes"):
            self.assertIn(line, said)
        # What is not well comes first
        self.assertLess(said.index("10.9.9.9 in VRF"), said.index("spine-1(10.0.0.101)"))

    def test_a_switch_that_lost_only_its_management(self):
        """It was "unreachable, LLDP neighbors: 0, BGP neighbors: 0" beside the rule "no LLDP = power"."""
        self.inventory("leaf-1", "spine-1", "spine-2", leaf_1={"status": "unreachable"})
        heard = {"swp7": {"device": "leaf-1", "port": "swp49"}}
        self.write("lldp-results/lldp_neighbors.json", {"neighbors": {"spine-1": heard}, "ports": {"spine-1": {"swp7": {"oper": "UP"}}}}, self.root / "nfa")
        self.sessions(spine_1=[self.session("leaf-1(swp7)", interface="swp7")])
        said = self.context("Is leaf-1 dead?")
        self.assertIn("its own table was not read in the last scan. These hear it now, so it runs and its ports send: spine-1 swp7 (from its swp49)", said)
        self.assertIn("BGP: not read from it in the last scan. Sessions of others with it: spine-1 swp7: up, established for 01w3d00h", said)
        self.assertNotIn(": 0", said)
        self.write("lldp-results/lldp_neighbors.json", {"neighbors": {}, "ports": {"spine-1": {}}}, self.root / "nfa")
        self.assertIn("No other switch that was read hears it", self.context("Is leaf-1 dead?"))


class Names(Site):
    def test_which_switch_is_meant(self):
        def resolved(names, *written):
            self.inventory(*names)
            switch = self.ai()["_switch_by_name"](self.devices)
            return [switch(name) for name in written]
        # Never the one that looks most like it
        self.assertEqual(resolved(("border-1", "leaf-1"), "border-2", "BORDER-1", "border1", "border_01", "border", "leaf-10"), [None, *["border-1"] * 4, None])
        self.assertEqual(resolved(("leaf10", "leaf20"), "leaf1", "leaf-010", "leaf"), [None, "leaf10", None])
        self.assertEqual(resolved(("rack-1-11",), "rack-11-1", "rack1-11"), [None, "rack-1-11"])
        self.assertEqual(resolved(("leaf-10", "leaf-010"), "leaf10", "leaf-010"), [None, "leaf-010"])

    def test_a_question_that_writes_the_name_otherwise(self):
        self.inventory("tan-leaf-01", "spine-02")
        self.write("display-aliases.json", {"devices": {"tan-leaf-01": "SU1-L01"}}, self.www)
        for question, name in (("Is SU1-L01 healthy?", "tan-leaf-01"), ("Is spine02 ok?", "spine-02"), ("Is Spine 2 ok?", "spine-02")):
            self.assertIn(f"DEVICE: {name} ", self.context(question), question)
        self.inventory(*(f"leaf-{n:02}" for n in range(1, 8)), "spine-02")
        for question, names in (("Compare leaf-01/02/3", "leaf-01 leaf-02 leaf-03"), ("Are leaf-02 to leaf-05 fine?", "leaf-02 leaf-03 leaf-04 leaf-05"), ("leaf 1-3 iyi mi", "leaf-01 leaf-02 leaf-03"),
                                ("spine-02yi kapatabilir miyim?", "spine-02"), ("Is spine-02.dc1.example.net ok?", "spine-02"), ("Is swp1/2 of leaf-07 split?", "leaf-07"), ("leaf-06 10.0.0.1-10.0.0.3", "leaf-06")):
            self.assertEqual(" ".join(re.findall(r"(?m)^DEVICE: (\S+)", self.context(question))), names, question)
        said = self.context("Is spine-03 ok?")
        self.assertIn("this NFA has no switch spine-03; the names most like it are spine-02, which are other switches", said)
        self.assertNotIn("DEVICE: ", said)
        self.assertEqual(self.context("Is swp1 of VLAN 120 fine in the last 24 hours?").count("DEVICE"), 0)

    def test_a_number_that_is_no_switch(self):
        """"Why is there no route from leaf-01 to 10.1.20.0/24?" had got ten leaves, and "leaf-01, 2 hours ago" leaf-02."""
        self.inventory(*(f"leaf-{n:02}" for n in range(1, 13)), "spine-01", "spine-02", "border-01")
        ai = self.ai()
        for question, names in {
                "Why is there no route from leaf-01 to 10.1.20.0/24?": "leaf-01", "Trace the path from leaf-01 to leaf-08": "leaf-01 leaf-08", "Compare leaf-01 to leaf-05": "leaf-01 leaf-05",
                "leaf-01 ile leaf-05 arasında neden kayıp var?": "leaf-01 leaf-05", "On leaf-01, 3 links are down": "leaf-01", "What happened on leaf-01, 2 hours ago?": "leaf-01",
                "leaf-01, 2 saat önce neden kapandı?": "leaf-01", "Are leaf-01 and 10 others down?": "leaf-01", "Was leaf-02 up until 5 pm?": "leaf-02", "On the leaf 4 ports are down, which?": "",
                "Is leaf-01a ok?": "", "Is this VLAN L1 only?": "", "Is leaf-03 to 7 days without errors?": "leaf-03",
                # and those that are
                "Why did leaf-01 and 02 lose BGP?": "leaf-01 leaf-02", "Is leaf-01, 02 or 03 affected?": "leaf-01 leaf-02 leaf-03", "leaf 1 ve 2 iyi mi?": "leaf-01 leaf-02", "leaf-01 to 04 rebooted": "leaf-01 leaf-02 leaf-03 leaf-04",
                "leaf-01..03": "leaf-01 leaf-02 leaf-03", "leaf-02 bis leaf-04 prüfen": "leaf-02 leaf-03 leaf-04", "leaf-01/2 down?": "leaf-01 leaf-02",
                # Two ends and not all between them, and the other way round
                "Why is traffic leaf-01 to leaf-08 slow?": "leaf-01 leaf-08", "Is the path leaf-01 - leaf-08 fine?": "leaf-01 leaf-08", "iperf leaf-02 to leaf-07 gives 3 Gbit/s": "leaf-02 leaf-07",
                "Are all leaves from leaf-02 to leaf-04 on 5.14?": "leaf-02 leaf-03 leaf-04",
                "On leaf-11, 12 BGP sessions are down": "leaf-11", "On leaf-11, 12 optics have no light": "leaf-11",
                # Turkish without an apostrophe; in English it is another name
                "leaf-03e bağlı sunucular hangileri?": "leaf-03", "leaf-09a giden kablo nerede?": "leaf-09", "leaf-05ten spine-01e giden kablo": "leaf-05 spine-01", "Is leaf-09a ok?": ""}.items():
            with self.subTest(question):
                self.assertEqual(" ".join(re.findall(r"(?m)^DEVICE: (\S+)", self.context(question, ai))), names)

    def test_a_slip_of_the_keyboard(self):
        self.inventory("leaf-07", "leaf-08", "spine-02", "border-01")
        self.write("lldp-results/lldp_neighbors.json", {"neighbors": {"leaf-07": {"swp1": {"device": "leap-07.example.net", "port": "eth0"}}}, "ports": {}}, self.root / "nfa")
        for question, name in (("Is spien-02 healthy?", "spine-02"), ("Is boarder-01 healthy?", "border-01"), ("Is laef-07 ok?", "leaf-07")):
            said = self.context(question)
            self.assertIn(f"DEVICE: {name} ", said, question)
            self.assertIn(f"taken for {name}, the only one that is spelled nearly so: say that you took it so", said)
        # Another number is another switch, and the name of a server is no slip
        for question in ("Is border-02 healthy?", "Is leap-07 healthy?"):
            self.assertNotIn("DEVICE: ", self.context(question), question)
        # Nor is another letter: row b is not row a. In a command the same is meant as in the question
        self.inventory("sw-a11-01", "leaf-west-01", "spine-02")
        for question in ("Is sw-b11-01 healthy?", "Is leaf-east-01 ok?"):
            self.assertNotIn("DEVICE: ", self.context(question), question)
        slip = self.ai()["_slip_of"]
        self.assertEqual([slip(word, ["sw-a11-01", "leaf-west-01", "spine-02"]) for word in ("sw-b11-01", "leaf-east-01", "spien-02", "lef-west-01", "spine-03", "sipne-02")],
                         [None, None, "spine-02", "leaf-west-01", None, "spine-02"])

    def test_a_name_of_two_parts(self):
        self.inventory("rail1-leaf03", "rail2-leaf03", "leaf1")
        for question, name in (("Is rail1 leaf03 ok?", "rail1-leaf03"), ("Is leaf 1 ok?", "leaf1")):
            self.assertEqual(re.findall(r"(?m)^DEVICE: (\S+)", self.context(question)), [name], question)
        self.inventory("leaf1a", "leaf1b")
        for question, names in (("leaf1ada sorun var mı?", ["leaf1a"]), ("leaf1bnin portları", ["leaf1b"]), ("leaf1e ne oldu?", [])):
            self.assertEqual(re.findall(r"(?m)^DEVICE: (\S+)", self.context(question)), names, question)

    def test_who_was_not_asked(self):
        self.inventory(*(f"leaf-{n:03}" for n in range(1, 91)), "spine-1")
        ai = self.ai()
        ai["run_device_tool"] = lambda *_args, **_kwargs: (True, "ok")
        asked, _results = ai["run_dispatch"]("leaf", "nv show evpn vni", self.devices, "")
        self.assertEqual((len(asked), asked[-1]), (60, "leaf-060"))
        self.assertIn("NOT ASKED: 30 more that match (leaf-061, ", ai["_not_asked_line"]("leaf", asked, self.devices))
        self.assertEqual(ai["_not_asked_line"]("spine", ["spine-1"], self.devices), "")


class Summary(Site):
    def lines(self, title):
        return self.ai()["build_fabric_summary"]()[0].split(title)[1].split("\n\n")[0].splitlines()

    def test_three_wrong_cables_in_a_hall_that_is_being_built(self):
        self.inventory("leaf-1", "leaf-2", "leaf-3")
        row = "{:<8} {:<8} {:<8} {:<8} {:<8} {:<8} {}\n".format
        waiting = "".join(f"===== {leaf} =====\n" + "".join(row(f"swp{n}", "Fail", f"srv-{n}", "eth1", "None", "None", "DOWN") for n in range(1, 31)) for leaf in ("leaf-1", "leaf-2"))
        self.write("problems-lldp_results.ini", waiting + "===== leaf-3 =====\n" + row("swp50", "Fail", "spine-2", "swp7", "spine-1", "swp31", "UP") +
                   row("swp2", "Fail", "srv-9", "eth1", "None", "None", "DOWN"), self.www)
        found = self.ai()["_cable_problem_lines"]()
        self.assertEqual(found[0], "  leaf-3 swp50: expected spine-2 swp7, found spine-1 swp31, port UP")
        self.assertEqual(len(found), 4)
        self.assertIn("  leaf-3 swp2: expected srv-9 eth1, found nothing, port DOWN", found)
        self.assertRegex("\n".join(found), r"(?m)^  leaf-1: 30 ports of the plan are DOWN .*: swp1 \(srv-1 eth1\), .* and 24 more$")

    def test_the_session_that_was_lost_among_those_that_wait(self):
        self.inventory("leaf-1", "leaf-2", "spine-1")
        waiting = [self.session(f"swp{n}", "idle", "never") for n in range(1, 31)]
        self.sessions(leaf_1=waiting, leaf_2=[*waiting, self.session("swp50", "active", "01:00:00", last_reset="Hold Timer Expired"), self.session("swp51", "idle", "01:00:00", admin_down=True)])
        self.assertEqual(self.lines("BGP ISSUES:\n")[:4], [
            "leaf-2 → swp50: active, down for 01:00:00, last reset: Hold Timer Expired", "leaf-2 → swp51: idle (administratively shut down)",
            "BGP SESSIONS THAT WERE NEVER ESTABLISHED (60; no scan has seen them up: a server or a peer that is not there yet, or a wrong configuration):",
            "leaf-1: 30 (swp1: idle, swp2: idle, swp3: idle, swp4: idle and 26 more)"])
        self.sessions(leaf_1=[self.session("spine-1(swp49)", "idle", "02:00:00", admin_down=True)], spine_1=[self.session("leaf-1(swp1)", "active", "02:00:00", last_reset="Peer closed the session", shut_there="leaf-1")])
        self.assertEqual(self.lines("BGP ISSUES:\n")[:2], ["spine-1 → leaf-1(swp1): active, down for 02:00:00, shut down on purpose on leaf-1", "leaf-1 → spine-1(swp49): idle (administratively shut down)"])
        self.sessions(leaf_1=waiting, leaf_2=[*waiting, self.session("swp50", "active", "01:00:00"), self.session("swp51", "idle", "01:00:00", admin_down=True)])
        listed = self.ai()["build_device_list"](self.devices, self.health)
        self.assertIn("leaf-1 (192.0.2.1) role=leaf BGP_NEVER_ESTABLISHED:30_sessions\n", listed)
        self.assertIn("leaf-2 (192.0.2.2) role=leaf BGP_DOWN:1_sessions BGP_NEVER_ESTABLISHED:30_sessions\n", listed)

    def test_a_session_that_a_restart_lost(self):
        """FRR says "never" from its own start on: after an upgrade the lost uplink was "a server that is not there"."""
        self.inventory("leaf-1", "border-1")
        self.sessions(leaf_1=[self.session("swp51", "idle", "never", was_up=True, prefixes_from="spine-2", down_since=time.time() - 1500), self.session("swp7", "idle", "never")],
                      border_1=[self.session("10.9.9.9", "active", "never", vrf="RED", prefixes_before=1)])
        self.assertEqual(self.lines("BGP ISSUES:\n")[:4], [
            "border-1 → 10.9.9.9: active in VRF RED, down since FRR was started again; it was up before",
            "leaf-1 → swp51: idle, down since FRR was started again, seen so for 25 min; it was up before, with spine-2",
            "BGP SESSIONS THAT WERE NEVER ESTABLISHED (1; no scan has seen them up: a server or a peer that is not there yet, or a wrong configuration):", "leaf-1: 1 (swp7: idle)"])
        self.assertIn("leaf-1 (192.0.2.1) role=leaf BGP_DOWN:1_sessions BGP_NEVER_ESTABLISHED:1_sessions\n", self.ai()["build_device_list"](self.devices, self.health))
        self.assertIn("swp51: idle, down since FRR was started again, seen so for 25 min; it was up before, with spine-2", self.context("Is leaf-1 fine?"))

    def test_a_spine_that_is_gone(self):
        """Each leaf has it down for some seconds more or less, and its two tables are read a second apart."""
        self.inventory(*(f"leaf-{n}" for n in range(1, 9)), "spine-2")
        rows = lambda n: [self.session("spine-2(swp52)", "active", f"00:40:0{(n + extra) % 7}", family, last_reset="Hold Timer Expired") for extra, family in enumerate(("IPv4 Unicast", "L2VPN EVPN"))]
        self.sessions(**{f"leaf_{n}": rows(n) for n in range(1, 9)})
        self.assertEqual(self.lines("BGP ISSUES:\n")[0], "spine-2: 8 sessions not established on 8 switches (spine-2(swp52): active, down for 00:40:00 to 00:40:06, last reset: Hold Timer Expired): "
                         + ", ".join(f"leaf-{n}" for n in range(1, 9)))
        self.sessions(leaf_1=rows(1), leaf_2=rows(2))
        self.assertEqual(self.lines("BGP ISSUES:\n")[:2], [f"leaf-{n} → spine-2(swp52): active, down for 00:40:0{n}, last reset: Hold Timer Expired" for n in (1, 2)])

    def test_the_uplink_among_servers_that_are_off(self):
        self.inventory("leaf-3", "spine-2")
        row = "{:<8} {:<8} {:<8} {:<8} {:<8} {:<8} {}\n".format
        ports = [(f"swp{n}", f"srv-{n}", "eth1") for n in range(9, 15)] + [("swp52", "spine-2", "swp3")]
        self.write("problems-lldp_results.ini", "===== leaf-3 =====\n" + "".join(row(port, "Fail", *wanted, "None", "None", "DOWN") for port, *wanted in ports), self.www)
        when = int(time.time()) - 3600
        said = time.strftime("%m-%d %H:%M", time.localtime(when))
        self.write("open-link-down-since.json", {"leaf-3": {"swp52": when, "swp9": when, "swp10": when}})
        self.assertEqual(self.ai()["_cable_problem_lines"](["leaf-3", "Spine-2"]), [
            f"  leaf-3: 3 ports of the plan are DOWN and hear nobody, and were up before (down since {said}): swp52 (spine-2 swp3), swp9 (srv-9 eth1), swp10 (srv-10 eth1)",
            "  leaf-3: 4 ports of the plan are DOWN and no scan has seen them up (a cable or a server that is not there yet): swp11 (srv-11 eth1), swp12 (srv-12 eth1), swp13 (srv-13 eth1), swp14 (srv-14 eth1)"])
        # An older NFA did not write down what it saw up: on the day of the update an uplink that is dead since yesterday "was never up"
        self.write("open-link-down-since.json", {"": {"first": when}, "leaf-3": {"swp9": 0}})
        self.write("problems-lldp_results.ini", "===== leaf-3 =====\n" + row("swp52", "Fail", "spine-2", "swp3", "None", "None", "DOWN"), self.www)
        self.assertEqual(self.ai()["_cable_problem_lines"](["leaf-3", "Spine-2"]), [f"  leaf-3 swp52: expected spine-2 swp3, found nothing, port DOWN, no scan has seen it up since {said}, when NFA began to note it"])
        # Somebody has shut it in the configuration: a new cable was the advice
        self.write("lldp-results/lldp_neighbors.json", {"ports": {"leaf-3": {"swp52": {"oper": "DOWN", "admin_down": True}}}}, self.root / "nfa")
        self.assertIn("found nothing, port DOWN, administratively down on the switch, no scan", self.ai()["_cable_problem_lines"](["leaf-3", "Spine-2"])[0])

    def test_the_uplink_of_sixty_leaves(self):
        """On each of them one server was switched off some days ago, and the list ended before the uplink that is lost since an hour."""
        names = [f"leaf-{n:02}" for n in range(1, 61)]
        self.inventory(*names, "spine-2")
        row, when = "{:<8} {:<8} {:<8} {:<8} {:<8} {:<8} {}\n".format, int(time.time()) - 3600
        self.write("problems-lldp_results.ini", "".join(f"===== {name} =====\n" + row("swp9", "Fail", f"srv-{name}", "eth1", "None", "None", "DOWN") + (
            row("swp52", "Fail", "spine-2", "swp50", "None", "None", "DOWN") if name == "leaf-50" else "") for name in names), self.www)
        self.write("open-link-down-since.json", {name: {"swp9": when, "swp52": when} for name in names})
        self.assertIn("leaf-50 swp52: expected spine-2 swp50", self.ai()["_cable_problem_lines"]([*names, "spine-2"])[0])

    def test_models_and_releases(self):
        self.inventory("leaf-1", "leaf-2", "spine-1", spine_1={"model": "SN2201", "release": "5.9.2"})
        text = self.ai()["build_fabric_summary"]()[0]
        self.assertIn("MODELS: SN5600 on 2 (leaf-1, leaf-2); SN2201 on 1 (spine-1)", text)
        self.assertIn("RELEASES: 5.14.0 on 2 (leaf-1, leaf-2); 5.9.2 on 1 (spine-1)", text)

    def test_the_first_day(self):
        self.inventory("leaf-1")
        for hours, told in ((1, True), (30, False)):
            self.write("events/bgp.json", {"since": int(time.time()) - 3600 * hours, "events": []})
            self.assertEqual("NFA WATCHES THIS FABRIC SINCE" in self.ai()["build_fabric_summary"]()[0], told)

    def test_one_switch_that_is_off_does_not_make_the_others_doubtful(self):
        silent = {"complete": True, "not_read": ["leaf-2"], "generation": {"current": True}, "assets_snapshot_valid": True, "sources": {
            "bgp": {"required": True, "available": True, "current": False, "but_for_silent": True}, "assets": {"required": True, "available": True, "current": True}}}
        say = self.ai()["format_collection_metadata"]
        self.assertIn("bgp=current but for the switches that did not answer", say(silent))
        self.assertIn("NOT READ: leaf-2 did not answer in the last scan: what they do is UNKNOWN, say so. Every other switch answered and can be judged, but for what a line above says could not be read.", say(silent))
        self.assertNotIn("do not conclude", say(silent))
        silent["complete"] = False
        self.assertIn("do not conclude that the fabric is healthy", say(silent))


class OneThatIsOff(Site):
    """A switch that is off for weeks: every answer about the other 39 had a low confidence, and nothing was ever resolved."""

    NAMES = ("leaf-1", "leaf-2", "leaf-3", "spine-1", "spine-2")

    def scan(self, silent=("leaf-3",), **damage):
        self.inventory(*self.NAMES, **{name.replace("-", "_"): {"status": "unreachable"} for name in silent})
        read = [name for name in self.NAMES if name not in silent]
        now = datetime.now().astimezone()
        self.write(".nfa-current.json", {"status": "current", "pipeline_complete": True, "pipeline_id": "p1", "device_count": len(self.NAMES), "completed_at": now.isoformat(), "max_age_seconds": 1800})
        self.write(".pipeline-inputs/collection_status.json", {
            "pipeline_id": "p1", "expected_devices": len(self.NAMES), "counts": {"current": len(read), "unavailable": len(silent), "failed": 0},
            "devices": {name: {"status": "unavailable" if name in silent else "current"} for name in self.NAMES}})
        rows = "".join(f"{name:<20} 192.0.2.{n} 48:b0:2d:00:00:0{n} SN{n} SN5600 5.14.0 up-9-days {'UNREACHABLE' if name in silent else 'OK'} {now:%Y-%m-%d_%H:%M}\n" for n, name in enumerate(self.NAMES, 1))
        self.write("assets.ini", f"Created on {now:%Y-%m-%d %H-%M-%S}\n\nDEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME STATUS LAST-SEEN\n{rows}", self.root / "nfa")
        self.write("lldp_results.ini", "Created on now\n", self.www)
        without = sorted({*silent, *damage.get("bgp", ())})
        self.write("bgp_history.json", {"current_bgp_stats": {}, "collection_coverage": {"expected_devices": 5, "current_bgp_devices": 5 - len(without), "unavailable_bgp_devices": without}})
        self.write("log_summary.json", {"collection_status": "partial" if silent else "current", "coverage": {"expected_devices": list(self.NAMES), "current_devices": read, "partial": bool(silent)}})
        self.write("fabric-tables/summary.json", {"complete": not silent, "devices": [{"hostname": name, "status": "stale" if name in silent else "current"} for name in self.NAMES]})
        self.program = self.ai()
        self.program["_insights_build_evidence"] = ai_insights.build_evidence
        with mock.patch.dict(os.environ, {"NFA_DEVICES_FILE": str(self.root / "nfa/devices.yaml")}):
            return self.program["build_collection_metadata"](self.devices, self.health)

    def verdict(self, metadata, **more):
        confidence = self.program["_build_evidence"](metadata, **more)["confidence"]
        return confidence["level"], confidence["reason"], confidence["complete"]

    def test_the_others_are_judged_and_it_is_named(self):
        whole = self.scan(silent=())
        self.assertEqual((whole["complete"], whole["status"], whole["not_read"]), (True, "current", []))
        self.assertEqual(self.verdict(whole), ("high", "Required collection sources are current and no live check failed.", True))
        metadata = self.scan()
        self.assertEqual((metadata["complete"], metadata["status"], metadata["not_read"]), (True, "current", ["leaf-3"]))
        self.assertEqual(self.verdict(metadata), ("high", "Required collection sources are current and no live check failed. No answer from leaf-3: what it does is unknown.", True))
        self.assertEqual({record["source"]: record["freshness"] for record in self.program["_build_evidence"](metadata)["records"] if record["source"] in ("bgp", "logs", "fabric_tables")},
                         dict.fromkeys(("bgp", "logs", "fabric_tables"), "current"))
        self.assertIn("NOT READ: leaf-3 did not answer in the last scan", self.program["format_collection_metadata"](metadata))
        # The same where the program that weighs the evidence is missing
        self.program["_insights_build_evidence"] = None
        self.assertEqual(self.verdict(metadata), ("high", "Current, complete collection coverage. No answer from leaf-3: what they do is unknown.", True))

    def test_what_is_missing_of_a_switch_that_answered_is_a_gap(self):
        metadata = self.scan(bgp=("leaf-1",))
        self.assertEqual((metadata["complete"], metadata["status"]), (False, "current-partial"))
        level, reason, _complete = self.verdict(metadata)
        self.assertEqual(level, "low")
        self.assertNotIn("No answer from", reason)

    def test_most_of_the_switches_are_silent(self):
        for silent, complete in ((self.NAMES[:2], True), (self.NAMES[:3], False), (self.NAMES, False)):
            self.assertEqual(self.scan(silent=silent)["complete"], complete, silent)

    def test_an_old_scan_is_not_complete(self):
        self.scan()
        old = time.time() - 3 * 3600
        os.utime(self.results / "bgp_history.json", (old, old))
        self.assertIs(self.program["build_collection_metadata"](self.devices, self.health)["complete"], False)

    def test_its_findings_stay_open(self):
        metadata = self.scan(silent=())
        finding = lambda device, text: {"severity": "CRITICAL", "category": "BGP", "device": device, "description": text}
        found = [finding("leaf-1", "a session is down"), finding("leaf-3", "a fan stands still"), finding("fabric", "VNI 10 is missing on leaf-3"), finding("fabric", "VNI 20 is missing on leaf-30 alone")]
        classify = lambda metadata, found: {(row["device"], row["description"]): row["status"] for row in self.program["_classify_findings"](
            found, self.program["_covered_devices_for_findings"](self.devices, metadata["complete"]))}
        self.assertEqual(set(classify(metadata, found).values()), {"NEW"})
        self.assertEqual(classify(self.scan(), []), {("leaf-1", "a session is down"): "RESOLVED", ("fabric", "VNI 20 is missing on leaf-30 alone"): "RESOLVED"})
        # It is back, and what it had is over
        self.assertEqual(classify(self.scan(silent=()), []), {("leaf-3", "a fan stands still"): "RESOLVED", ("fabric", "VNI 10 is missing on leaf-3"): "RESOLVED"})


class Sources(Site):
    """What goes with a question, from the results of the pages: the worst first, and what had no room is said."""

    def rows(self, domain, rows):
        self.write(f"export/{domain}.json", {"rows": rows})

    def test_hardware(self):
        self.inventory(*(f"leaf-{n}" for n in range(1, 400)))
        self.rows("hardware", [{"device": f"leaf-{n}", "health": "EXCELLENT", "cpu_temp_c": 40.0, "psu_status_detail": "PSU status OK"} for n in range(1, 399)]
                  + [{"device": "leaf-399", "health": "CRITICAL", "cpu_temp_c": 46.0, "psu_status_detail": "PSU2: bad"}])
        said = self.context("Are all power supplies fine?")
        self.assertIn("first):\n  leaf-399: CRITICAL, CPU 46 °C, power supplies: PSU2: bad\n", said)
        self.assertRegex(said, r"  \.\.\. \d+ more of 399 have no room here: they are no worse than the last one above")
        self.write("hardware-data/leaf-7_hardware.txt", "PSU1 psu ok\n" * 2000)
        said = self.context("Is the hardware of leaf-7 fine?")
        self.assertIn("leaf-7: EXCELLENT", said)
        self.assertNotIn("leaf-399", said)
        self.assertRegex(said, r"PSU1 psu ok\n\.\.\. cut here, \d+ more characters")

    def test_optics_and_an_analysis_that_is_switched_off(self):
        self.inventory("leaf-1", "leaf-2")
        good = [{"device": "leaf-1", "interface": f"swp{n}", "health": "excellent", "link_margin_db": 5} for n in range(1, 400)]
        self.rows("optical", good + [{"device": "leaf-2", "interface": "swp3", "health": "critical", "rx_lanes": "-40.0 -16.9", "anomalies": "CRITICAL: RX power"}])
        said = self.context("Which module gets too little light?")
        self.assertIn("first):\n  leaf-2:swp3: critical rx=-40.0 -16.9", said)
        self.assertIn(" more of 400 have no room here", said)
        self.write(".nfa-current.json", {"skipped": ["optical"]})
        self.assertNotIn("leaf-2:swp3", self.context("Which module gets too little light?"))

    def test_flaps_are_those_of_the_page_and_not_the_counter_of_the_switch(self):
        self.inventory("leaf-1")
        quiet = {"device": "leaf-1", "interface": "swp10", "status": "ok", "flaps_1h": 0, "flaps_24h": 0, "total_transitions": 412}
        self.rows("flap", [quiet])
        self.write("flap-data/leaf-1_carrier_transitions.txt", "===CARRIER_TRANSITIONS===\nswp10:412\n")
        said = self.context("Which links are flapping?")
        self.assertIn("none of 1 ports changed its link in the last 24 hours.", said)
        self.assertNotIn("412", said)
        self.rows("flap", [quiet, {**quiet, "interface": "swp11", "status": "warning", "flaps_1h": 2, "flaps_24h": 5}])
        self.assertIn("  leaf-1 swp11: 2 in 1h, 5 in 24h (warning); 412 changes since the switch started", self.context("Which links are flapping?"))

    def test_congestion(self):
        self.inventory("leaf-1")
        row = {"device": "leaf-1", "interface": "swp1", "status": "ecn", "loss_delta": 0, "ecn_marked_rate": 416.6, "ecn_share_percent": 0.5}
        self.rows("pfc-ecn", [row, {**row, "interface": "swp2", "status": "loss", "loss_delta": 7}, {**row, "interface": "swp3", "status": "quiet"}])
        said = self.context("Why is the training job slow?")
        self.assertIn("PFC/ECN (last sample of the one traffic class that NFA reads; 2 of 3 ports with any of it;", said)
        self.assertLess(said.index("leaf-1 swp2: loss, discards 7"), said.index("leaf-1 swp1: ecn, discards 0"))

    def test_drops_and_ports_that_were_not_read(self):
        """In a class that may drop the page calls 400,000 discards no finding, and the model read "no discard on any port"."""
        self.inventory("leaf-1", "leaf-2")
        row = {"device": "leaf-1", "interface": "swp1", "status": "quiet", "loss_delta": 0, "loss_minimum": None}
        waiting = [{**row, "device": "leaf-2", "interface": f"swp{n}", "status": status, "loss_delta": None} for n, status in enumerate(("first_sample", "counter_reset", "collection_error"))]
        self.write("export/pfc-ecn.json", {"extra": {"traffic_class": 3}, "rows": [row, {**row, "interface": "swp5", "loss_delta": 400000}, *waiting]})
        said = self.context("Why is the storage slow?")
        self.assertIn("PFC/ECN (last sample of traffic class 3, the only one that NFA reads; 1 of 2 ports with any of it;", said)
        self.assertIn(" Nothing is known of 2 ports, which have their first sample only: leaf-2. Nothing is known of 1 ports, which could not be read: leaf-2.\n"
                      "  leaf-1 swp5: full buffer, discards 400000,", said)
        self.rows("pfc-ecn", [row, *waiting])
        self.assertIn("no pause frame, no ECN mark and no discard on any of 1 ports. Nothing is known of 2 ports", self.context("Why is the storage slow?"))
        self.rows("pfc-ecn", waiting)
        self.assertNotIn("no discard", self.context("Why is the storage slow?"))

    def test_the_plan_writes_the_switches_in_capitals(self):
        self.inventory("leaf-2", "leaf-3")
        self.rows("flap", [{"device": "LEAF-2", "interface": "swp7", "status": "ok", "flaps_1h": 4, "flaps_24h": 4, "total_transitions": 10}])
        self.assertIn("LEAF-2 swp7: 4 in 1h", self.context("Is leaf-2 flapping?"))
        self.assertIn("the last analysis has no port of leaf-3: nothing is known", self.context("Is leaf-3 flapping?"))
        self.write("topology.dot", '# ---- uplinks ----\n"LEAF-2":"swp51" -- "SPINE-1":"swp2"\n"LEAF-3":"swp51" -- "SPINE-1":"swp3"\n// "LEAF-2":"swp52" -- "SPINE-2":"swp2"\n', self.www)
        self.assertIn("1 of 2 links, those of the switches in the question):\n  LEAF-2 swp51 -- SPINE-1 swp2", self.context("Where do the cables of leaf-2 go?"))

    def test_an_empty_port_is_told_before_the_good_ones(self):
        self.inventory("leaf-1")
        self.rows("optical", [{"device": "leaf-1", "interface": f"swp{n}", "health": "good", "link_margin_db": 5} for n in range(1, 300)] + [{"device": "leaf-1", "interface": "swp300", "health": "unplugged"}])
        self.assertIn("first):\n  leaf-1:swp300: unplugged", self.context("Is a module missing?"))

    def test_where_a_server_is(self):
        self.inventory("leaf-1", "leaf-2", "leaf-3")
        mac, address = "0c:42:a1:00:00:68", "10.1.10.104"
        for name, rows in (("leaf-1", [{"mac": mac, "interface": "bond1", "vlan": "10", "bond_ports": ["swp1"]}]),
                           ("leaf-2", [{"mac": mac, "interface": "vxlan48", "vlan": "10", "remote": True}]), ("leaf-3", [])):
            self.write(f"fabric-tables/{name}.json", {"arp": [{"ip": address, "mac": mac, "interface": "vlan10", "vrf": "RED"}] if rows else [], "mac": rows,
                                                      "addresses": [{"ip": "10.1.10.1", "interface": "vlan10", "vrf": "RED"}]})
        self.write("lldp-results/lldp_neighbors.json", {"neighbors": {"leaf-1": {"swp1": {"device": "web2", "port": "eth1"}}}, "ports": {}}, self.root / "nfa")
        for question, line in (
                (f"Where is {address}?", f"  {address}: in VRF RED: MAC {mac}, on leaf-1 bond1 (swp1), VLAN 10; behind a VTEP for leaf-2"),
                (f"On which port is {mac.upper().replace(':', '-')}?", f"  MAC {mac.upper().replace(':', '-')}: on leaf-1 bond1 (swp1), VLAN 10; behind a VTEP for leaf-2"),
                ("Who has 10.1.10.1?", "  10.1.10.1: an address of vlan10 in VRF RED on leaf-1, leaf-2, leaf-3"),
                ("Where is 10.1.10.99?", "  10.1.10.99: in no ARP or address table of the last scan (a host that is silent is in none)"),
                ("Where is web2 connected?", "  web2: by LLDP on leaf-1 swp1 (its port eth1)")):
            self.assertIn("WHERE THEY ARE (tables and LLDP of the last scan, every switch):\n" + line, self.context(question), question)
        self.assertNotIn("WHERE", self.context("Is leaf-1 fine at 10:15:20, and 192.0.2.1?"))
        self.assertNotIn("WHERE", self.context("Why has leaf-1 no route to 10.1.20.0/24?"))
        # On a very large site the time ends before the tables do
        self.assertIn("not every switch was looked at", self.ai()["build_where_context"](f"Where is {address}?", self.devices, seconds=-1))

    def places(self, **tables):
        for name, rows in tables.items():
            self.write(f"fabric-tables/{name.replace('_', '-')}.json", {"arp": [], "mac": [], "addresses": [], "_collection": {"status": "current"}, **rows})

    def test_a_server_that_is_off(self):
        """The kernel keeps "10.1.10.77 dev vlan10 FAILED", and the model read "an address of leaf-1 vlan10"."""
        self.inventory("leaf-1", "leaf-2", "border-1")
        failed = {"ip": "10.1.10.77", "mac": "", "interface": "vlan10", "vrf": "RED", "state": "FAILED"}
        self.places(leaf_1={"arp": [failed]}, leaf_2={"arp": [failed]})
        self.assertIn("  10.1.10.77: in VRF RED leaf-1, leaf-2 asked for it and got no answer: a host that is off, or not in this VLAN\n", self.context("Why is 10.1.10.77 not reachable?") + "\n")
        # One old entry hides no server that is alive, and the same address of another tenant is another machine
        mac = "0c:42:a1:00:00:77"
        self.places(leaf_1={"arp": [{**failed, "mac": mac, "state": "REACHABLE"}], "mac": [{"mac": mac, "interface": "swp7", "vlan": "10"}]}, leaf_2={"arp": [{**failed, "vrf": "BLUE"}]}, border_1={"arp": [failed]})
        self.assertIn(f"  10.1.10.77: in VRF RED: MAC {mac}, on leaf-1 swp7, VLAN 10; in VRF BLUE leaf-2 asked for it", self.context("Where is 10.1.10.77?"))

    def test_a_firewall_at_a_routed_port(self):
        """Such a port has no MAC table, and the firewall was "on no port of a switch that was read"."""
        self.inventory("border-1", "leaf-1")
        row = {"ip": "10.255.1.1", "mac": "48:b0:2d:0f:00:01", "interface": "swp5.10", "vrf": "RED", "state": "REACHABLE"}
        self.places(border_1={"arp": [row]}, leaf_1={"arp": [{**row, "interface": "vlan4001_l3", "extern_learn": True, "state": "NOARP"}]})
        self.assertIn("  10.255.1.1: in VRF RED: MAC 48:b0:2d:0f:00:01, at the routed port border-1 swp5.10\n", self.context("Where is the firewall 10.255.1.1?") + "\n")

    def test_the_same_address_of_ten_tenants(self):
        self.inventory("leaf-1")
        mac = "0c:42:a1:00:10:{:02}".format
        self.places(leaf_1={"arp": [{"ip": "192.168.1.10", "mac": mac(n), "interface": f"vlan{n}", "vrf": f"T{n:02}"} for n in range(1, 11)], "mac": [{"mac": mac(n), "interface": f"swp{n}", "vlan": str(n)} for n in range(1, 11)]})
        said = self.context("Where is 192.168.1.10?")
        self.assertIn("in VRF T06: MAC 0c:42:a1:00:10:06, on leaf-1 swp6, VLAN 6; and with 4 more MAC addresses in other VRFs, which are not listed here", said)

    def test_the_port_it_is_plugged_into(self):
        """Twelve access switches have learned the MAC on their uplink, and the list ended after eight."""
        mac, names = "0c:42:a1:00:77:01", [f"mgmt-{n:02}" for n in range(1, 13)]
        self.inventory(*names, "agg-01")
        self.write("lldp-results/lldp_neighbors.json", {"neighbors": {**{name: {"swp49": {"device": "agg-01", "port": "swp1"}} for name in names}, "agg-01": {"swp11": {"device": "mgmt-11", "port": "swp49"}}}, "ports": {}}, self.root / "nfa")
        at = lambda port, **more: {"mac": [{"mac": mac, "interface": port, "vlan": "100"}], "bmc": {"macs": [{"mac": mac, "port": port, "vlan": 100}]}, **more}
        self.places(**{name.replace("-", "_"): at("swp7" if name == "mgmt-11" else "swp49") for name in names}, agg_01=at("swp11"))
        self.assertIn(f"  MAC {mac}: on mgmt-11 swp7, VLAN 100\n", self.context(f"Where is {mac}?") + "\n")
        # A switch that is off for three weeks has it in its old table
        self.places(mgmt_11=at("swp49"), mgmt_02=at("swp9", _collection={"status": "stale", "last_success": "2026-12-12T10:00:00+04:00"}), mgmt_03=at("swp8"))
        self.assertIn(f"  MAC {mac}: on mgmt-03 swp8, VLAN 100\n", self.context(f"Where is {mac}?") + "\n")
        self.places(**{name.replace("-", "_"): {} for name in names}, agg_01={})
        self.places(mgmt_02=at("swp9", _collection={"status": "stale", "last_success": "2026-12-12T10:00:00+04:00"}))
        self.assertIn("on mgmt-02 swp9, VLAN 100, as of 2026-12-12 10:00: the last scan did not read that switch", self.context(f"Where is {mac}?"))

    def test_the_gateway_of_forty_leaves(self):
        names = [f"leaf-{n:02}" for n in range(1, 41)]
        self.inventory(*names)
        own = lambda vlan, vrf: {"ip": "10.1.10.1", "interface": vlan, "vrf": vrf}
        self.places(**{name.replace("-", "_"): {"addresses": [own("vlan10", "RED"), own("vlan1010", "BLUE")]} for name in names})
        self.assertIn("  10.1.10.1: an address of vlan10 in VRF RED on 40 switches: leaf-01, leaf-02, leaf-03, leaf-04, leaf-05, leaf-06, leaf-07, leaf-08 and 32 more; "
                      "an address of vlan1010 in VRF BLUE on 40 switches: ", self.context("Who has the gateway 10.1.10.1?"))

    def test_a_vlan_that_no_configuration_names(self):
        self.inventory("leaf-1", "leaf-2")
        self.places(leaf_1={"mac": [{"mac": "x", "interface": "swp5", "vlan": "10"}], "vtep": [{"mac": "y", "remote_vtep": "10.0.0.9", "vni": "10010"}]}, leaf_2={"addresses": [{"ip": "10.1.10.3", "interface": "vlan10", "vrf": "RED"}]})
        said = self.context("Which switches have VLAN 10 and 20?")
        self.assertIn("  VLAN 10: no configuration has been collected yet\n    in the tables of the last scan (a MAC address, a gateway or a remote VTEP in it): leaf-1, leaf-2\n  VLAN 20: no ", said)
        self.write("configs/leaf-1.txt", "nv set bridge domain br_default vlan 10,20 vni auto\nnv set bridge domain br_default vlan-vni-offset 10000\n", self.www)
        said = self.context("Where is VNI 10010?")
        self.assertIn("  VNI 10010: configured on 1 switch: leaf-1\n    nv set bridge domain br_default vlan 10,20 vni auto (VNI 10010 is VLAN 10 there): leaf-1", said)
        self.assertIn("VNI 10030: in none of the 1 collected configurations", self.context("Where is VNI 10030?"))
        # What a switch had that is off for three weeks, and a search that did not come to its end
        self.places(leaf_1={}, leaf_2={"mac": [{"mac": "x", "interface": "swp5", "vlan": "30"}], "_collection": {"status": "stale", "last_success": "2026-12-12T10:00:00+04:00"}})
        said = self.context("Which switches have VLAN 30?")
        self.assertIn("  VLAN 30: in none of the 1 collected configurations\n    in the old table of a switch that the last scan did not read: leaf-2 (as of 2026-12-12 10:00)", said)
        self.assertNotIn("the search was ended", said)
        self.assertIn("(after -1 s the search was ended: the tables of 2 of 2 switches were not looked at)", self.ai()["build_vlan_context"]("Which switches have VLAN 30?", seconds=-1))
        # As another program writes it, without the space
        (self.results / "fabric-tables/leaf-1.json").write_text(json.dumps({"mac": [{"mac": "x", "interface": "swp5", "vlan": 31}]}, separators=(",", ":")))
        self.assertIn("  VLAN 31: in none of the 1 collected configurations\n    in the tables of the last scan (a MAC address, a gateway or a remote VTEP in it): leaf-1", self.context("Which switches have VLAN 31?"))

    def test_which_switches_have_a_vlan(self):
        self.inventory("leaf-1", "leaf-2", "leaf-3")
        for name, vlans in (("leaf-1", "10,20-30"), ("leaf-2", "24"), ("leaf-3", "240")):
            self.write(f"configs/{name}.txt", f"nv set bridge domain br_default vlan {vlans}\nnv set interface swp1 description 'vlan 24'\n"[:None if name != "leaf-3" else 45], self.www)
        said = self.context("Which switches carry VLAN 24?")
        self.assertIn("  VLAN 24: configured on 2 switches: leaf-1, leaf-2\n", said)
        self.assertIn("nv set bridge domain br_default vlan 10,20-30: leaf-1", said)
        self.assertIn("VLAN 99: in none of the 3 collected configurations", self.context("Is there a VLAN 99?"))

    def test_a_plan_and_profiles_that_are_too_long(self):
        self.inventory("leaf-1", "leaf-2")
        links = "".join(f'"leaf-{1 + n % 2}":"swp{n}" -- "srv-{n}":"eth1"\n' for n in range(400))
        self.write("topology.dot", f'graph "P" {{\n{links}"spine-9":"swp1" -- "leaf-2":"swp99"\n}}\n', self.www)
        said = self.context("Where do the cables go?")
        self.assertIn("PLANNED CABLES (topology.dot, 401 of 401 links):\n  leaf-1 swp0 -- srv-0 eth1\n", said)
        self.assertRegex(said, r"\n  \.\.\. \d+ more of 401 have no room here")
        said = self.context("Where do the cables of leaf-2 go?")
        self.assertIn("201 of 401 links, those of the switches in the question):", said)
        self.assertNotIn("  leaf-1 swp0 ", said)
        text = "vlan_profiles:\n" + "".join(f"  VLAN_{n}:\n    vlan_id: {n}\n    vrf: RED\n" for n in range(100, 400))
        entries = self.ai()["_profile_entries"]
        self.assertTrue(entries(text, "In which VRF is VLAN 350?").startswith("(300 entries)\n  VLAN_350: vlan_id: 350, vrf: RED\n  VLAN_100: "))
        self.assertRegex(entries(text, ""), r"\.\.\. \d+ more of 300 have no room here")
        self.assertEqual(entries("a: 1\n", ""), "a: 1\n")

    def test_without_an_ansible_project_nothing_is_missing(self):
        self.inventory("leaf-1")
        self.write("configs/leaf-1.txt", "nv set interface swp1 link mtu 9216\n", self.www)
        self.write("site/vlan_profiles.yaml", "vlan_profiles: of another site\n", self.root)
        ai, used, gaps = self.ai(), set(), set()
        ai["_ansible_dir_from_conf"] = lambda: ""
        said = ai["build_context_for_question"]("Is the MTU of the vlan consistent?", self.devices, self.health, used, gaps)
        self.assertIn("nv set interface swp1 link mtu 9216", said)
        self.assertNotIn("another site", said)
        self.assertNotIn("Cannot check", said)
        self.assertEqual(gaps, set())

    def test_the_query_of_the_plan_in_both_forms(self):
        ai = self.ai()
        asked = []
        ai["_load_active_p2p"] = lambda: ({}, "")
        ai["_p2p_precise_entry"] = lambda _conns, device, port: asked.append((device, port)) or {"port": port}
        for form in ("leaf-1:swp49", "leaf-1 swp49", "leaf-1", "GPU Server 01:M1"):
            ai["run_p2p_lookup"](form)
        self.assertEqual(asked, [("leaf-1", "swp49"), ("leaf-1", "swp49"), ("leaf-1", None), ("GPU Server 01", "M1")])
        self.assertIn("use [P2P: <device>:<port>] to query", PROGRAM)

    def test_the_drill_down_asks_in_the_vrf_of_the_session(self):
        self.inventory("leaf-1")
        ai, asked = self.ai(), []
        ai["run_device_tool"] = lambda _device, command, *_args, **_kwargs: asked.append(command) or (True, "ok")
        for text in ("Session to 10.9.9.9 in VRF TENANT-B is down", "Session to swp51 is down"):
            ai["_run_critical_drilldown"]([{"device": "leaf-1", "category": "BGP", "description": text}], self.devices, "", time.monotonic() + 60)
        self.assertEqual([command for command in asked if command.startswith("nv")], ["nv show vrf TENANT-B router bgp neighbor", "nv show vrf default router bgp neighbor"])
        vrf = ai["_vrf_of_finding"]
        self.assertEqual([vrf("leaf-1", text) for text in ("the session in the TENANT-B VRF is down", "All sessions of VRF down on leaf-1", "sessions in 3 VRFs are down", "swp51 in default VRF not established")],
                         ["TENANT-B", "", "", ""])
        self.sessions(leaf_1=[self.session("10.9.9.9", "active", vrf="RED")])
        self.assertEqual([self.ai()["_vrf_of_finding"]("leaf-1", text) for text in ("session of red lost", "VRF lost its route")], ["RED", ""])


class HowFarBack(Site):
    def test_the_time_that_is_asked_about_is_in_the_window(self):
        window = self.ai()["_timeline_window_for_question"]
        for wanted, questions in {
                "1h": ("What happened in the last hour?", "Son bir saatte ne oldu?", "son 15 dakikada ne oldu?"),
                # What is so for an hour began before it, and two days ago is up to three days ago
                "6h": ("Why has leaf-01 been down for an hour?", "Can we find out why leaf-01 is down for an hour?", "Bir saattir yavaş", "Was ist vor zwei Stunden passiert?", "Did anything break in the past few hours?", "Son 3 saatte ne değişti?", "2 saat önce ne oldu?"),
                # In the afternoon yesterday's morning is more than a day ago
                "48h": ("What happened yesterday morning?", "What happened yesterday evening?", "Dün akşam ne oldu?", "What changed since yesterday?", "Dün sabah ne oldu?", "Dünkü kesinti neden oldu?", "What changed in the last two days?",
                        "Son iki günde ne değişti?", "Was hat sich seit gestern geändert?"),
                "24h": ("Son 24 saatteki olaylar neler?", "Saat 3'ten beri yavaş", "Why is BGP down since 03:00?", "Why is it down since 3 am?", "What broke?", "Which links went down?", "Did anything change?", "Kablo neden koptu?", "Should I worry about what happened last night?", "What happened at 3 am?", "Was ist um 3 Uhr passiert?", "Who changed the config?", "Değişen bir şey var mı?", "What happened last night?", "Were there any problems last night?", "What changed this morning?", "What changed?", "BUGÜN NE OLDU?",
                        "Dün gece ne oldu?", "Gece neler oldu?", "Bu sabah ne değişti?", "Was ist in den letzten 24 Stunden passiert?"),
                # "hafta" begins with the h of an hour
                "7d": ("What happened two days ago?", "2 gün önce ne oldu?", "iki gündür neden yavaş?", "Was ist vor zwei Tagen passiert?", "Was ist seit dem 30.12. passiert?", "What happened on May 2?", "What changed since 28 May?", "Son bir haftada ne oldu?", "Bir hafta önce ne oldu?", "iki haftadır neden yavaş?", "Son bir haftanın özeti", "What happened a week ago?", "What changed since January 1?",
                       "28 Aralık'ta ne oldu?", "Ayın 28'inden beri yavaş", "Was war am Mittwoch los?", "What changed on 2026-12-28?", "When did swp1 go down?", "Seit wann ist leaf-01 aus?", "What happened over the weekend?", "What changed since Friday?", "Hafta sonu ne oldu?", "What changed in the last three days?",
                       "Pazartesiden beri ne değişti?", "What happened in the last month?", "Was hat sich seit Montag geändert?"),
                # What would be, or may be done, has no time that is over, and a route target is no clock
                None: ("What happens if spine-02 goes down?", "Which changes do I need for RoCE?", "Which configuration has to be changed for RoCE?", "Port 5 am leaf-03 prüfen", "Läuft leaf-03 auf 5.11.?",
                       "May 2 cables share a port?", "When can I reboot leaf-01?", "Can I take spine-02 down for an hour?", "Is it safe to take spine-02 down next week?", "Wann kann ich spine-02 neu starten?",
                       "Spine-02'yi ne zaman kapatabilirim?", "Is the route target 10:20 imported?", "Is an upgrade to 5.12. safe?", "Why is 10.1.20.15 slow?", "Where is 44:38:39:01:02:03?", "How do I change the MTU?", "May I reboot leaf-01?", "Is BGP fine?", "Is the last device of the rack up?", "How many hours has leaf-01 been up?", "Show the MTU for 3 leaves", "Hangi modüller kötü?", "Is NTP fine?")}.items():
            for question in questions:
                with self.subTest(question=question):
                    self.assertEqual(window(question), wanted)

    def test_the_report_knows_how_many_findings_are_acknowledged(self):
        """"Count unknown" stood in every report."""
        ai = self.ai()
        self.assertEqual(ai["_suppressions_in_force"](), 0)
        ai["add_suppression"]("leaf-1", "BGP", "swp7", "planned", 3600)
        self.assertEqual(ai["_suppressions_in_force"](), 1)
        self.assertIn('(6) Suppressed: the count of operator-acknowledged findings, here {acknowledged}. "', PROGRAM)
        # 227 ports without traffic beside 583 excellent ones made the bit errors "UNKNOWN" in every report
        self.assertIn('without traffic, without a module or shut have nothing to measure and are no "', PROGRAM)
        # Five sessions that had come back within two seconds were "CRITICAL, ongoing" for three hours, by their log lines
        self.assertIn("what is over, such as a session that is Established again or the log line of its reset, is INFO", self.ai()["_FINDINGS_CONTRACT_PROMPT"])

    def test_what_the_timeline_page_has_is_told(self):
        """A cable in the wrong port and an MLAG pair that broke in the night: the page had both, the model read of no event."""
        now = int(time.time())
        event = {"ts": now - 7200, "severity": "critical", "device": "leaf-1", "object": "mlag pair", "kind": "mlag-broken", "detail": "leaf-1 / leaf-2: no peer"}
        for name, row in (("mlag", event), ("cables", {**event, "kind": "cable-wrong", "detail": "swp1 goes to srv02"}), ("duplicate", {**event, "detail": "of an analysis that is off"}),
                          ("log", {**event, "severity": "warning", "detail": "no critical line"})):
            self.write(f"monitor-results/events/{name}.json", {"updated_at": now, "since": now - 90000, "dropped_through": 0, "events": [row]}, self.www)
        self.write("monitor-results/.nfa-current.json", {"skipped": ["duplicate"]}, self.www)
        timeline = ai_insights.build_timeline(monitor_dir=self.results, web_root=self.www, window="24h", now=now)
        self.assertEqual({(row["source"], row["summary"]) for row in timeline["events"]}, {("mlag", "leaf-1 / leaf-2: no peer"), ("cables", "swp1 goes to srv02")})
        status = {row["source"]: row["status"] for row in timeline["coverage"]}
        self.assertEqual((status["mlag"], status["cables"], "duplicate" in status), ("ok", "ok", False))
        # The slash between two names is no path
        public = self.ai()["_safe_public_metadata"]
        self.assertEqual(public("leaf-1 / leaf-2 in /home/nfa/x"), "leaf-1 / leaf-2 in [path]")
        # "disk [path] is 96% full" named no disk, and "File changed by hand: [path]" no file
        for text in ("disk /var is 96% full", "File changed by hand: /etc/cumulus/switchd.conf", "/var/log: read-only", "net.ipv4.ip_forward (/proc/sys/net/ipv4/ip_forward) is 0"):
            self.assertEqual(public(text), text)
        for text in ("/var/www/html/x", "/var/lib/nfa/ai/analysis.json", "/opt/nfa", "/root/.ssh/id_rsa", "/varnish/x"):
            self.assertEqual(public(text), "[path]")


class ABusyDay(unittest.TestCase):
    """Spine-2 of forty leaves dies at the end of an ordinary day: seven of the forty lines had room, beside ten of the day."""

    def setUp(self):
        self.now = 1_800_000_000
        event = lambda back, severity, device, summary, category="cables": {
            "id": f"{category}-{device}-{back}-{summary}", "ts": self.now - back, "category": category, "source": category, "severity": severity, "device": device, "subject": "", "summary": summary}
        self.day = [event(86000 - 400 * n, "warning", f"leaf-{1 + n % 40:02}", f"swp{n % 48} is down, the design has srv-{n} eth1 there") for n in range(200)]
        self.day += [event(600 + n, "critical", f"leaf-{n:02}", "BGP snapshot changed: established 8→6; down 0→2", "bgp") for n in range(1, 41)]
        self.day += [event(900, "warning", f"leaf-{n:02}", f"swp50 is down, the design has spine-02 swp{n} there") for n in range(1, 41)]
        self.day += [event(500, "critical", "spine-02", "does not answer", "system")]

    def told(self, events, **more):
        text = ai_insights.timeline_prompt_context({"window": "24h", "from": self.now - 86400, "to": self.now, "events": events, **more}, 9000)
        self.assertLessEqual(len(text), 9000)
        return json.loads(text.split("\n", 1)[1])

    def test_an_incident_of_this_hour_keeps_its_place(self):
        found = self.told(sorted(self.day, key=lambda event: event["ts"]))
        late = [(event["device"], event["summary"]) for event in found["events"] if event["summary"].startswith(("BGP", "does not", "swp50"))]
        some = "leaf-01, leaf-02, leaf-03, leaf-04, leaf-05, leaf-06, leaf-07, leaf-08, ..."
        self.assertEqual(late, [("40 switches", f"swp50 is down, the design has spine-02 swp1 there; the others the same with their own ports and numbers ({some})"),
                                ("40 switches", "BGP snapshot changed: established 8→6; down 0→2 (leaf-33, leaf-34, leaf-35, leaf-36, leaf-37, leaf-38, leaf-39, leaf-40, ...)".replace(
                                    "leaf-33, leaf-34, leaf-35, leaf-36, leaf-37, leaf-38, leaf-39, leaf-40, ...", some)), ("spine-02", "does not answer")])
        self.assertRegex(found["events_without_room"], r"^\d+ of 203 events of this window: \d+ warning$")
        flaps = ai_insights._together([{**self.day[200], "id": str(n), "device": f"leaf-{n}", "summary": f"BGP session flap: leaf-{n} vrf default leaf-10(swp{n})"} for n in (1, 2, 3)])
        self.assertEqual([event["summary"] for event in flaps], ["BGP session flap: each vrf default leaf-10(swp1); the others the same with their own ports and numbers (leaf-1, leaf-2, leaf-3)"])
        # Two switches are two lines, and the same an hour later is another event
        self.assertEqual(len(ai_insights._together(self.day[200:202] + [{**self.day[200 + n], "ts": self.now + 4000} for n in range(3, 6)])), 3)

    def test_what_is_critical_has_room_before_what_is_not(self):
        critical = [{**self.day[200], "id": str(n), "ts": self.now - 50 * n, "summary": f"fault {chr(97 + n % 26)}{chr(97 + n // 26)}"} for n in range(30)]
        order = ai_insights._from_every_part(self.day[:200] + critical)
        self.assertEqual(len(order), 230)
        self.assertEqual([event["severity"] for event in order[:45]].count("critical"), 30)
        self.assertEqual(ai_insights._from_every_part([]), [])
        # The line of the log behind the event that says the same
        line = {**critical[0], "id": "line", "category": "log_critical", "ts": self.now + 1}
        self.assertEqual([event["id"] for event in ai_insights._from_every_part([line, critical[0]])], ["0", "line"])

    def test_the_spine_is_not_one_of_the_leaves(self):
        """"41 switches: established 8→6 (leaf-01, ...)": the spine that lost all of its 80 sessions was not named."""
        spine = {**self.day[200], "id": "spine", "device": "spine-02", "ts": self.now - 580, "summary": "BGP snapshot changed: established 80→0; down 0→80"}
        told = [(event["device"], event["summary"].partition(" (")[0]) for event in ai_insights._together(self.day[200:240] + [spine])]
        self.assertEqual(told, [("40 switches", "BGP snapshot changed: established 8→6; down 0→2"), ("spine-02", "BGP snapshot changed: established 80→0; down 0→80")])
        # Its own address and rate make no difference
        same = [{**self.day[200], "id": str(n), "device": f"leaf-{n}", "summary": f"session to 10.0.0.{n} lost, {n}.5 messages a minute"} for n in range(1, 9)]
        self.assertEqual([event["device"] for event in ai_insights._together(same)], ["8 switches"])

    def test_an_incident_that_grows_is_news(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        site = Site()
        site.root = Path(folder.name)
        site.www = site.root / "www"
        news = site.ai()["_timeline_news"]
        line = lambda events, **more: {"to": self.now - 500, "coverage": [{"source": "bgp", "status": "ok"}], "events": events, **more}
        lost = self.day[200:210]
        before, after = ai_insights._together(lost), ai_insights._together(lost + [{**lost[0], "id": "new", "device": "leaf-77", "ts": self.now - 100}])
        self.assertEqual((len(before), len(after)), (1, 1))
        self.assertEqual(news(line(before), line(before)), [])
        self.assertEqual([event["device"] for event in news(line(after), line(before))], ["11 switches"])
        # An hour later there is room for each of them: nothing has happened
        self.assertEqual(news(line(lost), line(before, shortened=True)), [])


class Incidents(Site):
    def found(self):
        return ai_correlate.correlate(ai_correlate.collect_anomalies(str(self.results)), [
            {"a_dev": "leaf-1", "a_port": "swp49", "b_dev": "spine-1", "b_port": "swp1"}])

    def test_what_is_as_it_should_be_is_no_incident(self):
        self.sessions(leaf_1=[self.session("spine-1(swp49)", "idle", "01:00:00", admin_down=True), self.session("spine-1(swp49)", "idle", "01:00:00", "L2VPN EVPN", admin_down=True)],
                      spine_1=[self.session("leaf-1(swp1)", "active", "01:00:00", shut_there="leaf-1")])
        now = time.time()
        self.write("pfc_ecn_history.json", {"version": 1, "history": {key: [{"sample_status": "analyzed", "signal": signal, "timestamp": now}] for key, signal in (
            ("leaf-1:swp49", "ecn"), ("spine-1:swp1", "combined"), ("spine-1:swp2", "pfc"))}})
        self.write("optical_history.json", {"current_optical_stats": {"leaf-1:swp9": {"health_status": "down"}}})
        self.assertEqual(self.found(), [])

    def test_one_of_two_sessions_was_shut(self):
        """The one that the BGP report marks is no fault, and the lost one beside it is."""
        down = lambda *rest, **more: self.session(*rest, **{"state": "active", "uptime": "00:40:00", **more})
        self.sessions(border_1=[down("core-1(10.1.1.1)", vrf="RED", admin_down=True), down("core-1(10.1.2.1)", vrf="BLUE")],
                      core_1=[down("border-1(10.1.1.2)", vrf="RED", shut_there="border-1"), down("border-1(10.1.2.2)", vrf="BLUE")])
        self.assertEqual([incident["summary"] for incident in self.found()], ["border-1: bgp active", "core-1: bgp active"])
        # A neighbor whose cable nobody has plugged yet
        self.sessions(leaf_1=[down("swp7", uptime="never", not_up_yet=True)])
        self.assertEqual(self.found(), [])

    def test_the_link_that_was_lost_beside_a_server_on_each_leaf(self):
        """One server each was off at sixty leaves for days, and the uplink that was lost an hour ago was a part of "fabric-wide"."""
        down = lambda name, port, **more: self.session(f"{name}({port})", "idle", "01:00:00", **more)
        leaves = {f"leaf_{n}": [down(f"srv-{n}", "swp7")] for n in range(1, 9)}
        leaves["leaf_1"].append(down("spine-1", "swp49"))
        self.sessions(**leaves, spine_1=[down("leaf-1", "swp1")])
        self.assertEqual([incident["summary"] for incident in self.found()], ["Fabric-wide bgp session_state anomaly on 8 of 9 devices", "Expected link leaf-1:swp49 <-> spine-1:swp1 degraded on both ends"])

    def test_a_session_that_a_restart_lost(self):
        self.sessions(leaf_1=[self.session("swp51", "idle", "never", was_up=True), self.session("swp7", "idle", "never")])
        self.assertEqual([(incident["severity"], incident["evidence"][0]["detail"]) for incident in self.found()], [
            ("CRITICAL", "BGP neighbor swp51 not established (state idle, down since FRR was started again, up before)"), ("WARNING", "BGP neighbor swp7 never established (state idle)")])

    def test_a_lost_session_says_which_one_and_since_when(self):
        both = lambda *rest: [self.session(*rest, family=family) for family in ("IPv4 Unicast", "L2VPN EVPN")]
        self.sessions(leaf_1=both("spine-1(swp49)", "active", "01:00:00") + both("swp7", "idle", "never"), spine_1=both("leaf-1(swp1)", "active", "01:00:00"))
        self.assertEqual(ai_correlate.render_candidates(self.found()).splitlines(), [
            "INCIDENT CANDIDATES (2, deterministic pre-correlation):",
            "[CRITICAL] link-degradation Expected link leaf-1:swp49 <-> spine-1:swp1 degraded on both ends",
            "  bgp leaf-1:swp49: BGP neighbor spine-1(swp49) not established (state active, down for 01:00:00)",
            "  bgp spine-1:swp1: BGP neighbor leaf-1(swp1) not established (state active, down for 01:00:00)",
            "[WARNING] protocol leaf-1:swp7: bgp idle",
            "  bgp leaf-1:swp7: BGP neighbor swp7 never established (state idle)"])

    def test_a_switch_in_maintenance_mode(self):
        self.sessions(leaf_1=[self.session("spine-1(swp49)", "active", "01:00:00"), self.session("spine-2(swp50)", "active", "01:00:00")],
                      spine_1=[self.session("leaf-1(swp1)", "idle", "01:00:00"), self.session("leaf-2(swp2)", "idle", "01:00:00")])
        self.write("export/fabric-check.json", {"rows": [{"check": "maintenance-mode", "device_a": "Spine-1", "port_a": "all-interfaces", "detail": "in maintenance mode"}]})
        self.assertEqual([incident["summary"] for incident in self.found()], ["leaf-1:swp50: bgp active"])
        # In the other mode the sessions stay up, and one that is down is a fault
        self.write("export/fabric-check.json", {"rows": [{"check": "maintenance-mode", "device_a": "Spine-1", "port_a": "all-protocols", "detail": "in maintenance mode"}]})
        self.assertEqual([incident["severity"] for incident in self.found()], ["CRITICAL"] * 3)

    def test_an_analysis_that_is_switched_off(self):
        self.write("optical_history.json", {"current_optical_stats": {"leaf-1:swp9": {"health_status": "critical"}}})
        self.assertEqual([incident["severity"] for incident in self.found()], ["CRITICAL"])
        self.write(".nfa-current.json", {"skipped": ["optical"]})
        self.assertEqual(self.found(), [])

    def test_a_module_that_the_plan_names_otherwise(self):
        same, other = self.ai()["_v2_same_module"], "named otherwise in the plan, cannot be compared"
        for planned, installed, verdict in (
                ("MMA4Z00-NS", "MMS4X00-NM", "MISMATCH"), ("QSFP-100G-SR4", "QSFP-100G-LR4", "MISMATCH"), ("QDD-400G-DR4", "QDD-400G-XDR4", "MISMATCH"), ("800G 2xSR4 OSFP", "OSFP-800G-SR4", "match"),
                ("SFP-10G-SR", "SFP-10G-SR", "match"), ("980-9I510-00NS00", "MMA4Z00-NS", other), ("800G 2xSR4 OSFP", "MMA4Z00-NS", other), ("QSFP28-100G-SR4", "MMA1B00-C100D", other),
                ("FTLX8571D3BCL", "SFP-10G-SR", other), ("FTLX8571D3BCL", "MMA1B00-C100D", other)):
            self.assertEqual(same(planned, installed), verdict, (planned, installed))


class Rules(unittest.TestCase):
    def verdict(self, pack, **said):
        return ai_audit_packs.analyze(pack, "".join(
            f"===SECTION {name}===\n{said.get(name.replace('-', '_'), 'x')}\n===RC {name} 0===\n" for name, _command in ai_audit_packs.PACKS[pack]))

    def test_the_fixed_verdicts_on_a_switch_that_is_well(self):
        peers = "swp1  4  65201  5  5  0  0  0  {}  {}  0  N/A\nTotal number of neighbors 1\n".format
        self.assertEqual(self.verdict("bgp", bgp_summary=peers("01:00:00", "Active"))["verdict"], "CONFIRMED")
        never = self.verdict("bgp", bgp_summary=peers("never", "Idle"))
        self.assertEqual(never["verdict"], "WARNING")
        self.assertIn("a BGP peer that is not established since FRR was started: nobody is there yet, a wrong configuration, or lost in a restart of the switch", never["signals"])
        nowhere = self.verdict("mtu-path", links_mtu="3: swp1: <UP> mtu 9216", routes_v4="blackhole 10.0.0.0/8 proto static", lldp_peers="lldp.swp1.via=LLDP")
        self.assertEqual((nowhere["verdict"], [text for text in nowhere["limitations"] if "routes to nowhere" in text] != []), ("CLEAN_OR_REVIEW", True))
        kernel = "Jan  2 03:04:05 leaf-01 kernel: {}".format
        for line, verdict in (("mlxsw_minimal 2-0048: Reg cmd access failed (reg_id=900a(mtmp),type=query)", "CLEAN_OR_REVIEW"), ("EXT4-fs error (device sda4)", "WARNING")):
            self.assertEqual(self.verdict("hardware", sensors="PSU1 : OK", kernel_log=kernel(line))["verdict"], verdict, line)

    def test_what_the_knowledge_says(self):
        said = {key: ai_kb.kb_sections_for_keys([key])[0][0] for key in ai_kb.kb_keys()}
        # The limits are those of the BER page; 3e-7 is good there
        self.assertIn("WARNING from 1e-6 and CRITICAL from 1e-5", said["ber-fec"])
        self.assertNotIn("1e-8..1e-6 marginal", said["ber-fec"])
        self.assertIn("loopback or management address", said["mlag"])
        # An error on every release
        self.assertNotIn("link mtu", said["mtu-fabric"])
        self.assertEqual([text.splitlines()[0] for text in ai_kb.kb_select("Why is the uplink of leaf-03 down?") if "rail" in text], [])


if __name__ == "__main__":
    unittest.main()
