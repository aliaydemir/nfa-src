#!/usr/bin/env python3
"""A switch that does otherwise than its own configuration says.

Somebody typed a command on it, or a change was applied by half: the gateway address of a VLAN was
deleted, a leaf went over one spine and not over four, a route or a firewall rule dropped the traffic
of a server, a switch routed nothing any more, and the next start would have loaded something else.
The configuration, the ports and the sessions looked well each time, and no page said why. Each
switch compares itself with its own files now.
"""

import ast
import contextlib
import fnmatch
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check_alerts  # noqa: E402
import not_as_configured  # noqa: E402
import own_state  # noqa: E402
import problem_events  # noqa: E402
import process_fabric_check_data as fabric_check  # noqa: E402
import test_a_fault_that_comes_and_goes as faults  # noqa: E402

spec = importlib.util.spec_from_file_location("lldp_validate", HERE / "lldp-validate.py")
lldp_validate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lldp_validate)

NOTHING = {"rows": [], "more": 0}
SERVICES = "ssh 22/tcp\nbootps 67/udp\nbootpc 68/udp\nhttp 80/tcp www # WorldWideWeb\nbgp 179/tcp\nbgp 179/sctp\nsyslog 514/udp\n"


def ask(part, files=None, age=3600, **commands):
    """What a part of own_state.py says on a switch with these files, all of them ``age`` seconds old, and these answers of its programs."""
    files = {"/etc/services": SERVICES, **(files or {})}

    def said(*command, codes=(0,)):
        answer = commands.get(re.sub(r"\W", "_", command[0]), None)
        if callable(answer):
            answer = answer(*command[1:])
        if answer is None:
            raise OSError(command)
        return answer

    def text(path):
        if path not in files:
            raise FileNotFoundError(path)
        return files[path]

    with mock.patch.object(own_state, "said", said), mock.patch.object(own_state, "text", text), \
            mock.patch.object(own_state.glob, "glob", lambda pattern: fnmatch.filter(files, pattern)), \
            mock.patch.object(own_state.os.path, "getmtime", lambda _path: time.time() - age), \
            mock.patch.object(own_state.os.path, "isfile", files.__contains__), mock.patch.object(own_state.os.path, "exists", files.__contains__):
        return getattr(own_state, part)()


def rows(answer):
    return answer["rows"]


INTERFACES = """
auto lo
iface lo inet loopback
    address 10.254.0.1/32

auto mgmt
iface mgmt
    address 127.0.0.1/8
    vrf-table auto

auto eth0
iface eth0 inet dhcp
    vrf mgmt

auto vlan102
iface vlan102
    address 10.15.50.252/24
    address-virtual 00:00:5e:00:01:01 10.15.50.1/24 2001:DB8::1/64
    vlan-raw-device br_default

auto swp5
iface swp5
    address 10.0.0.0/31
    address 2001:db8:5::1
"""


def link(name, *addresses, up=True, on=None):
    return {"ifname": name, "link": on, "flags": ["BROADCAST", *(["UP", "LOWER_UP"] if up else [])], "operstate": "UNKNOWN" if name == "lo" else "UP" if up else "DOWN",
            "addr_info": [{"local": address.partition("/")[0], "prefixlen": int(address.partition("/")[2])} for address in addresses]}


def links(**changed):
    table = {"lo": link("lo", "10.254.0.1/32"), "mgmt": link("mgmt", "127.0.0.1/8"), "vlan102": link("vlan102", "10.15.50.252/24", "fe80::1/64"),
             "vlan102_v0": link("vlan102-v0", "10.15.50.1/24", "2001:db8::1/64", on="vlan102"), "swp5": link("swp5", "10.0.0.0/31", "2001:db8:5::1/128")}
    return json.dumps([row for row in {**table, **changed}.values() if row])


class AddressTests(unittest.TestCase):
    def missing(self, text=INTERFACES, files=None, **changed):
        return rows(ask("addresses", {"/etc/network/interfaces": text, **(files or {})}, ip=links(**changed)))

    def test_every_address_is_there(self):
        self.assertEqual(self.missing(), [])
        self.assertEqual(ask("addresses", {"/etc/network/interfaces": INTERFACES}, ip=links())["read"], 7)

    def test_the_gateway_was_deleted(self):
        self.assertEqual(self.missing(vlan102_v0=link("vlan102-v0", "2001:db8::1/64", on="vlan102")), [["vlan102", "10.15.50.1/24", "up"]])
        self.assertEqual(self.missing(vlan102=link("vlan102")), [["vlan102", "10.15.50.252/24", "up"]])
        # An interface that went down by hand and came back has lost its IPv6 addresses
        self.assertEqual(self.missing(swp5=link("swp5", "10.0.0.0/31")), [["swp5", "2001:db8:5::1", "up"]])
        self.assertEqual(self.missing(vlan102=link("vlan102", "10.15.50.252/16")), [["vlan102", "10.15.50.252/24", "up"]])

    def test_an_interface_that_is_down_or_gone(self):
        self.assertEqual(self.missing(swp5=link("swp5", up=False)), [])
        self.assertEqual(self.missing(swp5=None), [["swp5", "10.0.0.0/31", "none"], ["swp5", "2001:db8:5::1", "none"]])
        self.assertEqual(self.missing(INTERFACES.replace("auto swp5", ""), swp5=None), [])        # nothing starts it

    def test_an_interface_that_gets_none_of_its_addresses(self):
        """ifupdown2 ignores the address of a port that is in a bridge or in a bond, which stays there when a routed port is made one of them, and that of a bridge with VLANs."""
        for line in ("auto br_default\niface br_default\n    bridge-ports swp4 swp5\n", "auto bond1\niface bond1\n    bond-slaves swp5\n"):
            self.assertEqual(self.missing(INTERFACES + line, swp5=link("swp5")), [])
        self.assertEqual(self.missing(files={"/sys/class/net/swp5/brport": ""}, swp5=link("swp5")), [])      # a range or a glob names its ports
        bridge = INTERFACES + "auto br1\niface br1\n    address 10.1.1.1/24\n    bridge-vlan-aware yes\n"
        self.assertEqual(self.missing(bridge, br1=link("br1")), [])
        self.assertEqual(self.missing(bridge.replace("yes", "no"), br1=link("br1")), [["br1", "10.1.1.1/24", "up"]])
        # IPv6 is off on the port
        self.assertEqual(self.missing(INTERFACES + "    disable-ipv6 yes\n", swp5=link("swp5", "10.0.0.0/31")), [])

    def test_an_alias_and_a_range(self):
        text = INTERFACES + "auto lo:1\niface lo:1\n    address 10.254.9.9/32\nauto swp[7-8]\niface swp[7-8]\n    address 10.7.7.7/24\n"
        self.assertEqual(self.missing(text), [["lo", "10.254.9.9/32", "up"]])
        self.assertEqual(self.missing(text, lo=link("lo", "10.254.0.1/32", "10.254.9.9/32")), [])

    def test_files_that_it_sources_and_a_template(self):
        more = {"/etc/network/interfaces.d/a.intf": "auto vlan7\niface vlan7\n  address 10.7.0.1\n  netmask 255.255.255.0\n"}
        text = INTERFACES + "source /etc/network/interfaces.d/*.intf\n"
        self.assertEqual(self.missing(text, more, vlan7=link("vlan7", "10.7.0.1/24")), [])
        self.assertEqual(self.missing(text, more, vlan7=link("vlan7")), [["vlan7", "10.7.0.1", "up"]])
        with self.assertRaises(ValueError):
            self.missing("%for number in range(2, 5):\niface vlan${number}\n  address 10.${number}.0.1/24\n%endfor\n")


class ShutTests(unittest.TestCase):
    def shut(self, text=INTERFACES, files=None, **changed):
        return ask("shut", {"/etc/network/interfaces": text, **(files or {})}, ip=links(eth0=link("eth0"), **changed))

    def test_an_interface_that_somebody_shut(self):
        self.assertEqual(self.shut(), {"read": 5, **NOTHING})
        self.assertEqual(rows(self.shut(vlan102=link("vlan102", up=False))), [["vlan102"]])
        # One without a cable is up and has no carrier
        no_cable = {**link("swp5"), "flags": ["NO-CARRIER", "BROADCAST", "MULTICAST", "UP"], "operstate": "DOWN"}
        self.assertEqual(rows(self.shut(swp5=no_cable)), [])

    def test_one_that_is_meant_to_be_down(self):
        down = {"swp5": link("swp5", up=False)}
        self.assertEqual(rows(self.shut(INTERFACES + "    link-down yes\n", **down)), [])
        self.assertEqual(rows(self.shut(INTERFACES.replace("auto swp5", ""), **down)), [])
        self.assertEqual(rows(self.shut(INTERFACES, swp5=None)), [])        # a part of the switch that is not there

    def test_a_switch_in_maintenance_mode(self):
        for mode, answer in (("disabled", [["swp5"]]), ("enabled", None)):
            files = {"/etc/cumulus/maintenance.conf": json.dumps({"maintenance_units": [{"interfaces": "swp1-64", "mode": mode, "name": "all-interfaces"}]}, indent=4)}
            if answer is None:
                with self.assertRaises(ValueError):
                    self.shut(files=files, swp5=link("swp5", up=False))
            else:
                self.assertEqual(rows(self.shut(files=files, swp5=link("swp5", up=False))), answer)


class GatewayTests(unittest.TestCase):
    def other(self, text=INTERFACES, mac="00:00:5e:00:01:01", **changed):
        table = {"vlan102_v0": {**link("vlan102-v0", on="vlan102"), "address": mac}, **changed}
        return ask("gateways", {"/etc/network/interfaces": text}, ip=links(**table))

    def test_the_address_that_the_hosts_learn(self):
        self.assertEqual(self.other(), {"read": 1, **NOTHING})
        self.assertEqual(rows(self.other(mac="00:00:5e:00:01:99")), [["vlan102", "00:00:5e:00:01:99", "00:00:5e:00:01:01"]])

    def test_the_same_one_written_otherwise(self):
        self.assertEqual(rows(self.other(INTERFACES.replace("00:00:5e:00:01:01", "0:0:5E:0:1:1"))), [])

    def test_two_gateways_on_one_interface(self):
        text = INTERFACES.replace("    vlan-raw-device br_default\n", "    vlan-raw-device br_default\n    address-virtual 00:00:5e:00:01:02 10.16.0.1/24\n")
        second = {**link("vlan102-v1", on="vlan102"), "address": "00:00:5e:00:01:02"}
        self.assertEqual(rows(self.other(text, vlan102_v1=second)), [])
        self.assertEqual(rows(self.other(text, vlan102_v1={**second, "address": "00:00:5e:00:01:77"})), [["vlan102", "00:00:5e:00:01:77", "00:00:5e:00:01:02"]])

    def test_a_gateway_that_is_down_or_none(self):
        """The part of the addresses and the one of the shut interfaces tell those."""
        self.assertEqual(self.other(vlan102_v0=None)["read"], 0)
        self.assertEqual(self.other(vlan102_v0={**link("vlan102-v0", on="vlan102", up=False), "address": "00:00:5e:00:01:99"})["read"], 0)
        self.assertEqual(self.other(INTERFACES.replace("address-virtual 00:00:5e:00:01:01 10.15.50.1/24 2001:DB8::1/64", "address-virtual-ipv6-addrgen off"))["read"], 0)


