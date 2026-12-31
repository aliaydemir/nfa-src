#!/usr/bin/env python3
"""Create VRF (create-vrf-bulk, create-vrf) and the profile list of its dialog.

A new VRF is refused before anything is written when its name is one Cumulus
Linux owns, its L3VNI breaks the one-VRF-one-L3VNI rule anywhere in the
inventory, its L3VNI VLAN is not a VLAN id, or its BGP profile is not defined.
The L3VNI VLAN goes to the host-level top-level vxlan_int mapping, which is the
only place roles/nvue_yaml renders it from, and stays on the VRF as well for
the pages that show it. A host-level mapping hides the group-level one as a
whole, so the write keeps what the device renders for its other VRFs, or is
refused when NFA cannot tell that, and only VRFs the device has count as
users of a VLAN.

The actions' Python is taken verbatim from html/fabric-api.sh, through the
harness of test_fabric_api_integrity.py.
"""

from __future__ import annotations

import os
import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

from test_fabric_api_integrity import _heredoc_body, run_action


CREATE_VRF_BULK_BODY = _heredoc_body("create_vrf_bulk() {")
CREATE_VRF_BODY = _heredoc_body("create_vrf() {")
GET_BGP_PROFILES_BODY = _heredoc_body("get_bgp_profiles() {", opener="python3 << 'PYTHON'\n")

LEAF1 = """\
    bgp:
      asn: 65001
    vrfs:
      default: {}
      red:
        l3vni: 10001
        lo: '{{ lo_ip }}'
    # transit VLAN of each VRF
    vxlan_int:
      red: 4001
"""
LEAF2 = """\
    vrfs:
      default: {}
"""
LEAF3 = """\
    vrfs:
      default: {}
      blue:
        l3vni: 10003
"""
BGP_PROFILES = """\
    bgp_profiles:
      OVERLAY_T:
        ipv4_unicast_af:
          redistribute_connected_routes: true
"""
VLAN_PROFILES = """\
    vlan_profiles: {}
    vxlan_int:
      blue: 3001
      ghost: 3002
"""
VLAN_ERROR = "Invalid VXLAN Interface VLAN (must be 1-4094)"


class _Inventory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        self.group_all.mkdir(parents=True)
        for name, text in (("leaf1", LEAF1), ("leaf2", LEAF2), ("leaf3", LEAF3)):
            (self.host_vars / f"{name}.yaml").write_text(textwrap.dedent(text))
        (self.group_all / "bgp_profiles.yaml").write_text(textwrap.dedent(BGP_PROFILES))
        (self.group_all / "vlan_profiles.yaml").write_text(textwrap.dedent(VLAN_PROFILES))

    def files(self):
        root = self.ansible_dir / "inventory"
        return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}

    def host(self, name):
        return YAML(typ="safe").load((self.host_vars / f"{name}.yaml").read_text())

    def bulk(self, **post):
        data = {"devices": ["leaf2"], "vrf_name": "green", "l3vni": 10002, "bgp_profile": "OVERLAY_T"}
        data.update(post)
        return run_action(CREATE_VRF_BULK_BODY, data, self.ansible_dir)

    def single(self, **post):
        data = {"device": "leaf2", "vrf_name": "green", "l3vni": 10002, "bgp_profile": "OVERLAY_T"}
        data.update(post)
        return run_action(CREATE_VRF_BODY, data, self.ansible_dir)

    def assert_refused(self, result, before, error=None):
        """The request failed and no inventory file changed."""
        self.assertIs(result.get("success"), False, result)
        if error is not None:
            self.assertIn(error, result["error"])
        self.assertEqual(self.files(), before)


