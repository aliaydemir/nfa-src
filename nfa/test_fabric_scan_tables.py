#!/usr/bin/env python3
"""What fabric-scan.sh records about neighbors: VRF, state and scan time."""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
FABRIC_SCAN = (SCRIPT_DIR / "fabric-scan.sh").read_text(encoding="utf-8")


def fabric_scan_parser():
    """The device parser fabric-scan.sh pipes into python3."""
    start = FABRIC_SCAN.index('"$hostname" "$ip" <<\'PYEOF\'\n')
    start = FABRIC_SCAN.index("\n", start) + 1
    return FABRIC_SCAN[start:FABRIC_SCAN.index("\nPYEOF", start)]


RAW = "\n".join((
    "===ARP===",
    "10.99.110.2 dev swp11 lladdr aa:bb:cc:00:00:01 REACHABLE",
    "10.1.1.1 dev vlan10 lladdr aa:bb:cc:00:00:02 PERMANENT proto zebra",
    "10.0.0.2 dev vlan4001_l3 lladdr aa:bb:cc:00:00:03 extern_learn NOARP proto zebra",
    "10.2.2.2 dev bond7 lladdr aa:bb:cc:00:00:04 STALE",
    "10.3.3.3 dev swp1 lladdr aa:bb:cc:00:00:05 REACHABLE",
    "===VRFMAP===",
    "Name              Table",
    "-----------------------",
    "mgmt              1001",
    "edge              1002",
    "red               1003",
    "===IFACEVRF===",
    "swp11 edge",
    "vlan10 red",
    "vlan4001_l3 red",
    "bond7 red",
    "swp1 br_default",
    "swp49 peerlink",
)) + "\n"


def scan(raw=RAW):
    with tempfile.TemporaryDirectory() as tmp:
        raw_file, output = Path(tmp) / "raw", Path(tmp) / "out.json"
        raw_file.write_text(raw, encoding="utf-8")
        subprocess.run(
            [sys.executable, "-c", fabric_scan_parser(), str(raw_file),
             str(output), "leaf1", "192.0.2.1"],
            check=True, capture_output=True, text=True, timeout=30)
        return json.loads(output.read_text())


class VrfListTests(unittest.TestCase):
    """`ip vrf list` of a switch without a VRF is a sentence, not a table."""

    def routes(self, vrfs):
        start = FABRIC_SCAN.index('        echo "===ROUTES==="\n')
        remote = FABRIC_SCAN[start:FABRIC_SCAN.index('        echo "===END==="\n', start)]
        script = ('ip() { case "$*" in "route show"|"route show vrf mgmt") echo "default via 192.0.2.1 dev eth0" ;; '
                  '*) return 2 ;; esac; }\n' + remote.replace("/usr/sbin/ip", "ip"))
        result = subprocess.run(["bash", "-c", script], env={"_vrf_output": vrfs, "PATH": "/usr/bin:/bin"},
                                capture_output=True, text=True, timeout=10, check=True)
        return result.stdout.splitlines()

    def test_no_vrf_is_no_error(self):
        table = "Name              Table\n-----------------------\n"
        self.assertEqual(self.routes(table + "No VRF has been configured\n"),
                         ["===ROUTES===", "VRF:default", "default via 192.0.2.1 dev eth0"])
        self.assertEqual(self.routes(table + "mgmt              1001\n"),
                         ["===ROUTES===", "VRF:default", "default via 192.0.2.1 dev eth0",
                          "VRF:mgmt", "default via 192.0.2.1 dev eth0"])


