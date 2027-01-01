#!/usr/bin/env python3
"""What every switch of a VNI has to have alike, and what one switch alone may have.

The gateway of a VNI typed wrong on one leaf is a fault that travels with the server: behind that
leaf it reaches nobody, behind every other one all is well. Ports, sessions and VNIs look healthy
everywhere. Two switches with one router ID, one VTEP address or one link net are such faults too.

Two sites or two pods have gateways and L3VNIs of their own on purpose. What tells them apart are
their spines: a leaf is compared with those that have a spine in common with it.

Everything here comes from the configurations that NFA collects, lines of ``nv config show -o
commands``. Only the lines below are read, and none of them can hold a secret.
"""

import ipaddress
import re
from collections import Counter, defaultdict

LINE = re.compile(r"^nv set (?:" + "|".join((
    r"bridge domain \S+ (?:vlan (?P<vlan>[\d,-]+) vni (?P<vni>\d+|auto)|vlan-vni-offset (?P<offset>\d+))",
    r"interface (?P<port>\S+) (?:(?:ip|ipv4|ipv6) )?(?:vrf (?P<port_vrf>\S+)|vrr address (?P<gateway>\S+)|vrr (?P<gateway_mac>mac-(?:address|id) \S+)|address (?P<address>\S+))",
    r"vrf (?P<vrf>\S+) evpn vni (?P<l3vni>\d+)",
    r"system global (?P<fabric>fabric-mac \S+|fabric-id \d+)",
    r"nve vxlan (?:source address (?P<vtep>\S+)|mlag shared-address (?P<shared>\S+))",
    r"router bgp router-id (?P<router>\S+)")) + r")[ \t]*$", re.M)
# An address of IPv6 is brought in leaf by leaf: it is no other gateway than that of IPv4
SAME = (("VRF", "VRF"), ("net", "subnet"), ("net6", "IPv6 subnet"), ("gateway", "gateway"), ("gateway6", "IPv6 gateway"), ("gateway_mac", "gateway MAC"))


def _network(text):
    try:
        return ipaddress.ip_interface(text)
    except ValueError:
        return None


def _gateway_mac(written, fabric):
    """As NVUE makes it: of the number, else the address, else that of the fabric, else of the number of the fabric."""
    own = {value for value in written if value not in ("mac-id none", "mac-address auto")}
    for value in sorted(own, reverse=True) + [fabric.get("fabric-mac"), "fabric-id " + fabric.get("fabric-id", "1")]:
        what, _, value = (value or "").partition(" ")
        if what and value != "none":
            return value if what in ("mac-address", "fabric-mac") else f"00:00:5e:00:01:{int(value):02x}"


def facts(text, expand):
    """One configuration: {"vnis": {VNI: {each of SAME}}, "vrfs": {VRF: L3VNI}, "own": {kind: address}, "vtep": whether it has VNIs,
    "links": [(VRF, net, port, address)]}. ``expand`` turns "vlan10,20" into its names."""
    vlans, ports, vrfs, shared = {}, defaultdict(lambda: defaultdict(set)), {}, set()
    offset, fabric, own = 0, {}, {}
    for found in LINE.finditer(text):
        row = found.groupdict()
        if row["vlan"]:
            for name in expand("vlan" + row["vlan"]):
                vlans[name] = row["vni"]
        elif row["offset"]:
            offset = int(row["offset"])
        elif row["port"]:
            for name in expand(row["port"]):
                for key, column in (("VRF", "port_vrf"), ("gateway", "gateway"), ("gateway_mac", "gateway_mac"), ("address", "address")):
                    if row[column]:
                        ports[name][key].add(row[column].lower() if column == "gateway_mac" else row[column])
        elif row["vrf"]:
            vrfs[row["vrf"]] = row["l3vni"]
        elif row["fabric"]:
            fabric[row["fabric"].split()[0]] = row["fabric"].lower() if row["fabric"].startswith("fabric-mac") else row["fabric"].split()[1]
        elif row["shared"]:
            shared.add(row["shared"])
        elif row["vtep"]:
            own["VTEP address"] = row["vtep"]
        elif row["router"]:
            own["router ID"] = row["router"]
    vnis, links = {}, []
    for name, number in vlans.items():
        svi = ports.get(name)
        # A switch that only bridges the VNI has no address there, and nothing to compare
        if svi and (svi["address"] or svi["gateway"]):
            # Without a gateway it may be in another VRF: its address is for a DHCP relay, and the border routes
            known = {"VRF": svi["VRF"] or {"default"}, "gateway_mac": {_gateway_mac(svi["gateway_mac"], fabric)}} if svi["gateway"] else {}
            for end, version in (("", 4), ("6", 6)):
                known["gateway" + end] = {address for address in svi["gateway"] if (":" in address) == (version == 6)}
                known["net" + end] = {str(found.network) for found in map(_network, svi["address"] | svi["gateway"]) if found and found.version == version}
            vnis[number if number != "auto" else str(int(name[4:]) + offset)] = {key: ", ".join(sorted(values)) for key, values in known.items() if values}
    for name, port in ports.items():
        for address in map(_network, port["address"]) if re.match(r"swp|bond", name) else ():
            if address and address.network.num_addresses in (2, 4):
                links.append((next(iter(port["VRF"]), "default"), str(address.network), name, str(address.ip)))
    lo = {str(found.ip) for found in map(_network, ports["lo"]["address"]) if found} if "lo" in ports else set()
    if own.get("VTEP address") in shared:
        del own["VTEP address"]
    return {"vnis": vnis, "vrfs": vrfs, "own": own, "links": links, "lo": sorted(lo), "vtep": bool(vlans or vrfs)}


