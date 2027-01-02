#!/usr/bin/env python3
"""What a switch does otherwise than its own files say, as one line of JSON.

check-lldp.sh sends this program to every switch, where the Python of Cumulus Linux (3.7 in 5.0 to
5.8) runs it as root. It reads and changes nothing. What could not be read is not in the answer, so
that nobody takes it for a switch that is well. No content of a file leaves the switch, and no
password, secret or key.
"""
import collections
import glob
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import time

MOST = 20       # of a kind; what is more is counted
SECRET = re.compile(r"passw|secret|key|community|token|credential", re.I)
FRR_SECRET = re.compile(r"((?:password|secret|key)\S*) .*", re.I)        # a community is none there
# The kernel's own way to end a VRF that has no default route
VRF_END = 4278198272
# What FRR never prints, since it is so without the line
DEFAULT = re.compile(r"(no )?neighbor \S+ capability extended-nexthop|address-family ipv4 unicast / neighbor \S+ activate|address-family l2vpn evpn / advertise-pip"
                     r"|address-family \S+ unicast / distance bgp 20 200 200|evpn mh (mac-holdtime|neigh-holdtime) 1080|evpn mh startup-delay 180")
# Of both texts, what is no line of the configuration, or is written in two ways
NO_LINE = re.compile(r"[!#]|$|(exit|end)\b|exit-|(Building|Current) configuration|frr |hostname |service integrated|log |address-family ")
# FRR prints these in its own form: the options turned round, no default, not the VRF that it stands in, a line for each route target
IN_ITS_FORM = re.compile(r"(no )?((ip|ipv6) route|network|area|aggregate-address|redistribute|route-target) ")
# What every release from 5.9 on has as the password of cumulus in the configuration that it is shipped with, by NVIDIA's packages
FACTORY = "$y$j9T$isY/MpDAcSdgMppnXeMtf0$Pml/AJYHmBADK0pgpYmi6pbv46jnndLBCym7QDoDYU1"
SETTINGS = ("net.ipv4.ip_forward", "net.ipv6.conf.all.forwarding",
            "net.ipv4.fib_multipath_hash_policy", "net.ipv6.fib_multipath_hash_policy")
# ebtables prints some hardware addresses by these names, the others without their zeros, and no mask that is full
HARDWARE = {"BGA": "01:80:c2:00:00:00", "Broadcast": "ff:ff:ff:ff:ff:ff", "Unicast": "00:00:00:00:00:00/01:00:00:00:00:00", "Multicast": "01:00:00:00:00:00/01:00:00:00:00:00"}
NAMED = re.compile(r" (?:-[iosd]|--(?:in|out)-interface|--source|--destination|--(?:arp-|ip6?-)?(?:ip-)?(?:src|dst|[sd]ports?)"
                   r"|--ports|--physdev-(?:in|out)|--logical-(?:in|out)|--vlan-id) (?:! )?(\S+)")


def said(*command, codes=(0,)):
    run = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    if run.returncode not in codes:
        raise OSError(command)
    return run.stdout.decode("utf-8", "replace")


def text(path):
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read()


def few(rows, most=MOST):
    return {"rows": rows[:most], "more": max(0, len(rows) - most)}


def interface_lines():
    """The words of each line of /etc/network/interfaces and of the files that it sources."""
    files, lines = ["/etc/network/interfaces"], []
    for path in files:
        for line in text(path).replace("\\\n", " ").splitlines():
            words = line.split()
            if words[:1] == ["source"]:
                files += sorted(set(glob.glob(words[-1])) - set(files))
            elif words and words[0][0] in "%$":
                raise ValueError("a template")      # what it makes of an interface does not stand there
            elif words and words[0][0] != "#":
                lines.append(words)
    return lines


