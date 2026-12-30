#!/usr/bin/env python3
"""Edit VLAN (update-vlan): a save that changes nothing writes nothing, and a
rename keeps the profile where it is.

- An ip next to VRR addresses is the address of a switch that is in no MLAG /
  EVPN-MH pair. Both dialogs open such a VLAN with the VRR fields and have no
  field for the ip: it stays while the VLAN stays on VRR. Without it the role
  can no longer render that switch. A VIP that is moved out of the subnet of
  that ip is refused, and any other change of the addresses names the ip in
  the reply.
- A VLAN without a description is not given an empty one (the role renders a
  description for every value but none), a description or an L2VNI that
  stays keeps the way it is written, and an emptied box takes the key away.
- A key that is written without a value shows as an empty field: the field
  that stays empty leaves it as it is written.
- A VLAN entry that other VLANs merge, or that merges another one, is not
  written by a save without a change.
- A renamed profile keeps its place in the file, so the comment lines around
  it still introduce the profiles they were written for.

Made-up names and documentation address ranges.
"""

import sys
import tempfile
import unittest
from pathlib import Path

import yaml as pyyaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_ansible_r2_backend_comment_tail import (  # noqa: E402
    _heredoc_body, anchors, resaved, run_action)

UPDATE_VLAN_BODY = _heredoc_body("update_vlan() {")

VLAN_PROFILES = """\
vlan_profiles:
  # NOTE-STANDALONE
  STANDALONE_VRR:     # one switch, no pair
    vrr:
      state: true
    vlans:
      120:
        description: lab-120
        l2vni: 100120
        ip: 192.0.2.251/24
        vrr_vip: 192.0.2.254/24
        vrr_vmac: '44:38:39:ff:01:20'
        vrf: lab

  # NOTE-BOTH first line
  # NOTE-BOTH second line
  PAIR_AND_SINGLE:
    vrr:
      state: true
    vlans:
      130:
        description: lab-130
        ip: 198.51.100.4/24
        vrr_vip: 198.51.100.1/24
        even_ip: 198.51.100.2/24
        odd_ip: 198.51.100.3/24
        vrf: lab

  # NOTE-GATEWAY
  SINGLE_GW:
    vlans:
      140:
        description: lab-140
        ip: 203.0.113.1/25
        vrf: lab

  # NOTE-TWO
  TWO_VLANS:
    vlans:
      701:
        description: a
      702:
        description: b

  # NOTE-NODESC
  NO_DESC_SVI:
    vrr:
      state: true
    vlans:
      150:
        vrr_vip: 203.0.113.129/29
        even_ip: 203.0.113.130/29
        odd_ip: 203.0.113.131/29
        vrf: lab
  NO_DESC_L2:
    vlans:
      160:
        l2vni: 100160
  WRITTEN_FORMS:
    vlans:
      170:
        description: "quoted text"
        l2vni: '100170'
  NUMBER_DESC:
    vlans:
      180:
        description: 180
  NULL_DESC:
    vlans:
      190:
        description:
        l2vni: 100190
"""
PROFILE_NAMES = ["STANDALONE_VRR", "PAIR_AND_SINGLE", "SINGLE_GW", "TWO_VLANS", "NO_DESC_SVI", "NO_DESC_L2",
                 "WRITTEN_FORMS", "NUMBER_DESC", "NULL_DESC"]


NEXT_PROFILE = "\n  # NOTE-NEXT\n  NEXT:\n    vlans:\n      160:\n        l2vni: 100160\n"
SVI_OFF = {"description": "", "l2vni": None, "svi_enabled": False, "vrr_enabled": False}


