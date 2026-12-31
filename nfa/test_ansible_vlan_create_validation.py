#!/usr/bin/env python3
"""Create VLAN / assign VLAN: what the role refuses later is refused before the write.

assign-vlans checks a profile against the device it lands on (VLAN id already
there, VRF the device does not define, address keys that do not match the
device's role). create-vlan and bulk-create-vlans refuse an L2VNI or an SVI
subnet another VLAN already uses. get-vrfs lists the VRFs devices define.
"""

import shutil
import sys
import tempfile
import textwrap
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
    for var in ("NFA_JSON_EXCEPTHOOK_DEF", "NFA_MODE_FLOOR_DEF", "NFA_ATOMIC_WRITE_DEF",
                "NFA_VALIDATORS_DEF", "NFA_REF_SCAN_DEF", "NFA_VLAN_CHECK_DEF"):
        body = body.replace("$" + var, _bash_single_quoted_var(var))
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


ASSIGN_VLANS_BODY = _body("assign_vlans() {")
CREATE_VLAN_BODY = _body("create_vlan() {")
BULK_CREATE_VLANS_BODY = _body("bulk_create_vlans() {")
GET_VRFS_BODY = _body("get_vrfs() {", opener="python3 << 'PYTHON'\n")

VLAN_PROFILES = textwrap.dedent("""\
    vxlan_int:
      ghost: 3100
    vlan_profiles:
      VLAN_PAIR:
        vrr:
          state: true
        vlans:
          200:
            description: paired
            l2vni: 100200
            vrf: blue
            vrr_vip: 192.0.2.254/24
            even_ip: 192.0.2.252/24
            odd_ip: 192.0.2.253/24
      VLAN_GW:
        vrr:
          state: false
        vlans:
          310:
            description: single gateway
            l2vni: 100310
            vrf: blue
            ip: 198.51.100.1/24
      VLAN_L2:
        vlans:
          602:
            description: l2 only
            l2vni: 100602
      VLAN_RACK_602:
        vrr:
          state: true
        vlans:
          602:
            description: rack
            vrf: mgt
            vrr_vip: 203.0.113.1/26
            even_ip: 203.0.113.2/26
            odd_ip: 203.0.113.3/26
      VLAN_LOCAL_604:
        vlans:
          604:
            description: same id as the host-local one
      VLAN_OLD:
        vlans:
          100:
            description: old
            vrf: retired
      VLAN_V6_PAIR:
        vrr:
          state: true
        vlans:
          111:
            description: v6 paired
            vrf: blue
            ipv6: true
            vrr_vip6: fd00:111::1/64
            even_ip6: fd00:111::2/64
            odd_ip6: fd00:111::3/64
      VLAN_V6_SINGLE:
        vlans:
          112:
            description: v6 single
            vrf: blue
            ipv6: true
            ip6: fd00:112::1/64
      VLAN_V6_OFF:
        vlans:
          113:
            description: v6 keys that are switched off
            vrf: blue
            ipv6: false
            ip: 198.51.100.129/25
            even_ip6: fd00:113::2/64
            odd_ip6: fd00:113::3/64
""")

HOSTS = {
    "pair-a": "vrfs:\n  default: {}\n  blue: {}\nmlag:\n  priority: 1000\n",
    "mh-b": "vrfs:\n  default: {}\n  blue: {}\nevpn_mh:\n  df_preference: 10000\n",
    "mh-other": "vrfs:\n  default: {}\n  blue: {}\nevpn_mh:\n  df_preference: 50000\n",
    "mh-bare": "vrfs:\n  default: {}\n  blue: {}\nevpn_mh:\n  es_df_pref: 1\n",
    "solo": "vrfs:\n  default: {}\n  blue: {}\n  dmz: {}\n",
    "rack": textwrap.dedent("""\
        vrfs:
          default: {}
          mgt: {}
        vrr_ip: even
        vlan_templates:
          - VLAN_RACK_602
        vlan_unique:
          stretched:
            vlans:
              604:
                l2vni: 100604
                ip: 203.0.113.66/26
                vrf: mgt
    """),
}


class VlanInventoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.group_vars = self.ansible_dir / "inventory" / "group_vars"
        (self.group_vars / "all").mkdir(parents=True)
        self.vlan_file = self.group_vars / "all" / "vlan_profiles.yaml"
        self.vlan_file.write_text(VLAN_PROFILES)
        self.port_file = self.group_vars / "all" / "sw_port_profiles.yaml"
        self.port_file.write_text("sw_port_profiles: {}\n")
        for name, text in HOSTS.items():
            (self.host_vars / (name + ".yaml")).write_text(text)

    def host(self, name):
        return YAML(typ="safe").load((self.host_vars / (name + ".yaml")).read_text())

    def profiles(self):
        return YAML(typ="safe").load(self.vlan_file.read_text())["vlan_profiles"]


class GetVrfsTest(VlanInventoryTest):
    def test_lists_vrfs_devices_define_and_flags_the_rest(self):
        (self.host_vars / "extra.yml").write_text("vrfs:\n  yml-only: {}\n")
        self.assertEqual(run_action(GET_VRFS_BODY, {}, self.ansible_dir), {
            "success": True,
            "vrfs": ["blue", "default", "dmz", "mgt", "retired", "yml-only"],
            # carried by VLAN_OLD, defined on no device; the vxlan_int key 'ghost' is no VRF
            "undefined_vrfs": ["retired"]})

    def test_unreadable_host_file_is_skipped(self):
        (self.host_vars / "broken.yaml").write_text("vrfs: [unclosed\n")
        result = run_action(GET_VRFS_BODY, {}, self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        self.assertIn("blue", result["vrfs"])

    def test_vrfs_defined_in_group_vars_are_defined(self):
        # An inventory that keeps vrfs per group: its host files have no vrfs key
        for name in HOSTS:
            (self.host_vars / (name + ".yaml")).write_text("vrr_ip: even\n")
        (self.group_vars / "leaf").mkdir()
        (self.group_vars / "leaf" / "vrfs.yaml").write_text("vrfs:\n  blue: {}\n  green: {}\n")
        (self.group_vars / "edge.yml").write_text("vrfs:\n  dmz: {}\n")
        (self.group_vars / "leaf" / "broken.yaml").write_text("vrfs: [unclosed\n")
        self.assertEqual(run_action(GET_VRFS_BODY, {}, self.ansible_dir), {
            "success": True,
            # mgt and retired are carried by VLAN profiles only
            "vrfs": ["blue", "default", "dmz", "green", "mgt", "retired"],
            "undefined_vrfs": ["mgt", "retired"]})


class AssignVlansTest(VlanInventoryTest):
    def assign(self, device, vlans):
        return run_action(ASSIGN_VLANS_BODY, {"device": device, "vlans": vlans}, self.ansible_dir)

    def assert_refused(self, device, vlans, *fragments):
        path = self.host_vars / (device + ".yaml")
        before = path.read_bytes()
        result = self.assign(device, vlans)
        self.assertIs(result.get("success"), False, result)
        for fragment in fragments:
            self.assertIn(fragment, result["error"])
        self.assertEqual(path.read_bytes(), before)
        return result

    def test_vrf_the_device_does_not_define(self):
        result = self.assert_refused("rack", ["VLAN_PAIR"])
        self.assertEqual(result["error"], "VLAN 200 (profile VLAN_PAIR) uses VRF blue, which is not defined "
                                          "on rack; assign the VRF to the device first")

    def test_vlan_id_already_on_the_device(self):
        self.assert_refused("rack", ["VLAN_L2"],
                            "VLAN 602 (profile VLAN_L2) is already defined on rack by profile VLAN_RACK_602; "
                            "a VLAN id can come from one source only")
        self.assert_refused("rack", ["VLAN_LOCAL_604"], "already defined on rack by vlan_unique.stretched")

    def test_single_gateway_vlan_on_a_pair_member(self):
        for device in ("pair-a", "mh-b"):
            with self.subTest(device=device):
                self.assert_refused(
                    device, ["VLAN_GW"],
                    f"VLAN 310 (profile VLAN_GW) has no even/odd IP pair, but {device} is an MLAG/EVPN-MH "
                    "member and cannot use a single gateway IP; edit the VLAN and enable VRR with an even "
                    "and an odd IP")

    def test_paired_vlan_on_a_device_without_a_side(self):
        self.assert_refused("solo", ["VLAN_PAIR"],
                            "VLAN 200 (profile VLAN_PAIR) has no single gateway IP, and solo is not an "
                            "MLAG/EVPN-MH member and has no vrr_ip (even|odd) to pick an even/odd IP")
        self.assert_refused("mh-other", ["VLAN_PAIR"],
                            "has an even/odd IP pair, but the side of mh-other cannot be decided: "
                            "evpn_mh.df_preference 50000 is neither 40000 (even) nor 10000 (odd); "
                            "set vrr_ip: even|odd in its host_vars")
        self.assert_refused("mh-bare", ["VLAN_PAIR"],
                            "has an even/odd IP pair, but the side of mh-bare cannot be decided: it has no "
                            "vrr_ip, mlag.priority or evpn_mh.df_preference")

    def test_vlan_without_an_address_the_device_can_use(self):
        # VRR ticked with only the VIP filled in, as the create form allows
        self.vlan_file.write_text(VLAN_PROFILES + textwrap.indent(textwrap.dedent("""\
            VLAN_VIP_ONLY:
              vrr:
                state: true
              vlans:
                340:
                  description: vip only
                  vrf: mgt
                  vrr_vip: 203.0.113.129/26
            VLAN_V6_VIP_ONLY:
              vlans:
                341:
                  description: v6 vip only
                  vrf: blue
                  ipv6: true
                  vrr_vip6: fd00:341::1/64
        """), "  "))
        # rack has vrr_ip: even, so a vrr_ip is not what is missing
        result = self.assert_refused("rack", ["VLAN_VIP_ONLY"])
        self.assertEqual(result["error"],
                         "VLAN 340 (profile VLAN_VIP_ONLY) has neither a single gateway IP nor an even/odd IP "
                         "pair, so rack has no address to use; edit the VLAN and add them")
        result = self.assert_refused("solo", ["VLAN_V6_VIP_ONLY"])
        self.assertEqual(result["error"],
                         "VLAN 341 (profile VLAN_V6_VIP_ONLY) has neither a single IPv6 address nor an even/odd "
                         "IPv6 pair, so solo has no address to use; add them to the VLAN in "
                         "inventory/group_vars/all/vlan_profiles.yaml")

    def test_ipv6_addresses_are_checked_like_the_ipv4_ones(self):
        self.assert_refused("solo", ["VLAN_V6_PAIR"],
                            "VLAN 111 (profile VLAN_V6_PAIR) has no single IPv6 address, and solo is not an "
                            "MLAG/EVPN-MH member and has no vrr_ip (even|odd) to pick an even/odd IPv6 address")
        self.assert_refused("pair-a", ["VLAN_V6_SINGLE"],
                            "VLAN 112 (profile VLAN_V6_SINGLE) has no even/odd IPv6 pair, but pair-a is an "
                            "MLAG/EVPN-MH member and cannot use a single IPv6 address; add even_ip6 and odd_ip6 "
                            "to the VLAN in inventory/group_vars/all/vlan_profiles.yaml")
        self.assert_refused("mh-other", ["VLAN_V6_PAIR"],
                            "has an even/odd IPv6 pair, but the side of mh-other cannot be decided: "
                            "evpn_mh.df_preference 50000")
        for device, profile in (("pair-a", "VLAN_V6_PAIR"), ("mh-b", "VLAN_V6_PAIR"), ("solo", "VLAN_V6_SINGLE"),
                                # with ipv6 off the role renders the IPv4 address only
                                ("solo", "VLAN_V6_OFF")):
            with self.subTest(device=device, profile=profile):
                self.assertEqual(self.assign(device, [profile])["added_vlans"], [profile])

    def test_unknown_profile_and_malformed_request(self):
        self.assertEqual(self.assert_refused("solo", ["NOPE"])["error"], "VLAN profile NOPE does not exist")
        self.assertEqual(self.assert_refused("solo", [602])["error"],
                         "vlans must be a list of VLAN profile names")
        self.assertEqual(self.assert_refused("solo", "VLAN_L2")["error"],
                         "vlans must be a list of VLAN profile names")

    def test_one_unsuitable_profile_refuses_the_whole_request(self):
        result = self.assert_refused("pair-a", ["VLAN_L2", "VLAN_GW"], "VLAN 310 (profile VLAN_GW)")
        self.assertNotIn("VLAN_L2", result["error"])
        self.assertNotIn("vlan_templates", self.host("pair-a"))

    def test_two_requested_profiles_with_the_same_vlan_id(self):
        self.assert_refused("solo", ["VLAN_L2", "VLAN_RACK_602"],
                            "VLAN 602 (profile VLAN_RACK_602) is already defined on solo by profile VLAN_L2")

    def test_profiles_the_device_can_render_are_assigned(self):
        for device, profile in (("solo", "VLAN_GW"), ("pair-a", "VLAN_PAIR"), ("mh-b", "VLAN_PAIR"),
                                ("pair-a", "VLAN_L2")):
            with self.subTest(device=device, profile=profile):
                result = self.assign(device, [profile, profile])
                self.assertEqual(result["added_vlans"], [profile], result)
                self.assertIn(profile, self.host(device)["vlan_templates"])
        self.assertEqual(self.assign("solo", ["VLAN_L2"]), {
            "success": True, "device": "solo", "added_vlans": ["VLAN_L2"], "total_vlans": 2})
        self.assertEqual(self.host("solo")["vlan_templates"], ["VLAN_GW", "VLAN_L2"])

    def test_already_assigned_profile_is_a_quiet_success(self):
        self.assertEqual(self.assign("rack", ["VLAN_RACK_602"]), {
            "success": True, "device": "rack", "added_vlans": [], "total_vlans": 1})

    def test_many_devices_get_what_each_gets_alone(self):
        # The VLAN report asked for one device after the other: six minutes
        # for 460 switches.
        devices = ["solo", "rack", "pair-a", "mh-b", "fresh", "mh-other", "no/such", "solo"]
        with tempfile.TemporaryDirectory() as tmp:
            alone = Path(tmp) / "alone"
            shutil.copytree(self.ansible_dir, alone)
            single = {device: run_action(ASSIGN_VLANS_BODY, {"device": device, "vlans": ["VLAN_L2"]}, alone)
                      for device in dict.fromkeys(devices)}
            answer = run_action(ASSIGN_VLANS_BODY, {"devices": devices, "vlans": ["VLAN_L2"]}, self.ansible_dir)
            self.assertEqual([one["device"] for one in answer["results"]], list(single))
            self.assertEqual(answer["results"], [dict(one, device=device) for device, one in single.items()])
            self.assertIs(answer["success"], False)    # rack has that VLAN already
            self.assertEqual({path.name: path.read_bytes() for path in self.host_vars.iterdir()},
                             {path.name: path.read_bytes() for path in (alone / "inventory/host_vars").iterdir()})
        self.assertIs(run_action(ASSIGN_VLANS_BODY, {"devices": ["solo", "pair-a"], "vlans": ["VLAN_L2"]},
                                 self.ansible_dir)["success"], True)
        for wrong in ([], "solo", ["solo", 7]):
            with self.subTest(devices=wrong):
                self.assertEqual(run_action(ASSIGN_VLANS_BODY, {"devices": wrong, "vlans": ["VLAN_L2"]}, self.ansible_dir),
                                 {"success": False, "error": "devices must be a list of device names"})

    def test_new_device_gets_a_yaml_host_file(self):
        self.assertEqual(self.assign("fresh", ["VLAN_L2"]), {"success": False, "error": "Unknown device: fresh"})
        self.assertFalse((self.host_vars / "fresh.yaml").exists())
        (self.group_vars.parent / "inventory.ini").write_text("[leaf]\nfresh\n")
        result = self.assign("fresh", ["VLAN_L2"])
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.host("fresh"), {"vlan_templates": ["VLAN_L2"]})

    def test_address_rule_stands_down_when_group_vars_may_set_the_side(self):
        (self.group_vars / "leaf").mkdir()
        (self.group_vars / "leaf" / "pair.yaml").write_text("vrr_ip: even\n")
        self.assertTrue(self.assign("solo", ["VLAN_PAIR"]).get("success"))

    def test_vrf_rule_stands_down_when_group_vars_may_define_the_vrfs(self):
        (self.host_vars / "grouped.yaml").write_text("vrr_ip: odd\n")
        self.assert_refused("grouped", ["VLAN_PAIR"], "uses VRF blue, which is not defined on grouped")
        (self.group_vars / "leaf").mkdir()
        (self.group_vars / "leaf" / "vrfs.yml").write_text("vrfs:\n  blue: {}\n")
        self.assertTrue(self.assign("grouped", ["VLAN_PAIR"]).get("success"))


