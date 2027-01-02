#!/usr/bin/env python3
"""Tracepath in networks where the switch of a host is not the one that routes for it.

"Source leaf, spines, destination leaf" is one design of many. Here are others that were
"no usable route", "not found in any device" or a whole path over switches that the traffic
never sees: gateways on a border pair or on a distribution pair, a route to an appliance in a
VLAN, addresses that servers announce, two sites, switches that NFA does not read, downstream
VNIs. And the faults that looked like a whole path: a VLAN that is not joined, a host that is
off, a network that two switches have.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from test_tracepath_resolution import API, heredoc, warning_codes

SPINES = ["spine-01", "spine-02"]


class Net:
    """The tables that Fabric Scan publishes, from cables ("leaf-01:swp51 spine-01:swp1") and loopbacks.

    The underlay is BGP unnumbered with the shortest paths to every loopback. `shared` are
    VTEP addresses of MLAG pairs: {address: switches}. A name without a loopback is a machine
    or a switch that NFA does not read.
    """

    def __init__(self, cables, loopbacks, shared=None):
        self.cables = [(*a.split(":"), *b.split(":")) for a, b in map(str.split, cables)]
        self.loopbacks, self.unavailable, self.listed = loopbacks, 0, None
        self.owners = {**{ip: [name] for name, ip in loopbacks.items()}, **(shared or {})}
        self.tables = {name: {
            "arp": [], "mac": [], "vtep": [], "bonds": {}, "lldp": [], "vrf_loopbacks": {}, "addresses": [],
            "loopbacks": [ip for ip, names in self.owners.items() if name in names],
            "routes": {"default": [], "mgmt": [dict(prefix="0.0.0.0/0", nexthop="192.0.2.1", interface="eth0",
                                                    protocol="kernel", metric="")]},
            "_collection": {"status": "current"}} for name in loopbacks}
        for ip, names in self.owners.items():
            self.spread(ip + "/32", names)

    def ports(self, name, other):
        return ([port for a, port, b, _ in self.cables if (a, b) == (name, other)]
                + [port for a, _, b, port in self.cables if (b, a) == (name, other)])

    def neighbors(self, name):
        return sorted({b for a, _, b, _ in self.cables if a == name} | {a for a, _, b, _ in self.cables if b == name})

    def spread(self, prefix, names):
        """Every other switch gets the shortest ways to these switches in VRF default."""
        far, ring = dict.fromkeys(names, 0), list(names)
        while ring:
            ring = [far.setdefault(other, far[name] + 1) and other for name in ring
                    for other in self.neighbors(name) if other not in far]
        for name in self.tables:
            if name in far and name not in names:
                self.route(name, "default", prefix, *[
                    ("169.254.0.1", port) for other in self.neighbors(name) if far.get(other) == far[name] - 1
                    for port in self.ports(name, other)])

    def route(self, name, vrf, prefix, *hops, protocol="bgp"):
        """One next hop or several, as (gateway, interface). A gateway "" is a network of the switch itself."""
        row = dict(prefix=prefix, nexthop="ECMP", interface="", protocol=protocol, metric="",
                   ecmp_nexthops=[dict(ip=ip, interface=port) for ip, port in hops])
        if len(hops) == 1:
            row.update(nexthop=hops[0][0], interface=hops[0][1])
            del row["ecmp_nexthops"]
        self.tables[name]["routes"].setdefault(vrf, []).append(row)

    def overlay(self, name, vrf, prefix, *names, interface="vlan4001_l3"):
        self.route(name, vrf, prefix, *[(self.loopbacks.get(other, other), interface) for other in names])

    def gateway(self, name, vlan, address, vrf="red", virtual=None):
        """An address on a VLAN, and with it the network."""
        network = address.rsplit(".", 1)[0] + ".0/24"
        self.route(name, vrf, network, ("", f"vlan{vlan}"), protocol="kernel")
        self.tables[name]["addresses"] += [dict(ip=ip, interface=interface, vrf=vrf) for ip, interface in
                                           ((address, f"vlan{vlan}"), (virtual, f"vlan{vlan}-v0")) if ip]

    def host(self, ip, vlan, ports, far=(), entries=None, end="", vrf="red"):
        """A host at ports {switch: port}; `far` switches have its MAC address behind the VTEP `end`.

        entries: the switches with a neighbor entry, {switch: VRF}. Without it those at a port and the far ones.
        """
        mac = "00:00:5e:%02x:%02x:%02x" % tuple(int(part) for part in ip.split(".")[1:])
        for name, port in ports.items():
            self.tables[name]["mac"].append(dict(mac=mac, interface=port, vlan=str(vlan)))
            if port.startswith("bond"):
                self.tables[name]["bonds"][port] = ["swp" + port[4:]]
        for name in far:
            row = dict(mac=mac, interface="vxlan48", extern_learn=True)
            ends = dict(remote_vteps=end) if isinstance(end, list) else dict(remote_vtep=end)      # two with EVPN multihoming
            self.tables[name]["mac"] += ([dict(row, vlan=str(vlan), remote=True), dict(row, vlan="", remote=True, **ends)]
                                         if end else [dict(row, vlan=str(vlan))])      # an older version named none of them
        for name, own_vrf in (entries if entries is not None else dict.fromkeys([*ports, *far], vrf)).items():
            entry = dict(ip=ip, mac=mac, interface=f"vlan{vlan}", vrf=own_vrf, state="REACHABLE")
            if name not in ports and end:
                entry.update(state="NOARP", extern_learn=True)
            self.tables[name]["arp"].append(entry)

    def neighbor(self, name, ip, interface, vrf="red"):
        self.tables[name]["arp"].append(dict(ip=ip, mac="00:00:5e:00:fe:01", interface=interface, vrf=vrf, state="REACHABLE"))

    def alone(self, source, target, vrf="", target_vrf=""):
        """What the tables say alone, without the way that is tried first."""
        first = "    source_leaf, detected_vrf = find_device_prefer_leaf(\n"
        return self.trace(source, target, vrf, target_vrf, change=(first, "    no_way('no way')\n" + first), log="")

    def trace(self, source, target, vrf="", target_vrf="", change=None, log="tables not followed: KeyError"):
        program = heredoc("trace_path_ip")
        if change:
            assert program.count(change[0]) == 1
            program = program.replace(*change)
        return self.ask([sys.executable, "-", source, target, vrf, target_vrf], program, log if change else "")

    def trace_from_switch(self, name, target, vrf=""):
        """As Ask-AI asks: [PATH: leaf-01 10.1.30.11]."""
        functions = [API[API.index(f"\n{name}() {{\n"):] for name in ("trace_path_ip", "trace_path", "trace_from_switch")]
        script = "".join(text[:text.index("\n}\n") + 3] for text in functions)
        return self.ask(["bash", "-s", "--", target, vrf, name], script + 'trace_from_switch "$@"\n')

    def ask(self, command, program, log=""):
        stale = [name for name, table in self.tables.items() if table["_collection"]["status"] == "stale"]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "nfa/monitor-results/fabric-tables"
            folder.mkdir(parents=True)
            for name, table in self.tables.items():
                (folder / (name + ".json")).write_text(json.dumps(table))
            (folder / "summary.json").write_text(json.dumps({
                "timestamp": datetime.now().astimezone().isoformat(), "complete": not self.unavailable and not stale,
                "status_counts": {"current": len(self.tables) - len(stale), "stale": len(stale), "unavailable": self.unavailable},
                **({"devices": [{"hostname": name, "status": "current"} for name in self.listed]} if self.listed else {})}))
            lines = ["Created on %s" % datetime.now().strftime("%Y-%m-%d %H-%M-%S")]
            for name in self.tables:
                lines.append("=" * 20 + f" {name} " + "=" * 20)
                lines += [f"{port} Pass {other} {far} {other} {far} UP" for a, port, other, far in
                          self.cables + [(b, q, a, p) for a, p, b, q in self.cables] if a == name]
            (Path(tmp) / "lldp_results.ini").write_text("\n".join(lines) + "\n")
            done = subprocess.run(command, input=program, capture_output=True, text=True,
                                  env=dict(os.environ, NFA_DIR=str(Path(tmp) / "nfa"), WEB_ROOT=tmp))
        assert log in done.stderr if log else not done.stderr, done.stderr
        return json.loads(done.stdout)


def way(result):
    """The switches of each hop: "leaf-01+leaf-02 > spine-01 > ...", outside in brackets."""
    if "path" not in result:
        return "ERROR " + result["error"]
    return " > ".join(f"({hop['device']})" if hop["role"] == "external" else "+".join(hop.get("devices") or [hop["device"]])
                      for hop in result["path"][1:-1])


def messages(result):
    return " ".join(row["message"] for row in result.get("warnings", []))


PAIRS = {"leaf-01": "10.0.1.12", "leaf-02": "10.0.1.12", "leaf-03": "10.0.1.34", "leaf-04": "10.0.1.34",
         "border-01": "10.0.1.99", "border-02": "10.0.1.99"}
LOOPBACKS = {**{name: f"10.0.0.{number}" for number, name in enumerate(PAIRS, 1)}, "spine-01": "10.0.0.11", "spine-02": "10.0.0.12"}
LEAVES, BORDERS = [name for name in PAIRS if name.startswith("leaf")], ["border-01", "border-02"]
UP = [f"{name}:swp5{number} spine-0{number}:swp{port}" for port, name in enumerate(PAIRS, 1) for number in (1, 2)]
SERVERS = [f"{name}:swp{port} {server}:eth{number}" for port, server, pair in (
    (1, "web-1", LEAVES[:2]), (2, "db-1", LEAVES[:2]), (1, "web-2", LEAVES[2:]), (2, "db-2", LEAVES[2:]))
    for number, name in enumerate(pair)]
WEB1, DB1, WEB2, DB2 = "10.1.10.11", "10.1.20.11", "10.1.10.12", "10.1.20.12"
WEST, MIDDLE, EAST, EDGE = "leaf-01+leaf-02", "spine-01+spine-02", "leaf-03+leaf-04", "border-01+border-02"


def pairs(cables=(), without=()):
    """Two racks with MLAG pairs and a border pair over two spines; `without` are switches that NFA does not read."""
    shared = {}
    for name, ip in PAIRS.items():
        shared.setdefault(ip, []).append(name)
    net = Net([*UP, *SERVERS, *cables], {name: ip for name, ip in LOOPBACKS.items()}, shared)
    for name in without:
        del net.tables[name]
    return net


def layer_2_leaves(vrf, on_the_leaves=None, gateways=BORDERS, end=True):
    """Web in VLAN 10 and db in VLAN 20 of both racks, their gateways on the borders only.

    on_the_leaves: the VRF of the leaves' VLAN interfaces, which have no address, or None without interfaces.
    """
    net = pairs(["border-01:swp3 router:ge1", "border-02:swp3 router:ge2"])
    for number, name in enumerate(gateways, 2):
        for vlan in (10, 20):
            net.gateway(name, vlan, f"10.1.{vlan}.{number}", vrf, f"10.1.{vlan}.1")
        net.route(name, vrf, "0.0.0.0/0", ("192.0.2.9", "swp3"))
        net.neighbor(name, "192.0.2.9", "swp3", vrf)
    for ip, vlan, rack, port in ((WEB1, 10, LEAVES[:2], "bond1"), (DB1, 20, LEAVES[:2], "bond2"),
                                 (WEB2, 10, LEAVES[2:], "bond1"), (DB2, 20, LEAVES[2:], "bond2")):
        far = [name for name in PAIRS if name not in rack]
        entries = dict.fromkeys(gateways, vrf)
        if on_the_leaves:
            entries.update(dict.fromkeys(LEAVES, on_the_leaves))
        net.host(ip, vlan, dict.fromkeys(rack, port), far, entries, PAIRS[rack[0]] if end else "")
    return net


class GatewaysElsewhereTests(unittest.TestCase):
    """VXLAN in layer 2 on the leaves, the gateways on the borders: two of NVIDIA's reference designs, and older ones."""

    def test_a_host_is_on_its_leaf_and_not_on_its_gateway(self):
        designs = {"interfaces without an address, VRF default": ("default", "default"),
                   "interfaces without an address, gateways in a VRF": ("red", "default"),
                   "no interfaces on the leaves": ("red", None)}
        for title, (vrf, on_the_leaves) in designs.items():
            net = layer_2_leaves(vrf, on_the_leaves)
            if vrf == "default":
                # The networks of the hosts are also routes of the underlay
                for vlan in (10, 20):
                    net.spread(f"10.1.{vlan}.0/24", BORDERS)
            for source, target, right in (
                    (WEB1, WEB2, [WEST, MIDDLE, EAST]),                      # one VLAN: switched, not over the borders
                    (WEB1, DB2, [WEST, MIDDLE, EDGE, MIDDLE, EAST]),
                    (WEB1, DB1, [WEST, MIDDLE, EDGE, MIDDLE, WEST]),
                    (WEB1, "10.1.10.1", [WEST, MIDDLE, EDGE]),
                    (WEB1, "198.51.100.7", [WEST, MIDDLE, EDGE, "(External Network)"])):
                with self.subTest(title, source=source, target=target):
                    result = net.trace(source, target)
                    self.assertEqual((way(result), warning_codes(result)), (" > ".join(right), []))
                    self.assertEqual(result["vrf"].split(" ")[0], vrf)

    def test_one_gateway_switch_is_not_where_the_hosts_are(self):
        """It was "border-01, local switching", without a warning."""
        net = layer_2_leaves("red", gateways=["border-01"])
        self.assertEqual(way(net.trace(WEB1, WEB2, "red")), f"{WEST} > {MIDDLE} > {EAST}")
        result = net.trace(WEB1, DB2, "red")
        self.assertEqual(way(result), f"{WEST} > {MIDDLE} > border-01 > {MIDDLE} > {EAST}")
        self.assertEqual([(hop["role"], hop.get("label")) for hop in result["path"][1:-1]],
                         [("source", None), ("ecmp", "Spine"), ("border", "Gateway"), ("ecmp", "Spine"), ("destination", None)])
        self.assertEqual((result["source_device"], result["dest_device"]), ("leaf-01, leaf-02", "leaf-03, leaf-04"))

    def test_also_when_a_share_of_the_traffic_is_lost(self):
        """What is not the whole way must not bring "border-01, local switching" back."""
        net = layer_2_leaves("red", gateways=["border-01"])
        for spine in SPINES[1:]:
            table = net.tables[spine]["routes"]
            table["default"] = [row for row in table["default"] if row["prefix"] != PAIRS["leaf-03"] + "/32"]
        result = net.trace(WEB1, DB2, "red")
        self.assertEqual(way(result), f"{WEST} > {MIDDLE} > border-01 > spine-01 > {EAST}")
        self.assertIn("spine-02 has no usable route to 10.0.1.34 in VRF default", messages(result))
        self.assertEqual(way(net.trace(WEB1, WEB2, "red")), f"{WEST} > spine-01 > {EAST}")

    def test_a_host_on_one_switch_of_a_pair(self):
        """The gateway sends to both of them, but the host to one. "A longer way leads over leaf-02" was not true."""
        net = layer_2_leaves("red")
        net.cables.append(("leaf-01", "swp49", "leaf-02", "swp49"))
        for name in LEAVES[:2]:
            net.tables[name]["bonds"]["peerlink"] = ["swp49"]
        net.host("10.1.10.15", 10, {"leaf-01": "swp7"}, LEAVES[2:] + BORDERS, dict.fromkeys(BORDERS, "red"), PAIRS["leaf-01"])
        net.tables["leaf-02"]["mac"].append(dict(mac="00:00:5e:01:0a:0f", interface="peerlink", vlan="10"))
        result = net.trace("10.1.10.15", DB2, "red")
        self.assertEqual((way(result), warning_codes(result)), (f"leaf-01 > {MIDDLE} > {EDGE} > {MIDDLE} > {EAST}", []))
        # Down to it the share of leaf-02 is real
        self.assertIn("a longer way leads over leaf-02", messages(net.trace(DB2, "10.1.10.15", "red")))

    def test_a_gateway_whose_cables_nobody_sees(self):
        """LLDP is off on border-01. The path has the other one, and says what is missing."""
        net = layer_2_leaves("red")
        net.cables = [cable for cable in net.cables if "border-01" not in (cable[0], cable[2]) or cable[1] == "swp3"]
        result = net.trace(WEB1, DB2, "red")
        self.assertEqual(way(result), f"{WEST} > {MIDDLE} > border-02 > {MIDDLE} > {EAST}")
        self.assertIn("border-01 sends it out of swp51, where LLDP shows no neighbor", messages(result))

    def test_two_networks_in_one_vlan(self):
        """They share the wire, and the gateway routes between them all the same."""
        net = layer_2_leaves("red")
        for name in BORDERS:
            table = net.tables[name]
            net.route(name, "red", "10.1.11.0/24", ("", "vlan10"), protocol="kernel")
            table["addresses"].append(dict(ip="10.1.11.1", interface="vlan10", vrf="red"))
        net.host("10.1.11.12", 10, dict.fromkeys(LEAVES[2:], "bond1"), [*LEAVES[:2], *BORDERS], dict.fromkeys(BORDERS, "red"), PAIRS["leaf-03"])
        self.assertEqual(way(net.trace(WEB1, "10.1.11.12", "red")), f"{WEST} > {MIDDLE} > {EDGE} > {MIDDLE} > {EAST}")

    def test_the_address_of_a_leaf_in_the_vlan_of_the_host(self):
        """It is reached in the VLAN, and not over the gateway on the borders."""
        net = layer_2_leaves("red")
        net.gateway("leaf-03", 10, "10.1.10.33")
        for name in PAIRS:
            if name != "leaf-03":
                net.neighbor(name, "10.1.10.33", "vlan10")
                net.tables[name]["mac"] += [dict(mac="00:00:5e:00:fe:01", interface="vxlan48", vlan="10", remote=True),
                                            dict(mac="00:00:5e:00:fe:01", interface="vxlan48", vlan="", remote=True, remote_vtep=LOOPBACKS["leaf-03"])]
        net.tables["leaf-03"]["arp"] = [dict(row, vrf="red") for row in net.tables["border-01"]["arp"] if row["ip"] == WEB1]
        result = net.trace(WEB1, "10.1.10.33", "red")
        self.assertEqual((way(result), warning_codes(result)), (f"{WEST} > {MIDDLE} > leaf-03", []))

    def test_evpn_multihoming_names_no_far_end(self):
        net = layer_2_leaves("red", end=False)
        self.assertEqual(way(net.trace(WEB1, WEB2, "red")), f"{WEST} > {MIDDLE} > {EAST}")
        self.assertEqual(way(net.trace(WEB1, DB2, "red")), f"{WEST} > {MIDDLE} > {EDGE} > {MIDDLE} > {EAST}")

    def test_a_gateway_that_nfa_does_not_see_is_said(self):
        """On a firewall: one VLAN is switched, and for another one it is another device that routes."""
        net = pairs()
        for ip, vlan, rack, port in ((WEB1, 10, LEAVES[:2], "bond1"), (WEB2, 10, LEAVES[2:], "bond1"), (DB2, 20, LEAVES[2:], "bond2")):
            net.host(ip, vlan, dict.fromkeys(rack, port), [name for name in PAIRS if name not in rack], end=PAIRS[rack[0]], vrf="default")
        self.assertEqual(way(net.trace(WEB1, WEB2)), f"{WEST} > {MIDDLE} > {EAST}")
        result = net.trace(WEB1, DB2)
        self.assertIn("is in VLAN 10 of leaf-01, leaf-02. No scanned switch has an address in its network", result["error"])

    def test_an_access_switch_below_a_pair_where_every_switch_has_the_gateway(self):
        """The host uses the nearest one. The way from another gateway was joined to it: "access-01 > leaf-03+leaf-04"."""
        net = attach(everywhere(cables=["access-01:swp51 leaf-01:swp9", "access-01:swp52 leaf-02:swp9"]), DB2, 20, dict.fromkeys(LEAVES[2:], "bond2"))
        net.tables["access-01"] = dict(net.tables["spine-01"], routes={"default": [], "mgmt": []}, loopbacks=[], mac=[], arp=[])
        attach(net, WEB1, 10, dict.fromkeys(LEAVES[:2], "bond9"))
        net.tables["access-01"]["mac"] = [dict(mac="00:00:5e:01:0a:0b", interface="swp7", vlan="10")]
        net.tables["access-01"]["routes"]["default"] = [dict(prefix="10.9.9.0/24", nexthop="", interface="lo", protocol="kernel", metric="")]
        for target, right in ((DB2, f"access-01 > {WEST} > {MIDDLE} > {EAST}"), ("198.51.100.7", f"access-01 > {WEST} > {MIDDLE} > {EDGE} > (External Network)"),
                              ("10.1.10.1", f"access-01 > {WEST}")):
            with self.subTest(target=target):
                result = net.trace(WEB1, target, "red")
                self.assertEqual((way(result), warning_codes(result)), (right, []))
        # LLDP does not show one of its two cables: that leaf was the switch of the server
        cable = ("access-01", "swp51", "leaf-01", "swp9")
        net.cables.remove(cable)
        for answer in (net.trace, net.alone):
            self.assertEqual(way(answer(WEB1, DB2, "red")), f"access-01 > {WEST} > {MIDDLE} > {EAST}")
            self.assertEqual(way(answer(DB2, WEB1, "red")), f"{EAST} > {MIDDLE} > {WEST} > access-01")
        net.cables.append(cable)
        # LLDP does not run on it at all. Every address is behind some port of it then
        attach(net, WEB2, 10, dict.fromkeys(LEAVES[2:], "bond1"))
        net.tables["access-01"]["mac"].append(dict(mac="00:00:5e:01:0a:0c", interface="swp51", vlan="10"))
        with_lldp, net.cables = net.cables, [cable for cable in net.cables if "access-01" not in cable]
        self.assertEqual(way(net.trace(WEB2, WEB1, "red")), f"{EAST} > {MIDDLE} > {WEST}")
        net.cables = with_lldp
        # In one VLAN its leaves only bridge. They are no spines
        net.tables["access-01"]["mac"].pop()
        result = net.trace(WEB1, WEB2, "red")
        self.assertEqual([(hop["device"], hop.get("label")) for hop in result["path"][2:4]], [("Transit (2 devices)", "Transit"), ("Spine (2 devices)", "Spine")])

    def test_two_blocks_over_a_core(self):
        """Access, distribution and core without a host in LLDP: nobody knows which layer is which, and no name is guessed."""
        net = Net(["acc-1:swp51 dist-1:swp1", "dist-1:swp51 core-1:swp1", "dist-3:swp51 core-1:swp3", "acc-3:swp51 dist-3:swp1"],
                  {"acc-1": "10.0.0.1", "dist-1": "10.0.0.2", "core-1": "10.0.0.3", "dist-3": "10.0.0.4", "acc-3": "10.0.0.5"})
        for access, dist, vlan in (("acc-1", "dist-1", 10), ("acc-3", "dist-3", 30)):
            net.gateway(dist, vlan, f"10.1.{vlan}.1", "default")
            net.spread(f"10.1.{vlan}.0/24", [dist])
            net.host(f"10.1.{vlan}.10", vlan, {access: "swp7", dist: "swp1"}, entries={dist: "default"})
        result = net.trace("10.1.10.10", "10.1.30.10", "default")
        self.assertEqual((way(result), warning_codes(result)), ("acc-1 > dist-1 > core-1 > dist-3 > acc-3", []))
        self.assertEqual([hop.get("label") for hop in result["path"][1:-1]], [None, "Gateway", "Transit", "Transit", None])

    def test_access_switches_below_a_distribution_pair(self):
        """It was "dist-01, dist-02, local switching": the switch of the server was never named."""
        net = Net(["access-01:swp51 dist-01:swp1", "access-01:swp52 dist-02:swp1", "access-02:swp51 dist-01:swp2",
                   "access-02:swp52 dist-02:swp2", "dist-01:swp49 dist-02:swp49", "access-01:swp7 web-1:eth0", "access-02:swp7 web-2:eth0",
                   "access-02:swp8 db-2:eth0", "dist-01:swp5 router:ge1", "dist-02:swp5 router:ge2"],
                  {"access-01": "10.0.0.1", "access-02": "10.0.0.2", "dist-01": "10.0.0.3", "dist-02": "10.0.0.4"})
        both = ["dist-01", "dist-02"]
        for number, name in enumerate(both, 2):
            net.tables[name]["bonds"] = {"peerlink": ["swp49"], "bond_a": ["swp1"], "bond_b": ["swp2"]}
            for vlan in (10, 20):
                net.gateway(name, vlan, f"10.1.{vlan}.{number}", "default", f"10.1.{vlan}.1")
            net.route(name, "default", "0.0.0.0/0", ("192.0.2.9", "swp5"), protocol="static")
            net.neighbor(name, "192.0.2.9", "swp5", "default")
        for name in ("access-01", "access-02"):
            net.tables[name]["bonds"] = {"uplink": ["swp51", "swp52"]}
        for ip, vlan, at, port in ((WEB1, 10, "access-01", "swp7"), (WEB2, 10, "access-02", "swp7"), (DB2, 20, "access-02", "swp8")):
            other = {"access-01": "access-02", "access-02": "access-01"}[at]
            net.host(ip, vlan, {at: port, other: "uplink", **dict.fromkeys(both, "bond_a" if at == "access-01" else "bond_b")},
                     entries=dict.fromkeys(both, "default"))
        for name in both:       # the bonds of the helper above are those of servers
            net.tables[name]["bonds"] = {"peerlink": ["swp49"], "bond_a": ["swp1"], "bond_b": ["swp2"]}
        for target, right in ((WEB2, "access-01 > dist-01+dist-02 > access-02"), (DB2, "access-01 > dist-01+dist-02 > access-02"),
                              ("198.51.100.7", "access-01 > dist-01+dist-02 > (External Network)")):
            with self.subTest(target=target):
                self.assertEqual(way(net.trace(WEB1, target)), right)