class UpdateVlanTestBase(unittest.TestCase):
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

    def profiles(self):
        # PyYAML reads the file as Ansible does (YAML 1.1)
        return pyyaml.safe_load(self.file.read_text())["vlan_profiles"]

    def entry(self, name):
        return next(iter(self.profiles()[name]["vlans"].values()))

    def unchanged_form(self, name):
        """What both pages post for a VLAN that is opened and saved untouched."""
        vlan_id, entry = next(iter(self.profiles()[name]["vlans"].items()))
        vrr = any(entry.get(key) for key in ("vrr_vip", "even_ip", "odd_ip"))
        svi = bool(entry.get("vrf") or entry.get("ip") or vrr)
        data = {"original_name": name, "profile_name": name, "vlan_id": vlan_id,
                "description": str(entry.get("description") or ""),
                "l2vni": int(entry["l2vni"]) if entry.get("l2vni") else None,
                "svi_enabled": svi, "vrr_enabled": svi and vrr}
        if svi:
            data["vrf"] = entry.get("vrf") or "default"
            if vrr:
                data.update({key: entry.get(key) or "" for key in ("vrr_vip", "even_ip", "odd_ip")})
                if entry.get("vrr_vmac"):
                    data["vrr_vmac"] = entry["vrr_vmac"]
            else:
                data["gateway_ip"] = entry.get("ip") or ""
        return data

    def post(self, data, **changes):
        data = dict(data)
        data.update(changes)
        result = run_action(UPDATE_VLAN_BODY, data, self.ansible_dir)
        return result

    def assert_ok(self, result):
        self.assertIs(result.get("success"), True, result)


class UnchangedSaveTest(UpdateVlanTestBase):
    def test_no_single_vlan_profile_is_changed_by_an_untouched_save(self):
        for name in PROFILE_NAMES:
            if name == "TWO_VLANS":
                continue
            with self.subTest(profile=name):
                self.file.write_text(VLAN_PROFILES)
                self.assert_ok(self.post(self.unchanged_form(name)))
                self.assertEqual(self.file.read_text(), resaved(VLAN_PROFILES))