class CreateVrfBulkL3vniTest(_Inventory):
    def test_l3vni_of_another_vrf_is_refused_on_any_device(self):
        before = self.files()
        for post in ({"devices": ["leaf2"]}, {"devices": ["leaf1"]}, {"l3vni": "10001"}):
            with self.subTest(post=post):
                result = self.bulk(**{"l3vni": 10001, **post})
                self.assert_refused(result, before, "L3VNI 10001 is already used by VRF red on leaf1")
                self.assertIn("each VRF needs its own L3VNI", result["error"])

    def test_l3vni_of_a_vrf_in_group_vars_is_refused(self):
        group = self.ansible_dir / "inventory" / "group_vars" / "leaf"
        group.mkdir()
        (group / "vrfs.yaml").write_text("vrfs:\n  amber:\n    l3vni: 10050\n")
        before = self.files()
        # The stem ("vrfs") would read like a device that does not exist
        self.assert_refused(self.bulk(l3vni=10050), before,
                            "L3VNI 10050 is already used by VRF amber on group_vars/leaf/vrfs.yaml;")
        self.assert_refused(self.bulk(vrf_name="amber", l3vni=10051), before,
                            "VRF amber already exists with L3VNI 10050 on group_vars/leaf/vrfs.yaml;")

    def test_file_with_ansible_tags_is_still_checked(self):
        # The plain safe loader rejects a file with !vault or !unsafe as a
        # whole, which would hide the VRFs next to the tagged value
        tagged = ('snmp_community: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  6162636465\n',
                  'motd: !unsafe "{{ not a template }}"\n',
                  'extra: !site\n  key: [1, 2]\n')
        for extra in tagged:
            with self.subTest(extra=extra):
                (self.host_vars / "leaf1.yaml").write_text(textwrap.dedent(LEAF1) + extra)
                before = self.files()
                self.assert_refused(self.bulk(l3vni=10001), before,
                                    "L3VNI 10001 is already used by VRF red on leaf1")
                self.assert_refused(self.bulk(vrf_name="red", l3vni=10009), before,
                                    "VRF red already exists with L3VNI 10001 on leaf1")
                self.assert_refused(self.single(l3vni=10001), before,
                                    "L3VNI 10001 is already used by VRF red on leaf1")

    def test_file_that_cannot_be_read_refuses_the_create(self):
        # Its VRFs are unknown, so the L3VNI cannot be shown to be free
        (self.host_vars / "leaf3.yaml").write_text("vrfs: [unclosed\n")
        before = self.files()
        for result in (self.bulk(), self.single()):
            self.assert_refused(result, before)
            self.assertEqual(result["error"], "Cannot check that L3VNI 10002 is free: host_vars/leaf3.yaml "
                                              "could not be read as YAML; fix the file first")

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_a_closed_vault_holds_up_no_vrf(self):
        # As ansible-vault create makes it: for its owner alone
        for name in ("group_vars/all/vault.yml", "host_vars/leaf1/vault.yml"):
            vault = self.ansible_dir / "inventory" / name
            vault.parent.mkdir(exist_ok=True)
            vault.write_text("$ANSIBLE_VAULT;1.1;AES256\n6162\n")
            vault.chmod(0)
        for result in (self.bulk(devices=["leaf2"]), self.single(device="leaf2", vrf_name="amber", l3vni=10004)):
            self.assertIs(result["success"], True, result)
            self.assertRegex(result["warning"], r"^NFA may not read group_vars/all/vault.yml, host_vars/leaf1/vault.yml\. "
                                                r"Look whether L3VNI 1000[24] stands there\.$")

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_a_closed_file_of_a_device_refuses_the_create(self):
        # This one has VRFs as a rule
        (self.host_vars / "leaf3.yaml").write_text("vrfs: {}\n")
        (self.host_vars / "leaf3.yaml").chmod(0)
        for result in (self.bulk(), self.single()):
            self.assertEqual((result["success"], result["error"]), (False, "Cannot check that L3VNI 10002 is free: "
                             "the web server may not read host_vars/leaf3.yaml. Give it read access first"))

    def test_existing_vrf_name_with_another_l3vni_is_refused(self):
        before = self.files()
        result = self.bulk(vrf_name="red", l3vni=10009)
        self.assert_refused(result, before, "VRF red already exists with L3VNI 10001 on leaf1")
        self.assertIn("use that L3VNI, or assign the existing VRF to the device instead", result["error"])

    def test_existing_vrf_with_the_same_l3vni_is_skipped_where_present(self):
        result = self.bulk(devices=["leaf1", "leaf2"], vrf_name="red", l3vni=10001)
        self.assertIs(result["success"], True, result)
        self.assertEqual(result["devices_list"], ["leaf2"])
        self.assertEqual(result["devices_skipped"], ["leaf1"])
        self.assertEqual(result["devices_created"], 1)
        self.assertIn("VRF already existed (skipped) on: leaf1", result["warning"])

    def test_many_devices_are_summarised(self):
        for index in range(7):
            (self.host_vars / f"spine{index}.yaml").write_text("vrfs:\n  wide:\n    l3vni: 10070\n")
        result = self.bulk(l3vni=10070)
        self.assertIn("by VRF wide on spine0, spine1, spine2, spine3, spine4 (+2 more);", result["error"])


