#!/usr/bin/env python3
"""What a device has from group_vars stays, and it counts.

A list or mapping in host_vars replaces that of a group as a whole. The first VRF that a page
gave to a leaf with the VRFs of its group left it with that one alone: after Generate the
underlay was gone, and the answer was "VRF NEW created". The same with VLANs, ports, bonds
and relays. What the groups set was also read from *.yaml only, and for every device of the
inventory, whatever group it is in.
"""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fabric_api_integrity as functions  # noqa: E402
import test_ansible_config_interface_edit as cases  # noqa: E402

INVENTORY = """\
[dc1]
dc1-leaf[01:02]
[dc2]
dc2-leaf01 ansible_host=192.0.2.21
[leafs:children]
dc1
dc2
"""
GROUP = {
    "dc1/vrfs.yaml": "vrfs:\n  default: {bgp: {bgp_profile: UNDERLAY}}\n  BLUE: {l3vni: 104001}\nvxlan_int: {BLUE: 4001, RED: 4002}\n",
    "dc1/vlans.yaml": "vlan_templates: [WEB, SPARE]\n",
    "dc1/ports.yaml": ("interfaces:\n  swp1: {sw_port_profile: ACCESS_WEB}\n  swp2: {}\nbonds:\n  bond1: {bond_members: [swp2]}\n"
                       "dhcp_relay:\n  - {vrf: BLUE, interfaces: [vlan101], servers: [10.0.0.1], upstream: [vlan4001_l3]}\n"),
}
VLANS = """\
vlan_profiles:
  WEB:
    vlans:
      101: {description: web, l2vni: 100101, vrf: BLUE, vrr_vip: 10.1.0.1/24, even_ip: 10.1.0.2/24, odd_ip: 10.1.0.3/24}
    vrr: {state: true}
  SPARE: {vlans: {102: {l2vni: 100102}}}
  STORAGE: {vlans: {4001: {l2vni: 14001}}}
  BACKUP: {vlans: {4002: {l2vni: 14002}}}
"""
PORTS = "sw_port_profiles:\n  ACCESS_WEB: {sw_port_mode: access, access_vlan: 101}\n  ACCESS_SPARE: {sw_port_mode: access, access_vlan: 102}\n"
_body, _case = functions._heredoc_body, cases._heredoc_body
CREATE_VRF, CREATE_VRFS, ASSIGN_VRFS = _body("create_vrf() {"), _body("create_vrf_bulk() {"), _body("assign_vrfs() {")
ASSIGN_VLANS, UNASSIGN_VLAN, UPDATE_VLAN = _body("assign_vlans() {"), _body("unassign_vlan() {"), _body("update_vlan() {")
DELETE_VLAN = _body("delete_vlan() {")
INHERITED = _body("get_inherited() {")
UPDATE_PORT, CREATE_BOND, SAVE_RELAY = cases.UPDATE_INTERFACE_BODY, _case("    create-bond)"), _case('    "save-dhcp-relay")')


class GroupsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inventory = self.root / "inventory"
        for name, text in dict({"inventory.ini": INVENTORY, "group_vars/all/vlan_profiles.yaml": VLANS, "group_vars/all/sw_port_profiles.yaml": PORTS,
                                "group_vars/all/bgp_profiles.yaml": "bgp_profiles: {UNDERLAY: {}}\n",
                                "host_vars/dc1-leaf01.yaml": "vrr_ip: even\n", "host_vars/dc1-leaf02.yaml": "vrr_ip: odd\n",
                                "host_vars/dc2-leaf01.yaml": "vrr_ip: even\nvrfs:\n  GREEN: {l3vni: 104003}\n"},
                               **{"group_vars/" + name: text for name, text in GROUP.items()}).items():
            self.put(name, text)

    def put(self, name, text):
        path = self.inventory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def host(self, name):
        return yaml.safe_load((self.inventory / f"host_vars/{name}.yaml").read_text())

    def ask(self, body, **post):
        return functions.run_action(body, post, self.root)

    def test_the_first_entry_of_its_own_does_not_hide_those_of_the_group(self):
        vrf = {"vrf_name": "NEW", "l3vni": 104050, "vxlan_int": 3050, "bgp_profile": ""}
        relay = {"vrf": "NEW", "interfaces": ["vlan102"], "servers": ["10.0.0.1"], "upstream": ["vlan3050_l3"], "giaddr": ""}
        port = {"interface_name": "swp7", "previous_bond": "", "description": "new"}
        for body, post, key, file, gone in (
                (CREATE_VRF, vrf, "vrfs", "vrfs", "default, BLUE"),
                (ASSIGN_VRFS, {"vrfs": ["GREEN"]}, "vrfs", "vrfs", "default, BLUE"),
                (ASSIGN_VLANS, {"vlans": ["BACKUP"]}, "vlan_templates", "vlans", "WEB, SPARE"),
                (CREATE_BOND, {"bond_name": "bond7", "profile": "ACCESS_SPARE"}, "bonds", "ports", "bond1"),
                (UPDATE_PORT, dict(port, interface_type="l2", profile="ACCESS_SPARE"), "interfaces", "ports", "swp1, swp2"),
                (UPDATE_PORT, dict(port, interface_type="l3", ip="192.0.2.1/31", vrf=""), "interfaces", "ports", "swp1, swp2"),
                (UPDATE_PORT, dict(port, interface_type="bond-member", target_bond="bond7"), "bonds", "ports", "bond1"),
                (SAVE_RELAY, relay, "dhcp_relay", "ports", "BLUE")):
            with self.subTest(key, **post):
                before = {path: path.read_text() for path in self.inventory.rglob("*.yaml")}
                refused = self.ask(body, device="dc1-leaf01", **post)
                self.assertIs(refused.get("success"), False, refused)
                self.assertIn(f"dc1-leaf01 has its {key} from group_vars/dc1/{file}.yaml. {key} in its own file would replace that as a whole, "
                              f"and {gone} would be gone from the device.", refused["error"])
                self.assertIn(f"copy {key} from there to host_vars/dc1-leaf01 first", refused["error"])
                self.assertEqual({path: path.read_text() for path in self.inventory.rglob("*.yaml")}, before)
                # The groups of this one set none
                given = self.ask(body, device="dc2-leaf01", **post)
                self.assertIs(given.get("success"), True, given)
                self.assertIn(key, self.host("dc2-leaf01"))
                self.put("host_vars/dc2-leaf01.yaml", before[self.inventory / "host_vars/dc2-leaf01.yaml"])

    def test_a_list_that_ansible_computes(self):
        self.put("group_vars/dc1/vlans.yaml", "vlan_templates: \"{{ ['WEB'] if inventory_hostname in groups['dc1'] else [] }}\"\n")
        refused = self.ask(ASSIGN_VLANS, device="dc1-leaf01", vlans=["SPARE"])
        self.assertIn("vlan_templates in its own file would replace that as a whole. Add it to group_vars/dc1/vlans.yaml", refused["error"])

    def test_of_several_devices_the_others_get_the_vrf(self):
        answer = self.ask(CREATE_VRFS, devices=["dc1-leaf01", "dc2-leaf01"], vrf_name="NEW", l3vni=104050, vxlan_int=3050, bgp_profile="")
        self.assertEqual(answer["devices_list"], ["dc2-leaf01"], answer)
        self.assertIn("dc1-leaf01 has its vrfs from group_vars/dc1/vrfs.yaml", answer["device_errors"]["dc1-leaf01"])
        self.assertEqual((list(self.host("dc2-leaf01")["vrfs"]), self.host("dc1-leaf01")), (["GREEN", "NEW"], {"vrr_ip": "even"}))

    def test_a_device_with_an_own_list_gets_the_entry(self):
        self.put("host_vars/dc1-leaf01.yaml", "vrr_ip: even\nvlan_templates: [WEB]\nvrfs: {BLUE: {l3vni: 104001}}\n")
        self.assertIs(self.ask(ASSIGN_VLANS, device="dc1-leaf01", vlans=["SPARE"]).get("success"), True)
        self.assertIs(self.ask(CREATE_VRF, device="dc1-leaf01", vrf_name="NEW", l3vni=104050, vxlan_int=3050).get("success"), True)
        self.assertEqual((self.host("dc1-leaf01")["vlan_templates"], list(self.host("dc1-leaf01")["vrfs"])), (["WEB", "SPARE"], ["BLUE", "NEW"]))
        # Its first vxlan_int takes along what the group has for the VRFs of the device
        self.assertEqual(self.host("dc1-leaf01")["vxlan_int"], {"BLUE": 4001, "NEW": 3050})

    def test_a_group_file_of_any_kind(self):
        """Ansible reads .yml, .json and a file without an extension as well: "BLUE is not defined on dc1-leaf01"."""
        for name, text in (("dc1", GROUP["dc1/vrfs.yaml"]), ("dc1.json", json.dumps(yaml.safe_load(GROUP["dc1/vrfs.yaml"]))), ("dc1.yml", GROUP["dc1/vrfs.yaml"])):
            with self.subTest(name):
                for old in (self.inventory / "group_vars/dc1").glob("*"):
                    old.unlink()
                if (self.inventory / "group_vars/dc1").is_dir():
                    (self.inventory / "group_vars/dc1").rmdir()
                self.put("group_vars/" + name, text)
                self.put("host_vars/dc1-leaf01.yaml", "vrr_ip: even\nvlan_templates: []\n")
                given = self.ask(ASSIGN_VLANS, device="dc1-leaf01", vlans=["WEB"])
                self.assertIs(given.get("success"), True, given)
                refused = self.ask(CREATE_VRF, device="dc1-leaf01", vrf_name="NEW", l3vni=104050, vxlan_int=3050)
                self.assertIn(f"has its vrfs from group_vars/{name}.", refused["error"])
                (self.inventory / "group_vars" / name).unlink()

    def test_the_vlan_that_a_group_gives_a_vrf(self):
        """RED was deleted, its VLAN given to servers, and RED created again with the field for the VLAN left empty."""
        self.put("host_vars/dc1-leaf01.yaml", "vrr_ip: even\nvlan_templates: [BACKUP]\nvrfs: {BLUE: {l3vni: 104001}}\n")
        for body, target in ((CREATE_VRF, {"device": "dc1-leaf01"}), (CREATE_VRFS, {"devices": ["dc1-leaf01"], "bgp_profile": ""})):
            refused = self.ask(body, vrf_name="RED", l3vni=104002, vxlan_int="", **target)
            self.assertIn("VLAN 4002 is a VLAN for servers (profile BACKUP); the L3VNI of a VRF needs a VLAN of its own. "
                          "It comes from vxlan_int in group_vars; enter another one", refused["error"])

    def test_an_edit_of_a_vlan_reaches_the_devices_of_the_group(self):
        """The VLAN list and the VRFs are those of the group: saved without a word, with "0 devices"."""
        web = {"original_name": "WEB", "profile_name": "WEB", "vlan_id": 101, "description": "web", "l2vni": 100101, "svi_enabled": True, "vrr_enabled": True,
               "vrf": "BLUE", "vrr_vip": "10.1.0.1/24", "even_ip": "10.1.0.2/24", "odd_ip": "10.1.0.3/24", "vrr_vmac": "", "gateway_ip": ""}
        self.assertEqual(self.ask(UPDATE_VLAN, **dict(web, description="shop"))["devices"], ["dc1-leaf01", "dc1-leaf02"])
        # Its relay in VRF BLUE uses the SVI
        refused = self.ask(UPDATE_VLAN, **dict(web, vrf="GREEN"))
        self.assertIn("interface vlan101 is still used by dc1-leaf01 (via group_vars/dc1/vlans.yaml) dhcp_relay[0] (vlan101); dc1-leaf02", refused["error"])
        self.put("group_vars/dc1/ports.yaml", GROUP["dc1/ports.yaml"].partition("dhcp_relay:")[0])
        refused = self.ask(UPDATE_VLAN, **dict(web, vrf="GREEN"))
        self.assertIn("uses VRF GREEN, which is not defined on dc1-leaf01; assign the VRF to the device first; "
                      "VLAN 101 (profile WEB) uses VRF GREEN, which is not defined on dc1-leaf02", refused["error"])
        # Without an INI inventory nobody knows which devices are in the group
        (self.inventory / "inventory.ini").unlink()
        self.put("host_vars/dc1-leaf01.yaml", "vrr_ip: even\nvrfs: {BLUE: {l3vni: 104001}}\n")
        saved = self.ask(UPDATE_VLAN, **dict(web, vrf="GREEN"))
        self.assertEqual((saved.get("success"), saved["devices"]), (True, []), saved)
        self.assertIn("group_vars/dc1/vlans.yaml gives this VLAN to its group. If the device is in it: VLAN 101 (profile WEB) uses VRF GREEN", saved["warning"])

    def test_a_vlan_that_a_port_of_the_group_needs_stays(self):
        self.put("host_vars/dc1-leaf01.yaml", "vrr_ip: even\nvlan_templates: [WEB, SPARE]\n")
        refused = self.ask(UNASSIGN_VLAN, device="dc1-leaf01", vlan="WEB")
        self.assertIn("VLAN 101 would no longer exist on this device but is still used by 1 access port(s): swp1", refused["error"])
        self.assertIs(self.ask(UNASSIGN_VLAN, device="dc1-leaf01", vlan="SPARE")["success"], True)

    def test_the_inventory_says_which_devices_there_are(self):
        # A device of the range dc1-leaf[01:02] without a file of its own has the port of its group
        (self.inventory / "host_vars/dc1-leaf02.yaml").unlink()
        self.assertIn("dc1-leaf02 (via group_vars/dc1/vlans.yaml; ", self.ask(DELETE_VLAN, profile_name="WEB")["error"])
        # A folder where somebody keeps the files of old switches is no device
        kept = "vlan_templates: [SPARE]\ninterfaces: {swp1: {sw_port_profile: ACCESS_SPARE}}\n"
        self.put("host_vars/archive/dc9-leaf01.yaml", kept)
        self.assertIs(self.ask(DELETE_VLAN, profile_name="SPARE")["success"], True)
        # Where the inventory cannot be read, it can be one
        self.put("group_vars/all/vlan_profiles.yaml", VLANS)
        self.put("host_vars/archive/dc9-leaf01.yaml", kept)
        (self.inventory / "inventory.ini").unlink()
        self.assertIn("archive (1 access port(s): swp1)", self.ask(DELETE_VLAN, profile_name="SPARE")["error"])

    def test_a_device_of_a_second_inventory_file_may_be_in_every_group(self):
        """inventory = inventory/ in ansible.cfg makes Ansible read each file there; NFA reads inventory.ini."""
        self.put("borders.ini", "[dc1]\nborder01\n")
        self.put("host_vars/border01.yaml", "vrr_ip: even\n")
        refused = self.ask(CREATE_BOND, device="border01", bond_name="bond7")
        self.assertIn("border01 may have its bonds from group_vars/dc1/ports.yaml.", refused["error"])
        self.assertIn("border01 (via group_vars/dc1/vlans.yaml; ", self.ask(DELETE_VLAN, profile_name="WEB")["error"])

    def test_a_device_of_a_second_inventory_file_with_a_folder_of_its_own(self):
        """It was no device any more: the VLAN of its port could be deleted, and VLAN Report did not list it."""
        kept = "vlan_templates: [SPARE]\ninterfaces: {swp1: {sw_port_profile: ACCESS_SPARE}}\n"
        for name, text in (("borders.yml", "border:\n  hosts:\n    border-01: {ansible_host: 192.0.2.31}\n"), ("borders", "[border]\nborder-01 ansible_host=192.0.2.31\n"),
                           ("borders", "[border]\nborder-[01:02]\n"), ("borders", "[border]\nborder-01:2222\n"), ("borders.json", '{"border": {"hosts": {"border-01": {}}}}')):
            for files in ("border-01/main.yml", "border-01"):
                with self.subTest(text, host_vars=files):
                    self.put(name, text)
                    self.put("host_vars/" + files, kept)
                    self.put("host_vars/archive/dc9-leaf01.yaml", kept)     # stands nowhere
                    self.assertIn("1 device(s) would lose a VLAN they still use: border-01 (1 access port(s): swp1)", self.ask(DELETE_VLAN, profile_name="SPARE")["error"])
                    for path in (self.inventory / name, self.inventory / "host_vars" / files):
                        path.unlink()
                    if "/" in files:
                        (self.inventory / "host_vars/border-01").rmdir()
        self.assertIs(self.ask(DELETE_VLAN, profile_name="SPARE")["success"], True)

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_the_vlans_of_the_l3vnis_cannot_be_read(self):
        """vlan_profiles.yaml is no vault. A new VRF gave the leaf a vxlan_int of its own, and its other VRFs lost their VLANs."""
        self.put("group_vars/all/vlan_profiles.yaml", VLANS + "vxlan_int: {GREEN: 4003}\n")
        self.put("host_vars/dc1-leaf02.yaml", "vrfs: {RED: {l3vni: 104002, bgp: {bgp_profile: UNDERLAY}}}\nvxlan_int: {RED: 4002}\n")
        before = (self.inventory / "host_vars/dc2-leaf01.yaml").read_text()
        closed = self.inventory / "group_vars/all/vlan_profiles.yaml"
        self.put("group_vars/all/vault.yml", "secret: x\n")
        (self.inventory / "group_vars/all/vault.yml").chmod(0)      # a vault holds up nothing
        new = {"vrf_name": "WHITE", "l3vni": 104009, "vxlan_int": "4009", "bgp_profile": "UNDERLAY"}
        for mode in (0, 0o644):
            closed.chmod(mode)
            for title, answer in (("create", lambda: self.ask(CREATE_VRFS, devices=["dc2-leaf01"], **new)), ("assign", lambda: self.ask(ASSIGN_VRFS, device="dc2-leaf01", vrfs=["RED"]))):
                with self.subTest(title, mode=mode):
                    self.put("host_vars/dc2-leaf01.yaml", before)
                    said = answer()
                    self.assertIs(said["success"], bool(mode), said)
                    if not mode:
                        self.assertIn("group_vars/all/vlan_profiles.yaml", said.get("error") or str(said))
                        self.assertEqual((self.inventory / "host_vars/dc2-leaf01.yaml").read_text(), before)

    def test_the_page_of_a_device_names_what_a_group_gives_it(self):
        """It said "No VLANs assigned to this device" for a leaf with the VLANs of its group."""
        def shown(device):
            with mock.patch.dict(os.environ, DEVICE_HOSTNAME=device):
                answer = self.ask(INHERITED)
            self.assertIs(answer["success"], True, answer)
            return answer["inherited"]
        vlans = {"names": ["WEB", "SPARE"], "text": "", "file": "group_vars/dc1/vlans.yaml", "sure": True}
        ports = {"names": ["swp1", "swp2"], "text": "", "file": "group_vars/dc1/ports.yaml", "sure": True}
        vrfs = dict(vlans, names=["default", "BLUE"], file="group_vars/dc1/vrfs.yaml")
        self.assertEqual(shown("dc1-leaf01"), {"vlan_templates": vlans, "interfaces": ports, "bonds": dict(ports, names=["bond1"]),
                                               "vrfs": vrfs, "dhcp_relay": dict(ports, names=["BLUE"])})
        # A relay without a VRF is one of the default VRF
        self.put("group_vars/dc2/relay.yaml", "dhcp_relay:\n  - interfaces: [vlan101]\n")
        self.assertEqual(shown("dc2-leaf01")["dhcp_relay"]["names"], ["default"])
        (self.inventory / "group_vars/dc2/relay.yaml").unlink()
        self.assertEqual(shown("dc2-leaf01"), {})
        # Its own list goes before that of the group, an empty one as well, in whatever file it is
        self.put("host_vars/dc1-leaf01.yaml", "vlan_templates: [BACKUP]\nbonds: {}\nvrfs:\ndhcp_relay: []\n")
        self.assertEqual(shown("dc1-leaf01"), {"interfaces": ports})
        self.put("host_vars/dc1-leaf02.yaml", "vrr_ip: [\n")
        self.assertEqual(set(shown("dc1-leaf02")), {"vlan_templates", "interfaces", "bonds", "vrfs", "dhcp_relay"})
        (self.inventory / "host_vars/dc1-leaf02.yaml").unlink()
        self.put("host_vars/dc1-leaf02/ports.yml", "interfaces: {swp9: {}}\n")
        self.assertEqual(set(shown("dc1-leaf02")), {"vlan_templates", "bonds", "vrfs", "dhcp_relay"})
        self.put("group_vars/dc1/vlans.yaml", "vlan_templates: \"{{ dc1_vlans }}\"\n")
        self.assertEqual(shown("dc1-leaf02")["vlan_templates"], dict(vlans, names=[], text="{{ dc1_vlans }}"))
        # Without an INI inventory nobody knows the groups of a device
        (self.inventory / "inventory.ini").unlink()
        self.assertEqual({entry["sure"] for entry in shown("dc2-leaf01").values()}, {False})
        with mock.patch.dict(os.environ, DEVICE_HOSTNAME="../x"):
            self.assertIs(self.ask(INHERITED)["success"], False)

    def test_which_group_wins(self):
        """As Ansible: a child over its parent, a higher ansible_group_priority over the last by name, the device over all."""
        given = lambda: {name: value[0] for name, value in self.inherited("dc1-leaf01").items() if name == "who"}.get("who")
        self.put("group_vars/leafs.yaml", "who: leafs\n")
        self.assertEqual(given(), "leafs")
        self.put("group_vars/dc1/who.yaml", "who: dc1\n")
        self.assertEqual(given(), "dc1")
        self.put("inventory.ini", INVENTORY + "[aaa]\ndc1-leaf01\n[zzz]\ndc1-leaf01:22\n[fabric:children]\naaa\ndc1\nzzz\n")
        for name in ("aaa", "zzz"):
            self.put(f"group_vars/{name}.yml", f"who: {name}\n")
        self.assertEqual(given(), "zzz")
        self.put("inventory.ini", (self.inventory / "inventory.ini").read_text() + "[aaa:vars]\nansible_group_priority=5\n")
        self.assertEqual(given(), "aaa")
        self.assertEqual({sure for _value, _file, sure in self.inherited("dc1-leaf01").values()}, {True})

    def inherited(self, device):
        names = {}
        exec(functions._bash_single_quoted_var("NFA_MODE_FLOOR_DEF") + "\n" + functions._bash_single_quoted_var("NFA_VALIDATORS_DEF")
             + "\n" + functions._bash_single_quoted_var("NFA_REF_SCAN_DEF"), names)
        return names["_inherited_vars"](str(self.inventory), device)


if __name__ == "__main__":
    unittest.main()
