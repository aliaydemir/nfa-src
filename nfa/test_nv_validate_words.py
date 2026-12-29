#!/usr/bin/env python3
"""nv-validate beside what NVUE itself allows (the schema of Cumulus 5.19).

Settings that every switch accepts were called errors, "auto" for the MLAG id
among them, which is NVUE's own default. And since Cumulus 5.15 the addresses of
an interface stand under "ipv4" and "ipv6", DNS and NTP under "system": what was
only looked for under the old names was not checked any more, and one loopback
address on two switches passed as "All Configurations Valid".
"""

import importlib.util
import unittest
from pathlib import Path

import yaml

SCRIPT = Path(__file__).resolve().parent / "nv-validate.py"
SPEC = importlib.util.spec_from_file_location("nv_validate_words", SCRIPT)
VALIDATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VALIDATE)


def issues(text, *severities):
    found = VALIDATE.NVUEValidator().validate([{"set": yaml.safe_load(text)}], "leaf-01").issues
    return [(issue.path.split(".set.", 1)[1], issue.message) for issue in found
            if issue.severity.value in (severities or ("ERROR", "WARNING"))]


ALLOWED = """
evpn: {multihoming: {segment: {mac-address: 44:38:39:be:ef:aa}, state: enabled}}
interface:
  lo: {type: loopback, ipv4: {address: {10.10.10.1/32: {}}}}
  bond1:
    type: bond
    bond: {mode: lacp, member: {swp1: {}}, mlag: {id: auto, state: enabled}}
    bridge: {domain: {br_default: {untagged: 10, stp: {bpdu-guard: enabled, path-cost: 2000}}}}
    evpn: {multihoming: {segment: {local-id: 1, mac-address: auto, state: enabled}}}
  bond2:
    type: bond
    bond: {mode: lacp, member: {swp2: {}}}
    bridge: {domain: {br_default: {untagged: none, vlan: {'10': {}}, stp: {vlan: {'10': {priority: 128, path-cost: 100}}}}}}
  swp3:
    type: swp
    bridge: {domain: {br_default: {access: auto, learning: enabled}}}
  tunnel1: {type: tunnel}
mlag: {mac-address: auto, peer-ip: linklocal, backup: {192.0.2.12: {vrf: mgmt}}, state: enabled}
maintenance: {unit: {all-protocols: {mode: enabled}}}
nve: {vxlan: {source: {address: auto}, mlag: {shared-address: none}, encapsulation: {dscp: {action: set}}, state: enabled}}
qos: {roce: {mode: lossless-single-ipool, state: enabled}}
acl:
  mark:
    type: ipv4
    rule: {'10': {action: {set: {dscp: 26}}}, '20': {action: {police: {mode: packet}}}, '30': {action: {span: swp4}}}
  from-anywhere:
    type: ipv4
    rule: {'10': {match: {ip: {source-ip: ANY, dest-ip: ANY, protocol: tcp, tcp: {dest-port: {ssh: {}, ANY: {}}}}}, action: {permit: {}}}}
router:
  policy: {prefix-list: {all: {type: ipv4, rule: {'10': {action: permit, match: {any: {}}}}}}}
system:
  global: {anycast-id: 10}
  snmp-server:
    listening-address: {localhost: {}, all: {}, all-v6: {}, '2001:db8::1': {}, '192.0.2.1:161': {}}
    trap-destination: {localhost: {}, '2001:db8::9': {}}
vrf:
  RED:
    evpn: {vlan: auto, vni: {'4001': {}}}
    router:
      bgp:
        rd: none
        router-id: auto
        address-family: {ipv4-unreachability: {state: enabled}}
        peer-group: {fabric: {remote-as: auto, update-source: 192.0.2.1}}
        neighbor: {swp51: {peer-group: fabric, remote-as: auto, type: unnumbered}}
      ospf: {router-id: auto}
      static:
        198.51.100.0/24: {via: {reject: {type: reject}}}
        default: {via: {192.0.2.1: {type: ipv4-address}}}
        default6: {via: {'2001:db8::1': {type: ipv6-address}}}
"""