def routed(cables=(), lldp=True, without=()):
    """A layer 3 Clos in VRF default: three leaves, two borders with the default route of a router."""
    names = ["leaf-01", "leaf-02", "leaf-03", "border-01", "border-02"]
    up = [f"{name}:swp5{number} spine-0{number}:swp{port}" for port, name in enumerate(names, 1) for number in (1, 2)]
    machines = ["leaf-01:swp1 client:eth0", "leaf-02:swp3 node-1:eth0", "leaf-02:swp4 node-2:eth0",
                "border-01:swp9 router:ge1", "border-02:swp9 router:ge2", *cables]
    net = Net(up + (machines if lldp else []), {**{name: f"10.0.0.{number}" for number, name in enumerate(names, 1)},
                                                "spine-01": "10.0.0.11", "spine-02": "10.0.0.12"})
    for name, vlan, ip, port in (("leaf-01", 40, "10.1.40.10", "swp1"), ("leaf-02", 30, "10.1.30.11", "swp3"), ("leaf-02", 30, "10.1.30.12", "swp4")):
        if not any(row["ip"] == f"10.1.{vlan}.1" for row in net.tables[name]["addresses"]):
            net.gateway(name, vlan, f"10.1.{vlan}.1", "default")
            net.spread(f"10.1.{vlan}.0/24", [name])
        net.host(ip, vlan, {name: port}, vrf="default")
    net.spread("0.0.0.0/0", BORDERS)
    for number, name in enumerate(BORDERS):
        net.route(name, "default", "0.0.0.0/0", (f"192.0.2.{4 * number + 1}", "swp9"))
        net.neighbor(name, f"192.0.2.{4 * number + 1}", "swp9", "default")
    for name in without:
        del net.tables[name]
    return net