class HiddenIpTest(UpdateVlanTestBase):
    def test_the_form_of_a_vlan_with_ip_and_vip_has_no_ip(self):
        form = self.unchanged_form("STANDALONE_VRR")
        self.assertEqual((form["vrr_vip"], form["even_ip"], form["odd_ip"]), ("192.0.2.254/24", "", ""))
        self.assertNotIn("gateway_ip", form)

    def test_an_untouched_save_keeps_the_ip_next_to_the_vip(self):
        result = self.post(self.unchanged_form("STANDALONE_VRR"))
        self.assert_ok(result)
        self.assertNotIn("warning", result)
        self.assertEqual(self.entry("STANDALONE_VRR")["ip"], "192.0.2.251/24")
        self.assertEqual(self.file.read_text(), resaved(VLAN_PROFILES))

    def test_an_untouched_save_keeps_the_ip_next_to_a_pair(self):
        result = self.post(self.unchanged_form("PAIR_AND_SINGLE"))
        self.assert_ok(result)
        self.assertNotIn("warning", result)
        self.assertEqual(self.entry("PAIR_AND_SINGLE")["ip"], "198.51.100.4/24")
        self.assertEqual(self.file.read_text(), resaved(VLAN_PROFILES))

    def test_another_field_can_change_next_to_the_ip(self):
        result = self.post(self.unchanged_form("STANDALONE_VRR"), description="renamed", vrr_vip="192.0.2.253/24")
        self.assert_ok(result)
        entry = self.entry("STANDALONE_VRR")
        self.assertEqual((entry["description"], entry["vrr_vip"], entry["ip"]),
                         ("renamed", "192.0.2.253/24", "192.0.2.251/24"))
        # the reply names the address the form did not show
        self.assertEqual(result["warning"], self.KEPT.format(vlan=120, ip="192.0.2.251/24", only=""))

    KEPT = ("VLAN {vlan} also has ip {ip}, the address of a switch outside an MLAG / EVPN-MH pair, "
            "which this form cannot edit; it was left unchanged. {only}"
            "Edit it in inventory/group_vars/all/vlan_profiles.yaml.")

    def test_a_field_that_is_no_address_says_nothing_about_the_ip(self):
        result = self.post(self.unchanged_form("STANDALONE_VRR"), description="renamed", l2vni=200120)
        self.assert_ok(result)
        self.assertNotIn("warning", result)

    def test_a_changed_pair_address_or_vrf_names_the_ip(self):
        for change in ({"even_ip": "198.51.100.5/24"}, {"even_ip": "", "odd_ip": ""}, {"vrf": "other"}):
            with self.subTest(change=change):
                self.file.write_text(VLAN_PROFILES)
                result = self.post(self.unchanged_form("PAIR_AND_SINGLE"), **change)
                self.assert_ok(result)
                self.assertEqual(result["warning"], self.KEPT.format(vlan=130, ip="198.51.100.4/24", only=""))
                self.assertEqual(self.entry("PAIR_AND_SINGLE")["ip"], "198.51.100.4/24")

    def test_a_vip_outside_the_subnet_of_the_ip_is_refused(self):
        # a switch outside a pair would render the ip with a VRR address of another subnet
        before = self.file.read_bytes()
        result = self.post(self.unchanged_form("STANDALONE_VRR"), vrr_vip="203.0.113.254/26")
        self.assertEqual(result, {"success": False, "error": (
            "Cannot change the VRR VIP of VLAN 120 (profile STANDALONE_VRR) to 203.0.113.254/26: "
            "the VLAN also has ip 192.0.2.251/24, the address of a switch outside an MLAG / EVPN-MH pair, "
            "which is not in that subnet and which this form cannot edit. "
            "Change the ip in inventory/group_vars/all/vlan_profiles.yaml first.")})
        self.assertEqual(self.file.read_bytes(), before)

    def test_a_vip_in_a_smaller_subnet_that_still_holds_the_ip_is_saved(self):
        self.assert_ok(self.post(self.unchanged_form("STANDALONE_VRR"), vrr_vip="192.0.2.254/25"))
        self.assertEqual(self.entry("STANDALONE_VRR")["vrr_vip"], "192.0.2.254/25")

    def test_a_vip_that_is_outside_already_blocks_no_other_field(self):
        # only a VIP this save changes is checked
        self.file.write_text(VLAN_PROFILES.replace("vrr_vip: 192.0.2.254/24", "vrr_vip: 203.0.113.254/26"))
        result = self.post(self.unchanged_form("STANDALONE_VRR"), description="renamed")
        self.assert_ok(result)
        self.assertNotIn("warning", result)
        self.assertEqual(self.entry("STANDALONE_VRR")["description"], "renamed")
        # and it can be moved back into the subnet of the ip
        self.assert_ok(self.post(self.unchanged_form("STANDALONE_VRR"), vrr_vip="192.0.2.254/24"))
        self.assertEqual(self.entry("STANDALONE_VRR")["vrr_vip"], "192.0.2.254/24")

    def test_switching_a_single_gateway_to_vrr_replaces_the_ip(self):
        self.assert_ok(self.post(self.unchanged_form("SINGLE_GW"), vrr_enabled=True, gateway_ip=None,
                                 vrr_vip="203.0.113.1/25", even_ip="203.0.113.2/25", odd_ip="203.0.113.3/25"))
        self.assertEqual(self.profiles()["SINGLE_GW"], {
            "vrr": {"state": True},
            "vlans": {140: {"description": "lab-140", "vrf": "lab", "vrr_vip": "203.0.113.1/25",
                            "even_ip": "203.0.113.2/25", "odd_ip": "203.0.113.3/25"}}})

    def test_unticking_vrr_leaves_what_the_gateway_field_holds(self):
        # the gateway field of such a VLAN opens empty
        form = self.unchanged_form("STANDALONE_VRR")
        for key in ("vrr_vip", "even_ip", "odd_ip", "vrr_vmac"):
            del form[key]
        self.assert_ok(self.post(form, vrr_enabled=False, gateway_ip="192.0.2.1/24"))
        self.assertEqual(self.entry("STANDALONE_VRR"),
                         {"description": "lab-120", "l2vni": 100120, "ip": "192.0.2.1/24", "vrf": "lab"})

    def test_emptied_vrr_fields_are_no_loss_of_the_svi_while_the_ip_stays(self):
        # the DHCP entry keeps an interface that still renders: not refused
        (self.host_vars / "sw1.yaml").write_text(
            "vlan_templates:\n  - STANDALONE_VRR\ndhcp_relay:\n  - vrf: lab\n    interfaces: [vlan120]\n")
        result = self.post(self.unchanged_form("STANDALONE_VRR"), vrr_vip="")
        self.assert_ok(result)
        self.assertEqual(self.entry("STANDALONE_VRR"), {
            "description": "lab-120", "l2vni": 100120, "ip": "192.0.2.251/24",
            "vrr_vmac": "44:38:39:ff:01:20", "vrf": "lab"})
        # the address the VLAN is left on was never shown: the reply names it
        self.assertEqual(result["warning"], self.KEPT.format(
            vlan=120, ip="192.0.2.251/24", only="With no VRR address left it is the only address of the SVI. "))

    def test_emptied_vrr_fields_without_an_ip_are_still_refused_for_a_dhcp_user(self):
        (self.host_vars / "sw1.yaml").write_text(
            "vlan_templates:\n  - NO_DESC_SVI\ndhcp_relay:\n  - vrf: lab\n    interfaces: [vlan150]\n")
        before = self.file.read_bytes()
        result = self.post(self.unchanged_form("NO_DESC_SVI"), vrr_vip="", even_ip="", odd_ip="")
        self.assertIs(result["success"], False)
        self.assertIn("without an SVI address", result["error"])
        self.assertEqual(self.file.read_bytes(), before)


