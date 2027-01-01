#!/usr/bin/env python3
"""The address of a server stood on the VLAN interface of another leaf as well.

One digit wrong in an address typed by hand. Whoever was behind that leaf reached the leaf and not the
server; a ping was answered now and then. The page of duplicates stayed empty: no neighbor table
shows two MAC addresses for it, as a switch has no entry for an address of its own.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import test_audit_dup_fdb_edge_ports as fixture  # noqa: E402
from check_alerts import NFAAlerts  # noqa: E402

SERVER, LEAF_A, LEAF_B, VIRTUAL = "02:00:00:00:00:16", "48:b0:2d:00:77:95", "48:b0:2d:00:77:96", "44:38:39:ff:01:02"


class HostTests(fixture.FabricFixture):
    def scan(self, minute, own=None, neighbors=None, fdb=None, vni=True):
        """One collection: the addresses of each switch {name: [(interface, MAC, address)]}, its neighbors [(IP, MAC, state)] and its MAC table [(MAC, port)].
        Returns the notes of the rows that name a switch."""
        self.switches = {}
        for name in ("leaf-a", "leaf-b", "leaf-c"):
            self.switch(name, *(fixture.fdb(address, port) for address, port in (fdb or {}).get(name, ())))
        self.lldp({name: {"swp7": fixture.link(f"server-{name}", "eth1"), "swp49": fixture.link("spine-1", "swp1")} for name in self.switches})
        self._write_inputs()
        when = time.time() - 1500 + 60 * minute
        for name in self.switches:
            path = self.dup_dir / f"{name}_dup.txt"
            rows = (own or {}).get(name, ())
            lines = [f"{interface} {mac} {address}/24" for interface, mac, address in rows] + [f"MAC {mac}" for mac in {mac for _interface, mac, _address in rows}]
            text = path.read_text().replace("=== DUP ARP ===", "\n".join(["=== DUP ADDR ===", *lines, "=== DUP ARP ==="]))
            if vni:
                text = text.replace("=== DUP VNI MAP ===", "=== DUP VNI MAP ===\n100020     L2   vxlan48   16   33   3   red   20   br_default")
            path.write_text(text)
            (self.dup_dir / f"{name}_neigh.txt").write_text("".join(f"{ip} dev vlan20 lladdr {mac} {state}\n" for ip, mac, state in (neighbors or {}).get(name, ())))
            for kind in ("dup", "fdb", "neigh"):
                os.utime(self.dup_dir / f"{name}_{kind}.txt", (when, when))
        analyzer = fixture.DuplicateAnalyzer(str(self.root / "monitor-results"))
        analyzer.parse_all()
        self.page = self.report(analyzer)
        self.summary = json.loads((self.root / "monitor-results/summary/duplicate-summary.json").read_text())
        rows = json.loads((self.root / "monitor-results/export/duplicate.json").read_text())["rows"]
        found = [row for row in rows if "address of" in str(row["note"])]
        self.assertEqual({(row["severity"], row["kind"]) for row in found} or {("CRITICAL", "confirmed")}, {("CRITICAL", "confirmed")})
        self.assertEqual(self.summary["confirmed_ip_active"], len(found))
        return [(row["address"], row["note"]) for row in found]

    OWN = {"leaf-a": [("vlan20", LEAF_A, "10.1.20.2"), ("vlan20-v0", VIRTUAL, "10.1.20.1")], "leaf-b": [("vlan20", LEAF_B, "10.1.20.3"), ("vlan20-v0", VIRTUAL, "10.1.20.1")]}
    TWICE = {**OWN, "leaf-a": [*OWN["leaf-a"], ("vlan20", LEAF_A, "10.1.20.16")]}
    NEIGHBORS = {"leaf-b": [("10.1.20.16", SERVER, "REACHABLE"), ("10.1.20.2", LEAF_A, "REACHABLE")], "leaf-a": [("10.1.20.3", LEAF_B, "STALE")]}
    FDB = {"leaf-b": [(SERVER, "swp7")]}
    SAID = [("10.1.20.16", f"Confirmed - address of leaf-a (vlan20), and of a host: {SERVER} at leaf-b swp7 (who is behind leaf-a reaches the switch and not the host)")]

    def test_the_switch_of_another_hall(self):
        """Two fabrics from one template, and no session between them: one VNI, one subnet, other machines."""
        path = self.root / "monitor-results/summary/evpn-summary.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        for fabrics, said in (({"leaf-a": "one", "leaf-b": "two"}, []), ({"leaf-a": "one", "leaf-b": "one"}, self.SAID)):
            path.write_text(json.dumps({"fabrics": fabrics}))
            self.scan(0, self.TWICE, self.NEIGHBORS, self.FDB)
            self.assertEqual(self.scan(10, self.TWICE, self.NEIGHBORS, self.FDB), said)

    def test_two_scans_in_a_row(self):
        self.assertEqual(self.scan(0, self.OWN, self.NEIGHBORS, self.FDB), [])
        self.assertEqual(self.scan(5, self.TWICE, self.NEIGHBORS, self.FDB), [])
        self.assertEqual(self.scan(6, self.TWICE, self.NEIGHBORS, self.FDB), [])          # two looks at one moment
        self.assertEqual(self.scan(15, self.TWICE, self.NEIGHBORS, self.FDB), self.SAID)
        self.assertEqual((self.summary["active_ips"], self.summary["active_ip_places"]), (["10.1.20.16 in VLAN 20"], {"10.1.20.16 in VLAN 20": {
            "switches": ["leaf-a", "leaf-b"], "ports": ["leaf-a vlan20", "leaf-b swp7"]}}))
        self.assertIn("address of leaf-a (vlan20), and of a host", self.page)
        self.assertEqual(self.scan(20, self.OWN, self.NEIGHBORS, self.FDB), [])
        self.assertEqual(self.summary["active_ips"], [])

    def test_what_is_no_fault(self):
        everywhere = {name: [("vlan20", mac, "10.1.20.1")] for name, mac in (("leaf-a", LEAF_A), ("leaf-b", LEAF_B))}
        for name, own, neighbors, fdb in (
                # No host has the address of a switch; the leaves see each other's
                ("a healthy VLAN", self.OWN, self.NEIGHBORS, self.FDB),
                # The gateway that every leaf has: who takes it is noted down by no switch, and a neighbor of it is a switch
                ("an anycast gateway", everywhere, {"leaf-c": [("10.1.20.1", LEAF_A, "REACHABLE")]}, {}),
                ("a host that left", self.TWICE, {"leaf-b": [("10.1.20.16", SERVER, "STALE")]}, self.FDB),
                ("a MAC that is at no port", self.TWICE, self.NEIGHBORS, {})):
            with self.subTest(name):
                self.assertEqual([self.scan(minute, own, neighbors, fdb) for minute in (0, 10, 20)], [[]] * 3)

    def test_two_racks_with_the_same_vlan_and_subnet_and_no_cable_between_them(self):
        """Without EVPN a VLAN ends at the switch: the other rack has its own 10.1.20.16."""
        self.assertEqual([self.scan(minute, self.TWICE, self.NEIGHBORS, self.FDB, vni=False) for minute in (0, 10, 20)], [[]] * 3)
        # With a trunk between them leaf-a has learned the server there
        joined = {**self.FDB, "leaf-a": [(SERVER, "swp49")]}
        self.assertEqual(self.scan(21, self.TWICE, self.NEIGHBORS, joined, vni=False), [])
        self.assertEqual([address for address, _note in self.scan(31 - 6, self.TWICE, self.NEIGHBORS, joined, vni=False)], ["10.1.20.16"])

    def test_an_older_collector_says_nothing(self):
        self.assertEqual([self.scan(minute, None, self.NEIGHBORS, self.FDB) for minute in (0, 10)], [[], []])

    def test_the_message_names_the_address(self):
        for minute in (0, 10):
            self.scan(minute, self.TWICE, self.NEIGHBORS, self.FDB)
        checker = NFAAlerts(self.root)
        self.assertEqual(checker.get_duplicate_stats()["active_ips"], ["10.1.20.16 in VLAN 20"])


class CollectorTests(unittest.TestCase):
    ANSWER = """1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue state UNKNOWN group default qlen 1000
    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00
    inet 10.0.0.3/32 scope global lo