CLIENT = "10.1.40.10"


class RoutesOfTheirOwnTests(unittest.TestCase):
    """The route itself says where traffic goes, and not what most other switches have as their default route."""

    def test_an_address_that_servers_announce(self):
        """It was "No usable border route", with the names of two borders that are not on the way."""
        for lldp, names in ((True, "node-1, node-2"), (False, "10.1.30.11, 10.1.30.12")):
            net = routed(lldp=lldp)
            net.route("leaf-02", "default", "10.20.0.9", ("10.1.30.11", "vlan30"), ("10.1.30.12", "vlan30"))
            net.spread("10.20.0.9", ["leaf-02"])
            with self.subTest(lldp=lldp):
                result = net.trace(CLIENT, "10.20.0.9", "default")
                self.assertEqual((way(result), warning_codes(result)), (f"leaf-01 > {MIDDLE} > leaf-02 > ({names})", []))
                self.assertEqual(result["path"][-2]["label"], "Next hop")
                self.assertEqual(way(net.trace("10.1.30.11", "10.20.0.9", "default")), f"leaf-02 > ({names})")
                # Another switch that was not read in the last scan changes nothing for it
                net.unavailable = 1
                result = net.trace(CLIENT, "10.20.0.9", "default")
                self.assertEqual((way(result), warning_codes(result)), (f"leaf-01 > {MIDDLE} > leaf-02 > ({names})", ["partial_snapshot"]))
                self.assertIn("Cannot determine whether", net.trace(CLIENT, "10.99.0.9", "default")["error"])

    def test_a_server_with_a_session_of_its_own(self):
        """A /32 over an unnumbered port, in both directions. Without LLDP its port is all that is known."""
        for lldp in (True, False):
            net = routed(["leaf-02:swp7 db-9:eth0", "leaf-03:swp7 db-9:eth1"] if lldp else [], lldp)
            for name in ("leaf-02", "leaf-03"):
                net.route(name, "default", "10.0.100.5", ("169.254.0.1", "swp7"))
            net.spread("10.0.100.5", ["leaf-02", "leaf-03"])
            with self.subTest(lldp=lldp):
                there = net.trace(CLIENT, "10.0.100.5", "default")
                self.assertEqual(way(there), f"leaf-01 > {MIDDLE} > leaf-02+leaf-03 > ({'db-9' if lldp else 'swp7 of leaf-02, swp7 of leaf-03'})")
                self.assertEqual(warning_codes(there), [] if lldp else ["branch_not_followed"])
                self.assertEqual(way(net.trace("10.0.100.5", CLIENT, "default")), f"leaf-02+leaf-03 > {MIDDLE} > leaf-01")

    def test_a_static_route_to_an_appliance_in_a_vlan(self):
        """It was a whole path over the borders, without a warning."""
        net = routed(["leaf-01:swp2 vpn:eth0"])
        net.host("10.1.40.50", 40, {"leaf-01": "swp2"}, vrf="default")
        net.route("leaf-01", "default", "10.60.0.0/16", ("10.1.40.50", "vlan40"), protocol="static")
        result = net.trace(CLIENT, "10.60.1.1", "default")
        self.assertEqual((way(result), warning_codes(result), result["egress_resolved"]), ("leaf-01 > (External Network)", [], True))
        self.assertEqual(result["path"][-2]["nexthop"], "vpn")
        # The same for a network of the fabric: where the appliance sends it on is in no table
        net.route("leaf-01", "default", "10.1.30.0/25", ("10.1.40.50", "vlan40"), protocol="static")
        result = net.trace(CLIENT, "10.1.30.11", "default")
        self.assertIn(": leaf-01 sends it to vpn, which is no switch of NFA.", messages(result))

    def test_leaves_with_nothing_but_a_default_route(self):
        """RFC 7938 and OSPF stub areas: the spines know the rest. It was "No specific intra-VRF route"."""
        net = routed()
        leaf = net.tables["leaf-01"]["routes"]
        leaf["default"] = [row for row in leaf["default"] if row["protocol"] == "kernel" or row["prefix"] == "0.0.0.0/0"]
        self.assertEqual(way(net.trace(CLIENT, "10.1.30.11", "default")), f"leaf-01 > {MIDDLE} > leaf-02")

    def test_the_names_of_the_layers_in_vrf_default(self):
        """Every switch routes there. Two pods with a border between them, and spines that have a provider at a port."""
        cables = ["leaf-a:swp1 x:eth0", "leaf-b:swp1 y:eth0"]
        for pod in "ab":
            for number in (1, 2):
                cables += [f"{leaf}-{pod}:swp5{number} spine-{pod}{number}:swp{port}" for leaf, port in (("leaf", 1), ("more", 4), ("next", 5))]
                cables += [f"border-{border}:swp{number + 50 if pod == 'a' else number + 52} spine-{pod}{number}:swp{border + 1}" for border in (1, 2)]
        cables += ["border-1:swp3 fw:eth1", "border-2:swp3 fw:eth2"]
        names = ["leaf-a", "leaf-b", "more-a", "more-b", "next-a", "next-b", "border-1", "border-2", "spine-a1", "spine-a2", "spine-b1", "spine-b2"]
        net = Net(cables, {name: f"10.0.0.{number}" for number, name in enumerate(names, 1)})
        for pod, number in (("a", 1), ("b", 2)):
            net.gateway(f"leaf-{pod}", 10, f"10.{number}.10.1", "default")
            net.spread(f"10.{number}.10.0/24", [f"leaf-{pod}"])
            net.host(f"10.{number}.10.10", 10, {f"leaf-{pod}": "swp1"}, vrf="default")
        result = net.alone("10.1.10.10", "10.2.10.10", "default")
        self.assertEqual(way(result), "leaf-a > spine-a1+spine-a2 > border-1+border-2 > spine-b1+spine-b2 > leaf-b")
        self.assertEqual([hop.get("label") for hop in result["path"][1:-1]], [None, "Spine", "Border Leaf", "Spine", None])
        net = routed(["spine-01:swp9 provider:ge1", "spine-02:swp9 provider:ge2"])
        self.assertEqual([hop.get("label") for hop in net.alone(CLIENT, "10.1.30.11", "default")["path"][1:-1]], [None, "Spine", None])

    def test_a_network_that_a_second_switch_has_too(self):
        """Half of the flows end there, and the path looked whole."""
        net = routed()
        twin = net.tables["leaf-03"]
        twin["routes"]["default"] = [row for row in twin["routes"]["default"] if row["prefix"] != "10.1.30.0/24"]
        net.gateway("leaf-03", 30, "10.1.30.1", "default")
        for spine in SPINES:
            row = next(row for row in net.tables[spine]["routes"]["default"] if row["prefix"] == "10.1.30.0/24")
            row.update(nexthop="ECMP", interface="", ecmp_nexthops=[dict(ip="169.254.0.1", interface=port) for port in ("swp2", "swp3")])
        result = net.trace(CLIENT, "10.1.30.11", "default")
        self.assertEqual((way(result), warning_codes(result)), (f"leaf-01 > {MIDDLE} > leaf-02", ["branch_not_followed"]))
        self.assertIn("leaf-03 has no neighbor entry for 10.1.30.11", messages(result))

    def test_a_share_that_comes_back_is_named(self):
        """One spine sends the traffic for a network back to the leaf that it came from."""
        net = routed()
        row = next(row for row in net.tables["spine-02"]["routes"]["default"] if row["prefix"] == "10.1.30.0/24")
        row.update(nexthop="169.254.0.1", interface="swp1")
        result = net.trace(CLIENT, "10.1.30.11", "default")
        self.assertEqual(way(result), "leaf-01 > spine-01 > leaf-02")
        self.assertIn("a part of it comes back to leaf-01", messages(net.alone(CLIENT, "10.1.30.11", "default")))

    def test_a_way_that_comes_back_is_no_way(self):
        net = routed()
        net.route("leaf-01", "default", "10.77.0.0/16", *[("169.254.0.1", f"swp5{number}") for number in (1, 2)])
        for spine in SPINES:
            net.route(spine, "default", "10.77.0.0/16", ("169.254.0.1", "swp1"))
        self.assertNotIn("path", net.trace(CLIENT, "10.77.1.1", "default"))


class SwitchesThatNfaDoesNotReadTests(unittest.TestCase):
    def test_spines_of_somebody_else(self):
        """LLDP names them on both sides. It was "No transit branch can forward to the destination"."""
        net = routed(without=SPINES)
        result = net.trace(CLIENT, "10.1.30.11", "default")
        self.assertEqual((way(result), warning_codes(result)), (f"leaf-01 > {MIDDLE} > leaf-02", ["switch_not_read"]))
        self.assertIn("NFA has no tables of spine-01, spine-02", messages(result))
        # Which of its neighbors has the way out is in the tables of the spines only
        outside = net.trace(CLIENT, "198.51.100.7", "default")
        self.assertFalse(outside["egress_resolved"])
        self.assertIn("NFA has no tables of spine-01, spine-02, where this traffic goes next", messages(outside))

    def test_one_of_two_spines(self):
        net = routed(without=["spine-02"])
        result = net.trace(CLIENT, "10.1.30.11", "default")
        self.assertEqual((way(result), warning_codes(result)), (f"leaf-01 > {MIDDLE} > leaf-02", ["switch_not_read"]))

    def test_borders_that_are_not_read_are_not_the_leaf(self):
        """The leaf itself was "Source & Border Leaf", without a warning."""
        net = tenant()
        for name in BORDERS:
            del net.tables[name]
            del net.loopbacks[name]
        result = net.trace(WEB1, "198.51.100.7", "red")
        self.assertEqual((way(result), warning_codes(result)), (f"leaf-01 > {MIDDLE} > {EDGE}", ["switch_not_read"]))
        self.assertEqual((result["path"][-2]["label"], result["egress_resolved"]), ("Not read by NFA", False))


def two_tenants():
    """Web in VRF red on leaf-01, db in VRF blue on leaf-03, and a firewall at the borders between them."""
    net = tenant()
    net.tables["leaf-03"]["arp"][-1]["vrf"] = "blue"
    net.tables["leaf-03"]["addresses"] = [dict(ip="10.1.20.1", interface="vlan20", vrf="blue")]
    for name in ("leaf-01", "leaf-03", *BORDERS):
        red = net.tables[name]["routes"].pop("red")
        if name != "leaf-03":
            net.tables[name]["routes"]["red"] = [row for row in red if row["prefix"] != "10.1.20.0/24"]
    net.route("leaf-03", "blue", "10.1.20.0/24", ("", "vlan20"), protocol="kernel")
    net.overlay("leaf-03", "blue", "0.0.0.0/0", *BORDERS, interface="vlan4002_l3")
    for name in BORDERS:
        net.overlay(name, "blue", "10.1.20.0/24", "leaf-03", interface="vlan4002_l3")
        net.route(name, "blue", "0.0.0.0/0", ("192.0.2.13", "swp3.102"))
        net.neighbor(name, "192.0.2.13", "swp3.102", "blue")
    return net