class DescriptionTest(UpdateVlanTestBase):
    def test_a_vlan_without_a_description_is_not_given_an_empty_one(self):
        for name in ("NO_DESC_SVI", "NO_DESC_L2"):
            with self.subTest(profile=name):
                form = self.unchanged_form(name)
                self.assertEqual(form["description"], "")
                self.assert_ok(self.post(form))
                self.assertNotIn("description", self.entry(name))
        self.assertEqual(self.file.read_text(), resaved(VLAN_PROFILES))

    def test_another_field_can_change_on_a_vlan_without_a_description(self):
        self.assert_ok(self.post(self.unchanged_form("NO_DESC_L2"), l2vni=200160))
        self.assertEqual(self.entry("NO_DESC_L2"), {"l2vni": 200160})

    def test_a_description_typed_for_a_vlan_without_one_is_stored(self):
        self.assert_ok(self.post(self.unchanged_form("NO_DESC_SVI"), description="uplink"))
        self.assertEqual(self.entry("NO_DESC_SVI")["description"], "uplink")

    def test_an_emptied_description_takes_the_key_away(self):
        # the role renders an empty description as description: "" on the SVI
        self.assert_ok(self.post(self.unchanged_form("SINGLE_GW"), description=""))
        self.assertEqual(self.entry("SINGLE_GW"), {"ip": "203.0.113.1/25", "vrf": "lab"})
        # and a second save of the form as it then opens changes nothing
        after = self.file.read_text()
        self.assert_ok(self.post(self.unchanged_form("SINGLE_GW")))
        self.assertEqual(self.file.read_text(), after)

    def test_an_emptied_description_at_the_end_of_the_entry_leaves_the_next_comment(self):
        self.file.write_text("vlan_profiles:\n  LAST_KEY:\n    vlans:\n      200:\n        l2vni: 100200\n"
                             "        description: goes\n" + NEXT_PROFILE)
        self.assert_ok(self.post(self.unchanged_form("LAST_KEY"), description=""))
        self.assertEqual(self.entry("LAST_KEY"), {"l2vni": 100200})
        self.assertEqual(anchors(self.file.read_text())["# NOTE-NEXT"], "NEXT:")

    def test_an_emptied_description_that_is_the_only_key_stays_empty(self):
        # a VLAN entry is never emptied
        self.assert_ok(self.post(self.unchanged_form("NUMBER_DESC"), description=""))
        self.assertEqual(self.entry("NUMBER_DESC"), {"description": ""})

    def test_a_changed_description_is_stored(self):
        self.assert_ok(self.post(self.unchanged_form("SINGLE_GW"), description="lab-140 gateway"))
        self.assertEqual(self.entry("SINGLE_GW")["description"], "lab-140 gateway")

    def test_values_that_stay_keep_the_way_they_are_written(self):
        form = self.unchanged_form("WRITTEN_FORMS")
        self.assertEqual((form["description"], form["l2vni"]), ("quoted text", 100170))
        self.assert_ok(self.post(form))
        self.assertIn('        description: "quoted text"\n', self.file.read_text())
        self.assertIn("        l2vni: '100170'\n", self.file.read_text())
        form = self.unchanged_form("NUMBER_DESC")
        self.assertEqual(form["description"], "180")
        self.assert_ok(self.post(form))
        self.assertEqual(self.entry("NUMBER_DESC"), {"description": 180})
        self.assert_ok(self.post(self.unchanged_form("NULL_DESC")))
        self.assertEqual(self.entry("NULL_DESC"), {"description": None, "l2vni": 100190})
        self.assertEqual(self.file.read_text(), resaved(VLAN_PROFILES))

    def test_a_changed_l2vni_is_stored(self):
        self.assert_ok(self.post(self.unchanged_form("WRITTEN_FORMS"), l2vni=200170))
        self.assertEqual(self.entry("WRITTEN_FORMS"), {"description": "quoted text", "l2vni": 200170})


