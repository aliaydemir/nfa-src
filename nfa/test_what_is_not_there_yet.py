#!/usr/bin/env python3
"""A fabric that is built piece by piece, and what somebody has shut on purpose, are no outage.

The configuration is there before the cables: a session to a leaf that comes next month was "down for 32 days", a cable
that nobody has plugged yet a failed connection, and the start page red for weeks. A real fault was lost between them.
"""

import contextlib
import io
import json
import importlib.util
import os
import sys
import time
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "html")]

import bgp_analyzer  # noqa: E402
import device_locations  # noqa: E402
import problem_events  # noqa: E402
import process_bgp_data  # noqa: E402
import test_alert_delivery_rules as rules  # noqa: E402

SPEC = importlib.util.spec_from_file_location("lldp_validate", Path(__file__).resolve().parent / "lldp-validate.py")
validate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validate)

SUMMARY = """
IPv4 Unicast Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
{rows}
Total number of neighbors {count}
"""
DAY = 1440


class Sessions(rules.AlertSite):
    def setUp(self):
        super().setUp()
        self.results = self.root / "monitor-results"
        for folder in ("bgp-data", "evpn-data", "flap-data", "fabric-tables", "../lldp-results"):
            (self.results / folder).mkdir()
        self.clock = 1_750_000_000

    def scan(self, minutes=10, ports=None, addresses=None, resets=None, cables=None, inventory=(), **switches):
        """*switches*: {leaf_01: {neighbor: (up/down time, state or prefixes)}}. *ports*: {leaf-01: {swp1: (state, changes of its
        carrier)}}. *addresses*: {leaf-01: {interface: address}}. *resets*: {neighbor: why FRR has reset it}."""
        self.clock += 60 * minutes
        switches = {name.replace("_", "-"): peers for name, peers in switches.items()}
        for name, peers in switches.items():
            path = self.results / f"bgp-data/{name}_bgp.txt"
            details = {peer.partition("(")[2].rstrip(")") or peer: {"remoteAs": 65002, "bgpState": "Idle", "lastResetDueTo": reason, "lastResetTimerMsecs": 9000}
                       for peer, reason in (resets or {}).items()}
            path.write_text(SUMMARY.format(count=len(peers), rows="".join(f"{peer} 4 65002 9 9 0 0 0 {since} {state} 5 N/A\n" for peer, (since, state) in peers.items()))
                            + "===BGP_NEIGHBORS_START===\n" + json.dumps({"default": {"vrfName": "default", **details}}) + "\n===BGP_NEIGHBORS_END===\n")
            os.utime(path, (self.clock, self.clock))
            (self.results / f"flap-data/{name}_carrier_transitions.txt").write_text(
                "=== CARRIER TRANSITIONS ===\n" + "".join(f"{port}:{changes}\n" for port, (_state, changes) in ((ports or {}).get(name) or {}).items()))
            (self.results / f"fabric-tables/{name}.json").write_text(json.dumps({"addresses": [
                {"ip": address, "interface": interface, "vrf": "default"} for interface, address in ((addresses or {}).get(name) or {}).items()]}))
        (self.root / "lldp-results/lldp_neighbors.json").write_text(json.dumps({
            "ports": {name: {port: {"oper": state} for port, (state, _changes) in found.items()} for name, found in (ports or {}).items()}, "neighbors": cables or {}}))
        with contextlib.redirect_stdout(io.StringIO()), mock.patch("time.time", lambda: self.clock), \
                mock.patch.object(process_bgp_data, "read_asset_snapshot", return_value=({name: "OK" for name in (*switches, *inventory)}, 1.0, True)), \
                mock.patch.object(process_bgp_data, "asset_snapshot_is_valid", return_value=True), \
                mock.patch.object(process_bgp_data, "asset_snapshot_is_authoritative", return_value=True), \
                mock.patch.object(process_bgp_data, "is_current_collection", return_value=True), \
                mock.patch.object(process_bgp_data, "get_collection_problem", return_value=None):
            self.assertIsNotNone(process_bgp_data.process_bgp_data_files(str(self.results / "bgp-data")))
        self.page = (self.results / "bgp-analysis.html").read_text()
        self.summary = json.loads((self.results / "summary/bgp-summary.json").read_text())
        self.stats = json.loads((self.results / "bgp_history.json").read_text())["current_bgp_stats"]
        rows = json.loads((self.results / "export/bgp.json").read_text())["rows"]
        for name in ("warning", "critical", "waiting"):
            self.assertEqual(self.summary[f"{name}_neighbors"], sum(row["health"] == name.upper() for row in rows), name)
            self.assertEqual(self.summary[f"{name}_neighbors"], sum(stats.get(f"{name}_neighbors", 0) for stats in self.stats.values()), name)
        self.assertEqual(self.page.count(">NOT UP YET</span>"), self.summary["waiting_neighbors"])
        return {f"{row['device']} {row['neighbor']}": row["health"] for row in rows if row["health"] != "HEALTHY"}

    def told(self, device):
        """What the messages make of a switch: its state, and the neighbors that it has lost."""
        checker = self.alerts()
        checker._bgp_current_stats = None
        return checker.get_device_bgp_status(device), [f"{name} ({place})" for name, place, *_rest in checker._lost_neighbors(device).values()]

    def events(self):
        return [event["detail"] for event in json.loads((self.results / "events/bgp.json").read_text())["events"]] if (self.results / "events/bgp.json").exists() else []

    UP = ("01:00:00", 9)

    def test_a_leaf_that_comes_next_month(self):
        rows = {"leaf-01(swp1)": self.UP, "swp15": ("never", "Idle")}
        for _ in range(3):
            self.assertEqual(self.scan(spine_01=rows, ports={"spine-01": {"swp1": ("UP", 2), "swp15": ("DOWN", 1)}}), {"spine-01 swp15": "WAITING"})
        self.assertEqual((self.summary["problem_neighbors"], self.summary["established_neighbors"], self.summary["health_percent"]), (0, 1, 100.0))
        self.assertEqual((self.told("spine-01"), self.events()), (("established", []), []))
        self.assertIn("1 not up yet", self.page)
        self.assertNotIn("is in IDLE state", self.page)
        # It comes, and that is no end of an outage
        self.assertEqual(self.scan(spine_01={**rows, "swp15": self.UP}, ports={"spine-01": {"swp1": ("UP", 2), "swp15": ("UP", 2)}}), {})
        self.assertEqual(self.events(), [])
        # From then on it is one like the others, also where the switch has started again
        for gone in (("00:20:00", "Active"), ("never", "Idle")):
            self.assertEqual(self.scan(20, spine_01={**rows, "swp15": gone}, ports={"spine-01": {"swp1": ("UP", 2), "swp15": ("DOWN", 1)}}), {"spine-01 swp15": "CRITICAL"})
        self.assertEqual(self.told("spine-01"), ("critical", ["swp15 ()"]))

    def test_with_a_cable_it_is_a_fault(self):
        """The two ends do not agree: another AS, no BGP at the other end."""
        for state in (("UP", 2), ("UP", 1), ("DOWN", 3)):
            rows = {"leaf-01(swp1)": self.UP, "swp15": ("never", "Idle")}
            self.clock += 60 * 7 * DAY
            (self.results / "bgp_history.json").unlink(missing_ok=True)
            self.scan(spine_01=rows, ports={"spine-01": {"swp15": state}})
            self.assertEqual(self.scan(spine_01=rows, ports={"spine-01": {"swp15": state}}), {"spine-01 swp15": "CRITICAL"}, state)
        # Nothing known of the port: as before
        self.scan(spine_01=rows)
        self.assertEqual(self.scan(spine_01=rows), {"spine-01 swp15": "CRITICAL"})

    def test_links_with_addresses_and_loopbacks(self):
        """FRR of Cumulus 5.9 says why, that of 5.19 says nothing of a link whose port is down. Both read from the real ones."""
        ports, addresses = {"leaf-01": {"swp3": ("UP", 2), "swp4": ("DOWN", 1)}}, {"leaf-01": {"lo": "10.254.0.1", "swp3": "10.0.3.0", "swp4": "10.0.4.0"}}
        rows = {peer: ("never", "Active") for peer in ("10.0.3.1", "10.0.4.1", "10.254.0.9", "10.254.0.8", "10.254.0.2")}      # the last one beside the loopback here: no link
        for why in ("Waiting for NHT", "Socket Error"):
            (self.results / "bgp_history.json").unlink(missing_ok=True)
            for _ in range(2):
                found = self.scan(leaf_01=rows, ports=ports, addresses=addresses, resets={"10.254.0.9": why, "10.254.0.8": "Waiting for peer OPEN", "10.254.0.2": why})
            self.assertEqual(found, {"leaf-01 10.0.3.1": "CRITICAL", "leaf-01 10.0.4.1": "WAITING", "leaf-01 10.254.0.9": "WAITING", "leaf-01 10.254.0.8": "CRITICAL", "leaf-01 10.254.0.2": "WAITING"}, why)
        # Two links with a /31 each lie in one /30: the port of the other one was taken
        for first, second in ((0, 2), (2, 0)):
            (self.results / "bgp_history.json").unlink(missing_ok=True)
            addresses = {"leaf-01": {"swp3": f"10.0.3.{first}", "swp4": f"10.0.3.{second}"}}
            for _ in range(2):
                found = self.scan(leaf_01={f"10.0.3.{first + 1}": ("never", "Active"), f"10.0.3.{second + 1}": ("never", "Active")}, ports=ports, addresses=addresses)
            self.assertEqual(found, {f"leaf-01 10.0.3.{first + 1}": "CRITICAL", f"leaf-01 10.0.3.{second + 1}": "WAITING"}, first)
        (self.results / "bgp_history.json").unlink()
        for _ in range(2):
            found = self.scan(leaf_01={f"2001:db8:0:{net}::2": ("never", "Active") for net in (3, 4)}, ports=ports, addresses={"leaf-01": {f"swp{net}": f"2001:db8:0:{net}::1" for net in (3, 4)}})
        self.assertEqual(found, {"leaf-01 2001:db8:0:3::2": "CRITICAL", "leaf-01 2001:db8:0:4::2": "WAITING"})

    def test_a_session_that_is_shut_at_the_other_end(self):
        rows = {"spine_01": {"leaf-03(swp3)": ("02:00:00", "Active"), "leaf-04(swp4)": self.UP}, "leaf_03": {"spine-01(swp51)": ("02:00:00", "Idle (Admin)")}}
        self.assertEqual(self.scan(**rows, inventory=["leaf-04"]), {"spine-01 leaf-03(swp3)": "WARNING", "leaf-03 spine-01(swp51)": "WARNING"})
        self.assertIn('title="Shut down on leaf-03">WARNING<', self.page)
        self.assertIn("the session is shut down on leaf-03", self.page)
        checker = self.alerts()
        checker._load_bgp_current_stats()
        self.assertEqual((checker.get_device_bgp_status("spine-01"), checker._shut_there("spine-01", "leaf-03")), ("warning", " (shut down on leaf-03)"))
        # The leaf is not read in the next scan: what it had shut is still shut, and no outage that begins
        (self.results / "bgp-data/leaf-03_bgp.txt").unlink()
        self.assertEqual(self.scan(spine_01=rows["spine_01"], inventory=["leaf-03", "leaf-04"]), {"spine-01 leaf-03(swp3)": "WARNING"})
        # The leaf was drained, and has started again for its upgrade: it does not know who was behind the address. Both links have a /30
        ends = {"spine_01": {"leaf-03(10.1.0.10)": ("02:00:00", "Active"), "leaf-04(10.1.0.14)": self.UP}, "leaf_03": {"10.1.0.9": ("never", "Idle (Admin)"), "spine-02(10.1.0.17)": self.UP}}
        addresses = {"spine-01": {"swp3": "10.1.0.9", "swp4": "10.1.0.13"}, "leaf-03": {"lo": "10.1.0.11", "swp51": "10.1.0.10", "swp52": "10.1.0.18"}}
        near = {"leaf-03": {"swp51": {"device": "spine-01", "port": "swp3"}, "swp52": {"device": "spine-02", "port": "swp3"}}}
        for cables, grade in ((near, "WARNING"), ({}, "CRITICAL")):
            self.assertEqual(self.scan(**ends, addresses=addresses, cables=cables, inventory=["leaf-04", "spine-02"])["spine-01 leaf-03(10.1.0.10)"], grade)
        # Of two cables one is shut and the other one is lost
        both = {"spine_01": {"leaf-03(swp3)": ("02:00:00", "Active"), "leaf-03(swp4)": ("02:00:00", "Active"), "leaf-04(swp5)": self.UP},
                "leaf_03": {"spine-01(swp51)": ("02:00:00", "Idle (Admin)"), "spine-01(swp52)": ("02:00:00", "Active")}}
        cables = {"leaf-03": {"swp51": {"device": "spine-01", "port": "swp3"}, "swp52": {"device": "spine-01", "port": "swp4"}}}
        self.assertEqual(self.scan(**both, cables=cables, inventory=["leaf-04"]), {"spine-01 leaf-03(swp3)": "WARNING", "spine-01 leaf-03(swp4)": "CRITICAL",
                                                           "leaf-03 spine-01(swp51)": "WARNING", "leaf-03 spine-01(swp52)": "CRITICAL"})

    def test_a_bond_that_never_came_up_although_its_cables_have_a_link(self):
        """LACP does not agree with the other end, and that is there."""
        ports, addresses = {"leaf-01": {"bond1": ("DOWN", 1), "swp1": ("UP", 2), "bond2": ("DOWN", 1), "swp2": ("DOWN", 1)}}, {"leaf-01": {"bond1": "10.0.1.0", "bond2": "10.0.2.0"}}
        rows = {"10.0.1.1": ("never", "Active"), "10.0.2.1": ("never", "Active")}
        bmc = {"ports": {"swp1": {"operstate": "UP", "carrier": 1, "master": "bond1"}, "swp2": {"operstate": "DOWN", "carrier": 0, "master": "bond2"}}}
        write = Path.write_text

        def with_members(path, text, *args, **kwargs):
            return write(path, json.dumps({**json.loads(text), "bmc": bmc}) if path.parent.name == "fabric-tables" else text, *args, **kwargs)
        with mock.patch.object(Path, "write_text", with_members):
            for _ in range(2):
                found = self.scan(leaf_01=rows, ports=ports, addresses=addresses)
        self.assertEqual(found, {"leaf-01 10.0.1.1": "CRITICAL", "leaf-01 10.0.2.1": "WAITING"})

    def test_a_recovery_names_the_sessions_that_never_came_up(self):
        """After an update one that had died before, and whose switch has started again since, is one of them: "All BGP neighbors established"."""
        ports = {"spine-01": {"swp1": ("UP", 2), "swp2": ("UP", 2), "swp15": ("DOWN", 1)}}
        said = []
        for state in (("00:05:00", "Active"), self.UP):
            self.scan(spine_01={"leaf-01(swp1)": self.UP, "leaf-02(swp2)": state, "swp15": ("never", "Idle")}, ports=ports)
            checker = self.alerts()
            checker.send_notification = lambda title, message, *_args, **_more: said.append((title, message)) or True
            with contextlib.redirect_stdout(io.StringIO()):
                checker.check_network_alerts("spine-01")
            if state != self.UP:
                self.pass_time("spine-01", "bgp_neighbors", 40)
        self.assertEqual([message for title, message in said if title == "BGP Neighbors Recovered"], ["All BGP neighbors established. Not up yet: swp15"])
        self.assertEqual(checker._not_up_yet_text("leaf-77"), "")

    def test_who_has_no_session_left_is_cut_off(self):
        """The second spine is drained while the first one still is: every message of it was a warning."""
        shut, lost = ("02:00:00", "Idle (Admin)"), ("02:00:00", "Active")
        spines = {"spine_01": {"leaf-01(swp1)": shut}, "spine_02": {"leaf-01(swp1)": shut}}
        found = self.scan(leaf_01={"spine-01(swp51)": lost, "spine-02(swp52)": lost}, **spines)
        self.assertEqual({name: grade for name, grade in found.items() if name.startswith("leaf-01")}, {"leaf-01 spine-01(swp51)": "CRITICAL", "leaf-01 spine-02(swp52)": "CRITICAL"})
        checker = self.alerts()
        checker._load_bgp_current_stats()
        self.assertEqual((checker.get_device_bgp_status("leaf-01"), checker._shut_there("leaf-01", "spine-02")), ("critical", " (shut down on spine-02)"))
        # The other leaf of an MLAG pair over the peerlink, and a server that speaks BGP, are no way out
        for other in ("leaf-02(peerlink.4094)", "srv-07(swp7)"):
            found = self.scan(leaf_01={"spine-01(swp51)": lost, "spine-02(swp52)": lost, other: self.UP}, **spines, inventory=["leaf-02"])
            self.assertEqual((found["leaf-01 spine-01(swp51)"], found["leaf-01 spine-02(swp52)"]), ("CRITICAL", "CRITICAL"), other)
        # Spines that are drained and keep the sessions of the layer above them: the same outage
        above = {f"leaf-0{number}(swp{number})": shut for number in (1, 2, 3)} | {"super-01(swp31)": self.UP, "super-02(swp32)": self.UP}
        self.assertEqual(self.scan(leaf_01={"spine-01(swp51)": lost, "spine-02(swp52)": lost}, spine_01=above, spine_02=above)["leaf-01 spine-01(swp51)"], "CRITICAL")
        # Both go on with the other leaves: leaf-01 itself was taken out, on purpose
        others = {"leaf-01(swp1)": shut, "leaf-02(swp2)": self.UP}
        found = self.scan(leaf_01={"spine-01(swp51)": lost, "spine-02(swp52)": lost}, spine_01=others, spine_02=others)
        self.assertEqual((found["leaf-01 spine-01(swp51)"], found["leaf-01 spine-02(swp52)"]), ("WARNING", "WARNING"))
        spines["spine_02"] = {"leaf-01(swp1)": self.UP}
        found = self.scan(leaf_01={"spine-01(swp51)": lost, "spine-02(swp52)": self.UP}, **spines)
        self.assertEqual(found["leaf-01 spine-01(swp51)"], "WARNING")

    def test_the_sessions_of_evpn_are_another_way(self):
        """Both route reflectors are shut: the underlay is up, and nobody hears of a MAC address any more."""
        def health(reflector_2, minutes=None):
            """*minutes*: since rr-1 was read."""
            analyzer = bgp_analyzer.BGPAnalyzer.__new__(bgp_analyzer.BGPAnalyzer)
            analyzer.switches, analyzer.bgp_history, analyzer._last_lldp, analyzer._addresses, analyzer.data_dir = set(), {}, {}, {}, str(self.results)
            row = lambda name, family, state, **more: {"neighbor_name": name, "peer_hostname": name, "vrf": "default", "address_family": family, "state": state,
                                                       "health": "critical" if state == "idle" and not more else "healthy", **more}
            analyzer.current_bgp_stats = {
                "leaf-01": {"critical_neighbors": 2, "neighbors": [row("rr-1", "L2VPN EVPN", "idle"), row("rr-2", "L2VPN EVPN", reflector_2), row("spine-01", "IPv4 Unicast", "established")]},
                "rr-1": {"neighbors": [row("leaf-01", "L2VPN EVPN", "idle", admin_down=True)], "captured_ns": int((time.time() - 60 * (minutes or 0)) * 1e9)}, "spine-01": {"neighbors": []},
                "rr-2": {"neighbors": [row("leaf-01", "L2VPN EVPN", reflector_2, **({"admin_down": True} if reflector_2 == "idle" else {}))]}}
            if minutes:
                analyzer.current_bgp_stats["rr-1"] = {"data_status": "stale", "neighbors": [], "last_known_stats": analyzer.current_bgp_stats["rr-1"]}
            analyzer.settle_shut_sessions()
            return [row["health"] for row in analyzer.current_bgp_stats["leaf-01"]["neighbors"]]
        self.assertEqual(health("idle"), ["critical", "critical", "healthy"])
        self.assertEqual(health("established"), ["warning", "healthy", "healthy"])
        # Not read in one scan, or starting again for its upgrade: one red message for each of its neighbors
        self.assertEqual([health("established", minutes)[0] for minutes in (10, 50, 70)], ["warning", "warning", "critical"])

    def test_a_server_that_was_switched_off(self):
        """Critical on its first day, and for a switch as long as it is down."""
        gone = lambda since: {"server-7(swp7)": (since, "Active"), "spine-01(swp51)": (since, "Active"), "swp9": (since, "Active")}
        for since, server in (("05:00:00", "CRITICAL"), ("23:58:00", "CRITICAL"), ("1d00h02m", "WARNING"), ("32d04h10m", "WARNING"), ("05w2d03h", "WARNING")):
            self.assertEqual(self.scan(leaf_01=gone(since), inventory=("spine-01",)),
                             {"leaf-01 server-7(swp7)": server, "leaf-01 spine-01(swp51)": "CRITICAL", "leaf-01 swp9": "CRITICAL"}, since)
        # The leaf starts again, and FRR has forgotten who they were: the server is gone as it was, and a switch is a switch
        for _ in range(2):
            self.assertEqual(self.scan(leaf_01={port: ("never", "Active") for port in ("swp7", "swp51", "swp9")}, inventory=("spine-01",)),
                             {"leaf-01 swp7": "WARNING", "leaf-01 swp51": "CRITICAL", "leaf-01 swp9": "CRITICAL"})