def addresses():
    """Addresses of the configuration that an interface, which is up, does not have."""
    links = {row["ifname"]: row for row in json.loads(said("ip", "-j", "addr", "show"))}
    have = {}
    for name, row in links.items():
        found = {(str(ipaddress.ip_address(at["local"])), at["prefixlen"]) for at in row.get("addr_info", ()) if at.get("local")}
        for holder in (name, row.get("link")):      # the virtual address of a gateway has an interface of its own, on top
            have.setdefault(holder, set()).update(found)
    lines, rows, compared, current = interface_lines(), [], 0, None
    started = {name.split(":")[0] for words in lines if words[0] == "auto" for name in words[1:]}
    # A bridge with VLANs and the port of a bridge or of a bond get none of their addresses from ifupdown2
    members, without_6 = {name for words in lines if words[0].replace("_", "-") in ("bridge-ports", "bond-slaves") for name in words[1:]}, set()
    for words in lines:
        current = words[1] if words[0] == "iface" else current
        if words[1:] == ["yes"]:
            {"bridge-vlan-aware": members, "disable-ipv6": without_6}.get(words[0].replace("_", "-"), set()).add(current)
    for words in lines:
        word = words[0].replace("_", "-")
        if word == "iface":
            current = words[1].split(":")[0]        # "lo:1" is an alias of lo
            unclear = (current in members or re.search(r"[][/*]", current) or os.path.exists("/sys/class/net/%s/brport" % current)
                       or os.path.exists("/sys/class/net/%s/bonding_slave" % current))
        for address in words[1:2] if word == "address" else words[2:] if word == "address-virtual" else ():
            try:
                wanted = ipaddress.ip_interface(address)
            except ValueError:
                continue
            if unclear or wanted.version == 6 and current in without_6:
                continue
            compared += 1
            at = links.get(current)
            if at is None and current not in started or at and not ("UP" in at["flags"] and at.get("operstate") in ("UP", "UNKNOWN")):
                continue
            ip, length = str(wanted.ip), wanted.network.prefixlen if "/" in address else None
            if not any(ip == one and length in (None, other) for one, other in have.get(current, ())):
                rows.append([current, address, "up" if at else "none"])
    return {"read": compared, **few(rows)}


def stanzas():
    """{interface: its lines in the configuration, as [the first word with hyphens, the others]}, and the interfaces that it starts."""
    found, started, current = {}, set(), None
    for words in interface_lines():
        if words[0] == "auto":
            started.update(words[1:])
        elif words[0] == "iface":
            current = found.setdefault(words[1], [])
        elif current is not None:
            current.append([words[0].replace("_", "-")] + words[1:])
    return found, started


def links(*more):
    return {row["ifname"]: row for row in json.loads(said("ip", "-j", "link", "show", *more))}


def shut():
    """Interfaces that the configuration starts and that somebody has shut: the configuration looks right, and nothing passes."""
    maintenance = "/etc/cumulus/maintenance.conf"
    if os.path.isfile(maintenance) and re.search(r'"mode": *"enabled"', text(maintenance)):
        raise ValueError("NVUE shuts ports itself")
    (found, started), there = stanzas(), links()
    meant = {name for name, lines in found.items() if ["link-down", "yes"] in lines}
    compared = sorted(name for name in started - meant if name in there)
    return {"read": len(compared), **few([[name] for name in compared if "UP" not in there[name]["flags"]])}


def whole(address):
    """0:0:5e:0:1:1 as 00:00:5e:00:01:01."""
    return ":".join(part.zfill(2) for part in address.lower().split(":"))


def gateways():
    """Virtual gateways whose hardware address is not that of the configuration. The hosts behind the switch learn it, and one that
    moves to another leaf goes on sending to it."""
    found, _started = stanzas()
    there, rows, compared = links(), [], 0
    for name, lines in found.items():
        wanted = {whole(line[1]) for line in lines if line[0] == "address-virtual" and re.fullmatch("([0-9A-Fa-f]{1,2}:){5}[0-9A-Fa-f]{1,2}", line[1])}
        runs = {row["address"] for at, row in there.items() if row.get("link") == name and at.startswith(name + "-v") and "UP" in row["flags"]}
        if wanted and runs:
            compared += 1
            if wanted - runs:
                rows.append([name, " ".join(sorted(runs - wanted)) or "none", " ".join(sorted(wanted - runs))])
    return {"read": compared, **few(rows)}