def tenant():
    """VRF red on leaf-01 (VLAN 10), on leaf-03 (VLAN 20) and with a default route on the borders, each with a VTEP of its own."""
    net = Net([*UP, "leaf-01:swp1 web-1:eth0", "leaf-03:swp2 db-2:eth0", "border-01:swp3 fw:eth1", "border-02:swp3 fw:eth2"], dict(LOOPBACKS))
    net.gateway("leaf-01", 10, "10.1.10.1")
    net.gateway("leaf-03", 20, "10.1.20.1")
    for name in ("leaf-01", "leaf-03"):
        net.overlay(name, "red", "0.0.0.0/0", *BORDERS)
    for name in BORDERS:
        net.route(name, "red", "0.0.0.0/0", ("192.0.2.9", "swp3"))
        net.neighbor(name, "192.0.2.9", "swp3")
    for name, other, prefix in (("leaf-01", "leaf-03", "10.1.20.0/24"), ("leaf-03", "leaf-01", "10.1.10.0/24"),
                                *((border, *row) for border in BORDERS for row in (("leaf-01", "10.1.10.0/24"), ("leaf-03", "10.1.20.0/24")))):
        net.overlay(name, "red", prefix, other)
    net.host(WEB1, 10, {"leaf-01": "swp1"})
    net.host(DB2, 20, {"leaf-03": "swp2"})
    return net


class TenantsTests(unittest.TestCase):
    def test_the_vtep_address_of_an_mlag_pair(self):
        """It is on both switches, and no way from VTEP to VTEP could be traced in a fabric with MLAG."""
        net = pairs(["leaf-01:swp49 leaf-02:swp49", "leaf-03:swp49 leaf-04:swp49"])
        for name in LEAVES:
            net.tables[name]["bonds"]["peerlink"] = ["swp49"]
        result = net.trace("10.0.1.12", "10.0.1.34", "default")
        self.assertEqual((way(result), warning_codes(result)), (f"{WEST} > {MIDDLE} > {EAST}", []))
        self.assertEqual(way(net.trace("10.0.0.1", "10.0.1.34", "default")), f"leaf-01 > {MIDDLE} > {EAST}")
        # Two leaves that are no pair have it by mistake
        net.tables["leaf-03"]["loopbacks"].append("10.0.0.1")
        self.assertIn("multiple owners", net.trace("10.0.0.1", "10.0.0.2", "default")["error"])

    def test_two_sites(self):
        """The borders hand the VRF over on a VLAN of the cable between them, or a site only knows its border."""
        sites = {"a": ("10.0.0", "10.1"), "b": ("10.0.2", "10.2")}
        for only_default in (False, True):
            cables, loopbacks = ["border-a:swp10 border-b:swp10"], {}
            for site, (loopback, _) in sites.items():
                cables += [f"{name}-{site}:swp5{number} spine-{site}{number}:swp{port}" for port, name in enumerate(("leaf", "border"), 1) for number in (1, 2)]
                cables.append(f"leaf-{site}:swp1 server-{site}:eth0")
                loopbacks.update({f"{name}-{site}": f"{loopback}.{number}" for number, name in enumerate(("leaf", "border"), 1)},
                                 **{f"spine-{site}{number}": f"{loopback}.1{number}" for number in (1, 2)})
            net = Net(cables, loopbacks)
            for site, other in (("a", "b"), ("b", "a")):
                leaf, border = f"leaf-{site}", f"border-{site}"
                mine, theirs = sites[site][1], sites[other][1]
                # Each site is a fabric of its own: no loopback of the other one
                for name in (leaf, border, f"spine-{site}1", f"spine-{site}2"):
                    net.tables[name]["routes"]["default"] = [
                        row for row in net.tables[name]["routes"]["default"] if row["prefix"].startswith(sites[site][0] + ".")]
                net.gateway(leaf, 10, f"{mine}.10.1")
                net.host(f"{mine}.10.10", 10, {leaf: "swp1"})
                net.overlay(leaf, "red", "0.0.0.0/0" if only_default else f"{theirs}.10.0/24", border)
                net.overlay(border, "red", f"{mine}.10.0/24", leaf)
                net.route(border, "red", f"{theirs}.10.0/24", ("169.254.0.1", "swp10.100"))
                net.neighbor(border, "169.254.0.1", "swp10.100")
            with self.subTest(only_default=only_default):
                result = net.trace("10.1.10.10", "10.2.10.10", "red")
                self.assertEqual((way(result), warning_codes(result)), (
                    "leaf-a > spine-a1+spine-a2 > border-a > border-b > spine-b1+spine-b2 > leaf-b", []))
                self.assertEqual([hop.get("label") for hop in result["path"][1:-1]],
                                 [None, "Spine", "Border Leaf", "Border Leaf", "Spine", None])

    def test_a_downstream_vni_leads_into_another_vrf(self):
        """The exit is the VXLAN device itself, and no firewall is on the way. It was "No verified border"."""
        net = tenant()
        net.gateway("leaf-04", 50, "10.1.50.1", "services")
        net.overlay("leaf-04", "other", "10.1.50.0/24", "leaf-03")       # knows the way, and is not the one that has the host
        net.host("10.1.50.10", 50, {"leaf-04": "swp5"}, vrf="services")
        net.overlay("leaf-01", "red", "10.1.50.0/24", "leaf-04", interface="vxlan99")
        net.overlay("leaf-04", "services", "10.1.10.0/24", "leaf-01", interface="vxlan99")
        for source, target, vrfs, right in ((WEB1, "10.1.50.10", ("red", "services"), f"leaf-01 > {MIDDLE} > leaf-04"),
                                            ("10.1.50.10", WEB1, ("services", "red"), f"leaf-04 > {MIDDLE} > leaf-01")):
            with self.subTest(source=source):
                result = net.trace(source, target, *vrfs)
                self.assertEqual((way(result), result["vrf"], warning_codes(result)), (right, " -> ".join(vrfs), []))
        # Over the interface of the tenant's own VNI a switch without that VRF is no way
        net.overlay("leaf-01", "red", "10.1.51.0/24", "leaf-04")
        self.assertIn("leaf-04 has no VRF red", messages(net.trace(WEB1, "10.1.51.10", "red")))

    def test_service_leaves_with_the_firewall_between_two_tenants(self):
        """The default routes lead to the borders, the route to the other tenant does not."""
        net = tenant()
        net.cables += [("leaf-02", "swp3", "fw-2", "eth1"), ("leaf-04", "swp3", "fw-2", "eth2")]
        net.gateway("leaf-03", 30, "10.1.30.1", "blue")
        net.host("10.1.30.10", 30, {"leaf-03": "swp4"}, vrf="blue")
        for name in ("leaf-02", "leaf-04"):
            for vrf, there, mine, back in (("red", "10.1.30.0/24", "10.1.10.0/24", "leaf-01"), ("blue", "10.1.10.0/24", "10.1.30.0/24", "leaf-03")):
                leg = "swp3.101" if vrf == "red" else "swp3.102"
                net.route(name, vrf, there, ("192.0.2.13", leg))
                net.neighbor(name, "192.0.2.13", leg, vrf)
                net.overlay(name, vrf, mine, back, interface="vlan4001_l3" if vrf == "red" else "vlan4002_l3")
        net.overlay("leaf-01", "red", "10.1.30.0/24", "leaf-02", "leaf-04")
        net.overlay("leaf-03", "blue", "10.1.10.0/24", "leaf-02", "leaf-04", interface="vlan4002_l3")
        result = net.trace(WEB1, "10.1.30.10", "red", "blue")
        self.assertEqual(way(result), f"leaf-01 > {MIDDLE} > leaf-02+leaf-04 > (External Gateway) > leaf-02+leaf-04 > {MIDDLE} > leaf-03")
        self.assertEqual((result["vrf"], result["inter_vrf"], result["egress_resolved"]), ("red -> blue", True, True))

    def test_an_address_that_a_switch_has_in_two_vrfs(self):
        """Asked for the one in "blue": the table of the source leads to the one in "red", and the page says so."""
        net = two_tenants()
        net.tables["leaf-03"]["vrf_loopbacks"] = {"red": ["10.7.7.7"], "blue": ["10.7.7.7"]}
        net.tables["leaf-03"]["addresses"] += [dict(ip="10.7.7.7", interface=vrf, vrf=vrf) for vrf in ("red", "blue")]
        net.tables["leaf-03"]["routes"]["red"] = []
        net.overlay("leaf-01", "red", "10.7.7.7", "leaf-03")
        for name in BORDERS:
            net.overlay(name, "blue", "10.7.7.7", "leaf-03", interface="vlan4002_l3")
        self.assertEqual(way(net.trace(WEB1, "10.7.7.7", "red", "red")), f"leaf-01 > {MIDDLE} > leaf-03")
        result = net.trace(WEB1, "10.7.7.7", "red", "blue")
        self.assertEqual((way(result), result["vrf"]), (f"leaf-01 > {MIDDLE} > leaf-03", "red"))
        row, = result["warnings"]
        self.assertEqual((row["code"], row["requested_vrf"], row["detected_vrf"]), ("destination_vrf_corrected", "blue", "red"))

    def test_a_leaked_route_keeps_its_header(self):
        """The page names the leak. An unread spine brings the other answer in, and that has no header."""
        net = two_tenants()
        net.tables["leaf-01"]["routes"]["blue"] = []
        net.route("leaf-01", "red", "10.1.20.0/24", (LOOPBACKS["leaf-03"], "vlan4002_l3"))
        net.neighbor("leaf-01", LOOPBACKS["leaf-03"], "vlan4002_l3", "blue")
        for without in ((), ("spine-01",)):
            for name in without:
                del net.tables[name]
            result = net.trace(WEB1, DB2, "red", "blue")
            self.assertEqual((way(result).split(" > ")[-1], result["route_leak"]["from_vrf"]), ("leaf-03", "blue"))

    def test_a_leaked_route_from_a_rack_that_did_not_answer(self):
        """Both switches of the host are as old. The path had the first one."""
        net = two_tenants()
        net.gateway("leaf-02", 10, "10.1.10.1")
        net.host("10.1.10.19", 10, {"leaf-01": "bond6", "leaf-02": "bond6"})
        for name in LEAVES[:2]:
            net.tables[name]["routes"]["blue"] = []
            net.route(name, "red", "10.1.20.0/24", (LOOPBACKS["leaf-03"], "vlan4002_l3"))
            net.neighbor(name, LOOPBACKS["leaf-03"], "vlan4002_l3", "blue")
            net.tables[name]["_collection"]["status"] = "stale"
        result = net.trace("10.1.10.19", DB2, "red", "blue")
        self.assertEqual((way(result), result["route_leak"]["from_vrf"]), (f"{WEST} > {MIDDLE} > leaf-03", "blue"))

    def test_a_hop_of_switches_that_route_and_switches_that_pass_on(self):
        """Half of it over the spines, half over a cable to a switch that routes: one hop names all of them."""
        net = tenant()
        net.cables += [("leaf-01", "swp30", "leaf-02", "swp30"), ("leaf-02", "swp31", "leaf-03", "swp31")]
        table = net.tables["leaf-01"]["routes"]
        table["red"] = [row for row in table["red"] if row["prefix"] != "10.1.20.0/24"]
        net.route("leaf-01", "red", "10.1.20.0/24", (LOOPBACKS["leaf-03"], "vlan4001_l3"), ("169.254.0.1", "swp30"))
        net.route("leaf-02", "red", "10.1.20.0/24", ("169.254.0.1", "swp31"))
        for answer in (net.trace, net.alone):
            result = answer(WEB1, DB2, "red")
            self.assertEqual((way(result), warning_codes(result)), (f"leaf-01 > leaf-02+{MIDDLE} > leaf-03", []))

    def test_a_table_that_nobody_expected_leaves_the_other_answer(self):
        """The check against the tables must not take a path away. The log of the web server has the reason."""
        net = tenant()
        for target, right in ((DB2, f"leaf-01 > {MIDDLE} > leaf-03"), ("198.51.100.7", f"leaf-01 > {MIDDLE} > {EDGE} > (External Network)")):
            result = net.trace(WEB1, target, "red", change=("            return follow_tables()\n", "            raise KeyError('ip')\n"))
            self.assertEqual(way(result), right)