def _names(hosts):
    return ", ".join(hosts[:3]) + (f" (+{len(hosts) - 3} more)" if len(hosts) > 3 else "")


def _beside(switches, fabrics, peers):
    """{switch: (those that it is compared with, whether these are known to be one site)}.

    They have an EVPN neighbor in common that is no VTEP itself, a spine. Where the leaves have their
    sessions with each other, or where nobody knows them, it is the whole fabric.
    """
    behind, spines = defaultdict(set), {}
    for host in switches:
        spines[host] = frozenset(peer for peer in peers.get(host, ()) if not switches.get(peer, {}).get("vtep"))
        for spine in spines[host]:
            behind[spine].add(host)
    sites = {found: frozenset().union(*(behind[spine] for spine in found)) for found in set(spines.values()) if found}
    whole = defaultdict(set)
    for host in switches:
        whole[fabrics.get(host, "")].add(host)
    whole = {name: frozenset(hosts) for name, hosts in whole.items()}
    return {host: (sites[found], True) if found else (whole[fabrics.get(host, "")], False) for host, found in spines.items()}


def _differences(rows, beside):
    """Of (what it is, its name, {switch: value}, {switch: how it is written}) those that a switch has otherwise than most of those beside it,
    one finding for all that the same switches have different.

    Two things that have nothing to do with each other are no typing error on several switches, or on one
    that nobody knows the spines of: they are another site, behind the same route reflectors for one.
    """
    found, things = {}, defaultdict(set)
    for kind, name, values, written in rows:
        if len(set(values.values())) < 2:
            continue
        counted, wrong = {}, defaultdict(lambda: defaultdict(list))
        for host, value in sorted(values.items()):
            near, known = beside[host]
            if near not in counted:
                counted[near] = Counter(values[other] for other in near if other in values)
            most = min(counted[near].items(), key=lambda item: (-item[1], item[0]))[0]
            # The value of the most is taken for the right one. Two halves of a fabric without spines are two sites
            if value != most and (known or counted[near][value] == 1):
                wrong[near, most][written[host]].append(host)
        for (near, most), odd in wrong.items():
            for hosts in odd.values():
                for host in hosts:
                    things[host].add("address" if "MAC" not in kind and ("gateway" in kind or "subnet" in kind) else "VRF" if kind != "gateway MAC" else kind)
            others = sorted(host for host in near if values.get(host) == most)
            found.setdefault((kind, tuple(host for _value, hosts in sorted(odd.items()) for host in hosts)), []).append(
                (name, sorted(odd.items()), written[others[0]], others))
    for (kind, switches), cases in found.items():
        if (len(switches) > 1 or not beside[switches[0]][1]) and all(len(things[host]) > 1 for host in switches):
            continue
        name, odd, most, others = cases[0]
        more = f" (+{len(cases) - 1} more)" if len(cases) > 1 else ""
        yield {"check": "not-the-same", "name": f"{name} {kind}", "device_a": switches[0], "port_a": name, "value_a": f"{kind} {odd[0][0]}",
               "device_b": others[0], "port_b": name, "value_b": f"{kind} {most}",
               "detail": f"{name}{more}: {kind} " + ", ".join(f"{value} on {_names(hosts)}" for value, hosts in odd)
                         + f", {most} on " + (others[0] if len(others) == 1 else f"{len(others)} others")}