class CreateVlanTest(VlanInventoryTest):
    def create(self, **fields):
        data = {"description": "new", "svi_enabled": False, "vrr_enabled": False}
        data.update(fields)
        return run_action(CREATE_VLAN_BODY, data, self.ansible_dir)

    def assert_refused(self, expected_error, **fields):
        before = self.vlan_file.read_bytes(), self.port_file.read_bytes()
        self.assertEqual(self.create(**fields), {"success": False, "error": expected_error})
        self.assertEqual((self.vlan_file.read_bytes(), self.port_file.read_bytes()), before)

    def test_l2vni_of_another_vlan_is_refused(self):
        self.assert_refused("L2VNI 100200 is already used by VLAN 200 (profile VLAN_PAIR). Pick another L2VNI.",
                            vlan_id=320, l2vni=100200)
        self.assert_refused("L2VNI 100604 is already used by VLAN 604 (rack vlan_unique.stretched). "
                            "Pick another L2VNI.", vlan_id=321, l2vni=100604)

    def test_default_l2vni_is_checked_too(self):
        # 100000 + 2 collides with a VLAN that was given that VNI by hand
        self.vlan_file.write_text(VLAN_PROFILES + "  VLAN_HAND:\n    vlans:\n      900:\n        l2vni: 100002\n")
        self.assert_refused("L2VNI 100002 is already used by VLAN 900 (profile VLAN_HAND). Pick another L2VNI.",
                            vlan_id=2)

    def test_same_vlan_id_as_a_host_local_vlan_may_share_its_l2vni(self):
        self.vlan_file.write_text(VLAN_PROFILES.replace(
            "  VLAN_LOCAL_604:\n    vlans:\n      604:\n        description: same id as the host-local one\n", ""))
        result = self.create(vlan_id=604, l2vni=100604, profile_name="VLAN_604")
        # port_profile_created: the reply also says whether ACCESS_VLAN_<id>
        # was made for this VLAN or was already there
        self.assertEqual(result, {"success": True, "message": "VLAN 604 created successfully",
                                  "vlan_profile": "VLAN_604", "port_profile": "ACCESS_VLAN_604",
                                  "port_profile_created": True})
        self.assertEqual(self.profiles()["VLAN_604"]["vlans"][604]["l2vni"], 100604)

    def test_svi_subnet_of_another_vlan_in_the_same_vrf_is_refused(self):
        pair = {"svi_enabled": True, "vrr_enabled": True, "vrr_vip": "192.0.2.254/24",
                "even_ip": "192.0.2.252/24", "odd_ip": "192.0.2.253/24"}
        self.assert_refused("SVI address 192.0.2.254/24 overlaps 192.0.2.254/24 of VLAN 200 (profile VLAN_PAIR) "
                            "in VRF blue. Two VLANs cannot share a subnet in one VRF.",
                            vlan_id=320, vrf="blue", **pair)
        self.assert_refused("SVI address 198.51.100.129/25 overlaps 198.51.100.1/24 of VLAN 310 (profile VLAN_GW) "
                            "in VRF blue. Two VLANs cannot share a subnet in one VRF.",
                            vlan_id=320, vrf="blue", svi_enabled=True, gateway_ip="198.51.100.129/25")
        self.assert_refused("SVI address 203.0.113.65/26 overlaps 203.0.113.66/26 of VLAN 604 "
                            "(rack vlan_unique.stretched) in VRF mgt. Two VLANs cannot share a subnet in one VRF.",
                            vlan_id=320, vrf="mgt", svi_enabled=True, gateway_ip="203.0.113.65/26")
        # the same subnet in another VRF is a different network
        result = self.create(vlan_id=320, vrf="dmz", **pair)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["VLAN_320"]["vlans"][320]["vrr_vip"], "192.0.2.254/24")

    def test_a_number_of_an_l3vni_is_refused(self):
        """VLAN 4001 was created with L2VNI 104001 by default: both were those of the L3VNI of a VRF."""
        (self.host_vars / "border.yaml").write_text("vrfs:\n  red: {l3vni: 104001, vxlan_int: 4001}\n  green: {l3vni: 100640}\nvxlan_int: {green: 4002}\n")
        (self.group_vars / "edge.yml").write_text("vrfs:\n  brown: {}\nvxlan_int: {brown: 4003, dmz: 4004, gone: 4005}\n")
        for vlan_id, problem in ((4001, "VLAN 4001 is the VLAN of the L3VNI of VRF red; servers need another VLAN ID. For a device without that VRF, create it in Fabric Config"),
                                 (4002, "VLAN 4002 is the VLAN of the L3VNI of VRF green; "), (4003, "VLAN 4003 is the VLAN of the L3VNI of VRF brown; "),
                                 (4004, "VLAN 4004 is the VLAN of the L3VNI of VRF dmz; "), (640, "VNI 100640 is the L3VNI of VRF green; pick another L2VNI")):
            with self.subTest(vlan_id):
                self.assertTrue(self.create(vlan_id=vlan_id)["error"].startswith(problem))
        self.assertTrue(self.create(vlan_id=640, l2vni=200640)["success"])
        # A VRF is deleted, and the group still has an entry for it
        for vlan_id in (3100, 4005):
            self.assertTrue(self.create(vlan_id=vlan_id)["success"])

    def test_the_vlan_of_an_l3vni_counts_for_the_devices_with_the_vrf(self):
        """Two fabrics in one inventory: a VLAN for servers in one is that of an L3VNI in the other."""
        (self.host_vars / "border.yaml").write_text("vrfs:\n  red: {l3vni: 104001}\nvxlan_int: {red: 4001}\n")
        self.assert_refused("VLAN 4001 (profile VLAN_4001) is the VLAN of the L3VNI of VRF red on border; servers need another VLAN ID. Nothing was created.",
                            vlan_id=4001, l2vni=14001, device="border")
        created = self.create(vlan_id=4001, l2vni=14001, device="solo")
        self.assertEqual((created.get("success"), created.get("warning")),
                         (True, "On other devices the L3VNI of a VRF uses VLAN 4001 (VRF red); they cannot get this profile"), created)
        for device, given in (("solo", True), ("border", False)):
            self.assertIs(run_action(ASSIGN_VLANS_BODY, {"device": device, "vlans": ["VLAN_4001"]}, self.ansible_dir)["success"], given)
        # The VRFs of a device and their VLANs may be those of its group
        (self.group_vars / "edge.yml").write_text("vrfs: {brown: {}}\nvxlan_int: {brown: 4001, gone: 310}\n")
        for name in ("of-group", "of-another"):
            (self.host_vars / (name + ".yaml")).write_text("vrr_ip: even\n")
        (self.group_vars.parent / "inventory.ini").write_text("[edge]\nof-group\n[storage]\nof-another\nsolo\nborder\n")
        refused = run_action(ASSIGN_VLANS_BODY, {"device": "of-group", "vlans": ["VLAN_4001"]}, self.ansible_dir)
        self.assertIn("VLAN of the L3VNI of VRF brown on of-group", refused["error"])
        self.assertNotIn("L3VNI", str(run_action(ASSIGN_VLANS_BODY, {"device": "of-group", "vlans": ["VLAN_GW"]}, self.ansible_dir)))
        given = run_action(ASSIGN_VLANS_BODY, {"device": "of-another", "vlans": ["VLAN_4001"]}, self.ansible_dir)
        self.assertTrue(given["success"], given)

    def test_addresses_that_do_not_fit_together_are_refused(self):
        svi = {"vlan_id": 640, "l2vni": 100640, "svi_enabled": True, "vrf": "default"}
        pair = {"vrr_enabled": True, "vrr_vip": "203.0.113.1/28", "even_ip": "203.0.113.2/28", "odd_ip": "203.0.113.3/28"}
        for change, problem in (({"even_ip": "203.0.113.18/28"}, "The even IP 203.0.113.18/28 is not in the subnet of the VRR VIP 203.0.113.1/28"),
                                ({"odd_ip": "203.0.113.1/28"}, "The VRR VIP and the odd IP are the same address, 203.0.113.1"),
                                ({"odd_ip": ""}, "The odd IP is missing: each switch of a pair takes one of the two"),
                                ({"even_ip": ""}, "The even IP is missing: each switch of a pair takes one of the two"),
                                ({"vrr_enabled": False, "gateway_ip": "203.0.113.1"}, "The gateway IP 203.0.113.1 has no prefix length, such as /24")):
            with self.subTest(change):
                self.assert_refused(problem + ". Nothing was created.", **dict(svi, **dict(pair, **change)))

    def test_vlan_id_check_across_profiles_is_unchanged(self):
        self.assert_refused("VLAN ID 200 already exists in profile VLAN_PAIR", vlan_id=200, l2vni=555)