18: vlan102@br_default: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 9216 qdisc noqueue master red state UP group default qlen 1000
    link/ether 48:b0:2d:00:77:95 brd ff:ff:ff:ff:ff:ff
    inet 10.15.50.251/24 scope global vlan102
       valid_lft forever preferred_lft forever
    inet 10.15.50.16/24 scope global secondary vlan102
    inet6 fe80::4ab0:2dff:fe00:7795/64 scope link
20: vlan102-v0@vlan102: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 9216 qdisc noqueue master red state UP group default qlen 1000
    link/ether 44:38:39:ff:01:02 brd ff:ff:ff:ff:ff:ff
    inet 10.15.50.254/24 metric 1024 scope global vlan102-v0
22: vlan103@br_default: <BROADCAST,MULTICAST> mtu 9216 qdisc noqueue master red state DOWN group default qlen 1000
    link/ether 48:b0:2d:00:77:95 brd ff:ff:ff:ff:ff:ff
    inet 10.15.60.1/24 scope global vlan103
24: vlan1440_l3@br_l3vni: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 9216 qdisc noqueue master red state UP group default qlen 1000
    link/ether 48:b0:2d:00:77:95 brd ff:ff:ff:ff:ff:ff
25: red: <NOARP,MASTER,UP,LOWER_UP> mtu 65575 qdisc noqueue state UP group default qlen 1000
    link/ether c6:19:40:83:fa:98 brd ff:ff:ff:ff:ff:ff
    inet 127.0.0.1/8 scope host red
"""

    def test_what_a_switch_is_asked(self):
        script = (HERE / "monitor.sh").read_text()
        part = script[script.index('        echo "=== DUP ADDR ==="'):script.index('        echo "=== DUP ARP ==="')]
        self.assertNotIn("'", part)
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "ip").write_text(f"#!/bin/sh\ncat <<'END'\n{self.ANSWER}END\n")
            Path(folder, "ip").chmod(0o755)
            answer = subprocess.run(["bash", "-c", '_nfa_run_bounded() { "$@"; }\n' + part], capture_output=True, text=True, env={**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"})
        self.assertEqual(answer.stderr, "")
        lines = answer.stdout.splitlines()
        self.assertEqual(lines[:4], ["=== DUP ADDR ===", "vlan102 48:b0:2d:00:77:95 10.15.50.251/24", "vlan102 48:b0:2d:00:77:95 10.15.50.16/24", "vlan102-v0 44:38:39:ff:01:02 10.15.50.254/24"])
        self.assertEqual(sorted(lines[4:]), ["MAC 44:38:39:ff:01:02", "MAC 48:b0:2d:00:77:95", "MAC c6:19:40:83:fa:98"])


if __name__ == "__main__":
    unittest.main()