class NumbersOfServerVlansTest(_Inventory):
    def test_vlan_and_vni_of_servers_are_refused(self):
        """A VRF with VLAN 101 of the servers, or with the L2VNI of a VLAN as its L3VNI, was "created successfully"."""
        (self.group_all / "vlan_profiles.yaml").write_text("vlan_profiles:\n  SERVERS:\n    vlans:\n      101: {l2vni: 10201}\nvxlan_int: {blue: 3001}\n")
        before = self.files()
        for create in (self.bulk, self.single):
            self.assert_refused(create(vxlan_int=101), before, "VLAN 101 is a VLAN for servers (profile SERVERS); the L3VNI of a VRF needs a VLAN of its own")
            self.assert_refused(create(l3vni=10201), before, "VNI 10201 is the L2VNI of VLAN 101; pick another L3VNI")
        self.assertTrue(self.single(vxlan_int=3010)["success"])

    def test_a_name_that_is_too_long_for_linux_is_refused(self):
        before = self.files()
        for create in (self.bulk, self.single):
            self.assert_refused(create(vrf_name="TENANT-PRODUCTION-01"), before, "VRF name 'TENANT-PRODUCTION-01' has 20 characters; Linux takes 15 at most")
        self.assertTrue(self.single(vrf_name="T" * 15)["success"])

    def test_the_name_of_another_interface_is_refused(self):
        """A VRF is an interface on the switch: "VRF created" for swp1, and the switch cannot have both."""
        before = self.files()
        for name in ("swp1", "eth0", "lo", "br_default", "peerlink", "vlan4001_l3", "vxlan48", ".", ".."):
            for create in (self.bulk, self.single):
                self.assert_refused(create(vrf_name=name), before, f"VRF name '{name}' is the name of another interface of the switch")
        for number, name in enumerate(("SWP1", "vlans", "lo-blue"), 1):
            self.assertTrue(self.single(vrf_name=name, l3vni=104090 + number)["success"], name)

    def test_the_name_of_a_bond_of_the_device_is_refused(self):
        """A bond has a name of its own choice, in the file of the device or in that of its group."""
        for place, text in ((self.host_vars / "leaf2.yaml", LEAF2 + "    bonds:\n      hv-01: {bond_members: [swp5]}\n"),
                            (self.group_all / "bonds.yaml", "bonds:\n  hv-01: {bond_members: [swp5]}\n")):
            place.write_text(textwrap.dedent(text))
            before = self.files()
            for create in (self.bulk, self.single):
                with self.subTest(place=place.name, create=create.__name__):
                    self.assert_refused(create(vrf_name="hv-01"), before, "leaf2 has an interface with the name hv-01 already; choose another name for the VRF")
            place.write_text(textwrap.dedent(LEAF2) if place.name == "leaf2.yaml" else "bonds: '{{ bonds_of_hall_3 }}'\n")
        self.assertTrue(self.single(vrf_name="hv-01")["success"])


