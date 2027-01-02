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
        self.assertIn("BGP: not read from it in the last scan. Sessions of others with it: spine-1 swp7: established for 01w3d00h", said)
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
            "BGP SESSIONS THAT WERE NEVER ESTABLISHED (60; nobody has answered on these ports yet: a server or a peer that is not there, or a wrong configuration):",
            "leaf-1: 30 (swp1: idle, swp2: idle, swp3: idle, swp4: idle and 26 more)"])
        self.sessions(leaf_1=[self.session("spine-1(swp49)", "idle", "02:00:00", admin_down=True)], spine_1=[self.session("leaf-1(swp1)", "active", "02:00:00", last_reset="Peer closed the session")])
        self.assertEqual(self.lines("BGP ISSUES:\n")[:2], ["spine-1 → leaf-1(swp1): active, down for 02:00:00, shut down on purpose on leaf-1", "leaf-1 → spine-1(swp49): idle (administratively shut down)"])
        self.sessions(leaf_1=waiting, leaf_2=[*waiting, self.session("swp50", "active", "01:00:00"), self.session("swp51", "idle", "01:00:00", admin_down=True)])
        listed = self.ai()["build_device_list"](self.devices, self.health)
        self.assertIn("leaf-1 (192.0.2.1) role=leaf BGP_NEVER_ESTABLISHED:30_sessions\n", listed)
        self.assertIn("leaf-2 (192.0.2.2) role=leaf BGP_DOWN:1_sessions BGP_NEVER_ESTABLISHED:30_sessions\n", listed)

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
        silent = {"not_read": ["leaf-2"], "generation": {"current": True}, "assets_snapshot_valid": True, "sources": {
            "bgp": {"required": True, "available": True, "current": False, "all_but_unread": True}, "assets": {"required": True, "available": True, "current": True}}}
        say = self.ai()["format_collection_metadata"]
        self.assertIn("NOT READ: leaf-2 did not answer in the last scan: what they do is UNKNOWN, say so. Everything else was read in this scan", say(silent))
        self.assertNotIn("do not conclude", say(silent))
        silent["sources"]["bgp"]["all_but_unread"] = False
        self.assertIn("do not conclude that the fabric is healthy", say(silent))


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
        self.assertIn("PFC/ECN (last sample, 2 of 3 ports with any of it;", said)
        self.assertLess(said.index("leaf-1 swp2: loss, discards 7"), said.index("leaf-1 swp1: ecn, discards 0"))

    def test_where_a_server_is(self):
        self.inventory("leaf-1", "leaf-2", "leaf-3")
        mac, address = "0c:42:a1:00:00:68", "10.1.10.104"
        for name, rows in (("leaf-1", [{"mac": mac, "interface": "bond1", "vlan": "10", "bond_ports": ["swp1"]}]),
                           ("leaf-2", [{"mac": mac, "interface": "vxlan48", "vlan": "10", "remote": True}]), ("leaf-3", [])):
            self.write(f"fabric-tables/{name}.json", {"arp": [{"ip": address, "mac": mac, "interface": "vlan10", "vrf": "RED"}] if rows else [], "mac": rows,
                                                      "addresses": [{"ip": "10.1.10.1", "interface": "vlan10", "vrf": "RED"}]})
        self.write("lldp-results/lldp_neighbors.json", {"neighbors": {"leaf-1": {"swp1": {"device": "web2", "port": "eth1"}}}, "ports": {}}, self.root / "nfa")
        for question, line in (
                (f"Where is {address}?", f"  {address} in VRF RED: MAC {mac}, on leaf-1 bond1 (swp1), VLAN 10; behind a VTEP for leaf-2"),
                (f"On which port is {mac.upper().replace(':', '-')}?", f"  MAC {mac.upper().replace(':', '-')}: on leaf-1 bond1 (swp1), VLAN 10; behind a VTEP for leaf-2"),
                ("Who has 10.1.10.1?", "  10.1.10.1: an address of leaf-1 vlan10 in VRF RED, leaf-2 vlan10 in VRF RED, leaf-3 vlan10 in VRF RED"),
                ("Where is 10.1.10.99?", "  10.1.10.99: in no ARP or address table of the last scan (a host that is silent is in none)"),
                ("Where is web2 connected?", "  web2: by LLDP on leaf-1 swp1 (its port eth1)")):
            self.assertIn("WHERE THEY ARE (tables and LLDP of the last scan, every switch):\n" + line, self.context(question), question)
        self.assertNotIn("WHERE", self.context("Is leaf-1 fine at 10:15:20, and 192.0.2.1?"))
        # On a very large site the time ends before the tables do
        self.assertIn("not every switch was looked at", self.ai()["build_where_context"](f"Where is {address}?", self.devices, seconds=-1))

    def test_which_switches_have_a_vlan(self):
        self.inventory("leaf-1", "leaf-2", "leaf-3")
        for name, vlans in (("leaf-1", "10,20-30"), ("leaf-2", "24"), ("leaf-3", "240")):
            self.write(f"configs/{name}.txt", f"nv set bridge domain br_default vlan {vlans}\nnv set interface swp1 description 'vlan 24'\n"[:None if name != "leaf-3" else 45], self.www)
        said = self.context("Which switches carry VLAN 24?")
        self.assertIn("  VLAN 24: on 2 switches: leaf-1, leaf-2\n", said)
        self.assertIn("nv set bridge domain br_default vlan 10,20-30: leaf-1", said)
        self.assertIn("VLAN 99: in no collected configuration", self.context("Is there a VLAN 99?"))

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


