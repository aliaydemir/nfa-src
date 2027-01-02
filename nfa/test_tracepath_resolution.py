#!/usr/bin/env python3
"""Tracepath end to end on a small synthetic fabric.

Three leaves under two spines, two super spines above them, and an MLAG border
pair that hangs off the super spines. Servers are routed (no bond), the
firewall sits on a border bond, and the borders face each other over a
peerlink bond.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from test_fabric_scan_tables import RAW, scan

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "html/search-api.sh").read_text(encoding="utf-8")


def heredoc(function):
    start = API.index("\n%s() {\n" % function)
    body = API[start:API.index("\nPYTHON\n}\n", start)]
    return body.split("'PYTHON'\n", 1)[1]


LINKS = [
    ("leaf-01", "swp51", "spine-01", "swp1"), ("leaf-01", "swp52", "spine-02", "swp1"),
    ("leaf-02", "swp51", "spine-01", "swp2"), ("leaf-02", "swp52", "spine-02", "swp2"),
    ("leaf-03", "swp51", "spine-01", "swp3"), ("leaf-03", "swp52", "spine-02", "swp3"),
    ("spine-01", "swp31", "sspine-01", "swp1"), ("spine-01", "swp32", "sspine-02", "swp1"),
    ("spine-02", "swp31", "sspine-01", "swp2"), ("spine-02", "swp32", "sspine-02", "swp2"),
    ("border-01", "swp5", "sspine-01", "swp3"), ("border-01", "swp6", "sspine-02", "swp3"),
    ("border-02", "swp5", "sspine-01", "swp4"), ("border-02", "swp6", "sspine-02", "swp4"),
    ("border-01", "swp31", "border-02", "swp31"), ("border-01", "swp32", "border-02", "swp32"),
    ("border-01", "swp10", "fw-01", "eth1"), ("border-02", "swp10", "fw-01", "eth2"),
    ("leaf-01", "swp1", "srv-01", "eth0"), ("leaf-02", "swp1", "srv-02", "eth0"),
    ("leaf-03", "swp1", "srv-03", "eth0"),
]
LEAVES = ("leaf-01", "leaf-02", "leaf-03")
SWITCHES = LEAVES + ("spine-01", "spine-02",
                     "sspine-01", "sspine-02", "border-01", "border-02")
LOOPBACKS = {"leaf-01": "10.0.0.1", "leaf-02": "10.0.0.2", "leaf-03": "10.0.0.3",
             "spine-01": "10.0.0.11",
             "spine-02": "10.0.0.12", "sspine-01": "10.0.0.21", "sspine-02": "10.0.0.22",
             "border-01": "10.0.0.31", "border-02": "10.0.0.32"}


def lldp_text(links=LINKS):
    rows = {}
    for a, a_port, b, b_port in links:
        rows.setdefault(a, []).append((a_port, b, b_port))
        rows.setdefault(b, []).append((b_port, a, a_port))
    out = ["Created on %s" % datetime.now().strftime("%Y-%m-%d %H-%M-%S"), ""]
    for device in SWITCHES:
        out.append("=" * 20 + " %s " % device + "=" * 20)
        out.append("Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status")
        for port, neighbor, neighbor_port in rows.get(device, ()):
            out.append("%s Pass %s %s %s %s UP" % (port, neighbor, neighbor_port,
                                                    neighbor, neighbor_port))
        out.append("")
    return "\n".join(out)


def ecmp(*addresses, interface="vlan4001_l3"):
    return {"nexthop": "ECMP", "interface": "", "protocol": "bgp", "metric": "20",
            "ecmp_nexthops": [{"ip": ip, "interface": interface} for ip in addresses]}


def underlay_ports(name, owner):
    # A transit FIB is checked against the ports of that switch. Only the
    # leaves in LINKS use swp51/swp52; the borders use swp5/swp6.
    if name in LEAVES:
        return ["swp51", "swp52"]
    if name.startswith("border-"):
        return ["swp5", "swp6"]
    if name.startswith("spine-"):
        return ["swp" + owner[-1]] if owner in LEAVES else ["swp31", "swp32"]
    if owner.startswith("border-"):
        return ["swp" + str(2 + int(owner[-1]))]
    return ["swp1", "swp2"]


def tables():
    data = {}
    for name in SWITCHES:
        underlay = [dict(ecmp(), prefix=ip + "/32",
                         ecmp_nexthops=[{"ip": "169.254.0.1", "interface": port}
                                        for port in underlay_ports(name, owner)])
                    for owner, ip in LOOPBACKS.items() if owner != name]
        data[name] = {
            "arp": [], "mac": [], "vtep": [], "bonds": {},
            "loopbacks": [LOOPBACKS[name]],
            "routes": {
                "default": underlay,
                # Every switch has the kernel default route of the mgmt VRF.
                "mgmt": [{"prefix": "0.0.0.0/0", "nexthop": "192.168.200.254",
                          "interface": "eth0", "protocol": "kernel", "metric": ""}],
            },
            "_collection": {"status": "current"},
        }
    for index, leaf in enumerate(LEAVES, start=1):
        others = [(number, name) for number, name in enumerate(LEAVES, start=1)
                  if name != leaf]
        data[leaf]["routes"]["red"] = [
            {"prefix": "10.1.%d.0/24" % index, "nexthop": "",
             "interface": "vlan%d" % (10 * index), "protocol": "kernel", "metric": ""},
            dict(ecmp("10.0.0.31", "10.0.0.32"), prefix="0.0.0.0/0"),
        ] + [dict(ecmp(LOOPBACKS[name]), prefix="10.1.%d.0/24" % number)
             for number, name in others]
        data[leaf]["arp"] = [
            {"ip": "10.1.%d.10" % index, "mac": "00:00:00:00:0%d:10" % index,
             "interface": "vlan%d" % (10 * index), "vrf": "red", "state": "REACHABLE"},
            {"ip": "10.0.0.31", "mac": "44:38:39:00:00:31",
             "interface": "vlan4001_l3", "vrf": "red", "state": ""},
        ] + [
            # EVPN: every other VTEP shows up as a neighbor on the L3 VNI.
            {"ip": LOOPBACKS[name], "mac": "44:38:39:00:00:0%d" % number,
             "interface": "vlan4001_l3", "vrf": "red", "state": ""}
            for number, name in others
        ]
    for border in ("border-01", "border-02"):
        data[border]["bonds"] = {"peerlink": ["swp31", "swp32"], "bond_fw": ["swp10"]}
        data[border]["routes"]["red"] = [
            dict(ecmp("10.9.9.4", interface="vlan2000"), prefix="0.0.0.0/0"),
            dict(ecmp("10.0.0.1"), prefix="10.1.1.0/24"),
            dict(ecmp("10.0.0.2"), prefix="10.1.2.0/24"),
        ]
        data[border]["arp"] = [
            {"ip": "10.0.0.1", "mac": "44:38:39:00:00:01",
             "interface": "vlan4001_l3", "vrf": "red", "state": ""},
        ]
    return data


class Fabric:
    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.tables_dir = root / "nfa/monitor-results/fabric-tables"
        self.tables_dir.mkdir(parents=True)
        (root / "web").mkdir()
        (root / "web/lldp_results.ini").write_text(lldp_text(), encoding="utf-8")
        devices = tables()
        for name, payload in devices.items():
            (self.tables_dir / (name + ".json")).write_text(json.dumps(payload))
        (self.tables_dir / "summary.json").write_text(json.dumps({
            "timestamp": datetime.now().astimezone().isoformat(), "complete": True,
            "status_counts": {"current": len(devices), "stale": 0, "unavailable": 0},
        }))
        self.env = dict(os.environ, NFA_DIR=str(root / "nfa"), WEB_ROOT=str(root / "web"))
        return self

    def __exit__(self, *exc):
        self._tmp.cleanup()

    def run(self, function, *args):
        result = subprocess.run([sys.executable, "-", *args], input=heredoc(function),
                                capture_output=True, text=True, env=self.env, check=False)
        assert result.returncode == 0, result.stderr
        assert "tables not followed" not in result.stderr, result.stderr
        return json.loads(result.stdout)

    def trace(self, source, destination, vrf="", dst_vrf=""):
        return self.run("trace_path_ip", source, destination, vrf, dst_vrf)

    def read(self, name):
        return json.loads((self.tables_dir / (name + ".json")).read_text())

    def write(self, name, data):
        (self.tables_dir / (name + ".json")).write_text(json.dumps(data))

    def set_exits(self, name, owner, *ports):
        """Keep loopback route exits in sync with a test's alternate cabling."""
        node = self.read(name)
        route = next(r for r in node["routes"]["default"] if r["prefix"] == LOOPBACKS[owner] + "/32")
        route["ecmp_nexthops"] = [{"ip": "169.254.0.1", "interface": port} for port in ports]
        self.write(name, node)

    def change(self, name, **routes):
        """Give a switch one route per VRF, in the place of the same prefix. None as a route takes it away."""
        node = self.read(name)
        for vrf, route in routes.items():
            prefix, route = route if isinstance(route, tuple) else (route["prefix"], route)
            table = [r for r in node["routes"].get(vrf, []) if r["prefix"] != prefix]
            node["routes"][vrf] = table + ([route] if route else [])
        self.write(name, node)

    def host(self, name, ip, interface, vrf):
        node = self.read(name)
        node["arp"].append({"ip": ip, "mac": "00:00:00:00:02:%02d" % len(node["arp"]),
                            "interface": interface, "vrf": vrf, "state": "REACHABLE"})
        self.write(name, node)

    def move_leaf_02_to_blue(self, *neighbors):
        """10.1.2.0/24 is a network of VRF blue; these switches have the L3 VNI of blue."""
        self.route_via_borders()
        leaf = self.read("leaf-02")
        leaf["arp"][0]["vrf"] = "blue"
        leaf["routes"]["blue"] = [leaf["routes"]["red"].pop(0)]
        self.write("leaf-02", leaf)
        for name in neighbors:
            node = self.read(name)
            node["arp"] += [{"ip": ip, "mac": "44:38:39:00:00:99", "interface": "vlan4002_l3",
                             "vrf": "blue", "state": ""} for ip in ("10.0.0.1", "10.0.0.2", "10.0.0.3")]
            self.write(name, node)

    def route_via_borders(self):
        # Once the subnet moves to a different VRF, the sending leaf uses
        # its default via the two borders, not its old route via leaf-02.
        node = self.read("leaf-01")
        node["routes"]["red"] = [r for r in node["routes"]["red"] if r["prefix"] != "10.1.2.0/24"]
        self.write("leaf-01", node)


def hop_devices(result):
    return [hop.get("devices") or hop["device"] for hop in result["path"]]


def warning_codes(result):
    return [warning["code"] for warning in result.get("warnings", [])]


SWAP_HOOK = """
import builtins, os
original = builtins.open
swaps = 0
def opening(filename, *args, **kw):
    global swaps
    if str(filename).endswith('/fabric-tables/' + os.environ['SWAP_AT']) and swaps < int(os.environ['SWAPS']):
        directory = os.path.dirname(filename)
        os.rename(directory, directory + '.old')
        os.rename(directory + '.next', directory)
        os.rename(directory + '.old', directory + '.next')
        swaps += 1
    return original(filename, *args, **kw)
builtins.open = opening
"""