class SuppressionTests(unittest.TestCase):
    VXLAN = INTERFACES + "auto vxlan48\niface vxlan48\n    bridge-vlan-vni-map 10=10 20=20\n    bridge-learning off\n"

    def off(self, state="0", text=VXLAN, **files):
        port = "/sys/class/net/{}/brport/neigh_suppress"
        return ask("suppression", {"/etc/network/interfaces": text, port.format("vxlan48"): state + "\n", port.format("swp7"): "0\n", **files})

    def test_who_answers_the_arp_requests(self):
        self.assertEqual(self.off("1"), {"read": 1, **NOTHING})     # and a port of a server never does
        self.assertEqual(rows(self.off()), [["vxlan48"]])
        self.assertEqual(rows(self.off(text=self.VXLAN.replace("bridge-vlan-vni-map 10=10 20=20", "vxlan-id 10"))), [["vxlan48"]])

    def test_where_it_is_off_on_purpose(self):
        self.assertEqual(rows(self.off(text=self.VXLAN + "    bridge-arp-nd-suppress off\n")), [])
        self.assertEqual(rows(self.off(text=self.VXLAN + "iface br_qinq\n    bridge-vlan-protocol 802.1ad\n")), [])
        policy = {"/etc/network/ifupdown2/policy.d/site.json": '{"bridge": {"module_globals": {"bridge-vxlan-arp-nd-suppress": "no"}}}'}
        self.assertEqual(rows(self.off(**policy)), [])


class MlagTests(unittest.TestCase):
    PEERLINK = INTERFACES + "auto peerlink.4094\niface peerlink.4094\n    clagd-peer-ip linklocal\n    clagd-priority 1000\n    clagd-sys-mac 44:38:39:BE:EF:AA\n"

    def priority(self, runs, text=PEERLINK):
        return ask("mlag", {"/etc/network/interfaces": text}, clagctl=json.dumps({"status": {"ourPriority": runs}}))

    def test_the_priority_that_somebody_typed(self):
        self.assertEqual(self.priority(1000), {"read": 1, **NOTHING})
        self.assertEqual(rows(self.priority(3000)), [["3000", "1000"]])
        # clagd's own one, without a line
        without = self.PEERLINK.replace("    clagd-priority 1000\n", "")
        self.assertEqual([rows(self.priority(value, without)) for value in (32768, 1000)], [[], [["1000", "32768"]]])

    def test_where_it_is_not_asked(self):
        self.assertEqual(ask("mlag", {"/etc/network/interfaces": INTERFACES})["read"], 0)       # no MLAG, and no call of clagctl
        self.assertEqual(self.priority(4096, self.PEERLINK.replace("clagd-priority 1000", "clagd-args --priority 4096"))["read"], 0)
        with self.assertRaises(OSError):
            ask("mlag", {"/etc/network/interfaces": self.PEERLINK})     # clagd does not run


class NameTests(unittest.TestCase):
    def name(self, runs, file="leaf-02\n", hook='SETHOSTNAME="no"\n'):
        files = {"/etc/hostname": file, "/etc/dhcp/dhclient-exit-hooks.d/dhcp-sethostname": hook}
        with mock.patch.object(own_state.os, "uname", lambda: mock.Mock(nodename=runs)):
            return ask("name", files)

    def test_a_switch_that_calls_itself_by_the_name_of_another(self):
        self.assertEqual(self.name("leaf-02"), {"read": 1, **NOTHING})
        self.assertEqual(rows(self.name("leaf-03")), [["leaf-03", "leaf-02"]])

    def test_a_domain_and_capitals_are_no_other_name(self):
        self.assertEqual(rows(self.name("leaf-02", "Leaf-02.example.net\n")), [])
        self.assertEqual(rows(self.name("leaf-02.example.net")), [])

    def test_a_name_from_the_dhcp_server(self):
        for hook in ('SETHOSTNAME="yes"\n', "SETHOSTNAME=yes\n"):
            self.assertEqual(self.name("leaf-03", hook=hook)["read"], 0)


class LoginTests(unittest.TestCase):
    """Each NFA up to 0.1.88 gave the switches of 5.9 and later a password and did not tell NVUE. The next apply brought that of the factory back."""
    # Of "another", made for this test
    OTHER = "$6$saltsalt$" + "x" * 86

    def places(self, kept, startup=None, interfaces="# Auto-generated by NVUE!\nauto lo\n"):
        files = {"/etc/shadow": f"root:*:19000:0:99999:7:::\ncumulus:{kept}:19000:0:99999:7:::\nsomebody:{own_state.FACTORY}:1::::::\n", "/etc/network/interfaces": interfaces}
        if startup is not None:
            files["/etc/nvue.d/startup.yaml"] = f"- set:\n    system:\n      aaa:\n        user:\n          cumulus:\n            hashed-password: {startup}\n"
        return rows(ask("login", files))

    def test_where_it_still_is(self):
        self.assertEqual(self.places(own_state.FACTORY, own_state.FACTORY), [["account"], ["nvue"]])
        self.assertEqual(self.places(self.OTHER, own_state.FACTORY), [["nvue"]])
        self.assertEqual(self.places(self.OTHER, self.OTHER), [])
        self.assertEqual(self.places(self.OTHER), [])
        self.assertEqual([self.places(kept) for kept in ("*", "!", "")], [[]] * 3)      # nobody can log in with it
        # Configured by files: what NVUE has is never applied there, and to do so would take the switch off the network
        by_hand = "auto swp1\niface swp1\n    address 192.0.2.1/31\n"
        self.assertEqual([self.places(kept, own_state.FACTORY, by_hand) for kept in (own_state.FACTORY, self.OTHER)], [[["account"]], []])

    @unittest.skipUnless(importlib.util.find_spec("crypt"), "this Python has no crypt")
    def test_the_same_password_with_another_salt(self):
        import crypt
        self.assertEqual(self.places(crypt.crypt("cumulus", "$6$abcdefgh$")), [["account"]])
        self.assertEqual(self.places(crypt.crypt("Cumulus", "$6$abcdefgh$")), [])

    def test_it_is_that_of_the_ztp_script(self):
        self.assertIn(f'factory = "{own_state.FACTORY}"', (HERE.parent / "html/cumulus-ztp.sh").read_text())

    def test_only_where_it_is_leaves_the_switch(self):
        said = json.dumps(ask("login", {"/etc/shadow": f"cumulus:{own_state.FACTORY}:1::::::\n"}))
        self.assertEqual(json.loads(said), {"read": 1, "rows": [["account"]], "more": 0})

    def test_it_is_no_finding(self):
        for places, kept in (([["account"], ["nvue"]], "account"), ([["nvue"]], "nvue"), ([], None), ([["elsewhere"]], None)):
            content = section({**HEALTHY, "login": {"read": 1, "rows": places, "more": 0}})
            self.assertEqual(not_as_configured.factory_password(content), kept)
            self.assertEqual(not_as_configured.parse(content, 1_800_000_000), not_as_configured.parse(section(HEALTHY), 1_800_000_000))
        for content in ("", section(HEALTHY), section({"login": []}), section({"login": {"rows": [["account", 1]], "more": 0}}), "===OWN_STATE_START===\n{\n===OWN_STATE_END===\n"):
            self.assertIsNone(not_as_configured.factory_password(content))
        # Neither a check, which pages and messages count, nor a word in one of the programs that do
        self.assertFalse([check for check in not_as_configured.CHECKS if "password" in check])
        for name in ("process_fabric_check_data.py", "check_alerts.py", "problem_events.py", "../html/start.html", "../html/ai-api.sh"):
            self.assertNotIn("factory_password", (HERE / name).read_text(), name)


class FileTests(unittest.TestCase):
    HEAD = "{0} Auto-generated by NVUE!\n{0} Any local modifications will prevent NVUE from re-generating this file.\n{0} md5sum: {1}\n"

    def test_the_sum_in_the_head_of_a_file(self):
        with tempfile.TemporaryDirectory() as folder:
            def write(name, body, sign="#", now=None):
                path = Path(folder, name)
                path.parent.mkdir(exist_ok=True)
                path.write_text(self.HEAD.format(sign, hashlib.md5(body.encode()).hexdigest()) + (body if now is None else now))
                os.utime(path, (1_800_000_000,) * 2)
                return str(path)
            write("network/interfaces", "auto lo\n")
            write("frr/frr.conf", "router bgp 65001\n", "!")
            write("bind/named.conf", "zone\n", "//")
            Path(folder, "motd").write_text("Auto-generated by nobody\n")
            Path(folder, "sources.list").write_text("# Auto-generated by NVUE!\n\ndeb x\n")
            Path(folder, "link.conf").symlink_to(Path(folder, "gone"))
            self.assertEqual(own_state.files(folder), {"read": 3, **NOTHING})
            changed = write("cumulus/switchd.conf", "stats = 1\n", now="stats = 2\n")
            self.assertEqual(own_state.files(folder), {"read": 4, "rows": [[changed, 1_800_000_000]], "more": 0})
            # Who says "write" in vtysh has FRR's own text in the file, and its head is gone
            path = Path(folder, "frr/frr.conf")
            path.write_text("frr version 10.6.0\nfrr defaults datacenter\nhostname leaf-01\nrouter bgp 65001\n")
            os.utime(path, (1_800_000_600,) * 2)
            self.assertEqual(rows(own_state.files(folder)), [[changed, 1_800_000_000]])        # nobody has said that NVUE writes it
            Path(folder, "nvue.d").mkdir()
            for part, its in (("vrr: {}", []), ("bgp: {}", [[str(path), 1_800_000_600]])):
                Path(folder, "nvue.d/startup.yaml").write_text(f"- set:\n    vrf:\n      default:\n        router:\n          {part}\n")
                self.assertEqual(rows(own_state.files(folder)), [[changed, 1_800_000_000], *its], part)
            # The name that DHCP gives the switch stands in /etc/hosts
            hosts = write("hosts", "127.0.1.1 cumulus\n", now="127.0.1.1 leaf-01\n")
            hook = Path(folder, "dhcp/dhclient-exit-hooks.d/dhcp-sethostname")
            hook.parent.mkdir(parents=True)
            for wanted, its in (("no", [[hosts, 1_800_000_000]]), ("yes", [])):
                hook.write_text(f'# change SETHOSTNAME to "yes"\nSETHOSTNAME="{wanted}"\n')
                self.assertEqual([row for row in rows(own_state.files(folder)) if row[0] == hosts], its, wanted)
            # Whoever keeps the files by hand changes what NVUE wrote at the first start, and for good
            Path(folder, "network/interfaces").write_text("auto lo\niface lo inet loopback\n")
            self.assertEqual(own_state.files(folder), {"read": 0, **NOTHING})