class BulkCreateVlansTest(VlanInventoryTest):
    def bulk(self, offset):
        return run_action(BULK_CREATE_VLANS_BODY, {
            "start_id": 700, "end_id": 701, "profile_name": "RANGE", "description": "range",
            "l2vni_offset": offset}, self.ansible_dir)

    def test_offset_that_lands_on_a_used_l2vni_is_refused(self):
        before = self.vlan_file.read_bytes()
        self.assertEqual(self.bulk(99499), {
            "success": False,
            "error": "L2VNI 100200 is already used by VLAN 200 (profile VLAN_PAIR). Pick another L2VNI offset."})
        self.assertEqual(self.vlan_file.read_bytes(), before)

    def test_a_range_over_the_vlan_of_an_l3vni_is_refused(self):
        (self.host_vars / "border.yaml").write_text("vrfs:\n  red: {l3vni: 104001, vxlan_int: 701}\n")
        before = self.vlan_file.read_bytes()
        refused = self.bulk(100000)
        self.assertTrue(refused["error"].startswith("VLAN 701 is the VLAN of the L3VNI of VRF red; servers need another VLAN ID. "), refused)
        self.assertEqual(self.vlan_file.read_bytes(), before)
        answer = run_action(BULK_CREATE_VLANS_BODY, {"start_id": 700, "end_id": 701, "profile_name": "RANGE", "description": "range", "l2vni_offset": 100000, "device": "solo"}, self.ansible_dir)
        self.assertEqual((answer["success"], answer["warning"]), (True, "On other devices the L3VNI of a VRF uses VLAN 701 (VRF red); they cannot get this profile"))

    def test_free_offset_creates_the_range(self):
        result = self.bulk(100000)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["created_vlans"], [700, 701])
        self.assertEqual(result["created_profiles"], ["RANGE"])
        self.assertEqual(self.profiles()["RANGE"]["vlans"][701]["l2vni"], 100701)


if __name__ == "__main__":
    unittest.main()