class LastKeyTest(UpdateVlanTestBase):
    """A VLAN entry is never emptied: ruamel writes an emptied mapping that
    still carries a comment as {} at column 0, which no YAML parser reads."""

    def save(self, text, **fields):
        self.file.write_text("vlan_profiles:\n  ONLY_L3:\n    vlans:\n" + text + NEXT_PROFILE)
        data = {"original_name": "ONLY_L3", "profile_name": "ONLY_L3", "vlan_id": 150}
        data.update(fields)
        return run_action(UPDATE_VLAN_BODY, data, self.ansible_dir)

    def test_a_save_that_takes_every_other_key_leaves_a_file_that_parses(self):
        cases = {
            "comment above the first key, SVI off": (
                "      150:\n        # NOTE-PAIR\n        vrr_vip: 203.0.113.129/29\n        vrf: lab\n", SVI_OFF),
            "comment behind the VLAN ID, SVI off": (
                "      150:   # NOTE-PAIR\n        vrr_vip: 203.0.113.129/29\n        vrf: lab\n", SVI_OFF),
            "SVI in the default VRF, address emptied": (
                "      150:\n        # NOTE-PAIR\n        ip: 203.0.113.129/29\n",
                {"description": "", "l2vni": None, "svi_enabled": True, "vrr_enabled": False, "vrf": "default",
                 "gateway_ip": ""}),
        }
        for name, (text, fields) in cases.items():
            with self.subTest(case=name):
                self.assert_ok(self.save(text, **fields))
                # PyYAML is the parser Ansible reads the file with
                self.assertEqual(self.profiles()["ONLY_L3"]["vlans"], {150: {"description": ""}})
                found = anchors(self.file.read_text())
                self.assertIn("# NOTE-PAIR", self.file.read_text())
                self.assertEqual(found["# NOTE-NEXT"], "NEXT:")

    def test_a_vlan_without_any_key_is_left_as_it_is_written(self):
        for text in ("      150: {}\n", "      150:\n"):
            with self.subTest(entry=text.strip()):
                self.assert_ok(self.save(text, **SVI_OFF))
                self.assertEqual(self.file.read_text(), "vlan_profiles:\n  ONLY_L3:\n    vlans:\n" + text + NEXT_PROFILE)

    def test_a_description_typed_for_a_vlan_without_any_key_is_stored(self):
        for text in ("      150: {}\n", "      150:\n"):
            with self.subTest(entry=text.strip()):
                self.assert_ok(self.save(text, **dict(SVI_OFF, description="typed")))
                self.assertEqual(self.profiles()["ONLY_L3"]["vlans"], {150: {"description": "typed"}})
                self.assertEqual(anchors(self.file.read_text())["# NOTE-NEXT"], "NEXT:")