POLICY = {"/etc/cumulus/acl/policy.conf": "include /etc/cumulus/acl/policy.d/*.rules\n", "/etc/cumulus/acl/policy.d/tmp": None, "/etc/cumulus/acl/policy.d/00control_plane.rules": """
INGRESS_INTF = swp+
INGRESS_CHAIN = INPUT,FORWARD
SOFT = "127.0.0.0/8,10.1.2.3/24"
[iptables]
# -A INPUT -i swp21 -j DROP
-A $INGRESS_CHAIN --in-interface $INGRESS_INTF -s $SOFT -j DROP
-A INPUT -i $INGRESS_INTF -p tcp --dport bgp -j POLICE --set-rate 2000
-A INPUT -p udp -m multiport --dports 67,68 -j ACCEPT
[ebtables]
-A INPUT -p IPv4 --ip-proto igmp -i swp+ -j police
"""}
del POLICY["/etc/cumulus/acl/policy.d/tmp"]
LOADED = {"/proc/net/ip_tables_names": "nat\nmangle\nfilter\nraw\n", "/proc/net/ip6_tables_names": "filter\n"}
CHAINS = "-P INPUT ACCEPT\n-P FORWARD ACCEPT\n"
OWN_RULES = CHAINS + """-A INPUT -s 127.0.0.0/8 -i swp+ -j DROP
-A INPUT -s 10.1.2.0/24 -i swp+ -j DROP
-A INPUT -i swp+ -p tcp -m tcp --dport 179 -j POLICE --set-rate 2000
-A INPUT -p udp -m multiport --dports 67,68 -j ACCEPT
"""


class RuleTests(unittest.TestCase):
    def typed(self, filter4=OWN_RULES, mangle=CHAINS, filter6=CHAINS, bridge="*filter\n:INPUT ACCEPT\n-A INPUT -p IPv4 -i swp+ --ip-proto igmp -j police\n", files=None):
        asked = []
        answer = ask("rules", {**POLICY, **LOADED, **(files or {})}, iptables=lambda _t, table, _s: asked.append(table) or {"filter": filter4, "mangle": mangle, "nat": CHAINS}[table],
                     ip6tables=lambda _t, table, _s: {"filter": filter6}[table], ebtables_save=lambda: bridge)
        self.assertEqual(asked, ["filter", "mangle", "nat"])
        return rows(answer)

    def test_the_rules_of_the_policy_files(self):
        self.assertEqual(self.typed(), [])

    def test_a_rule_that_somebody_typed(self):
        for rule, drops in (("-A INPUT -i swp21 -j DROP", True), ("-A INPUT -i swp+ -p udp -m udp --dport 3784 -j DROP", True), ("-A FORWARD -s 10.9.9.9/32 -j REJECT --reject-with icmp-port-unreachable", True),
                            ("-A FORWARD -o bond1 -j ACCEPT", False), ("-A FORWARD -j DROP", True), ("-P FORWARD DROP", True)):
            with self.subTest(rule=rule):
                self.assertEqual(self.typed(OWN_RULES + rule + "\n"), [["iptables " + rule, drops]])
        self.assertEqual(self.typed(mangle=CHAINS + "-A PREROUTING -i swp9 -j DROP\n"), [["iptables -t mangle -A PREROUTING -i swp9 -j DROP", True]])
        self.assertEqual(self.typed(filter6=CHAINS + "-A INPUT -s 2001:db8::/32 -j DROP\n"), [["ip6tables -A INPUT -s 2001:db8::/32 -j DROP", True]])
        self.assertEqual(self.typed(bridge="*filter\n-A FORWARD -i swp21 -j DROP\n"), [["ebtables -A FORWARD -i swp21 -j DROP", True]])

    def test_a_rule_that_is_printed_otherwise_than_it_is_written(self):
        """NVUE's own lists have most of these forms: each of them was a rule typed by hand, and a critical one where it denies."""
        for section, written, *printed in (
                ("iptables", "-A FORWARD -i swp1 -p tcp -m multiport --sports 4500,1000:3500 -j DROP", "-A FORWARD -i swp1 -p tcp -m multiport --sports 4500,1000:3500 -j DROP"),
                ("iptables", "-A FORWARD -i swp1 -p udp --dport bootps:bootpc -j DROP", "-A FORWARD -i swp1 -p udp -m udp --dport 67:68 -j DROP"),
                ("iptables", "LOW = 67\nHIGH = 68\n-A FORWARD -i swp1 -p udp --dport $LOW:$HIGH -j DROP", "-A FORWARD -i swp1 -p udp -m udp --dport 67:68 -j DROP"),
                ("iptables", "-A FORWARD -i swp1 -p tcp --dport 1024: -j DROP", "-A FORWARD -i swp1 -p tcp -m tcp --dport 1024:65535 -j DROP"),
                ("iptables", "-A FORWARD -i swp1 -p tcp --dport :1023 -j DROP", "-A FORWARD -i swp1 -p tcp -m tcp --dport 0:1023 -j DROP"),
                ("iptables", "-A FORWARD -i swp1 -p tcp --dport www -j DROP", "-A FORWARD -i swp1 -p tcp -m tcp --dport 80 -j DROP"),
                ("iptables", "-A FORWARD -i swp1 -s !10.9.0.0/255.255.0.0 -j DROP", "-A FORWARD ! -s 10.9.0.0/16 -i swp1 -j DROP"),
                ("iptables", "-A INPUT -s 0.0.0.0/0 -j DROP", "-A INPUT -j DROP"),
                ("ebtables", "-A FORWARD -i swp1 -d 01:80:c2:00:00:0e/ff:ff:ff:ff:ff:ff -j DROP", "-A FORWARD -d 1:80:c2:0:0:e -i swp1 -j DROP"),
                ("ebtables", "-A FORWARD -i swp1 -s 00:50:56:0A:01:02 --ip-src 10.1.10.21 -j ACCEPT", "-A FORWARD -s 0:50:56:a:1:2 -i swp1 --ip-src 10.1.10.21 -j ACCEPT"),
                ("ebtables", "-A FORWARD -d 01:80:c2:00:00:00 -j DROP\n-A FORWARD -d ff:ff:ff:ff:ff:ff -j DROP\n-A FORWARD -d 01:00:00:00:00:00/01:00:00:00:00:00 -j DROP",
                 "-A FORWARD -d BGA -j DROP", "-A FORWARD -d Broadcast -j DROP", "-A FORWARD -d Multicast -j DROP")):
            with self.subTest(written=written):
                files = {"/etc/cumulus/acl/policy.d/50_own.rules": f"[{section}]\n{written}\n"}
                lines = "".join(line + "\n" for line in printed)
                typed = dict(bridge="*filter\n" + lines) if section == "ebtables" else dict(filter4=OWN_RULES + lines)
                self.assertEqual(self.typed(**typed, files=files), [])
                self.assertEqual(len(self.typed(**typed)), len(printed))        # without that file each was typed

        self.assertEqual(self.typed(filter6=CHAINS + "-A INPUT -s 2001:db8::/32 -j DROP\n", files={"/etc/cumulus/acl/policy.d/50_own.rules": "[ip6tables]\n-A INPUT -s 2001:DB8::/ffff:ffff:: -j DROP\n"}), [])

    def test_a_policy_from_another_folder(self):
        conf = {"/etc/cumulus/acl/policy.conf": "include /etc/cumulus/acl/policy.d/*.rules\ninclude /etc/cumulus/acl/site/*.rules\n", "/etc/cumulus/acl/site/10.rules": "[iptables]\n-A INPUT -i swp21 -j DROP\n"}
        self.assertEqual(self.typed(OWN_RULES + "-A INPUT -i swp21 -j DROP\n", files=conf), [])

    def test_the_ebtables_of_an_older_release_has_no_save(self):
        listed = "ebtables -t filter -P INPUT ACCEPT\nebtables -t filter -A INPUT -p IPv4 -i swp+ --ip-proto igmp -j police\nebtables -t filter -A FORWARD -i swp21 -j DROP\n"
        answer = ask("rules", {**POLICY, "/proc/net/ip_tables_names": "filter\n", "/proc/net/ip6_tables_names": ""}, iptables=OWN_RULES, ebtables=lambda *words: listed if "--Lx" in words else None)
        self.assertEqual(rows(answer), [["ebtables -A FORWARD -i swp21 -j DROP", True]])

    def test_what_the_switch_puts_there_itself(self):
        docker = "-A FORWARD -o docker0 -j DOCKER\n-A FORWARD -i docker0 ! -o docker0 -j ACCEPT\n-A FORWARD -i br-0123456789ab -j ACCEPT\n"
        docker += "-A POSTROUTING -s 172.17.0.2/32 -d 172.17.0.2/32 -p tcp -m tcp --dport 80 -j MASQUERADE\n"
        flowspec = "-A PREROUTING -m set --match-set match0x5612 src,dst -j DROP\n"
        self.assertEqual(self.typed(OWN_RULES + docker, CHAINS + flowspec), [])
        # 802.1X: nobody has signed in at this port yet
        guarded = {"/etc/hostapd.conf": "driver=wired\ninterfaces=swp20,swp21\n"}
        self.assertEqual(self.typed(OWN_RULES + "-A INPUT -i swp21 -j DROP\n-A OUTPUT -o swp21 -j DROP\n", files=guarded), [])
        self.assertEqual(len(self.typed(OWN_RULES + "-A INPUT -i swp22 -j DROP\n", files=guarded)), 1)

    def test_a_table_that_is_not_loaded_is_not_asked_for(self):
        answer = ask("rules", {**POLICY, "/proc/net/ip_tables_names": "filter\n", "/proc/net/ip6_tables_names": ""}, iptables=lambda _t, table, _s: {"filter": OWN_RULES}[table], ebtables_save="")
        self.assertEqual(answer, {"read": 4, **NOTHING})