class TheTablesAloneTests(unittest.TestCase):
    """The same questions to the new half only: where it overrules the other one, it must be right by itself."""

    def test_the_ways_of_an_ordinary_fabric(self):
        net = tenant()
        outside = f"leaf-01 > {MIDDLE} > {EDGE} > (External Network)"
        for source, target, right in ((WEB1, DB2, f"leaf-01 > {MIDDLE} > leaf-03"), (WEB1, "198.51.100.7", outside), (WEB1, "10.1.10.1", "leaf-01"),
                                      (WEB1, "10.1.20.1", f"leaf-01 > {MIDDLE} > leaf-03"), ("10.1.20.1", WEB1, f"leaf-03 > {MIDDLE} > leaf-01")):
            with self.subTest(source=source, target=target):
                result = net.alone(source, target, "red")
                self.assertEqual((way(result), warning_codes(result)), (right, []))
        # A server of the management network: every switch has it as a neighbor, and the tenant reaches it over the firewall
        for name in net.tables:
            net.neighbor(name, "198.51.100.50", "eth0", "mgmt")
        self.assertEqual(way(net.alone(WEB1, "198.51.100.50", "red")), outside)

    def test_who_a_host_is_and_where(self):
        net = tenant()
        mac = net.tables["leaf-01"]["mac"][0]["mac"]
        # It moved: a switch that did not answer since then still has it at a port
        net.tables["leaf-02"]["mac"].append(dict(mac=mac, interface="swp1", vlan="10"))
        net.neighbor("leaf-02", WEB1, "vlan10")
        net.tables["leaf-02"]["arp"][-1]["mac"] = mac
        net.gateway("leaf-02", 10, "10.1.10.1")
        net.overlay("leaf-02", "red", "10.1.20.0/24", "leaf-03")
        self.assertEqual(way(net.alone(WEB1, DB2, "red")).split(" > ")[0], WEST)
        net.tables["leaf-02"]["_collection"]["status"] = "stale"
        self.assertEqual(way(net.alone(WEB1, DB2, "red")), f"leaf-01 > {MIDDLE} > leaf-03")
        # Another tenant has the address as well
        net.tables["leaf-02"].update(arp=[], mac=[], _collection={"status": "current"})
        net.neighbor("leaf-02", WEB1, "vlan10", "blue")
        self.assertEqual(way(net.alone(WEB1, DB2, "red")), f"leaf-01 > {MIDDLE} > leaf-03")
        self.assertIn("is in VLAN 10 of leaf-02. No scanned switch has an address in its network", way(net.alone(WEB1, DB2, "blue")))
        self.assertEqual(way(net.alone(WEB1, DB2)), "ERROR no way")
        # Two machines in one VRF answer for it: nobody can say which one is meant
        net.tables["leaf-02"]["arp"][-1]["vrf"] = "red"
        self.assertEqual(way(net.alone(WEB1, DB2, "red")), "ERROR no way")
        # The management network is no way through the fabric
        for name in net.tables:
            net.neighbor(name, "192.0.2.50", "eth0", "mgmt")
            net.route(name, "mgmt", "192.0.2.0/24", ("", "eth0"), protocol="kernel")
        self.assertEqual(way(net.alone("192.0.2.50", DB2)), "ERROR no way")

    def test_the_gateway_of_a_host_is_its_own_leaf_when_that_has_one(self):
        """A stretched VLAN: every leaf has the gateway and the neighbor entry of the host."""
        net = FaultsThatLookedWholeTests.stretched(None)
        for name in LEAVES:
            net.overlay(name, "red", "0.0.0.0/0", *BORDERS)
        for name in BORDERS:
            net.route(name, "red", "0.0.0.0/0", ("192.0.2.9", "swp3"))
            net.neighbor(name, "192.0.2.9", "swp3")
        self.assertEqual(way(net.alone(WEB1, "198.51.100.7", "red")), f"{WEST} > {MIDDLE} > {EDGE} > (External Network)")
        # A second row of its MAC address, which does not say that it is of another VLAN
        net.tables["leaf-01"]["mac"].append(dict(mac="00:00:5e:01:0a:0c", interface="vxlan48", vlan="", remote=True, remote_vtep=PAIRS["border-01"]))
        result = net.alone(WEB1, WEB2, "red")
        self.assertEqual((way(result), warning_codes(result)), (f"{WEST} > {MIDDLE} > {EAST}", []))

    def test_an_entry_that_is_missing_while_the_mac_address_is_there(self):
        """EVPN brought the MAC address without the IP address: the leaf asks for it with the first packet."""
        net = FaultsThatLookedWholeTests.stretched(None)
        for name in LEAVES[:2]:
            net.gateway(name, 20, "10.1.20.1")
            net.tables[name]["arp"] = [row for row in net.tables[name]["arp"] if row["ip"] != WEB2]
            net.tables[name]["routes"]["red"] = [row for row in net.tables[name]["routes"]["red"] if row["prefix"] != WEB2]
        self.assertNotIn("path_not_confirmed", warning_codes(net.trace(DB1, WEB2, "red")))

    def test_a_route_from_the_table_of_another_vrf(self):
        """FRR writes a leaked network of the switch itself with the VRF as its interface."""
        net = tenant()
        net.gateway("leaf-01", 30, "10.1.30.1", "blue")
        net.host("10.1.30.10", 30, {"leaf-01": "swp7"}, vrf="blue")
        net.route("leaf-01", "red", "10.1.30.0/24", ("", "blue"))
        result = net.alone(WEB1, "10.1.30.10", "red", "blue")
        self.assertEqual((way(result), result["path"][1]["role"]), ("leaf-01", "source+destination"))
        # Over another switch: the next hop stays in the VRF that it comes from
        net = tenant()
        net.gateway("leaf-03", 30, "10.1.30.1", "blue")
        net.host("10.1.30.10", 30, {"leaf-03": "swp7"}, vrf="blue")
        net.neighbor("leaf-01", LOOPBACKS["leaf-03"], "vlan4002_l3", "blue")
        net.overlay("leaf-01", "red", "10.1.30.0/24", "leaf-03", interface="vlan4002_l3")
        result = net.alone(WEB1, "10.1.30.10", "red", "blue")
        self.assertEqual((way(result), result["vrf"]), (f"leaf-01 > {MIDDLE} > leaf-03", "red -> blue"))

    def test_a_next_hop_in_a_vlan_is_another_switch(self):
        """The default route leads to the address of a border on a VLAN that VXLAN stretches to it, or that a cable carries."""
        for far_end in (True, False):
            net = tenant()
            if not far_end:
                net.cables.append(("leaf-01", "swp60", "border-01", "swp60"))
            table = net.tables["leaf-01"]
            table["routes"]["red"] = [row for row in table["routes"]["red"] if row["prefix"] != "0.0.0.0/0"]
            net.gateway("leaf-01", 99, "10.1.99.1")
            net.gateway("border-01", 99, "10.1.99.5")
            net.route("leaf-01", "red", "0.0.0.0/0", ("10.1.99.5", "vlan99"))
            net.neighbor("leaf-01", "10.1.99.5", "vlan99")
            row = dict(mac="00:00:5e:00:fe:01", vlan="99", interface="swp60")
            table["mac"].append(dict(row, interface="vxlan48", remote=True, remote_vtep=LOOPBACKS["border-01"]) if far_end else row)
            with self.subTest(far_end=far_end):
                self.assertEqual(way(net.alone(WEB1, "198.51.100.7", "red")),
                                 f"leaf-01 > {MIDDLE} > border-01 > (External Network)" if far_end else "leaf-01 > border-01 > (External Network)")

    def test_an_mlag_pair_that_has_lost_its_peer(self):
        """border-02 has shut its port to the firewall and reaches it over the peerlink. It still "had" the way out."""
        net = tenant()
        net.cables.append(("border-01", "swp49", "border-02", "swp49"))
        net.cables.remove(("border-02", "swp3", "fw", "eth2"))
        for name in BORDERS:
            table = net.tables[name]
            net.gateway(name, 200, "10.9.9.1")
            table["bonds"] = {"peerlink": ["swp49"], "bond_fw": ["swp3"]}
            table["routes"]["red"] = [row for row in table["routes"]["red"] if row["prefix"] != "0.0.0.0/0"]
            net.route(name, "red", "0.0.0.0/0", ("10.9.9.9", "vlan200"))
            net.neighbor(name, "10.9.9.9", "vlan200")
            table["mac"].append(dict(mac="00:00:5e:00:fe:01", vlan="200", interface="bond_fw" if name == "border-01" else "peerlink"))
        net.tables["border-02"]["addresses"].append(dict(ip="10.7.7.7", interface="red", vrf="red"))
        for answer in (net.alone, net.trace):
            self.assertEqual(way(answer("10.7.7.7", "198.51.100.7", "red")), "border-02 > border-01 > (External Network)")
        # An address that both have: one of them knows the way to the host, the other one sends it to the firewall
        net.tables["border-02"]["routes"]["red"] = [row for row in net.tables["border-02"]["routes"]["red"] if row["prefix"] != "10.1.10.0/24"]
        result = net.alone("10.9.9.1", WEB1, "red")
        self.assertEqual(way(result), f"border-01 > {MIDDLE} > leaf-01")
        self.assertIn("border-01 also sends it to 10.9.9.9", messages(result))
        self.assertNotIn("path_not_confirmed", warning_codes(net.trace("10.9.9.1", WEB1, "red")))

    def test_a_vrf_with_another_name_at_the_other_end_of_a_cable(self):
        net = Net(["a:swp10 b:swp10", "a:swp1 x:eth0", "b:swp1 y:eth0"], {"a": "10.0.0.1", "b": "10.0.0.2"})
        for name, other, vrf, mine, theirs in (("a", "b", "red", "10.1.1", "10.1.2"), ("b", "a", "customer", "10.1.2", "10.1.1")):
            net.gateway(name, 10, mine + ".1", vrf)
            net.host(mine + ".10", 10, {name: "swp1"}, vrf=vrf)
            net.route(name, vrf, theirs + ".0/24", ("169.254.0.1", "swp10.100"))
            net.neighbor(name, "169.254.0.1", "swp10.100", vrf)
        result = net.alone("10.1.1.10", "10.1.2.10", "red", "customer")
        self.assertEqual((way(result), result["vrf"]), ("a > b", "red -> customer"))


def everywhere(vlans=((10, "red"), (20, "red")), vrf_names=("red",), cables=()):
    """NVIDIA's symmetric EVPN example: two racks and a border pair, and every switch has the gateway of every VLAN."""
    net = pairs(["border-01:swp3 fw:eth1", "border-02:swp3 fw:eth2", "leaf-01:swp49 leaf-02:swp49", "leaf-03:swp49 leaf-04:swp49",
                 "border-01:swp49 border-02:swp49", *cables])
    for name in PAIRS:
        net.tables[name]["bonds"]["peerlink"] = ["swp49"]
        for vlan, vrf in vlans:
            net.gateway(name, vlan, f"10.1.{vlan}.1", vrf)
        for number, vrf in enumerate(vrf_names):
            if name in BORDERS:
                net.route(name, vrf, "0.0.0.0/0", (f"192.0.2.{9 + 4 * number}", f"swp3.10{number}"))
                net.neighbor(name, f"192.0.2.{9 + 4 * number}", f"swp3.10{number}", vrf)
            else:
                net.overlay(name, vrf, "0.0.0.0/0", *BORDERS, interface=f"vlan400{number}_l3")
    return net


def attach(net, ip, vlan, ports, vrf="red", l3="vlan4000_l3", mac=None):
    """A host in the network of everywhere(): at these ports, on the peerlink of the other one of a pair, and far away for the rest."""
    first = next(iter(ports))
    beside = [name for name in PAIRS if PAIRS[name] == PAIRS[first] and name not in ports]
    far = [name for name in PAIRS if PAIRS[name] != PAIRS[first]]
    for name in net.tables:
        net.tables[name].setdefault("before", len(net.tables[name]["mac"]))
    net.host(ip, vlan, ports, far, dict.fromkeys([*ports, *beside, *far], vrf), PAIRS[first], vrf)
    own = "00:00:5e:%02x:%02x:%02x" % tuple(int(part) for part in ip.split(".")[1:])
    for name in beside:
        net.tables[name]["mac"].append(dict(mac=own, interface="peerlink", vlan=str(vlan)))
        net.tables[name]["arp"][-1].update(state="REACHABLE")
        net.tables[name]["arp"][-1].pop("extern_learn", None)
    for name in far:
        net.route(name, vrf, ip, (PAIRS[first], l3))
    for name, table in net.tables.items():
        for row in table["mac"][table.pop("before"):]:
            row["mac"] = mac or own
        for row in table["arp"]:
            if row["ip"] == ip and row["vrf"] == vrf:
                row["mac"] = mac or own
    return net


