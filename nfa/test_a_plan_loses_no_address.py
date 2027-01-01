#!/usr/bin/env python3
"""An address plan as an architect writes it: every address is read, or its loss is said.

The most usual workbook has a sheet for each network: Management with Hostname, Mgmt IP, Mask and
Gateway, Loopbacks with Hostname, Loopback0 and ASN. NFA read both, found "no mgmt_ip" for each of
the 24 switches whose address it had read, and generated no devices.yaml. A server written once
beside its three addresses had one, AS 65001.100 was AS 65001 on every switch, a table of subnets
to the right of the servers gave them its gateways, and "No structural issues found" followed.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(SCRIPT_DIR.parent / "html"))

import ai_generate  # noqa: E402
import ai_ipam  # noqa: E402
import ai_p2p  # noqa: E402
import test_inventory_api as inventory  # noqa: E402
from test_a_plan_loses_no_cable import Sheet, parse as parse_workbook  # noqa: E402

LEAFS = ("leaf-01", "leaf-02", "spine-01")


def parse(*sheets):
    return parse_workbook(*sheets, reader=ai_ipam)


def management(plan):
    return {record["hostname"]: record.get("mgmt_ip") for record in plan["fabric"]}


class AddressPlanTests(unittest.TestCase):
    def test_a_sheet_for_each_network(self):
        plan = parse(Sheet("Management", [["Hostname", "Mgmt IP", "Mask", "Gateway"]]
                           + [[name, f"192.0.2.{number}", "255.255.255.0", "192.0.2.254"] for number, name in enumerate((*LEAFS, "gpu-001", "oob-server-1"), 11)]),
                     Sheet("Loopbacks", [["Hostname", "Loopback0", "ASN"]]
                           + [[name, f"198.51.100.{number}/32", str(65000 + number)] for number, name in enumerate(LEAFS, 1)]))
        self.assertEqual(management(plan), {"leaf-01": "192.0.2.11", "leaf-02": "192.0.2.12", "spine-01": "192.0.2.13"})
        self.assertEqual([record["loopback_ip"] for record in plan["fabric"]], ["198.51.100.1", "198.51.100.2", "198.51.100.3"])
        self.assertEqual(plan["warnings"], [])
        generated = ai_generate.ipam_to_devices_yaml(plan)
        self.assertEqual(generated["roles"]["devices"], 3)
        self.assertIn("192.0.2.13: spine-01 @spine", generated["yaml"])
        # A list of interfaces says it as well, without any other sheet; the server is no switch
        plan = parse(Sheet("Interfaces", [["Hostname", "Interface", "IP Address"], ["leaf-01", "eth0", "192.0.2.11"], ["leaf-01", "swp1", "203.0.113.1"],
                                          ["gpu-001", "eth0", "192.0.2.14"]]))
        self.assertEqual(management(plan), {"leaf-01": "192.0.2.11"})
        # Servers do not become switches by a word in their names, and NFA does not sign in to them
        servers = ("mgmt-01", "core-dns-1", "oob-console-01", "edge-proxy-1", "fw-log-01", "access-portal-1", "switch-manager-1", "leaf-collector-01", "tor-server-3",
                   "ntp-core-1", "border-fw-01", "fw2")      # a firewall is no switch that NFA reads
        switches = ("dc1-oob-tor-01", "oob-sw-3", "sspine2.dc.example", "border-01", "R01_LEAF_12", "oob-switch-1", "ams-core-1", "tor-14b", "bw1-sp2", "bl3",
                    "leaf01-r11", "leaf-1-1")
        plan = parse(Sheet("Management", [["Hostname", "Mgmt IP", "BMC IP"]] + [[name, f"192.0.2.{number}", f"198.51.100.{number}"]
                                                                               for number, name in enumerate(servers + switches, 1)]))
        self.assertEqual(tuple(management(plan)), switches)
        # What a sheet with roles says is not replaced
        plan = parse(Sheet("Switches", [["Hostname", "Role", "Mgmt IP"], ["leaf-01", "Leaf", "192.0.2.1"]]),
                     Sheet("OOB", [["Hostname", "OOB IP"], ["leaf-01", "192.0.2.99"]]))
        self.assertEqual(management(plan), {"leaf-01": "192.0.2.1"})

    def test_one_device_by_its_short_name_its_full_one_and_its_label(self):
        switches = Sheet("Switches", [["Device", "Hostname", "Role", "Mgmt IP", "Loopback0"], ["SW-1", "leaf-01", "Leaf", "192.0.2.1", "198.51.100.1"],
                                      ["SW-2", "leaf-02", "Leaf", None, "198.51.100.2"]])
        for names in (("leaf-01.dc.example", "leaf-02.dc.example"), ("SW-1", "SW-2"), ("LEAF-01", "Leaf-02.")):
            with self.subTest(names):
                plan = parse(switches, Sheet("Addresses", [["Hostname", "Interface", "IP Address"]]
                                             + [[name, port, ip] for name, number in zip(names, (1, 2))
                                                for port, ip in (("eth0", f"192.0.2.{number}/24"), ("lo", f"198.51.100.{number}/32"))]))
                self.assertEqual(management(plan), {"leaf-01": "192.0.2.1", "leaf-02": "192.0.2.2"})
                self.assertEqual(ai_generate.ipam_to_devices_yaml(plan)["roles"]["devices"], 2)     # was refused: one address, two names
        # Two sites have a leaf-01 each. A name that fits both is neither
        plan = parse(Sheet("Loopbacks", [["Hostname", "Loopback0", "ASN"], ["leaf-01.a.example", "198.51.100.1", "65001"], ["leaf-01.b.example", "198.51.100.2", "65002"]]),
                     Sheet("Management", [["Hostname", "Mgmt IP"], ["leaf-01.b.example", "192.0.2.2"], ["leaf-01", "192.0.2.3"], ["leaf-1-1", "192.0.2.4"], ["leaf-11", "192.0.2.5"]]))
        self.assertEqual(management(plan), {"leaf-01.a.example": None, "leaf-01.b.example": "192.0.2.2", "leaf-01": "192.0.2.3", "leaf-1-1": "192.0.2.4", "leaf-11": "192.0.2.5"})

    def test_the_words_people_use_for_the_management_address(self):
        for header in ("Mgmt IP", "Management IP Address", "Mgmt Address", "OOB IP Address", "Management IPv4", "eth0", "eth0 IP", "Mgmt IP/Mask"):
            with self.subTest(header):
                plan = parse(Sheet("Switches", [["Hostname", "Role", header, "Loopback0"], ["leaf-01", "Leaf", "192.0.2.1/24", "198.51.100.1"]]))
                self.assertEqual((management(plan), plan["warnings"]), ({"leaf-01": "192.0.2.1"}, []))

    def test_a_name_that_stands_once_beside_its_addresses(self):
        rows = [["Hostname", "Interface", "IP Address"], ["gpu-001", "eth1", "192.0.2.1"], [None, "eth2", "192.0.2.2"], [None, "eth3", "192.0.2.3"]]
        plan = parse(Sheet("Servers", rows, merges=["A2:A4"]))
        self.assertEqual([[a["ip"] for a in host["assignments"]] for host in plan["hosts"]], [["192.0.2.1", "192.0.2.2", "192.0.2.3"]])
        self.assertEqual(plan["warnings"], [])
        # Only blank: nobody can know whose they are, but two rows are gone
        plan = parse(Sheet("Servers", rows))
        self.assertEqual(len(plan["hosts"][0]["assignments"]), 1)
        self.assertIn("sheet 'Servers': 2 row(s) have an IP address and no name beside it", plan["warnings"][0])
        # The same for a role and a VRF
        plan = parse(Sheet("Switches", [["Hostname", "Role", "Mgmt IP"], ["sw-1", "Spine", "192.0.2.1"], ["sw-2", None, "192.0.2.2"]], merges=["B2:B3"]),
                     Sheet("Subnets", [["Name", "Subnet", "VRF"], ["a", "198.51.100.0/25", "red"], ["b", "198.51.100.128/25", None]], merges=["C2:C3"]))
        self.assertEqual([record["role"] for record in plan["fabric"]] + [net["vrf"] for net in plan["subnets"]], ["Spine", "Spine", "red", "red"])

    def test_two_tables_beside_each_other(self):
        servers = [["Hostname", "Interface", "IP Address"], ["gpu-001", "bond0", "192.0.2.1"], ["gpu-002", "bond0", "192.0.2.2"], ["gpu-003", "bond0", "192.0.2.3"]]
        subnets = [["Name", "Subnet", "VLAN", "Gateway"], ["servers", "192.0.2.0/24", "100", "192.0.2.254"], ["storage", "198.51.100.0/24", "200", "198.51.100.254"]]
        plan = parse(Sheet("Plan", [left + [None] + (subnets[number] if number < len(subnets) else []) for number, left in enumerate(servers)]))
        self.assertEqual([host["assignments"] for host in plan["hosts"]],
                         [[{"role_or_interface": "bond0", "ip": f"192.0.2.{number}"}] for number in (1, 2, 3)])
        self.assertEqual([(net["name"], net["vlan"]) for net in plan["subnets"]], [("servers", "100"), ("storage", "200")])
        self.assertEqual(plan["warnings"], [])
        # An empty column inside one table parts nothing
        plan = parse(Sheet("Plan", [["Hostname", "Interface", None, "IP Address", "VLAN"], ["gpu-001", "bond0", None, "192.0.2.1", "100"]]))
        self.assertEqual(plan["hosts"][0]["assignments"], [{"role_or_interface": "bond0", "ip": "192.0.2.1", "vlan": "100"}])

    def test_the_forms_of_an_as_number(self):
        for text, number in (("65001", "65001"), ("65001.100", "4259905636"), ("AS65101", "65101"), ("ASN 65101", "65101"), ("4.200000101E9", "4200000101"),
                             ("65100.0", "65100"), ("0", ""), ("65001-65010", "")):
            with self.subTest(text):
                self.assertEqual(ai_ipam._norm_asn(text), number)
        plan = parse(Sheet("Switches", [["Hostname", "Loopback0", "ASN"], ["leaf-01", "198.51.100.1", "65001-65010"], ["leaf-02", "198.51.100.2", "TBD"]]))
        self.assertEqual(plan["warnings"], ["sheet 'Switches': 1 AS number(s) not read (e.g. '65001-65010')"])

    def test_a_switch_whose_number_touches_the_word(self):
        # 12 of 36 switches came into devices.yaml of a plan without roles
        names = {"r01-tor1": "leaf", "AMS01_TOR_01": "leaf", "core01": "core", "fw1": "firewall", "dc1-core2.example": "core", "leaf01": "leaf", "tor14b": "leaf"}
        plan = parse(Sheet("Switches", [["Hostname", "Mgmt IP", "Loopback0"]] + [[name, f"192.0.2.{number}", f"198.51.100.{number}"]
                                                                               for number, name in enumerate(names, 1)]))
        self.assertEqual({record["hostname"]: ai_generate._map_switch_role(record.get("role"), record["hostname"]) for record in plan["fabric"]}, names)
        self.assertEqual(ai_generate.ipam_to_devices_yaml(plan)["roles"]["devices"], len(names))
        for name in ("hardcore01", "mentor1", "editor2", "factory1", "storage01", "gpu-node-01", "dgx01", "core01-dns", "tor1-console"):
            self.assertIsNone(ai_generate._map_switch_role("", name), name)
        self.assertIsNone(ai_generate._map_switch_role("Storage", "core01"))        # its role is written

    def test_a_role_that_is_not_known_yet(self):
        plan = parse(Sheet("Switches", [["Hostname", "Role", "Mgmt IP"]] + [[f"leaf-{number:02d}", role, f"192.0.2.{number}"]
                                                                           for number, role in enumerate(("TBD", "N/A", "-", "none", "#N/A", "Leaf"), 1)]))
        self.assertEqual([record.get("role") for record in plan["fabric"]], [None, None, None, None, None, "Leaf"])
        self.assertEqual(ai_generate.ipam_to_devices_yaml(plan)["yaml"].count("@leaf"), 6)
        # A formula that failed is no device either
        plan = parse(Sheet("Servers", [["Hostname", "Interface", "IP Address"], ["#N/A", "bond0", "192.0.2.1"], ["gpu-001", "bond0", "192.0.2.2"]]))
        self.assertEqual([host["hostname"] for host in plan["hosts"]], ["gpu-001"])

    def test_the_role_that_is_written_wins_over_a_word_in_the_name(self):
        names = ("core-dns-1", "edge-node-01", "tor-server-3", "mgmt-01")
        plan = parse(Sheet("Devices", [["Hostname", "Role", "Mgmt IP", "Loopback0"], ["leaf-01", "Leaf", "192.0.2.1", "198.51.100.1"], ["x-7", "Compute Leaf", "192.0.2.2", "198.51.100.2"]]
                           + [[name, role, f"192.0.2.{number}", None] for number, (name, role) in enumerate(zip(names, ("Server", "GPU Node", "Servers", "Host")), 3)]))
        self.assertEqual(len(plan["fabric"]), 6)
        self.assertEqual(ai_generate.ipam_to_devices_yaml(plan)["roles"]["devices"], 2)

    def test_several_addresses_in_one_cell(self):
        plan = parse(Sheet("Storage", [["Hostname", "Interface", "IP Address", "Mask"], ["nas-01", "bond0", "192.0.2.3\n192.0.2.4, 192.0.2.5", "24"], ["nas-02", "bond0", "192.0.2.6 or so", "24"]]))
        self.assertEqual([[a["ip"] + "/" + a["prefixlen_or_mask"] for a in host["assignments"]] for host in plan["hosts"]], [["192.0.2.3/24", "192.0.2.4/24", "192.0.2.5/24"]])
        self.assertEqual(plan["warnings"], ["sheet 'Storage': 1 invalid IP/prefix value(s) skipped (e.g. '192.0.2.6 or so')"])

    def test_a_server_with_an_address_of_its_own_and_one_of_its_bmc(self):
        plan = parse(Sheet("Servers", [["Hostname", "IP Address", "BMC IP"], ["gpu-001", "192.0.2.1", "198.51.100.1"]]))
        self.assertEqual([(a["role_or_interface"], a["ip"]) for a in plan["hosts"][0]["assignments"]], [("IP Address", "192.0.2.1"), ("BMC IP", "198.51.100.1")])
        # The subnet beside it does not make a table of subnets of it, and is one all the same, once
        plan = parse(Sheet("Servers", [["Hostname", "IP Address", "Subnet", "VLAN", "Gateway"]]
                           + [[f"gpu-00{number}", f"192.0.2.{number}", "192.0.2.0/24", "100", "192.0.2.254"] for number in (1, 2, 3)]))
        self.assertEqual([(host["hostname"], host["assignments"][0]["ip"]) for host in plan["hosts"]], [(f"gpu-00{number}", f"192.0.2.{number}") for number in (1, 2, 3)])
        self.assertEqual(plan["subnets"], [{"name": "", "prefix": "192.0.2.0/24", "sheet": "Servers", "gateway": "192.0.2.254", "vlan": "100"}])
        self.assertEqual((plan["warnings"], plan["total_records"]), ([], 4))
        plan = parse(Sheet("SVI", [["VLAN", "Name", "Subnet", "Device", "IP Address", "Gateway", "VRF"]]
                           + [[vlan, name, f"198.51.100.{start}/25", device, f"198.51.100.{start + number}", f"198.51.100.{start + 126}", "blue"]
                              for vlan, name, start in (("100", "gpu", 0), ("200", "storage", 128)) for number, device in enumerate(("leaf-01", "leaf-02"), 1)]))
        self.assertEqual([(net["name"], net["vlan"], net["vrf"], net["gateway"]) for net in plan["subnets"]], [("gpu", "100", "blue", "198.51.100.126"), ("storage", "200", "blue", "198.51.100.254")])
        self.assertEqual([[a["ip"] for a in host["assignments"]] for host in plan["hosts"]], [["198.51.100.1", "198.51.100.129"], ["198.51.100.2", "198.51.100.130"]])

    def test_what_is_not_read_is_named(self):
        plan = parse(Sheet("Switches", [["Hostname", "Role", "Mgmt IP", "Loopback0", "Loopback1 (VTEP)", "Mgmt Gateway", "Note"],
                                        ["leaf-01", "Leaf", "192.0.2.1", "198.51.100.1", "203.0.113.1", "192.0.2.254", "255.255.255.0"]]))
        self.assertEqual(plan["warnings"], ["sheet 'Switches': column(s) with IP addresses that are not read: 'Loopback1 (VTEP)'"])
        with mock.patch.object(ai_p2p, "MAX_SHEET_ROWS", 3):
            plan = parse(Sheet("Servers", [["Hostname", "Interface", "IP Address"]] + [[f"gpu-{number}", "eth0", f"192.0.2.{number}"] for number in range(1, 9)]))
        self.assertEqual(len(plan["hosts"]), 2)
        self.assertEqual(plan["warnings"], ["sheet 'Servers': only its first 3 rows are read. Divide it over several sheets"])


class InventoryPageTests(inventory.InventoryApiTests):
    """What Inventory says of a plan: Validate, topology.dot and devices.yaml."""

    def use(self, **plan):
        plan = {"fabric": [], "hosts": [], "subnets": [], "l3_links": [], **plan}
        self.seed_version("ipam", "1700000000-aaaa1111.json", plan)
        self.set_active("ipam", "1700000000-aaaa1111.json")
        return self.run_api("validate", KIND="ipam").get("report")

    def test_a_switch_whose_address_is_on_another_sheet(self):
        report = self.use(fabric=[{"hostname": "leaf-01", "mgmt_ip": "192.0.2.1", "sheet": "A"}, {"hostname": "leaf-01", "loopback_ip": "198.51.100.1", "sheet": "B"},
                                  {"hostname": "leaf-02", "loopback_ip": "198.51.100.2", "sheet": "B"}, {"hostname": "leaf-02", "asn": "65002", "sheet": "C"}])
        self.assertEqual([issue["message"] for issue in report["issues"]], ["leaf-02 has no mgmt_ip (record is skipped by the devices.yaml generator)"])
        # The page says "No structural issues found" only of a plan that has something in it
        self.assertEqual((report["counts"]["total_records"], self.use()["counts"]["total_records"]), (4, 0))

    def test_addresses_that_cannot_work(self):
        def server(name, ip, **more):
            return {"hostname": name, "sheet": "Servers", "assignments": [{"role_or_interface": "bond0", "ip": ip, "prefixlen_or_mask": "255.255.255.0", **more}]}
        report = self.use(
            fabric=[{"hostname": "leaf-01", "role": "Leaf", "mgmt_ip": "192.0.2.10", "sheet": "Switches"}],
            hosts=[server("gpu-1", "198.51.100.0"), server("gpu-2", "198.51.100.255"), server("gpu-3", "198.51.100.3"), server("gpu-4", "198.51.100.3"),
                   server("gpu-5", "198.51.100.1"), server("gpu-6", "203.0.113.6", gateway="198.51.100.1"), server("gpu-7", "192.0.2.10")],
            subnets=[{"name": "servers", "prefix": "198.51.100.0/24", "gateway": "198.51.100.1", "vlan": "100", "sheet": "S"},
                     {"name": "more", "prefix": "198.51.100.128/25", "vlan": "101", "sheet": "S"}])
        self.assertCountEqual([(issue["severity"], issue["message"]) for issue in report["issues"]], [
            ("error", "198.51.100.0 of gpu-1 (bond0) is the network address of 198.51.100.0/24"),
            ("error", "198.51.100.255 of gpu-2 (bond0) is the broadcast address of 198.51.100.0/24"),
            ("warning", "198.51.100.1 of gpu-5 (bond0) is a gateway of the plan"),
            ("warning", "203.0.113.6 of gpu-6 (bond0): its gateway 198.51.100.1 is not in 203.0.113.0/24"),
            ("error", "one address on 2 devices: 198.51.100.3 of gpu-3 (bond0), 198.51.100.3 of gpu-4 (bond0)"),
            ("error", "one address on 2 devices: 192.0.2.10 of gpu-7 (bond0), 192.0.2.10 of leaf-01 (management)"),
            ("warning", "VLAN 101 (198.51.100.128/25) lies in VLAN 100 (198.51.100.0/24)")])

    def test_a_device_with_two_names_is_one(self):
        def port(name, ip, **more):
            return {"role_or_interface": name, "ip": ip, "prefixlen_or_mask": "24", **more}
        report = self.use(
            fabric=[{"hostname": "leaf-01", "device": "SW-1", "role": "Leaf", "mgmt_ip": "192.0.2.10", "loopback_ip": "203.0.113.1", "sheet": "Switches"},
                    {"hostname": "leaf-01.dc.example", "role": "Leaf", "asn": "65001", "sheet": "BGP"}],
            hosts=[{"hostname": "SW-1", "sheet": "Management", "assignments": [port("Mgmt IP", "192.0.2.10")]},
                   {"hostname": "leaf-01.dc.example", "sheet": "All", "assignments": [port("eth0", "192.0.2.10")]},
                   # The one default gateway of a server beside each of its addresses
                   {"hostname": "gpu-1", "sheet": "Servers", "assignments": [port("bond0", "198.51.100.11", gateway="198.51.100.1"), port("stor0", "203.0.113.11", gateway="198.51.100.1")]},
                   {"hostname": "gpu-1.dc.example", "sheet": "DNS", "assignments": [port("IP Address", "198.51.100.11")]},
                   {"hostname": "dns-1", "sheet": "Services", "assignments": [{"role_or_interface": "lo", "ip": "192.0.2.53", "prefixlen_or_mask": "32"}]},
                   {"hostname": "dns-2", "sheet": "Services", "assignments": [{"role_or_interface": "lo", "ip": "192.0.2.53", "prefixlen_or_mask": "32"}]}])
        self.assertEqual(report["issues"], [])
        # A list with a row for each address of a subnet, and addresses that are one on their link alone
        report = self.use(hosts=[{"hostname": name, "sheet": "List", "assignments": [port("", ip)]} for name, ip in (
            ("network", "198.51.100.0"), ("gpu-1", "198.51.100.1"), ("Reserved", "198.51.100.254"), ("Broadcast address", "198.51.100.255"), ("Network", "192.0.2.0"), ("reserved", "192.0.2.0"))]
            + [{"hostname": name, "sheet": "Links", "assignments": [port("peerlink.4094", "169.254.0.1"), {"role_or_interface": "bond0", "ip": "fe80::1", "prefixlen_or_mask": "64"}]}
               for name in ("leaf-01", "leaf-03", "gpu-1")])
        self.assertEqual(report["issues"], [])
        # Switches whose names say nothing, with the gateway of a VLAN on each
        report = self.use(fabric=[{"hostname": f"x{number}.dc.example", "role": "Leaf", "mgmt_ip": f"192.0.2.{number}", "sheet": "S"} for number in (1, 2, 3)],
                          hosts=[{"hostname": f"x{number}", "sheet": "SVI", "assignments": [port("vlan100", "198.51.100.1")]} for number in (1, 2, 3)])
        self.assertEqual(report["issues"], [])
        # Two sites with a gpu-1 each have two of them
        report = self.use(hosts=[{"hostname": name, "sheet": "S", "assignments": [port("bond0", "198.51.100.11")]} for name in ("gpu-1.a.example", "gpu-1.b.example")])
        self.assertEqual([issue["kind"] for issue in report["issues"]], ["duplicate-address"])

    def test_what_is_shared_on_purpose_is_no_issue(self):
        def port(name, ip, mask, gateway="", vrf="", **more):
            return {"role_or_interface": name, "ip": ip, "prefixlen_or_mask": mask, "gateway": gateway, "vrf": vrf, **more}
        leafs = [{"hostname": name, "sheet": "SVI", "assignments": [port("vlan100", "198.51.100.1", "24", vrf="blue"), port("lo:vtep", "203.0.113.200", "32")]}
                 for name in ("leaf-01", "leaf-02")]
        servers = [{"hostname": f"gpu-{number}", "sheet": "Servers", "assignments": [
            port("bond0", f"198.51.100.{10 + number}", "24", "198.51.100.1", "blue"), port("Cluster VIP", "198.51.100.9", "24", vrf="blue"),
            port("priv0", f"198.51.100.{20 - number}", "24", vrf=f"tenant{number}"),
            # Each end of a link is the gateway of the other
            port("rail1", f"203.0.113.{2 * number}", "31", f"203.0.113.{2 * number + 1}")]} for number in (1, 2)]
        links = [{"a_host": "leaf-01", "a_if": f"swp{number}", "a_ip": f"203.0.113.{2 * number + 1}", "b_host": f"gpu-{number}", "b_if": "rail1",
                  "b_ip": f"203.0.113.{2 * number}", "mask": "31", "sheet": "Links"} for number in (1, 2)]
        firewall = [{"hostname": "dc1-fw-01", "sheet": "Edge", "assignments": [port("eth1", "192.0.2.1", "24")]}]
        report = self.use(
            fabric=[{"hostname": f"leaf-0{number}", "role": "Leaf", "mgmt_ip": f"192.0.2.1{number}", "loopback_ip": f"203.0.113.10{number}", "sheet": "Switches"} for number in (1, 2)],
            hosts=leafs + servers + firewall, l3_links=links,
            subnets=[{"name": "servers", "prefix": "198.51.100.0/24", "gateway": "198.51.100.1", "vlan": "100", "vrf": "blue", "sheet": "S"},
                     {"name": "mgmt", "prefix": "192.0.2.0/24", "gateway": "192.0.2.1", "vlan": "5", "sheet": "S"},
                     # A pool and what is cut out of it, a network on two sheets, one VLAN in two VRFs
                     {"name": "links", "prefix": "203.0.113.0/24", "sheet": "S"}, {"name": "link 1", "prefix": "203.0.113.2/31", "gateway": "203.0.113.2", "sheet": "S"},
                     {"name": "mgmt", "prefix": "192.0.2.0/24", "vlan": "5", "sheet": "T"}, {"name": "red", "prefix": "198.51.100.0/25", "vlan": "7", "vrf": "red", "sheet": "S"}])
        self.assertEqual(report["issues"], [])

    def test_a_plan_of_one_rack_says_what_it_takes_the_place_of(self):
        # 24 cables of a new rack took the place of the 439 of the fabric, and the question named neither number
        self.seed_version("p2p", "1700000000-bbbb2222.json", {"connections": [
            {"source_name": "spine-01", "source_port": str(port), "dest_name": leaf, "dest_port": "49", "connection_type": "converged",
             "network_type": "eth", "unresolved": False} for port, leaf in ((1, "leaf-01"), (9, "leaf-09"))], "total_connections": 2, "source_file": "cables.xlsx"})
        self.set_active("p2p", "1700000000-bbbb2222.json")
        present = self.web_root / "topology.dot"
        def ask(text):
            present.write_text(text)
            answer = self.run_api("generate-topology", QS_SCOPE="full")
            return [answer["stats"]["dropped"], answer["stats"]["present"], [line for line in answer["warnings"] if "has now" in line]]
        edges = [line for line in self.run_api("generate-topology", QS_SCOPE="full")["preview"].splitlines() if " -- " in line] if present.write_text("graph {}\n") else []
        self.assertEqual(len(edges), 2)
        first = edges[0].strip().rstrip(";").split(" -- ")
        # The same cable from its other end, one that goes, a comment
        self.assertEqual(ask('graph "x" {\n %s -- %s\n "old-leaf":"swp1" -- "spine-01":"swp7"\n # "a":"swp1" -- "b":"swp1"\n}\n' % (first[1].upper().replace("SWP", "swp"), first[0])),
                         [1, 2, ["1 of the 2 cables that topology.dot has now are not in this plan. NFA will not check them any more."]])
        self.assertEqual(ask('graph "x" {\n %s\n}\n' % edges[1]), [0, 1, []])
        for nothing in ("graph {}\n", "graph { broken"):
            self.assertEqual(ask(nothing), [0, 0, []])

    def test_a_cable_that_the_address_plan_takes_away_is_named(self):
        def cable(spine, leaf, port):
            return {"source_name": spine, "source_port": str(port), "dest_name": leaf, "dest_port": "49", "connection_type": "converged", "network_type": "eth", "unresolved": False}
        cables = [cable("spine-01", "leaf-01", 1), cable("spine-01", "x1", 2), cable("spine-01", "x2", 3)]
        self.seed_version("p2p", "1700000000-bbbb2222.json", {"connections": cables, "total_connections": 3, "source_file": "cables.xlsx"})
        self.set_active("p2p", "1700000000-bbbb2222.json")
        self.use(fabric=[{"hostname": name, "role": role, "mgmt_ip": f"192.0.2.{number}", "sheet": "S"}
                         for number, (name, role) in enumerate((("spine-01", "Spine"), ("leaf-01", "Leaf"), ("x1", "T0")), 1)])
        answer = self.run_api("generate-topology", QS_SCOPE="sw-to-sw")
        self.assertEqual(answer["preview"].count(" -- "), 1)
        self.assertIn("2 links are left out, because the IP allocation in use does not have these as switches "
                      "(not listed, or with a role NFA does not know): x1, x2.", " ".join(answer["warnings"]))
        # None is left: the reason is the address plan and not the cabling
        self.use(fabric=[{"hostname": "other-leaf", "role": "Leaf", "mgmt_ip": "192.0.2.9", "sheet": "S"}])
        answer = self.run_api("generate-topology", QS_SCOPE="sw-to-sw")
        self.assertIn("3 links are left out, because the IP allocation in use does not have these as switches", answer["error"])
        # And devices.yaml says which words it looked for
        self.use(fabric=[{"hostname": name, "role": "T0", "mgmt_ip": f"192.0.2.{number}", "sheet": "S"} for number, name in enumerate(("x1", "x2"), 1)])
        answer = self.run_api("generate-devices")
        self.assertIn("None of the 2 devices with a management IP counts as a switch.", answer["error"])
        self.assertIn("The roles of this design: T0.", answer["error"])


# The tests of the page itself stand in their own file
for name in dir(inventory.InventoryApiTests):
    if name.startswith("test_"):
        setattr(InventoryPageTests, name, None)
del name


if __name__ == "__main__":
    unittest.main()