VALUELESS = """\
vlan_profiles:
  GW_EMPTY_VIP:
    vrr:
      state: true
    vlans:
      210:
        description: single gateway
        ip: 192.0.2.1/26
        vrr_vip:
        vrf: lab
  VIP_EMPTY_PAIR:
    vrr:
      state: true
    vlans:
      220:
        vrr_vip: 192.0.2.65/26
        even_ip:
        odd_ip: ''
        vrf: lab
  SVI_EMPTY_IP:
    vlans:
      230:
        description: no address yet
        ip:
        vrf: lab
  GW_WITH_VMAC:
    vlans:
      235:
        ip: 192.0.2.193/26
        vrr_vmac: '44:38:39:ff:02:35'
  L2_LEFTOVERS:
    vlans:
      240:
        description: layer 2
        l2vni: 100240
        vrf:
        ip:
        ipv6: false
        vrr_vmac: '44:38:39:ff:02:40'

  # NOTE-END
  END:
    vlans:
      250:
        description: end
"""


class ValuelessKeyTest(UpdateVlanTestBase):
    """Both dialogs show nothing for a key that holds no value. The field that
    stays empty, or the box that stays unticked, does not remove it."""

    PROFILES = ("GW_EMPTY_VIP", "VIP_EMPTY_PAIR", "SVI_EMPTY_IP", "GW_WITH_VMAC", "L2_LEFTOVERS")

    def setUp(self):
        super().setUp()
        self.file.write_text(VALUELESS)

    def test_what_the_dialogs_show_for_them(self):
        forms = {name: self.unchanged_form(name) for name in self.PROFILES}
        self.assertEqual([(form["svi_enabled"], form["vrr_enabled"]) for form in forms.values()],
                         [(True, False), (True, True), (True, False), (True, False), (False, False)])
        self.assertEqual(forms["GW_EMPTY_VIP"]["gateway_ip"], "192.0.2.1/26")
        self.assertEqual((forms["VIP_EMPTY_PAIR"]["even_ip"], forms["VIP_EMPTY_PAIR"]["odd_ip"]), ("", ""))
        self.assertEqual(forms["SVI_EMPTY_IP"]["gateway_ip"], "")

    def test_an_untouched_save_leaves_them_as_they_are_written(self):
        for name in self.PROFILES:
            with self.subTest(profile=name):
                self.file.write_text(VALUELESS)
                self.assert_ok(self.post(self.unchanged_form(name)))
                self.assertEqual(self.file.read_text(), resaved(VALUELESS))

    def test_another_field_can_change_next_to_them(self):
        self.assert_ok(self.post(self.unchanged_form("L2_LEFTOVERS"), description="renamed"))
        self.assertEqual(self.entry("L2_LEFTOVERS"), {
            "description": "renamed", "l2vni": 100240, "vrf": None, "ip": None, "ipv6": False,
            "vrr_vmac": "44:38:39:ff:02:40"})
        self.assert_ok(self.post(self.unchanged_form("GW_EMPTY_VIP"), gateway_ip="192.0.2.2/26"))
        self.assertEqual(self.entry("GW_EMPTY_VIP"), {
            "description": "single gateway", "ip": "192.0.2.2/26", "vrr_vip": None, "vrf": "lab"})

    def test_an_l2_vlan_with_a_valueless_ip_is_not_held_back_for_its_dhcp_entry(self):
        # nothing is taken from it, so there is nothing to refuse
        (self.host_vars / "sw1.yaml").write_text(
            "vlan_templates:\n  - L2_LEFTOVERS\ndhcp_relay:\n  - vrf: lab\n    interfaces: [vlan240]\n")
        self.assert_ok(self.post(self.unchanged_form("L2_LEFTOVERS")))
        self.assertEqual(self.file.read_text(), resaved(VALUELESS))

    def test_unticking_vrr_still_removes_the_vrr_keys(self):
        form = self.unchanged_form("VIP_EMPTY_PAIR")
        for key in ("vrr_vip", "even_ip", "odd_ip"):
            del form[key]
        self.assert_ok(self.post(form, vrr_enabled=False, gateway_ip="192.0.2.66/26"))
        self.assertEqual(self.entry("VIP_EMPTY_PAIR"), {"ip": "192.0.2.66/26", "vrf": "lab"})

    def test_unticking_the_svi_still_removes_every_l3_key(self):
        self.assert_ok(self.post(self.unchanged_form("GW_EMPTY_VIP"), svi_enabled=False, vrr_enabled=False))
        self.assertEqual(self.entry("GW_EMPTY_VIP"), {"description": "single gateway"})
        self.assertEqual(anchors(self.file.read_text())["# NOTE-END"], "END:")