class Cables(rules.AlertSite):
    """The plan of a hall that is being built: most of its cables are not there yet."""
    PLAN = {"swp1": ("spine-01", "swp1"), "swp2": ("spine-01", "swp2"), "swp3": ("srv-3", "eth1"), "swp4": ("srv-4", "eth1"), "swp5": ("leaf-02", "swp5")}

    def setUp(self):
        super().setUp()
        (self.root / "lldp-results").mkdir()
        (self.root / "monitor-results/export").mkdir(parents=True)
        self.now = int(time.time()) - 7200

    def scan(self, *shut, **ports):
        """*ports*: swp1="up", "deaf" (up, and hears nobody), "card" (hears a network card without a name), "lost" (had a link once), "never", "silent" (not read). *shut*: by somebody."""
        self.now += 600
        rows = {"up": lambda *peer: ("Pass", *peer, "UP"), "deaf": lambda *_peer: ("No-Info", "None", "None", "UP"), "silent": lambda *_peer: ("No-Info", "None", "None", "N/A"),
                "card": lambda *_peer: ("No-Info", "Unknown", "Unknown", "UP"),
                "lost": lambda *_peer: ("Fail", "None", "None", "DOWN"), "never": lambda *_peer: ("Fail", "None", "None", "DOWN")}
        states = {port: ports.get(port, "up") for port in self.PLAN}
        lines = [f"Created on {time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(self.now))}+00:00", "======= leaf-01 =======", "Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status"]
        for port, peer in self.PLAN.items():
            status, seen, seen_port, state = rows[states[port]](*peer)
            lines.append(f"{port} {status} {peer[0]} {peer[1]} {seen} {seen_port} {state}")
        report = self.root / "lldp-results/lldp_results.ini"
        report.write_text("\n".join(lines) + "\n")
        os.utime(report, (self.now, self.now))
        # What the switch itself says, by the program that reads it
        raw = ("===PORT_STATUS_START===\n" + "".join(f"{port} {'UP' if state in ('up', 'deaf', 'card') else 'DOWN'}\n" for port, state in states.items() if state != "silent") + "===PORT_STATUS_END===\n"
               "===PORT_IDLE_START===\n" + "".join(f"{port}/flags:{'0x1002' if port in shut else '0x1003'}\n{port}/carrier_up_count:{0 if state == 'never' else 1}\n"
                                                    for port, state in states.items() if state != "silent") + "===PORT_IDLE_END===\n")
        (self.root / "leaf-01_lldp_result.ini").write_text(raw)
        _neighbors, status, attrs = validate.parse_lldp_output(str(self.root / "leaf-01_lldp_result.ini"))
        (self.root / "lldp-results/lldp_neighbors.json").write_text(json.dumps({"ports": {"leaf-01": {port: {"oper": status[port], **attrs.get(port, {})} for port in status}}}))
        problem_events.run(self.root / "monitor-results", self.root / "lldp-results", {"leaf-01": "OK", "Leaf-02.dc1": "OK", "spine-01": "OK"})
        with mock.patch("time.time", return_value=self.now), contextlib.redirect_stdout(io.StringIO()):
            stats = self.alerts().get_lldp_stats_from_ini()
        return {key: stats[key] for key in ("successful", "failed", "warnings", "no_info", "never_connected", "without_lldp")}, stats.get("issue_ports")

    def timeline(self):
        return [event["detail"] for path in (self.root / "monitor-results/events").glob("*.json") for event in json.loads(path.read_text())["events"]]

    def test_a_cable_that_nobody_has_plugged_yet(self):
        counts = lambda **more: {"successful": 5 - sum(more.values()), "failed": 0, "warnings": 0, "no_info": 0, "never_connected": 0, "without_lldp": 0, **more}
        for _ in range(3):
            self.assertEqual(self.scan(swp1="never", swp3="never"), (counts(never_connected=2), None))
        # Plugged, and lost: from then on a fault, also after the switch has started again
        self.assertEqual(self.scan(swp3="never"), (counts(never_connected=1), None))
        for state in ("lost", "never", "never"):
            self.assertEqual(self.scan(swp1=state, swp3="never"), (counts(failed=1, never_connected=1), "leaf-01/swp1"))
        self.assertEqual(self.timeline(), ["swp1 is down, the design has spine-01 swp1 there"])

    def test_a_cable_that_was_lost_before_nfa_looked(self):
        """Its switch knows of the link: it is no cable that waits."""
        self.assertEqual(self.scan(swp2="lost")[0]["failed"], 1)

    def test_a_server_that_does_not_speak_lldp(self):
        self.assertEqual(self.scan(swp3="deaf", swp4="deaf")[0], {"successful": 3, "failed": 0, "warnings": 0, "no_info": 0, "never_connected": 0, "without_lldp": 2})
        # The firmware of some cards speaks for a server that does not, and gives no name
        self.assertEqual(self.scan(swp3="card", swp4="deaf")[0], {"successful": 3, "failed": 0, "warnings": 0, "no_info": 0, "never_connected": 0, "without_lldp": 2})
        # Of a switch of the inventory it is a question, and so is one that was not read
        self.assertEqual(self.scan(swp5="deaf", swp3="deaf")[0]["no_info"], 0)       # one scan is no news
        self.assertEqual((self.scan(swp5="deaf", swp3="deaf")), ({"successful": 3, "failed": 0, "warnings": 0, "no_info": 1, "never_connected": 0, "without_lldp": 1}, "leaf-01/swp5"))

    def test_a_server_that_hangs(self):
        """Its link stays and nobody speaks LLDP any more: that was only counted, "Without LLDP"."""
        self.scan(swp4="deaf")
        for _ in range(3):
            stats, where = self.scan(swp3="deaf", swp4="deaf")
        self.assertEqual((stats["no_info"], stats["without_lldp"], where), (1, 1, "leaf-01/swp3"))
        self.assertEqual(self.scan(swp4="deaf")[0]["no_info"], 0)
        # An image that installs servers can speak it, and the system that it leaves there does not: that ends after a week
        self.now -= 8 * 86400
        self.scan()
        for days, no_info in ((0, 1), (6, 1), (1, 0)):
            self.now += days * 86400
            self.scan(swp3="deaf")
            stats, _where = self.scan(swp3="deaf")
            self.assertEqual((stats["no_info"], stats["without_lldp"]), (no_info, 1 - no_info), days)

    def test_a_new_cable_with_light_and_no_link(self):
        """FEC or speed do not agree: no page told of it, for the port has never had a link."""
        for health, failed in (("unused", 0), ("down", 1)):
            (self.root / "monitor-results/export/optical.json").write_text(json.dumps({"rows": [{"device": "leaf-01", "interface": "swp2", "health": health}]}))
            stats, _where = self.scan(swp2="never")
            self.assertEqual((stats["failed"], stats["never_connected"]), (failed, 1 - failed), health)

    def test_a_new_copper_cable_without_a_link(self):
        """Plugged at both ends of the plan, and no light tells of it: it was a cable that nobody had plugged."""
        folder = self.root / "monitor-results/optical-data"
        folder.mkdir()
        cable = "--- Interface: {}\nInterface state: down\n\tIdentifier : 0x11 (QSFP28)\n\tTransmitter technology : 0xa0 (Copper cable unequalized)\n"
        for far, failed in ((cable.format("swp2"), 1), ("--- Interface: swp2\nInterface state: down\nNo transceiver data\n", 0), (None, 0)):
            (folder / "leaf-01_optical.txt").write_text(cable.format("swp2"))
            (folder / "spine-01_optical.txt").write_text(far) if far else (folder / "spine-01_optical.txt").unlink()
            stats, _where = self.scan(swp2="never")
            self.assertEqual((stats["failed"], stats["never_connected"]), (failed, 1 - failed), far)

    def test_a_port_that_somebody_has_shut(self):
        """A new cable does not help there, and the page said "Local Port is DOWN"."""
        self.scan()
        self.assertEqual(self.scan("swp4", swp4="lost")[1], "leaf-01/swp4 (administratively down)")
        self.assertEqual(device_locations.shut_ports(self.root / "lldp-results/lldp_neighbors.json"), {"leaf-01": {"swp4": "administratively down"}})
        self.assertEqual([device_locations.shut_text(why) for why in ("administratively down", "BPDU guard")], ["administratively down on the switch", "shut by the switch: BPDU guard"])
        self.scan("swp4", swp4="lost")
        self.assertEqual(self.timeline(), ["swp4 is down, the design has srv-4 eth1 there: administratively down on the switch"])

    def test_the_report_of_another_time_says_nothing(self):
        self.scan(swp1="never")
        found = self.root / "monitor-results/plan-links.json"
        found.write_text(json.dumps({**json.loads(found.read_text()), "created": self.now - 600}))
        with mock.patch("time.time", return_value=self.now), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.alerts().get_lldp_stats_from_ini()["failed"], 1)


