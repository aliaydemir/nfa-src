#!/usr/bin/env python3
"""A switch that does otherwise than its own configuration says: findings for Fabric Check.

Somebody typed a command on the switch, or a change was applied by half. The configuration looks
right, the switch does something else, and no port, session or counter says why. Every switch
compares itself with its own files (own_state.py, which check-lldp.sh sends to it); this makes
findings of the answers, and one more of the tables that NFA has: a host at a port of a switch that
the switch itself routes to another one.
"""
import ipaddress
import json
import os
import re
from collections import defaultdict
from datetime import datetime

try:
    import export_artifacts
except ImportError:  # Source-tree imports used by unit tests.
    from nfa import export_artifacts

# check: (its name on the page, one of it in a message, several)
CHECKS = {
    "address-missing": ("Address missing on the interface", "address missing on its interface", "addresses missing on their interfaces"),
    "interface-shut": ("Interface shut by hand", "interface shut by hand", "interfaces shut by hand"),
    "gateway-mac": ("Gateway with another MAC address", "gateway with another MAC address than configured", "gateways with another MAC address than configured"),
    "rule-by-hand": ("Firewall rule typed by hand", "firewall rule typed by hand", "firewall rules typed by hand"),
    "route-by-hand": ("Route typed by hand", "route typed by hand", "routes typed by hand"),
    "kernel-setting": ("Kernel setting differs from its file", "kernel setting that differs from its file", "kernel settings that differ from their files"),
    "frr-differs": ("FRR runs something else than its file", "part of FRR that differs from its file", "parts of FRR that differ from their files"),
    "host-elsewhere": ("Own host routed to another switch", "switch that routes its own hosts elsewhere", "switches that route their own hosts elsewhere"),
    "mlag-priority": ("MLAG priority differs from its file", "MLAG priority that differs from its file", "MLAG priorities that differ from their files"),
    "arp-suppression": ("ARP suppression is off", "VXLAN interface without its ARP suppression", "VXLAN interfaces without their ARP suppression"),
    "other-name": ("Switch calls itself by another name", "switch that calls itself by another name", "switches that call themselves by another name"),
    "file-by-hand": ("File changed by hand", "file changed by hand", "files changed by hand"),
    "not-saved": ("Saved configuration differs from the applied one", "switch that has not saved what is applied", "switches that have not saved what is applied"),
}
# The parts of a switch's answer: the check that each is for, and the number of values in a row of it
PARTS = {"addresses": ("address-missing", 3), "shut": ("interface-shut", 1), "gateways": ("gateway-mac", 3), "rules": ("rule-by-hand", 2),
         "routes": ("route-by-hand", 4), "settings": ("kernel-setting", 3), "frr": ("frr-differs", 3), "mlag": ("mlag-priority", 2),
         "suppression": ("arp-suppression", 1), "name": ("other-name", 2), "files": ("file-by-hand", 2), "saved": ("not-saved", 1)}
ROUTING = {"net.ipv4.ip_forward": "IPv4", "net.ipv6.conf.all.forwarding": "IPv6"}
# FRR prints these whenever they are set, and sets none of them itself. Of another line that its file has and it does not print,
# nobody can tell at the first look whether it was taken away: a default is not printed either, nor what a neighbor has from its group
ALWAYS_PRINTED = re.compile(r"(no )?(advertise|route-target|network|redistribute|ip route|ipv6 route)\b")
TYPED = re.compile(r"neighbor \S+ shutdown|maximum-paths |no neighbor \S+ activate")
# What a line outside of a context is about
ABOUT = re.compile(r"router .+|(?:ip|ipv6) (?:route|prefix-list) \S+|bgp \S+-list (?:standard |expanded )?\S+|.{1,60}")
TABLE_MAX_AGE_SEC = 1800


def _said(content):
    blocks = re.findall(r"===OWN_STATE_START===\n(.*?)===OWN_STATE_END===", content, re.DOTALL)
    return json.loads([line for line in (blocks[-1].splitlines() if blocks else ()) if line.startswith("{")][-1])


def factory_password(content):
    """Where the switch still has the password that it was shipped with: "account", "nvue" (the next apply brings it back)
    or None. It stands on the Assets page and is no finding: it counts nowhere and no message has it."""
    try:
        places = [place for place, in _said(content)["login"]["rows"]]
        return next((place for place in ("account", "nvue") if place in places), None)
    except (IndexError, ValueError, KeyError, TypeError):
        return None


def parse(content, answered):
    """What own_state.py printed, as {part: [rows, how many more]}; None for a switch that did not answer it."""
    try:
        said, state = _said(content), {}
        for part, (_check, values) in PARTS.items():
            if part in said:
                rows = [[value if isinstance(value, int) else str(value)[:300] for value in row] for row in said[part]["rows"][:200]]
                if any(len(row) != values for row in rows):
                    return None
                state[part] = [rows, int(said[part]["more"])]
        if "files" in state:        # by the clock of this server
            state["files"][0] = [[path, int(answered) - max(said["now"] - written, 0)] for path, written in state["files"][0]]
        if "frr" in state:
            state["frr"].append(str(said["frr"]["file"])[:12])
        return state
    except (IndexError, ValueError, KeyError, TypeError):
        return None


