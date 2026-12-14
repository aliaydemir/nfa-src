#!/usr/bin/env python3
"""Tracepath end to end on a small synthetic fabric.

Three leaves under two spines, two super spines above them, and an MLAG border
pair that hangs off the super spines. Servers are routed (no bond), the
firewall sits on a border bond, and the borders face each other over a
peerlink bond.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from test_fabric_scan_tables import RAW, scan

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "html/search-api.sh").read_text(encoding="utf-8")


def heredoc(function):
    start = API.index("\n%s() {\n" % function)
    body = API[start:API.index("\nPYTHON\n}\n", start)]
    return body[body.index("<<'PYTHON'\n") + len("<<'PYTHON'\n"):]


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


def tables():
    data = {}
    for name in SWITCHES:
        underlay = [dict(ecmp("169.254.0.1", interface="swp51"), prefix=ip + "/32")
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
            "timestamp": datetime.now().isoformat(), "complete": True,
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
        return json.loads(result.stdout)

    def trace(self, source, destination, vrf="", dst_vrf=""):
        return self.run("trace_path_ip", source, destination, vrf, dst_vrf)


def hop_devices(result):
    return [hop.get("devices") or hop["device"] for hop in result["path"]]


def warning_codes(result):
    return [warning["code"] for warning in result.get("warnings", [])]


class TracepathResolutionTests(unittest.TestCase):
    def test_publication_mid_read_retries_the_entire_snapshot_including_the_summary(self):
        # A has a route only. B has ARP only. A mix could invent a good path.
        hook = """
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
        for at, count in (("leaf-02.json", 1), ("summary.json", 1), ("summary.json", 10)):
            with self.subTest(at=at, count=count), Fabric() as fabric:
                second = fabric.tables_dir.with_suffix(".next")
                shutil.copytree(fabric.tables_dir, second)
                dst = fabric.tables_dir / "leaf-02.json"
                src = second / "leaf-01.json"
                dst.write_text(json.dumps(dict(tables()["leaf-02"], arp=[])))
                source = tables()["leaf-01"]
                source["routes"]["red"] = source["routes"]["red"][:2]
                src.write_text(json.dumps(source))
                p = subprocess.run([sys.executable, "-", "10.1.1.10", "10.1.2.10", "red", "red"],
                                   input=hook + heredoc("trace_path_ip"), capture_output=True, text=True,
                                   env=dict(fabric.env, SWAP_AT=at, SWAPS=str(count)), check=True)
                result = json.loads(p.stdout)
                self.assertNotIn("path", result)
                if count == 1:
                    self.assertIn("No specific intra-VRF route", result["error"])
                    self.assertEqual(warning_codes(result), [])
                else:
                    self.assertIn("snapshot_changed", warning_codes(result))
                    self.assertFalse(result["data_quality"]["complete"])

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

    def test_mlag_peer_is_not_a_transit_layer(self):
        with Fabric() as fabric:
            result = fabric.trace("10.0.0.31", "10.0.0.1")
        self.assertNotIn("error", result)
        self.assertEqual(result["source_device"], "border-01")
        for hop in result["path"]:
            self.assertNotIn("border-02", hop.get("devices") or [])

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
            inter = fabric.trace("10.1.1.10", "10.1.2.10", "red", "green")
            self.assertEqual(hop_devices(inter)[3:8], [cores, borders, "External Gateway", borders, cores])
            self.assertEqual(warning_codes(inter), [])

            # One exit is now directly attached. The two paths cannot share
            # a layer without inventing a link.
            path.write_text(lldp_text(split + [("leaf-01", "swp9", "border-02", "swp9")]))
            direct = fabric.trace("10.1.1.10", "8.8.8.8", "red")
            self.assertFalse(direct["egress_resolved"])
            self.assertIn("topology_path_incomplete", warning_codes(direct))
            self.assertEqual(hop_devices(direct)[2], "border-02")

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

    def test_loopback_in_a_tenant_vrf_is_reported_not_misplaced(self):
        with Fabric() as fabric:
            result = fabric.trace("10.0.0.1", "10.0.0.2", "red", "red")
        self.assertIn("switch loopback in VRF default", result["error"])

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
                if name == "spine-01.west.example":
                    self.assertEqual(hop_devices(result)[2], "spine-02.east.example")
                else:
                    self.assertEqual(hop_devices(result)[2],
                                     ["spine-01", "spine-02.east.example"])

    def test_spine_without_a_core_link_is_not_a_cross_pod_option(self):
        with Fabric() as fabric:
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