class CreateVrfBulkNameAndProfileTest(_Inventory):
    def test_built_in_vrf_names_are_refused(self):
        before = self.files()
        for name in ("mgmt", "default"):
            with self.subTest(name=name):
                result = self.bulk(vrf_name=name, l3vni=10077)
                self.assert_refused(result, before)
                self.assertEqual(
                    result["error"],
                    f"VRF name '{name}' is reserved (built-in Cumulus Linux VRF); choose another name")

    def test_a_name_that_only_starts_like_a_built_in_one_is_accepted(self):
        result = self.bulk(vrf_name="mgmt-a")
        self.assertIs(result["success"], True, result)
        self.assertIn("mgmt-a", self.host("leaf2")["vrfs"])

    def test_undefined_profile_is_refused(self):
        before = self.files()
        result = self.bulk(bgp_profile="NOPE")
        self.assert_refused(result, before)
        self.assertEqual(result["error"], "BGP profile 'NOPE' is not defined in bgp_profiles.yaml")

    def test_no_profile_creates_the_vrf_without_a_bgp_block(self):
        result = self.bulk(bgp_profile=None)
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.host("leaf2")["vrfs"]["green"], {"l3vni": 10002, "lo": "{{ lo_ip }}"})

    def test_without_a_profiles_file_the_profile_can_stand_in_another_group_file(self):
        (self.group_all / "bgp_profiles.yaml").unlink()
        before = self.files()
        self.assert_refused(self.bulk(bgp_profile="NOPE"), before, "BGP profile 'NOPE' is not defined: this project has no BGP profiles yet.")
        (self.group_all / "site.yaml").write_text("bgp_profiles: \"{{ profiles_of_the_site }}\"\n")
        result = self.bulk(bgp_profile="NOPE")
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.host("leaf2")["vrfs"]["green"]["bgp"], {"bgp_profile": "NOPE"})

    def test_response_and_vrf_entry_keep_their_shape(self):
        result = self.bulk(devices=["leaf1"])
        self.assertEqual(result, {"success": True, "vrf_name": "green", "devices_created": 1,
                                  "devices_list": ["leaf1"], "devices_skipped": []})
        self.assertEqual(self.host("leaf1")["vrfs"]["green"],
                         {"l3vni": 10002, "lo": "{{ lo_ip }}",
                          "bgp": {"asn": 65001, "bgp_profile": "OVERLAY_T"}})

    def test_route_leaking_still_picks_and_updates_the_profiles(self):
        (self.group_all / "bgp_profiles.yaml").write_text(textwrap.dedent("""\
            bgp_profiles:
              TENANT:
                ipv4_unicast_af:
                  route_import:
                    from_vrf: [shared]
              SHARED:
                ipv4_unicast_af:
                  route_import:
                    from_vrf: [red]
        """))
        result = self.bulk(bgp_profile=None, leaking_enabled=True, leak_from_vrf="shared")
        self.assertIs(result["success"], True, result)
        self.assertEqual((result["leaking_configured"], result["tenant_profile"], result["shared_profile"]),
                         (True, "TENANT", "SHARED"))
        self.assertEqual(self.host("leaf2")["vrfs"]["green"]["bgp"], {"bgp_profile": "TENANT"})
        profiles = YAML(typ="safe").load((self.group_all / "bgp_profiles.yaml").read_text())["bgp_profiles"]
        self.assertEqual(profiles["SHARED"]["ipv4_unicast_af"]["route_import"]["from_vrf"], ["red", "green"])