class TenantsWithOneAddressTests(unittest.TestCase):
    """Two tenants use the same addresses. A switch that has one of them in the other VRF is not meant."""

    def test_the_next_hop_of_one_is_the_gateway_of_the_other(self):
        """Red leaves over a firewall of its own at leaf-03 and leaf-04, 192.168.1.1. That is the gateway of blue on every switch."""
        net = everywhere(((10, "red"), (199, "blue")), ())
        for name in PAIRS:
            net.tables[name]["addresses"][-1]["ip"] = "192.168.1.1"
            net.tables[name]["routes"]["blue"][0]["prefix"] = "192.168.1.0/24"
            if name in LEAVES[2:]:
                net.gateway(name, 99, "192.168.1.3", "red")
                net.route(name, "red", "0.0.0.0/0", ("192.168.1.1", "vlan99"), protocol="static")
                net.neighbor(name, "192.168.1.1", "vlan99")
                net.tables[name]["mac"].append(dict(mac="00:00:5e:00:fe:01", interface="bond9", vlan="99"))
            else:
                net.overlay(name, "red", "0.0.0.0/0", "leaf-03", "leaf-04")
        attach(net, WEB1, 10, dict.fromkeys(LEAVES[:2], "bond1"))
        for answer in (net.trace, net.alone):
            self.assertEqual(way(answer(WEB1, "198.51.100.7", "red")), f"{WEST} > {MIDDLE} > {EAST} > (External Network)")
        # An address of that network: red has it on a VLAN, and hands nothing to a firewall that knows blue
        attach(net, "192.168.1.104", 199, dict.fromkeys(LEAVES[2:], "bond3"), "blue")
        self.assertIn("leaf-03 has no neighbor entry for 192.168.1.104", messages(net.trace(WEB1, "192.168.1.104", "red", "blue")))

    def test_the_firewall_of_a_tenant_has_the_address_of_a_loopback(self):
        """The underlay and the tenant are two worlds. The route was taken for one into a tunnel to leaf-02."""
        net = tenant()
        net.gateway("leaf-01", 99, "10.0.0.77")
        table = net.tables["leaf-01"]
        table["routes"]["red"] = [row for row in table["routes"]["red"] if row["prefix"] != "0.0.0.0/0"]
        net.route("leaf-01", "red", "0.0.0.0/0", (LOOPBACKS["leaf-02"], "vlan99"), protocol="static")
        net.neighbor("leaf-01", LOOPBACKS["leaf-02"], "vlan99")
        table["mac"].append(dict(mac="00:00:5e:00:fe:01", interface="swp9", vlan="99"))
        self.assertEqual(way(net.alone(WEB1, "198.51.100.7", "red")), "leaf-01 > (External Network)")

    def test_one_transfer_network_in_every_vrf(self):
        """Easy to remember, and allowed: 10.254.0.0/31 in each VRF between two switches."""
        for names, leg in ((("red", "blue"), "swp10.300{}"), (("red", "blue"), "vlan300{}"), (("red", "customer"), "vlan300{}")):
            net = Net(["a:swp10 b:swp10", "a:swp1 x:eth0", "b:swp1 y:eth0", "a:swp2 v:eth0", "b:swp2 w:eth0"], {"a": "10.0.0.1", "b": "10.0.0.2"})
            for number, far_name in enumerate(names):
                near_name = ("red", "blue")[number]
                for name, vrf, mine, theirs, last in (("a", near_name, 1, 2, 0), ("b", far_name, 2, 1, 1)):
                    vlan, port = f"10.{mine}.{number}", leg.format(number)
                    net.gateway(name, 10 + number, vlan + ".1", vrf)
                    net.host(vlan + ".10", 10 + number, {name: f"swp{number + 1}"}, vrf=vrf)
                    net.route(name, vrf, "10.254.0.0/31", ("", port), protocol="kernel")
                    net.tables[name]["addresses"].append(dict(ip=f"10.254.0.{last}", interface=port, vrf=vrf))
                    net.route(name, vrf, f"10.{theirs}.{number}.0/24", (f"10.254.0.{1 - last}", port))
                    net.neighbor(name, f"10.254.0.{1 - last}", port, vrf)
                    net.tables[name]["mac"].append(dict(mac="00:00:5e:00:fe:01", interface="swp10", vlan=f"300{number}"))
            # In the last round b has a VRF blue as well, and it is not the one at the other end of the VLAN
            net.route("b", "blue", "10.254.0.0/31", ("", "vlan3009"), protocol="kernel")
            for number, far_name in enumerate(names):
                with self.subTest(names, leg=leg, number=number):
                    result = net.alone(f"10.1.{number}.10", f"10.2.{number}.10", ("red", "blue")[number], far_name)
                    near_name = ("red", "blue")[number]
                    self.assertEqual((way(result), result.get("vrf")), ("a > b", near_name if near_name == far_name else f"{near_name} -> {far_name}"))

    def test_a_switch_has_the_address_of_the_host_in_the_other_vrf(self):
        """The way to the host of red ended on the leaf that has 10.1.20.12 in blue."""
        net = layer_2_leaves("red")
        net.gateway("leaf-03", 110, DB2, "blue")
        self.assertEqual(way(net.trace(WEB1, DB2, "red", "red")), f"{WEST} > {MIDDLE} > {EDGE} > {MIDDLE} > {EAST}")
        self.assertEqual(way(net.trace(DB1, DB2, "red", "red")), f"{WEST} > {MIDDLE} > {EAST}")
        # Nobody has it in red: then the one in blue is meant, and no way leads there
        net.tables["leaf-03"]["arp"], net.tables["leaf-04"]["arp"] = [], []
        for name in BORDERS:
            net.tables[name]["arp"] = [row for row in net.tables[name]["arp"] if row["ip"] != DB2]
        self.assertNotIn("leaf-03", way(net.trace(WEB1, DB2, "red", "blue")))

    def test_one_address_with_one_mac_address_in_both(self):
        """A virtual router: VRRP gives the group 10 of every tenant the same MAC address."""
        net = everywhere(((10, "red"), (20, "red"), (110, "blue")), ("red", "blue"))
        for name in PAIRS:
            net.tables[name]["addresses"][-1]["ip"] = "10.1.10.1"
            net.tables[name]["routes"]["blue"][0]["prefix"] = "10.1.10.0/24"
        attach(net, "10.1.10.254", 10, dict.fromkeys(LEAVES[:2], "bond1"), "red", "vlan4000_l3", "00:00:5e:00:01:0a")
        attach(net, "10.1.10.254", 110, dict.fromkeys(LEAVES[2:], "bond1"), "blue", "vlan4001_l3", "00:00:5e:00:01:0a")
        for answer in (net.trace, net.alone):
            for vrf, at in (("red", WEST), ("blue", EAST)):
                with self.subTest(vrf=vrf, answer=answer.__name__):
                    result = answer("10.1.10.254", "198.51.100.7", vrf)
                    self.assertEqual((way(result), warning_codes(result)), (f"{at} > {MIDDLE} > {EDGE} > (External Network)", []))

    def test_an_address_that_two_machines_have(self):
        """The path to it was clean, and the one from it refused without the reason."""
        net = attach(everywhere(), DB1, 20, dict.fromkeys(BORDERS, "bond2"))
        attach(net, "10.1.10.50", 10, dict.fromkeys(LEAVES[2:], "bond1"))
        for name in LEAVES[:2]:
            table = net.tables[name]
            table["mac"].append(dict(mac="00:00:5e:aa:00:01", interface="bond1", vlan="10"))
            table["arp"] = [row for row in table["arp"] if row["ip"] != "10.1.10.50"]
            table["routes"]["red"] = [row for row in table["routes"]["red"] if row["prefix"] != "10.1.10.50"]
            net.neighbor(name, "10.1.10.50", "vlan10")
            table["arp"][-1]["mac"] = "00:00:5e:aa:00:01"
        both = "10.1.10.50 has more than one MAC address in VRF red, 00:00:5e:01:0a:32 on leaf-03, leaf-04 and 00:00:5e:aa:00:01 on leaf-01, leaf-02."
        result = net.trace(DB1, "10.1.10.50", "red")
        self.assertEqual(way(result), f"{EDGE} > {MIDDLE} > {EAST}")
        self.assertEqual([(row["code"], row["message"]) for row in result["warnings"]], [("ambiguous_endpoint", both + " This is the way to one of them.")])
        for vrf in ("red", ""):
            self.assertEqual(net.trace("10.1.10.50", DB1, vrf)["error"], "Cannot tell which way is meant: " + both)
        # A switch that did not answer has an old entry: no second machine
        for name in LEAVES[:2]:
            net.tables[name]["_collection"]["status"] = "stale"
        self.assertNotIn("more than one", messages(net.trace(DB1, "10.1.10.50", "red")))