class TracepathResolutionTests(unittest.TestCase):
    def test_longer_routed_branch_survives_failed_shared_spine(self):
        links = [link for link in LINKS if not (link[0] == "leaf-03" or
                 link[:2] == ("leaf-02", "swp52"))]
        # Reuse the third leaf as another transit switch in the remote pod.
        links.extend([("leaf-02", "swp53", "leaf-03", "swp2"),
                      ("leaf-03", "swp31", "sspine-01", "swp8")])
        with Fabric() as f:
            (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(lldp_text(links))
            f.set_exits("leaf-03", "leaf-02", "swp2")
            f.set_exits("sspine-01", "leaf-02", "swp8")
            f.set_exits("spine-02", "leaf-02", "swp31")
            args = ("10.1.1.10", "10.1.2.10", "red")
            self.assertEqual(hop_devices(f.trace(*args))[2], "spine-01")
            for name in ("spine-01", "spine-02"):
                node = f.read(name)
                node["routes"]["default"] = [dict(prefix="10.0.0.2/32", type="blackhole")]
                f.write(name, node)
                result = f.trace(*args)
                if name == "spine-01":
                    self.assertEqual(hop_devices(result)[2:5], ["spine-02", "sspine-01", "leaf-03"])
                else:
                    self.assertNotIn("path", result)

    def test_mixed_ecmp_reports_invalid_member_and_keeps_good_overlay(self):
        target = "10.1.2.10"
        with Fabric() as f:
            src = f.read("leaf-01")
            for ip, port, warning in [("10.0.0.3", "vlan4001_l3", "vtep_mismatch"),
                                      ("10.77.0.2", "swp88", "source_port_unresolved"),
                                      ("10.77.0.2", "swp1", "topology_path_incomplete")]:
                with self.subTest(port=port):
                    route = dict(ecmp("10.0.0.2", ip), prefix=target + "/32")
                    route["ecmp_nexthops"][1]["interface"] = port
                    src["routes"]["red"].append(route)
                    f.write("leaf-01", src)
                    src["routes"]["red"].pop()
                    result = f.trace("10.1.1.10", target, "red")
                    self.assertIn(warning, warning_codes(result))
                    self.assertFalse(result["data_quality"]["complete"])
                    self.assertEqual(hop_devices(result)[2], ["spine-01", "spine-02"])

    def test_hostname_trace_does_not_guess_on_shared_subnets_or_stale_tables(self):
        with Fabric() as f:
            dst, gw = "10.1.2.10", "192.0.2.2"
            args = ("trace_path", dst, "red", "leaf-01")
            src = f.read("leaf-01")
            src["routes"]["red"].append(dict(prefix=dst + "/32", nexthop=gw, interface="swp41"))
            f.write("leaf-01", src)
            for host in ("border-01", "leaf-02"):
                node = f.read(host)
                node["routes"]["red"].append(dict(prefix="192.0.2.0/24", protocol="kernel"))
                f.write(host, node)
            self.assertEqual(hop_devices(f.run(*args)), ["leaf-01"])
            leaf = f.read("leaf-02")
            for route in [dict(prefix=gw + "/32", protocol="kernel"),
                          scan("===ROUTES===\nVRF:red\n192.0.2.0/24 dev swp42 proto kernel "
                               "scope link src 192.0.2.2\n")["routes"]["red"][0]]:
                leaf["routes"]["red"][-1] = route
                f.write("leaf-02", leaf)
                result = f.run(*args)
                self.assertEqual(hop_devices(result), ["leaf-01", "leaf-02"])
                self.assertTrue(result["path"][-1]["is_destination"])
            summary = f.read("summary")
            summary["devices"] = [dict(hostname=h, status="stale" if h == "leaf-02" else "current")
                                  for h in SWITCHES]
            f.write("summary", summary)
            result = f.run(*args)
            self.assertIn("partial_snapshot", warning_codes(result))
            self.assertEqual([warning["devices"] for warning in result["warnings"] if warning["code"] == "partial_snapshot"], [["leaf-02"]])
            self.assertFalse(result["data_quality"]["complete"])
            self.assertEqual(result["path"][-1]["snapshot_status"], "stale")
            self.assertFalse(result["path"][-1].get("is_destination"))

    def test_future_timestamps_are_not_fresh_observations(self):
        with Fabric() as f:
            stamp = datetime.now() + timedelta(days=1)
            f.write("summary", dict(f.read("summary"), timestamp=stamp.isoformat()))
            text = "Created on " + stamp.strftime("%Y-%m-%d %H-%M-%S") + "\n" + lldp_text().split("\n", 1)[1]
            (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(text)
            result = f.trace("10.1.1.10", "10.1.2.10", "red")
            self.assertIn("future_snapshot", warning_codes(result))
            self.assertIn("future_lldp_snapshot", warning_codes(result))
            self.assertFalse(result["data_quality"]["complete"])

    def test_remote_fdb_pair_and_alternate_mac_formats_in_cached_search(self):
        with Fabric() as f:
            mac = "02:00:aa:00:12:34"
            data = f.read("leaf-02")
            data["arp"][0]["mac"] = mac
            data["mac"] = scan(f"===MAC===\n{mac} dev vni20 vlan 20 extern_learn master br_default\n"
                               f"{mac} dev vni20 dst 10.0.0.2 self extern_learn\n"
                               f"{mac} dev swp22 vlan 20 master br_default\n")["mac"]
            f.write("leaf-02", data)
            for query in (mac, mac.upper(), "0200.aa00.1234", mac.replace(":", "-"), "0200aa001234"):
                with self.subTest(query=query):
                    result = f.run("search_cached_tables", "mac", query)["entries"]
                    self.assertEqual(result[0]["interface"], "swp22")
                    self.assertFalse(result[0].get("remote"))
                    self.assertEqual([e["remote"] for e in result[1:]], [True, True])
                    self.assertEqual(f.run("search_cached_tables", "arp", query)["returned_total"], 1)
            # The last digits, as somebody reads them from a label or from another vendor's switch
            for query, rows in (("aa00", 3), ("aa00.1234", 3), ("00-aa-00", 3), ("aa:00", 3), ("0012.34", 3), ("12-34", 3), ("1234", 0), ("12.34", 0), ("12:34", 3), ("aa001235", 0), ("leaf-aa00", 0)):
                with self.subTest(query=query):
                    self.assertEqual(f.run("search_cached_tables", "mac", query)["returned_total"], rows)

    def test_missing_transit_prefix_prunes_only_that_spine(self):
        with Fabric() as f:
            for name in ("spine-01", "spine-02"):
                node = f.read(name)
                routes = node["routes"]["default"]
                routes[:] = [r for r in routes if r["prefix"] != "10.0.0.2/32"]
                f.write(name, node)
                result = f.trace("10.1.1.10", "10.1.2.10", "red")
                self.assertIn("transit_route_rejected", warning_codes(result))
                if name == "spine-01":
                    self.assertEqual(hop_devices(result)[2], "spine-02")
                else:
                    self.assertNotIn("path", result)

    def test_transit_gateway_must_match_the_selected_switch(self):
        with Fabric() as f:
            for name in ("spine-01", "spine-02"):
                node = f.read(name)
                node["routes"]["default"] = [dict(prefix="10.0.0.2/32", interface="swp2",
                                                  nexthop="10.0.0.3")]
                f.write(name, node)
            result = f.trace("10.1.1.10", "10.1.2.10", "red")
            self.assertIn("transit_route_rejected", warning_codes(result))
            self.assertNotIn("path", result)

    def test_border_cannot_use_return_vtep_or_uplink_as_external_exit(self):
        with Fabric() as f:
            target = "198.51.100.10"
            for border, via, interface in [("border-01", "10.0.0.1", "vlan4001_l3"),
                                           ("border-02", "10.0.0.21", "swp5")]:
                node = f.read(border)
                node["routes"]["red"].append(dict(prefix=target + "/32", protocol="bgp",
                                                    nexthop=via, interface=interface))
                f.write(border, node)
                result = f.trace("10.1.1.10", target, "red")
                self.assertIn("border_route_rejected", warning_codes(result))
                if border == "border-01":
                    self.assertEqual(hop_devices(result)[4], "border-02")
                else:
                    self.assertFalse(result["egress_resolved"])
                    self.assertNotIn("path", result)

    def test_an_address_of_a_switch_names_the_switch(self):
        gateway = {"ip": "10.1.2.254", "interface": "vlan20-v0", "vrf": "red"}
        with Fabric() as f:
            for name in ("leaf-01", "leaf-02"):
                f.write(name, {**f.read(name), "addresses": [
                    {"ip": LOOPBACKS[name], "interface": "lo", "vrf": "default"}, gateway]})
            self.assertEqual(f.run("search_cached_tables", "arp", LOOPBACKS["leaf-02"])["owners"],
                             [{"device": "leaf-02", "interface": "lo", "vrf": "default"}])
            self.assertEqual([own["device"] for own in f.run("search_cached_tables", "arp", "10.1.2.254")["owners"]],
                             ["leaf-01", "leaf-02"])
            for query in ("10.1.2.25", "10.1.2", "leaf-01"):
                self.assertEqual(f.run("search_cached_tables", "arp", query)["owners"], [])
            old = f.read("leaf-01")
            f.write("leaf-01", {**old, "_collection": {**old.get("_collection", {}), "status": "stale"}})
            self.assertEqual([own.get("snapshot_status") for own in f.run("search_cached_tables", "arp", "10.1.2.254")["owners"]],
                             ["stale", None])

    def test_negative_neighbors_without_mac_survive_scan_and_block_local_delivery(self):
        with Fabric() as f:
            target = "10.1.2.10"
            for state in ("INCOMPLETE", "FAILED"):
                data = f.read("leaf-02")
                data["arp"] = scan(f"===ARP===\n{target} dev vlan20 {state}\n"
                                   "===VRFMAP===\nred 1003\n===IFACEVRF===\nvlan20 red\n")["arp"]
                f.write("leaf-02", data)
                entry, = f.run("search_cached_tables", "arp", target)["entries"]
                self.assertEqual((entry["state"], entry["mac"]), (state, ""))
                self.assertFalse(f.run("trace_path", target, "red", "leaf-02")["path"][-1]
                                 .get("is_destination"))
                self.assertNotIn("path", f.trace("10.1.1.10", target, "red"))

    def test_explicit_egress_constrains_lldp_even_when_unresolved_or_bonded(self):
        target = "10.1.2.10"
        with Fabric() as f:
            data = f.read("leaf-01")
            data["bonds"]["uplink"] = ["swp52"]
            data["routes"]["red"].append(dict(prefix=target + "/32", protocol="bgp",
                                                interface="uplink", nexthop="10.0.0.12"))
            f.write("leaf-01", data)
            self.assertEqual(hop_devices(f.trace("10.1.1.10", target, "red"))[2], "spine-02")
            missing = [link for link in LINKS if link[:2] != ("leaf-01", "swp52")]
            (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(lldp_text(missing))
            result = f.trace("10.1.1.10", target, "red")
            self.assertIn("source_port_unresolved", warning_codes(result))
            self.assertNotIn("path", result)

    def test_unavailable_transit_exit_cannot_switch_to_an_unrelated_live_port(self):
        target = "10.1.2.10"
        with Fabric() as f:
            data = f.read("leaf-01")
            data["routes"]["red"].append(dict(prefix=target + "/32", interface="swp52"))
            f.write("leaf-01", data)
            data = f.read("spine-02")
            data["routes"]["red"] = [dict(prefix=target + "/32", interface="swp3")]
            f.write("spine-02", data)
            for text in (lldp_text([link for link in LINKS if link[:2] != ("leaf-03", "swp52")]),
                         lldp_text().replace("swp3 Pass leaf-03 swp52 leaf-03 swp52 UP",
                                             "swp3 Fail leaf-03 swp52 None None DOWN")):
                (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(text)
                result = f.trace("10.1.1.10", target, "red")
                self.assertIn("transit_port_unresolved", warning_codes(result))
                self.assertFalse(result["data_quality"]["complete"])
                self.assertNotIn("path", result)

    def test_transit_reject_prunes_only_the_affected_branch(self):
        target = "10.1.2.10"
        with Fabric() as f:
            data = f.read("leaf-01")
            data["routes"]["red"].append(dict(prefix=target + "/32", protocol="bgp", nexthop="ECMP",
                                                ecmp_nexthops=[{"interface": "swp51"}, {"interface": "swp52"}]))
            f.write("leaf-01", data)
            for name in ("spine-01", "spine-02"):
                node = f.read(name)
                node["routes"]["red"] = [{"prefix": target + "/32", "type": "blackhole"}]
                f.write(name, node)
                result = f.trace("10.1.1.10", target, "red")
                self.assertIn("transit_route_rejected", warning_codes(result))
                if name == "spine-01":
                    self.assertEqual(hop_devices(result)[2], "spine-02")
                else:
                    self.assertNotIn("path", result)

    def test_overlay_tracks_a_single_exit_and_rejects_a_dropped_or_withdrawn_vtep(self):
        with Fabric() as f:
            data = f.read("leaf-01")
            routes = data["routes"]["default"]
            vtep = next(r for r in routes if r["prefix"] == "10.0.0.2/32")
            vtep["ecmp_nexthops"].pop(0)
            f.write("leaf-01", data)
            args = ("10.1.1.10", "10.1.2.10", "red")
            self.assertEqual(hop_devices(f.trace(*args))[2], "spine-02")
            vtep["type"] = "blackhole"
            f.write("leaf-01", data)
            self.assertNotIn("path", f.trace(*args))
            routes.remove(vtep)
            f.write("leaf-01", data)
            self.assertNotIn("path", f.trace(*args))

    def test_unknown_vtep_is_not_an_unconstrained_lldp_route(self):
        target = "10.1.2.10"
        with Fabric() as f:
            data = f.read("leaf-01")
            data["routes"]["red"].append(dict(ecmp("10.0.0.99"), prefix=target + "/32"))
            for entry in [dict(type="blackhole"), dict(interface="swp51")]:
                data["routes"]["default"] = [dict(entry, prefix="10.0.0.99/32")]
                f.write("leaf-01", data)
                result = f.trace("10.1.1.10", target, "red")
                self.assertIn("vtep_owner_unknown", warning_codes(result))
                self.assertFalse(result["data_quality"]["complete"])
                self.assertEqual("vtep_route_unresolved" in warning_codes(result), "type" in entry)
                self.assertNotIn("path", result)

    def test_border_vtep_requires_a_live_underlay_route_including_transit(self):
        target = "198.51.100.10"
        with Fabric() as f:
            data = f.read("leaf-01")
            data["routes"]["red"].append(dict(ecmp("10.0.0.31"), prefix=target + "/32"))
            f.write("leaf-01", data)
            f.set_exits("leaf-01", "border-01", "swp52")
            args = ("10.1.1.10", target, "red")
            self.assertEqual(hop_devices(f.trace(*args))[2], "spine-02")
            for device in ["spine-02", "leaf-01"]:
                node = f.read(device)
                node["routes"]["default"] = [dict(prefix="10.0.0.31/32", type="blackhole")]
                f.write(device, node)
                result = f.trace(*args)
                self.assertFalse(result["egress_resolved"])
                self.assertNotIn("path", result)
            data["routes"]["default"] = []
            f.write("leaf-01", data)
            self.assertIn("vtep_route_unresolved", warning_codes(f.trace(*args)))

    def test_ingress_border_checks_both_vtep_and_physical_exits(self):
        target = "10.1.2.10"
        with Fabric() as f:
            f.route_via_borders()
            leaf = f.read("leaf-02")
            leaf["arp"][0]["vrf"] = "blue"
            leaf["routes"]["blue"] = [leaf["routes"]["red"].pop(0)]
            f.write("leaf-02", leaf)
            for ip, port in [("10.0.0.3", "vlan4001_l3"), ("10.9.9.4", "swp10"),
                             ("10.0.0.22", "swp6")]:
                for border in ("border-01", "border-02"):
                    node = f.read(border)
                    node["routes"]["blue"] = [dict(prefix=target + "/32", nexthop=ip, interface=port)]
                    f.write(border, node)
                result = f.trace("10.1.1.10", target, "red", "blue")
                if port == "swp6":
                    self.assertTrue(result["egress_resolved"])
                    self.assertEqual(hop_devices(result)[7], "sspine-02")
                else:
                    self.assertIn("border_ingress_unresolved", warning_codes(result))
                    self.assertFalse(result["egress_resolved"])
                    self.assertNotIn("path", result)

    def test_winning_host_route_must_match_local_arp_interface(self):
        target = "10.1.2.10"
        with Fabric() as f:
            for port in ("vlan22", "swp8", "vlan20", "bond2"):
                node = tables()["leaf-02"]
                if port == "bond2":
                    node["bonds"]["bond2"] = ["swp8"]
                    node["arp"][0]["interface"] = "swp8"
                node["routes"]["red"].append(dict(prefix=target + "/32", protocol="kernel", interface=port))
                f.write("leaf-02", node)
                matches = port in ("vlan20", "bond2")
                self.assertEqual("path" in f.trace("10.1.1.10", target, "red"), matches)
                hop = f.run("trace_path", target, "red", "leaf-02")["path"][-1]
                self.assertEqual(bool(hop.get("is_destination")), matches)

    def test_unusable_neighbor_cannot_turn_a_connected_subnet_into_a_local_endpoint(self):
        for edit in (dict(state="FAILED"), dict(state="INCOMPLETE"), dict(interface="vlan43")):
            with self.subTest(edit=edit), Fabric() as f:
                data = f.read("leaf-02")
                data["arp"][0].update(edit)
                f.write("leaf-02", data)
                self.assertNotIn("path", f.trace("10.1.1.10", "10.1.2.10", "red"))
                trace = f.run("trace_path", "10.1.2.10", "red", "leaf-02")
                self.assertFalse(trace["path"][-1].get("is_destination"))

    def test_conflicting_local_neighbors_need_routing_evidence(self):
        with Fabric() as f:
            target = "10.1.2.10"
            old, new = f.read("leaf-02"), f.read("leaf-03")
            new["routes"]["red"] = [old["routes"]["red"][0]]
            new["arp"].append(dict(old["arp"][0], mac="00:00:00:00:03:99"))
            f.write("leaf-03", new)
            src = f.read("leaf-01")
            route = dict(prefix=target + "/32", protocol="bgp", nexthop="10.0.0.3", interface="vlan4001_l3")
            src["routes"]["red"].append(route)
            f.write("leaf-01", src)
            self.assertEqual(f.trace("10.1.1.10", target, "red")["dest_device"], "leaf-03")
            route.update(nexthop="10.0.0.12", interface="swp52")
            f.write("leaf-01", src)
            result = f.trace("10.1.1.10", target, "red")
            self.assertEqual(result["candidate_devices"], ["leaf-02", "leaf-03"])
            self.assertNotIn("path", result)

    def attach_twice(self, f, mac="00:00:00:00:02:10"):
        """The host behind leaf-02 is also attached to leaf-03 (EVPN multihoming)."""
        first, second = f.read("leaf-02"), f.read("leaf-03")
        second["routes"]["red"] = [r for r in second["routes"]["red"] if r["prefix"] != "10.1.2.0/24"]
        second["routes"]["red"].append(first["routes"]["red"][0])
        second["arp"].append(dict(first["arp"][0], mac=mac))
        f.write("leaf-03", second)
        source = f.read("leaf-01")
        for route in source["routes"]["red"]:
            if route["prefix"] == "10.1.2.0/24":
                route.update(ecmp("10.0.0.2", "10.0.0.3"))
        f.write("leaf-01", source)

    def test_a_host_on_two_switches_is_traced_through_both(self):
        both = ["leaf-02", "leaf-03"]
        with Fabric() as f:
            self.attach_twice(f)
            result = f.trace("10.1.1.10", "10.1.2.10", "red")
            self.assertEqual(hop_devices(result), [
                "10.1.1.10", "leaf-01", ["spine-01", "spine-02"], both, "10.1.2.10"])
            self.assertEqual(result["dest_device"], "leaf-02, leaf-03")
            self.assertEqual((warning_codes(result), result["data_quality"]["complete"]), ([], True))
            back = f.trace("10.1.2.10", "10.1.1.10", "red")
            self.assertEqual(hop_devices(back), hop_devices(result)[::-1])
            self.assertEqual((back["source_device"], warning_codes(back)), ("leaf-02, leaf-03", []))
            out = f.trace("10.1.2.10", "8.8.8.8", "red")
            self.assertEqual(hop_devices(out)[1], both)
            self.assertEqual(hop_devices(out)[-3], ["border-01", "border-02"])
            self.assertEqual(warning_codes(out), [])
            # Two hosts on the same pair of switches never leave it.
            for name in both:
                data = f.read(name)
                data["arp"].append(dict(data["arp"][0 if name == "leaf-02" else -1],
                                        ip="10.1.2.11", mac="00:00:00:00:02:11"))
                f.write(name, data)
            local = f.trace("10.1.2.10", "10.1.2.11", "red")
            self.assertEqual(hop_devices(local), ["10.1.2.10", both, "10.1.2.11"])
            self.assertEqual((local["path"][1]["role"], local["path"][1]["nexthop"]),
                             ("source+destination", "local switching"))

    def test_only_the_switches_that_hold_the_mac_count_as_attached(self):
        entry = {"mac": "00:00:00:00:02:10", "vlan": "20"}
        for name, row in (
                ("tunnel", dict(entry, interface="vxlan48", extern_learn=True, remote=True)),
                # The MLAG peer of a host with one link learns it over the peerlink
                ("peerlink", dict(entry, interface="peerlink"))):
            with self.subTest(name), Fabric() as f:
                self.attach_twice(f)
                links = LINKS + [("leaf-02", "swp31", "leaf-03", "swp31")]
                (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(lldp_text(links))
                for host, learned in (("leaf-02", dict(entry, interface="swp1")), ("leaf-03", row)):
                    data = f.read(host)
                    data["bonds"] = {"peerlink": ["swp31"]}
                    data["mac"] = [learned, dict(learned, mac="00:00:00:00:09:09", interface="swp9")]
                    f.write(host, data)
                self.assertEqual(f.trace("10.1.2.10", "10.1.1.10", "red")["source_device"], "leaf-02")
                # Learned on a port of its own as well, it is attached to both.
                data = f.read("leaf-03")
                data["mac"] = [dict(entry, interface="swp1")]
                f.write("leaf-03", data)
                self.assertEqual(f.trace("10.1.2.10", "10.1.1.10", "red")["source_device"],
                                 "leaf-02, leaf-03")

    def test_a_switch_of_the_host_without_a_route_is_named_not_shown(self):
        with Fabric() as f:
            self.attach_twice(f)
            data = f.read("leaf-03")
            data["routes"]["red"] = [r for r in data["routes"]["red"]
                                     if r["prefix"] not in ("0.0.0.0/0", "10.1.1.0/24")]
            f.write("leaf-03", data)
            result = f.trace("10.1.2.10", "10.1.1.10", "red")
            self.assertEqual(result["source_device"], "leaf-02")
            warning, = result["warnings"]
            self.assertEqual((warning["code"], warning["devices"]),
                             ("source_attachment_unrouted", ["leaf-03"]))

    def test_a_default_route_to_the_switch_of_the_host_is_a_path(self):
        with Fabric() as f:
            for name in ("border-01", "border-02"):
                data = f.read(name)
                data["routes"]["red"].append(dict(prefix="10.9.9.0/24", protocol="kernel",
                                                  nexthop="", interface="vlan2000"))
                data["arp"].append({"ip": "10.9.9.4", "mac": "00:00:00:00:09:04", "vrf": "red",
                                    "interface": "vlan2000", "state": "REACHABLE"})
                f.write(name, data)
            result = f.trace("10.1.1.10", "10.9.9.4", "red")
            self.assertEqual(hop_devices(result)[-2], ["border-01", "border-02"])
            self.assertEqual(warning_codes(result), [])

    def incomplete(self, f, name, stale):
        """One switch keeps an old table, or has none at all."""
        summary = f.read("summary")
        summary.update(complete=False, devices=[
            dict(hostname=h, status="current" if h != name else "stale" if stale else "unavailable")
            for h in SWITCHES])
        summary["status_counts"].update(current=len(SWITCHES) - 1, stale=int(stale),
                                        unavailable=int(not stale))
        f.write("summary", summary)
        if stale:
            data = f.read(name)
            data["_collection"]["status"] = "stale"
            f.write(name, data)
        else:
            (f.tables_dir / (name + ".json")).unlink()

    def test_one_switch_without_current_data_does_not_hide_the_outside(self):
        for stale, target, traced in (
                (True, "8.8.8.8", True), (True, "10.200.0.5", True),
                (False, "8.8.8.8", True),
                # Could be a silent host of the switch that was not read.
                (False, "10.200.0.5", False)):
            with self.subTest(stale=stale, target=target), Fabric() as f:
                self.incomplete(f, "leaf-03", stale)
                result = f.trace("10.1.1.10", target, "red")
                self.assertIn("partial_snapshot", warning_codes(result))
                self.assertFalse(result["data_quality"]["complete"])
                if traced:
                    self.assertEqual(hop_devices(result)[-3], ["border-01", "border-02"])
                    self.assertTrue(result["egress_resolved"])
                else:
                    self.assertIn("incomplete device data", result["error"])
                    self.assertEqual(result["devices"], ["leaf-03"])
        with Fabric() as f:
            # A prefix that a current border announces is outside in any case.
            self.incomplete(f, "leaf-03", False)
            source = f.read("leaf-01")
            source["routes"]["red"].append(dict(ecmp("10.0.0.31", "10.0.0.32"), prefix="10.200.0.0/16"))
            f.write("leaf-01", source)
            self.assertIn("path", f.trace("10.1.1.10", "10.200.0.5", "red"))
            # Behind the switch that was not read it can be anywhere, also on it
            source["routes"]["red"][-1].update(ecmp("10.0.0.3"))
            f.write("leaf-01", source)
            result = f.trace("10.1.1.10", "10.200.0.5", "red")
            self.assertEqual((hop_devices(result)[-2], result["path"][-2]["label"], result["egress_resolved"]), ("leaf-03", "Not read by NFA", False))

    def test_the_mlag_peer_is_the_next_hop_of_a_route_over_the_peerlink(self):
        with Fabric() as f:
            args = ("10.0.0.31", "10.0.0.32")
            self.assertNotEqual(hop_devices(f.trace(*args)), ["10.0.0.31", "border-01", "border-02", "10.0.0.32"])
            f.set_exits("border-01", "border-02", "peerlink.4094")
            result = f.trace(*args)
            self.assertEqual(hop_devices(result), ["10.0.0.31", "border-01", "border-02", "10.0.0.32"])
            self.assertEqual(warning_codes(result), [])

    def test_a_vrf_on_one_leaf_leaves_through_its_own_firewall_link(self):
        with Fabric() as f:
            data = f.read("leaf-03")
            data["routes"]["dmz"] = [
                dict(prefix="10.7.0.0/24", nexthop="", interface="vlan700", protocol="kernel"),
                dict(prefix="0.0.0.0/0", nexthop="10.7.1.4", interface="vlan701", protocol="static")]
            data["arp"].append({"ip": "10.7.0.10", "mac": "00:00:00:00:07:10", "vrf": "dmz",
                                "interface": "vlan700", "state": "REACHABLE"})
            f.write("leaf-03", data)
            out = f.trace("10.7.0.10", "8.8.8.8", "dmz")
            self.assertEqual(hop_devices(out), ["10.7.0.10", "leaf-03", "External Network", "8.8.8.8"])
            self.assertTrue(out["egress_resolved"])
            there = f.trace("10.7.0.10", "10.1.1.10", "dmz", "red")
            self.assertEqual(hop_devices(there)[:4], [
                "10.7.0.10", "leaf-03", "External Gateway", ["border-01", "border-02"]])
            back = f.trace("10.1.1.10", "10.7.0.10", "red", "dmz")
            self.assertEqual(hop_devices(back)[-3:], ["External Gateway", "leaf-03", "10.7.0.10"])
            self.assertEqual((warning_codes(there), warning_codes(back)), ([], []))
            # A next hop inside the fabric is no exit.
            for nexthop in ("10.0.0.2", "10.0.0.77"):
                with self.subTest(nexthop=nexthop):
                    data["routes"]["dmz"][1].update(nexthop=nexthop, interface="vlan4002_l3")
                    f.write("leaf-03", data)
                    other = f.read("leaf-02")
                    other["routes"]["red"][0]["src"] = "10.0.0.77"
                    f.write("leaf-02", other)
                    self.assertIn("No verified border",
                                  f.trace("10.7.0.10", "10.1.1.10", "dmz", "red")["error"])
                    self.assertIn("No verified ingress route",
                                  f.trace("10.1.1.10", "10.7.0.10", "red", "dmz")["error"])

    def test_a_vrf_on_two_leaves_and_two_borders_finds_its_exit(self):
        """Two default routes against two others show no majority."""
        with Fabric() as f:
            data = f.read("leaf-03")
            del data["routes"]["red"]
            f.write("leaf-03", data)
            result = f.trace("10.1.1.10", "8.8.8.8", "red")
            self.assertEqual(hop_devices(result)[-3:], [["border-01", "border-02"], "External Network", "8.8.8.8"])
            self.assertEqual((result["egress_resolved"], warning_codes(result)), (True, []))
            border = f.read("border-01")
            border["routes"]["red"][0] = dict(ecmp("10.0.0.32"), prefix="0.0.0.0/0")
            f.write("border-01", border)
            self.assertEqual(hop_devices(f.trace("10.1.1.10", "8.8.8.8", "red"))[-3], "border-02")

    def test_a_port_that_nobody_answers_on_is_no_gap_in_the_data(self):
        """One server that was off somewhere made every path of the fabric "Partial"."""
        with Fabric() as f:
            lldp = Path(f.env["WEB_ROOT"]) / "lldp_results.ini"
            whole = lldp.read_text()
            row = "swp40 No-Info server-09 eth0 None None UP\nswp41 Fail server-10 eth0 None None DOWN\n"
            sections = re.split(r"(?m)^(?==+ )", whole)
            lldp.write_text("".join(section.rstrip("\n") + "\n" + row + "\n" if section.startswith("=") else section
                                    for section in sections))
            self.assertNotEqual(lldp.read_text(), whole)
            self.assertEqual(warning_codes(f.trace("10.1.1.10", "10.1.2.10", "red")), [])
            # A switch that heard nobody: its LLDP was not read
            silent = {name: "".join(re.sub(r"(?m)^(swp\S+ Pass \S+ \S+) \S+ \S+", r"\1 None None", section)
                                    if f" {name} " in section[:40] else section for section in sections)
                      for name in ("leaf-01", "leaf-03")}
            for name, expected in (("leaf-01", ["partial_lldp_snapshot"]), ("leaf-03", [])):
                with self.subTest(silent=name):
                    lldp.write_text(silent[name])
                    result = f.trace("10.1.1.10", "10.1.2.10", "red")
                    self.assertEqual(warning_codes(result), expected)
                    self.assertEqual([warning.get("devices") for warning in result["warnings"]], [[name]] if expected else [])
            lldp.write_text(whole + "swp1 cut off\n")
            self.assertEqual(warning_codes(f.trace("10.1.1.10", "10.1.2.10", "red")), ["partial_lldp_snapshot"])
            # Without a topology file a switch that was not read has its name in the report and no line
            lldp.write_text("".join(section.split("\n", 1)[0] + "\n\n" if " leaf-01 " in section[:40] else section for section in sections))
            self.assertEqual(warning_codes(f.trace("10.1.1.10", "10.1.2.10", "red")), ["partial_lldp_snapshot"])

    def test_data_of_the_last_scan_is_not_called_old(self):
        def age(f, minutes):
            stamp = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).astimezone()
            f.write("summary", dict(f.read("summary"), timestamp=stamp.isoformat()))
            (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(
                "Created on " + stamp.strftime("%Y-%m-%d %H-%M-%S") + "\n" + lldp_text().split("\n", 1)[1])
            hops = f.run("trace_path", "10.1.2.10", "red", "leaf-02")["path"]
            return (warning_codes(f.trace("10.1.1.10", "10.1.2.10", "red")),
                    bool(hops[-1].get("is_destination")))
        old = ["stale_snapshot", "stale_lldp_snapshot"]
        with Fabric() as f:
            self.assertEqual(age(f, 25), ([], True))
            self.assertEqual(age(f, 35), (old, False))
            # An hourly scan and collection
            f.env.update(self.age_limits(FABRIC_SCAN_MIN_INTERVAL_SECONDS="3600",
                                         MONITOR_DATA_MAX_AGE_MINUTES="120"))
            self.assertEqual(age(f, 110), ([], True))
            self.assertEqual(age(f, 130), (old, False))

    def test_a_report_of_ten_minutes_ago_is_not_old_when_the_clock_was_changed(self):
        """After the change in spring it was called 70 minutes old, after the one in autumn 50 minutes ahead."""
        now = datetime.now(timezone.utc)
        if (now - timedelta(minutes=10)).year != now.year:
            self.skipTest("such a rule counts the days of one year, and the report is of the one before")
        noon = 12 - now.hour  # where it is noon now: such a rule cannot say that a clock goes back over the new year

        def zone(change, begins):
            """A time zone whose summer time begins or ends that many minutes from now."""
            wall = now + timedelta(hours=noon if begins else noon + 1, minutes=change)
            rule = "%d/%s" % (wall.timetuple().tm_yday - 1, wall.strftime("%H:%M:%S"))
            other = "%d/03:00:00" % ((wall.timetuple().tm_yday + 100) % 365)
            return "CET%dCEST%d,%s,%s" % (-noon, -noon - 1, *((rule, other) if begins else (other, rule)))
        for change, begins, offset, age in ((-5, True, 0, 10), (-15, True, 1, 10), (-5, False, 1, 10), (-30, False, 0, 10), (5, False, 1, 10), (-5, False, 1, 35)):
            with self.subTest(change=change, begins=begins, age=age), Fabric() as f:
                f.write("summary", dict(f.read("summary"), timestamp=now.isoformat()))
                written = (now + timedelta(hours=noon + offset, minutes=-age)).strftime("%Y-%m-%d %H-%M-%S")
                (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(
                    "Created on " + written + "\n" + lldp_text().split("\n", 1)[1])
                f.env["TZ"] = zone(change, begins)
                result = f.trace("10.1.1.10", "10.1.2.10", "red")
                self.assertEqual(warning_codes(result), ["stale_lldp_snapshot"] if age > 30 else [])  # and not one of the future
                self.assertAlmostEqual(result["data_quality"]["lldp"]["age_seconds"], age * 60, delta=60)

    def age_limits(self, **conf):
        block = API[API.index("# Tracepath calls its evidence old"):API.index("# Output JSON header")]
        out = subprocess.run(["bash", "-c", block + "\nenv"], capture_output=True, text=True,
                             env=dict(conf, PATH=os.environ["PATH"]), check=True).stdout
        return {key: value for key, _, value in (line.partition("=") for line in out.splitlines())
                if key.startswith("TRACEPATH_")}

    def test_age_limits_follow_the_schedules(self):
        for conf, scan_limit, lldp_limit in (
                ({}, "1800", "1800"),
                ({"FABRIC_SCAN_MIN_INTERVAL_SECONDS": "1800"}, "3600", "1800"),
                ({"MONITOR_DATA_MAX_AGE_MINUTES": "60"}, "1800", "3600"),
                ({"FABRIC_SCAN_MIN_INTERVAL_SECONDS": "x", "MONITOR_DATA_MAX_AGE_MINUTES": "-5"}, "1800", "1800"),
                ({"FABRIC_SCAN_MIN_INTERVAL_SECONDS": "0900"}, "1800", "1800")):
            with self.subTest(conf=conf):
                self.assertEqual(self.age_limits(**conf), {
                    "TRACEPATH_SCAN_MAX_AGE_SECONDS": scan_limit,
                    "TRACEPATH_LLDP_MAX_AGE_SECONDS": lldp_limit})

    def test_scan_manifest_limits_every_trace_and_vrf_reader(self):
        with Fabric() as f:
            extra = f.read("leaf-02")
            extra["routes"]["old"] = extra["routes"].pop("red")
            extra["arp"][0]["vrf"] = "old"
            f.write("retired", extra)
            summary = f.read("summary")
            for hosts in (SWITCHES, []):
                summary.update(devices=[dict(hostname=h) for h in hosts])
                f.write("summary", summary)
                self.assertNotIn("old", f.run("get_vrfs")["vrfs"])
                self.assertNotIn("old", f.run("find_ip_vrf", "10.1.2.10")["vrfs"])
                self.assertNotIn("path", f.run("trace_path", "10.1.2.10", "old", "retired"))
                self.assertEqual("path" in f.trace("10.1.1.10", "10.1.2.10", "red"), bool(hosts))

    def test_table_search_shares_the_scan_identity_and_prefers_current_mac_entries(self):
        with Fabric() as f:
            mac = "00:00:00:00:02:10"
            for name, count, status in [("leaf-01", 501, "stale"), ("leaf-02", 1, "current")]:
                data = f.read(name)
                data["_collection"]["status"] = status
                data["mac"] = [dict(mac=mac, vlan=i, interface="swp22") for i in range(count)]
                f.write(name, data)
            result = f.run("search_cached_tables", "mac", mac)
            self.assertTrue(result["truncated"])
            self.assertEqual(result["entries"][0]["device"], "leaf-02")
            self.assertEqual(result["entries"][1]["snapshot_status"], "stale")
            for fn, args in [("search_cached_tables", ["arp", "10.1.2.10"]),
                             ("search_cached_routes", ["10.1.2.10"])]:
                self.assertEqual(f.run(fn, *args)["snapshot_id"], result["snapshot_id"])
            f.write("summary", dict(f.read("summary"), timestamp="2026-01-02T03:04:05"))
            self.assertNotEqual(f.run("search_cached_tables", "mac", mac)["snapshot_id"], result["snapshot_id"])

    def test_matching_local_svi_is_ranked_before_the_mac_api_limit(self):
        target = "10.1.2.10"
        with Fabric() as f:
            local = f.read("leaf-02")
            mac = local["arp"][0]["mac"]
            local["mac"] = [dict(mac=mac, vlan=20, interface="swp22")]
            f.write("leaf-02", local)
            other = f.read("leaf-01")
            other["mac"] = [dict(mac=mac, vlan=50+i, interface="swp11") for i in range(501)]
            other["arp"] = [dict(mac=mac, ip="10.1.2.11", interface="vlan50")]
            f.write("leaf-01", other)
            result = f.run("search_cached_tables", "mac", mac, target)
            self.assertTrue(result["truncated"])
            self.assertEqual(len(result["entries"]), 500)
            self.assertEqual(result["entries"][0]["interface"], "swp22")
            local["arp"][0]["state"] = "FAILED"
            f.write("leaf-02", local)
            self.assertEqual(f.run("search_cached_tables", "mac", mac, target)["entries"][0]["interface"],
                             "swp11")

    def test_search_reads_an_address_as_others_write_it(self):
        with Fabric() as f:
            node = f.read("leaf-01")
            node["mac"] = [dict(mac="44:38:39:22:01:7a", vlan="10", interface="swp1")]
            node["arp"] += [dict(ip=f"2001:db8:10::{last}", mac="44:38:39:22:01:7a", interface="vlan10", vrf="red", state="REACHABLE") for last in ("10", "101")]
            f.write("leaf-01", node)
            for spelling in ("44:38:39:22:01:7a", "4438-3922-017a", "4438.3922.017a", "443839-22017a", "44-38-39-22-01-7a", "4438-3922"):
                self.assertEqual(len(f.run("search_cached_tables", "mac", spelling, "")["entries"]), 1, spelling)
            for written, found in (("2001:db8:10::10", 1), ("2001:0db8:0010:0000:0000:0000:0000:0010", 1), ("2001:db8:10::", 2), ("2001:db8:10::1", 0), ("db8:10", 2)):
                self.assertEqual(len(f.run("search_cached_tables", "arp", written, "")["entries"]), found, written)

    def test_publication_mid_read_retries_the_entire_snapshot_including_the_summary(self):
        # A has a route only. B has ARP only. A mix could invent a good path.
        for at, count in (("leaf-02.json", 1), ("summary.json", 1), ("summary.json", 10)):
            with self.subTest(at=at, count=count), Fabric() as fabric:
                second = fabric.tables_dir.with_suffix(".next")
                shutil.copytree(fabric.tables_dir, second)
                dst = fabric.tables_dir / "leaf-02.json"
                src = second / "leaf-01.json"
                dst.write_text(json.dumps(dict(tables()["leaf-02"], arp=[])))
                source = tables()["leaf-01"]
                source["routes"]["red"] = source["routes"]["red"][:1]
                src.write_text(json.dumps(source))
                p = subprocess.run([sys.executable, "-", "10.1.1.10", "10.1.2.10", "red", "red"],
                                   input=SWAP_HOOK + heredoc("trace_path_ip"), capture_output=True, text=True,
                                   env=dict(fabric.env, SWAP_AT=at, SWAPS=str(count)), check=True)
                result = json.loads(p.stdout)
                self.assertNotIn("path", result)
                if count == 1:
                    self.assertIn("No usable route from", result["error"])
                    self.assertEqual(warning_codes(result), [])
                else:
                    self.assertIn("snapshot_changed", warning_codes(result))
                    self.assertFalse(result["data_quality"]["complete"])

    def test_cache_readers_restart_when_publication_moves_an_endpoint(self):
        target = "10.1.2.10"
        for fn, args in [("search_cached_tables", ["arp", target]),
                         ("search_cached_routes", [target]),
                         ("find_ip_vrf", [target]), ("get_vrfs", []),
                         ("trace_path", [target, "red", "leaf-01"])]:
            with self.subTest(fn=fn), Fabric() as f:
                # The endpoint and its entire subnet move between two device reads.
                old = f.read("leaf-01")
                old["arp"].append(f.read("leaf-02")["arp"][0])
                old["routes"]["red"].append(f.read("leaf-02")["routes"]["red"][0])
                old["routes"]["departed"] = [old["routes"]["red"][-1]]
                shutil.copytree(f.tables_dir, f.tables_dir.with_suffix(".next"))
                f.write("leaf-01", old)
                f.write("leaf-02", dict(f.read("leaf-02"), arp=[], routes={}))
                before = f.run(fn, *args)
                hook = SWAP_HOOK + "ls = os.listdir\nos.listdir = lambda p: sorted(ls(p))\n"
                p = subprocess.run([sys.executable, "-", *args], input=hook + heredoc(fn),
                                   capture_output=True, text=True, check=True,
                                   env=dict(f.env, SWAP_AT="leaf-02.json", SWAPS="1"))
                after = f.run(fn, *args)
                self.assertNotEqual(before, after)
                self.assertEqual(json.loads(p.stdout), after)

    def test_route_metric_precedes_file_order_for_search_trace_and_egress(self):
        target = "10.1.2.10"
        for metric, first in [(10, False), (10, True), (50, True)]:
            with self.subTest(metric=metric, first=first), Fabric() as f:
                for device in ("leaf-01", "border-01", "border-02"):
                    data = f.read(device)
                    routes = data["routes"]["red"]
                    prefix = "10.1.2.0/24" if device == "leaf-01" else "0.0.0.0/0"
                    routes.insert(0 if first else len(routes), {
                        "type": "blackhole", "prefix": prefix, "metric": str(metric),
                        "nexthop": "blackhole", "protocol": "static"})
                    f.write(device, data)
                found = f.run("search_cached_routes", target)["vrf_routes"]["red"]
                match = next(row for row in found if row["device"] == "leaf-01")
                legacy = f.run("trace_path", target, "red", "leaf-01")["path"][0]
                self.assertEqual(match["nexthop"], legacy["nexthop"])
                self.assertEqual(match["nexthop"] == "blackhole", metric < 20)
                self.assertEqual("error" in f.trace("10.1.1.10", target, "red"), metric < 20)
                self.assertEqual(f.trace("10.1.1.10", "198.51.100.10", "red")["egress_resolved"],
                                 metric > 20)

    def test_negative_host_route_wins_over_forwarding_subnet(self):
        raw = ("===ROUTES===\nVRF:red\n"
               "10.1.1.0/24 dev vlan10 proto kernel scope link\n"
               "10.1.2.0/24 via 10.0.0.2 dev vlan4001_l3 proto bgp metric 20\n")
        with Fabric() as fabric:
            path = fabric.tables_dir / "leaf-01.json"
            data = json.loads(path.read_text())
            for kind in ("blackhole", "unreachable", "prohibit", "throw"):
                with self.subTest(kind=kind):
                    routes = scan(raw + kind + " 10.1.2.10 proto static metric 10\n")["routes"]
                    self.assertEqual(routes["red"][-1]["type"], kind)
                    self.assertEqual(routes["red"][-1]["prefix"], "10.1.2.10/32")
                    data["routes"] = routes
                    path.write_text(json.dumps(data))
                    result = fabric.trace("10.1.1.10", "10.1.2.10", "red")
                    self.assertIn("No usable route", result["error"])
                    legacy = fabric.run("trace_path", "10.1.2.10", "red", "leaf-01")
                    self.assertTrue(legacy["path"][0]["is_dead_end"])

    def test_destination_leaf_must_be_able_to_deliver_despite_local_arp(self):
        target = "10.1.2.10"
        for route in [f"blackhole {target}", f"prohibit {target}",
                      f"{target} dev swp3 proto kernel scope link linkdown"]:
            with self.subTest(route=route), Fabric() as f:
                data = f.read("leaf-02")
                data["routes"]["red"].extend(scan(f"===ROUTES===\nVRF:red\n{route}\n")["routes"]["red"])
                f.write("leaf-02", data)
                result = f.trace("10.1.1.10", target, "red")
                self.assertIn("destination_route_rejected", warning_codes(result))
                self.assertIn("leaf-02", result["error"])
                self.assertNotIn("path", result)

    def test_no_live_ecmp_exit_blocks_fallback_with_or_without_group_id(self):
        prefix = "10.1.2.0/24"
        with Fabric() as fabric:
            path = fabric.tables_dir / "leaf-01.json"
            source = json.loads(path.read_text())
            for mode in ("inline", "group", "both", "inline-down", "group-down"):
                for count in (1, 2):
                    with self.subTest(mode=mode, down=count):
                        table, inline = ["===NEXTHOPS==="], []
                        for k in (1, 2):
                            via = f"via 10.0.0.1{k} dev swp5{k}"
                            suffix = " linkdown" if k <= count else ""
                            table.append(f"id {k} {via}" + ("" if mode == "inline-down" else suffix))
                            if mode != "group":
                                inline.append(f"  nexthop {via} weight 1" + ("" if mode == "group-down" else suffix))
                        nhid = "" if mode == "inline" else " nhid 3"
                        lines = table + ["id 3 group 1/2", "===ROUTES===", "VRF:red",
                                         prefix + nhid + " proto bgp metric 20"] + inline
                        rows = scan("\n".join(lines))["routes"]["red"]
                        source["routes"]["red"] = source["routes"]["red"][:2] + rows
                        path.write_text(json.dumps(source))
                        res = fabric.trace("10.1.1.10", "10.1.2.10", "red")
                        if count == 1:
                            self.assertEqual(rows[0]["interface"], "swp52")
                            self.assertEqual(res["path"][1]["nexthop"], "10.0.0.12")
                            self.assertEqual(hop_devices(res)[2], "spine-02")
                        else:
                            self.assertEqual(rows[0]["type"], "unreachable")
                            self.assertIn("No usable route", res["error"])

    def test_remote_evpn_neighbor_cannot_stand_in_for_a_local_endpoint(self):
        raw = RAW.replace("===ARP===", "===ARP===\n10.1.2.10 dev vlan4001_l3 "
                          "lladdr 00:00:00:00:02:10 extern_learn NOARP proto zebra")
        remote = scan(raw)["arp"][0]
        self.assertTrue(remote["extern_learn"])
        with Fabric() as fabric:
            src, dst = (fabric.tables_dir / name for name in ("leaf-01.json", "leaf-02.json"))
            source, dest = json.loads(src.read_text()), json.loads(dst.read_text())
            source["arp"].append(remote)
            src.write_text(json.dumps(source))
            args = ("10.1.1.10", "10.1.2.10", "red", "red")
            # A local NOARP row with matching interface and subnet is usable.
            dest["arp"][0]["state"] = "NOARP"
            dst.write_text(json.dumps(dest))
            self.assertEqual(fabric.trace(*args)["dest_device"], "leaf-02")
            dest["arp"].pop(0)
            dst.write_text(json.dumps(dest))
            for legacy in (False, True):
                if legacy:
                    remote.pop("extern_learn")
                    source["routes"]["red"] = source["routes"]["red"][:2]  # default only for dst
                    src.write_text(json.dumps(source))
                result = fabric.trace(*args)
                self.assertNotIn("path", result)
                self.assertIn("fabric_endpoint_unresolved", warning_codes(result))

    def test_stretched_vlan_is_not_evidence_for_an_externally_learned_neighbor(self):
        with Fabric() as fabric:
            src, dst = (fabric.tables_dir / name for name in ("leaf-01.json", "leaf-02.json"))
            a, b = json.loads(src.read_text()), json.loads(dst.read_text())
            # Both switches have the same subnet on the same VLAN.
            a["routes"]["red"] = a["routes"]["red"][:2] + b["routes"]["red"][:1]
            a["arp"].append(dict(b["arp"][0], extern_learn=True, state="NOARP"))
            src.write_text(json.dumps(a))
            target = "10.1.2.10"
            self.assertEqual(fabric.trace("10.1.1.10", target, "red")["dest_device"], "leaf-02")
            self.assertEqual(fabric.trace(target, "10.1.3.10", "red")["source_device"], "leaf-02")
            legacy = fabric.run("trace_path", target, "red", "leaf-01")
            self.assertFalse(legacy["path"][0].get("is_destination"))
            b["arp"].pop(0)
            dst.write_text(json.dumps(b))
            self.assertNotIn("path", fabric.trace("10.1.1.10", target, "red"))
            self.assertNotIn("path", fabric.trace(target, "10.1.3.10", "red"))

    def test_remote_host_route_overrides_shared_svi_and_cached_local_neighbor(self):
        target = "10.1.2.10"
        for state in (None, "REACHABLE", "STALE"):
            with self.subTest(state=state), Fabric() as f:
                src, dst = f.read("leaf-01"), f.read("leaf-02")
                src["routes"]["red"] = src["routes"]["red"][:2] + [
                    dst["routes"]["red"][0],
                    dict(prefix=target + "/32", protocol="bgp", nexthop="10.0.0.2")]
                if state:
                    src["arp"].append(dict(dst["arp"][0], state=state))
                f.write("leaf-01", src)
                self.assertEqual(f.trace("10.1.1.10", target, "red")["dest_device"], "leaf-02")
                self.assertEqual(hop_devices(f.run("trace_path", target, "red", "leaf-01")),
                                 ["leaf-01", "leaf-02"])

    def test_cache_name_strips_only_the_final_json_extension(self):
        target = "10.1.2.10"
        for name in ("leaf-02.json01.lab", "leaf-02.site01.lab"):
            with self.subTest(name=name), Fabric() as f:
                (f.tables_dir / "leaf-02.json").rename(f.tables_dir / (name + ".json"))
                lldp = Path(f.env["WEB_ROOT"]) / "lldp_results.ini"
                lldp.write_text(lldp_text().replace("leaf-02", name))
                summary = f.read("summary")
                summary["devices"] = [dict(hostname=name if h == "leaf-02" else h, status="current")
                                      for h in SWITCHES]
                f.write("summary", summary)
                arp = f.run("search_cached_tables", "arp", target)
                self.assertEqual(arp["entries"][0]["device"], name)
                self.assertTrue(arp["complete"])
                routes = f.run("search_cached_routes", target)
                self.assertIn(name, [row["device"] for row in routes["vrf_routes"]["red"]])
                self.assertTrue(routes["complete"])
                self.assertEqual(f.trace("10.1.1.10", target, "red")["dest_device"], name)
                self.assertTrue(f.run("trace_path", target, "red", name)["path"][0]["is_destination"])

    def test_cached_search_excludes_retired_device_files(self):
        with Fabric() as f:
            summary = f.read("summary")
            summary["devices"] = [dict(hostname=h, status="current") for h in SWITCHES]
            f.write("summary", summary)
            extra = f.read("leaf-02")
            extra["mac"] = [dict(mac="00:00:00:00:02:10", interface="swp7")]
            f.write("retired", extra)
            for fn, args in [("search_cached_tables", ["mac", "00:00:00:00:02:10"]),
                             ("search_cached_tables", ["arp", "10.1.2.10"]),
                             ("search_cached_routes", ["10.1.2.10"])]:
                result = f.run(fn, *args)
                self.assertFalse(result["complete"])
                self.assertEqual(result["processed_device_count"], len(SWITCHES))
                self.assertIn("retired.json", str(result["warnings"]))
                self.assertNotIn("retired", str(result.get("entries", result.get("vrf_routes"))))

    def test_changed_snapshot_with_same_hostname_and_status_is_partial(self):
        target = "10.1.2.10"
        with Fabric() as f:
            summary = f.read("summary")
            summary["devices"] = []
            for name in SWITCHES:
                data = f.read(name)
                data["_collection"]["last_success"] = summary["timestamp"]
                data["routes"].get("red", [])[:] = [
                    r for r in data["routes"].get("red", [])
                    if r["prefix"] != "10.1.2.0/24" or r["protocol"] == "kernel"]
                summary["devices"].append(dict(hostname=name, last_success=summary["timestamp"],
                                               arp_count=len(data["arp"]), mac_count=0))
                f.write(name, data)
            f.write("summary", summary)
            original = f.read("leaf-02")
            for variant in ("control", "timestamp", "arp", "mac", "address"):
                with self.subTest(variant=variant):
                    data = json.loads(json.dumps(original))
                    if variant == "address":
                        summary["devices"][1]["address"] = "192.0.2.1"
                        data["_collection"]["address"] = "192.0.2.2"
                        f.write("summary", summary)
                    if variant == "timestamp":
                        data["_collection"]["last_success"] = "2024-01-01T00:00:00+00:00"
                    if variant == "mac":
                        data["mac"] = [dict(interface="swp7")]
                    if variant == "arp":
                        data.update(arp=[], routes={})
                    f.write("leaf-02", data)
                    for fn, args in [("search_cached_tables", ["arp", target]),
                                     ("search_cached_routes", [target])]:
                        self.assertEqual(f.run(fn, *args)["complete"], variant == "control")
                    result = f.trace("10.1.1.10", target, "red")
                    self.assertEqual(result["data_quality"]["complete"], variant == "control")
                    if variant in ("mac", "timestamp", "address"):
                        entry, = f.run("search_cached_tables", "arp", target)["entries"]
                        self.assertEqual(entry["snapshot_status"], "mismatched")
                    if variant == "arp":
                        self.assertFalse(result["egress_resolved"])
                        self.assertNotIn("path", result)

    def test_incomplete_files_do_not_turn_internal_destinations_into_external_ones(self):
        with Fabric() as f:
            summary = f.read("summary")
            summary["devices"] = [dict(hostname=h, status="current") for h in SWITCHES]
            f.write("summary", summary)
            path = f.tables_dir / "leaf-02.json"
            for content in (None, "{", "{}", '{"arp": [], "routes": []}'):
                with self.subTest(content=content):
                    if content is None:
                        path.unlink()
                    else:
                        path.write_text(content)
                    result = f.trace("10.1.1.10", "10.1.2.10", "red")
                    self.assertIn("cache_coverage_mismatch", warning_codes(result))
                    self.assertFalse(result["data_quality"]["complete"])
                    self.assertEqual(result["data_quality"]["status_counts"]["unavailable"], 1)
                    self.assertFalse(result["egress_resolved"])
                    self.assertEqual(hop_devices(result), ["10.1.1.10", "leaf-01", ["spine-01", "spine-02"], "leaf-02", "10.1.2.10"])
                    self.assertEqual([hop["label"] for hop in result["path"] if hop["role"] in ("border", "external")], ["Not read by NFA"])

    def test_external_exit_requires_complete_endpoint_coverage(self):
        with Fabric() as f:
            data = f.read("leaf-02")
            data["_collection"]["status"] = "stale"
            data["routes"]["red"] = data["routes"]["red"][1:2]
            data["arp"] = []
            f.write("leaf-02", data)
            summary = f.read("summary")
            summary["complete"] = False
            summary["status_counts"].update(current=len(SWITCHES)-1, stale=1)
            f.write("summary", summary)
            result = f.trace("10.1.1.10", "10.1.2.10", "red")
            self.assertIn("partial_snapshot", warning_codes(result))
            self.assertFalse(result["egress_resolved"])
            self.assertNotIn("path", result)

    def test_current_attachment_beats_stale_stretched_vlan_entry(self):
        with Fabric() as f:
            old, new = f.read("leaf-01"), f.read("leaf-02")
            old["arp"].append(new["arp"][0])
            old["routes"]["red"].append(new["routes"]["red"][0])
            old["_collection"]["status"] = "stale"
            f.write("leaf-01", old)
            summary = f.read("summary")
            summary["complete"] = False
            summary["status_counts"].update(current=len(SWITCHES)-1, stale=1)
            f.write("summary", summary)
            for src, dst, key in [("10.1.3.10", "10.1.2.10", "dest_device"),
                                  ("10.1.2.10", "10.1.3.10", "source_device")]:
                result = f.trace(src, dst, "red", "red")
                self.assertEqual(result[key], "leaf-02")
                self.assertIn("stale_endpoint_conflict", warning_codes(result))
                self.assertIn("partial_snapshot", warning_codes(result))

    def test_mlag_border_pair_is_the_exit_and_the_path_climbs_to_it(self):
        with Fabric() as fabric:
            result = fabric.trace("10.1.1.10", "8.8.8.8", "red")
        self.assertNotIn("error", result)
        self.assertTrue(result["egress_resolved"])
        self.assertEqual(warning_codes(result), [])
        self.assertEqual(hop_devices(result), [
            "10.1.1.10", "leaf-01", ["spine-01", "spine-02"],
            ["sspine-01", "sspine-02"], ["border-01", "border-02"],
            "External Network", "8.8.8.8",
        ])
        labels = [hop["device"] for hop in result["path"] if hop.get("role") == "ecmp"]
        self.assertEqual(labels, ["Spine (2 devices)", "Core (2 devices)"])

    def test_border_reject_route_wins_over_the_default(self):
        with Fabric() as fabric:
            target = "198.51.100.10"
            for i, kind in enumerate(("blackhole", "prohibit"), start=1):
                file = fabric.tables_dir / f"border-0{i}.json"
                data = json.loads(file.read_text())
                data["routes"]["red"].extend(scan(
                    f"===ROUTES===\nVRF:red\n{kind} {target} proto static metric 10\n"
                )["routes"]["red"])
                file.write_text(json.dumps(data))
                r = fabric.trace("10.1.1.10", target, "red")
                self.assertIn("border_route_rejected", warning_codes(r))
                if i == 1:
                    self.assertEqual(hop_devices(r)[4], "border-02")
                else:
                    self.assertFalse(r["egress_resolved"])
                    self.assertNotIn("path", r)
            unaffected = fabric.trace("10.1.1.10", "198.51.100.11", "red")
            self.assertEqual(hop_devices(unaffected)[4], ["border-01", "border-02"])

    def test_explicit_egress_does_not_fall_back_to_another_border(self):
        target = "198.51.100.10"
        with Fabric() as f:
            src = f.read("leaf-01")
            src["routes"]["red"].append(dict(prefix=target + "/32", nexthop="10.0.0.32",
                                              interface="vlan4001_l3", protocol="bgp"))
            f.write("leaf-01", src)
            result = f.trace("10.1.1.10", target, "red")
            self.assertTrue(result["egress_resolved"])
            self.assertEqual(hop_devices(result)[4], "border-02")
            src["routes"]["red"][-1]["nexthop"] = "10.0.0.31"
            f.write("leaf-01", src)
            links = [e for e in LINKS if not (e[0] == "border-01" and e[2].startswith("sspine-"))]
            (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(lldp_text(links))
            result = f.trace("10.1.1.10", target, "red")
            self.assertFalse(result["egress_resolved"])
            self.assertNotIn("border-02", str(hop_devices(result)))
            self.assertTrue(warning_codes(result))

    def test_default_to_a_single_border_must_not_jump_to_its_sibling(self):
        with Fabric() as f:
            for leaf in LEAVES:
                data = f.read(leaf)
                data["routes"]["red"][1] = dict(prefix="0.0.0.0/0", nexthop="10.0.0.31",
                                                   protocol="bgp", interface="vlan4001_l3")
                f.write(leaf, data)
            target = "198.51.100.10"
            self.assertEqual(hop_devices(f.trace("10.1.1.10", target, "red"))[4], "border-01")
            border = f.read("border-01")
            border["routes"]["red"].pop(0)
            for reject in (False, True):
                if reject:
                    border["routes"]["red"].append(dict(prefix="0.0.0.0/0", nexthop="blackhole"))
                f.write("border-01", border)
                trace = f.trace("10.1.1.10", target, "red")
                self.assertFalse(trace["egress_resolved"])
                self.assertIn("source_next_hop_unresolved", warning_codes(trace))
                self.assertNotIn("border-02", str(hop_devices(trace)))

    def test_an_exit_whose_firewall_lldp_does_not_show_is_still_an_exit(self):
        """The default route of the leaf names two borders. The path had one of them, and no word of the other."""
        with Fabric() as f:
            (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(
                lldp_text([link for link in LINKS if link[:2] != ("border-01", "swp10")]))
            result = f.trace("10.1.1.10", "198.51.100.10", "red")
            self.assertEqual((hop_devices(result)[-3], warning_codes(result)), (["border-01", "border-02"], []))
            # And into another VRF behind the firewall: both on the way out, and both on the way back
            f.move_leaf_02_to_blue()
            for border in ("border-01", "border-02"):
                f.change(border, blue=dict(ecmp("10.0.0.2"), prefix="10.1.2.0/24"))
            result = f.trace("10.1.1.10", "10.1.2.10", "red", "blue")
            gateway = hop_devices(result).index("External Gateway")
            self.assertEqual((hop_devices(result)[gateway - 1], hop_devices(result)[gateway + 1]),
                             (["border-01", "border-02"], ["border-01", "border-02"]), result)
            # Its own route decides whether it is one
            f.change("border-01", red=("0.0.0.0/0", None))
            result = f.trace("10.1.1.10", "198.51.100.10", "red")
            self.assertEqual((hop_devices(result)[-3], warning_codes(result)), ("border-02", ["border_route_rejected"]))

    def test_a_firewall_at_a_port_of_the_leaf_itself_needs_no_lldp(self):
        """The leaf of the host is the exit then. It was an error, "no active LLDP attachment", and only for the hosts of this leaf."""
        for state, next_hop, said in (("REACHABLE", "203.0.113.1", []), ("FAILED", "203.0.113.1", None), ("PERMANENT", "169.254.0.1", [
                "Not every branch is shown: leaf-03 sends it out of swp20, where LLDP shows no neighbor."])):
            with self.subTest(state, next_hop=next_hop), Fabric() as f:
                f.change("leaf-03", red={"prefix": "0.0.0.0/0", "nexthop": next_hop, "interface": "swp20", "protocol": "bgp", "metric": "20"})
                leaf = f.read("leaf-03")
                leaf["arp"].append({"ip": next_hop, "mac": "00:09:0f:09:00:01", "interface": "swp20", "vrf": "red", "state": state})
                f.write("leaf-03", leaf)
                result = f.trace("10.1.3.10", "198.51.100.10", "red")
                if said is not None:
                    self.assertEqual((hop_devices(result)[:2], result.get("error"), [row["message"] for row in result["warnings"]]), (["10.1.3.10", "leaf-03"], None, said))
                else:
                    self.assertEqual(result["error"], "The selected source exit has no active LLDP attachment.")
                    self.assertEqual(result["warnings"][-1]["message"], "The tables lead no further: leaf-03 gets no answer from 203.0.113.1.")

    def test_a_firewall_at_a_port_of_the_border_needs_no_lldp(self):
        """Only one behind a VLAN was an exit. The border was missing and had "no usable route", or the trace had none at all."""
        for hidden in (("border-01",), ("border-01", "border-02")):
            for port in ("swp10", "swp10.100"):
                with self.subTest(hidden, port=port), Fabric() as f:
                    (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(
                        lldp_text([link for link in LINKS if not ("fw-01" in link and (link[0] in hidden or link[2] in hidden))]))
                    def neighbor(border, firewall, state):
                        tables = f.read(border)
                        tables["arp"] = [row for row in tables["arp"] if row["ip"] != firewall] + [
                            {"ip": firewall, "mac": "00:09:0f:09:00:01", "interface": port, "vrf": "red", "state": state}]
                        f.write(border, tables)
                    for border, firewall in (("border-01", "203.0.113.1"), ("border-02", "203.0.113.5")):
                        f.change(border, red={"prefix": "0.0.0.0/0", "nexthop": firewall, "interface": port, "protocol": "bgp", "metric": "20"})
                        neighbor(border, firewall, "REACHABLE")
                    result = f.trace("10.1.1.10", "198.51.100.10", "red")
                    self.assertEqual((hop_devices(result)[-3], warning_codes(result)), (["border-01", "border-02"], []))
                    # The port has lost it
                    neighbor("border-01", "203.0.113.1", "FAILED")
                    result = f.trace("10.1.1.10", "198.51.100.10", "red")
                    self.assertEqual((hop_devices(result)[-3], [(row["code"], row["message"]) for row in result["warnings"]]), (
                        "border-02", [("branch_not_followed", "Not every branch is shown: border-01 gets no answer from 203.0.113.1.")]))

    def test_a_port_that_delivers_nothing_to_the_host_is_named(self):
        """The switch had shut it, or it had lost the VLAN: the tables still name the host, and the path was whole."""
        with Fabric() as f:
            leaf = f.read("leaf-02")
            leaf["bonds"] = {"bond_srv": ["swp1"]}
            leaf["mac"] = [{"mac": leaf["arp"][0]["mac"], "interface": "bond_srv", "vlan": "20"}]
            f.write("leaf-02", leaf)
            results = f.tables_dir.parent
            for store, part, text, told in (
                    ("open-port-shut", "port swp1", "swp1 was shut by the switch: BPDU guard", True),
                    ("open-vlan-missing", "vlan-missing bond_srv", "bond_srv: VLANs 20, 31 of its configuration are not on the port", True),
                    ("open-vlan-missing", "vlan-missing bond_srv", "bond_srv: VLAN 30 of its configuration is not on the port", False),
                    ("open-port-shut", "port swp11", "swp11 was shut by the switch: BPDU guard", False)):
                for now in ("critical", None):
                    with self.subTest(text, now=now):
                        (results / (store + ".json")).write_text(json.dumps(
                            {"hosts": {"leaf-01": {}, "leaf-02": {part: {"severity": "critical", "text": text, "now": now}}}}))
                        for source, target in (("10.1.1.10", "10.1.2.10"), ("10.1.2.10", "8.8.8.8")):
                            self.assertEqual(
                                [w["message"] for w in f.trace(source, target, "red")["warnings"]],
                                [f"An endpoint is behind a port with a problem: 10.1.2.10 on leaf-02, {text}."] if told and now else [])
                        # Nobody writes the file any more when its analysis is switched off
                        os.utime(results / (store + ".json"), (1_790_000_000, 1_790_000_000))
                        self.assertEqual(f.trace("10.1.1.10", "10.1.2.10", "red")["warnings"], [])
                (results / (store + ".json")).write_text('{"hosts": []}')
            self.assertEqual(warning_codes(f.trace("10.1.1.10", "10.1.2.10", "red")), [])

    def test_active_direct_link_wins_over_parallel_spines(self):
        with Fabric() as f:
            src = f.read("leaf-01")
            src["routes"]["red"].append(dict(prefix="10.1.2.10/32", nexthop="10.0.0.2",
                                              interface="swp49", protocol="bgp"))
            f.write("leaf-01", src)
            cable = ("leaf-01", "swp49", "leaf-02", "swp50")
            lldp = Path(f.env["WEB_ROOT"]) / "lldp_results.ini"
            for links in (LINKS + [cable], [cable], []):
                lldp.write_text(lldp_text(links))
                result = f.trace("10.1.1.10", "10.1.2.10", "red")
                self.assertEqual(hop_devices(result), ["10.1.1.10", "leaf-01", "leaf-02", "10.1.2.10"])
                self.assertEqual("topology_path_incomplete" in warning_codes(result), not links)

    def test_mlag_peer_is_not_a_transit_layer(self):
        with Fabric() as fabric:
            # The border uses swp5/swp6 rather than the leaves' swp51/swp52.
            border = fabric.read("border-01")
            for route in border["routes"]["default"]:
                for member, port in zip(route["ecmp_nexthops"], ("swp5", "swp6")):
                    member["interface"] = port
            fabric.write("border-01", border)
            result = fabric.trace("10.0.0.31", "10.0.0.1")
        self.assertNotIn("error", result)
        self.assertEqual(result["source_device"], "border-01")
        for hop in result["path"]:
            self.assertNotIn("border-02", hop.get("devices") or [])

    def test_an_equal_cost_exit_without_lldp_is_named(self):
        with Fabric() as f:
            self.assertEqual(warning_codes(f.trace("10.1.1.10", "10.1.2.10", "red")), [])
            # The link works, LLDP on it does not.
            (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(
                lldp_text([link for link in LINKS if link[:2] != ("leaf-01", "swp51")]))
            for source, destination, leaf in (("10.1.1.10", "10.1.2.10", "leaf-01"),
                                              ("10.1.2.10", "10.1.1.10", "leaf-02")):
                result = f.trace(source, destination, "red")
                self.assertEqual(hop_devices(result)[2], "spine-02")
                self.assertFalse(result["data_quality"]["complete"])
                warning, = result["warnings"]
                self.assertEqual((warning["code"], warning["device"], warning["ports"]),
                                 ("equal_cost_exit_unresolved", leaf, ["swp51"]))

    def test_two_borders_on_separate_super_spines_keep_both_paths(self):
        split = [link for link in LINKS
                 if not (link[0].startswith("border-") and link[2].startswith("sspine-")
                         and link[0][-1] != link[2][-1])]
        with Fabric() as fabric:
            path = Path(fabric.env["WEB_ROOT"]) / "lldp_results.ini"
            path.write_text(lldp_text(split))
            ext = fabric.trace("10.1.1.10", "8.8.8.8", "red")
            self.assertTrue(ext["egress_resolved"])
            self.assertEqual(warning_codes(ext), [])
            cores = ["sspine-01", "sspine-02"]
            borders = ["border-01", "border-02"]
            self.assertEqual(hop_devices(ext)[3:5], [cores, borders])
            self.assertEqual(ext["path"][3]["links_up"], 6)

            leaf = fabric.tables_dir / "leaf-02.json"
            data = json.loads(leaf.read_text())
            data["arp"][0]["vrf"] = "green"
            data["routes"]["green"] = data["routes"]["red"][:1]
            data["routes"]["red"] = data["routes"]["red"][1:]
            leaf.write_text(json.dumps(data))
            fabric.route_via_borders()
            for border in borders:
                router = fabric.read(border)
                router["routes"]["green"] = [dict(ecmp("10.0.0.2"), prefix="10.1.2.0/24")]
                fabric.write(border, router)
                fabric.set_exits(border, "leaf-02", "swp5" if border == "border-01" else "swp6")
            inter = fabric.trace("10.1.1.10", "10.1.2.10", "red", "green")
            self.assertEqual(hop_devices(inter)[3:8], [cores, borders, "External Gateway", borders, cores])
            self.assertEqual(warning_codes(inter), [])

            # One exit is now directly attached. The two paths cannot share
            # a layer without inventing a link.
            path.write_text(lldp_text(split + [("leaf-01", "swp9", "border-02", "swp9")]))
            # A new physical link alone does not change the underlay route.
            self.assertEqual(hop_devices(fabric.trace("10.1.1.10", "8.8.8.8", "red"))[4], borders)
            fabric.set_exits("leaf-01", "border-02", "swp9")
            direct = fabric.trace("10.1.1.10", "8.8.8.8", "red")
            self.assertFalse(direct["egress_resolved"])
            self.assertIn("topology_path_incomplete", warning_codes(direct))
            self.assertEqual(hop_devices(direct)[2], "border-02")

    def test_inter_vrf_ingress_requires_an_independent_forwarding_route(self):
        target = "10.1.2.10"
        with Fabric() as f:
            f.route_via_borders()
            data = f.read("leaf-02")
            data["arp"][0]["vrf"] = "blue"
            data["routes"]["blue"] = [data["routes"]["red"].pop(0)]
            f.write("leaf-02", data)

            def trace():
                return f.trace("10.1.1.10", target, "red", "blue")

            self.assertIn("border_ingress_unresolved", warning_codes(trace()))
            for border in ("border-01", "border-02"):
                router = f.read(border)
                router["routes"]["blue"] = [dict(ecmp("10.0.0.2"), prefix="10.1.2.0/24")]
                f.write(border, router)
            self.assertTrue(trace()["egress_resolved"])
            for border in ("border-01", "border-02"):
                router = f.read(border)
                router["routes"]["blue"].append(dict(prefix=target + "/32", nexthop="blackhole"))
                f.write(border, router)
                result = trace()
                self.assertIn("border_ingress_unresolved", warning_codes(result))
                if border == "border-01":
                    self.assertEqual(hop_devices(result)[4:7], [
                        ["border-01", "border-02"], "External Gateway", "border-02"])
                else:
                    self.assertFalse(result["egress_resolved"])
                    self.assertNotIn("path", result)

    def test_blackhole_preserves_local_endpoint_vrfs_for_return_trace(self):
        with Fabric() as f:
            src, dst = "10.1.1.10", "10.1.2.10"
            leaf = f.read("leaf-01")
            leaf["routes"]["red"].append(dict(prefix=dst + "/32", type="blackhole"))
            f.write("leaf-01", leaf)
            result = f.trace(src, dst, "red", "blue")
            self.assertIn("No usable route", result["error"])
            self.assertIn("destination_vrf_corrected", warning_codes(result))
            self.assertEqual(result["resolved_endpoints"], dict(source_ip=src, destination=dst,
                                                               source_vrf="red", destination_vrf="red"))

    def test_auto_correct_destination_vrf_only_for_one_alternative(self):
        with Fabric() as f:
            target = "10.1.2.10"
            original = f.read("leaf-02")
            f.route_via_borders()
            for border in ("border-01", "border-02"):
                router = f.read(border)
                for vrf, vtep in (("blue", "10.0.0.2"), ("green", "10.0.0.3")):
                    router["routes"][vrf] = [dict(ecmp(vtep), prefix="10.1.2.0/24")]
                f.write(border, router)
            for name, vrf in (("leaf-02", "blue"), ("leaf-03", "green")):
                data = f.read(name)
                data["routes"][vrf] = original["routes"]["red"]
                data["arp"] = [dict(original["arp"][0], vrf=vrf)]
                data["routes"]["red"].pop(0)
                f.write(name, data)
                result = f.trace("10.1.1.10", target, "red", "red")
                if vrf == "blue":
                    self.assertIn("destination_vrf_corrected", warning_codes(result))
                    self.assertEqual(result["dest_device"], "leaf-02")
                else:
                    self.assertEqual(result["candidate_vrfs"], ["blue", "green"])
                    self.assertNotIn("resolved_endpoints", result)
                    self.assertNotIn("path", result)
            explicit = f.trace("10.1.1.10", target, "red", "green")
            self.assertEqual(explicit["dest_device"], "leaf-03")

    def test_hostname_trace_prefers_exact_loopback_over_an_overlapping_tenant_subnet(self):
        target = "10.1.2.10"
        with Fabric() as f:
            src = f.read("leaf-01")
            src["routes"]["red"].append(dict(prefix=target + "/32", nexthop="10.0.0.2",
                                              interface="vlan4001_l3", protocol="bgp"))
            f.write("leaf-01", src)
            overlap = f.read("leaf-03")
            overlap["routes"]["red"].append(dict(prefix="10.0.0.0/24", protocol="kernel"))
            f.write("leaf-03", overlap)
            result = f.run("trace_path", target, "red", "leaf-01")
            self.assertEqual(hop_devices(result), ["leaf-01", "leaf-02"])
            self.assertTrue(result["path"][-1]["is_destination"])
            self.assertEqual(f.trace("10.1.1.10", target, "red")["dest_device"], "leaf-02")
            overlap["loopbacks"].append("10.0.0.2")
            f.write("leaf-03", overlap)
            self.assertEqual(hop_devices(f.run("trace_path", target, "red", "leaf-01")), ["leaf-01"])

    def test_loopback_resolves_to_its_owner_not_to_an_evpn_neighbor_entry(self):
        with Fabric() as fabric:
            result = fabric.trace("10.0.0.1", "10.0.0.2")
        self.assertNotIn("error", result)
        self.assertEqual(result["source_device"], "leaf-01")
        self.assertEqual(result["dest_device"], "leaf-02")
        self.assertEqual(result["vrf"], "default")
        self.assertEqual(hop_devices(result), [
            "10.0.0.1", "leaf-01", ["spine-01", "spine-02"], "leaf-02", "10.0.0.2",
        ])

    def test_shared_loopback_cannot_pick_an_arbitrary_endpoint(self):
        with Fabric() as f:
            for other in ("leaf-01", "leaf-03"):
                shared = f.read(other)
                shared["loopbacks"].append("10.0.0.2")
                f.write(other, shared)
                for src, dst in [("10.0.0.2", "10.0.0.3"), ("10.0.0.3", "10.0.0.2")]:
                    result = f.trace(src, dst, "default")
                    self.assertNotIn("path", result)
                    self.assertIn("ambiguous_loopback", warning_codes(result))
                    self.assertEqual(result["candidate_devices"], sorted(["leaf-02", other]))
                shared["_collection"]["status"] = "stale"
                f.write(other, shared)
                result = f.trace("10.0.0.2", "10.0.0.3", "default")
                self.assertEqual(result["source_device"], "leaf-02")

    def test_loopback_in_a_tenant_vrf_is_reported_not_misplaced(self):
        with Fabric() as fabric:
            result = fabric.trace("10.0.0.1", "10.0.0.2", "red", "red")
        self.assertIn("switch loopback in VRF default", result["error"])

    def test_the_address_of_a_vrf_is_reached_in_that_vrf(self):
        # Many designs give the loopback address of a switch to its VRFs too.
        with Fabric() as f:
            for name, ip in (("leaf-01", "10.0.0.1"), ("leaf-02", "10.0.0.2"), ("leaf-03", "10.7.7.7")):
                node = f.read(name)
                node["vrf_loopbacks"] = {"red": [ip]}
                f.write(name, node)
                for other in LEAVES:
                    if other != name:
                        f.change(other, red=dict(prefix=ip + "/32", nexthop=LOOPBACKS[name],
                                                 interface="vlan4001_l3", protocol="bgp", metric="20"))
            for args in (("10.1.1.10", "10.0.0.2", "red", "red"), ("10.1.1.10", "10.0.0.2", "red"),
                         ("10.0.0.1", "10.0.0.2", "red", "red"), ("10.0.0.1", "10.1.2.10", "red", "red"),
                         ("10.0.0.1", "10.1.2.10", "red")):
                with self.subTest(args):
                    result = f.trace(*args)
                    self.assertEqual(hop_devices(result), [
                        args[0], "leaf-01", ["spine-01", "spine-02"], "leaf-02", args[1]], result)
                    self.assertEqual((result["vrf"], warning_codes(result)), ("red", []))
            # An address that only the VRF has needs no VRF to be found.
            for args in (("10.7.7.7", "10.1.2.10"), ("10.1.2.10", "10.7.7.7")):
                result = f.trace(*args)
                self.assertEqual({result["source_device"], result["dest_device"]}, {"leaf-02", "leaf-03"}, result)
            # Without a VRF the shared address is still that of lo, the tunnel endpoint.
            self.assertEqual(f.trace("10.0.0.1", "10.0.0.2")["vrf"], "default")
            self.assertIn("switch loopback in VRF default",
                          f.trace("10.0.0.3", "10.0.0.2", "red", "red")["error"])
            self.assertEqual([f.run("find_ip_vrf", ip)["vrfs"] for ip in ("10.0.0.1", "10.7.7.7", "10.0.0.3")],
                             [["red", "default"], ["red"], ["default"]])
            # From one switch on, hop by hop: the owner is the end.
            result = f.run("trace_path", "10.7.7.7", "red", "leaf-01")
            self.assertEqual(hop_devices(result), ["leaf-01", "leaf-03"])
            self.assertTrue(result["path"][-1]["is_destination"])

    def test_an_address_that_two_vrfs_have_needs_a_vrf(self):
        with Fabric() as f:
            node = f.read("leaf-02")
            node["vrf_loopbacks"] = {"red": ["10.7.7.7"], "blue": ["10.7.7.7"]}
            f.write("leaf-02", node)
            result = f.trace("10.7.7.7", "10.1.1.10")
            self.assertEqual(result["candidate_vrfs"], ["blue", "red"])
            self.assertEqual(f.trace("10.7.7.7", "10.1.1.10", "red")["source_device"], "leaf-02")

    def test_the_address_of_a_switch_on_a_vlan_or_a_port_is_on_that_switch(self):
        """The gateway of a host was "could not be resolved", and the address of a leaf was on the leaf beside it."""
        with Fabric() as f:
            on = {"leaf-01": ("10.1.2.251", "vlan20"), "leaf-02": ("10.1.2.252", "vlan20"), "leaf-03": ("10.1.3.253", "swp9")}
            for name, (ip, interface) in on.items():
                node = f.read(name)
                node["addresses"] = [{"ip": LOOPBACKS[name], "interface": "lo", "vrf": "default"}, {"ip": ip, "interface": interface, "vrf": "red"},
                                     {"ip": "192.0.2.5" + name[-1], "interface": "eth0", "vrf": "mgmt"}]
                if interface == "vlan20":       # the same VLAN and gateway on two leaves
                    node["addresses"].append({"ip": "10.1.2.254", "interface": "vlan20-v0", "vrf": "red"})
                    node["routes"]["red"] = [r for r in node["routes"]["red"] if r["prefix"] != "10.1.2.0/24"] + [
                        {"prefix": "10.1.2.0/24", "nexthop": "", "interface": "vlan20", "protocol": "kernel", "metric": ""}]
                    # Each has the address of the other as a neighbor
                    other = on["leaf-02" if name == "leaf-01" else "leaf-01"][0]
                    node["arp"].append({"ip": other, "mac": "44:38:39:00:02:5" + other[-1], "interface": "vlan20", "vrf": "red", "state": "REACHABLE"})
                    node["mac"].append({"mac": "44:38:39:00:02:5" + other[-1], "interface": "vxlan48", "vlan": "20", "remote": True, "remote_vtep": "10.0.0." + other[-1]})
                    node["mac"] += [{"mac": arp["mac"], "interface": "swp1", "vlan": arp["interface"][4:]} for arp in node["arp"]
                                    if arp["ip"].endswith(".10") and arp["state"] == "REACHABLE"]
                f.write(name, node)
            # A third switch shares the gateway, and its VRF has lost the network: no matter for a host behind another one
            node = f.read("border-02")
            node["addresses"] = [{"ip": "10.1.2.254", "interface": "vlan20-v0", "vrf": "red"}]
            node["routes"]["red"] = [r for r in node["routes"]["red"] if r["prefix"] not in ("10.1.2.0/24", "0.0.0.0/0")]
            f.write("border-02", node)
            spines = ["spine-01", "spine-02"]
            for source, target, between in (
                    ("10.1.1.10", "10.1.2.251", ["leaf-01"]), ("10.1.1.10", "10.1.2.252", ["leaf-01", spines, "leaf-02"]),
                    ("10.1.1.10", "10.1.2.254", ["leaf-01"]), ("10.1.2.10", "10.1.2.254", ["leaf-02"]),
                    ("10.1.1.10", "10.1.3.253", ["leaf-01", spines, "leaf-03"]), ("10.1.3.253", "10.1.1.10", ["leaf-03", spines, "leaf-01"]),
                    ("10.1.2.252", "10.1.1.10", ["leaf-02", spines, "leaf-01"]), ("10.1.3.10", "10.1.2.254", ["leaf-03", spines, "leaf-02"])):
                for vrf in ("red", ""):
                    with self.subTest(source=source, target=target, vrf=vrf):
                        result = f.trace(source, target, vrf)
                        self.assertEqual(hop_devices(result), [source, *between, target], result)
                        self.assertEqual(warning_codes(result), [])
            # The leaf of the host was not read in the last scan: its gateway is still there, and not on another leaf.
            # The same virtual MAC in another VLAN, behind another tunnel, is no second way
            node = f.read("leaf-01")
            node["mac"].append({"mac": "44:38:39:00:02:52", "interface": "vxlan48", "vlan": "", "remote": True, "remote_vtep": "10.0.0.3"})
            f.write("leaf-01", node)
            self.assertEqual(warning_codes(f.trace("10.1.1.10", "10.1.2.252", "red")), [])
            f.write("leaf-01", {**node, "_collection": {"status": "stale"}})
            for target, between in (("10.1.2.254", ["leaf-01"]), ("10.1.2.251", ["leaf-01"])):
                result = f.trace("10.1.1.10", target, "red")
                self.assertEqual(hop_devices(result), ["10.1.1.10", *between, target])
                self.assertNotIn("stale_endpoint_conflict", warning_codes(result))
            # Nor when the gateway is the source: it began at the one that had been read
            self.assertEqual(hop_devices(f.trace("10.1.2.254", "10.1.1.10", "red")), ["10.1.2.254", "leaf-01", "10.1.1.10"])
            f.write("leaf-01", node)
            # From one switch on, as Ask-AI asks
            for target, way in (("10.1.2.252", ["leaf-01", "leaf-02"]), ("10.1.2.251", ["leaf-01"]), ("10.1.2.254", ["leaf-01"])):
                result = f.run("trace_path", target, "red", "leaf-01")
                self.assertEqual((hop_devices(result), result["path"][-1].get("is_destination")), (way, True), result)
            # The fabric is no way to the management port, and an address in two VRFs needs one
            self.assertIn("not found in any device", f.trace("192.0.2.52", "10.1.1.10")["error"])
            node = f.read("leaf-03")
            node["addresses"].append({"ip": "10.1.2.252", "interface": "vlan99", "vrf": "blue"})
            f.write("leaf-03", node)
            self.assertEqual(f.trace("10.1.2.252", "10.1.1.10")["candidate_vrfs"], ["blue", "red"])
            self.assertEqual(f.trace("10.1.2.252", "10.1.1.10", "red")["source_device"], "leaf-02")
            self.assertEqual(f.run("find_ip_vrf", "10.1.2.252")["vrfs"], ["blue", "red"])

    def test_the_addresses_of_an_mlag_pair_are_reached_over_the_peerlink(self):
        """Both switches of a pair answer for the gateway, and a frame for the other one does not climb to a spine."""
        pair = ("border-01", "border-02")
        with Fabric() as f:
            for index, name in enumerate(pair):
                node, other = f.read(name), 1 - index
                node["bonds"]["bond_srv"] = ["swp7"]
                node["routes"]["red"].append({"prefix": "10.5.0.0/24", "nexthop": "", "interface": "vlan30", "protocol": "kernel", "metric": ""})
                node["addresses"] = [{"ip": "10.5.0.%d" % (2 + index), "interface": "vlan30", "vrf": "red"},
                                     {"ip": "10.5.0.1", "interface": "vlan30-v0", "vrf": "red"}]
                # A server on both, one on border-02 alone, and the other switch itself
                seen = (("10.5.0.10", "00:00:00:00:05:10", "bond_srv"), ("10.5.0.11", "00:00:00:00:05:11", "swp9" if index else "peerlink"),
                        ("10.5.0.%d" % (2 + other), "44:38:39:00:05:0%d" % (2 + other), "peerlink"))
                for ip, mac, port in seen:
                    node["arp"].append({"ip": ip, "mac": mac, "interface": "vlan30", "vrf": "red", "state": "REACHABLE"})
                    node["mac"].append({"mac": mac, "interface": port, "vlan": "30"})
                f.write(name, node)
            for source, target, between in (("10.5.0.10", "10.5.0.1", [list(pair)]), ("10.5.0.11", "10.5.0.1", ["border-02"]),
                                            ("10.5.0.11", "10.5.0.2", ["border-02", "border-01"]), ("10.5.0.3", "10.5.0.2", ["border-02", "border-01"])):
                with self.subTest(source=source, target=target):
                    result = f.trace(source, target, "red")
                    self.assertEqual((hop_devices(result), warning_codes(result)), ([source, *between, target], []), result)

    def test_a_tenant_host_that_shares_an_address_with_a_loopback_is_found(self):
        # Overlapping address space: 10.0.0.2 is leaf-02's loopback in the
        # default VRF and also a host behind leaf-01 in a tenant VRF.
        with Fabric() as fabric:
            path = fabric.tables_dir / "leaf-01.json"
            data = json.loads(path.read_text())
            data["routes"]["blue"] = [
                {"prefix": "10.0.0.0/24", "nexthop": "", "interface": "vlan70",
                 "protocol": "kernel", "metric": ""},
                dict(ecmp("10.0.0.31", "10.0.0.32"), prefix="0.0.0.0/0"),
            ]
            data["arp"].append({"ip": "10.0.0.2", "mac": "00:00:00:00:07:02",
                                "interface": "vlan70", "vrf": "blue", "state": "REACHABLE"})
            path.write_text(json.dumps(data))
            vrfs = fabric.run("find_ip_vrf", "10.0.0.2")["vrfs"]
            tenant = fabric.trace("10.0.0.2", "8.8.8.8", "blue")
            underlay = fabric.trace("10.0.0.2", "10.0.0.3")
        self.assertEqual(sorted(vrfs), ["blue", "default"])
        self.assertEqual(tenant.get("source_device"), "leaf-01", tenant)
        # Without a VRF it is still the loopback of its owner.
        self.assertEqual(underlay["source_device"], "leaf-02")

    def test_unknown_source_is_not_found_through_a_default_route(self):
        with Fabric() as fabric:
            result = fabric.trace("172.31.1.1", "8.8.8.8")
        self.assertIn("not found in any device", result["error"])

    def test_a_hostname_spelled_differently_in_lldp_is_the_same_switch(self):
        # LLDP said SPINE-01, the scan wrote spine-01.json: the spine was
        # first taken for a host and then dropped from the path.
        with Fabric() as fabric:
            lldp = fabric.env["WEB_ROOT"] + "/lldp_results.ini"
            text = Path(lldp).read_text(encoding="utf-8")
            Path(lldp).write_text(
                text.replace("spine-01", "SPINE-01").replace("sspine-02", "SSpine-02"),
                encoding="utf-8")
            result = fabric.trace("10.1.1.10", "8.8.8.8", "red")
        self.assertNotIn("error", result)
        self.assertEqual(warning_codes(result), [])
        self.assertEqual(hop_devices(result), [
            "10.1.1.10", "leaf-01", ["spine-01", "spine-02"],
            ["sspine-01", "sspine-02"], ["border-01", "border-02"],
            "External Network", "8.8.8.8",
        ])

    def test_conflicting_port_claims_are_excluded_without_losing_other_spines(self):
        original = "swp1 Pass leaf-01 swp51 leaf-01 swp51 UP"
        for replacement in (
            "swp1 Fail leaf-01 swp51 leaf-03 swp51 UP",
            "swp1 Fail leaf-01 swp51 leaf-03 Unknown UP",
            "swp1 Fail leaf-01 swp51 Ambiguous local=leaf-01:swp51,leaf-03:swp51 UP",
        ):
            with self.subTest(row=replacement), Fabric() as fabric:
                path = Path(fabric.env["WEB_ROOT"]) / "lldp_results.ini"
                path.write_text(lldp_text().replace(original, replacement, 1))
                result = fabric.trace("10.0.0.1", "10.0.0.2")
                self.assertIn("conflicting_lldp_ports", warning_codes(result))
                self.assertEqual(hop_devices(result), [
                    "10.0.0.1", "leaf-01", "spine-02", "leaf-02", "10.0.0.2",
                ])

    def test_a_stale_third_device_does_not_displace_a_reciprocal_pair(self):
        with Fabric() as fabric:
            path = Path(fabric.env["WEB_ROOT"]) / "lldp_results.ini"
            text = lldp_text().replace("swp51 Pass spine-01 swp3 spine-01 swp3 UP",
                                       "swp51 Fail spine-01 swp3 spine-01 swp1 UP")
            path.write_text(text)
            result = fabric.trace("10.0.0.1", "10.0.0.2")
            self.assertIn("conflicting_lldp_ports", warning_codes(result))
            self.assertEqual(hop_devices(result)[2], ["spine-01", "spine-02"])
            stale = fabric.trace("10.0.0.3", "10.0.0.2")
            self.assertEqual(hop_devices(stale)[2], "spine-02")

    def test_remote_down_without_a_neighbor_disables_only_its_own_link(self):
        original = "swp1 Pass leaf-01 swp51 leaf-01 swp51 UP"
        down = "swp1 Fail leaf-01 swp51 None None DOWN"
        with Fabric() as fabric:
            path = Path(fabric.env["WEB_ROOT"]) / "lldp_results.ini"
            text = lldp_text().replace(original, down, 1)
            path.write_text(text)
            result = fabric.trace("10.0.0.1", "10.0.0.2")
            self.assertEqual(result["data_quality"]["lldp"]["down_links"], 1)
            self.assertEqual(hop_devices(result)[2], "spine-02")
            # Add a second live uplink to the affected spine.
            text = text.replace(down, down + "\nswp4 Pass leaf-01 swp54 leaf-01 swp54 UP", 1)
            path.write_text(text)
            source = fabric.read("leaf-01")
            for route in source["routes"]["default"]:
                route["ecmp_nexthops"].append({"ip": "169.254.0.1", "interface": "swp54"})
            fabric.write("leaf-01", source)
            result = fabric.trace("10.0.0.1", "10.0.0.2")
            hop = result["path"][2]
            self.assertEqual(hop["devices"], ["spine-01", "spine-02"])
            self.assertEqual((hop["links_up"], hop["links_down"]), (4, 1))

    def test_short_lldp_uses_only_unique_scan_names_and_exact_names_win(self):
        with Fabric() as fabric:
            for name in SWITCHES:
                (fabric.tables_dir / (name + ".json")).rename(
                    fabric.tables_dir / (name + ".east.example.json"))
            result = fabric.trace("10.0.0.1", "10.0.0.2")
            self.assertEqual(hop_devices(result)[2],
                             ["spine-01.east.example", "spine-02.east.example"])
            for name in ("spine-01.west.example", "spine-01"):
                (fabric.tables_dir / (name + ".json")).write_text("{}")
                result = fabric.trace("10.0.0.1", "10.0.0.2")
                # Now "spine-01" of LLDP can be either, or is one without tables
                self.assertEqual(hop_devices(result)[2], ["spine-01", "spine-02.east.example"])
                self.assertIn("switch_not_read", warning_codes(result))

    def test_spine_without_a_core_link_is_not_a_cross_pod_option(self):
        with Fabric() as fabric:
            fabric.set_exits("spine-01", "leaf-02", "swp31")
            fabric.set_exits("spine-02", "leaf-01", "swp31")
            fabric.set_exits("spine-02", "leaf-02", "swp1")
            path = Path(fabric.env["WEB_ROOT"]) / "lldp_results.ini"
            path.write_text(lldp_text([
                ("leaf-01", "swp51", "spine-01", "swp1"),
                ("leaf-01", "swp52", "sspine-02", "swp1"),  # stranded
                ("leaf-02", "swp51", "spine-02", "swp1"),
                ("spine-01", "swp31", "sspine-01", "swp1"),
                ("spine-02", "swp31", "sspine-01", "swp2"),
            ]))
            expected = ["10.0.0.1", "leaf-01", "spine-01", "sspine-01",
                        "spine-02", "leaf-02", "10.0.0.2"]
            for order in (expected, expected[::-1]):
                result = fabric.trace(order[0], order[-1])
                self.assertEqual(hop_devices(result), order)

    def test_host_facing_leaf_between_spines_is_transit_without_a_core_claim(self):
        links = [link for link in LINKS if (link[0], link[2]) not in (
            ("leaf-01", "spine-02"), ("leaf-02", "spine-01"))]
        with Fabric() as fabric:
            fabric.set_exits("spine-01", "leaf-02", "swp3", "swp31", "swp32")
            path = Path(fabric.env["WEB_ROOT"]) / "lldp_results.ini"
            for cores in (True, False):
                path.write_text(lldp_text([link for link in links if cores or not link[2].startswith("sspine-")]))
                result = fabric.trace("10.1.1.10", "10.1.2.10", "red")
                self.assertIn("transit_role_uncertain", warning_codes(result))
                hop = result["path"][3]
                self.assertIn("leaf-03", hop.get("devices") or [hop["device"]])
                self.assertIsNone(hop["tier"])
                self.assertIn("Transit", hop.get("label", hop["device"]))
            path.write_text(lldp_text([link for link in links if link[0] != "leaf-03"]))
            result = fabric.trace("10.1.1.10", "10.1.2.10", "red")
            self.assertEqual(result["path"][3]["tier"], 2)
            self.assertNotIn("transit_role_uncertain", warning_codes(result))

    def test_same_pod_trace_is_unchanged(self):
        with Fabric() as fabric:
            result = fabric.trace("10.1.1.10", "10.1.2.10", "red", "red")
        self.assertNotIn("error", result)
        self.assertEqual(hop_devices(result), [
            "10.1.1.10", "leaf-01", ["spine-01", "spine-02"], "leaf-02", "10.1.2.10",
        ])

    BLUE = dict(prefix="10.1.2.0/24", nexthop="10.0.0.2", interface="vlan4002_l3", protocol="bgp", metric="20")

    def test_leaked_route_is_followed_inside_the_fabric(self):
        """Its next hop stays in the VRF it comes from. No firewall sees the packet."""
        src, dst, net, overlay = "10.1.1.10", "10.1.2.10", "10.1.2.0/24", self.BLUE
        spines, cores, borders = [[f"{name}-01", f"{name}-02"] for name in ("spine", "sspine", "border")]
        with Fabric() as f:
            def trace(target=dst):
                result = f.trace(src, target, "red", "blue")
                self.assertEqual(result["vrf"], "red -> blue")
                self.assertEqual(result["path"][1]["vrf"], "red")
                return result

            f.move_leaf_02_to_blue("leaf-01", *borders)
            for name in ["leaf-01"] + borders:
                f.change(name, blue=overlay)

            outside = [src, "leaf-01", spines, cores, borders, "External Gateway",
                       borders, cores, spines, "leaf-02", dst]
            for route in (dict(overlay, prefix="10.0.0.0/8"),        # leaked, but not the winner
                          dict(ecmp("10.9.9.4", interface="vlan2000"), prefix=net)):
                for name in borders:
                    f.change(name, red=route)
                result = trace()
                self.assertEqual(hop_devices(result), outside)
                self.assertNotIn("route_leak", result)

            f.change("border-01", red=overlay)
            self.assertEqual(hop_devices(trace()), outside)          # border-02 still asks the firewall
            f.change("border-02", red=dict(ecmp("10.0.0.2", interface="vlan4002_l3"), prefix=net))
            leak = {"from_vrf": "blue", "to_vrf": "red", "prefix": net, "protocol": "bgp"}
            result = trace()
            self.assertEqual(hop_devices(result), outside[:5] + [cores, spines, "leaf-02", dst])
            self.assertEqual([hop.get("vrf") for hop in result["path"]][1:-1], ["red"] * 4 + ["blue"] * 3)
            self.assertEqual((result["route_leak"], warning_codes(result)), (leak, []))

            # Without a default route in red the borders announce the leaked network.
            for name in borders + list(LEAVES):
                f.change(name, red=("0.0.0.0/0", None))
            f.change("leaf-01", red=dict(ecmp("10.0.0.31", "10.0.0.32"), prefix=net))
            self.assertEqual(hop_devices(trace()), outside[:5] + [cores, spines, "leaf-02", dst])

            straight = [src, "leaf-01", spines, "leaf-02", dst]
            f.change("leaf-01", red=overlay)
            result = trace()
            self.assertEqual(hop_devices(result), straight)
            self.assertEqual([hop.get("vrf") for hop in result["path"]][1:-1], ["red", "blue", "blue"])
            self.assertEqual((result["route_leak"], result["inter_vrf"], warning_codes(result)), (leak, False, []))
            by_name = f.run("trace_path", dst, "red", "leaf-01")
            self.assertEqual([(hop["device"], hop["vrf"]) for hop in by_name["path"]],
                             [("leaf-01", "red"), ("leaf-02", "blue")])
            self.assertTrue(by_name["path"][-1]["is_destination"])
            self.assertEqual(by_name["vrf"], "red")

            # A connected network is leaked with its interface, by FRR 10 with the VRF itself.
            f.change("leaf-01", blue=dict(overlay, prefix=dst + "/32"))
            f.change("leaf-01", blue=dict(prefix=net, nexthop="", interface="vlan20", protocol="kernel", metric=""))
            f.host("leaf-01", "10.1.2.11", "vlan20", "blue")
            for interface in ("vlan20", "blue"):
                f.change("leaf-01", red=dict(prefix=net, nexthop="", interface=interface, protocol="bgp", metric="20"))
                result = trace()
                self.assertEqual((hop_devices(result), warning_codes(result)), (straight, []))
                self.assertEqual(hop_devices(trace("10.1.2.11")), [src, "leaf-01", "10.1.2.11"])

    def test_leak_on_the_borders_comes_back_to_the_same_leaf(self):
        with Fabric() as f:
            f.move_leaf_02_to_blue("border-01", "border-02")
            back = dict(self.BLUE, prefix="10.1.9.0/24", nexthop="10.0.0.1")
            for name in ("border-01", "border-02"):
                f.change(name, red=back, blue=back)
            f.change("leaf-01", blue=dict(prefix="10.1.9.0/24", nexthop="", interface="vlan90", protocol="kernel", metric=""))
            f.host("leaf-01", "10.1.9.10", "vlan90", "blue")
            result = f.trace("10.1.1.10", "10.1.9.10", "red", "blue")
            self.assertEqual([hop_devices(result)[i] for i in (1, 4, -2)], ["leaf-01", ["border-01", "border-02"], "leaf-01"])
            self.assertNotIn("External Gateway", hop_devices(result))

    def test_a_leak_is_followed_to_a_switch_that_is_no_border(self):
        """Red has a default route to the firewall, and leaf-03 or leaf-02 announces the leaked network."""
        src, dst, net, spines = "10.1.1.10", "10.1.2.10", "10.1.2.0/24", ["spine-01", "spine-02"]
        with Fabric() as f:
            f.move_leaf_02_to_blue("leaf-03", "border-01", "border-02")
            for name in ("border-01", "border-02"):
                f.change(name, red=(net, None), blue=self.BLUE)
            f.change("leaf-01", red=dict(self.BLUE, nexthop="10.0.0.3", interface="vlan4001_l3"))
            f.change("leaf-03", red=self.BLUE, blue=self.BLUE)
            result = f.trace(src, dst, "red", "blue")
            self.assertEqual(hop_devices(result), [src, "leaf-01", spines, "leaf-03", spines, "leaf-02", dst])
            self.assertEqual((result["path"][3]["label"], result["route_leak"]["prefix"], warning_codes(result)),
                             ("Route Leak", net, []))
            # The leaf of the destination joins the VRFs itself.
            f.change("leaf-01", red=dict(self.BLUE, interface="vlan4001_l3"))
            f.change("leaf-02", red=dict(prefix=net, nexthop="", interface="blue", protocol="bgp", metric="20"))
            result = f.trace(src, dst, "red", "blue")
            self.assertEqual((hop_devices(result), warning_codes(result)), ([src, "leaf-01", spines, "leaf-02", dst], []))

    def test_a_switch_that_leaks_beside_one_that_does_not_is_named(self):
        with Fabric() as f:                              # the source on two leaves, one leaks
            f.move_leaf_02_to_blue("leaf-01", "border-01", "border-02")
            for name in ("border-01", "border-02"):
                f.change(name, red=("10.1.2.0/24", None), blue=self.BLUE)
            for name in ("leaf-01", "leaf-03"):
                f.host(name, "10.1.6.10", "vlan60", "red")
                f.change(name, red=dict(prefix="10.1.6.0/24", nexthop="", interface="vlan60", protocol="kernel", metric=""))
            node = f.read("leaf-03")
            node["arp"][-1]["mac"] = f.read("leaf-01")["arp"][-1]["mac"]
            f.write("leaf-03", node)
            f.change("leaf-03", red=("10.1.2.0/24", None))
            f.change("leaf-01", red=self.BLUE, blue=self.BLUE)
            result = f.trace("10.1.6.10", "10.1.2.10", "red", "blue")
            self.assertIn("route_leak_partial", warning_codes(result))
            self.assertFalse(result["data_quality"]["complete"])
            # The other leaf sends it out at the borders. The one that leaks names leaf-02, which is no exit
            path = hop_devices(result)
            self.assertEqual(path[path.index("External Gateway") - 1], ["border-01", "border-02"])
        with Fabric() as f:                              # one border of two leaks
            f.move_leaf_02_to_blue("border-01", "border-02")
            for name in ("border-01", "border-02"):
                f.change(name, red=("10.1.2.0/24", None), blue=self.BLUE)
            f.change("border-01", red=self.BLUE)
            result = f.trace("10.1.1.10", "10.1.2.10", "red", "blue")
            self.assertIn("External Gateway", hop_devices(result))
            self.assertEqual([(w["code"], w["devices"]) for w in result["warnings"]], [("route_leak_partial", ["border-01"])])

    def two_pods(self, fabric):
        """leaf-01, leaf-03 and border-01 hang on spine-01, leaf-02 and border-02 on spine-02."""
        pods = [("leaf-01", "swp51", "spine-01", "swp1"), ("leaf-03", "swp51", "spine-01", "swp3"),
                ("leaf-02", "swp51", "spine-02", "swp2"), ("leaf-01", "swp1", "srv-01", "eth0"),
                ("leaf-02", "swp1", "srv-02", "eth0"), ("leaf-03", "swp1", "srv-03", "eth0"),
                ("spine-01", "swp31", "sspine-01", "swp1"), ("spine-01", "swp32", "sspine-02", "swp1"),
                ("spine-02", "swp31", "sspine-01", "swp2"), ("spine-02", "swp32", "sspine-02", "swp2"),
                ("border-01", "swp5", "spine-01", "swp21"), ("border-02", "swp5", "spine-02", "swp22")]
        (Path(fabric.env["WEB_ROOT"]) / "lldp_results.ini").write_text(lldp_text(pods))
        for owner, pod, port in (("leaf-01", 1, "swp1"), ("leaf-03", 1, "swp3"), ("border-01", 1, "swp21"),
                                 ("leaf-02", 2, "swp2"), ("border-02", 2, "swp22")):
            for name in LEAVES + ("border-01", "border-02"):
                if name != owner:
                    fabric.set_exits(name, owner, "swp51" if name in LEAVES else "swp5")
            for number in (1, 2):
                fabric.set_exits(f"spine-0{number}", owner, *([port] if pod == number else ["swp31", "swp32"]))
                fabric.set_exits(f"sspine-0{number}", owner, f"swp{pod}")

    def test_a_path_back_starts_at_the_border_that_was_reached(self):
        """One border in each pod: the nearer one has both halves of the path."""
        with Fabric() as f:
            self.two_pods(f)
            f.move_leaf_02_to_blue("border-01", "border-02")
            for name in ("border-01", "border-02"):
                f.change(name, red=self.BLUE, blue=self.BLUE)
            result = f.trace("10.1.1.10", "10.1.2.10", "red", "blue")
            self.assertEqual(hop_devices(result), ["10.1.1.10", "leaf-01", "spine-01", "border-01", "spine-01",
                                                   ["sspine-01", "sspine-02"], "spine-02", "leaf-02", "10.1.2.10"])

    def test_the_farther_switch_of_a_host_is_named(self):
        """A host on two switches: the path shows the nearer one, traffic uses both."""
        with Fabric() as f:
            self.two_pods(f)
            node, other = f.read("leaf-02"), f.read("leaf-03")
            other["arp"].append(dict(node["arp"][0]))
            other["routes"]["red"].append(dict(node["routes"]["red"][0]))
            f.write("leaf-03", other)
            f.change("leaf-01", red=dict(ecmp("10.0.0.2", "10.0.0.3"), prefix="10.1.2.0/24"))
            there = f.trace("10.1.1.10", "10.1.2.10", "red")
            back = f.trace("10.1.2.10", "10.1.1.10", "red")
            self.assertEqual((hop_devices(there)[-2], hop_devices(back)[1]), ("leaf-03", "leaf-03"))
            self.assertEqual([[(w["code"], w["devices"]) for w in result["warnings"]] for result in (there, back)],
                             [[("destination_attachment_omitted", ["leaf-02"])], [("source_attachment_omitted", ["leaf-02"])]])

    def test_a_switch_that_sends_its_own_host_on_is_named(self):
        """leaf-03 has the host at a port of its own, and a host route to the other switch of the host all the same."""
        with Fabric() as f:
            node, other = f.read("leaf-02"), f.read("leaf-03")
            other["arp"].append(dict(node["arp"][0]))
            other["routes"]["red"] += [dict(node["routes"]["red"][0]),
                                       dict(prefix="10.1.2.10", nexthop="10.0.0.2", interface="vlan4001_l3", protocol="bgp")]
            f.write("leaf-03", other)
            f.change("leaf-01", red=dict(ecmp("10.0.0.2", "10.0.0.3"), prefix="10.1.2.0/24"))
            result = f.trace("10.1.1.10", "10.1.2.10", "red")
            self.assertEqual(hop_devices(result)[-2], "leaf-02")
            self.assertEqual([w["message"] for w in result["warnings"]],
                             ["leaf-01 sends this traffic not only to leaf-02, but also to leaf-03, which sends it on to leaf-02."])

    def test_a_leaked_route_keeps_its_own_next_hop(self):
        """Only the /24 is leaked, over leaf-03. The longer route of blue to leaf-02 does not count in red."""
        with Fabric() as f:
            f.move_leaf_02_to_blue("leaf-01", "leaf-03")
            f.change("leaf-01", red=dict(self.BLUE, nexthop="10.0.0.3"), blue=dict(self.BLUE, prefix="10.1.2.10/32"))
            result = f.trace("10.1.1.10", "10.1.2.10", "red", "blue")
            self.assertNotEqual(hop_devices(result)[1:2] if "path" in result else [], ["leaf-02"])
            self.assertIn("vtep_mismatch", warning_codes(result))
            self.assertIn("leaf-01 sends this traffic to leaf-03, not to leaf-02.", [w["message"] for w in result["warnings"]])

    def test_a_vxlan_device_does_not_prove_a_leak(self):
        """The scan lists it in the default VRF; routes of every VRF can use it."""
        with Fabric() as f:
            f.change("leaf-01", red=dict(self.BLUE, interface="vxlan48"))
            node = f.read("leaf-01")
            node["arp"].append({"ip": "10.0.0.2", "mac": "44:38:39:00:00:02", "interface": "vxlan48",
                                "vrf": "default", "state": "NOARP", "extern_learn": True})
            f.write("leaf-01", node)
            last = f.run("trace_path", "10.1.2.10", "red", "leaf-01")["path"][-1]
            self.assertEqual((last["device"], last["vrf"], last.get("is_destination")), ("leaf-02", "red", True))

    def test_only_exits_that_the_whole_path_lacks_are_named(self):
        out = dict(ecmp(), prefix="0.0.0.0/0")
        links = [link for link in LINKS if "border" not in link[0] and "sspine" not in link[2]] + [
            ("border-01", "swp5", "spine-01", "swp21"), ("border-02", "swp5", "spine-02", "swp22"),
            ("border-01", "swp10", "fw-01", "eth1"), ("border-02", "swp10", "fw-01", "eth2")]
        with Fabric() as f:                              # each border on a spine of its own
            (Path(f.env["WEB_ROOT"]) / "lldp_results.ini").write_text(lldp_text(links))
            for name in LEAVES:
                node = f.read(name)
                node["arp"][0]["vrf"] = "default"
                node["routes"]["default"] += [node["routes"].pop("red")[0], dict(out, ecmp_nexthops=[
                    {"ip": "169.254.0.1", "interface": port} for port in ("swp51", "swp52")])]
                f.write(name, node)
            for name, ip, port in (("spine-01", "169.254.0.1", "swp21"), ("spine-02", "169.254.0.1", "swp22"),
                                   ("border-01", "10.9.9.4", "swp10"), ("border-02", "10.9.9.4", "swp10")):
                f.change(name, default=dict(prefix="0.0.0.0/0", nexthop=ip, interface=port, protocol="bgp", metric="20"))
            result = f.trace("10.1.1.10", "8.8.8.8", "default")
            self.assertEqual((hop_devices(result)[2], warning_codes(result)), (["spine-01", "spine-02"], []))
        with Fabric() as f:                              # a spine without the route has its own warning
            f.change("spine-02", default=("10.0.0.2/32", None))
            self.assertEqual(warning_codes(f.trace("10.1.1.10", "10.1.2.10", "red")), ["transit_route_rejected"])


class VrfDetectionTests(unittest.TestCase):
    def vrfs(self, address):
        with Fabric() as fabric:
            return fabric.run("find_ip_vrf", address)["vrfs"]

    def test_default_route_does_not_claim_every_address(self):
        self.assertEqual(self.vrfs("8.8.8.8"), [])

    def test_loopback_is_in_the_default_vrf_only(self):
        self.assertEqual(self.vrfs("10.0.0.1"), ["default"])
        self.assertEqual(self.vrfs("10.0.0.31"), ["default"])

    def test_tenant_endpoint_keeps_its_vrf(self):
        self.assertEqual(self.vrfs("10.1.1.10"), ["red"])


if __name__ == "__main__":
    unittest.main()
