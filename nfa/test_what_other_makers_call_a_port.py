#!/usr/bin/env python3
"""The neighbors that are no Cumulus Linux, and two sites with the same host names.

A right cable was "Port Mismatch" or "Wrong Device" beside SONiC, Juniper, Cisco ACI, a Nexus that speaks
CDP, a Dell or a server with a description on its port. And a cable in the wrong socket was "No LLDP
Response Received" when that socket was the management port.
"""

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

NFA = Path(__file__).resolve().parent
sys.path.insert(0, str(NFA))

from topology_edges import collection_resolver, parse_topology_text, port_words  # noqa: E402

spec = importlib.util.spec_from_file_location("lldp_validate", NFA / "lldp-validate.py")
validate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validate)


def peer(local, name, port_id=None, description=None):
    return (f"Interface:    {local}, via: LLDP\n  Chassis:\n    SysName:      {name}\n  Port:\n"
            + (f"    PortID:       {port_id}\n" if port_id else "") + (f"    PortDescr:    {description}\n" if description else "")
            + "    TTL:          120\n" + "-" * 79 + "\n")


def judge(plan, heard, managed=("leaf01",)):
    """{(switch, port): (status, device, port)} for {switch: [peer(), ...]} beside the cables "leaf01:swp1 far:port"."""
    topology = "graph G {\n" + "\n".join('"%s":"%s" -- "%s":"%s"' % (*a.split(":"), *b.split(":", 1)) for a, b in map(str.split, plan)) + "\n}\n"
    edges = parse_topology_text(topology, managed=managed)
    with tempfile.TemporaryDirectory() as tmp:
        for device in managed:
            ports = "".join(f"{port} UP\n" for port in {f"swp{number}" for number in range(1, 60)})
            Path(tmp, device + "_lldp_result.ini").write_text("".join(heard.get(device, ())) + f"===PORT_STATUS_START===\n{ports}===PORT_STATUS_END===\n")
        names = [*managed, *(name for edge in edges for name in (edge.left_device, edge.right_device))]
        resolver, _ = collection_resolver(tmp, names, managed, [edge.as_tuple() for edge in edges])
        neighbors, status, _, _ = validate.get_device_neighbors(tmp, resolver=resolver)
        rows = validate.check_connections(edges, neighbors, status, managed_devices=managed, resolver=resolver)
    return {(device, row["Port"]): (row["Status"], row["Act-Nbr"], row["Act-Nbr-Port"]) for device, found in rows.items() for row in found}