class AllowedByNvueTests(unittest.TestCase):
    def test_what_nvue_allows_is_no_issue(self):
        self.assertEqual(issues(ALLOWED), [])

    def test_a_wrong_value_in_the_same_places_still_is_one(self):
        for text, message in (
                ("interface: {bond1: {bond: {member: {swp1: {}}, mlag: {id: 0}}}}", "MLAG ID must be a positive integer: 0"),
                ("interface: {swp1: {bridge: {domain: {br_default: {access: 4095}}}}}", "Invalid VLAN ID: 4095 (must be between 1-4094)"),
                ("interface: {swp1: {bridge: {domain: {br_default: {untagged: all}}}}}", "Invalid untagged VLAN ID: all"),
                ("interface: {swp1: {bridge: {domain: {br_default: {stp: {bpdu-guard: maybe}}}}}}", "Invalid value: 'maybe' (must be on/off)"),
                ("mlag: {mac-address: 44:38:39:ff}", "Invalid MLAG system MAC: '44:38:39:ff'"),
                ("nve: {vxlan: {source: {address: none}}}", "Invalid VTEP source IP: 'none'"),
                ("qos: {roce: {mode: lossles}}", "Invalid RoCE mode: 'lossles'"),
                ("acl: {a: {rule: {'10': {match: {ip: {dest-ip: ANYONE}}, action: {permit: {}}}}}}", "Invalid dest-ip: 'ANYONE'"),
                ("system: {snmp-server: {listening-address: {everywhere: {}}}}", "Invalid IP address: everywhere"),
                ("system: {snmp-server: {trap-destination: {192.0.2.300: {}}}}", "Invalid trap destination IP: '192.0.2.300'"),
                ("vrf: {RED: {router: {bgp: {router-id: none}}}}", "Invalid router-id: 'none'")):
            with self.subTest(text=text):
                self.assertIn(message, [found for _path, found in issues(text, "ERROR")])