class CreateVrfBulkVlanTest(_Inventory):
    def test_vlan_must_be_a_vlan_id(self):
        before = self.files()
        for value in ("abc", 0, 4095, True, "vlan4002"):
            with self.subTest(value=value):
                result = self.bulk(vxlan_int=value)
                self.assert_refused(result, before)
                self.assertEqual(result["error"], VLAN_ERROR)

    def test_no_vlan_leaves_the_mapping_alone(self):
        vlan_profiles = (self.group_all / "vlan_profiles.yaml").read_bytes()
        for index, post in enumerate(({"vxlan_int": None}, {"vxlan_int": ""}, {})):
            with self.subTest(post=post):
                name = f"green{index}"
                result = self.bulk(vrf_name=name, l3vni=10010 + index, **post)
                self.assertIs(result["success"], True, result)
                host = self.host("leaf2")
                self.assertNotIn("vxlan_int", host)
                self.assertNotIn("vxlan_int", host["vrfs"][name])
        self.assertEqual((self.group_all / "vlan_profiles.yaml").read_bytes(), vlan_profiles)

    def test_vlan_is_written_where_the_role_reads_it_and_kept_on_the_vrf(self):
        result = self.bulk(vxlan_int=4002)
        self.assertIs(result["success"], True, result)
        host = self.host("leaf2")
        self.assertEqual(host["vxlan_int"], {"green": 4002})
        self.assertEqual(host["vrfs"]["green"]["vxlan_int"], 4002)

    def test_vlan_given_as_text_is_stored_as_a_number(self):
        self.assertIs(self.bulk(vxlan_int="4002")["success"], True)
        host = self.host("leaf2")
        self.assertIs(type(host["vxlan_int"]["green"]), int)
        self.assertEqual((host["vxlan_int"]["green"], host["vrfs"]["green"]["vxlan_int"]), (4002, 4002))

    def test_vlan_joins_an_existing_host_mapping(self):
        self.assertIs(self.bulk(devices=["leaf1"], vxlan_int=4002)["success"], True)
        self.assertEqual(self.host("leaf1")["vxlan_int"], {"red": 4001, "green": 4002})
        self.assertIn("# transit VLAN of each VRF", (self.host_vars / "leaf1.yaml").read_text())

    def test_new_host_mapping_keeps_the_group_entries_the_device_renders(self):
        # A host-level vxlan_int hides the group-level one as a whole, so the
        # VLAN of blue would stop rendering on leaf3 without its entry
        vlan_profiles = (self.group_all / "vlan_profiles.yaml").read_bytes()
        self.assertIs(self.bulk(devices=["leaf3"], vxlan_int=4002)["success"], True)
        self.assertEqual(self.host("leaf3")["vxlan_int"], {"blue": 3001, "green": 4002})
        self.assertEqual((self.group_all / "vlan_profiles.yaml").read_bytes(), vlan_profiles)

    def test_empty_host_mapping_is_not_filled_from_the_group(self):
        # "vxlan_int:" on the host already hides the group mapping
        (self.host_vars / "leaf3.yaml").write_text(textwrap.dedent(LEAF3) + "vxlan_int:\n")
        self.assertIs(self.bulk(devices=["leaf3"], vxlan_int=4002)["success"], True)
        self.assertEqual(self.host("leaf3")["vxlan_int"], {"green": 4002})

    def test_vlan_of_another_vrf_fails_that_device_only(self):
        leaf1 = (self.host_vars / "leaf1.yaml").read_bytes()
        result = self.bulk(devices=["leaf1", "leaf2"], vxlan_int=4001)
        self.assertIs(result["success"], True, result)
        self.assertEqual(result["devices_list"], ["leaf2"])
        self.assertEqual(result["device_errors"], {"leaf1": "VLAN 4001 is already the L3VNI VLAN of VRF red"})
        self.assertEqual((self.host_vars / "leaf1.yaml").read_bytes(), leaf1)
        self.assertEqual(self.host("leaf2")["vxlan_int"], {"green": 4001})

    def test_vlan_of_a_group_entry_the_device_renders_is_a_clash(self):
        before = self.files()
        result = self.bulk(devices=["leaf3"], vxlan_int=3001)
        self.assert_refused(result, before, "leaf3: VLAN 3001 is already the L3VNI VLAN of VRF blue")

    def test_leftover_entry_of_the_same_vrf_is_replaced(self):
        (self.host_vars / "leaf2.yaml").write_text(textwrap.dedent(LEAF2) + "vxlan_int:\n  green: 3999\n")
        self.assertIs(self.bulk(vxlan_int=4002)["success"], True)
        self.assertEqual(self.host("leaf2")["vxlan_int"], {"green": 4002})

    def test_unreadable_group_mapping_stops_before_any_write(self):
        (self.group_all / "vlan_profiles.yaml").write_text("vxlan_int: [unclosed\n")
        before = self.files()
        self.assert_refused(self.bulk(vxlan_int=4002), before,
                            "group_vars/all/vlan_profiles.yaml could not be read as YAML")

    def test_entry_of_a_vrf_the_device_no_longer_has_is_no_clash(self):
        # Delete and unassign leave vxlan_int.<vrf> behind; the role renders
        # the mapping only for the VRFs in vrfs
        (self.host_vars / "leaf2.yaml").write_text(textwrap.dedent(LEAF2) + "vxlan_int:\n  gone: 4002\n  kept: 4003\n")
        result = self.bulk(devices=["leaf1", "leaf2"], vxlan_int=4002)
        self.assertIs(result["success"], True, result)
        self.assertEqual(result["devices_list"], ["leaf1", "leaf2"])
        self.assertNotIn("device_errors", result)
        # the stale entry with the same VLAN is dropped, another one is kept
        self.assertEqual(self.host("leaf2")["vxlan_int"], {"kept": 4003, "green": 4002})

    def test_no_vlan_does_not_revive_an_entry_left_by_an_earlier_vrf(self):
        (self.host_vars / "leaf2.yaml").write_text(textwrap.dedent(LEAF2) + "vxlan_int:\n  green: 3999\n  kept: 4003\n")
        self.assertIs(self.bulk()["success"], True)
        host = self.host("leaf2")
        self.assertEqual(host["vxlan_int"], {"kept": 4003})
        self.assertNotIn("vxlan_int", host["vrfs"]["green"])

    def test_no_vlan_copies_the_group_entry_to_a_host_with_its_own_mapping(self):
        # leaf1 has its own mapping and never sees the group one; leaf2
        # inherits it. One request must render the same VLAN on both.
        vlan_profiles = (self.group_all / "vlan_profiles.yaml").read_bytes()
        result = self.bulk(devices=["leaf1", "leaf2"], vrf_name="ghost", l3vni=10020)
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.host("leaf1")["vxlan_int"], {"red": 4001, "ghost": 3002})
        self.assertNotIn("vxlan_int", self.host("leaf1")["vrfs"]["ghost"])
        self.assertNotIn("vxlan_int", self.host("leaf2"))
        self.assertEqual((self.group_all / "vlan_profiles.yaml").read_bytes(), vlan_profiles)

    def test_group_entry_that_clashes_on_a_host_with_its_own_mapping_fails_that_device(self):
        (self.host_vars / "leaf1.yaml").write_text(textwrap.dedent(LEAF1).replace("red: 4001", "red: 3002"))
        leaf1 = (self.host_vars / "leaf1.yaml").read_bytes()
        result = self.bulk(devices=["leaf1", "leaf2"], vrf_name="ghost", l3vni=10020)
        self.assertEqual(result["devices_list"], ["leaf2"])
        self.assertEqual(result["device_errors"], {
            "leaf1": "VLAN 3002 of the group vxlan_int mapping is already the L3VNI VLAN of VRF red"})
        self.assertEqual((self.host_vars / "leaf1.yaml").read_bytes(), leaf1)