def typed_lines(rows, file, before):
    """Of the lines in which FRR differs from its file, those that somebody typed; and what to remember until the next look.

    Some differ for ever, because FRR does not print them. They are those that differ when it is
    looked at for the first time with this file; what differs later, while the file is the same, was
    typed. One that is away for a single look stays remembered: FRR was starting.
    """
    if before and before[0] == file:
        _file, usual, away = before
    else:
        usual, away = [row for row in rows if not ALWAYS_PRINTED.match(row[2]) and not (row[0] == "runs" and TYPED.match(row[2]))], []
    kept = [row for row in usual if row in rows or row not in away]
    return [row for row in rows if row not in usual], [file, kept, [row for row in kept if row not in rows]]


def _few(words, more=0):
    """Three of them, and the number of the others."""
    more += max(0, len(words) - 3)
    return ", ".join(words[:3]) + (f" (+{more} more)" if more else "")


def _vrf(vrf):
    return "" if vrf == "default" else f" in VRF {vrf}"


# Each of these gives (name, severity, port, value of the switch, value of its configuration, detail for the page, words for the
# messages and the Timeline, which stand behind those of CHECKS), and the time if it is known
def _addresses(rows):
    for port, address, state in rows:
        if state == "up":
            yield (f"{port} {address}", "critical", port, "none", address, "the interface is up and does not have this address of its configuration",
                   f"{port} {address}")
        else:
            yield (f"{port} {address}", "critical", port, "no such interface", address, "its configuration has the interface with this address, and it is not there",
                   f"{port} {address}, and no {port}")


def _shut(rows):
    for port, in rows:
        yield (port, "critical", port, "shut", "up", "the configuration starts it and somebody has shut it: nothing passes there", port)


def _gateways(rows):
    for port, runs, wanted in rows:
        yield (port, "critical", port, runs, wanted, "the virtual gateway has another hardware address than its configuration and the other switches: a host that"
               " moves between them goes on sending to the one that it knows", f"{port} has {runs}, its file says {wanted}")


def _mlag(rows):
    for runs, wanted in rows:
        yield ("MLAG priority", "warning", "MLAG", runs, wanted, "typed with clagctl: the two switches may have changed their roles, and the next start of"
               " clagd takes it away", f"{runs}, its file says {wanted}")


def _suppression(rows):
    for port, in rows:
        yield (port, "warning", port, "off", "on", "the switch answers no ARP request itself any more: each of them goes to every leaf of its VNIs", port)


def _name(rows):
    for runs, wanted in rows:
        yield ("hostname", "warning", "hostname", runs, wanted, "its log lines have another name than the switch, on the log server too", f"{runs}, its file says {wanted}")


def _rules(rows):
    for rule, drops in rows:
        at = re.search(r" (?:-i|-o|--physdev-in|--logical-in) (\S+)", rule) or re.search(r" -[AP] (\S+)", rule)
        yield (rule, "critical" if drops else "warning", at[1] if at else "", rule, None,
               "no policy file of the switch has this rule" + (", and it drops packets while the port stays up" if drops else ""), rule)


def _routes(rows):
    for vrf, prefix, kind, way in rows:
        name, drops = prefix + _vrf(vrf), kind in ("blackhole", "unreachable", "prohibit")
        yield (name, "critical" if drops else "warning", name, kind if drops else way or kind, None,
               "no protocol and no configuration put this route there" + (", and it drops everything to this network" if drops else ""),
               f"{name}, {kind if drops else way or kind}")


def _settings(rows):
    for name, runs, wanted in rows:
        stops = f"the switch routes no {ROUTING[name]}" if name in ROUTING and runs == "0" else ""
        yield (name, "critical" if stops else "warning", name, runs, wanted, stops or "the files that are read at the start of the switch say something else",
               f"{name} is {runs}, its file says {wanted}" + (f": {stops}" if stops else ""))


def _files(rows):
    for path, written in rows:
        yield (path, "warning", path, "changed", None,
               "somebody changed it after NVUE wrote it: it counts when its service or the switch starts again, and the next apply takes it away", path, written)