def suppression():
    """VXLAN interfaces that do not answer ARP requests themselves, though nobody has configured that: each request goes to every leaf."""
    found, _started = stanzas()
    rows, compared = [], 0
    # Without a line it is on, by the policy of Cumulus Linux, and NVUE writes one for "off" alone. A bridge of 802.1ad has
    # it off, and a policy of the site may say so as well
    if (any("802.1ad" in line for lines in found.values() for line in lines)
            or any("arp-nd-suppress" in text(path) for path in glob.glob("/etc/network/ifupdown2/policy.d/*.json"))):
        return {"read": 0, **few([])}
    for path in sorted(glob.glob("/sys/class/net/*/brport/neigh_suppress")):
        name = path.split("/")[4]
        lines = found.get(name, [])
        if any(line[0].startswith("vxlan-") or line[0] == "bridge-vlan-vni-map" for line in lines) and ["bridge-arp-nd-suppress", "off"] not in lines:
            compared += 1
            if text(path).strip() == "0":
                rows.append([name])
    return {"read": compared, **few(rows)}


def mlag():
    """The priority of MLAG that runs beside that of the configuration: it decides which switch of the pair is primary."""
    lines = [line for lines in stanzas()[0].values() for line in lines if line[0].startswith("clagd-")]
    if not any(line[0] == "clagd-peer-ip" for line in lines) or any(line[0] == "clagd-args" and "priority" in " ".join(line) for line in lines):
        return {"read": 0, **few([])}
    wanted = next((line[1] for line in lines if line[0] == "clagd-priority" and line[1:]), "32768")     # the one that clagd takes without a line
    runs = str(json.loads(said("clagctl", "-j"))["status"]["ourPriority"])
    return {"read": 1, **few([[runs, wanted]] if runs != wanted else [])}


def name(root="/etc"):
    """The name that the switch writes before each line of its log, where it is not the one of its configuration."""
    hook = os.path.join(root, "dhcp/dhclient-exit-hooks.d/dhcp-sethostname")
    if os.path.isfile(hook) and re.search('^SETHOSTNAME="?yes', text(hook), re.M):
        return {"read": 0, **few([])}       # the DHCP server gives it one
    wanted = [line.strip() for line in text(os.path.join(root, "hostname")).splitlines() if line.strip() and not line.startswith("#")][0]
    runs = os.uname().nodename
    return {"read": 1, **few([[runs, wanted]] if runs.lower().partition(".")[0] != wanted.lower().partition(".")[0] else [])}


def login():
    """Where the password that the switch was shipped with still is: "account", and "nvue" when the next apply would bring
    it back. That leaves the switch, and neither a password nor its hash. For the Assets page alone."""
    kept = next((line.split(":")[1] for line in text("/etc/shadow").splitlines() if line.startswith("cumulus:")), "")
    same = kept == FACTORY
    if kept.startswith("$") and not same:
        try:
            import crypt
            same = crypt.crypt("cumulus", kept) == kept
        except (ImportError, OSError):      # Python 3.13 has none any more
            pass
    startup, interfaces = "/etc/nvue.d/startup.yaml", "/etc/network/interfaces"
    # A switch that is configured by files has that hash for good, and nobody may apply it there: NVUE would write over them
    by_nvue = all(map(os.path.isfile, (startup, interfaces))) and re.search("Auto-generated by (NVUE|CUE)!", text(interfaces))
    return {"read": 1, **few([["account"]] * same + [["nvue"]] * bool(by_nvue and FACTORY in text(startup)))}