MERGED = """\
vlan_profiles:
  BASE:
    vlans:
      300: &svi
        l2vni: 100300
        vrf: lab
        ip: 192.0.2.129/26
  MERGED_ONLY:
    vlans:
      301:
        <<: *svi
  MERGED_PLUS:
    vlans:
      302:
        <<: *svi
        l2vni: 100302
  ALIASED:
    vlans:
      303: *svi
"""


class MergedEntryTest(UpdateVlanTestBase):
    """An anchored VLAN entry is shared with the VLANs that merge it: ruamel
    (0.19) fails on a key that is taken from it, so a save without a change
    neither adds nor removes one."""

    def setUp(self):
        super().setUp()
        self.file.write_text(MERGED)

    def test_an_untouched_save_writes_nothing(self):
        for name in ("BASE", "MERGED_ONLY", "MERGED_PLUS", "ALIASED"):
            with self.subTest(profile=name):
                self.file.write_text(MERGED)
                form = self.unchanged_form(name)
                self.assertEqual((form["description"], form["vrf"], form["gateway_ip"]), ("", "lab", "192.0.2.129/26"))
                self.assert_ok(self.post(form))
                self.assertEqual(self.file.read_text(), resaved(MERGED))

    def test_a_description_typed_for_the_base_is_stored(self):
        self.assert_ok(self.post(self.unchanged_form("BASE"), description="shared"))
        self.assertEqual(self.entry("BASE")["description"], "shared")
        self.assertEqual(self.entry("MERGED_ONLY")["description"], "shared")
        # emptied again, it stays as an empty key: the VLANs that merge the
        # entry would lose it with the key
        self.assert_ok(self.post(self.unchanged_form("BASE"), description=""))
        self.assertEqual(self.entry("BASE")["description"], "")

    def test_an_emptied_description_of_a_merging_entry_hides_the_one_it_merges(self):
        self.file.write_text(MERGED.replace("        vrf: lab\n", "        vrf: lab\n        description: shared\n"))
        self.assert_ok(self.post(self.unchanged_form("MERGED_PLUS"), description=""))
        self.assertEqual(self.entry("MERGED_PLUS")["description"], "")
        self.assertEqual(self.entry("BASE")["description"], "shared")