class HowFarBack(Site):
    def test_the_time_that_is_asked_about_is_in_the_window(self):
        window = self.ai()["_timeline_window_for_question"]
        for wanted, questions in {
                "1h": ("What happened in the last hour?", "Son bir saatte ne oldu?", "son 15 dakikada ne oldu?"),
                "6h": ("Did anything break in the past few hours?", "Son 3 saatte ne değişti?", "2 saat önce ne oldu?"),
                "24h": ("What changed since yesterday?", "What happened last night?", "Were there any problems last night?", "What changed this morning?", "What changed?", "BUGÜN NE OLDU?",
                        "Dün gece ne oldu?", "Gece neler oldu?", "Bu sabah ne değişti?", "Was hat sich seit gestern geändert?", "Was ist in den letzten 24 Stunden passiert?"),
                "7d": ("What happened over the weekend?", "What changed in the last two days?", "What changed since Friday?", "Hafta sonu ne oldu?", "Son iki günde ne değişti?",
                       "Pazartesiden beri ne değişti?", "iki gündür neden yavaş?", "What happened in the last month?", "Was hat sich seit Montag geändert?"),
                None: ("Is BGP fine?", "Is the last device of the rack up?", "How many hours has leaf-01 been up?", "Show the MTU for 3 leaves", "Hangi modüller kötü?", "Is NTP fine?")}.items():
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


class Incidents(Site):
    def found(self):
        return ai_correlate.correlate(ai_correlate.collect_anomalies(str(self.results)), [
            {"a_dev": "leaf-1", "a_port": "swp49", "b_dev": "spine-1", "b_port": "swp1"}])

    def test_what_is_as_it_should_be_is_no_incident(self):
        self.sessions(leaf_1=[self.session("spine-1(swp49)", "idle", "01:00:00", admin_down=True), self.session("spine-1(swp49)", "idle", "01:00:00", "L2VPN EVPN", admin_down=True)],
                      spine_1=[self.session("leaf-1(swp1)", "active", "01:00:00")])
        now = time.time()
        self.write("pfc_ecn_history.json", {"version": 1, "history": {key: [{"sample_status": "analyzed", "signal": signal, "timestamp": now}] for key, signal in (
            ("leaf-1:swp49", "ecn"), ("spine-1:swp1", "combined"), ("spine-1:swp2", "pfc"))}})
        self.write("optical_history.json", {"current_optical_stats": {"leaf-1:swp9": {"health_status": "down"}}})
        self.assertEqual(self.found(), [])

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
        self.write("export/fabric-check.json", {"rows": [{"check": "maintenance-mode", "device_a": "Spine-1", "detail": "in maintenance mode"}]})
        self.assertEqual([incident["summary"] for incident in self.found()], ["leaf-1:swp50: bgp active"])

    def test_an_analysis_that_is_switched_off(self):
        self.write("optical_history.json", {"current_optical_stats": {"leaf-1:swp9": {"health_status": "critical"}}})
        self.assertEqual([incident["severity"] for incident in self.found()], ["CRITICAL"])
        self.write(".nfa-current.json", {"skipped": ["optical"]})
        self.assertEqual(self.found(), [])

    def test_a_module_that_the_plan_names_otherwise(self):
        line = re.search(r"models = all\((.+) for name in \(design_x, inst_x\)\)", PROGRAM).group(1)
        model = eval("lambda name: " + line, {"re": re})
        self.assertEqual([bool(model(name)) for name in ("MMA4Z00-NS", "MMS4X00-NM", "980-9I510-00NS00", "800G 2xSR4 OSFP")], [True, True, False, False])


class Rules(unittest.TestCase):
    def verdict(self, pack, **said):
        return ai_audit_packs.analyze(pack, "".join(
            f"===SECTION {name}===\n{said.get(name.replace('-', '_'), 'x')}\n===RC {name} 0===\n" for name, _command in ai_audit_packs.PACKS[pack]))

    def test_the_fixed_verdicts_on_a_switch_that_is_well(self):
        peers = "swp1  4  65201  5  5  0  0  0  {}  {}  0  N/A\nTotal number of neighbors 1\n".format
        self.assertEqual(self.verdict("bgp", bgp_summary=peers("01:00:00", "Active"))["verdict"], "CONFIRMED")
        never = self.verdict("bgp", bgp_summary=peers("never", "Idle"))
        self.assertEqual(never["verdict"], "WARNING")
        self.assertIn("a BGP peer that was never established: nobody is there yet, or a wrong configuration", never["signals"])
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