def files(root="/etc"):
    """Files that NVUE wrote, with the sum of their content in the third line, and somebody changed afterwards."""
    read, rows = 0, []
    # Where the files are kept by hand, those that NVUE wrote at the first start are changed for good; the name by DHCP goes into /etc/hosts
    if not re.search("Auto-generated by (NVUE|CUE)!", text(os.path.join(root, "network/interfaces"))):
        return {"read": 0, **few([])}
    hook = os.path.join(root, "dhcp/dhclient-exit-hooks.d/dhcp-sethostname")
    by_dhcp = [os.path.join(root, "hosts")] if os.path.isfile(hook) and re.search('^SETHOSTNAME="?yes', text(hook), re.M) else []
    for folder, _folders, names in os.walk(root):
        for path in (os.path.join(folder, name) for name in names):
            try:
                if os.path.islink(path) or not os.path.isfile(path) or path in by_dhcp:
                    continue
                with open(path, "rb") as handle:
                    head = re.match(rb'(?:#|//|;|!|"|--)? ?Auto-generated by (?:NVUE|CUE)!\n[^\n]*re-generating this file\.\n[^\n]*md5sum: ([0-9a-f]{32})\n', handle.read(400))
                    if head:
                        handle.seek(head.end())
                        read += 1
                        if hashlib.md5(handle.read()).hexdigest().encode() != head.group(1):
                            rows.append([path, int(os.path.getmtime(path))])
            except OSError:
                continue
    # "write" in vtysh puts FRR's own text into the place of that of NVUE, head and all
    path = os.path.join(root, "frr/frr.conf")
    try:
        if re.search("^frr version ", text(path), re.M) and re.search(r"^ +router:\n +(?!vrr:)\w", text(os.path.join(root, "nvue.d/startup.yaml")), re.M):
            rows.append([path, int(os.path.getmtime(path))])
    except OSError:
        pass
    return {"read": read, **few(sorted(rows))}


def one_form(word, services):
    """A port, a range of ports, a network or a hardware address as a policy file has it and as the tools print it, both in one form."""
    word = HARDWARE.get(word, word.lstrip("!"))
    if re.fullmatch(r"[0-9A-Fa-f]{1,2}(:[0-9A-Fa-f]{1,2}){5}(/.*)?", word):
        return re.sub(r"(?<![0-9a-f])(?=[0-9a-f](?![0-9a-f]))", "0", word.lower()).replace("/ff:ff:ff:ff:ff:ff", "")
    if re.fullmatch(r"[\w-]*:?[\w-]*", word):
        low, several, high = word.partition(":")
        return "%s:%s" % (services.get(low, low) or "0", services.get(high, high) or "65535") if several else services.get(low, low)
    address, _, mask = word.partition("/")
    try:
        mask = bin(int(ipaddress.ip_address(mask))).count("1") if ":" in mask else mask
        return re.sub(r"/(32|128)$", "", str(ipaddress.ip_network("%s/%s" % (address, mask) if mask != "" else address, strict=False)))
    except ValueError:
        return word


