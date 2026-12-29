#!/usr/bin/env python3
"""Fabric Exit: a peer that is reached through a VLAN shows its interface.

The page looked for the peer's subnet on the ports and their subinterfaces
only. A firewall behind an SVI, one of the usual ways out of a fabric, had
neither an interface nor an address in its row.
"""

from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path

from test_fabric_api_integrity import LIST_EXTERNAL_PEERS_BODY, run_action

PROFILES = """\
    bgp_profiles:
      EXIT:
        peer_groups:
          External:
            peers:
              10.20.2.10: {}
"""
VLANS = """\
    vlan_profiles:
      FW:
        vlans:
          2002: {vrf: red, vrr_vip: 10.20.2.254/24, even_ip: 10.20.2.252/24, odd_ip: 10.20.2.253/24,
                 ip6: '2001:db8:2::1/64'}
          2003: {vrf: blue, ip: 10.20.2.1/24}
      BROKEN: {vlans: {2009: {vrf: red, ip: none}, 2010: }}
"""
HOST = """\
    vrfs:
      red:
        bgp: {bgp_profile: EXIT}
    interfaces:
      swp1: {ip: 10.20.9.1/24}
"""


class VlanPeerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for directory in ("host_vars", "group_vars/all"):
            (self.root / "inventory" / directory).mkdir(parents=True)
        self.write("group_vars/all/bgp_profiles", PROFILES)
        self.write("group_vars/all/vlan_profiles", VLANS)

    def write(self, name, text):
        (self.root / f"inventory/{name}.yaml").write_text(textwrap.dedent(text))

    def row(self, more, host=HOST):
        self.write("host_vars/border-01", textwrap.dedent(host) + textwrap.dedent(more))
        answer = run_action(LIST_EXTERNAL_PEERS_BODY, {}, self.root)
        self.assertTrue(answer["success"], answer)
        self.assertNotIn("errors", answer)
        (row,) = answer["peers"]
        return row["interface"], row["local_ip"], row["local_ip_cidr"]

    def test_each_side_of_a_pair_has_its_own_address(self):
        joined = "vlan_templates: [FW, BROKEN, MISSING]\n"
        for side, last in (
            ("vrr_ip: even", 252), ("vrr_ip: odd", 253),
            ("mlag: {priority: 1000}", 252), ("mlag: {priority: 2000}", 253),
            ("evpn_mh: {df_preference: 40000}", 252), ("evpn_mh: {df_preference: 10000}", 253),
            # vrr_ip comes first, then MLAG
            ("vrr_ip: odd\nmlag: {priority: 1000}", 253), ("mlag: {priority: 1000}\nevpn_mh: {df_preference: 10000}", 252),
        ):
            with self.subTest(side):
                self.assertEqual(self.row(joined + side + "\n"),
                                 ("vlan2002", f"10.20.2.{last}", f"10.20.2.{last}/24"))
        # The VLAN is known even where the side is not
        for side in ("", "mlag: {priority: 1500}", "vrr_ip: left"):
            with self.subTest(side):
                self.assertEqual(self.row(joined + side + "\n"), ("vlan2002", "", ""))

    def test_a_single_address_and_a_vlan_of_the_device_alone(self):
        blue = HOST.replace("red:", "blue:")
        self.assertEqual(self.row("vlan_templates: [FW]\n", blue), ("vlan2003", "10.20.2.1", "10.20.2.1/24"))
        self.assertEqual(self.row("vlan_unique: {own: {vlans: {77: {vrf: red, ip: 10.20.2.7/24}}}}\n"),
                         ("vlan77", "10.20.2.7", "10.20.2.7/24"))

    def test_a_list_that_ansible_works_out(self):
        self.assertEqual(self.row("""\
            vlan_templates: >-
              {{ ['BROKEN', "FW"] + (['OTHER'] if other | default(false) else []) }}
            mlag: {priority: 2000}
            """), ("vlan2002", "10.20.2.253", "10.20.2.253/24"))

    def test_an_ipv6_peer(self):
        self.write("group_vars/all/bgp_profiles", PROFILES.replace("10.20.2.10", "'2001:db8:2::10'"))
        self.assertEqual(self.row("vlan_templates: [FW]\n"), ("vlan2002", "2001:db8:2::1", "2001:db8:2::1/64"))

    def test_a_port_in_the_subnet_and_an_unrelated_vlan_are_as_before(self):
        self.assertEqual(self.row("vlan_templates: [FW]\n", HOST.replace("ip: 10.20.9.1/24", "vrf: red, ip: 10.20.2.1/24")),
                         ("swp1", "10.20.2.1", "10.20.2.1/24"))
        for more in ("", "vlan_templates: [BROKEN]\n", "vlan_templates: FW\n", "vlan_unique: {own: }\n"):
            with self.subTest(more):
                self.assertEqual(self.row(more), ("", "", ""))

    def test_vlan_profiles_that_cannot_be_read_do_not_empty_the_page(self):
        self.write("host_vars/border-01", textwrap.dedent(HOST) + "vlan_templates: [FW]\n")
        for text in (b"vlan_profiles: {FW: [\n", b"vlan_profiles: {}  # K\xf6ln\n"):
            (self.root / "inventory/group_vars/all/vlan_profiles.yaml").write_bytes(text)
            answer = run_action(LIST_EXTERNAL_PEERS_BODY, {}, self.root)
            self.assertEqual([row["interface"] for row in answer["peers"]], [""])
            self.assertEqual(answer["warning"], "Some inventory files could not be parsed: vlan_profiles.yaml")

    def test_a_vrf_whose_name_is_a_number_stands_beside_the_others(self):
        self.write("host_vars/border-01", textwrap.dedent(HOST))
        self.write("host_vars/border-02", textwrap.dedent(HOST).replace("vrfs:\n", "vrfs:\n  100:\n    bgp: {bgp_profile: EXIT}\n"))
        answer = run_action(LIST_EXTERNAL_PEERS_BODY, {}, self.root)
        self.assertEqual([(row["device"], row["vrf"]) for row in answer["peers"]],
                         [("border-01", "red"), ("border-02", "100"), ("border-02", "red")])

    def test_one_odd_host_file_does_not_empty_the_page(self):
        for odd in ("[FW, {name: FW}, [FW]]", "{FW: 1}"):
            self.assertIn(self.row(f"vlan_templates: {odd}\n")[0], ("vlan2002", ""))
        (self.root / "inventory/host_vars/border-02.yaml").write_bytes(textwrap.dedent(HOST).encode() + b"name: K\xf6ln\n")
        self.write("host_vars/border-03", textwrap.dedent(HOST).replace("ip: 10.20.9.1/24", "subinterfaces: {7: {vrf: red, ip: 10.20.2.300/24}}"))
        answer = run_action(LIST_EXTERNAL_PEERS_BODY, {}, self.root)
        self.assertEqual([row["device"] for row in answer["peers"]], ["border-01"])
        self.assertEqual(sorted(answer["errors"]), ["border-02.yaml", "border-03.yaml"])


if __name__ == "__main__":
    unittest.main()