class CreateVrfBulkGroupMappingTest(_Inventory):
    """The group-level vxlan_int can sit in any group_vars file."""

    def move_mapping(self, target, text="vxlan_int:\n  blue: 3001\n  ghost: 3002\n"):
        (self.group_all / "vlan_profiles.yaml").write_text("vlan_profiles: {}\n")
        path = self.ansible_dir / "inventory" / "group_vars" / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_mapping_in_another_file_of_group_all_is_carried_over(self):
        for target in ("all/vxlan.yml", "all.yaml"):
            with self.subTest(target=target):
                (self.host_vars / "leaf3.yaml").write_text(textwrap.dedent(LEAF3))
                self.move_mapping(target)
                self.assertIs(self.bulk(devices=["leaf3"], vxlan_int=4002)["success"], True)
                self.assertEqual(self.host("leaf3")["vxlan_int"], {"blue": 3001, "green": 4002})
                (self.ansible_dir / "inventory" / "group_vars" / target).unlink()

    def test_mapping_of_one_group_only_is_not_guessed(self):
        # NFA does not know whether leaf3 is in that group: writing a host
        # mapping without blue could drop its VLAN, with it could add one
        self.move_mapping("leaf/vxlan.yaml")
        before = self.files()
        result = self.bulk(devices=["leaf3"], vxlan_int=4002)
        self.assert_refused(result, before, "leaf3: Cannot tell which L3VNI VLAN VRF blue has on this device: ")
        self.assertIn("create the VRF without a VLAN", result["error"])
        self.assert_refused(self.single(device="leaf3", vxlan_int=4002), before,
                            "Cannot tell which L3VNI VLAN VRF blue has on this device: ")
        # a device with none of the mapped VRFs has nothing to lose
        self.assertIs(self.bulk(devices=["leaf2"], vxlan_int=4002)["success"], True)
        self.assertEqual(self.host("leaf2")["vxlan_int"], {"green": 4002})
        # and without a VLAN nothing is pinned, so nothing is refused
        self.assertIs(self.bulk(devices=["leaf3"], vrf_name="plain", l3vni=10030)["success"], True)
        self.assertNotIn("vxlan_int", self.host("leaf3"))

    def test_mappings_that_disagree_are_not_guessed(self):
        group = self.ansible_dir / "inventory" / "group_vars" / "leaf"
        group.mkdir()
        (group / "vxlan.yaml").write_text("vxlan_int:\n  blue: 3999\n")
        before = self.files()
        self.assert_refused(self.bulk(devices=["leaf3"], vxlan_int=4002), before,
                            "leaf3: Cannot tell which L3VNI VLAN VRF blue has on this device: ")

    def test_mappings_that_agree_are_carried_over(self):
        group = self.ansible_dir / "inventory" / "group_vars" / "leaf"
        group.mkdir()
        (group / "vxlan.yaml").write_text("vxlan_int:\n  blue: 3001\n  other: 3005\n")
        self.assertIs(self.bulk(devices=["leaf3"], vxlan_int=4002)["success"], True)
        self.assertEqual(self.host("leaf3")["vxlan_int"], {"blue": 3001, "green": 4002})