class SwitchesThatDidNotAnswerTests(unittest.TestCase):
    """NFA keeps the last tables of a switch. The host is where it was, as long as the others have it there."""

    def network(self, *stale):
        net = everywhere()
        for ip, vlan, ports in ((WEB1, 10, dict.fromkeys(LEAVES[:2], "bond1")), (DB1, 20, dict.fromkeys(LEAVES[:2], "bond2")),
                                ("10.1.10.15", 10, {"leaf-01": "swp7"}), (DB2, 20, dict.fromkeys(LEAVES[2:], "bond2"))):
            attach(net, ip, vlan, ports)
        for name in stale:
            net.tables[name]["_collection"]["status"] = "stale"
        return net

    def test_a_host_stays_on_its_own_switch(self):
        """Every switch has the gateway: the way led to another one of them and back."""
        for stale in ((), ("leaf-01",), LEAVES[:2]):
            net = self.network(*stale)
            for source, target, right in ((WEB1, DB1, WEST), (WEB1, DB2, f"{WEST} > {MIDDLE} > {EAST}"), (DB2, WEB1, f"{EAST} > {MIDDLE} > {WEST}"),
                                          ("10.1.10.15", DB2, f"leaf-01 > {MIDDLE} > {EAST}"), (DB2, "10.1.10.15", f"{EAST} > {MIDDLE} > leaf-01"),
                                          ("10.1.10.15", "198.51.100.7", f"leaf-01 > {MIDDLE} > {EDGE} > (External Network)")):
                with self.subTest(stale=stale, source=source, target=target):
                    result = net.trace(source, target, "red")
                    self.assertEqual(way(result), right)
                    self.assertNotIn("stale_endpoint_conflict", warning_codes(result))

    def test_a_switch_that_is_off(self):
        """The others have no route to its loopback any more: what it had at a port is where the others say, and a path over it is a memory."""
        net = self.network("leaf-01")
        for name, table in net.tables.items():
            if name != "leaf-01":
                table["routes"]["default"] = [row for row in table["routes"]["default"] if row["prefix"] != LOOPBACKS["leaf-01"] + "/32"]
        self.assertEqual(way(net.trace(WEB1, DB2, "red")), f"leaf-02 > {MIDDLE} > {EAST}")
        result = net.trace("10.1.10.15", DB2, "red")
        self.assertEqual(way(result), f"leaf-01 > {MIDDLE} > {EAST}")
        self.assertIn("No switch has a route to leaf-01 any more", messages(result))
        # One that has answered is not off, and one that never had routes to the others cannot be judged by them
        net.tables["leaf-01"]["_collection"]["status"] = "current"
        self.assertNotIn("switch_gone", warning_codes(net.trace("10.1.10.15", DB2, "red")))
        net.tables["leaf-01"]["_collection"]["status"] = "stale"
        net.tables["leaf-01"]["routes"]["default"] = []
        self.assertNotIn("switch_gone", warning_codes(net.trace("10.1.10.15", DB1, "red")))

    def test_a_vlan_of_one_rack(self):
        """No third switch has the MAC address, and nobody has it elsewhere."""
        net = self.network("leaf-01")
        for name in LEAVES[2:] + BORDERS:
            table = net.tables[name]
            for key, column in (("mac", "vlan"), ("arp", "interface")):
                table[key] = [row for row in table[key] if row[column] not in ("10", "20", "", "vlan10", "vlan20")]
        for source, right in ((WEB1, WEST), ("10.1.10.15", "leaf-01")):
            self.assertEqual(way(net.alone(source, DB1, "red")), right)

    def test_a_host_that_has_moved_since(self):
        net = self.network("leaf-01")
        attach(net, "10.1.10.16", 10, dict.fromkeys(LEAVES[2:], "bond4"))
        net.tables["leaf-01"]["mac"].append(dict(mac="00:00:5e:01:0a:10", interface="swp8", vlan="10"))
        self.assertEqual(way(net.trace("10.1.10.16", DB1, "red")), f"{EAST} > {MIDDLE} > {WEST}")
        # Another machine has the address since
        for row in net.tables["leaf-01"]["arp"]:
            if row["ip"] == "10.1.10.16":
                row.update(mac="00:00:5e:aa:00:16", state="REACHABLE")
        net.tables["leaf-01"]["mac"][-1]["mac"] = "00:00:5e:aa:00:16"
        self.assertEqual(way(net.alone("10.1.10.16", DB1, "red")), f"{EAST} > {MIDDLE} > {WEST}")

    def test_both_switches_of_a_host_with_multihoming(self):
        """No peerlink and no common address. The VLAN is in this rack only, and LLDP has the same server at both."""
        net = tenant()
        net.gateway("leaf-02", 10, "10.1.10.1")
        net.overlay("leaf-02", "red", "10.1.20.0/24", "leaf-03")
        net.cables += [("leaf-01", "swp6", "web-9", "eth0"), ("leaf-02", "swp6", "web-9", "eth1")]
        net.host("10.1.10.19", 10, {"leaf-01": "bond6", "leaf-02": "bond6"})
        for right in (WEST, "leaf-01"):
            net.tables["leaf-02"]["_collection"]["status"] = "stale"
            self.assertEqual(way(net.trace("10.1.10.19", DB2, "red")), f"{right} > {MIDDLE} > leaf-03")
            net.cables[-1] = ("leaf-02", "swp6", "web-8", "eth1")      # another machine: it was there before
        # Without LLDP of the server the route to it has both switches
        net.overlay("leaf-03", "red", "10.1.10.19", "leaf-01", "leaf-02")
        self.assertEqual(way(net.trace("10.1.10.19", DB2, "red")), f"{WEST} > {MIDDLE} > leaf-03")

    def test_a_gateway_that_did_not_answer(self):
        """It routes as before. Off, it does not."""
        net = layer_2_leaves("red")
        net.tables["border-01"]["_collection"]["status"] = "stale"
        self.assertEqual(way(net.trace(WEB1, DB2, "red")), f"{WEST} > {MIDDLE} > {EDGE} > {MIDDLE} > {EAST}")
        for name, table in net.tables.items():
            if name != "border-01":
                table["routes"]["default"] = [row for row in table["routes"]["default"] if row["prefix"] != LOOPBACKS["border-01"] + "/32"]
        self.assertEqual(way(net.trace(WEB1, DB2, "red")), f"{WEST} > {MIDDLE} > border-02 > {MIDDLE} > {EAST}")

    def test_one_of_two_far_ends_is_not_read(self):
        """EVPN multihoming: each switch of the host has a VTEP address of its own. Half of the traffic goes to the one without tables."""
        net = tenant()
        for name in ("leaf-01", "leaf-03"):
            net.gateway(name, 30, "10.1.30.1")
        net.host("10.1.30.10", 30, {"leaf-01": "swp5"}, ["leaf-03"], end=LOOPBACKS["leaf-01"])
        net.host("10.1.30.12", 30, {"leaf-03": "bond5"}, ["leaf-01"], end=[LOOPBACKS["leaf-03"], LOOPBACKS["leaf-04"]])
        net.cables.append(("leaf-04", "swp5", "other", "eth1"))
        del net.tables["leaf-04"]
        result = net.trace("10.1.30.10", "10.1.30.12", "red")
        self.assertEqual((way(result), warning_codes(result)), (f"leaf-01 > {MIDDLE} > leaf-03+leaf-04", ["switch_not_read"]))
        # A machine in two VLANs, and it is the other VLAN that leads there. The row of a far end names none
        both = net.tables["leaf-01"]["mac"]
        ends = [row for row in both if row.pop("remote_vteps", None)]
        both += [dict(ends[0], remote_vtep=LOOPBACKS["leaf-03"]), dict(ends[0], remote_vtep=LOOPBACKS["leaf-04"]), dict(ends[0], vlan="40")]
        both.remove(ends[0])
        result = net.trace("10.1.30.10", "10.1.30.12", "red")
        self.assertEqual((way(result), warning_codes(result)), (f"leaf-01 > {MIDDLE} > leaf-03", []))
        both[:] = [row for row in both if row["vlan"] != "40" and row.get("remote_vtep") not in LOOPBACKS.values()] + [
            dict(ends[0], remote_vteps=[LOOPBACKS["leaf-03"], LOOPBACKS["leaf-04"]])]
        # Neither of them
        del net.tables["leaf-03"]
        result = net.trace("10.1.30.10", "10.1.30.12", "red")
        self.assertEqual((way(result), result["vrf"]), (f"leaf-01 > {MIDDLE} > leaf-03+leaf-04", "red"))
        # The tables of an older version do not name the far ends
        for row in net.tables["leaf-01"]["mac"]:
            row.pop("remote_vteps", None)
        self.assertIn("leaf-01 has 10.1.30.12 behind vxlan48, and no scanned switch is its far end", messages(net.trace("10.1.30.10", "10.1.30.12", "red")))


    def test_one_of_an_mlag_pair_was_never_read(self):
        """The spines send to both alike, so it has the VTEP address and the host as well. It was "a longer way"."""
        net = attach(attach(everywhere(), WEB1, 10, dict.fromkeys(LEAVES[:2], "bond1")), WEB2, 10, dict.fromkeys(LEAVES[2:], "bond1"))
        for name in ("leaf-04", "spine-01"):
            del net.tables[name]
        result = net.alone(WEB1, WEB2, "red")
        self.assertEqual((way(result), warning_codes(result)), (f"{WEST} > {MIDDLE} > {EAST}", ["switch_not_read"]))

    def test_what_is_plugged_in_to_an_unread_switch_alone(self):
        """The other one of the pair has it on the peerlink, and it was drawn there, without a word."""
        net = everywhere()
        attach(net, DB2, 20, dict.fromkeys(LEAVES[2:], "bond2"))
        attach(net, WEB1, 10, {"leaf-01": "swp7"})
        # A firewall at border-01 alone, in a VLAN of both borders
        net.host("10.1.99.1", 99, {"border-01": "swp9"}, entries=dict.fromkeys(BORDERS, "red"))
        net.tables["border-02"]["mac"].append(dict(mac="00:00:5e:01:63:01", interface="peerlink", vlan="99"))
        for name in BORDERS:
            net.gateway(name, 99, "10.1.99.2")
            table = net.tables[name]["routes"]
            table["red"] = [row for row in table["red"] if row["prefix"] != "0.0.0.0/0"]
            net.route(name, "red", "0.0.0.0/0", ("10.1.99.1", "vlan99"))
        for name in ("leaf-01", "border-01"):
            del net.tables[name]
        result = net.trace(DB2, WEB1, "red")
        self.assertEqual((way(result), result["source_device"]), (f"{EAST} > {MIDDLE} > leaf-02 > leaf-01", "leaf-03, leaf-04"))
        self.assertIn("NFA has no tables of leaf-01", messages(result))
        self.assertIn(f"{WEB1} is behind leaf-01, and NFA has no tables of it", messages(net.trace(WEB1, DB2, "red")))
        result = net.trace(DB2, "198.51.100.7", "red")
        self.assertEqual(way(result), f"{EAST} > {MIDDLE} > border-02 > border-01 > (External Network)")
        self.assertIn("NFA has no tables of border-01", messages(result))

    def test_a_peerlink_without_lldp_is_no_port_of_a_host(self):
        net = attach(attach(everywhere(), WEB1, 10, {"leaf-01": "swp7"}), DB2, 20, dict.fromkeys(LEAVES[2:], "bond2"))
        net.cables = [cable for cable in net.cables if cable[1] != "swp49"]
        self.assertEqual(way(net.alone(WEB1, DB2, "red")), f"leaf-01 > {MIDDLE} > {EAST}")
        del net.tables["leaf-01"]
        self.assertNotIn("path", net.alone(WEB1, DB2, "red"))
        self.assertEqual(way(net.alone(DB2, WEB1, "red")), f"{EAST} > {MIDDLE} > leaf-01")

    def test_an_access_switch_below_a_pair_of_which_one_was_never_read(self):
        """LLDP shows the access switch below both, and the unread one was taken for the switch of the server."""
        net = attach(everywhere(cables=["access-01:swp51 leaf-01:swp9", "access-01:swp52 leaf-02:swp9"]), WEB2, 10, dict.fromkeys(LEAVES[2:], "bond1"))
        attach(net, DB2, 20, dict.fromkeys(LEAVES[2:], "bond2"))
        net.tables["access-01"] = dict(net.tables["spine-01"], routes={"default": [
            dict(prefix="10.9.9.0/24", nexthop="", interface="lo", protocol="kernel", metric="")]}, loopbacks=[], mac=[], arp=[])
        attach(net, WEB1, 10, dict.fromkeys(LEAVES[:2], "bond9"))
        net.tables["access-01"]["mac"] = [dict(mac="00:00:5e:01:0a:0b", interface="swp7", vlan="10")]
        for name in ("leaf-01", "leaf-02"):
            net.tables[name]["mac"] = [dict(row, interface="swp9") if row["interface"] == "bond9" else row for row in net.tables[name]["mac"]]
        self.assertEqual(way(net.trace(WEB2, WEB1, "red")), f"{EAST} > {MIDDLE} > {WEST} > access-01")
        del net.tables["leaf-02"]
        result = net.trace(WEB2, WEB1, "red")
        self.assertEqual((way(result), warning_codes(result)), (f"{EAST} > {MIDDLE} > {WEST} > access-01", ["switch_not_read"]))
        # Over its leaf, which routes into the VLAN of the server
        result = net.trace(DB2, WEB1, "red")
        self.assertEqual([(hop["device"], hop.get("label")) for hop in result["path"][3:5]], [("leaf-01", "Gateway"), ("access-01", None)])
        # Nor the access switch itself: it is in the list of devices, or LLDP names a machine like any other
        net.listed = [*PAIRS, *SPINES, "access-01"]
        del net.tables["access-01"]
        self.assertEqual(way(net.trace(WEB2, WEB1, "red")), f"{EAST} > {MIDDLE} > leaf-01 > access-01")
        net.listed = [*PAIRS, *SPINES]
        self.assertNotIn("access-01", way(net.trace(WEB2, WEB1, "red")))

    def test_a_host_at_a_rack_that_was_never_read(self):
        """Its gateway is on border-01, and it was drawn there."""
        net = layer_2_leaves("red", gateways=["border-01"])
        net.host("10.1.10.99", 10, {"border-01": "swp9"}, entries={"border-01": "red"})
        for name in LEAVES[:2]:
            del net.tables[name]
        result = net.trace(WEB1, "10.1.10.99", "red")
        self.assertIn(f"{WEB1} is behind VTEP 10.0.1.12, which no scanned switch has", messages(result))
        # With a gateway on every switch nobody takes the host for its own. It is not "outside the fabric" either
        net = attach(attach(everywhere(), WEB1, 10, dict.fromkeys(LEAVES[:2], "bond1")), WEB2, 10, dict.fromkeys(LEAVES[2:], "bond1"))
        for name in LEAVES[:2]:
            del net.tables[name]
        result = net.trace(WEB1, WEB2, "red")
        self.assertEqual(result["error"], f"Source IP {WEB1} not found in any device.")
        self.assertIn(f"{WEB1} is behind VTEP 10.0.1.12, which no scanned switch has", messages(result))

    def test_a_spine_and_a_border_that_were_never_read(self):
        """Nobody is known to have the VTEP address of the border, and the spine was taken for it."""
        net = tenant()
        for name in ("spine-01", "border-02"):
            del net.tables[name]
        result = net.trace(WEB1, "198.51.100.7", "red")
        self.assertEqual(way(result), f"leaf-01 > {MIDDLE} > border-01 > (External Network)")
        self.assertIn("NFA has no tables of border-02, which gets a part of it", messages(result))
        del net.tables["border-01"]
        result = net.trace(WEB1, "198.51.100.7", "red")
        self.assertEqual((way(result), result["path"][-2]["label"]), (f"leaf-01 > spine-02 > {EDGE}", "Not read by NFA"))


