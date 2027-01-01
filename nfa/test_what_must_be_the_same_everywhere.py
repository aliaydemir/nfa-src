#!/usr/bin/env python3
"""The gateway of a VNI, typed wrong on one leaf: a fault that travels with the server.

Behind that leaf the server reached nobody, behind the three others all was well, and so was every
page. The same with the MAC of the gateway, a subnet, a VRF or an L3VNI, and with a router ID, a VTEP
address or a link net that two have. The collected configurations say it, compared with each other.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check_alerts  # noqa: E402
import problem_events  # noqa: E402
import process_fabric_check_data as fabric_check  # noqa: E402
import same_everywhere  # noqa: E402

LEAF = """# collected
nv set bridge domain br_default vlan 102 vni 100102
nv set bridge domain br_default vlan 605 vni 100605
nv set interface lo ip address 10.255.0.{n}/32
nv set interface swp1 ip address 10.0.{n}.0/31
nv set interface swp2 description 'two lines
of a text'
nv set interface vlan102 ip address 10.1.102.{n}/24
nv set interface vlan102 ip vrr address 10.1.102.254/24
nv set interface vlan102,605 ip vrr mac-address 00:00:5E:00:01:02
nv set interface vlan102,605 ip vrf tenant1
nv set interface vlan605 ip address 10.1.105.{n}/24
nv set interface vlan605 ip vrr address 10.1.105.254/24
nv set nve vxlan source address 10.255.0.{n}
nv set router bgp router-id 10.255.0.{n}
nv set vrf tenant1 evpn vni 40001
"""
SPINE = """nv set interface lo ip address 10.255.0.9/32
{links}
nv set router bgp router-id 10.255.0.9
"""
FABRIC = {**{f"leaf-0{n}": LEAF.format(n=n) for n in range(1, 5)}, "spine-01": SPINE.format(links="\n".join(f"nv set interface swp{n} ip address 10.0.{n}.1/31" for n in range(1, 5)))}
PEERS = {f"leaf-0{n}": ["spine-01"] for n in range(1, 5)}       # the EVPN sessions
WIRING = {**{(f"leaf-0{n}", "swp1"): ("spine-01", f"swp{n}") for n in range(1, 5)}, **{("spine-01", f"swp{n}"): (f"leaf-0{n}", "swp1") for n in range(1, 5)}}


def compare(changes=(), fabrics=None, wiring=None, peers=None, networks=None, **more):
    """What is said of the fabric after the *changes*: [(switch, old text, new text)]; *more*: {switch: another configuration}."""
    texts = {**FABRIC, **{name.replace("_", "-"): text for name, text in more.items()}}
    for name, old, new in changes:
        assert old in texts[name], old
        texts[name] = texts[name].replace(old, new)
    switches = {name: same_everywhere.facts(text, fabric_check.expand_interface_spec) for name, text in texts.items()}
    return [row["detail"] for row in same_everywhere.findings(switches, WIRING if wiring is None else wiring, fabrics, PEERS if peers is None else peers, networks)]


class CompareTests(unittest.TestCase):
    def test_a_healthy_fabric(self):
        self.assertEqual(compare(), [])

    def test_each_mistake_by_its_name(self):
        for change, said in (
                (("leaf-03", "10.1.102.254/24", "10.1.102.253/24"), "VNI 100102: gateway 10.1.102.253/24 on leaf-03, 10.1.102.254/24 on 3 others"),
                (("leaf-02", "00:00:5E:00:01:02", "00:00:5E:00:01:03"), "VNI 100102 (+1 more): gateway MAC 00:00:5e:00:01:03 on leaf-02, 00:00:5e:00:01:02 on 3 others"),
                (("leaf-04", "vlan102,605 ip vrf tenant1", "vlan605 ip vrf tenant1"), "VNI 100102: VRF default on leaf-04, tenant1 on 3 others"),
                (("leaf-01", "10.1.102.1/24", "10.1.102.1/25"), "VNI 100102: subnet 10.1.102.0/24, 10.1.102.0/25 on leaf-01, 10.1.102.0/24 on 3 others"),
                (("leaf-04", "evpn vni 40001", "evpn vni 40002"), "VRF tenant1: L3VNI 40002 on leaf-04, 40001 on 3 others"),
                (("leaf-04", "router-id 10.255.0.4", "router-id 10.255.0.3"), "router ID 10.255.0.3 on leaf-03, leaf-04"),
                (("leaf-04", "source address 10.255.0.4", "source address 10.255.0.3"), "VTEP address 10.255.0.3 on leaf-03, leaf-04"),
                (("leaf-04", "lo ip address 10.255.0.4", "lo ip address 10.255.0.3"), "loopback address 10.255.0.3 on leaf-03, leaf-04"),
                (("leaf-04", "10.0.4.0/31", "10.0.3.0/31"), "link net 10.0.3.0/31 is on 3 ports: leaf-03 swp1 10.0.3.0, leaf-04 swp1 10.0.3.0, spine-01 swp3 10.0.3.1"),
                (("spine-01", "swp4 ip address 10.0.4.1/31", "swp4 ip address 10.0.4.0/31"), "link net 10.0.4.0/31 has one address twice: leaf-04 swp1 10.0.4.0, spine-01 swp4 10.0.4.0")):
            with self.subTest(said):
                self.assertEqual(compare([change]), [said])

    def test_a_link_net_on_two_links(self):
        """Both ends have an address of it, and no cable connects the two ports."""
        swapped = [("leaf-04", "10.0.4.0/31", "10.0.3.0/31"), ("leaf-03", "nv set interface swp1 ip address 10.0.3.0/31\n", "")]
        self.assertEqual(compare(swapped), ["link net 10.0.3.0/31 is on two links: leaf-04 swp1 10.0.3.0, spine-01 swp3 10.0.3.1"])
        # A link that is down has no neighbor in LLDP: nobody knows
        self.assertEqual(compare(swapped, wiring={}), [])
        # Nor does a line of a carrier whose box speaks LLDP on both ends
        line = {("leaf-04", "swp1"): ("carrier-ntu", "1"), ("spine-01", "swp3"): ("carrier-ntu", "2")}
        self.assertEqual(compare(swapped, wiring=line), [])

    def test_one_copied_configuration_is_one_row_and_not_three(self):
        self.assertEqual(compare([("leaf-04", "10.255.0.4", "10.255.0.3")]), ["router ID 10.255.0.3 on leaf-03, leaf-04"])

    def test_what_is_meant_to_be_so(self):
        for name, changes, more in (
                # A leaf that bridges the VNI only, and one that has another subnet less: nothing to compare
                ("no gateway on a leaf", [("leaf-03", "nv set interface vlan102 ip address 10.1.102.3/24\nnv set interface vlan102 ip vrr address 10.1.102.254/24\n", "")], {}),
                # A DNS server, a rendezvous point: one loopback on many switches, and the router ID of none
                ("an anycast loopback", [(leaf, "nv set interface lo ip address", "nv set interface lo ip address 10.255.9.9/32\nnv set interface lo ip address") for leaf in ("leaf-01", "leaf-02")], {}),
                ("the VTEP address of an MLAG pair", [(leaf, f"source address 10.255.0.{leaf[-1]}", f"source address 10.255.0.{leaf[-1]}\nnv set nve vxlan mlag shared-address 10.255.1.1") for leaf in ("leaf-01", "leaf-02")], {}),
                ("two tenants with one link net", [], {"border_01": "nv set interface swp1 ip address 10.9.0.0/31\nnv set interface swp1 ip vrf red\nnv set interface swp2 ip address 10.9.0.0/31\nnv set interface swp2 ip vrf blue\n"}),
                ("a router that NFA does not know", [], {"border_01": "nv set interface swp1 ip address 10.9.0.0/31\n"})):
            with self.subTest(name):
                self.assertEqual(compare(changes, **more), [])

    def test_two_fabrics_that_nothing_connects(self):
        """A second data hall built from the same templates: its VNI 100102 is another network, and it may have the router IDs too."""
        hall = {f"hall2_{n}": LEAF.format(n=n).replace("10.1.102.254", "10.7.102.1").replace("10.1.102.", "10.7.102.") for n in (1, 2)}
        fabrics = {**{name: "leaf-01" for name in FABRIC}, "hall2-1": "hall2-1", "hall2-2": "hall2-1"}
        self.assertEqual(compare(fabrics=fabrics, peers={**PEERS, "hall2-1": ["hall2-spine"], "hall2-2": ["hall2-spine"]}, **hall), [])
        self.assertGreater(len(compare(peers={}, **hall)), 2)

    def test_what_one_switch_alone_may_have_where_sessions_connect_them(self):
        """Without EVPN too. Another site has the same template, and the successor of leaf-04 stands beside it, prepared and without a session."""
        twin = {"leaf_04b": LEAF.format(n=4), "far_1": SPINE.format(links="nv set interface swp1 ip address 10.0.1.1/31"), "far_2": SPINE.format(links="")}
        networks = {**dict.fromkeys(FABRIC, "here"), "far-1": "there"}
        self.assertEqual(compare(networks=networks, **twin), [])
        self.assertEqual(len([row for row in compare(**twin) if "router ID" in row]), 2)
        self.assertEqual(compare(networks={**networks, "leaf-04b": "here"}, **twin), ["router ID 10.255.0.4 on leaf-04, leaf-04b", "link net 10.0.4.0/31 is on 3 ports: leaf-04 swp1 10.0.4.0, leaf-04b swp1 10.0.4.0, spine-01 swp4 10.0.4.1"])

    def test_spines_that_are_borders_as_well(self):
        """They have a VRF with its L3VNI, as the border leaves of two sites have: nobody can tell them apart, and one leaf that is alone is a mistake."""
        border = SPINE.format(links="") + "nv set vrf tenant1 evpn vni 40001\n"
        self.assertEqual(compare([("leaf-01", "10.1.102.254/24", "10.1.102.253/24")], spine_01=border), ["VNI 100102: gateway 10.1.102.253/24 on leaf-01, 10.1.102.254/24 on 3 others"])

    def test_two_sites_behind_the_same_route_reflectors(self):
        """Another gateway and another L3VNI on several leaves, or on a branch of one that nobody knows a spine of, are no typing error."""
        for name, count, peers in (("far", 2, {**PEERS, "far-1": ["spine-01"], "far-2": ["spine-01"]}), ("branch", 1, {})):
            other = {host: text.replace(".7.", ".1.").replace("10.1.102.254", "10.1.102.1") for host, text in self.site(name, count).items()}
            self.assertEqual([row for row in compare(peers=peers, **other) if not row.startswith(("router", "link", "loopback", "VTEP"))], [])
        # One of the two is one: a pair from a wrong template
        pair = [(leaf, "40001", "40002") for leaf in ("leaf-01", "leaf-02")]
        self.assertEqual(compare(pair), ["VRF tenant1: L3VNI 40002 on leaf-01, leaf-02, 40001 on 2 others"])

    def test_an_address_for_a_dhcp_relay(self):
        """Centralized routing: the leaf has an address in the VLAN and no gateway, outside of the VRF of the border."""
        relay = [("leaf-01", "nv set interface vlan102 ip vrr address 10.1.102.254/24\n", ""), ("leaf-01", "vlan102,605 ip vrf tenant1", "vlan605 ip vrf tenant1")]
        self.assertEqual(compare(relay), [])

    def site(self, name, count, net="7", **more):
        """Leaves of another site, built from the same templates, with gateways, subnets and an L3VNI of its own."""
        return {f"{name}_{n}": LEAF.format(n=n).replace("10.255.0.", f"10.255.{net}.").replace("10.1.", f"10.{net}.").replace("10.0.", f"10.{net}0.").replace("40001", f"{net}0001") for n in range(1, count + 1)}

    def test_two_sites_that_sessions_connect(self):
        """NVIDIA's reference design of two data centres: the border leaves have sessions with each other, and each site has spines of its own."""
        far = self.site("far", 3)
        peers = {**PEERS, "leaf-04": ["spine-01", "far-3"], "far-1": ["far-spine"], "far-2": ["far-spine"], "far-3": ["far-spine", "leaf-04"], "spine-01": [*PEERS], "far-spine": ["far-1", "far-2", "far-3"]}
        self.assertEqual(compare(peers=peers, **far), [])
        # Two pods: their spines have sessions with each other
        pods = {**peers, "leaf-04": ["spine-01"], "far-3": ["far-spine"], "spine-01": [*PEERS, "far-spine"]}
        self.assertEqual(compare(peers=pods, **far), [])
        # A mistake is found beside the leaves of its own site, in the small one too
        self.assertEqual(compare([("far-2", "10.7.102.254/24", "10.7.102.253/24")], peers=peers, **far), ["VNI 100102: gateway 10.7.102.253/24 on far-2, 10.7.102.254/24 on 2 others"])
        self.assertEqual(compare([("leaf-04", "40001", "70001")], peers=peers, **far), ["VRF tenant1: L3VNI 70001 on leaf-04, 40001 on 3 others"])

    def test_two_sites_on_one_mistake_each(self):
        peers = {**PEERS, **{f"far-{n}": ["far-spine"] for n in (1, 2, 3)}}
        self.assertEqual(sorted(compare([("leaf-02", "10.1.102.254/24", "10.1.102.253/24"), ("far-2", "10.7.102.254/24", "10.7.102.253/24")], peers=peers, **self.site("far", 3))),
                         ["VNI 100102: gateway 10.1.102.253/24 on leaf-02, 10.1.102.254/24 on 3 others", "VNI 100102: gateway 10.7.102.253/24 on far-2, 10.7.102.254/24 on 2 others"])

    def test_leaves_without_a_spine(self):
        """They have their sessions with each other: one that is alone with its value is a mistake, two halves can be two sites."""
        pair = {"leaf-01": ["leaf-02"], "leaf-02": ["leaf-01"]}
        fabrics = {"leaf-01": "one", "leaf-02": "one", "leaf-03": "two", "leaf-04": "two"}
        wrong = [("leaf-01", "10.1.102.254/24", "10.1.102.253/24")]
        self.assertEqual(compare(wrong, peers=pair, fabrics=fabrics), ["VNI 100102: gateway 10.1.102.254/24 on leaf-02, 10.1.102.253/24 on leaf-01"])
        self.assertEqual(compare(wrong, peers={}), ["VNI 100102: gateway 10.1.102.253/24 on leaf-01, 10.1.102.254/24 on 3 others"])
        self.assertEqual(compare([*wrong, ("leaf-02", "10.1.102.254/24", "10.1.102.253/24")], peers={}), [])
        self.assertEqual(compare([*wrong, ("leaf-02", "10.1.102.254/24", "10.1.102.253/24")]), ["VNI 100102: gateway 10.1.102.254/24 on leaf-03, leaf-04, 10.1.102.253/24 on 2 others"])

    LEAVES, OWN_MAC = ("leaf-01", "leaf-02", "leaf-03", "leaf-04"), "nv set interface vlan102,605 ip vrr mac-address 00:00:5E:00:01:02\n"

    def test_the_gateway_mac_of_the_fabric(self):
        """Without one of its own an interface has that of `system global fabric-id`, 1 when nobody says another."""
        bare = [(leaf, self.OWN_MAC, "") for leaf in self.LEAVES]
        self.assertEqual(compare(bare), [])
        self.assertEqual(compare([*bare, ("leaf-04", "# collected", "nv set system global fabric-id 7")]), ["VNI 100102 (+1 more): gateway MAC 00:00:5e:00:01:07 on leaf-04, 00:00:5e:00:01:01 on 3 others"])
        self.assertEqual(compare([*bare, ("leaf-04", "# collected", "nv set system global fabric-mac 44:38:39:BE:EF:AA")]), ["VNI 100102 (+1 more): gateway MAC 44:38:39:be:ef:aa on leaf-04, 00:00:5e:00:01:01 on 3 others"])

    def test_one_gateway_mac_written_in_several_ways(self):
        ways = ("nv set interface vlan102,605 ip vrr mac-id 2\n", "nv set system global fabric-id 2\n", "nv set system global fabric-id 2\nnv set interface vlan102,605 ip vrr mac-address auto\nnv set interface vlan102,605 ip vrr mac-id none\n",
                "nv set system global fabric-id 9\nnv set system global fabric-mac 00:00:5e:00:01:02\n", "nv set system global fabric-mac none\nnv set system global fabric-id 2\n")
        for way in ways:
            with self.subTest(way):
                self.assertEqual(compare([("leaf-03", self.OWN_MAC, way)]), [])
        self.assertEqual(len(compare([("leaf-03", self.OWN_MAC, self.OWN_MAC + "nv set interface vlan102 ipv6 vrr mac-id 10\n")])), 1)

    def test_ipv6_is_brought_in_leaf_by_leaf(self):
        first = [(leaf, "# collected", f"nv set interface vlan102 ip address 2001:db8:102::{leaf[-1]}/64\nnv set interface vlan102 ip vrr address 2001:db8:102::fe/64") for leaf in self.LEAVES]
        for done in range(1, 5):
            self.assertEqual(compare(first[:done]), [])
        self.assertEqual(compare([*first, ("leaf-02", "2001:db8:102::fe/64", "2001:db8:102::ff/64")]), ["VNI 100102: IPv6 gateway 2001:db8:102::ff/64 on leaf-02, 2001:db8:102::fe/64 on 3 others"])

    def test_the_name_of_a_vrf_counts_on_its_own_switch(self):
        self.assertEqual(compare([("leaf-04", "tenant1", "customer-one")]), [])
        # Without the L3VNI in common it is another one
        self.assertEqual(compare([("leaf-04", "tenant1", "customer-one"), ("leaf-04", "40001", "40009")]), ["VNI 100102 (+1 more): VRF customer-one on leaf-04, tenant1 on 3 others"])

    def test_a_vni_by_its_offset(self):
        auto = [(leaf, "vlan 102 vni 100102\nnv set bridge domain br_default vlan 605 vni 100605", "vlan 102,605 vni auto\nnv set bridge domain br_default vlan-vni-offset 100000") for leaf in ("leaf-01", "leaf-02")]
        self.assertEqual(compare([*auto, ("leaf-01", "10.1.102.254/24", "10.1.102.253/24")]), ["VNI 100102: gateway 10.1.102.253/24 on leaf-01, 10.1.102.254/24 on 3 others"])