def rules():
    """Rules of the firewall that name a port, an address or a number that no policy file of the switch has."""
    services = {}
    for line in text("/etc/services").splitlines() if os.path.exists("/etc/services") else ():
        words = line.partition("#")[0].split()
        services.update((name, words[1].partition("/")[0]) for name in words[:1] + words[2:])

    def named(rule):
        names = ",".join(NAMED.findall(rule)).split(",")
        return [form for form in (one_form(name, services) for name in names) if form not in ("", "0.0.0.0/0", "::/0")]

    words, bare = set(), False
    # 802.1X shuts a port for who has not signed in, Docker and BGP FlowSpec have rules of their own
    guarded = set(re.split(r"[\s,=]+", text("/etc/hostapd.conf"))) if os.path.exists("/etc/hostapd.conf") else set()
    conf = "/etc/cumulus/acl/policy.conf"
    places = ["/etc/cumulus/acl/policy.d/*"] + (re.findall(r"^\s*include\s+(\S+)", text(conf), re.M) if os.path.isfile(conf) else [])
    for path in sorted({path for place in places for path in glob.glob(place)}) + [conf]:
        policy = text(path) if os.path.isfile(path) else ""
        names = dict(re.findall(r"(?m)^\s*(\w+)\s*=\s*(\S+)", policy))        # "LOW = 67", and "--dport $LOW:$HIGH" below
        for line in re.sub(r"\$(\w+)", lambda found: names.get(found[1], found[0]), policy).splitlines():
            if not line.lstrip().startswith("#"):
                words.update(re.split(r"[\s,=\"']+", line))
                bare |= bool(re.search(r"-j (DROP|REJECT)", line)) and not named(line)

    wanted = {one_form(word, services) for word in words}

    def listed(tool, table):
        if tool != "ebtables":
            return said(tool, "-t", table, "-S")
        try:
            return said("ebtables-save")
        except OSError:     # Cumulus Linux 5.0 to 5.8
            return re.sub("(?m)^ebtables -t filter ", "", said("ebtables", "-t", "filter", "-L", "--Lx"))

    read, rows = 0, []
    for tool, tables in (("iptables", "/proc/net/ip_tables_names"), ("ip6tables", "/proc/net/ip6_tables_names"), ("ebtables", "")):
        # To list a table that is not in use would load it
        for table in sorted({"filter", "mangle", "nat"} & set(text(tables).split())) if tables else ["filter"]:
            for rule in listed(tool, table).splitlines():
                shut, names = re.match(r"-P (INPUT|FORWARD|OUTPUT) DROP", rule), named(rule)
                if (not rule.startswith("-A") and not shut or guarded & set(names)
                        or re.search(r"\bdocker|\bDOCKER| br-[0-9a-f]{12}\b|hostapd_rule|--match-set|-j MASQUERADE", rule)):
                    continue
                read += 1
                drops = bool(re.search(r" -j (DROP|REJECT)\b", rule) or shut)
                if names and not wanted.issuperset(names) or drops and not names and not bare:
                    rows.append([tool + ("" if table == "filter" else " -t " + table) + " " + rule, drops])
    return {"read": read, **few(rows)}


def routes():
    """Routes that no protocol and no configuration put there."""
    lines, own, rows = [" ".join(words) for words in interface_lines()], set(), []
    for path in ["/etc/rc.local"] + sorted(glob.glob("/etc/network/if-up.d/*")):
        if os.path.isfile(path):
            lines += text(path).splitlines()
    # A command that is run with an interface, and what is in a script that is run so
    for script in re.findall(r"(?m)^(?:pre-|post-)?(?:up|down) +(?:/bin/(?:ba|da)?sh +)?(/\S+)", "\n".join(lines)):
        if os.path.isfile(script) and not re.search(r"bin/(ip|route)$", script):
            lines.append(" ".join(text(script).split()))
    for word in re.split(r"[\s\"'=;()]+", " ".join(line for line in lines if "route" in line).replace("default", "0.0.0.0/0 ::/0")):
        try:
            own.add(ipaddress.ip_network(word, strict=False).network_address)
        except ValueError:
            pass
    leased = {"eth0", "docker0"} | {line.split()[1] for line in lines if re.match(r"iface \S+ inet6? dhcp", line)}
    for family in "-4", "-6":
        for row in json.loads(said("ip", "-j", family, "route", "show", "table", "all", "proto", "boot") or "[]"):
            table = str(row.get("table", "default"))
            prefix = row["dst"] if row["dst"] != "default" else "::/0" if family == "-6" else "0.0.0.0/0"
            if (row.get("metric") == VRF_END or table in ("mgmt", "local") or row.get("dev") in leased
                    or ipaddress.ip_network(prefix, strict=False).network_address in own):
                continue
            hop = row.get("gateway") or (row.get("via") or {}).get("host")
            rows.append([table, prefix, row.get("type", "unicast"), " ".join(filter(None, ("via " + hop if hop else "", "dev " + row["dev"] if row.get("dev") else "")))])
    return few([row for at, row in enumerate(rows) if row not in rows[:at]])