class RouteTests(unittest.TestCase):
    ENDS = [{"type": "unreachable", "dst": "default", "table": "mgmt", "metric": 4278198272}, {"type": "unreachable", "dst": "default", "dev": "lo", "table": "RED", "metric": 4278198272}]

    def typed(self, *four, six=(), interfaces="iface lo inet loopback\n"):
        return rows(ask("routes", {"/etc/network/interfaces": interfaces}, ip=lambda _j, family, *_: json.dumps([*self.ENDS, *(four if family == "-4" else six)])))

    def test_the_ends_of_the_vrfs_are_none(self):
        self.assertEqual(self.typed(), [])
        self.assertEqual(rows(ask("routes", {"/etc/network/interfaces": ""}, ip="")), [])

    def test_routes_that_somebody_typed(self):
        hole = {"type": "blackhole", "dst": "10.9.0.0/16", "table": "RED", "flags": []}
        self.assertEqual(self.typed(hole, {"dst": "10.8.0.0/16", "gateway": "10.0.0.1", "dev": "swp5"}, {"dst": "default", "via": {"family": "inet6", "host": "fe80::2"}, "dev": "swp1"}, hole,
                                    six=[{"dst": "default", "dev": "swp1", "table": "BLUE"}]),
                         [["RED", "10.9.0.0/16", "blackhole", ""], ["default", "10.8.0.0/16", "unicast", "via 10.0.0.1 dev swp5"], ["default", "0.0.0.0/0", "unicast", "via fe80::2 dev swp1"],
                          ["BLUE", "::/0", "unicast", "dev swp1"]])

    def test_the_way_to_the_management_and_a_route_of_the_interfaces_file(self):
        self.assertEqual(self.typed({"dst": "default", "gateway": "192.0.2.1", "dev": "eth0", "table": "mgmt"}, {"dst": "172.17.0.0/16", "dev": "docker0"}), [])
        own = "iface swp5\n  address 10.0.0.0/31\n  post-up ip route add 10.8.0.0/16 via 10.0.0.1\n"
        route = {"dst": "10.8.0.0/16", "gateway": "10.0.0.1", "dev": "swp5"}
        self.assertEqual(self.typed(route, interfaces=own), [])
        self.assertEqual(self.typed(route, interfaces="iface swp5\n  up route add -net 10.8.0.0 netmask 255.255.0.0 gw 10.0.0.1\n"), [])
        self.assertEqual(self.typed({"dst": "default", "gateway": "10.2.4.1", "dev": "vlan204"}, interfaces="iface vlan204 inet dhcp\n"), [])
        # The kernel prints them in its own form
        for written, kernel in (("0.0.0.0/0", "default"), ("default", "default"), ("10.8.1.1/32", "10.8.1.1")):
            self.assertEqual(self.typed({**route, "dst": kernel}, interfaces=f"iface swp5\n  post-up ip route add {written} via 10.0.0.1\n"), [])
        self.assertEqual(self.typed(six=[{"dst": "2001:db8:5::/48", "gateway": "fe80::1", "dev": "swp5"}], interfaces="iface swp5\n  post-up ip -6 route add 2001:DB8:5:0::/48 via fe80::1 dev swp5\n"), [])
        # An address is no route, and 10.18.0.0/16 another one
        self.assertEqual(len(self.typed({**route, "dst": "10.0.0.0"}, {**route, "dst": "0.8.0.0/16"}, interfaces=own)), 2)

    def test_a_script_that_an_interface_runs(self):
        files = {"/etc/network/interfaces": "iface swp5\n  post-up /usr/local/bin/ways.sh swp5\n", "/usr/local/bin/ways.sh": "#!/bin/sh\nip route add 10.8.0.0/16 via 10.0.0.1\n"}
        ways = json.dumps([{"dst": "10.8.0.0/16", "gateway": "10.0.0.1", "dev": "swp5"}])
        self.assertEqual(rows(ask("routes", files, ip=lambda _j, family, *_: ways if family == "-4" else "")), [])
        self.assertEqual(len(rows(ask("routes", {**files, "/usr/local/bin/ways.sh": "#!/bin/sh\n"}, ip=lambda _j, family, *_: ways if family == "-4" else ""))), 1)
        loop = "#!/bin/sh\nNETS='10.7.0.0/16 10.8.0.0/16'\nfor net in $NETS; do\n  ip route add $net via 10.0.0.1\ndone\n"
        self.assertEqual(rows(ask("routes", {**files, "/usr/local/bin/ways.sh": loop}, ip=lambda _j, family, *_: ways if family == "-4" else "")), [])


class SettingTests(unittest.TestCase):
    FILES = {"/etc/sysctl.d/enable_forwarding.conf": "# for a router\nnet.ipv4.ip_forward = 1\nnet.ipv6.conf.all.forwarding = 1\n", "/etc/sysctl.d/route.conf": "-net/ipv4/fib_multipath_hash_policy=0\n",
             "/etc/sysctl.d/zz.conf": "net.ipv4.fib_multipath_hash_policy=1\nkernel.pid_max = 4\n", "/proc/sys/net/ipv4/ip_forward": "1\n", "/proc/sys/net/ipv6/conf/all/forwarding": "1\n",
             "/proc/sys/net/ipv4/fib_multipath_hash_policy": "1\n"}

    def test_against_the_files_that_the_switch_reads_when_it_starts(self):
        self.assertEqual(ask("settings", self.FILES), {"read": 3, **NOTHING})
        self.assertEqual(rows(ask("settings", {**self.FILES, "/proc/sys/net/ipv4/ip_forward": "0\n"})), [["net.ipv4.ip_forward", "0", "1"]])
        self.assertEqual(rows(ask("settings", {**self.FILES, "/proc/sys/net/ipv4/fib_multipath_hash_policy": "0\n"})), [["net.ipv4.fib_multipath_hash_policy", "0", "1"]])
        # Who wants it so says it in the last file, or in the configuration of FRR
        off = {**self.FILES, "/proc/sys/net/ipv4/ip_forward": "0\n"}
        self.assertEqual(rows(ask("settings", {**off, "/etc/sysctl.d/zzz.conf": "net.ipv4.ip_forward=0   # bridges only\n"})), [])
        self.assertEqual(rows(ask("settings", {**off, "/etc/frr/frr.conf": "log syslog\nno ip forwarding\n"})), [])
        self.assertEqual(rows(ask("settings", {**self.FILES, "/run/sysctl.d/zz.conf": "net.ipv4.fib_multipath_hash_policy=0\n"})), [])        # the one in /etc holds
        # systemd reads /etc/sysctl.conf by the link 99-sysctl.conf, before enable_forwarding.conf
        self.assertEqual(rows(ask("settings", {**self.FILES, "/etc/sysctl.d/99-sysctl.conf": "net.ipv4.ip_forward=0\n", "/etc/sysctl.conf": "net.ipv4.ip_forward=0\n"})), [])


FRR = """# md5sum: 1
frr defaults datacenter
router bgp 65001 vrf default
neighbor SPINES peer-group
no neighbor SPINES capability extended-nexthop
neighbor 10.0.0.1 peer-group SPINES
neighbor 10.0.0.1 timers 10 30
neighbor SPINES timers 10 30
neighbor 10.0.0.1 password hush
address-family ipv4 unicast
maximum-paths 128
distance bgp 20 200 200
neighbor SPINES activate
neighbor 10.0.0.1 activate
exit-address-family
address-family l2vpn evpn
neighbor SPINES activate
neighbor 10.0.0.1 activate
advertise-all-vni
exit-address-family
! end of router bgp 65001 vrf default
"""
RUNNING = """Building configuration...

Current configuration:
!
frr version 10.6.0
frr defaults datacenter
hostname leaf-01
service integrated-vtysh-config
!
router bgp 65001
 neighbor SPINES peer-group
 neighbor SPINES timers 10 30
 neighbor 10.0.0.1 peer-group SPINES
 neighbor 10.0.0.1 password hush
 !
 address-family ipv4 unicast
  maximum-paths 128
 exit-address-family
 !
 address-family l2vpn evpn
  neighbor SPINES activate
  advertise-all-vni
 exit-address-family
exit
!
end
"""
DIFFERS = """
Lines To Delete
===============
no hostname leaf-01
router bgp 65001
 no neighbor 10.0.0.1 password typed
exit
router bgp 65001
 address-family ipv4 unicast
  no maximum-paths 1
 exit
exit
router bgp 65001
 address-family ipv4 unicast
  neighbor 10.0.0.1 activate
 exit
exit

Lines To Add
============
no ip route 10.9.0.0/16 blackhole
no ip  prefix-list LOOPBACKS
router bgp 65001
 no neighbor SPINES capability extended-nexthop
exit
router bgp 65001
 neighbor 10.0.0.1 timers 10 30
exit
router bgp 65001
 neighbor 10.0.0.1 password hush
exit
router bgp 65001
 address-family ipv4 unicast
  maximum-paths 128
 exit
exit
router bgp 65001
 address-family ipv4 unicast
  neighbor 10.0.0.1 activate
 exit
exit
router bgp 65001 vrf RED
 address-family l2vpn evpn
  advertise ipv4 unicast
 exit
exit
router bgp 65001 vrf RED
 address-family ipv4 unicast
exit
"""