def _twice(switches):
    """A router ID or a VTEP address of two switches; a loopback address too, where it is the router ID of one of them: others can be shared on purpose."""
    owners = defaultdict(lambda: defaultdict(set))
    for host, known in switches.items():
        for kind, value in known["own"].items():
            owners[value][kind].add(host)
        for value in known["lo"]:
            owners[value]["loopback address"].add(host)
    for value, kinds in sorted(owners.items()):
        for kind in ("router ID", "VTEP address", "loopback address"):
            hosts = sorted(kinds[kind])
            if len(hosts) > 1 and (kind != "loopback address" or kinds["router ID"]):
                yield {"check": "used-twice", "name": f"{kind} {value}", "device_a": hosts[0], "port_a": kind, "value_a": value, "device_b": hosts[1], "port_b": kind, "value_b": value,
                       "detail": f"{kind} {value} on {_names(hosts)}"}
                break       # one mistake in a template, and not three rows for it


def _link_nets(switches, neighbors, names):
    """A link net that is on more than one link. ``neighbors``: {(switch, port): (switch, port)} as LLDP sees them, ``names``: of all switches."""
    nets = defaultdict(list)
    for host, known in sorted(switches.items()):
        for vrf, net, port, address in known["links"]:
            nets[vrf, net].append((host, port, address))
    for (vrf, net), ends in sorted(nets.items()):
        where = ", ".join(f"{host} {port} {address}" for host, port, address in ends[:4]) + (f" (+{len(ends) - 4} more)" if len(ends) > 4 else "")
        (one, other) = (ends[0][:2], ends[1][:2]) if len(ends) > 1 else (None, None)
        # Only what LLDP says of one of the two ports itself: a link that is down says nothing, and the box of a carrier is on the way
        elsewhere = len(ends) == 2 and any(a in neighbors and neighbors[a] != b and neighbors[a][0] in names for a, b in ((one, other), (other, one)))
        if len(ends) > 2 or len(ends) == 2 and (ends[0][2] == ends[1][2] or elsewhere):
            yield {"check": "used-twice", "name": f"link net {net}" + ("" if vrf == "default" else f" in VRF {vrf}"), "device_a": ends[0][0], "port_a": ends[0][1], "value_a": ends[0][2],
                   "device_b": ends[1][0], "port_b": ends[1][1], "value_b": ends[1][2],
                   "detail": f"link net {net} " + ("is on two links" if elsewhere and ends[0][2] != ends[1][2] else "has one address twice" if len(ends) == 2 else f"is on {len(ends)} ports") + f": {where}"}


def findings(switches, neighbors=None, fabrics=None, peers=None, networks=None):
    """All of it: [{"check", "name", "device_a", "port_a", "value_a", "device_b", "port_b", "value_b", "detail"}].

    ``switches``: {name: facts()}. ``fabrics``: {name: its EVPN fabric}; two that no session connects may
    have the same numbers and addresses for something else, and are compared each for itself.
    ``peers``: {name: its EVPN neighbors}. ``networks``: {name: all that BGP sessions of any kind
    connect it with}; one without a session, prepared to take the place of another, has nothing twice.
    """
    fabrics, groups, vrfs = fabrics or {}, defaultdict(dict), defaultdict(dict)
    for host, known in switches.items():
        if networks is None or host in networks:
            groups[(fabrics if networks is None else networks).get(host, "")][host] = known
        for vrf, number in known["vrfs"].items():
            vrfs[vrf][host] = number
    # The name of a VRF counts on its own switch only: the others know it by its L3VNI
    numbers = {vrf: Counter(values.values()).most_common(1)[0][0] for vrf, values in vrfs.items()}

    def rows():
        for key, kind in SAME:
            vnis = defaultdict(dict)
            for host, known in switches.items():
                for vni, values in known["vnis"].items():
                    if key in values:
                        vnis[vni][host] = values[key]
            for vni, values in sorted(vnis.items(), key=lambda item: int(item[0])):
                yield kind, f"VNI {vni}", {host: numbers.get(vrf, vrf) for host, vrf in values.items()} if key == "VRF" else values, values
        for vrf, values in sorted(vrfs.items()):
            yield "L3VNI", f"VRF {vrf}", values, values

    found = list(_differences(rows(), _beside(switches, fabrics, peers or {})))
    for _fabric, members in sorted(groups.items()):
        found += [*_twice(members), *_link_nets(members, neighbors or {}, switches)]
    return found
