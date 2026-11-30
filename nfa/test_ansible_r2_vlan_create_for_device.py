#!/usr/bin/env python3
"""Create VLAN for one device (Fabric Config): a profile that device would
refuse is not created, so nothing is left behind on no device."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_fabric_api_integrity import run_action  # noqa: E402
from test_ansible_vlan_create_validation import (  # noqa: E402
    BULK_CREATE_VLANS_BODY, CREATE_VLAN_BODY, VlanInventoryTest)


class CreateForDeviceTest(VlanInventoryTest):
    def create(self, **fields):
        data = {"vlan_id": 615, "description": "new", "svi_enabled": True, "vrf": "blue",
                "gateway_ip": "203.0.113.129/25"}
        data.update(fields)
        return run_action(CREATE_VLAN_BODY, data, self.ansible_dir)

    def assert_nothing_written(self, action):
        before = (self.vlan_file.read_bytes(), self.port_file.read_bytes())
        result = action()
        self.assertIs(result.get("success"), False, result)
        self.assertEqual((self.vlan_file.read_bytes(), self.port_file.read_bytes()), before)
        return result["error"]

    def test_vrf_the_device_does_not_define(self):
        error = self.assert_nothing_written(lambda: self.create(device="rack"))
        self.assertEqual(error, "VLAN 615 (profile VLAN_615) uses VRF blue, which is not defined on rack; "
                                "assign the VRF to the device first. Nothing was created.")

    def test_single_gateway_on_a_pair_member(self):
        error = self.assert_nothing_written(lambda: self.create(device="pair-a"))
        self.assertIn("pair-a is an MLAG/EVPN-MH member and cannot use a single gateway IP", error)
        self.assertTrue(error.endswith(". Nothing was created."))

    def test_pair_on_a_standalone_device(self):
        error = self.assert_nothing_written(lambda: self.create(
            device="solo", vrr_enabled=True, gateway_ip="", vrr_vip="203.0.113.254/25",
            even_ip="203.0.113.252/25", odd_ip="203.0.113.253/25"))
        self.assertIn("has no single gateway IP, and solo is not an MLAG/EVPN-MH member", error)

    def test_bad_device_name(self):
        error = self.assert_nothing_written(lambda: self.create(device="../x"))
        self.assertEqual(error, "Invalid device name. Nothing was created.")

    def test_device_that_fits_and_request_without_device(self):
        self.assertTrue(self.create(device="solo").get("success"))
        self.assertIn("VLAN_615", self.profiles())
        # VLAN Report sends no device: the profile is created whatever the devices are
        self.assertTrue(self.create(vlan_id=616, gateway_ip="203.0.113.1/26", vrf="nowhere").get("success"))

    def test_range_with_an_id_the_device_already_defines(self):
        # VLAN 650 exists only host-locally on rack
        (self.host_vars / "rack.yaml").write_text(
            "vrfs:\n  default: {}\nvlan_unique:\n  local:\n    vlans:\n      650:\n        l2vni: 100650\n")
        request = {"start_id": 650, "end_id": 651, "profile_name": "R", "l2vni_offset": 100000}
        before = self.vlan_file.read_bytes()
        result = run_action(BULK_CREATE_VLANS_BODY, dict(request, device="rack"), self.ansible_dir)
        self.assertEqual(result, {"success": False, "error":
                                  "VLAN 650 (profile R) is already defined on rack by vlan_unique.local; "
                                  "a VLAN id can come from one source only. Nothing was created."})
        self.assertEqual(self.vlan_file.read_bytes(), before)
        result = run_action(BULK_CREATE_VLANS_BODY, dict(request, device="solo"), self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["created_profiles"], ["R"])


if __name__ == "__main__":
    unittest.main()
