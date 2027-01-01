#!/usr/bin/env python3
"""What NVUE refuses when a configuration is applied, Validate finds before the Deploy.

A VNI that stands at two VLANs of a switch, and a member of a bond that is in a bridge or a VRF as
well: each line is right, "All Configurations Valid", and the Deploy failed on the switch.
"""

import importlib.util
import sys
import unittest
from pathlib import Path

import yaml

SCRIPT = Path(__file__).resolve().parent / "nv-validate.py"
spec = importlib.util.spec_from_file_location("nv_validate", SCRIPT)
nv_validate = importlib.util.module_from_spec(spec)
sys.modules["nv_validate"] = nv_validate
spec.loader.exec_module(nv_validate)


class RefusedTogether(unittest.TestCase):
    def errors(self, text):
        result = nv_validate.NVUEValidator().validate(yaml.safe_load("- set:\n" + text), "leaf-01.yaml")
        return [f"{issue.path}: {issue.message}" for issue in result.issues if issue.severity.value == "ERROR"]

    def vnis(self, vlans, vrfs="", offset=""):
        return self.errors("    bridge:\n      domain:\n        br_default:\n" + offset + "          vlan:\n"
                           + "".join(f"            {vlan!r}: {{vni: {{{vni!r}: {{}}}}}}\n" for vlan, vni in vlans) + vrfs)

    def test_one_vni_at_two_places_of_a_switch(self):
        self.assertEqual(self.vnis([("10", "100010"), ("20", "100020")]), [])
        self.assertEqual(self.vnis([("10", "100010"), ("20", "100010")]), [
            "bridge.domain.br_default.vlan.10: VNI 100010 is used 2 times on this switch: by bridge.domain.br_default.vlan.10, bridge.domain.br_default.vlan.20"])
        vrf = "    vrf:\n      RED: {evpn: {enable: on, vni: {'%s': {}}}}\n"
        self.assertEqual(self.vnis([("10", "100010")], vrf % 104001), [])
        self.assertIn("by bridge.domain.br_default.vlan.10, vrf.RED.evpn", self.vnis([("10", "104001")], vrf % 104001)[0])
        # With an offset "auto" is a number of its own, without one NVUE counts from the VLAN
        offset = "          vlan-vni-offset: 100000\n"
        self.assertEqual(len(self.vnis([("10", "auto"), ("20", "100010")], offset=offset)), 1)
        self.assertEqual(self.vnis([("10", "auto"), ("20", "auto")], offset=offset), [])
        self.assertEqual(self.vnis([("10", "auto"), ("20", "auto")]), [])

    def test_a_member_of_a_bond_with_a_bridge_or_a_vrf_of_its_own(self):
        bond = "    interface:\n      bond1: {type: bond, bond: {member: {swp1: {}, swp2: {}}}}\n"
        for port, own in (("{type: swp}", None), ("{type: swp, bridge: {domain: {br_default: {access: 10}}}}", "a bridge"),
                          ("{type: swp, ip: {vrf: RED}}", "a VRF RED"), ("{type: swp, ip: {vrf: default}}", None), ("{type: swp, bridge: {}}", None)):
            with self.subTest(port=port):
                found = [error for error in self.errors(bond + f"      swp2: {port}\n") if "Member of" in error]
                self.assertEqual(found, [f"interface.swp2: Member of bond1, and in {own} itself"] if own else [])
        # The port of another bond, and one that only looks alike
        self.assertEqual(self.errors(bond + "      swp3: {type: swp, ip: {vrf: RED}}\n"), [])


if __name__ == "__main__":
    unittest.main()