def _frr(rows):
    parts = defaultdict(lambda: {"runs": [], "file": []})
    for side, context, line in rows:
        parts[context or ABOUT.match(line)[0]][side].append(line)
    for context, lines in parts.items():
        runs, file = _few(lines["runs"]), _few(lines["file"])
        yield (context, "critical" if re.search(r"\b(blackhole|Null0|reject)\b", runs) else "warning", context, runs or "none", file or "none",
               "typed in vtysh and not in /etc/frr/frr.conf: the next start of FRR takes it away" if not file else
               "FRR does not run this of /etc/frr/frr.conf: it was taken away in vtysh, or FRR has refused it" if not runs else "typed in vtysh: /etc/frr/frr.conf has another line",
               f"{context}: " + (f"runs {runs}, its file " + (f"has {file}" if file else "has not") if runs else f"does not run {file}"))


MAKE = {"addresses": _addresses, "shut": _shut, "gateways": _gateways, "rules": _rules, "routes": _routes, "settings": _settings, "files": _files,
        "frr": _frr, "mlag": _mlag, "suppression": _suppression, "name": _name}


def _saved(rows, more):
    lines = [export_artifacts.without_secrets(line) for line, in rows]
    what = _few(lines, more) if lines else f"{more} line{'s'[:more > 1]} with a secret or of a snippet"
    if rows or more:
        yield ("startup.yaml", "warning", "startup.yaml", "not as applied", None, f"the next start of the switch loads the saved one. Applied and not saved: {what}", what)


def _elsewhere(hosts):
    for other, vrf, found in hosts:
        what = f"{len(found)} host{'s'[:len(found) > 1]} at its own ports"
        yield (f"hosts to {other}{_vrf(vrf)}", "warning", found[0][1], what, None, f"routed to {other}{_vrf(vrf)} by BGP: " + _few([f"{address} on {port}" for address, port in found]),
               f"{_few([address for address, _port in found])} to {other}{_vrf(vrf)}")


def findings(device, state, left_alone=(), hosts=None):
    """(the checks that were made, the findings) of one switch. ``left_alone``: the files that NVUE was told to leave alone, "all" for every one."""
    made, found = set(), []
    for part, (rows, more, *_file) in state.items():
        check = PARTS[part][0]
        if part == "frr" and more:
            continue        # so many lines differ while FRR starts
        if part == "files":
            rows = [row for row in rows if not {"all", row[0]} & set(left_alone)]
        elif part == "frr" and {"all", "/etc/frr/frr.conf"} & set(left_alone):
            rows = []
        made.add(check)
        new = [[check, *row] for row in (_saved(rows, more) if part == "saved" else MAKE[part](rows))]
        if new and more and part != "saved":
            new[-1][6] += f" (+{more} more on this switch)"
        found += new
    if hosts is not None:
        made.add("host-elsewhere")
        found += [["host-elsewhere", *row] for row in _elsewhere(hosts)]
    return made, [{"check": check, "name": name, "severity": severity, "device_a": device, "port_a": port, "value_a": value, "device_b": None, "port_b": None,
                   "value_b": configured, "detail": detail, "text": text, "since": since[0] if since else None}
                  for check, name, severity, port, value, configured, detail, text, *since in found]


def own_hosts(tables, devices, now):
    """{switch: the hosts at its ports that it routes to another switch, as [(that switch, VRF, [(address, port)])]}, without those that have no table of now."""
    found, owners = {}, {}
    for device in devices:
        try:
            with open(os.path.join(tables, f"{device}.json"), encoding="utf-8") as handle:
                table = json.load(handle)
            owners.update(dict.fromkeys(table["loopbacks"], device))        # the next hop of a host route is the VTEP of the other leaf
            if table["_collection"]["status"] != "current" or now - datetime.fromisoformat(table["_collection"]["last_success"]).timestamp() > TABLE_MAX_AGE_SEC:
                continue
            ports = {(row["mac"].lower(), str(row["vlan"])): row["interface"] for row in table["mac"]
                     if not row.get("remote") and str(row["interface"]).startswith(("swp", "bond"))}
            routes = {(vrf, row["prefix"].replace("/32", "")): row for vrf, rows in table["routes"].items() for row in rows if row.get("protocol") == "bgp"}
            hosts = defaultdict(list)
            for host in table["arp"]:
                vlan, vrf = str(host["interface"]), host.get("vrf") or "default"
                port, route = ports.get((str(host["mac"]).lower(), vlan.replace("vlan", ""))), routes.get((vrf, host["ip"]))
                if port and route and ":" not in host["ip"]:
                    hops = route.get("ecmp_nexthops") or [{"ip": route["nexthop"], "interface": route["interface"]}]
                    # A server that runs BGP announces its address itself
                    if not any(hop["interface"] == vlan or hop["ip"] == host["ip"] for hop in hops):
                        hosts[tuple(hop["ip"] for hop in hops), vrf].append((host["ip"], port))
            found[device] = hosts
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    by_address = lambda host: ipaddress.ip_address(host[0])
    return {device: sorted((", ".join(sorted({owners.get(hop, str(hop)) for hop in hops})), vrf, sorted(at, key=by_address)) for (hops, vrf), at in hosts.items())
            for device, hosts in found.items()}