def settings():
    """Kernel settings for the traffic that are not what the files say that are read when the switch starts."""
    places, wanted = {}, {}
    for folder in ("/lib/sysctl.d", "/usr/lib/sysctl.d", "/usr/local/lib/sysctl.d", "/run/sysctl.d", "/etc/sysctl.d"):
        places.update((os.path.basename(path), path) for path in glob.glob(folder + "/*.conf"))
    for path in [places[name] for name in sorted(places)]:      # in the order of systemd; /etc/sysctl.conf is among them as 99-sysctl.conf
        for line in text(path).splitlines() if os.path.exists(path) else ():
            name, _, value = line.strip().lstrip("-").partition("=")
            if name.strip().replace("/", ".") in SETTINGS and value.split():
                wanted[name.strip().replace("/", ".")] = value.split()[0]
    # A switch that only bridges can have it in its configuration of FRR
    routed = text("/etc/frr/frr.conf") if os.path.exists("/etc/frr/frr.conf") else ""
    for name, words in (("net.ipv4.ip_forward", "no ip forwarding"), ("net.ipv6.conf.all.forwarding", "no ipv6 forwarding")):
        if re.search("^%s$" % words, routed, re.M):
            wanted.pop(name, None)
    runs = {name: text("/proc/sys/" + name.replace(".", "/")).strip() for name in wanted}
    return {"read": len(wanted), "rows": [[name, runs[name], wanted[name]] for name in SETTINGS if name in wanted and runs[name] != wanted[name]], "more": 0}


def one_way(line, vrf):
    """The words of a route or a network, in one form and in one order."""
    line = re.sub(r" (\d[\d.]*) (?:mask )?(255\.[\d.]+|0\.0\.0\.0)(?= |$)", r" \1/\2", re.sub(r" (nexthop-vrf %s|metric-type 2)(?= |$)" % re.escape(vrf), "", line))
    words = re.sub(r"\barea (\d+)(?= |$)", lambda found: "area " + str(ipaddress.ip_address(int(found[1]))), line).split()
    for at, word in enumerate(words):
        try:
            words[at] = str(ipaddress.ip_network(word, strict=False) if "/" in word else ipaddress.ip_address(word))
        except ValueError:
            pass
    return " ".join(sorted(word for word in words if word != "1"))      # a distance of 1 is none


def frr_lines(configuration):
    """How often each line stands there, with the address family that it stands in: "address-family l2vpn evpn / advertise-all-vni";
    and those that FRR prints in its own form, as {the line in one form: [where it stands, the line]}."""
    found, own, top, family, vni = collections.Counter(), {}, "", "", ""
    for line in configuration.splitlines():
        line = re.sub(r"^(router bgp \d+) vrf default$", r"\1", " ".join(line.split()))
        if line.startswith(("address-family ", "exit-address")):
            family, vni = line + " / " if line.startswith("address") else "", ""
        elif IN_ITS_FORM.match(line) and not FRR_SECRET.search(line):
            old = re.fullmatch(r"(.* route .*) vrf (\S+)(.*)", line)        # the VRF in the line itself
            vrf = old[2] if old else top[4:] if top.startswith("vrf ") else "default"
            where = (("vrf " + vrf + " / " if vrf != "default" else "") if " route " in line else top + " / " + family + vni)[:-3]
            targets = re.fullmatch(r"route-target (import|export|both) (.+)", line)
            for one in (["route-target %s %s" % (way, target) for way in (("import", "export") if targets[1] == "both" else (targets[1],)) for target in targets[2].split()]
                        if targets else [old[1] + old[3] if old else line]):
                own[where + " / " + one_way(one, vrf)] = [where, one]
        else:
            if line.startswith(("vrf ", "router ", "exit-vrf")):
                top, family, vni = line.replace("exit-vrf", ""), "", ""
            elif line.startswith(("vni ", "exit-vni")) and family:
                vni = line + " / " if line.startswith("vni") else ""
            if not NO_LINE.match(line):
                found[family + line] += 1
    return found, own