class FrrTests(unittest.TestCase):
    def test_what_is_written_otherwise_is_no_difference(self):
        """And FRR's own comparison, which takes its time over a large file, is not asked for it."""
        answer = ask("frr", {"/etc/frr/frr.conf": FRR}, vtysh=RUNNING)
        self.assertEqual({key: answer[key] for key in NOTHING}, NOTHING)
        self.assertEqual(ask("frr", {"/etc/frr/frr.conf": FRR}, vtysh=RUNNING + "!\n"), answer)
        # Another file, and another release, which can print the same one in another way: what was remembered does not hold any more
        for changed in (ask("frr", {"/etc/frr/frr.conf": FRR + "!\n"}, vtysh=RUNNING), ask("frr", {"/etc/frr/frr.conf": FRR}, vtysh=RUNNING.replace("10.6.0", "10.7.0")),
                        ask("frr", {"/etc/frr/frr.conf": FRR, "/etc/frr/frr.conf.d/10.conf": "!\n"}, vtysh=RUNNING)):
            self.assertNotEqual(changed["file"], answer["file"])

    def test_lines_that_differ(self):
        runs = RUNNING.replace("maximum-paths 128", "maximum-paths 1\n  no neighbor 10.0.0.1 activate").replace("hush", "typed") + "ip route 10.9.0.0/16 blackhole\nip prefix-list LOOPBACKS seq 15 permit 10.255.0.0/16\n"
        asked = []
        answer = ask("frr", {"/etc/frr/frr.conf": FRR}, vtysh=runs, python3=lambda *command: asked.append(command) or DIFFERS)
        self.assertEqual(asked, [("-B", "/usr/lib/frr/frr-reload.py", "--test", "/etc/frr/frr.conf")])
        unicast = "router bgp 65001 / address-family ipv4 unicast"
        hidden = ["router bgp 65001", "neighbor 10.0.0.1 password [hidden]"]
        self.assertEqual(rows(answer), [["runs", "", "ip route 10.9.0.0/16 blackhole"], ["runs", *hidden], ["runs", unicast, "maximum-paths 1"], ["runs", unicast, "no neighbor 10.0.0.1 activate"],
                                        ["runs", "", "ip prefix-list LOOPBACKS seq 15 permit 10.255.0.0/16"], ["file", *hidden], ["file", unicast, "maximum-paths 128"], ["file", "router bgp 65001 vrf RED / address-family l2vpn evpn", "advertise ipv4 unicast"],
                                        ["file", "router bgp 65001 vrf RED", "address-family ipv4 unicast"]])
        self.assertNotIn("hush", json.dumps(answer))
        self.assertNotIn("typed", json.dumps(answer))

    def test_a_family_that_a_neighbor_was_taken_out_of(self):
        """In IPv4 FRR does not print that a neighbor is active, in EVPN it does: the same line is a default there and none here."""
        gone = "Lines To Add\n============\n" + "".join(f"router bgp 65001\n address-family {family}\n  neighbor {name} activate\n exit\nexit\n"
                                                       for family in ("ipv4 unicast", "l2vpn evpn") for name in ("SPINES", "10.0.0.1"))
        answer = ask("frr", {"/etc/frr/frr.conf": FRR}, vtysh=RUNNING.replace("  neighbor SPINES activate\n", ""), python3=gone)
        self.assertEqual(rows(answer), [["file", "router bgp 65001 / address-family l2vpn evpn", "neighbor SPINES activate"]])

    def differ(self, file, runs):
        """Without FRR's own comparison: it is not asked about these lines."""
        return rows(ask("frr", {"/etc/frr/frr.conf": FRR + file}, vtysh=RUNNING.replace("!\nend", runs + "!\nend")))

    def test_routes_networks_and_targets_that_frr_prints_otherwise(self):
        """FRR turns the options round and leaves out what is so anyway. NVUE writes the first ones for a static route of a VRF, all of them stand in files that somebody writes."""
        for file, runs in (
                ("vrf RED\nip route 10.1.1.5/32 10.5.5.11 nexthop-vrf RED\nexit-vrf\n", "vrf RED\n ip route 10.1.1.5/32 10.5.5.11\nexit-vrf\n"),
                ("ip route 10.20.0.0/16 blackhole 200 tag 77\n", "ip route 10.20.0.0/16 blackhole tag 77 200\n"),
                ("vrf RED\nvni 4001\nexit-vrf\nip route 10.22.0.0/16 10.0.0.1 nexthop-vrf default 1\n", "ip route 10.22.0.0/16 10.0.0.1\n!\nvrf RED\n vni 4001\nexit-vrf\n"),
                ("ip route 10.24.0.0 255.255.0.0 10.0.0.1\nip route 0.0.0.0 0.0.0.0 10.0.0.1\n", "ip route 0.0.0.0/0 10.0.0.1\nip route 10.24.0.0/16 10.0.0.1\n"),
                ("vrf RED\nexit-vrf\nip route 10.28.0.0/16 10.0.0.1 vrf RED\n", "vrf RED\n ip route 10.28.0.0/16 10.0.0.1\nexit-vrf\n"),
                ("ipv6 route 2001:DB8:50:0::/64 2001:DB8:1:0:0::1\n", "ipv6 route 2001:db8:50::/64 2001:db8:1::1\n"),
                ("router ospf\nnetwork 10.1.1.1/24 area 0\narea 1 range 10.2.0.1/16\nredistribute static metric 20 metric-type 2 route-map ALL\n",
                 "router ospf\n redistribute static metric 20 route-map ALL\n network 10.1.1.0/24 area 0.0.0.0\n area 0.0.0.1 range 10.2.0.0/16\nexit\n"),
                ("router bgp 65001 vrf RED\naddress-family ipv4 unicast\nnetwork 10.46.0.0 mask 255.255.0.0\naggregate-address 10.45.0.0 255.255.0.0 summary-only as-set\nredistribute connected route-map ALL metric 5\nexit-address-family\n"
                 "address-family l2vpn evpn\nroute-target both 65001:4001\nroute-target import 65001:7 *:8\nexit-address-family\n",
                 "router bgp 65001 vrf RED\n !\n address-family ipv4 unicast\n  network 10.46.0.0/16\n  aggregate-address 10.45.0.0/16 as-set summary-only\n  redistribute connected metric 5 route-map ALL\n exit-address-family\n !\n"
                 " address-family l2vpn evpn\n  route-target import *:8\n  route-target import 65001:7\n  route-target import 65001:4001\n  route-target export 65001:4001\n exit-address-family\nexit\n")):
            with self.subTest(file=file):
                # Without these sections the other lines are the same ones, and FRR's own comparison is not asked
                self.assertEqual(self.differ(file, runs), [])

    def test_a_route_a_network_or_a_target_that_differs(self):
        evpn = "router bgp 65001 vrf RED\n address-family l2vpn evpn\n  route-target import 65001:4001\n%s exit-address-family\nexit\n"
        where = "router bgp 65001 vrf RED / address-family l2vpn evpn"
        self.assertEqual(self.differ(evpn.replace("import", "both") % "", evpn % ""), [["file", where, "route-target export 65001:4001"]])
        self.assertEqual(self.differ(evpn % "", evpn % "  route-target import 65001:4002\n"), [["runs", where, "route-target import 65001:4002"]])
        # The same route in another VRF, by another next hop, for another network
        ways = "vrf RED\n ip route 10.9.0.0/16 10.0.0.1\nexit-vrf\nvrf BLUE\n%sexit-vrf\n"
        self.assertEqual(self.differ(ways % "", ways % " ip route 10.9.0.0/16 10.0.0.1\n"), [["runs", "vrf BLUE", "ip route 10.9.0.0/16 10.0.0.1"]])
        self.assertEqual(self.differ(ways % "", ways.replace("10.0.0.1", "10.0.0.2") % ""), [["runs", "vrf RED", "ip route 10.9.0.0/16 10.0.0.2"], ["file", "vrf RED", "ip route 10.9.0.0/16 10.0.0.1"]])
        self.assertEqual(self.differ(ways % "", ways.replace("/16", "/24") % "")[0], ["runs", "vrf RED", "ip route 10.9.0.0/24 10.0.0.1"])
        # One of a VNI is none of the whole family
        vni = evpn % "  vni 101\n   route-target import 65001:101\n  exit-vni\n"
        self.assertEqual(self.differ(vni, vni.replace("65001:101", "65001:102")), [["runs", where + " / vni 101", "route-target import 65001:102"], ["file", where + " / vni 101", "route-target import 65001:101"]])

    def test_a_password_that_somebody_typed(self):
        """It takes the session away for good, and both the command and its value stand in the same line."""
        typed = "Lines To Delete\n===============\nrouter bgp 65001\n no neighbor swp1 password hush7\nexit\n\nLines To Add\n============\nrouter ospf\n area 0 virtual-link 10.1.1.1 message-digest-key 1 md5 hush8\nexit\n"
        answer = ask("frr", {"/etc/frr/frr.conf": FRR + "router ospf\narea 0 virtual-link 10.1.1.1 message-digest-key 1 md5 hush8\n"},
                     vtysh=RUNNING.replace("!\nend", " neighbor swp1 password hush7\nrouter ospf\nexit\n!\nend"), python3=typed)
        self.assertEqual(rows(answer), [["runs", "router bgp 65001", "neighbor swp1 password [hidden]"], ["file", "router ospf", "area 0 virtual-link 10.1.1.1 message-digest-key [hidden]"]])

    def test_a_file_that_was_written_just_now(self):
        """FRR reads it when the apply of NVUE is through."""
        for age in (0, 200):
            with self.assertRaises(ValueError):
                ask("frr", {"/etc/frr/frr.conf": FRR}, vtysh=RUNNING, age=age)
        self.assertEqual(rows(ask("frr", {"/etc/frr/frr.conf": FRR}, vtysh=RUNNING, age=-7200)), [])        # the clock was set back

    def test_without_an_answer_of_frr_nothing_is_said(self):
        with self.assertRaises(OSError):
            ask("frr", {"/etc/frr/frr.conf": FRR})
        with self.assertRaises(OSError):
            ask("frr", {"/etc/frr/frr.conf": FRR}, vtysh=RUNNING.replace("128", "1"))


class SavedTests(unittest.TestCase):
    NVUE = {"/etc/nvue.d/startup.yaml": "- set: {}\n"}

    def test_what_was_applied_and_not_saved(self):
        self.assertEqual(ask("saved", self.NVUE, nv=""), NOTHING)
        lines = "nv set interface swp5 bridge domain br_default access 605\nnv unset interface swp6 link mtu\n"
        self.assertEqual(ask("saved", self.NVUE, nv=lines), {"rows": [[line] for line in lines.splitlines()], "more": 0})

    def test_a_switch_that_is_configured_by_its_files(self):
        """Cumulus Linux 5.0 to 5.2 name "nv unset service" there on every switch."""
        with self.assertRaises(ValueError):
            ask("saved", nv="nv unset service\n")

    def test_no_secret_and_no_snippet_leaves_the_switch(self):
        answer = ask("saved", self.NVUE, nv="nv set system aaa user admin hashed-password '$6$hush'\nnv set system snmp-server readonly-community hush access any\n"
                                 "nv set system config snippet frr.conf 'router bgp 65001\n  neighbor swp1 password hush\n'\nnv set vrf RED router bgp neighbor 10.0.0.1 password hush\nnv set interface swp1\n")
        self.assertEqual(answer, {"rows": [["nv set interface swp1"]], "more": 4})

    def test_an_answer_that_is_none(self):
        with self.assertRaises(ValueError):
            ask("saved", self.NVUE, nv="usage: nv [options] config diff\n")