class Fabric(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root, self.now, self.number = Path(temporary.name), int(time.time()) - 5 * 86400, 0
        self.results, self.texts, self.collected = self.root / "monitor-results", dict(FABRIC), self.now - 600
        (self.root / "configs").mkdir()
        (self.results / "summary").mkdir(parents=True)
        (self.results / "summary/evpn-summary.json").write_text(json.dumps({"fabrics": {name: "leaf-01" for name in FABRIC}, "peers": PEERS}))

    def collect(self, **texts):
        """Midnight or noon: the configurations are collected anew."""
        self.texts.update({name.replace("_", "-"): text for name, text in texts.items()})
        self.collected = self.now

    def scan(self, minutes=10, read=tuple(FABRIC)):
        self.now += 60 * minutes
        self.number += 1
        for name, text in self.texts.items():
            path = self.root / f"configs/{name}.txt"
            path.write_text(text)
            os.utime(path, (self.collected, self.collected))
        sidecar = self.root / "lldp_neighbors.json"
        sidecar.write_text(json.dumps({
            "version": 1, "created": "2027-01-01 18-20-00", "scan_id": f"{self.number:032x}", "ports": {name: {"swp1": {"oper": "UP", "mtu": 9216}} for name in read},
            "neighbors": {name: {port: {"device": peer[0], "port": peer[1]} for (host, port), peer in WIRING.items() if host == name} for name in read}}))
        os.utime(sidecar, (self.now, self.now))
        (self.root / "lldp_results.ini").write_text(f"Created on 2027-01-01 18-20-00\n# NFA LLDP scan: {self.number:032x}\n")
        analyzer = fabric_check.FabricCheckAnalyzer(str(self.results), sidecar_path=str(sidecar), configs_dir=str(self.root / "configs"), now=self.now)
        analyzer.managed_devices = list(FABRIC)
        with contextlib.redirect_stdout(io.StringIO()):
            analyzer.analyze()
            analyzer.export_html(str(self.results / "fabric-check-analysis.html"))
            problem_events.run(self.results, self.root, set(FABRIC))
        self.page = (self.results / "fabric-check-analysis.html").read_text()
        self.summary = json.loads((self.results / "summary/fabric-check-summary.json").read_text())
        return [row["detail"] for row in json.loads((self.results / "export/fabric-check.json").read_text())["rows"]]

    def events(self):
        path = self.results / "events/fabric-check.json"
        return sorted((event["severity"], event["device"], event["object"], event["kind"], event["detail"]) for event in (json.loads(path.read_text())["events"] if path.exists() else ()))

    WRONG = LEAF.format(n=3).replace("10.1.102.254/24", "10.1.102.253/24")
    SAID = "VNI 100102: gateway 10.1.102.253/24 on leaf-03, 10.1.102.254/24 on 3 others"

    def messages(self):
        """What the alerts take of it: the open checks and their number."""
        return [[kind, *ends[0]] for kind, ends in self.summary["open_checks"]], self.summary["config_faults"]

    def test_the_page_has_it_at_once_and_a_message_after_the_next_collection(self):
        self.assertEqual(self.scan(), [])
        self.assertRegex(self.page, r"card-excellent'[^>]*><div class='metric'>0</div><div class='metric-label'>CONFIGURATIONS DISAGREE<")
        self.collect(leaf_03=self.WRONG)
        self.assertEqual([self.scan(), self.scan(), self.scan()], [[self.SAID]] * 3)
        self.assertEqual((self.messages(), len(self.summary["waiting_checks"])), (([], 0), 1))
        self.assertRegex(self.page, r"<span class='badge badge-red'>critical</span></td><td>Not the same everywhere</td><td>leaf-03</td><td class='mono'>VNI 100102</td>"
                                    r"<td class='mono'>gateway 10.1.102.253/24</td><td>leaf-01</td><td class='mono'>VNI 100102</td><td class='mono'>gateway 10.1.102.254/24</td>")
        self.assertRegex(self.page, r"card-critical' onclick=\"cardFilter\('configs', this\)\"><div class='metric'>1</div><div class='metric-label'>CONFIGURATIONS DISAGREE<")
        self.assertEqual(self.events(), [("critical", "leaf-03", "VNI 100102 gateway", "config-disagrees", self.SAID)])
        self.collect()
        self.assertEqual(self.scan(710), [self.SAID])
        self.assertEqual((self.messages(), self.summary["waiting_checks"]), (([["not-the-same", "leaf-03", "VNI 100102 gateway"]], 1), []))
        self.collect(leaf_03=LEAF.format(n=3))
        self.assertEqual((self.scan(720), self.messages(), self.summary["config_looks"]), ([], ([], 0), []))
        self.assertEqual([event[3:] for event in self.events() if event[0] == "info"], [("config-agrees", "VNI 100102 gateway is all right again")])

    def test_a_change_that_goes_from_switch_to_switch_is_no_message(self):
        self.scan()
        done = [LEAF.format(n=n).replace("10.1.102.254", "10.1.102.1") for n in range(5)]
        self.collect(leaf_01=done[1], leaf_02=done[2])
        self.assertEqual(len(self.scan()), 1)
        self.collect(leaf_03=done[3], leaf_04=done[4])
        self.assertEqual((self.scan(720), self.messages()), ([], ([], 0)))

    def test_a_switch_that_was_not_read(self):
        self.scan()
        self.collect(leaf_03=self.WRONG)
        self.scan()
        self.collect()
        self.scan(720)
        self.assertEqual(self.scan(read=[name for name in FABRIC if name != "leaf-03"]), [])
        self.assertEqual((self.messages()[0], self.summary["unverified_checks"]), ([["not-the-same", "leaf-03", "VNI 100102 gateway"]], 1))
        self.assertEqual(self.scan(), [self.SAID])
        # The configuration of a switch that is silent for two days is held against nobody
        os.utime(self.root / "configs/leaf-03.txt", (0, 0))

    def test_an_old_configuration_is_not_compared(self):
        self.scan()
        self.texts["leaf-03"] = self.WRONG
        real = os.utime

        def older(path, times):
            real(path, (times[0] - 30 * 3600,) * 2 if str(path).endswith("leaf-03.txt") else times)
        os.utime = older
        self.addCleanup(setattr, os, "utime", real)
        self.assertEqual(self.scan(), [])
        self.assertEqual(self.summary["configs_compared"], 4)

    def test_the_message(self):
        sent = []
        (self.root / "notifications.yaml").write_text("notifications: {enabled: true, slack: {enabled: true, webhook: 'https://example.invalid/x'}}\nfrequency: {min_interval_minutes: 0, send_recovery: true}\n")
        self.scan()
        self.collect(leaf_03=self.WRONG)
        for hours in (0, 12, 1):
            if hours == 12:
                self.collect()
            self.scan(60 * hours + 10)
            path = self.results / "summary/fabric-check-summary.json"
            path.write_text(json.dumps({**json.loads(path.read_text()), "generated_at": time.time(), "wiring_sample_at": time.time()}))
            checker = check_alerts.NFAAlerts(self.root)
            checker.send_notification = lambda title, message, severity, device, alert_type="": (sent.append((severity, title, message)) or True)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(checker.check_fabric_check_alerts())
        self.assertEqual(sent, [("CRITICAL", "Configurations Disagree", f"1 setting that is not the same everywhere ({self.SAID}). See the Fabric-Check analysis page.")])


if __name__ == "__main__":
    unittest.main()
