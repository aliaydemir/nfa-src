#!/usr/bin/env python3
"""Edit VLAN (update-vlan): what a save writes for the keys the form cannot show.

The form has an L2VNI field and IPv4 SVI fields only. A VLAN without an l2vni
must not be given one, and a VLAN with IPv6 SVI keys must keep every L3 key
and the profile's vrr whatever the form posts. An L2VNI or an SVI subnet that
a save changes is checked against the other VLANs as create-vlan does.
"""

import copy
import sys
import tempfile
import unittest
from pathlib import Path

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_fabric_api_integrity import (  # noqa: E402
    SCRIPT_TEXT, _bash_single_quoted_var, run_action)


def _body(marker, opener="python3 << PYTHON\n"):
    """Heredoc body of a function, shared defs expanded as bash would."""
    start = SCRIPT_TEXT.index(opener, SCRIPT_TEXT.index(marker)) + len(opener)
    body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
    for var in ("NFA_MODE_FLOOR_DEF", "NFA_VALIDATORS_DEF", "NFA_REF_SCAN_DEF", "NFA_VLAN_CHECK_DEF"):
        body = body.replace("$" + var, _bash_single_quoted_var(var))
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


UPDATE_VLAN_BODY = _body("update_vlan() {")

VLAN_PROFILES = """\
vlan_profiles:
  V4_NO_VNI:
    vrr:
      state: true
    vlans:
      2100:
        description: wan
        vrr_vip: 192.0.2.1/29
        even_ip: 192.0.2.2/29
        odd_ip: 192.0.2.3/29
        vrr_vmac: '44:38:39:ff:21:00'
        vrf: wan
  V4_VNI:
    vrr:
      state: true
    vlans:
      610:
        description: bmc
        l2vni: 100610
        vrr_vip: 198.51.100.1/24
        even_ip: 198.51.100.2/24
        odd_ip: 198.51.100.3/24
        vrr_vmac: '44:38:39:ff:06:10'
        vrf: mgt
        mcast_group: 239.1.1.10
  V6_VRR:
    vrr:
      state: true
    vlans:
      111:
        description: v6
        l2vni: 111
        vrr_vmac: '44:38:39:ff:01:11'
        ipv6: true
        vrr_vip6: 'fd00:111::1/64'
        even_ip6: 'fd00:111::2/64'
        odd_ip6: 'fd00:111::3/64'
        vrf: violet
        ipv6_nd:
          state: true
  V6_DEFAULT_VRF:
    vrr:
      state: true
    vlans:
      112:
        description: v6 default
        l2vni: 112
        vrr_vmac: '44:38:39:ff:01:12'
        ipv6: true
        vrr_vip6: 'fd00:112::1/64'
        even_ip6: 'fd00:112::2/64'
        odd_ip6: 'fd00:112::3/64'
  L2_ONLY:
    vlans:
      620:
        description: l2
        l2vni: 100620
  TWO_VLANS:
    vlans:
      701:
        description: a
      702:
        description: b
  PAIR_ONLY:
    vlans:
      3200:
        description: pair
        l2vni: 103200
        even_ip: 192.0.2.4/29
        odd_ip: 192.0.2.5/29
        ipv6: false
  TEMPLATED_VNI:
    vlans:
      630:
        description: templated
        l2vni: '{{ l2vni_base + 630 }}'
"""

V6_WARNING = ("VLAN 111 has IPv6 SVI settings (even_ip6, odd_ip6, vrr_vip6, ipv6_nd) that this form "
              "cannot edit; its SVI, VRF and VRR settings were left unchanged. "
              "Edit them in inventory/group_vars/all/vlan_profiles.yaml.")


class UpdateVlanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        group_all.mkdir(parents=True)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir()
        self.file = group_all / "vlan_profiles.yaml"
        self.file.write_text(VLAN_PROFILES)
        (self.host_vars / "leaf1.yaml").write_text("vlan_templates:\n  - V6_VRR\n")
        self.before = self.profiles()

    def profiles(self):
        return YAML(typ="safe").load(self.file.read_text())["vlan_profiles"]

    def post(self, name, vlan_id, **fields):
        data = {"original_name": name, "profile_name": name, "vlan_id": vlan_id}
        data.update(fields)
        return run_action(UPDATE_VLAN_BODY, data, self.ansible_dir)

    def unchanged_form(self, name):
        """What the pages post for a VLAN that was opened and saved untouched."""
        vlan_id, entry = next(iter(self.before[name]["vlans"].items()))
        fields = {"description": entry["description"], "l2vni": entry.get("l2vni"),
                  "svi_enabled": True, "vrr_enabled": True, "vrf": entry["vrf"]}
        for key in ("vrr_vip", "even_ip", "odd_ip", "vrr_vmac"):
            fields[key] = entry[key]
        return vlan_id, fields


class L2vniTest(UpdateVlanTest):
    def test_empty_l2vni_is_not_invented(self):
        vlan_id, fields = self.unchanged_form("V4_NO_VNI")
        self.assertIsNone(fields["l2vni"])
        result = self.post("V4_NO_VNI", vlan_id, **fields)
        self.assertTrue(result.get("success"), result)
        self.assertNotIn("warning", result)
        self.assertEqual(self.profiles()["V4_NO_VNI"], self.before["V4_NO_VNI"])
        self.assertNotIn("l2vni", self.profiles()["V4_NO_VNI"]["vlans"][2100])

    def test_request_without_the_l2vni_key_keeps_the_existing_value(self):
        vlan_id, fields = self.unchanged_form("V4_VNI")
        del fields["l2vni"]
        result = self.post("V4_VNI", vlan_id, **fields)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["V4_VNI"]["vlans"][610]["l2vni"], 100610)

    def test_empty_l2vni_keeps_existing_value(self):
        for empty in (None, "", 0):
            with self.subTest(l2vni=empty):
                vlan_id, fields = self.unchanged_form("V4_VNI")
                fields.update(l2vni=empty, description="changed")
                result = self.post("V4_VNI", vlan_id, **fields)
                self.assertTrue(result.get("success"), result)
                self.assertNotIn("warning", result)
                entry = self.profiles()["V4_VNI"]["vlans"][610]
                self.assertEqual((entry["l2vni"], entry["description"]), (100610, "changed"))

    def test_l2vni_the_number_field_cannot_show_survives_a_save(self):
        # The pages fill a number field: a templated l2vni opens as an empty
        # field and is posted as null with every save of that VLAN
        result = self.post("TEMPLATED_VNI", 630, description="changed", l2vni=None,
                           svi_enabled=False, vrr_enabled=False)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["TEMPLATED_VNI"]["vlans"][630],
                         {"description": "changed", "l2vni": "{{ l2vni_base + 630 }}"})

    def test_supplied_l2vni_is_written(self):
        vlan_id, fields = self.unchanged_form("V4_NO_VNI")
        fields["l2vni"] = 102100
        self.assertTrue(self.post("V4_NO_VNI", vlan_id, **fields).get("success"))
        self.assertEqual(self.profiles()["V4_NO_VNI"]["vlans"][2100]["l2vni"], 102100)
        vlan_id, fields = self.unchanged_form("V4_VNI")
        fields["l2vni"] = 200610
        self.assertTrue(self.post("V4_VNI", vlan_id, **fields).get("success"))
        self.assertEqual(self.profiles()["V4_VNI"]["vlans"][610]["l2vni"], 200610)

    def test_invalid_l2vni_still_rejected(self):
        before = self.file.read_bytes()
        vlan_id, fields = self.unchanged_form("V4_VNI")
        fields["l2vni"] = 16777216
        self.assertEqual(self.post("V4_VNI", vlan_id, **fields),
                         {"success": False, "error": "Invalid L2VNI (must be 1-16777215)"})
        self.assertEqual(self.file.read_bytes(), before)