class BetweenTwoTenantsTests(unittest.TestCase):
    def test_nothing_is_known_of_the_borders(self):
        """Two switches were "Source & Border Leaf" and "Destination & Border Leaf", without a warning."""
        net = two_tenants()
        for name in BORDERS:
            del net.tables[name]
        result = net.trace(WEB1, DB2, "red", "blue")
        self.assertEqual((way(result), result["path"][-2]["label"]), (f"leaf-01 > {MIDDLE} > {EDGE}", "Not read by NFA"))
        self.assertEqual((result["vrf"], result["egress_resolved"], warning_codes(result)), ("red -> blue", False, ["switch_not_read"]))

    def test_nothing_is_known_of_the_switch_of_the_destination(self):
        """It was a way to the "External Network". The borders have the host in their tables."""
        net = two_tenants()
        for name in BORDERS:
            net.gateway(name, 20, "10.1.20.1", "blue")
            net.tables[name]["arp"].append(dict(ip=DB2, mac="00:00:5e:01:14:0c", interface="vlan20", vrf="blue", state="NOARP", extern_learn=True))
            net.tables[name]["mac"].append(dict(mac="00:00:5e:01:14:0c", interface="vxlan48", vlan="20", remote=True))
        del net.tables["leaf-03"]
        result = net.trace(WEB1, DB2, "red", "blue")
        self.assertNotIn("path", result)
        self.assertIn("border-01, border-02 send it to fw, which is no switch of NFA", messages(result))

    def test_the_firewall_of_the_other_tenant_is_at_a_switch_without_tables(self):
        """Blue leaves over leaf-04, and that was never read. The way in was drawn over the borders of red."""
        net = two_tenants()
        table = net.tables["leaf-03"]["routes"]
        table["blue"] = [row for row in table["blue"] if row["prefix"] != "0.0.0.0/0"]
        net.overlay("leaf-03", "blue", "0.0.0.0/0", "leaf-04", interface="vlan4002_l3")
        del net.tables["leaf-04"]
        result = net.trace(WEB1, DB2, "red", "blue")
        self.assertEqual(warning_codes(result), ["path_not_confirmed"])
        self.assertIn(f"the way back from {DB2} leads to leaf-04, and NFA has no tables of it", messages(result))

    def test_a_tenant_without_a_way_out(self):
        """Nothing leads from a firewall into it, and the way back was drawn all the same."""
        net = two_tenants()
        self.assertEqual(warning_codes(net.trace(WEB1, DB2, "red", "blue")), [])
        table = net.tables["leaf-03"]["routes"]
        table["blue"] = [row for row in table["blue"] if row["prefix"] != "0.0.0.0/0"]
        result = net.trace(WEB1, DB2, "red", "blue")
        self.assertEqual(warning_codes(result), ["path_not_confirmed"])
        self.assertIn("leaf-03 has no usable route to 10.1.10.11 in VRF blue", messages(result))

    def test_the_destination_on_one_switch_of_a_pair(self):
        """Blue has its firewall at the other rack. The part over the peerlink kept the wrong borders in the answer."""
        net = everywhere(((10, "red"), (30, "blue")), ("red",))
        attach(net, WEB1, 10, dict.fromkeys(BORDERS, "bond1"))
        net.cables += [("leaf-01", "swp3", "fw", "eth3"), ("leaf-02", "swp3", "fw", "eth4")]
        for name in PAIRS:
            if name in LEAVES[:2]:
                net.route(name, "blue", "0.0.0.0/0", ("192.0.2.30", "swp3"))
                net.neighbor(name, "192.0.2.30", "swp3", "blue")
            else:
                net.overlay(name, "blue", "0.0.0.0/0", *LEAVES[:2], interface="vlan4009_l3")
        attach(net, "10.1.30.12", 30, {"leaf-03": "swp6"}, "blue", "vlan4009_l3")
        result = net.trace(WEB1, "10.1.30.12", "red", "blue")
        self.assertEqual(way(result), f"{EDGE} > (External Gateway) > {WEST} > {MIDDLE} > leaf-03")
        self.assertEqual(messages(result), "Not every branch is shown: a longer way leads over leaf-04.")

    def test_a_firewall_that_does_not_answer(self):
        """LLDP still shows it, and half of the traffic is lost at the other border."""
        net = two_tenants()
        for row in net.tables["border-02"]["arp"]:
            row.update(mac="", state="FAILED")
        for target, vrf in (("198.51.100.7", ""), (DB2, "blue")):
            result = net.trace(WEB1, target, "red", vrf)
            self.assertIn("border-02 gets no answer from 192.0.2.9", messages(result))
        for row in net.tables["border-01"]["arp"]:
            row.update(mac="", state="FAILED")
        self.assertIn("border-01 gets no answer from 192.0.2.9; border-02 gets no answer from 192.0.2.9", messages(net.trace(WEB1, "198.51.100.7", "red")))

    def test_a_firewall_without_lldp_at_the_switch_of_both_hosts(self):
        net = Net(["leaf-01:swp1 web:eth0"], {"leaf-01": "10.0.0.1"})
        for vlan, vrf, leg in ((10, "red", "swp5.10"), (30, "blue", "swp5.20")):
            net.gateway("leaf-01", vlan, f"10.1.{vlan}.1", vrf)
            net.host(f"10.1.{vlan}.10", vlan, {"leaf-01": f"bond{vlan}"}, vrf=vrf)
            net.route("leaf-01", vrf, "0.0.0.0/0", ("192.0.2.1", leg))
            net.neighbor("leaf-01", "192.0.2.1", leg, vrf)
        result = net.trace("10.1.10.10", "10.1.30.10", "red", "blue")
        self.assertEqual([(hop["device"], hop.get("label")) for hop in result["path"][1:-1]], [
            ("leaf-01", "Source & Border Leaf"), ("External Gateway", None), ("leaf-01", "Destination & Border Leaf")])

    def test_the_other_tenant_has_the_network_of_the_source(self):
        """The answer never gets to the firewall. Or it takes a leak, and nobody knows where the firewall hands the traffic over."""
        net = two_tenants()
        net.gateway("leaf-03", 11, "10.1.10.1", "blue")
        self.assertIn("leaf-03 has no neighbor entry for 10.1.10.11", messages(net.trace(WEB1, DB2, "red", "blue")))
        net = two_tenants()
        net.tables["leaf-01"]["routes"]["blue"] = []
        net.route("leaf-01", "blue", "10.1.10.0/24", ("", "red"))
        net.overlay("leaf-03", "blue", "10.1.10.0/24", "leaf-01", interface="vlan4002_l3")
        self.assertIn(f"the way back from {DB2} leads to no firewall", messages(net.trace(WEB1, DB2, "red", "blue")))

    def test_a_firewall_in_a_vlan_that_every_leaf_has(self):
        """A static default route on every leaf to its address at leaf-03 and leaf-04, which only bridge to it."""
        net = everywhere(((10, "red"), (99, "red"), (30, "blue"), (98, "blue")), ())
        attach(net, WEB1, 10, dict.fromkeys(LEAVES[:2], "bond1"))
        attach(net, "10.1.30.10", 30, dict.fromkeys(BORDERS, "bond3"), "blue")
        for vlan, vrf in ((99, "red"), (98, "blue")):
            attach(net, f"10.1.{vlan}.9", vlan, dict.fromkeys(LEAVES[2:], "bond9"), vrf)
            for name in PAIRS:
                net.route(name, vrf, "0.0.0.0/0", (f"10.1.{vlan}.9", f"vlan{vlan}"), protocol="static")
        for gone in (None, ("leaf-03", "swp51", "spine-01", "swp3")):
            if gone:        # one row of LLDP is missing, and the leaf itself was the border again
                net.cables.remove(gone)
            self.assertEqual(way(net.trace(WEB1, "198.51.100.7", "red")), f"{WEST} > {MIDDLE} > {EAST} > (External Network)")
            result = net.trace(WEB1, "10.1.30.10", "red", "blue")
            self.assertEqual(way(result), f"{WEST} > {MIDDLE} > {EAST} > (External Gateway) > {EAST} > {MIDDLE} > {EDGE}")
            self.assertEqual("spine-01 sends it out of swp3, where LLDP shows no neighbor" in messages(result), bool(gone))

    def test_a_leak_on_the_gateways(self):
        """The VRF changes there: red up to the gateway, blue behind it."""
        net = layer_2_leaves("red")
        for name in BORDERS:
            table = net.tables[name]
            table["routes"]["blue"] = [row for row in table["routes"]["red"] if row["prefix"] == "10.1.20.0/24"]
            table["routes"]["red"] = [row for row in table["routes"]["red"] if row["prefix"] != "10.1.20.0/24"]
            net.route(name, "red", "10.1.20.0/24", ("", "blue"))
            for row in [*table["addresses"], *table["arp"]]:
                if row["interface"].startswith("vlan20"):
                    row["vrf"] = "blue"
        result = net.trace(WEB1, DB2, "red", "blue")
        self.assertEqual((way(result), result["vrf"], warning_codes(result)), (f"{WEST} > {MIDDLE} > {EDGE} > {MIDDLE} > {EAST}", "red -> blue", []))
        self.assertEqual([hop["vrf"] for hop in result["path"][1:-1]], ["red", "red", "red", "blue", "blue"])


class FromASwitchTests(unittest.TestCase):
    """Ask-AI can ask from a switch on. In a routed fabric it got that one switch back, as if the path ended there."""

    def test_over_all_next_hops_and_ports(self):
        net = routed()
        for target, right in (("10.1.30.11", f"leaf-01 > {MIDDLE} > leaf-02"), ("10.0.0.3", f"leaf-01 > {MIDDLE} > leaf-03"),
                              ("198.51.100.7", f"leaf-01 > {MIDDLE} > {EDGE} > (External Network)")):
            with self.subTest(target=target):
                self.assertEqual(way(net.trace_from_switch("leaf-01", target)), right)
        self.assertEqual(way(layer_2_leaves("red").trace_from_switch("border-01", DB2, "red")), f"border-01 > {MIDDLE} > {EAST}")
        self.assertEqual(way(tenant().trace_from_switch("leaf-01", DB2, "red")), f"leaf-01 > {MIDDLE} > leaf-03")

    def test_into_another_vrf_over_the_firewall(self):
        """The VRF of the address is not named, and is another one than that of the question."""
        result = two_tenants().trace_from_switch("leaf-01", DB2, "red")
        self.assertEqual((way(result), result["vrf"]), (f"leaf-01 > {MIDDLE} > {EDGE} > (External Gateway) > {EDGE} > {MIDDLE} > leaf-03", "red -> blue"))

    def test_where_it_breaks_off(self):
        net = routed()
        for spine in SPINES:
            table = net.tables[spine]["routes"]
            table["default"] = [row for row in table["default"] if row["prefix"] != "10.1.30.0/24" and row["prefix"] != "0.0.0.0/0"]
        result = net.trace_from_switch("leaf-01", "10.1.30.11")
        self.assertIn("No way from leaf-01 to 10.1.30.11 in VRF default", result["error"])
        self.assertIn("spine-01 has no usable route to 10.1.30.11 in VRF default", messages(result))
        # The VRF was not named
        self.assertIn("It has a route to it in VRF red", tenant().trace_from_switch("leaf-01", DB2)["error"])


class FaultsThatLookedWholeTests(unittest.TestCase):
    def stretched(self, joined=True, silent=False):
        """VLAN 10 on both racks with a gateway on every leaf, and VLAN 20 that is joined in any case."""
        net = pairs()
        net.host(DB1, 20, dict.fromkeys(LEAVES[:2], "bond2"), LEAVES[2:], end=PAIRS["leaf-01"])
        net.host(DB2, 20, dict.fromkeys(LEAVES[2:], "bond2"), LEAVES[:2], end=PAIRS["leaf-03"])
        for name in LEAVES:
            net.gateway(name, 10, "10.1.10.1")
        for ip, rack in ((WEB1, LEAVES[:2]), (WEB2, LEAVES[2:])):
            far = [name for name in LEAVES if name not in rack]
            here = joined and not (silent and ip == WEB2)
            net.host(ip, 10, dict.fromkeys(rack, "bond1"), far if here else [], end=PAIRS[rack[0]] if here else "",
                     entries=None if here else dict.fromkeys(rack, "red"))
            for name in far if here else []:
                net.route(name, "red", ip, (PAIRS[rack[0]], "vlan4001_l3"))
        if silent:
            for name in LEAVES:
                net.tables[name]["mac"] = [row for row in net.tables[name]["mac"] if row["mac"] != "00:00:5e:01:0a:0c"]
        return net

    def test_a_vlan_that_is_not_joined(self):
        """Both leaves have the network, so each keeps the traffic in it, and there the host is unknown."""
        self.assertEqual(warning_codes(self.stretched().trace(WEB1, WEB2, "red")), [])
        net = self.stretched(joined=False)
        result = net.trace(WEB1, WEB2, "red")
        self.assertEqual(warning_codes(result), ["path_not_confirmed"])
        self.assertIn("leaf-01 has no neighbor entry for 10.1.10.12", messages(result))
        net.tables["leaf-01"]["arp"].append(dict(ip=WEB2, mac="", interface="vlan10", vrf="red", state="FAILED"))
        self.assertIn("leaf-01 gets no answer from 10.1.10.12", messages(net.trace(WEB1, WEB2, "red")))

    def test_an_address_that_nobody_asked_for_yet(self):
        """Two switches share a VLAN without EVPN, or the address is one of the other switch: no news in a neighbor table."""
        net = Net(["core-01:swp1 dist-01:swp5", "core-01:swp2 dist-02:swp5", "dist-01:swp49 dist-02:swp49", "dist-01:swp1 web-1:eth0",
                   "core-01:swp3 client:eth0"], {"core-01": "10.0.0.1", "dist-01": "10.0.0.2", "dist-02": "10.0.0.3"})
        for number, name in enumerate(("dist-01", "dist-02"), 2):
            net.gateway(name, 10, f"10.1.10.{number}", "default", "10.1.10.1")
            net.tables[name]["bonds"]["peerlink"] = ["swp49"]
        net.spread("10.1.10.0/24", ["dist-01", "dist-02"])
        net.gateway("core-01", 40, "10.1.40.1", "default")
        net.host(CLIENT, 40, {"core-01": "swp3"}, vrf="default")
        net.host(WEB1, 10, {"dist-01": "swp1"}, vrf="default")
        for target in (WEB1, "10.1.10.2"):
            with self.subTest(target=target):
                result = net.trace(CLIENT, target, "default")
                self.assertEqual(way(result), "core-01 > dist-01")
                self.assertNotIn("path_not_confirmed", warning_codes(result))

    def test_a_host_that_is_off(self):
        """Its leaves remember the neighbor for hours, and no port has the MAC address any more."""
        net = self.stretched(silent=True)
        for source, target in ((WEB1, WEB2), (WEB2, WEB1)):
            with self.subTest(source=source):
                result = net.trace(source, target, "red")
                self.assertIn("endpoint_silent", warning_codes(result))
                self.assertIn("No port of leaf-03, leaf-04 has the MAC address of 10.1.10.12.", messages(result))

    def test_a_bond_with_one_link_is_no_loop(self):
        """leaf-03 has the host behind the peerlink then. The two ways meet again, none comes back."""
        net = self.stretched()
        net.cables.append(("leaf-03", "swp49", "leaf-04", "swp49"))
        for name in ("leaf-03", "leaf-04"):
            net.tables[name]["bonds"]["peerlink"] = ["swp49"]
        row = next(row for row in net.tables["leaf-03"]["mac"] if row["mac"] == "00:00:5e:01:0a:0c")
        row["interface"] = "peerlink"
        result = net.trace(WEB1, WEB2, "red")
        self.assertEqual(way(result), f"{WEST} > {MIDDLE} > leaf-04")
        self.assertNotIn("comes back", messages(result))


if __name__ == "__main__":
    unittest.main()