class RenameTest(UpdateVlanTestBase):
    def rename(self, old, new):
        return self.post(self.unchanged_form(old), profile_name=new)

    def test_a_renamed_profile_keeps_its_place_and_its_comments(self):
        result = self.rename("PAIR_AND_SINGLE", "PAIR_RENAMED")
        self.assert_ok(result)
        self.assertIs(result["renamed"], True)
        self.assertEqual(list(self.profiles()), [n.replace("PAIR_AND_SINGLE", "PAIR_RENAMED") for n in PROFILE_NAMES])
        found = anchors(self.file.read_text())
        self.assertEqual(found["# NOTE-BOTH first line"], "PAIR_RENAMED:")
        self.assertEqual(found["# NOTE-BOTH second line"], "PAIR_RENAMED:")
        self.assertEqual(found["# NOTE-GATEWAY"], "SINGLE_GW:")
        self.assertEqual(self.file.read_text(),
                         resaved(VLAN_PROFILES).replace("PAIR_AND_SINGLE:", "PAIR_RENAMED:"))

    def test_the_comment_that_ends_the_key_line_stays_on_it(self):
        self.assert_ok(self.rename("STANDALONE_VRR", "STANDALONE_GW"))
        self.assertEqual(list(self.profiles())[0], "STANDALONE_GW")
        found = anchors(self.file.read_text())
        self.assertRegex(found["# NOTE-STANDALONE"], r"^STANDALONE_GW: +# one switch, no pair$")
        self.assertEqual(found["# NOTE-BOTH first line"], "PAIR_AND_SINGLE:")

    def test_the_last_profile_keeps_its_place(self):
        self.assert_ok(self.rename("NULL_DESC", "LAST_ONE"))
        self.assertEqual(list(self.profiles()), PROFILE_NAMES[:-1] + ["LAST_ONE"])

    def test_renaming_back_gives_the_file_an_unchanged_save_gives(self):
        self.assert_ok(self.rename("PAIR_AND_SINGLE", "PAIR_RENAMED"))
        self.assert_ok(self.rename("PAIR_RENAMED", "PAIR_AND_SINGLE"))
        self.assertEqual(self.file.read_text(), resaved(VLAN_PROFILES))

    def test_a_multi_vlan_profile_keeps_its_place_as_well(self):
        # such a profile posts no VLAN ID and can only be renamed
        result = self.post({"original_name": "TWO_VLANS", "profile_name": "TWO_RENAMED", "vlan_id": None})
        self.assert_ok(result)
        self.assertIs(result["rename_only"], True)
        self.assertEqual(list(self.profiles()), [n.replace("TWO_VLANS", "TWO_RENAMED") for n in PROFILE_NAMES])
        found = anchors(self.file.read_text())
        self.assertEqual(found["# NOTE-TWO"], "TWO_RENAMED:")
        self.assertEqual(found["# NOTE-NODESC"], "NO_DESC_SVI:")

    def test_the_devices_follow_the_new_name(self):
        leaf = self.host_vars / "leaf1.yaml"
        leaf.write_text("vlan_templates:\n  - SINGLE_GW\n  - PAIR_AND_SINGLE\n")
        result = self.rename("PAIR_AND_SINGLE", "PAIR_RENAMED")
        self.assert_ok(result)
        self.assertEqual(result["updated_hosts"], ["leaf1"])
        self.assertEqual(pyyaml.safe_load(leaf.read_text()), {"vlan_templates": ["SINGLE_GW", "PAIR_RENAMED"]})

    def test_a_name_that_is_taken_is_still_refused(self):
        before = self.file.read_bytes()
        result = self.rename("PAIR_AND_SINGLE", "SINGLE_GW")
        self.assertEqual(result, {"success": False, "error": "VLAN profile SINGLE_GW already exists"})
        self.assertEqual(self.file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