class CreateVrfSingleDeviceTest(_Inventory):
    """create-vrf applies the same checks and the same write for one device."""

    def test_built_in_vrf_names_are_refused(self):
        before = self.files()
        for name in ("mgmt", "default"):
            with self.subTest(name=name):
                result = self.single(device="leaf3", vrf_name=name, l3vni=10077)
                self.assert_refused(result, before)
                self.assertEqual(
                    result["error"],
                    f"VRF name '{name}' is reserved (built-in Cumulus Linux VRF); choose another name")

    def test_l3vni_conflicts_are_refused(self):
        before = self.files()
        self.assert_refused(self.single(l3vni=10001), before,
                            "L3VNI 10001 is already used by VRF red on leaf1")
        self.assert_refused(self.single(vrf_name="red", l3vni=10009), before,
                            "VRF red already exists with L3VNI 10001 on leaf1")

    def test_vlan_must_be_a_vlan_id(self):
        before = self.files()
        for value in ("abc", 0, 4095, True):
            with self.subTest(value=value):
                result = self.single(vxlan_int=value)
                self.assert_refused(result, before)
                self.assertEqual(result["error"], VLAN_ERROR)

    def test_undefined_profile_is_refused(self):
        before = self.files()
        result = self.single(bgp_profile="NOPE")
        self.assert_refused(result, before)
        self.assertEqual(result["error"], "BGP profile 'NOPE' is not defined in bgp_profiles.yaml")

    def test_vlan_is_written_where_the_role_reads_it_and_kept_on_the_vrf(self):
        result = self.single(device="leaf3", vxlan_int="4002")
        self.assertEqual(result, {"success": True, "vrf_name": "green"})
        host = self.host("leaf3")
        self.assertEqual(host["vxlan_int"], {"blue": 3001, "green": 4002})
        self.assertEqual(host["vrfs"]["green"],
                         {"l3vni": 10002, "lo": "{{ lo_ip }}", "vxlan_int": 4002,
                          "bgp": {"bgp_profile": "OVERLAY_T"}})

    def test_no_vlan_leaves_the_mapping_alone(self):
        self.assertIs(self.single()["success"], True)
        host = self.host("leaf2")
        self.assertNotIn("vxlan_int", host)
        self.assertNotIn("vxlan_int", host["vrfs"]["green"])

    def test_vlan_of_another_vrf_is_refused(self):
        before = self.files()
        result = self.single(device="leaf1", vxlan_int=4001)
        self.assert_refused(result, before)
        self.assertEqual(result["error"], "VLAN 4001 is already the L3VNI VLAN of VRF red")

    def test_entries_left_by_earlier_vrfs_neither_clash_nor_come_back(self):
        (self.host_vars / "leaf2.yaml").write_text(textwrap.dedent(LEAF2) + "vxlan_int:\n  gone: 4002\n  green: 3999\n")
        self.assertIs(self.single(vrf_name="teal", l3vni=10040, vxlan_int=4002)["success"], True)
        self.assertEqual(self.host("leaf2")["vxlan_int"], {"green": 3999, "teal": 4002})
        self.assertIs(self.single()["success"], True)
        self.assertEqual(self.host("leaf2")["vxlan_int"], {"teal": 4002})

    def test_no_vlan_copies_the_group_entry_to_a_host_with_its_own_mapping(self):
        self.assertIs(self.single(device="leaf1", vrf_name="ghost", l3vni=10020)["success"], True)
        self.assertEqual(self.host("leaf1")["vxlan_int"], {"red": 4001, "ghost": 3002})