class VrfLoopbackTests(unittest.TestCase):
    """The address of a VRF device is on no interface of lo and in no route list."""

    def test_a_mac_address_with_several_far_ends_is_remote_too(self):
        """EVPN multihoming: the row has a group of next hops and no "dst", so every switch seemed to have the host."""
        rows = ("aa:bb:cc:00:00:11 dev vni10 vlan 10 extern_learn master br_default\n"
                "aa:bb:cc:00:00:11 dev vni10 nhid 536870913 self extern_learn\n"
                "aa:bb:cc:00:00:12 dev bond1 vlan 10 master br_default\n")
        found = {(row["mac"][-2:], row["interface"], row.get("remote", False)) for row in scan(RAW + "===MAC===\n" + rows)["mac"]}
        self.assertEqual(found, {("11", "vni10", True), ("12", "bond1", False)})
        # "ip nexthop show" has them. One that is gone from it leaves the row as it was
        groups = ("===NEXTHOPS===\nid 268435460 via 10.0.0.4 scope link proto zebra fdb\nid 268435459 via 10.0.0.3 scope link proto zebra fdb\n"
                  "id 536870913 group 268435459/268435460 proto zebra fdb\n")
        for listed, ends in ((groups, ["10.0.0.3", "10.0.0.4"]), ("", None)):
            found = [row.get("remote_vteps") for row in scan(RAW + listed + "===MAC===\n" + rows)["mac"]]
            self.assertEqual(found, [None, ends, None])

    def test_address_of_a_vrf_is_kept_with_its_vrf(self):
        start = FABRIC_SCAN.index('        echo "===LOOPBACKS==="\n')
        remote = FABRIC_SCAN[start:FABRIC_SCAN.index('        echo "===NEXTHOPS==="\n', start)]
        script = ("ip() { case \"$*\" in '-4 addr show lo') printf '%s\\n' '1: lo: <LOOPBACK,UP> mtu 65536' "
                  "'    inet 127.0.0.1/8 scope host lo' '    inet 10.0.0.1/32 scope global lo' ;; "
                  "'-4 -o addr show scope global') printf '%s\\n' '1: lo    inet 10.0.0.1/32 scope global lo' "
                  "'9: vlan10    inet 10.1.1.1/24 scope global vlan10' '12: red    inet 10.0.0.1/32 scope global red' "
                  "'10: vlan10-v0    inet 10.1.1.254/24 metric 1024 scope global vlan10-v0' "
                  "'11: swp31    inet 10.254.1.8/31 scope global swp31' "
                  "'13: edge    inet 10.7.7.7/32 scope global edge' ;; *) return 2 ;; esac; }\n"
                  + remote.replace("/usr/sbin/ip", "ip"))
        lines = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=10,
                               check=True).stdout
        data = scan((RAW + lines).replace("vlan10 red\n", "vlan10 red\nvlan10-v0 red\n"))
        # The Search page names the switch behind each of its own addresses
        self.assertEqual([(own["ip"], own["interface"], own["vrf"]) for own in data["addresses"]], [
            ("10.0.0.1", "lo", "default"), ("10.1.1.1", "vlan10", "red"), ("10.0.0.1", "red", "red"),
            ("10.1.1.254", "vlan10-v0", "red"), ("10.254.1.8", "swp31", "default"), ("10.7.7.7", "edge", "edge")])
        self.assertEqual(scan()["addresses"], [])
        self.assertEqual(data["loopbacks"], ["10.0.0.1"])
        self.assertEqual(data["vrf_loopbacks"], {"red": ["10.0.0.1"], "edge": ["10.7.7.7"]})
        self.assertEqual(scan()["vrf_loopbacks"], {})


class RouteGatewayTests(unittest.TestCase):
    def test_inet6_gateway_stays_scoped_to_its_interface(self):
        rows = scan("""===NEXTHOPS===
id 1 via inet6 fe80::1 dev swp51
id 2 via inet6 fe80::1 dev swp52
id 3 group 1/2 proto zebra
===ROUTES===
VRF:red
10.0.1.0/24 via inet6 fe80::1 dev swp51 proto bgp
10.0.2.0/24 nhid 3 proto bgp
10.0.3.0/24 proto bgp
  nexthop via inet6 fe80::1 dev swp51 weight 1
  nexthop via inet6 fe80::1 dev swp52 weight 1
""")["routes"]["red"]
        self.assertEqual(len(rows), 3)
        self.assertEqual((rows[0]["nexthop"], rows[0]["interface"]), ("fe80::1", "swp51"))
        for row in rows[1:]:
            self.assertEqual(row["ecmp_nexthops"], [
                {"ip": "fe80::1", "interface": dev} for dev in ("swp51", "swp52")
            ])


class NeighborVrfTests(unittest.TestCase):
    def test_every_interface_reports_its_master(self):
        # A routed switch port or a bond can sit in a VRF just like an SVI.
        self.assertIn("for i in /sys/class/net/*/master; do", FABRIC_SCAN)
        self.assertNotIn("/sys/class/net/vlan*/master", FABRIC_SCAN)

    def test_routed_port_and_bond_keep_their_vrf(self):
        by_ip = {entry["ip"]: entry for entry in scan()["arp"]}
        self.assertEqual(by_ip["10.99.110.2"]["vrf"], "edge")
        self.assertEqual(by_ip["10.2.2.2"]["vrf"], "red")
        self.assertEqual(by_ip["10.1.1.1"]["vrf"], "red")

    def test_bridge_and_bond_members_are_not_vrfs(self):
        by_ip = {entry["ip"]: entry for entry in scan()["arp"]}
        self.assertEqual(by_ip["10.3.3.3"]["vrf"], "default")