class Ipv6SviLockTest(UpdateVlanTest):
    def test_ipv6_vlan_l3_survives_the_vlan_page_post(self):
        # VLAN Report shows this VLAN as SVI on, VRR off, no gateway
        result = self.post("V6_VRR", 111, description="v6", l2vni=111, svi_enabled=True,
                           vrr_enabled=False, vrf="violet", gateway_ip="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["warning"], V6_WARNING)
        self.assertEqual(self.profiles()["V6_VRR"], self.before["V6_VRR"])

    def test_ipv6_vlan_svi_off_post_is_not_applied(self):
        # With no vrf and no IPv4 address, a form that knows IPv4 keys only posts SVI off
        result = self.post("V6_DEFAULT_VRF", 112, description="v6 default", l2vni=112,
                           svi_enabled=False, vrr_enabled=False)
        self.assertTrue(result.get("success"), result)
        self.assertIn("IPv6 SVI settings (even_ip6, odd_ip6, vrr_vip6) that", result["warning"])
        self.assertEqual(self.profiles()["V6_DEFAULT_VRF"], self.before["V6_DEFAULT_VRF"])

    def test_ipv6_vlan_ignores_posted_ipv4_svi_values(self):
        result = self.post("V6_VRR", 111, description="v6", l2vni=111, svi_enabled=True, vrr_enabled=True,
                           vrf="other", vrr_vip="203.0.113.1/24", even_ip="203.0.113.2/24",
                           odd_ip="203.0.113.3/24")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["V6_VRR"], self.before["V6_VRR"])

    def test_ipv6_vlan_description_l2vni_and_rename_still_apply(self):
        result = self.post("V6_VRR", 111, profile_name="V6_RENAMED", description="changed", l2vni=100111,
                           svi_enabled=True, vrr_enabled=False, vrf="violet", gateway_ip="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["profile_name"], "V6_RENAMED")
        self.assertTrue(result["renamed"])
        self.assertEqual(result["updated_hosts"], ["leaf1"])
        self.assertEqual(result["warning"], V6_WARNING)
        profiles = self.profiles()
        self.assertNotIn("V6_VRR", profiles)
        expected = copy.deepcopy(self.before["V6_VRR"])
        expected["vlans"][111].update(description="changed", l2vni=100111)
        self.assertEqual(profiles["V6_RENAMED"], expected)
        leaf1 = YAML(typ="safe").load((self.host_vars / "leaf1.yaml").read_text())
        self.assertEqual(leaf1["vlan_templates"], ["V6_RENAMED"])


class Ipv4EditsTest(UpdateVlanTest):
    """The IPv4 and L2-only paths the lock must not change."""

    def test_vrr_off_writes_the_gateway_ip(self):
        result = self.post("V4_VNI", 610, description="bmc", l2vni=100610, svi_enabled=True,
                           vrr_enabled=False, vrf="mgt", gateway_ip="198.51.100.1/24")
        self.assertTrue(result.get("success"), result)
        self.assertNotIn("warning", result)
        profile = self.profiles()["V4_VNI"]
        self.assertEqual(profile["vrr"], {"state": False})
        self.assertEqual(profile["vlans"][610], {
            "description": "bmc", "l2vni": 100610, "vrf": "mgt",
            "ip": "198.51.100.1/24", "mcast_group": "239.1.1.10"})

    def test_svi_off_strips_the_l3_keys(self):
        result = self.post("V4_VNI", 610, description="bmc", l2vni=100610, svi_enabled=False, vrr_enabled=False)
        self.assertTrue(result.get("success"), result)
        profile = self.profiles()["V4_VNI"]
        self.assertEqual(profile["vrr"], {"state": False})
        self.assertEqual(profile["vlans"][610],
                         {"description": "bmc", "l2vni": 100610, "mcast_group": "239.1.1.10"})

    def test_vrr_post_without_a_vmac_removes_the_vmac(self):
        # VLAN Report expresses a cleared VMAC field by leaving the key out
        vlan_id, fields = self.unchanged_form("V4_VNI")
        del fields["vrr_vmac"]
        self.assertTrue(self.post("V4_VNI", vlan_id, **fields).get("success"))
        entry = self.profiles()["V4_VNI"]["vlans"][610]
        self.assertNotIn("vrr_vmac", entry)
        self.assertEqual(entry["vrr_vip"], "198.51.100.1/24")

    def test_l2_vlan_can_be_given_an_svi(self):
        result = self.post("L2_ONLY", 620, description="l2", l2vni=100620, svi_enabled=True, vrr_enabled=True,
                           vrf="mgt", vrr_vip="203.0.113.1/24", even_ip="203.0.113.2/24", odd_ip="203.0.113.3/24")
        self.assertTrue(result.get("success"), result)
        profile = self.profiles()["L2_ONLY"]
        self.assertEqual(profile["vrr"], {"state": True})
        self.assertEqual(profile["vlans"][620], {
            "description": "l2", "l2vni": 100620, "vrf": "mgt", "ipv6": False,
            "vrr_vip": "203.0.113.1/24", "even_ip": "203.0.113.2/24", "odd_ip": "203.0.113.3/24"})

    def test_svi_that_is_only_an_even_odd_pair_keeps_its_addresses(self):
        # What VLAN Report posts for this VLAN opened and saved untouched
        result = self.post("PAIR_ONLY", 3200, description="pair", l2vni=103200, svi_enabled=True, vrr_enabled=True,
                           vrf="default", vrr_vip="", even_ip="192.0.2.4/29", odd_ip="192.0.2.5/29")
        self.assertTrue(result.get("success"), result)
        profile = self.profiles()["PAIR_ONLY"]
        # Nothing is added either: an SVI without a vrf key is in the default
        # VRF for the role, so the untouched form does not write the key
        self.assertEqual(profile["vlans"][3200], {
            "description": "pair", "l2vni": 103200, "even_ip": "192.0.2.4/29", "odd_ip": "192.0.2.5/29",
            "ipv6": False})

    def test_multi_vlan_profile_is_rename_only(self):
        before = self.file.read_bytes()
        self.assertEqual(self.post("TWO_VLANS", None, description="x", l2vni=None), {
            "success": False,
            "error": "Range/multi-VLAN profiles are not single-VLAN editable; only rename is supported"})
        self.assertEqual(self.file.read_bytes(), before)
        result = self.post("TWO_VLANS", None, profile_name="TWO_RENAMED", l2vni=None)
        self.assertTrue(result.get("success"), result)
        # The forms post the first VLAN of the profile along with the new
        # name, and none of that is saved: the result says so
        self.assertIs(result.get("rename_only"), True)
        self.assertEqual(
            result.get("warning"),
            "Only the profile name was changed. TWO_RENAMED holds 2 VLANs; their description, "
            "L2VNI and SVI settings cannot be edited in this form and were left unchanged. "
            "Edit them in inventory/group_vars/all/vlan_profiles.yaml.")
        self.assertEqual(self.profiles()["TWO_RENAMED"], self.before["TWO_VLANS"])


class ChangedValueConflictTest(UpdateVlanTest):
    """A changed L2VNI or SVI subnet is refused like create-vlan refuses it."""

    def assert_refused(self, expected_error, name, vlan_id, **fields):
        before = self.file.read_bytes()
        self.assertEqual(self.post(name, vlan_id, **fields), {"success": False, "error": expected_error})
        self.assertEqual(self.file.read_bytes(), before)

    def test_l2vni_of_another_vlan_is_refused(self):
        vlan_id, fields = self.unchanged_form("V4_VNI")
        fields["l2vni"] = 100620
        self.assert_refused("L2VNI 100620 is already used by VLAN 620 (profile L2_ONLY). Pick another L2VNI.",
                            "V4_VNI", vlan_id, **fields)

    def test_l2vni_of_a_host_local_vlan_is_refused(self):
        (self.host_vars / "leaf2.yaml").write_text(
            "vlan_unique:\n  stretched:\n    vlans:\n      604:\n        l2vni: 100604\n")
        vlan_id, fields = self.unchanged_form("V4_VNI")
        fields["l2vni"] = 100604
        self.assert_refused("L2VNI 100604 is already used by VLAN 604 (leaf2 vlan_unique.stretched). "
                            "Pick another L2VNI.", "V4_VNI", vlan_id, **fields)

    def test_svi_subnet_of_another_vlan_in_the_same_vrf_is_refused(self):
        svi = {"description": "l2", "l2vni": 100620, "svi_enabled": True, "vrr_enabled": True,
               "vrr_vip": "198.51.100.129/25", "even_ip": "198.51.100.130/25", "odd_ip": "198.51.100.131/25"}
        self.assert_refused("SVI address 198.51.100.129/25 overlaps 198.51.100.1/24 of VLAN 610 (profile V4_VNI) "
                            "in VRF mgt. Two VLANs cannot share a subnet in one VRF.", "L2_ONLY", 620, vrf="mgt", **svi)
        self.assert_refused("SVI address 198.51.100.200/24 overlaps 198.51.100.1/24 of VLAN 610 (profile V4_VNI) "
                            "in VRF mgt. Two VLANs cannot share a subnet in one VRF.", "L2_ONLY", 620,
                            description="l2", l2vni=100620, svi_enabled=True, vrr_enabled=False, vrf="mgt",
                            gateway_ip="198.51.100.200/24")
        # the same subnet in another VRF is a different network
        result = self.post("L2_ONLY", 620, vrf="other", **svi)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["L2_ONLY"]["vlans"][620]["vrr_vip"], "198.51.100.129/25")

    def test_vlan_moved_into_a_vrf_that_has_its_subnet_is_refused(self):
        # 192.0.2.0/29 is used by PAIR_ONLY in the default VRF
        vlan_id, fields = self.unchanged_form("V4_NO_VNI")
        fields["vrf"] = "default"
        self.assert_refused("SVI address 192.0.2.1/29 overlaps 192.0.2.4/29 of VLAN 3200 (profile PAIR_ONLY) "
                            "in VRF default. Two VLANs cannot share a subnet in one VRF.",
                            "V4_NO_VNI", vlan_id, **fields)

    def test_values_the_save_does_not_change_are_not_checked(self):
        # An inventory that already has two VLANs on one L2VNI and one subnet
        self.file.write_text(VLAN_PROFILES + """\
  V4_TWIN:
    vlans:
      611:
        description: twin
        l2vni: 100610
        vrf: mgt
        ip: 198.51.100.9/24
""")
        vlan_id, fields = self.unchanged_form("V4_VNI")
        fields["description"] = "changed"
        result = self.post("V4_VNI", vlan_id, **fields)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["V4_VNI"]["vlans"][610]["description"], "changed")
        # the unchanged twin can be saved as well, a changed address of it is checked
        twin = {"description": "twin", "l2vni": 100610, "svi_enabled": True, "vrr_enabled": False, "vrf": "mgt"}
        self.assertTrue(self.post("V4_TWIN", 611, gateway_ip="198.51.100.9/24", **twin).get("success"))
        self.assert_refused("SVI address 198.51.100.10/24 overlaps 198.51.100.1/24 of VLAN 610 (profile V4_VNI) "
                            "in VRF mgt. Two VLANs cannot share a subnet in one VRF.",
                            "V4_TWIN", 611, gateway_ip="198.51.100.10/24", **twin)

    def test_l2vni_that_is_an_l3vni_is_refused(self):
        (self.host_vars / "leaf2.yaml").write_text("vrfs: {mgt: {l3vni: 104001}}\n")
        vlan_id, fields = self.unchanged_form("V4_VNI")
        self.assert_refused("VNI 104001 is the L3VNI of VRF mgt; pick another L2VNI. Nothing was saved.", "V4_VNI", vlan_id, **dict(fields, l2vni=104001))

    def test_a_mistyped_address_of_the_pair_is_refused(self):
        """Even IP in another subnet, or the VIP once more: saved, generated and deployed to the even switch."""
        vlan_id, fields = self.unchanged_form("V4_VNI")
        for key, value, problem in (("even_ip", "198.51.101.2/24", "The even IP 198.51.101.2/24 is not in the subnet of the VRR VIP 198.51.100.1/24"),
                                    ("odd_ip", "198.51.100.1/24", "The VRR VIP and the odd IP are the same address, 198.51.100.1"),
                                    ("odd_ip", "198.51.100.2/24", "The even IP and the odd IP are the same address, 198.51.100.2"),
                                    ("vrr_vip", "198.51.100.1", "The VRR VIP 198.51.100.1 has no prefix length, such as /24")):
            with self.subTest(value):
                self.assert_refused(problem + ". Nothing was saved.", "V4_VNI", vlan_id, **dict(fields, **{key: value}))
        # The pair moves as a whole
        moved = self.post("V4_VNI", vlan_id, **dict(fields, vrr_vip="203.0.113.1/28", even_ip="203.0.113.2/28", odd_ip="203.0.113.3/28"))
        self.assertTrue(moved.get("success"), moved)

    def test_a_change_that_another_device_with_the_vlan_cannot_take_is_refused(self):
        """Opened on one leaf, "updated successfully": the others got a gateway in a VRF that they do not define."""
        pair = "vlan_templates: [V4_VNI, L2_ONLY]\nmlag: {priority: %d}\nvrfs: {mgt: {}%s}\n"
        for name, priority, more in (("leaf2", 1000, ", green: {}"), ("leaf3", 2000, ""), ("leaf4", 1000, "")):
            (self.host_vars / f"{name}.yaml").write_text(pair % (priority, more))
        (self.host_vars / "leaf5.yaml").write_text("vlan_templates: [L2_ONLY]\nvrfs: {}\n")
        vlan_id, fields = self.unchanged_form("V4_VNI")
        self.assert_refused("Nothing was saved. VLAN 610 (profile V4_VNI) uses VRF green, which is not defined on leaf3; assign the VRF to the device first; "
                            "VLAN 610 (profile V4_VNI) uses VRF green, which is not defined on leaf4; assign the VRF to the device first",
                            "V4_VNI", vlan_id, **dict(fields, vrf="green"))
        refused = self.post("V4_VNI", vlan_id, **dict(fields, odd_ip=""))
        self.assertIn("has no even/odd IP pair, but leaf2 is an MLAG/EVPN-MH member", refused["error"])
        # The answer names every device that the change reaches
        self.assertEqual(self.post("V4_VNI", vlan_id, **dict(fields, description="new")).get("devices"), ["leaf2", "leaf3", "leaf4"])
        # One that could not take the VLAN before is no reason to refuse
        (self.host_vars / "leaf6.yaml").write_text("vlan_templates: [V4_VNI]\n")
        self.assertTrue(self.post("V4_VNI", vlan_id, **dict(fields, vrr_vip="198.51.100.9/24"))["success"])

    def test_devices_that_may_have_the_vlan_from_a_group_are_named(self):
        """Which devices a group has is not known here: the save is done, and the answer says what would not fit."""
        (self.host_vars.parent / "group_vars/leafs.yaml").write_text("vlan_templates: [L2_ONLY, V4_VNI]\n")
        for name, more in (("leaf7", ""), ("leaf8", ", green: {}"), ("leaf9", "}\nvlan_templates: [L2_ONLY]\nmlag: {")):
            (self.host_vars / f"{name}.yaml").write_text("vrr_ip: odd\nvrfs: {mgt: {}%s}\n" % more)
        vlan_id, fields = self.unchanged_form("V4_VNI")
        moved = self.post("V4_VNI", vlan_id, **dict(fields, vrf="green"))
        self.assertEqual((moved["success"], moved["devices"], moved.get("warning")), (True, [],
            "group_vars/leafs.yaml gives this VLAN to its group. If the device is in it: "
            "VLAN 610 (profile V4_VNI) uses VRF green, which is not defined on leaf7; assign the VRF to the device first."))
        self.assertNotIn("warning", self.post("V4_VNI", vlan_id, **dict(fields, vrf="green", description="new")))

    def test_ipv6_vlan_is_not_checked_for_the_ipv4_values_it_ignores(self):
        result = self.post("V6_VRR", 111, description="v6", l2vni=111, svi_enabled=True, vrr_enabled=True,
                           vrf="mgt", vrr_vip="198.51.100.129/25", even_ip="198.51.100.130/25",
                           odd_ip="198.51.100.131/25")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["V6_VRR"], self.before["V6_VRR"])


if __name__ == "__main__":
    unittest.main()
