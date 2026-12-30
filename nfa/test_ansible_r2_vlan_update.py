#!/usr/bin/env python3
"""Edit VLAN (update-vlan): an SVI that is still used, and a rename of a multi-VLAN profile.

- Turning the SVI off is refused while a device that carries the profile
  still names the vlan<id> interface in a DHCP entry: the entry would keep an
  interface that no longer renders, and nothing downstream reports that.
  A save that keeps the SVI box ticked but leaves every address empty takes
  the SVI away as well and is refused the same way. A device without a
  vlan_templates list of its own counts when a group_vars file assigns the
  profile.
- A profile that holds several VLANs can only be renamed. The forms post the
  values of its first VLAN along with the new name; none of them is saved,
  and the result says so instead of a bare success.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_ansible_vlan_update import UpdateVlanTest  # noqa: E402

# V4_VNI is VLAN 610 with a VRR SVI in VRF mgt, L2_ONLY is VLAN 620 without one
RELAY = """\
dhcp_relay:
  - vrf: mgt
    server_groups:
      bmc:
        interfaces:
          - vlan610
          - vlan999
        servers:
          - 10.0.0.1
        upstream:
          - vlan4060_l3
"""
SVI_OFF = {"description": "bmc", "l2vni": 100610, "svi_enabled": False, "vrr_enabled": False}
# The SVI box stays ticked and no address is left: "Enable VRR" unticked with
# the gateway field empty, or the VRR addresses emptied
NO_ADDRESS = {
    "single IP": {"description": "bmc", "l2vni": 100610, "svi_enabled": True, "vrr_enabled": False, "vrf": "mgt",
                  "gateway_ip": ""},
    "VRR": {"description": "bmc", "l2vni": 100610, "svi_enabled": True, "vrr_enabled": True, "vrf": "mgt",
            "vrr_vip": "", "even_ip": "", "odd_ip": "", "vrr_vmac": "44:38:39:ff:06:10"},
}

RENAME_ONLY_WARNING = ("Only the profile name was changed. TWO_RENAMED holds 2 VLANs; their description, "
                       "L2VNI and SVI settings cannot be edited in this form and were left unchanged. "
                       "Edit them in inventory/group_vars/all/vlan_profiles.yaml.")


class SviOffDhcpUsersTest(UpdateVlanTest):
    def host(self, name, text):
        (self.host_vars / name).write_text(text)

    def test_refused_while_an_assigned_device_relays_on_the_svi(self):
        self.host("tor1.yaml", "vlan_templates:\n  - V4_VNI\n" + RELAY)
        self.host("tor2.yaml", "vlan_templates:\n  - V4_VNI\n")
        before = self.file.read_bytes()
        self.assertEqual(self.post("V4_VNI", 610, **SVI_OFF), {
            "success": False,
            "error": "Cannot turn off the SVI of VLAN 610 (profile V4_VNI): interface vlan610 is still used by "
                     "tor1 dhcp_relay[0] (vlan610). Take the SVI out of the DHCP entries first.",
            "references": [{"device": "tor1", "services": ["dhcp_relay[0] (vlan610)"]}]})
        self.assertEqual(self.file.read_bytes(), before)

    def test_every_device_and_entry_is_named(self):
        self.host("tor1.yaml", "vlan_templates:\n  - V4_VNI\n" + RELAY
                  + "dhcp_server:\n  - interface: vlan610\n    pool: 198.51.100.0/24\n")
        self.host("tor2.yml", "vlan_templates:\n  - V4_VNI\ndhcp_relay6:\n  - vrf: mgt\n    interfaces: [vlan610]\n")
        before = self.file.read_bytes()
        result = self.post("V4_VNI", 610, **SVI_OFF)
        self.assertEqual(
            result["error"],
            "Cannot turn off the SVI of VLAN 610 (profile V4_VNI): interface vlan610 is still used by "
            "tor1 dhcp_relay[0] (vlan610), dhcp_server[0] (vlan610); tor2 dhcp_relay6[0] (vlan610). "
            "Take the SVI out of the DHCP entries first.")
        self.assertEqual(self.file.read_bytes(), before)

    def test_refused_under_the_old_name_when_the_save_also_renames(self):
        self.host("tor1.yaml", "vlan_templates:\n  - V4_VNI\n" + RELAY)
        before = self.file.read_bytes()
        result = self.post("V4_VNI", 610, profile_name="V4_RENAMED", **SVI_OFF)
        self.assertFalse(result["success"])
        self.assertIn("(profile V4_VNI)", result["error"])
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual((self.host_vars / "tor1.yaml").read_text(), "vlan_templates:\n  - V4_VNI\n" + RELAY)

    def test_other_edits_of_the_same_vlan_are_not_refused(self):
        self.host("tor1.yaml", "vlan_templates:\n  - V4_VNI\n" + RELAY)
        vlan_id, fields = self.unchanged_form("V4_VNI")
        fields["description"] = "renamed"
        result = self.post("V4_VNI", vlan_id, **fields)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["V4_VNI"]["vlans"][610]["description"], "renamed")
        self.assertEqual(self.profiles()["V4_VNI"]["vlans"][610]["vrr_vip"], "198.51.100.1/24")

    def test_a_move_to_another_vrf_while_a_relay_of_the_old_one_uses_the_svi(self):
        """The relay stayed in VRF mgt and named an interface of VRF blue. Generate passed, the switch refuses it."""
        vrfs = "vrfs:\n  mgt: {l3vni: 104060}\n  blue: {l3vni: 104061}\n"
        self.host("tor1.yaml", "vlan_templates:\n  - V4_VNI\n" + vrfs + RELAY)
        vlan_id, fields = self.unchanged_form("V4_VNI")
        fields["vrf"] = "blue"
        before = self.file.read_bytes()
        result = self.post("V4_VNI", vlan_id, **fields)
        self.assertEqual((result["success"], result["error"]), (
            False, "Cannot move VLAN 610 (profile V4_VNI) to VRF blue: interface vlan610 is still used by tor1 dhcp_relay[0] (vlan610). "
                   "Take the SVI out of the DHCP entries first."))
        self.assertEqual(self.file.read_bytes(), before)
        # One of the VRF it goes to is what the VLAN needs there
        self.host("tor1.yaml", "vlan_templates:\n  - V4_VNI\n" + vrfs + RELAY.replace("vrf: mgt", "vrf: blue"))
        self.assertTrue(self.post("V4_VNI", vlan_id, **fields)["success"])
        self.assertEqual(self.profiles()["V4_VNI"]["vlans"][610]["vrf"], "blue")

    def test_a_relay_of_the_group_counts_for_its_devices(self):
        """It stood in group_vars/tor.yaml, and the VLAN could move away from it on every leaf."""
        (self.host_vars.parent / "inventory.ini").write_text("[tor]\ntor1\ntor2\n[spine]\nspine1\n")
        (self.host_vars.parent / "group_vars/tor.yaml").write_text(RELAY)
        vrfs = "vlan_templates:\n  - V4_VNI\nvrfs:\n  mgt: {l3vni: 104060}\n  blue: {l3vni: 104061}\n"
        self.host("tor1.yaml", vrfs)
        self.host("tor2.yaml", vrfs + "dhcp_relay: []\n")       # its own list goes before that of the group
        self.host("spine1.yaml", vrfs)
        vlan_id, fields = self.unchanged_form("V4_VNI")
        for change, said in (({"vrf": "blue"}, "Cannot move VLAN 610 (profile V4_VNI) to VRF blue"), (SVI_OFF, "Cannot turn off the SVI of VLAN 610 (profile V4_VNI)")):
            result = self.post("V4_VNI", vlan_id, **{**fields, **change})
            self.assertEqual((result["success"], result["error"]), (
                False, said + ": interface vlan610 is still used by tor1 dhcp_relay[0] (vlan610). Take the SVI out of the DHCP entries first."))

    def test_device_without_the_profile_does_not_count(self):
        self.host("tor1.yaml", "vlan_templates:\n  - L2_ONLY\n" + RELAY)
        result = self.post("V4_VNI", 610, **SVI_OFF)
        self.assertTrue(result.get("success"), result)
        self.assertNotIn("vrr_vip", self.profiles()["V4_VNI"]["vlans"][610])

    def test_vlan_that_has_no_svi_stays_editable(self):
        self.host("tor1.yaml", "vlan_templates:\n  - L2_ONLY\ndhcp_relay:\n  - vrf: mgt\n    interfaces: [vlan620]\n")
        result = self.post("L2_ONLY", 620, description="l2 edited", l2vni=100620, svi_enabled=False,
                           vrr_enabled=False)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["L2_ONLY"]["vlans"][620]["description"], "l2 edited")

    def test_svi_off_without_a_dhcp_user_strips_the_l3_keys(self):
        self.host("tor1.yaml", "vlan_templates:\n  - V4_VNI\ndhcp_relay:\n  - vrf: mgt\n    interfaces: [vlan611]\n")
        result = self.post("V4_VNI", 610, **SVI_OFF)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["V4_VNI"]["vlans"][610],
                         {"description": "bmc", "l2vni": 100610, "mcast_group": "239.1.1.10"})

    def test_ticked_svi_without_an_address_is_refused_like_svi_off(self):
        self.host("tor1.yaml", "vlan_templates:\n  - V4_VNI\n" + RELAY)
        before = self.file.read_bytes()
        for name, fields in NO_ADDRESS.items():
            with self.subTest(form=name):
                self.assertEqual(self.post("V4_VNI", 610, **fields), {
                    "success": False,
                    "error": "Cannot save VLAN 610 (profile V4_VNI) without an SVI address: interface vlan610 is "
                             "still used by tor1 dhcp_relay[0] (vlan610). Enter an address, or take the SVI out of "
                             "the DHCP entries first.",
                    "references": [{"device": "tor1", "services": ["dhcp_relay[0] (vlan610)"]}]})
                self.assertEqual(self.file.read_bytes(), before)

    def test_ticked_svi_without_an_address_and_without_a_dhcp_user_is_saved(self):
        self.host("tor1.yaml", "vlan_templates:\n  - V4_VNI\n")
        result = self.post("V4_VNI", 610, **NO_ADDRESS["single IP"])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["V4_VNI"]["vlans"][610],
                         {"description": "bmc", "l2vni": 100610, "vrf": "mgt", "mcast_group": "239.1.1.10"})

    def test_save_that_leaves_an_address_is_not_refused(self):
        self.host("tor1.yaml", "vlan_templates:\n  - V4_VNI\n  - PAIR_ONLY\n" + RELAY.replace("vlan999", "vlan3200"))
        # VRR to a single address
        result = self.post("V4_VNI", 610, description="bmc", l2vni=100610, svi_enabled=True, vrr_enabled=False,
                           vrf="mgt", gateway_ip="198.51.100.1/24")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["V4_VNI"]["vlans"][610]["ip"], "198.51.100.1/24")
        # the pair without a VIP is enough for the role to render the SVI, one address of it is not
        pair = dict(description="pair", l2vni=103200, svi_enabled=True, vrr_enabled=True, vrf="default", vrr_vip="")
        result = self.post("PAIR_ONLY", 3200, even_ip="192.0.2.4/29", odd_ip="192.0.2.6/29", **pair)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["PAIR_ONLY"]["vlans"][3200]["odd_ip"], "192.0.2.6/29")
        for left, missing in (("even_ip", "odd"), ("odd_ip", "even")):
            result = self.post("PAIR_ONLY", 3200, **dict(dict(pair, even_ip="", odd_ip=""), **{left: "192.0.2.4/29"}))
            self.assertEqual(result, {"success": False, "error": f"The {missing} IP is missing: each switch of a pair takes one of the two. Nothing was saved."})

    def test_new_svi_without_an_address_on_an_l2_vlan_is_not_refused(self):
        self.host("tor1.yaml", "vlan_templates:\n  - L2_ONLY\ndhcp_relay:\n  - vrf: mgt\n    interfaces: [vlan620]\n")
        result = self.post("L2_ONLY", 620, description="l2", l2vni=100620, svi_enabled=True, vrr_enabled=False,
                           vrf="default", gateway_ip="")
        self.assertTrue(result.get("success"), result)

    # The profile assigned through a group_vars file: NFA does not resolve
    # group membership, so a device without a vlan_templates list of its own
    # is taken as a possible member.

    def group(self, name, text):
        path = self.ansible_dir / "inventory" / "group_vars" / name
        path.write_text(text)
        return path

    def test_device_that_may_take_the_profile_from_a_group_file_counts(self):
        self.group("tor.yaml", "vlan_templates:\n  - V4_VNI\n")
        self.host("tor1.yaml", RELAY)
        before = self.file.read_bytes()
        self.assertEqual(self.post("V4_VNI", 610, **SVI_OFF), {
            "success": False,
            "error": "Cannot turn off the SVI of VLAN 610 (profile V4_VNI): interface vlan610 is still used by "
                     "tor1 (via group_vars/tor.yaml) dhcp_relay[0] (vlan610). "
                     "Take the SVI out of the DHCP entries first.",
            "references": [{"device": "tor1", "services": ["dhcp_relay[0] (vlan610)"],
                            "group_files": ["group_vars/tor.yaml"]}]})
        self.assertFalse(self.post("V4_VNI", 610, **NO_ADDRESS["VRR"])["success"])
        self.assertEqual(self.file.read_bytes(), before)

    def test_group_file_does_not_count_for_a_device_with_its_own_list_or_vlan(self):
        self.group("tor.yaml", "vlan_templates:\n  - V4_VNI\n")
        # its own list replaces the group one, also an empty one
        self.host("tor1.yaml", "vlan_templates:\n  - L2_ONLY\n" + RELAY)
        self.host("tor2.yaml", "vlan_templates: []\n" + RELAY)
        # the VLAN is defined on the device itself
        self.host("tor3.yaml", "vlan_unique:\n  local:\n    vlans:\n      610:\n        ip: 198.51.100.9/24\n" + RELAY)
        result = self.post("V4_VNI", 610, **SVI_OFF)
        self.assertTrue(result.get("success"), result)

    def test_group_file_that_does_not_list_the_profile_does_not_count(self):
        self.group("tor.yaml", "vlan_templates:\n  - L2_ONLY\n")
        self.host("tor1.yaml", RELAY)
        result = self.post("V4_VNI", 610, **SVI_OFF)
        self.assertTrue(result.get("success"), result)


class RenameOnlyTest(UpdateVlanTest):
    def test_multi_vlan_rename_with_other_edits_says_only_the_name_changed(self):
        (self.host_vars / "leaf2.yaml").write_text("vlan_templates:\n  - TWO_VLANS\n")
        result = self.post("TWO_VLANS", None, profile_name="TWO_RENAMED", description="changed", l2vni=100701,
                           svi_enabled=True, vrr_enabled=True, vrf="default", vrr_vip="192.0.2.9/29")
        self.assertEqual(result, {"success": True, "profile_name": "TWO_RENAMED", "renamed": True,
                                  "updated_hosts": ["leaf2"], "devices": ["leaf2"], "rename_only": True, "warning": RENAME_ONLY_WARNING})
        self.assertEqual(self.profiles()["TWO_RENAMED"], self.before["TWO_VLANS"])
        self.assertNotIn("TWO_VLANS", self.profiles())

    def test_multi_vlan_edit_without_a_rename_keeps_its_refusal(self):
        before = self.file.read_bytes()
        self.assertEqual(self.post("TWO_VLANS", None, description="changed", l2vni=100701), {
            "success": False,
            "error": "Range/multi-VLAN profiles are not single-VLAN editable; only rename is supported"})
        self.assertEqual(self.file.read_bytes(), before)

    def test_single_vlan_rename_is_not_called_rename_only(self):
        result = self.post("L2_ONLY", 620, profile_name="L2_RENAMED", description="l2", l2vni=100620)
        self.assertTrue(result.get("success"), result)
        self.assertNotIn("rename_only", result)
        self.assertNotIn("warning", result)
        self.assertEqual(self.profiles()["L2_RENAMED"]["vlans"], self.before["L2_ONLY"]["vlans"])


if __name__ == "__main__":
    unittest.main()