class NeighborStateTests(unittest.TestCase):
    def test_state_is_read_wherever_it_stands_on_the_line(self):
        by_ip = {entry["ip"]: entry["state"] for entry in scan()["arp"]}
        self.assertEqual(by_ip["10.99.110.2"], "REACHABLE")
        self.assertEqual(by_ip["10.1.1.1"], "PERMANENT")
        self.assertEqual(by_ip["10.0.0.2"], "NOARP")


class NextHopIdTests(unittest.TestCase):
    RAW = "\n".join((
        "===NEXTHOPS===",
        "id 95 via 10.99.110.2 dev swp11 scope link proto zebra",
        "id 96 via 169.254.0.1 dev swp1 scope link proto zebra onlink",
        "id 97 via 169.254.0.1 dev swp2 scope link proto zebra onlink",
        "id 500 group 96/97 proto zebra",
        "===ROUTES===",
        "VRF:edge",
        "default nhid 95 proto bgp metric 20",
        "10.1.0.0/24 nhid 500 proto bgp metric 20",
    )) + "\n"

    def routes(self):
        return {route["prefix"]: route for route in scan(self.RAW)["routes"]["edge"]}

    def test_a_single_next_hop_id_is_shown_as_that_next_hop(self):
        route = self.routes()["0.0.0.0/0"]
        self.assertEqual(route["nexthop"], "10.99.110.2")
        self.assertEqual(route["interface"], "swp11")
        self.assertNotIn("ecmp_nexthops", route)

    def test_inline_gateway_cannot_hide_a_matching_nhid_down_flag(self):
        for dev, blocked in (("swp52", True), ("swp51", False)):
            with self.subTest(dev=dev):
                raw = ("===NEXTHOPS===\nid 32 via 10.0.0.12 dev swp52 linkdown\n"
                       "===ROUTES===\nVRF:red\n"
                       f"10.1.2.10 nhid 32 via 10.0.0.12 dev {dev} proto bgp metric 20\n")
                route = scan(raw)["routes"]["red"][0]
                self.assertEqual(route["nexthop"], "unreachable" if blocked else "10.0.0.12")

    def test_a_next_hop_group_is_still_multipath(self):
        route = self.routes()["10.1.0.0/24"]
        self.assertEqual(route["nexthop"], "ECMP")
        self.assertEqual(len(route["ecmp_nexthops"]), 2)

    def test_multiline_ecmp_with_or_without_a_group_preserves_each_exit_once(self):
        for nhid in ("", " nhid 500"):
            for indent in ("        ", "\t"):
                with self.subTest(nhid=nhid, indent=indent):
                    raw = self.RAW.split("default nhid")[0] + "default" + nhid + " proto bgp metric 20\n"
                    for dev in ("swp1", "swp2"):
                        raw += indent + "nexthop via 169.254.0.1 dev " + dev + " weight 1\n"
                    raw += ("10.2.0.0/24 proto redirect\n"
                            "        nexthop via 169.254.0.1 dev swp3 weight 1\n"
                            "VRF:blue\n\tnexthop via 169.254.0.1 dev swp4 weight 1\n")
                    routes = scan(raw)["routes"]
                    self.assertEqual(routes["blue"], [])
                    self.assertEqual(len(routes["edge"]), 1)
                    route = routes["edge"][0]
                    self.assertEqual(route["nexthop"], "ECMP")
                    self.assertEqual(route["ecmp_nexthops"],
                                     [{"ip": "169.254.0.1", "interface": dev} for dev in ("swp1", "swp2")])


class ScanTimeTests(unittest.TestCase):
    def test_collection_times_carry_their_utc_offset(self):
        # A browser in another time zone reads an offset-less time as its own.
        collection = scan()["_collection"]
        for field in ("checked_at", "last_success"):
            with self.subTest(field=field):
                self.assertIsNotNone(datetime.fromisoformat(collection[field]).tzinfo)

    def test_no_writer_leaves_the_offset_out(self):
        self.assertNotIn("datetime.now().isoformat()", FABRIC_SCAN)


if __name__ == "__main__":
    unittest.main()