def frr():
    """Lines that FRR runs and its file has not, and the other way round: FRR's own comparison, which knows how it writes most lines."""
    paths = ["/etc/frr/frr.conf"] + sorted(glob.glob("/etc/frr/frr.conf.d/*.conf"))
    if -60 < time.time() - max(os.path.getmtime(path) for path in paths) < 300:
        raise ValueError("FRR may not have read it yet")
    file = "".join(text(path) for path in paths)
    groups = dict(re.findall(r"^\s*neighbor (\S+) (?:interface )?(?:v6only )?peer-group (\S+)", file, re.M))
    running = said("vtysh", "-c", "show running-config")
    (runs, runs_own), (wanted, wanted_own) = frr_lines(running), frr_lines(file)

    def never_printed(line):
        """Without the line it is so as well, or the group of the neighbor has it."""
        member = re.match(r"(address-family \S+ \S+ / )?(no )?neighbor (\S+) (.+)", line)
        return DEFAULT.fullmatch(line) or member and "%s%sneighbor %s %s" % (member[1] or "", member[2] or "", groups.get(member[3]), member[4]) in wanted

    rows = [[side, *own[one]] for side, own, other in (("runs", runs_own, wanted_own), ("file", wanted_own, runs_own)) for one in own if one not in other]
    side, context, more = "", [], runs - wanted
    # It takes its time over thousands of lines: only when they are not the same ones, in whatever order
    if more or any(not never_printed(line) for line in wanted - runs):
        lines = [line for line in said("python3", "-B", "/usr/lib/frr/frr-reload.py", "--test", "/etc/frr/frr.conf").splitlines()
                 if line.strip() not in ("", "!", "exit") and set(line) != {"="}]
        for line, after in zip(lines, lines[1:] + [""]):
            deep, line = len(line) - len(line.lstrip()), " ".join(line.split())
            if line in ("Lines To Delete", "Lines To Add"):
                side = "runs" if line == "Lines To Delete" else "file"
            elif len(after) - len(after.lstrip()) > deep:
                context[deep:] = [line]
            elif side:
                if IN_ITS_FORM.match(line) and not FRR_SECRET.search(line):
                    continue
                # Of a line that FRR runs and its file has not it prints the command that takes it away, for a prefix list among those
                # to add and one for all of its lines
                family, found = "".join(part + " / " for part in context[1:deep]), [line]
                its = "runs" if side == "runs" or line.startswith("no ") and family + line not in wanted else "file"
                if its == "runs":
                    line = line[3:] if line.startswith("no ") else "no " + line
                    found = not deep and [own for own in more if own.startswith(line + " ")] or [line]
                elif never_printed(family + line):
                    continue
                rows += [row for row in ([its, " / ".join(context[:deep]), FRR_SECRET.sub(r"\1 [hidden]", line)] for line in found)
                         if row not in rows and not row[2].startswith("hostname ")]
    # Another release of FRR prints the same configuration in another way
    return {"file": hashlib.md5("".join(re.findall("^frr version .*", running, re.M) + [file]).encode()).hexdigest()[:12], **few(rows, 200)}


def saved():
    """What the next start of the switch would load otherwise than what is applied."""
    if not glob.glob("/etc/nvue.d/*.yaml"):
        raise ValueError("NVUE has no configuration")       # a switch that is configured by its files
    lines = [line.strip() for line in said("nv", "config", "diff", "startup", "applied", "-o", "commands", codes=(0, 1)).splitlines() if line.strip()]
    commands = [line for line in lines if re.match(r"nv (un)?set ", line)]      # the lines of a snippet stand between them
    if lines and not re.match(r"nv (un)?set ", lines[0]):
        raise ValueError("no commands")
    told = [line for line in commands if not SECRET.search(line) and " snippet " not in line]
    return {"rows": [[line] for line in told[:MOST]], "more": len(commands) - len(told[:MOST])}


def main():
    os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", LC_ALL="C", LANGUAGE="")
    answer = {"now": int(time.time())}
    for part in (addresses, shut, gateways, suppression, mlag, name, login, files, rules, routes, settings, frr, saved) if os.path.isdir("/etc/cumulus") else ():
        try:
            answer[part.__name__] = part()
        except Exception:       # an older tool, a file that is not there: this part was not read
            pass
    print(json.dumps(answer))


if __name__ == "__main__":
    main()