class BgpProfileDropdownTest(unittest.TestCase):
    """get-bgp-profiles: 'profiles' feeds the Create VRF dropdowns."""

    NAMES = ["VxLAN_UNDERLAY_LEAF", "POD_VxLAN_UNDERLAY_LEAF", "MGMT_VxLAN_UNDERLAY_SPINE",
             "POD_LAB_UNDERLAY_LEAF", "my_underlay_x", "OVERLAY_LEAF", "POD_OVERLAY_LEAF",
             "DEFAULT_PROFILE_LEAF", "65001"]

    def test_every_underlay_profile_is_left_out_of_the_dropdown_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            group_all = Path(tmp) / "inventory" / "group_vars" / "all"
            group_all.mkdir(parents=True)
            (group_all / "bgp_profiles.yaml").write_text(
                "bgp_profiles:\n" + "".join(f"  {name}: {{}}\n" for name in self.NAMES))
            result = run_action(GET_BGP_PROFILES_BODY, {}, tmp)
        self.assertIs(result["success"], True, result)
        self.assertEqual([p["name"] for p in result["profiles"]],
                         ["DEFAULT_PROFILE_LEAF", "OVERLAY_LEAF", "POD_OVERLAY_LEAF"])
        self.assertEqual(sorted(result["bgp_profiles"]), sorted(self.NAMES))
        self.assertEqual(result["infra_vrfs"], ["default"])


if __name__ == "__main__":
    unittest.main()