class OnePortTests(unittest.TestCase):
    def check(self, *cases):
        for planned, name, port_id, description, right in cases:
            with self.subTest(planned=planned, port_id=port_id, description=description):
                found = judge([f"leaf01:swp1 far:{planned}"], {"leaf01": [peer("swp1", name, port_id, description)]})
                self.assertEqual(found["leaf01", "swp1"], right)

    def test_a_server_names_its_ports_as_it_likes(self):
        """lldpd sends the MAC address of a port and the name of the interface as its description. udev and the
        Network Operator give names without a number at their end, and two of them swapped are a fault."""
        mac = "mac 0c:42:a1:00:00:01"
        for name in ("net_rail0_plane0", "storage_a", "oob_net0", "enx0c42a1abcdef", "e0c", "lan"):
            self.check((name, "far", mac, name, ("Pass", "far", name)), ("net_rail1_plane0", "far", mac, name, ("Fail", "far", name)))

    def test_a_number_is_the_port_where_the_plan_has_numbers(self):
        """A ProCurve calls its ports 1 to 48, and Junos counts them in a way of its own."""
        self.check(("24", "far", "local 24", "24", ("Pass", "far", "24")), ("24", "far", "local 23", "23", ("Fail", "far", "23")),
                   ("24", "far", "local 23", "to leaf01 AS 65101", ("Fail", "far", "23")), ("vme", "far", "local 35", "vme", ("Pass", "far", "vme")),
                   ("1/49", "far", "local Eth1/50", None, ("Fail", "far", "Eth1/50")), ("A1", "far", "local D2", None, ("Fail", "far", "D2")))
        # Without a plan as well, for the pages that show who stands behind a port
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "leaf01_lldp_result.ini").write_text(peer("swp1", "aruba2930", "local 24", "24") + peer("swp2", "mx1", "local 541", "LEAF01_swp2"))
            neighbors, *_ = validate.get_device_neighbors(tmp)
            self.assertEqual([(row["sys_name"], row["port_id"]) for row in neighbors["leaf01"]], [("aruba2930", "24"), ("mx1", "Unknown")])

    def test_a_name_of_several_words(self):
        """No spelling of the plan was right for it: "Wrong Device: Expected Core-Switch-1, Got Unknown"."""
        for planned in ("Core-Switch-1", "core_switch_1"):
            self.assertEqual(judge([f"leaf01:swp1 {planned}:1/1/24"], {"leaf01": [peer("swp1", "Core Switch 1", "local 24", "1/1/24")]})["leaf01", "swp1"],
                             ("Pass", planned, "1/1/24"))
        self.assertEqual(judge(["leaf01:swp1 core-2:24"], {"leaf01": [peer("swp1", "Core Switch 1", "ifname 1/1/24")]})["leaf01", "swp1"][:2], ("Fail", "Unknown"))

    def test_the_number_of_a_port_alone(self):
        """A plan has 1/0/24 for Gi1/0/24, and an Aruba says no more than 1/1/24 itself."""
        self.check(("1/0/24", "far", "ifname Gi1/0/24", "uplink to leaf01", ("Pass", "far", "1/0/24")),
                   ("1/0/24", "far", "local GigabitEthernet1/0/24", "", ("Pass", "far", "1/0/24")),
                   ("1/49", "far", "ifname Ethernet1/49", "", ("Pass", "far", "1/49")),
                   ("GigabitEthernet1/1/24", "far", "ifname 1/1/24", "", ("Pass", "far", "GigabitEthernet1/1/24")),
                   ("1/0/24", "far", "ifname Gi1/0/23", "", ("Fail", "far", "Gi1/0/23")),
                   ("Te1/1/4", "far", "ifname Gi1/1/4", "", ("Fail", "far", "Gi1/1/4")))

    def test_a_port_that_its_maker_calls_by_a_text_of_its_own(self):
        """lldpmgrd of SONiC sends its alias as "local", ACI its port, Junos a number. The description is whatever somebody has typed."""
        self.check(("etp1", "far", "local etp1", "leaf01:swp1", ("Pass", "far", "etp1")),
                   ("Ethernet0", "far", "local etp1", "Ethernet0", ("Pass", "far", "Ethernet0")),
                   ("etp1", "far", "local etp1", "Ethernet0", ("Pass", "far", "etp1")),
                   ("Ethernet1/1", "far", "local Ethernet1/1", "LEAF01_swp1", ("Pass", "far", "Ethernet1/1")),
                   ("Eth1/10", "far", "local Eth1/10", "topology/pod-1/paths-101/pathep-[eth1/10]", ("Pass", "far", "Eth1/10")),
                   ("Eth1/1", "far", "local Eth1/1", "to leaf01 AS 65101", ("Pass", "far", "Eth1/1")),
                   ("xe-0/0/0", "far", "local 541", "xe-0/0/0", ("Pass", "far", "xe-0/0/0")),
                   # A port of SONiC that is split
                   ("etp1a", "far", "local etp1a", "Ethernet0", ("Pass", "far", "etp1a")))

    def test_what_cannot_be_compared_is_no_mismatch(self):
        for planned, port_id, description in (("xe-0/0/0", "local 541", "LEAF01_swp1"), ("xe-0/0/0", "local 541", "eBGP to leaf01 AS 65101"),
                                              ("xe-0/0/0", "local 541", "leaf01"), ("Ethernet0", "local etp1", "leaf01:swp1"),
                                              ("Ethernet0", "local Eth1/1", "to leaf01")):
            with self.subTest(planned=planned, description=description):
                found = judge([f"leaf01:swp1 far:{planned}"], {"leaf01": [peer("swp1", "far", port_id, description)]})
                self.assertEqual(found["leaf01", "swp1"], ("No-Info", "far", "Unknown"))

    def test_a_wrong_port_is_one_all_the_same(self):
        self.check(("etp1", "far", "local etp2", "Ethernet4", ("Fail", "far", "etp2")),
                   ("xe-0/0/0", "far", "local 541", "xe-0/0/1", ("Fail", "far", "xe-0/0/1")),
                   ("Ethernet1/1", "far", "ifname Ethernet1/2", "leaf01", ("Fail", "far", "Ethernet1/2")),
                   ("swp1", "far", "ifname swp5", "swp1", ("Fail", "far", "swp5")),
                   # Onyx splits Eth1/3 into Eth1/3/1 and so on
                   ("Eth1/3/1", "far", "local Eth1/1", "", ("Fail", "far", "Eth1/1")), ("Eth1/1", "far", "local Eth1/3/1", "", ("Fail", "far", "Eth1/3/1")),
                   ("et-0/0/48", "far", "local xe-0/0/1", "", ("Fail", "far", "xe-0/0/1")),
                   ("enp1s0f0np0", "far", "mac 0c:42:a1:00:00:01", "enp1s0f1np1", ("Fail", "far", "enp1s0f1np1")))

    def test_the_long_and_the_short_name_of_a_port(self):
        self.check(("Eth1/49", "far", "ifname Ethernet1/49", None, ("Pass", "far", "Eth1/49")),
                   ("Ethernet49/1", "far", "ifname Et49/1", None, ("Pass", "far", "Ethernet49/1")),
                   ("GigabitEthernet1/0/1", "far", "ifname Gi1/0/1", None, ("Pass", "far", "GigabitEthernet1/0/1")),
                   ("TenGigabitEthernet0/12", "far", "ifname TenGigabitEthernet 0/12", None, ("Pass", "far", "TenGigabitEthernet0/12")),
                   ("sfp28-1", "far", "ifname bridge/sfp28-1", None, ("Pass", "far", "sfp28-1")),
                   ("Te0/12", "far", "ifname Gi0/12", None, ("Fail", "far", "Gi0/12")))
        for one, other in (("swp1s0", "swp1s1"), ("eth1", "enp1s0"), ("ge-0/0/1", "Gi0/0/1"), ("swp1", "1")):
            self.assertNotEqual(port_words(one), port_words(other))

    def test_a_nexus_that_speaks_cdp(self):
        """It does as it comes, and lldpd of Cumulus Linux listens to it: the device ID of CDP has the serial number behind the name."""
        self.check(("Ethernet1/49", "far(FDO21120ABC)", "ifname Ethernet1/49", None, ("Pass", "far", "Ethernet1/49")),
                   ("Ethernet1/49", "far.example.com(FDO21120ABC)", "ifname Ethernet1/49", None, ("Pass", "far", "Ethernet1/49")))