class ShutAtTheOtherEnd(rules.AlertSite):
    def test_one_of_two_sessions_was_shut(self):
        """Two cables to one spine, or a session for each tenant: the lost one was "shut down on purpose" too."""
        down = lambda name, **more: {"neighbor_name": name, "state": "active", "uptime": "00:40:00", **more}
        stats = lambda **rows: {name.replace("_", "-"): {"neighbors": found} for name, found in rows.items()}
        shut = bgp_analyzer.shut_at_the_other_end
        two = stats(leaf_1=[down("spine-1(swp51)", admin_down=True), down("spine-1(swp52)")], spine_1=[down("leaf-1(swp1)"), down("leaf-1(swp2)")])
        cables = {"Leaf-1": {"swp51": {"device": "spine-1", "port": "swp1"}, "swp52": {"device": "spine-1", "port": "swp2"}}}
        self.assertEqual(shut(two), {})
        self.assertEqual(shut(two, cables), {("spine-1", "default", "leaf-1(swp1)"): "leaf-1"})
        two["spine-1"]["neighbors"][0]["last_reset"] = "BGP Notification received (Cease/Administrative Shutdown)"
        self.assertEqual(shut(two), {("spine-1", "default", "leaf-1(swp1)"): "leaf-1"})
        # The spine has forgotten the session that leaf-1 has shut long ago. What it has lost now is the other one
        old = stats(leaf_1=[down("spine-1(swp51)", admin_down=True), down("spine-1(swp52)")], spine_1=[down("leaf-1(swp2)")])
        self.assertEqual((shut(old), shut(old, cables)), ({}, {}))
        # FRR has forgotten who was behind the port
        two["leaf-1"]["neighbors"][0]["neighbor_name"] = "swp51"
        self.assertEqual((shut(two), shut(two, cables)), ({}, {("spine-1", "default", "leaf-1(swp1)"): "leaf-1"}))
        # Nor does it know at the other end, when the session has never come up since it started
        new = stats(leaf_1=[down("swp51", uptime="never")], spine_1=[down("swp1", admin_down=True)])
        cables_of_both = {**cables, "spine-1": {"swp1": {"device": "leaf-1", "port": "swp51"}}}
        self.assertEqual((shut(new), shut(new, cables_of_both)), ({}, {("leaf-1", "default", "swp51"): "spine-1"}))
        # One is shut at both ends, and the other one was lost
        two["leaf-1"]["neighbors"][0]["neighbor_name"] = "spine-1(swp51)"
        two["spine-1"]["neighbors"][0]["admin_down"] = True
        self.assertEqual((shut(two), shut(two, cables)), ({}, {}))
        tenants = stats(border_1=[down("core-1(10.1.1.1)", vrf="RED", admin_down=True), down("core-1(10.1.2.1)", vrf="BLUE")],
                        core_1=[down("border-1(10.1.1.2)", vrf="RED"), down("border-1(10.1.2.2)", vrf="BLUE")])
        self.assertEqual(shut(tenants), {("core-1", "RED", "border-1(10.1.1.2)"): "border-1"})


if __name__ == "__main__":
    import unittest
    unittest.main()