class TheProgramTests(unittest.TestCase):
    SOURCE = (HERE / "own_state.py").read_text()

    def test_the_python_of_cumulus_linux_5_0_reads_it(self):
        ast.parse(self.SOURCE, feature_version=(3, 7))
        for later in (r"\.remove(pre|suf)fix\(", r"\bmath\.", r"functools\.cache\b", r"\bmatch\s+\w+:", r"capture_output"):
            self.assertNotRegex(self.SOURCE, later)

    def test_it_gets_to_the_switch_through_the_standard_input(self):
        script = (HERE / "check-lldp.sh").read_text()
        command = "sudo -n timeout -k 2 40 python3 -I -B - 2>/dev/null"
        self.assertEqual(script.count(command), 1)
        self.assertIn('" > "$temporary_file" 2>/dev/null < "$OWN_STATE" &&', script)
        self.assertIn('OWN_STATE="$SCRIPT_DIR/own_state.py"', script)
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "sudo").write_text('#!/bin/sh\nshift\nexec "$@"\n')
            Path(folder, "sudo").chmod(0o755)
            said = subprocess.run(["sh", "-c", f"echo before; {command}; echo after"], input=self.SOURCE, capture_output=True, text=True, env={**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"}).stdout.splitlines()
        self.assertEqual([said[0], said[2]], ["before", "after"])
        # This machine is no switch: it says so much, and no more
        self.assertEqual(list(json.loads(said[1])), ["now"])

    def test_a_part_that_fails_is_left_out(self):
        out = io.StringIO()
        with mock.patch.object(own_state.os.path, "isdir", lambda _path: True), mock.patch.object(own_state, "said", side_effect=OSError), mock.patch.object(own_state, "text", side_effect=OSError), \
                mock.patch.object(own_state.os, "walk", lambda _root: []), mock.patch.dict(os.environ), contextlib.redirect_stdout(out):
            own_state.main()
        self.assertEqual({key: value for key, value in json.loads(out.getvalue()).items() if key != "now"}, {})


HEALTHY = {"addresses": {"read": 3, **NOTHING}, "files": {"read": 84, **NOTHING}, "rules": {"read": 60, **NOTHING}, "routes": NOTHING,
           "settings": {"read": 4, **NOTHING}, "frr": {"file": "aa", **NOTHING}, "saved": NOTHING}
UNICAST = "router bgp 65001 / address-family ipv4 unicast"


def section(said, now=1_800_000_000):
    return f"===OWN_STATE_START===\n{json.dumps({'now': now, **said})}\n\n===OWN_STATE_END===\n"


class AnswerTests(unittest.TestCase):
    def test_what_the_wiring_report_keeps_of_it(self):
        said = {**HEALTHY, "files": {"read": 84, "rows": [["/etc/cumulus/switchd.conf", 1_799_999_000]], "more": 0}, "frr": {"file": "aa", "rows": [["runs", UNICAST, "maximum-paths 1"]], "more": 0}}
        # The clock of the switch is a day ahead
        self.assertEqual(not_as_configured.parse(section(said, 1_800_000_000), 1_799_913_600.5),
                         {"addresses": [[], 0], "files": [[["/etc/cumulus/switchd.conf", 1_799_912_600]], 0], "rules": [[], 0], "routes": [[], 0], "settings": [[], 0],
                          "frr": [[["runs", UNICAST, "maximum-paths 1"]], 0, "aa"], "saved": [[], 0]})
        with tempfile.TemporaryDirectory() as folder:
            for device, content in (("leaf1", section(HEALTHY)), ("leaf2", "===OWN_STATE_START===\n\n===OWN_STATE_END===\n"), ("host1", section({}))):
                Path(folder, f"{device}_lldp_result.ini").write_text(content)
            self.assertEqual({device: len(state) for device, state in lldp_validate.get_own_checks(folder)["own_state"].items()}, {"leaf1": 7, "host1": 0})
            self.assertEqual(lldp_validate.get_own_checks(folder)["factory_passwords"], {})
            Path(folder, "leaf3_lldp_result.ini").write_text(section({"login": {"read": 1, "rows": [["nvue"]], "more": 0}}))
            self.assertEqual(lldp_validate.get_own_checks(folder)["factory_passwords"], {"leaf3": "nvue"})

    def test_a_switch_that_sends_too_much(self):
        state = not_as_configured.parse(section({"rules": {"rows": [["x" * 5000, True]] * 5000, "more": 0}}), 1_800_000_000)
        self.assertEqual((len(state["rules"][0]), len(state["rules"][0][0][0])), (200, 300))

    def test_an_answer_that_cannot_be_read(self):
        for content in ("", section({"rules": []}), section({"rules": {"rows": [["one"]], "more": 0}}), section({"files": {"rows": [["/etc/x", "then"]], "more": 0}}), section({"frr": NOTHING}),
                        "===OWN_STATE_START===\nsudo: a password is required\n===OWN_STATE_END===\n", "===OWN_STATE_START===\n{\n===OWN_STATE_END===\n"):
            with self.subTest(content=content):
                self.assertIsNone(not_as_configured.parse(content, 1_800_000_000))


class LinesOfFrrTests(unittest.TestCase):
    """FRR does not print a default, and nobody can tell one from a line that was taken away."""
    ONE, OTHER = ["runs", UNICAST, "maximum-paths 1"], ["file", UNICAST, "maximum-paths 128"]
    USUAL = ["file", "router bgp 65001", "address-family ipv4 unicast"]

    def look(self, *rows, file="aa"):
        found, self.before = not_as_configured.typed_lines(list(rows), file, getattr(self, "before", None))
        return found

    def test_what_differs_from_the_first_look_on_is_the_way_it_is_written(self):
        self.assertEqual([self.look(self.USUAL), self.look(self.USUAL)], [[], []])
        gone = ["file", UNICAST, "neighbor SPINES route-map OUT out"]
        self.assertEqual([self.look(self.USUAL, self.ONE, self.OTHER, gone)] * 2, [[self.ONE, self.OTHER, gone]] * 2)
        self.assertEqual(self.look(self.USUAL), [])

    def test_a_look_while_frr_starts(self):
        printed = ["runs", "interface swp8", "ip ospf passive"]
        self.assertEqual([self.look(printed), self.look(printed), self.look(), self.look(printed), self.look(printed)], [[]] * 5)
        # Away for two looks it is no way of writing any more
        self.assertEqual([self.look(), self.look(), self.look(printed)], [[], [], [printed]])

    def test_what_frr_always_prints_counts_at_the_first_look(self):
        sure = [["file", "router bgp 65001 vrf RED / address-family l2vpn evpn", "advertise ipv4 unicast"], ["runs", "router bgp 65001", "neighbor swp1 shutdown"], self.ONE,
                ["runs", UNICAST, "no neighbor swp1 activate"], ["runs", "", "ip route 10.9.0.0/16 blackhole"]]
        unsure = [self.OTHER, ["file", "router bgp 65001", "neighbor swp1 shutdown"], ["runs", "interface swp1", "ipv6 nd ra-interval 10"]]
        self.assertEqual(self.look(*sure, *unsure), sure)
        self.assertEqual(self.look(*sure, *unsure), sure)

    def test_a_new_file_begins_it_anew_and_a_line_that_was_there_once_counts_when_it_goes(self):
        self.look(self.USUAL, self.OTHER)       # the apply was not through yet
        self.assertEqual([self.look(self.USUAL), self.look(self.USUAL)], [[], []])
        self.assertEqual(self.look(self.USUAL, self.OTHER), [self.OTHER])
        self.assertEqual(self.look(self.USUAL, self.OTHER, file="bb"), [])


class FindingTests(unittest.TestCase):
    def found(self, left_alone=(), hosts=None, **state):
        self.made, found = not_as_configured.findings("leaf-01", state, left_alone, hosts)
        return [(row["check"], row["severity"], row["port_a"], row["value_a"], row["value_b"], row["text"]) for row in found]

    def test_what_stands_in_a_row(self):
        for state, *rows in (
                ({"addresses": [[["vlan102", "10.15.50.1/24", "up"], ["vlan7", "10.7.0.1/24", "none"]], 0]},
                 ("address-missing", "critical", "vlan102", "none", "10.15.50.1/24", "vlan102 10.15.50.1/24"),
                 ("address-missing", "critical", "vlan7", "no such interface", "10.7.0.1/24", "vlan7 10.7.0.1/24, and no vlan7")),
                ({"rules": [[["iptables -A INPUT -i swp21 -j DROP", True], ["iptables -t mangle -A PREROUTING -s 10.9.9.9/32 -j ACCEPT", False]], 0]},
                 ("rule-by-hand", "critical", "swp21", "iptables -A INPUT -i swp21 -j DROP", None, "iptables -A INPUT -i swp21 -j DROP"),
                 ("rule-by-hand", "warning", "PREROUTING", "iptables -t mangle -A PREROUTING -s 10.9.9.9/32 -j ACCEPT", None, "iptables -t mangle -A PREROUTING -s 10.9.9.9/32 -j ACCEPT")),
                ({"routes": [[["RED", "10.9.0.0/16", "blackhole", ""], ["default", "10.8.0.0/16", "unicast", "via 10.0.0.1 dev swp5"]], 0]},
                 ("route-by-hand", "critical", "10.9.0.0/16 in VRF RED", "blackhole", None, "10.9.0.0/16 in VRF RED, blackhole"),
                 ("route-by-hand", "warning", "10.8.0.0/16", "via 10.0.0.1 dev swp5", None, "10.8.0.0/16, via 10.0.0.1 dev swp5")),
                ({"settings": [[["net.ipv4.ip_forward", "0", "1"], ["net.ipv4.fib_multipath_hash_policy", "0", "1"]], 0]},
                 ("kernel-setting", "critical", "net.ipv4.ip_forward", "0", "1", "net.ipv4.ip_forward is 0, its file says 1: the switch routes no IPv4"),
                 ("kernel-setting", "warning", "net.ipv4.fib_multipath_hash_policy", "0", "1", "net.ipv4.fib_multipath_hash_policy is 0, its file says 1")),
                ({"frr": [[["runs", UNICAST, "maximum-paths 1"], ["file", UNICAST, "maximum-paths 128"], ["file", "router bgp 65001 vrf RED", "route-target import 1:1"], ["runs", "", "ip route 10.9.0.0/16 blackhole"],
                           ["runs", "router bgp 65001", "neighbor swp1 shutdown"], ["file", "", "router bgp 65001 vrf BLUE"]], 0]},
                 ("frr-differs", "warning", UNICAST, "maximum-paths 1", "maximum-paths 128", UNICAST + ": runs maximum-paths 1, its file has maximum-paths 128"),
                 ("frr-differs", "warning", "router bgp 65001 vrf RED", "none", "route-target import 1:1", "router bgp 65001 vrf RED: does not run route-target import 1:1"),
                 ("frr-differs", "critical", "ip route 10.9.0.0/16", "ip route 10.9.0.0/16 blackhole", "none", "ip route 10.9.0.0/16: runs ip route 10.9.0.0/16 blackhole, its file has not"),
                 ("frr-differs", "warning", "router bgp 65001", "neighbor swp1 shutdown", "none", "router bgp 65001: runs neighbor swp1 shutdown, its file has not"),
                 ("frr-differs", "warning", "router bgp 65001 vrf BLUE", "none", "router bgp 65001 vrf BLUE", "router bgp 65001 vrf BLUE: does not run router bgp 65001 vrf BLUE")),
                ({"shut": [[["vlan3601_l3"], ["swp5"]], 0]},
                 ("interface-shut", "critical", "vlan3601_l3", "shut", "up", "vlan3601_l3"), ("interface-shut", "critical", "swp5", "shut", "up", "swp5")),
                ({"gateways": [[["vlan102", "00:00:5e:00:01:99", "00:00:5e:00:01:01"]], 0]},
                 ("gateway-mac", "critical", "vlan102", "00:00:5e:00:01:99", "00:00:5e:00:01:01", "vlan102 has 00:00:5e:00:01:99, its file says 00:00:5e:00:01:01")),
                ({"mlag": [[["3000", "1000"]], 0]}, ("mlag-priority", "warning", "MLAG", "3000", "1000", "3000, its file says 1000")),
                ({"suppression": [[["vxlan48"]], 0]}, ("arp-suppression", "warning", "vxlan48", "off", "on", "vxlan48")),
                ({"name": [[["leaf-03", "leaf-01"]], 0]}, ("other-name", "warning", "hostname", "leaf-03", "leaf-01", "leaf-03, its file says leaf-01")),
                ({"files": [[["/etc/cumulus/switchd.conf", 7]], 0]}, ("file-by-hand", "warning", "/etc/cumulus/switchd.conf", "changed", None, "/etc/cumulus/switchd.conf")),
                ({"saved": [[["nv set interface swp5 link mtu 9000"]], 0]}, ("not-saved", "warning", "startup.yaml", "not as applied", None, "nv set interface swp5 link mtu 9000")),
                ({"saved": [[["nv set a"], ["nv set b"], ["nv set c"], ["nv set d"]], 8]}, ("not-saved", "warning", "startup.yaml", "not as applied", None, "nv set a, nv set b, nv set c (+9 more)")),
                ({"saved": [[], 2]}, ("not-saved", "warning", "startup.yaml", "not as applied", None, "2 lines with a secret or of a snippet")),
                ({"hosts": [("leaf-02", "RED", [("10.0.5.2", "bond1"), ("10.0.5.3", "swp7")])]}, ("host-elsewhere", "warning", "bond1", "2 hosts at its own ports", None, "10.0.5.2, 10.0.5.3 to leaf-02 in VRF RED"))):
            with self.subTest(state=state):
                self.assertEqual(self.found(**state), rows)

    def test_many_of_a_kind(self):
        _made, found = not_as_configured.findings("leaf-01", {"routes": [[["RED", f"10.9.{number}.0/24", "blackhole", ""] for number in range(20)], 480]})
        self.assertEqual(len(found), 20)
        self.assertRegex(found[-1]["detail"], r"drops everything to this network \(\+480 more on this switch\)$")

    def test_a_file_that_nvue_was_told_to_leave_alone(self):
        state = {"files": [[["/etc/ptp4l.conf", 7], ["/etc/frr/frr.conf", 7]], 0], "frr": [[["runs", "", "ip route 10.9.0.0/16 Null0"]], 0]}
        self.assertEqual(len(self.found(**state)), 3)
        self.assertEqual([row[0] for row in self.found({"/etc/frr/frr.conf"}, **state)], ["file-by-hand"])
        self.assertEqual(self.found({"all"}, **state), [])
        self.assertEqual(self.made, {"file-by-hand", "frr-differs"})

    def test_no_secret_of_a_command_stands_in_it(self):
        self.assertNotIn("hush", str(self.found(saved=[[["nv set system ztp url http://me:hush@192.0.2.1/x"]], 0])))

    def test_frr_that_starts(self):
        self.found(frr=[[["file", "", "router bgp 65001"]], 700])
        self.assertEqual(self.made, set())


class HostTests(unittest.TestCase):
    NOW = 1_800_000_000

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tables = temporary.name

    def elsewhere(self, age=60, status="current", mac=(), more=(), **route):
        route = {"prefix": "10.15.60.2", "nexthop": "10.254.0.7", "interface": "vlan4001_l3", "protocol": "bgp", **route}
        when = datetime.fromtimestamp(self.NOW - age, timezone.utc).isoformat()
        Path(self.tables, "leaf-08.json").write_text(json.dumps({
            "arp": [{"ip": "10.15.60.2", "mac": "48:B0:2D:00:00:02", "interface": "vlan200", "vrf": "RED"}, {"ip": "10.15.60.9", "mac": "48:b0:2d:00:00:09", "interface": "vlan200", "vrf": "RED"},
                    {"ip": "fe80::2", "mac": "48:b0:2d:00:00:02", "interface": "vlan200", "vrf": "RED"}, {"ip": "192.0.2.1", "mac": "48:b0:2d:00:00:0a", "interface": "eth0", "vrf": "mgmt"}],
            "mac": [{"mac": "48:b0:2d:00:00:02", "vlan": "200", "interface": "bond_stor02", "type": "dynamic", **dict(mac)}, {"mac": "48:b0:2d:00:00:09", "vlan": "200", "interface": "bond_stor03"}],
            "routes": {"RED": [route, *more, {"prefix": "10.15.60.0/24", "nexthop": "", "interface": "vlan200", "protocol": "kernel"}]}, "loopbacks": ["10.254.0.8"],
            "_collection": {"status": status, "last_success": when}}))
        Path(self.tables, "leaf-07.json").write_text(json.dumps({"loopbacks": ["10.254.0.7"]}))
        return not_as_configured.own_hosts(self.tables, ["leaf-09", "leaf-08", "leaf-07"], self.NOW).get("leaf-08")

    def test_a_host_at_its_own_port_that_goes_to_another_leaf(self):
        found = [("leaf-07", "RED", [("10.15.60.2", "bond_stor02")])]
        self.assertEqual(self.elsewhere(), found)
        self.assertEqual(self.elsewhere(prefix="10.15.60.2/32"), found)
        self.assertEqual(self.elsewhere(prefix="10.15.60.9", more=[{**route, "prefix": "10.15.60.2"} for route in [{"nexthop": "10.254.0.7", "interface": "vlan4001_l3", "protocol": "bgp"}]]),
                         [("leaf-07", "RED", [("10.15.60.2", "bond_stor02"), ("10.15.60.9", "bond_stor03")])])
        both = [{"ip": "10.254.0.7", "interface": "vlan4001_l3"}, {"ip": "10.254.0.6", "interface": "vlan4001_l3"}]
        self.assertEqual(self.elsewhere(nexthop="ECMP", interface="", ecmp_nexthops=both), [("10.254.0.6, leaf-07", "RED", found[0][2])])

    def test_what_is_no_fault(self):
        for route in ({"protocol": "static"}, {"prefix": "10.15.60.3"}, {"prefix": "fe80::2"}, {"nexthop": "10.15.60.2", "interface": "vlan200"}, {"mac": [("remote", True)]}, {"mac": [("interface", "vxlan48")]}, {"mac": [("vlan", "201")]}):
            with self.subTest(route=route):
                self.assertEqual(self.elsewhere(**route), [])

    def test_tables_of_another_time(self):
        for state in ({"age": 3600}, {"status": "stale"}):
            self.assertIsNone(self.elsewhere(**state))


class Fabric(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root, self.now, self.number = Path(temporary.name), int(time.time()) - 86400, 0
        self.results = self.root / "monitor-results"
        (self.root / "configs").mkdir()

    def scan(self, minutes=10, read=("Leaf1", "Leaf2"), without=(), **said):
        """One LLDP collection and what runs after it; ``said``: what differs on Leaf1, by part."""
        self.now += 60 * minutes
        self.number += 1
        sidecar = self.root / "lldp_neighbors.json"
        state = {device: not_as_configured.parse(section({part: answer for part, answer in HEALTHY.items() if part not in without}), self.now) for device in read}
        for part, rows in said.items():
            state["Leaf1"][part][0] = rows
        sidecar.write_text(json.dumps({"version": 1, "created": "2027-01-01 18-20-00", "scan_id": f"{self.number:032x}", "neighbors": {},
                                       "ports": {leaf: {"swp1": {"oper": "UP", "mtu": 9216}} for leaf in read}, "own_state": state}))
        os.utime(sidecar, (self.now, self.now))
        (self.root / "lldp_results.ini").write_text(f"Created on 2027-01-01 18-20-00\n# NFA LLDP scan: {self.number:032x}\n")
        analyzer = fabric_check.FabricCheckAnalyzer(str(self.results), sidecar_path=str(sidecar), configs_dir=str(self.root / "configs"), now=self.now)
        analyzer.managed_devices = ["Leaf1", "Leaf2"]
        with contextlib.redirect_stdout(io.StringIO()):
            analyzer.analyze()
            analyzer.export_html(str(self.results / "fabric-check-analysis.html"))
            problem_events.run(self.results, self.root, {"Leaf1", "Leaf2"})
        self.page = (self.results / "fabric-check-analysis.html").read_text()
        self.summary = json.loads((self.results / "summary/fabric-check-summary.json").read_text())
        rows = json.loads((self.results / "export/fabric-check.json").read_text())["rows"]
        self.assertEqual(self.summary["not_as_configured"], len(rows))
        return [(row["check"], row["device_a"], row["port_a"]) for row in rows]

    def events(self):
        path = self.results / "events/fabric-check.json"
        return [(event["ts"], event["severity"], event["device"], event["object"], event["kind"], event["detail"])
                for event in (json.loads(path.read_text())["events"] if path.exists() else ())]


GONE, HOLE = [["vlan102", "10.15.50.1/24", "up"]], [["RED", "10.9.0.0/16", "blackhole", ""]]
MISSING = ("address-missing", "Leaf1", "vlan102")


class TwoScansTests(Fabric):
    def test_told_when_a_second_scan_sees_it(self):
        self.assertEqual([self.scan(), self.scan(addresses=GONE)], [[], []])
        first = self.now
        self.assertEqual([self.scan(addresses=GONE), self.scan(addresses=GONE)], [[MISSING]] * 2)
        self.assertEqual(self.summary["open_since"], [["address-missing", [["leaf1", "vlan102 10.15.50.1/24"]], first]])
        self.assertRegex(self.page, r"<span class='badge badge-red'>critical</span></td><td>Address missing on the interface</td><td>Leaf1</td><td class='mono'>vlan102</td>"
                                    r"<td class='mono'>none</td>(<td><span class='dim'>&mdash;</span></td>){2}<td class='mono'>10\.15\.50\.1/24</td>")
        self.assertIn(f"this address of its configuration, since {fabric_check.local_time(first)}<", self.page)
        self.assertRegex(self.page, r"card-critical' onclick=\"cardFilter\('own', this\)\"><div class='metric'>1</div><div class='metric-label'>NOT AS CONFIGURED</div><div class='metric-sub'>of 2 switches<")
        self.assertEqual(self.scan(), [])
        self.assertEqual((self.summary["open_checks"], self.summary["own_seen"], self.summary["own_faults"], self.summary["checks_retired"]), ([], [], [], False))
        self.assertRegex(self.page, r"card-excellent'[^>]*><div class='metric'>0</div><div class='metric-label'>NOT AS CONFIGURED<")

    def test_one_scan_or_two_looks_at_one_moment_are_nothing(self):
        self.assertEqual([self.scan(), self.scan(routes=HOLE), self.scan(), self.scan(routes=HOLE), self.scan(routes=HOLE, minutes=1)], [[]] * 5)
        self.assertEqual(self.scan(routes=HOLE), [("route-by-hand", "Leaf1", "10.9.0.0/16 in VRF RED")])

    def test_since_when(self):
        """Nobody knows it of what is there at the first look, but of a file that was changed."""
        file = [["/etc/cumulus/switchd.conf", self.now - 90000]]
        for _ in range(2):
            self.scan(addresses=GONE, files=file)
        self.assertEqual([since for _check, _ends, since in self.summary["open_since"]], [0, file[0][1]])
        self.assertIn("this address of its configuration</td>", self.page)

    def test_a_part_that_was_not_read_keeps_what_it_said(self):
        self.scan()
        for _ in range(2):
            self.scan(addresses=GONE, routes=HOLE)
        for away in ({"read": ("Leaf2",)}, {"without": ("addresses", "routes")}):
            self.assertEqual(self.scan(**away), [])
            self.assertEqual((len(self.summary["open_checks"]), self.summary["unverified_checks"], self.summary["collection_status"]), (2, 2, "partial"))
            self.assertEqual([row[2:4] for row in self.summary["own_faults"]], [["vlan102 10.15.50.1/24", "critical"], ["10.9.0.0/16 in VRF RED", "critical"]])
        self.assertEqual(self.scan(without=("routes",)), [])
        self.assertEqual([check for check, _ends in self.summary["open_checks"]], ["route-by-hand"])
        self.assertEqual(self.scan(), [])
        self.assertEqual(self.summary["open_checks"], [])

    def test_lines_of_frr_over_several_scans(self):
        usual, one = ["file", "router bgp 65001", "address-family ipv4 unicast"], ["runs", UNICAST, "maximum-paths 1"]
        self.assertEqual([self.scan(frr=[usual]) for _ in range(3)], [[]] * 3)
        self.assertEqual([self.scan(frr=[usual, one]) for _ in range(2)], [[], [("frr-differs", "Leaf1", UNICAST)]])
        self.assertEqual(json.loads((self.results / "frr-lines-not-printed.json").read_text()), {"Leaf1": ["aa", [usual], []], "Leaf2": ["aa", [], []]})

    def test_what_the_configuration_leaves_alone(self):
        (self.root / "configs/Leaf1.txt").write_text("nv set system config apply ignore /etc/ptp4l.conf\n")
        files = [["/etc/ptp4l.conf", self.now], ["/etc/cumulus/switchd.conf", self.now]]
        self.scan(files=files)
        self.assertEqual(self.scan(files=files), [("file-by-hand", "Leaf1", "/etc/cumulus/switchd.conf")])
        (self.root / "configs/Leaf1.txt").write_text("nv set system config apply overwrite controlled\n")
        self.assertEqual(self.scan(files=files), [])

    def test_an_installation_that_asked_no_switch_yet(self):
        self.scan(without=tuple(HEALTHY))
        self.assertEqual(self.summary["switches_compared"], 0)
        self.assertRegex(self.page, r"card-info'[^>]*><div class='metric'>N/A</div><div class='metric-label'>NOT AS CONFIGURED<")


class TimelineTests(Fabric):
    def test_when_it_began_and_when_it_ended(self):
        self.scan()
        self.scan(addresses=GONE)
        first = self.now
        self.assertEqual(self.events(), [])
        for _ in range(3):
            self.scan(addresses=GONE)
            self.assertEqual(self.events(), [(first, "critical", "Leaf1", "vlan102 10.15.50.1/24", "not-as-configured", "Address missing on the interface: vlan102 10.15.50.1/24")])
        self.scan(read=("Leaf2",))
        self.scan(without=("addresses",))
        self.assertEqual(len(self.events()), 1)
        self.scan()
        self.assertEqual(sorted(self.events())[1:], [(self.summary["generated_at"], "info", "Leaf1", "vlan102 10.15.50.1/24", "as-configured", "vlan102 10.15.50.1/24: the switch is as configured again")])

    def test_what_was_there_before_the_first_look_has_an_end_only(self):
        for _ in range(3):
            self.scan(addresses=GONE)
        self.assertEqual(self.events(), [])
        self.scan()
        self.assertEqual([event[4] for event in self.events()], ["as-configured"])

    def test_the_pages_have_a_name_for_each(self):
        html = HERE.parent / "html"
        for kind in ("'not-as-configured': '", "'as-configured': '"):
            self.assertIn(kind, (html / "timeline.html").read_text())
        scope, details = (html / "lifecycle-scope.js").read_text(), (html / "topology/v2-details.js").read_text()
        for check in not_as_configured.CHECKS:
            self.assertIn(f"'{check}'", scope)
            self.assertIn(f"'{check}': '", details)


class MessageTests(faults.Site):
    WARNING, CRITICAL = ["not-saved", "leaf-02", "startup.yaml", "warning", "nv set interface swp5 link mtu 9000"], ["address-missing", "Leaf-01", "vlan102 10.15.50.1/24", "critical", "vlan102 10.15.50.1/24"]

    def check(self, *rows, **more):
        return {"open_checks": sorted([check, [[device.casefold(), name]]] for check, device, name, _severity, _text in rows), "own_faults": list(rows), "not_as_configured": len(rows), **more}

    def test_the_summary_has_each_in_its_place(self):
        self.scan(0)
        [(_minute, severity, lines)] = self.scan(10, {"fabric-check": self.check(self.CRITICAL, self.WARNING)})
        self.assertEqual(severity, "CRITICAL")
        self.assertEqual([line for line in lines if "Fabric Check" in line],
                         ["[CRITICAL] Fabric Check: 1 address missing on its interface (Leaf-01 vlan102 10.15.50.1/24)",
                          "[WARNING] Fabric Check: 1 switch that has not saved what is applied (leaf-02 nv set interface swp5 link mtu 9000)"])
        self.assertEqual(self.scan(20, {"fabric-check": self.check(self.CRITICAL, self.WARNING)}), [])

    def test_the_message_of_the_immediate_mode(self):
        sent, nothing = [], {"open_checks": [], "not_as_configured": 0}
        speed = {"open_checks": [["speed-mismatch", [["leaf-01", "swp1"], ["spine-01", "swp3"]]]], "speed_mismatches": 1}
        both = self.check(self.WARNING, speed_mismatches=1)
        both["open_checks"] = sorted([*both["open_checks"], *speed["open_checks"]])
        for checks, severity, title, text in (
                (self.check(self.WARNING), "WARNING", "Switch Not as Configured", r"^1 switch that has not saved what is applied \(leaf-02 nv set interface swp5 link mtu 9000\)\. See the Fabric-Check"),
                (self.check(self.CRITICAL, self.WARNING), "CRITICAL", "Switch Not as Configured", r"^1 address missing on its interface \(Leaf-01 vlan102 10\.15\.50\.1/24\); 1 switch that has not saved"),
                (nothing, "RECOVERED", "Switch as Configured Again", r"^leaf-01, leaf-02 do what their own configuration says again, and no link that is up has a finding of Fabric Check\. See"),
                (both, "WARNING", "Switch Not as Configured", r"^1 switch that has not saved what is applied \("),
                (both, "CRITICAL", "Fabric Link Mismatches", r"^1 speed mismatch \(leaf-01/swp1 ↔ spine-01/swp3\)\. See"),
                # The link is right again, and the configuration is not saved for weeks: nobody heard of the link
                (self.check(self.WARNING), "RECOVERED", "Fabric Links Consistent", r"^No link that is up has a finding of Fabric Check\. "),
                ({**self.check(self.WARNING), "open_checks": self.check(self.WARNING)["open_checks"] + [["not-the-same", [["leaf-01", "vrf RED"]]]], "config_faults": 1},
                 "CRITICAL", "Switch Not as Configured", r"1 setting that is not the same everywhere \(.*; 1 switch that has not saved"),
                (nothing, "RECOVERED", "Switches as Configured Again", r"^No switch does otherwise than its configuration or the other switches, and no link")):
            (self.root / "notifications.yaml").write_text("notifications: {enabled: true, slack: {enabled: true, webhook: 'https://example.invalid/x'}}\nfrequency: {min_interval_minutes: 0, send_recovery: true}\n")
            now = time.time()
            (self.root / "monitor-results/summary/fabric-check-summary.json").write_text(json.dumps(
                {"collection_status": "current", "generated_at": now, "wiring_sample_at": now, "devices_expected": 2, "devices_covered": 2, **checks, "wiring_current": True}))
            checker = check_alerts.NFAAlerts(self.root)
            checker.send_notification = lambda title, message, severity, device, alert_type="": (sent.append((severity, title, message)) or True)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(checker.check_fabric_check_alerts())
                self.assertTrue(checker.check_fabric_check_alerts())       # told once
            self.assertIn((severity, title), [message[:2] for message in sent[-2:]])
            self.assertRegex(next(message for message in reversed(sent) if message[:2] == (severity, title))[2], text)
        self.assertEqual(len(sent), 8)


if __name__ == "__main__":
    unittest.main()