class FilledInByNvueTests(unittest.TestCase):
    """What NVUE takes from a default, from a name or from another section is not missing.

    More than half of the MLAG configurations in NVIDIA's own guide were called invalid:
    their MAC address stands once, under system.global.
    """

    def test_what_nvue_fills_in_is_not_missing(self):
        for text in (
                "interface: {eth0: {ip: {address: {dhcp: {}, dhcp6: {}}}}}",
                "interface: {vlan10: {ip: {vrr: {address: {10.1.10.1/24: {}}, enable: on}}}}",
                "interface: {vlan10: {ip: {vrr: {address: {10.1.10.1/24: {}}, mac-address: auto, enable: on}}}}",
                "interface: {swp1: {link: {mtu: 9216}}, swp1.100: {ip: {address: {192.0.2.1/31: {}}}}}",
                "interface: {bond1: {bond: {member: {swp1: {}}}}}",
                "interface: {bond1: {bond: {member: {swp1: {}}}, evpn: {multihoming: {segment: {enable: on, identifier: 00:44:38:39:be:ef:aa:00:00:01}}}}}",
                "{evpn: {multihoming: {enable: on, segment: {mac-address: 44:38:39:be:ef:aa}}},"
                " interface: {bond1: {bond: {member: {swp1: {}}}, evpn: {multihoming: {segment: {enable: on, local-id: 1}}}}}}",
                "{mlag: {enable: on, backup: {192.0.2.12: {vrf: mgmt}}}, system: {global: {anycast-mac: 44:38:39:be:ef:aa}}}",
                "{mlag: {enable: on, backup: {192.0.2.12: {vrf: mgmt}}, mac-address: auto}, system: {global: {anycast-id: 10}}}",
                "{nve: {vxlan: {enable: on, mlag: {shared-address: 10.0.1.12}}}, interface: {lo: {ip: {address: {10.10.10.1/32: {}}}}}}",
                "{nve: {vxlan: {enable: on, source: {address: auto}}}, interface: {lo: {ipv6: {address: {'2001:db8::1/128': {}}}}}}",
                "{router: {bgp: {enable: on}}, vrf: {default: {router: {bgp: {autonomous-system: 65101, router-id: 10.10.10.1}}},"
                " RED: {router: {bgp: {autonomous-system: 65102, router-id: 10.10.10.1}}}, BLUE: {table: auto}}}",
                "{router: {ospf: {enable: on, router-id: 10.10.10.1}}, vrf: {default: {router: {ospf: {enable: on, area: {'0': {}}}}}}}",
                # NVUE takes the address of the loopback as router id
                "{router: {bgp: {enable: on, autonomous-system: 65101}}, interface: {lo: {ip: {address: {10.10.10.1/32: {}}}}}}",
                "{vrf: {default: {router: {ospf: {enable: on}}}}, interface: {lo: {ipv4: {address: {10.10.10.1/32: {}}}}}}",
                "{router: {bgp: {enable: on, router-id: 10.10.10.1}}, vrf: {default: {router: {bgp: {autonomous-system: 65101}}},"
                " RED: {router: {bgp: {state: disabled}}}, BLUE: {router: {bgp: {enable: off}}}}}",
                "vrf: {default: {router: {static: {198.51.100.0/24: {distance: {'10': {via: {192.0.2.1: {}}}}}}}}}",
                "service: {dhcp-relay: {default: {interface: {vlan10: {}, swp51: {}}, server: {192.0.2.67: {}}}}}",
                "service: {dns: {mgmt: {search: {lab.example: {}}}}, ntp: {mgmt: {pool: {pool.example: {}}}}}"):
            for text in (text, text.replace("enable: on", "state: enabled")):  # its name since Cumulus 5.15
                with self.subTest(text=text):
                    self.assertEqual(issues(text), [])

    def test_what_nvue_asks_for_is_missing(self):
        for text, message in (
                ("interface: {server01: {bond: {member: {swp1: {}}}}}", "Interface 'server01' 'type' is not defined"),
                ("interface: {vlan_storage: {type: svi}}", "SVI interface 'vlan_storage' 'vlan' field is missing"),
                ("interface: {vlan10: {ip: {vrr: {enable: on}}}}", "VRR is enabled but 'address' (VIP) is missing"),
                ("interface: {bond1: {bond: {member: {swp1: {}}}, evpn: {multihoming: {segment: {enable: on, local-id: 1, mac-address: auto}}}}}",
                 "EVPN-MH segment requires mac-address"),
                ("{mlag: {enable: on, backup: {192.0.2.12: {}}}, system: {global: {anycast-mac: none}}}", "MLAG is enabled but 'mac-address' is missing"),
                ("mlag: {enable: on, mac-address: 44:38:39:be:ef:aa, peer-ip: linklocal}", "MLAG is enabled but 'backup' is missing"),
                ("nve: {vxlan: {enable: on, source: {address: auto}}}", "VXLAN is enabled but 'source.address' is missing"),
                ("{router: {bgp: {enable: on, router-id: 10.10.10.1}}, vrf: {default: {router: {bgp: {autonomous-system: 65101}}}, RED: {router: {bgp: {router-id: auto}}}}}",
                 "BGP is enabled but 'autonomous-system' is missing"),
                ("vrf: {default: {router: {ospf: {enable: on}}}}", "OSPF is enabled but 'router-id' is missing for VRF 'default'"),
                # no router id in an IPv6 address, none in 127.0.0.1
                ("{router: {bgp: {enable: on, autonomous-system: 65101}}, interface: {lo: {ipv6: {address: {'2001:db8::1/128': {}}}}}}",
                 "BGP is enabled but 'router-id' is missing"),
                ("{nve: {vxlan: {enable: on}}, interface: {lo: {ip: {address: {127.0.0.1/8: {}, '::1/128': {}}}}}}",
                 "VXLAN is enabled but 'source.address' is missing"),
                ("vrf: {default: {router: {static: {198.51.100.0/24: {distance: {'10': {via: {192.0.2.300: {}}}}}}}}}",
                 "Nexthop should be verified: '192.0.2.300'"),
                ("vrf: {default: {router: {static: {198.51.100.0/24: {tag: 10}}}}}", "Static route '198.51.100.0/24' 'via' (nexthop) is missing"),
                ("service: {dhcp-relay: {default: {server-group: {one: {server: {192.0.2.67: {}}}}}}}",
                 "DHCP relay VRF 'default' 'downstream-interface' is missing"),
                ("vrf: {default: {router: {bgp: {neighbor: {swp51: {remote-as: auto, type: unnumbered}}}}}}",
                 "BGP neighbor 'swp51' cannot come up: remote-as 'auto' needs a peer-group"),
                ("service: {ntp: {mgmt: {listen: eth0}}}", "NTP VRF 'mgmt' 'server' is missing")):
            for text in (text, text.replace("enable: on", "state: enabled")):
                with self.subTest(text=text):
                    self.assertEqual([found for _path, found in issues(text)], [message])

    def test_a_feature_that_is_off_needs_nothing(self):
        for off in ("enable: off", "state: disabled"):
            with self.subTest(off=off):
                self.assertEqual(issues("{mlag: {%s}, nve: {vxlan: {%s}}, router: {bgp: {%s}},"
                                        " vrf: {RED: {evpn: {%s}, router: {ospf: {%s}}}}}" % ((off,) * 5)), [])

    def test_a_setting_left_to_nvue_is_no_address_that_switches_share(self):
        topology = VALIDATE.TopologyAnalyzer()
        for number in (1, 2, 3):
            topology.add_device(f"leaf-0{number}", [{"set": {
                "mlag": {"mac-address": "auto"}, "nve": {"vxlan": {"source": {"address": "auto"}}}, "system": {"global": {"system-mac": "auto"}},
                "vrf": {"default": {"router": {"bgp": {"autonomous-system": 65100 + number}}}, "RED": {"router": {"bgp": {"autonomous-system": "auto"}}}}}}])
        self.assertEqual([(issue.category, issue.message) for issue in topology.analyze().issues], [])