class WrongSocketTests(unittest.TestCase):
    """eth0 is a management port and no cable of the fabric. Where eth1 belongs it is a mistake, and it was "no LLDP"."""

    PLAN = ["leaf01:swp1 server01:eth1", "leaf01:swp2 server02:eth1"]

    def found(self, *peers):
        return judge(self.PLAN, {"leaf01": peers})["leaf01", "swp1"]

    def test_the_management_port_where_another_one_belongs(self):
        self.assertEqual(self.found(peer("swp1", "server01", "mac 52:54:00:00:00:01", "eth0")), ("Fail", "server01", "eth0"))
        self.assertEqual(self.found(peer("swp1", "server02", "mac 52:54:00:00:00:02", "eth0")), ("Fail", "server02", "eth0"))

    def test_a_bmc_at_the_port_of_its_server(self):
        bmc = peer("swp1", "idrac-7XK2QW3", "mac 52:54:00:00:00:03", "eth0")
        self.assertEqual(self.found(peer("swp1", "server01", "mac 52:54:00:00:00:01", "eth1"), bmc), ("Pass", "server01", "eth1"))
        self.assertEqual(self.found(bmc), ("No-Info", "None", "None"))         # the server is off
        for name in ("server01.bmc.example.com", "server01.lab.ipmi.example.com", "server01.oob"):
            self.assertEqual(self.found(peer("swp1", name, "mac 52:54:00:00:00:03", "eth0")), ("No-Info", "None", "None"), name)
        self.assertEqual(self.found(peer("swp1", "server01.example.com", "mac 52:54:00:00:00:01", "eth0")), ("Fail", "server01", "eth0"))

    def test_a_plan_calls_the_management_port_as_it_likes(self):
        """Generate topology.dot writes "MGMT" as the workbook has it, and a right out-of-band network cried on every port."""
        for name in ("MGMT", "mgmt0", "BMC", "bf-3 mgmt", "iDRAC", "ma1", "Management", "RJ45"):
            with self.subTest(name):
                self.assertEqual(judge(["leaf01:swp1 server01:" + name.replace(" ", "-")], {"leaf01": [peer("swp1", "server01", "mac 52:54:00:00:00:01", "eth0")]})["leaf01", "swp1"],
                                 ("No-Info", "None", "None"))

    def test_a_planned_management_cable_is_not_compared(self):
        self.assertEqual(judge(["leaf01:swp1 server01:eth0"], {"leaf01": [peer("swp1", "server01", "ifname eth0")]}), {})