class NamesSince515Tests(unittest.TestCase):
    def test_addresses_dns_and_ntp_are_checked_under_both_names(self):
        for text, expected in (
                ("interface: {eth0: {ip: {address: {192.0.2.300/24: {}}}}}", ("interface.eth0.ip.address", "Invalid IP address: '192.0.2.300/24'")),
                ("interface: {eth0: {ipv4: {address: {192.0.2.300/24: {}}}}}", ("interface.eth0.ipv4.address", "Invalid IP address: '192.0.2.300/24'")),
                ("interface: {eth0: {ipv6: {address: {'2001:db8::g/64': {}}}}}", ("interface.eth0.ipv6.address", "Invalid IP address: '2001:db8::g/64'")),
                ("interface: {vlan10: {type: svi, vlan: 10, ipv4: {vrr: {address: {10.1.10.256/24: {}}}}}}",
                 ("interface.vlan10.ipv4.vrr.address.10.1.10.256/24", "Invalid VRR VIP address: '10.1.10.256/24'")),
                ("service: {dns: {mgmt: {server: {192.0.2.999: {}}}}}", ("service.dns.mgmt.server.192.0.2.999", "Invalid DNS server IP: '192.0.2.999'")),
                ("system: {dns: {server: {192.0.2.999: {vrf: mgmt}}}}", ("system.dns.server.192.0.2.999", "Invalid DNS server IP: '192.0.2.999'")),
                ("service: {ntp: {mgmt: {server: {192.0.2.999: {}}}}}", ("service.ntp.mgmt.server.192.0.2.999", "NTP server value should be verified: '192.0.2.999'")),
                ("system: {ntp: {server: {192.0.2.999: {}}}}", ("system.ntp.server.192.0.2.999", "NTP server value should be verified: '192.0.2.999'"))):
            with self.subTest(text=text):
                self.assertEqual(issues(text), [expected])
        self.assertEqual(issues("system: {dns: {domain: lab.example, server: {192.0.2.53: {}}}, ntp: {state: enabled, server: {ntp.example: {}}}}"), [])

    def test_one_loopback_address_on_two_switches_is_found_under_both_names(self):
        for one, two in (("ip", "ip"), ("ipv4", "ipv4"), ("ip", "ipv4"), ("ipv6", "ipv6")):
            with self.subTest(one=one, two=two):
                address = "2001:db8::21/128" if one == "ipv6" else "10.10.10.21/32"
                topology = VALIDATE.TopologyAnalyzer()
                for device, family in (("leaf-01", one), ("leaf-02", two)):
                    topology.add_device(device, [{"set": {"interface": {"lo": {family: {"address": {address: {}}}}}}}])
                self.assertEqual([(issue.category, issue.devices) for issue in topology.analyze().issues],
                                 [("Loopback IP Conflict", ["leaf-01", "leaf-02"])])


if __name__ == "__main__":
    unittest.main()