class TwoSitesTests(unittest.TestCase):
    """devices.yaml has leaf01.ams and leaf01.fra, for two switches there cannot have one name. What they call themselves is another matter."""

    MANAGED = ["leaf01.ams", "spine01.ams", "leaf01.fra", "spine01.fra"]
    PLAN = ["leaf01.ams:swp49 spine01.ams:swp1", "leaf01.fra:swp49 spine01.fra:swp1"]

    def test_each_hears_the_switch_of_its_own_site(self):
        for title, said in (("no domain", "{}"), ("the site", "{}.{}"), ("the site and the domain", "{}.{}.example.com")):
            heard = {}
            for site in ("ams", "fra"):
                heard[f"leaf01.{site}"] = [peer("swp49", said.format("spine01", site), "ifname swp1")]
                heard[f"spine01.{site}"] = [peer("swp1", said.format("leaf01", site), "ifname swp49")]
            with self.subTest(title):
                found = judge(self.PLAN, heard, self.MANAGED)
                self.assertEqual({row[0] for row in found.values()}, {"Pass"})
                self.assertEqual(found["leaf01.fra", "swp49"], ("Pass", "spine01.fra", "swp1"))

    def test_the_plan_says_which_of_two_is_heard(self):
        """The cable between two sites led from border01 to itself. And a site that came first has names without a site."""
        managed = ["border01.ams", "border01.fra"]
        found = judge(["border01.ams:swp1 border01.fra:swp1"], {site: [peer("swp1", "border01", "ifname swp1")] for site in managed}, managed)
        self.assertEqual(found, {("border01.ams", "swp1"): ("Pass", "border01.fra", "swp1"), ("border01.fra", "swp1"): ("Pass", "border01.ams", "swp1")})
        managed = ["leaf01", "spine01", "leaf01.fra", "spine01.fra", "agg01"]
        plan = ["leaf01:swp49 spine01:swp1", "leaf01.fra:swp49 spine01.fra:swp1", "agg01:swp1 leaf01:swp50", "agg01:swp2 leaf01.fra:swp50"]
        heard = {"leaf01.fra": [peer("swp49", "spine01", "ifname swp1")], "spine01.fra": [peer("swp1", "leaf01", "ifname swp49")],
                 "leaf01": [peer("swp49", "spine01", "ifname swp1")], "agg01": [peer(port, "leaf01", "ifname swp50") for port in ("swp1", "swp2")]}
        found = judge(plan, heard, managed)
        self.assertEqual([found[key][:2] for key in (("leaf01.fra", "swp49"), ("spine01.fra", "swp1"), ("leaf01", "swp49"), ("agg01", "swp1"), ("agg01", "swp2"))],
                         [("Pass", name) for name in ("spine01.fra", "leaf01.fra", "spine01", "leaf01", "leaf01.fra")])
        # A part of the name in the list
        self.assertEqual(judge(["leaf01.pod1.ams:swp1 spine01.pod1.ams:swp1"], {"leaf01.pod1.ams": [peer("swp1", "spine01.pod1", "ifname swp1")]},
                               ["leaf01.pod1.ams", "spine01.pod1.ams", "spine01.pod1.fra"])["leaf01.pod1.ams", "swp1"], ("Pass", "spine01.pod1.ams", "swp1"))

    def test_a_cable_to_the_other_site(self):
        found = judge(self.PLAN, {"leaf01.ams": [peer("swp49", "spine01.fra.example.com", "ifname swp1")]}, self.MANAGED)
        self.assertEqual(found["leaf01.ams", "swp49"], ("Fail", "spine01.fra", "swp1"))

    def test_a_cable_that_is_in_no_plan(self):
        """It was listed nowhere: "leaf01" is the name of no managed switch."""
        found = judge(self.PLAN, {"leaf01.ams": [peer("swp50", "spine01", "ifname swp2")]}, self.MANAGED)
        self.assertEqual(found["leaf01.ams", "swp50"], ("Fail", "spine01.ams", "swp2"))


if __name__ == "__main__":
    unittest.main()
