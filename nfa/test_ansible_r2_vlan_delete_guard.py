#!/usr/bin/env python3
"""delete-vlan refuses while a device that carries the profile still uses its VLAN.

Deleting a VLAN profile takes it out of the vlan_templates of every device.
A device whose access ports (whatever their port profile is called) or DHCP
entries still name a VLAN that only this profile defines on it would keep
naming a VLAN / SVI its bridge no longer has: the rule of unassign-vlan, for
every device the delete cascades to. A refusal names the devices and writes
nothing.

The delete also takes the profile out of a group_vars vlan_templates list.
NFA does not resolve group membership, so a device without a vlan_templates
list of its own is judged as a possible member of such a group.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_ansible_references_guards import (  # noqa: E402
    VLAN_PROFILES, GuardTestBase, _heredoc_body, run_action)

DELETE_VLAN_BODY = _heredoc_body("delete_vlan() {")

# The fixture of the guard tests: SERVERS is an access profile on VLAN 20,
# TRUNK_10_20 a trunk that allows it
ON_SERVERS = "vlan_templates:\n  - VLAN_20\ninterfaces:\n  swp1:\n    sw_port_profile: SERVERS\n"


class DeleteVlanTest(GuardTestBase):
    def delete(self, profile="VLAN_20"):
        return run_action(DELETE_VLAN_BODY, {"profile_name": profile}, self.ansible_dir)

    def test_custom_named_access_profile_blocks_on_every_device(self):
        self.host("leaf1.yaml", ON_SERVERS + "bonds:\n  bond1:\n    sw_port_profile: SERVERS\n")
        self.host("leaf2.yaml", ON_SERVERS)
        self.host("leaf3.yaml", "vlan_templates:\n  - VLAN_20\ninterfaces:\n  swp2:\n    sw_port_profile: TRUNK_10_20\n")
        before = self.inventory_bytes()
        self.assertEqual(self.delete(), {
            "success": False,
            "error": "Cannot delete VLAN profile VLAN_20: 2 device(s) would lose a VLAN they still use: "
                     "leaf1 (2 access port(s): swp1, bond1); leaf2 (1 access port(s): swp1). "
                     "Move the ports to another port profile first.",
            "references": [
                {"device": "leaf1", "ports": [{"vlan": 20, "port": "swp1", "profile": "SERVERS"},
                                              {"vlan": 20, "port": "bond1", "profile": "SERVERS"}], "services": []},
                {"device": "leaf2", "ports": [{"vlan": 20, "port": "swp1", "profile": "SERVERS"}], "services": []},
            ],
        })
        self.assertEqual(self.inventory_bytes(), before)

    def test_dhcp_entry_blocks(self):
        self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_20\ndhcp_relay:\n  - vrf: RED\n    interfaces: [vlan20]\n")
        before = self.inventory_bytes()
        result = self.delete()
        self.assertEqual(
            result["error"],
            "Cannot delete VLAN profile VLAN_20: 1 device(s) would lose a VLAN they still use: "
            "leaf1 (dhcp_relay[0] (vlan20)). Take the SVI out of the DHCP entries first.")
        self.assertEqual(result["references"],
                         [{"device": "leaf1", "ports": [], "services": ["dhcp_relay[0] (vlan20)"]}])
        self.assertEqual(self.inventory_bytes(), before)

    def test_a_dhcp_entry_of_the_group_blocks(self):
        (self.host_vars.parent / "inventory.ini").write_text("[leaf]\nleaf1\n")
        (self.host_vars.parent / "group_vars/leaf.yaml").write_text("dhcp_relay:\n  - vrf: RED\n    interfaces: [vlan20]\n")
        self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_20\n")
        self.assertIn("leaf1 (dhcp_relay[0] (vlan20)). Take the SVI out of the DHCP entries first.", self.delete()["error"])

    def test_devices_without_a_file_of_their_own(self):
        """A folder host_vars/<device>/, or everything from the group: the VLAN was deleted under the port."""
        inventory = self.host_vars.parent
        (inventory / "inventory.ini").write_text("[leaf]\nleaf1\nleaf2\n[spine]\nspine1\n")
        ports = "interfaces:\n  swp1:\n    sw_port_profile: SERVERS\n"
        for folder, group, named in ((ON_SERVERS, "bgp_asn: 65001\n", ["leaf1 (1 access port(s): swp1)"]),
                                     ("bgp_asn: 65001\n", ON_SERVERS, [f"leaf{n} (via group_vars/leaf.yaml; 1 access port(s): swp1 in group_vars/leaf.yaml)" for n in (1, 2)]),
                                     (ports, "vlan_templates: [VLAN_20]\n", ["leaf1 (via group_vars/leaf.yaml; 1 access port(s): swp1)"])):
            with self.subTest(named):
                (inventory / "group_vars/leaf.yaml").write_text(group)
                (self.host_vars / "leaf1").mkdir(exist_ok=True)
                (self.host_vars / "leaf1/main.yml").write_text(folder)
                before = self.inventory_bytes()
                self.assertEqual(self.delete()["error"], f"Cannot delete VLAN profile VLAN_20: {len(named)} device(s) would lose a VLAN they still use: "
                                                         f"{'; '.join(named)}. Move the ports to another port profile first.")
                self.assertEqual(self.inventory_bytes(), before)

    def test_a_device_with_a_broken_file_is_not_judged_by_its_group(self):
        """It can have a list of its own, which nobody can read here."""
        (self.host_vars.parent / "inventory.ini").write_text("[leaf]\nleaf1\n")
        (self.host_vars.parent / "group_vars/leaf.yaml").write_text(ON_SERVERS)
        self.host("leaf1.yaml", "vlan_templates: [VLAN_10\n")
        self.assertTrue(self.delete()["success"])

    def test_a_group_that_the_device_is_not_in_does_not_block(self):
        (self.host_vars.parent / "inventory.ini").write_text("[leaf]\nleaf1\n[spine]\nspine1\n")
        (self.host_vars.parent / "group_vars/spine.yaml").write_text("interfaces:\n  swp1:\n    sw_port_profile: SERVERS\n")
        self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_20\n")
        self.assertTrue(self.delete()["success"])

    def test_ports_and_dhcp_entries_are_both_named(self):
        self.host("leaf1.yaml", ON_SERVERS)
        self.host("leaf2.yml", "vlan_templates:\n  - VLAN_20\ndhcp_server:\n  - interface: vlan20\n")
        before = self.inventory_bytes()
        self.assertEqual(
            self.delete()["error"],
            "Cannot delete VLAN profile VLAN_20: 2 device(s) would lose a VLAN they still use: "
            "leaf1 (1 access port(s): swp1); leaf2 (dhcp_server[0] (vlan20)). "
            "Move the ports to another port profile and take the SVI out of the DHCP entries first.")
        self.assertEqual(self.inventory_bytes(), before)

    def test_long_device_list_is_shortened_in_the_message(self):
        for number in range(1, 8):
            self.host(f"leaf{number}.yaml", ON_SERVERS)
        result = self.delete()
        self.assertEqual(
            result["error"],
            "Cannot delete VLAN profile VLAN_20: 7 device(s) would lose a VLAN they still use: "
            + "; ".join(f"leaf{number} (1 access port(s): swp1)" for number in range(1, 6))
            + " and 2 more. Move the ports to another port profile first.")
        self.assertEqual([ref["device"] for ref in result["references"]], [f"leaf{number}" for number in range(1, 8)])

    def test_profile_listed_twice_still_blocks(self):
        # every occurrence leaves with the delete, so the second one keeps nothing alive
        self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_20\n  - VLAN_20\ninterfaces:\n  swp1:\n"
                                "    sw_port_profile: SERVERS\n")
        before = self.inventory_bytes()
        self.assertFalse(self.delete()["success"])
        self.assertEqual(self.inventory_bytes(), before)

    def test_delete_that_leaves_nothing_behind_is_allowed(self):
        cases = {
            "trunk port only":
                "vlan_templates:\n  - VLAN_20\ninterfaces:\n  swp2:\n    sw_port_profile: TRUNK_10_20\n",
            "VLAN still defined by vlan_unique":
                "vlan_templates:\n  - VLAN_20\nvlan_unique:\n  g:\n    vlans:\n      20: {}\n"
                "interfaces:\n  swp1:\n    sw_port_profile: SERVERS\n",
            "VLAN still defined by another assigned profile":
                "vlan_templates:\n  - VLAN_20\n  - VLAN_20_B\ninterfaces:\n  swp1:\n    sw_port_profile: SERVERS\n",
            "device uses the VLAN but does not carry the profile":
                "vlan_templates:\n  - VLAN_10\ninterfaces:\n  swp1:\n    sw_port_profile: SERVERS\n",
            "DHCP entry of another VLAN":
                "vlan_templates:\n  - VLAN_20\ndhcp_relay:\n  - vrf: RED\n    interfaces: [vlan10]\n",
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                (self.group_all / "vlan_profiles.yaml").write_text(VLAN_PROFILES)
                leaf = self.host("leaf1.yaml", text)
                result = self.delete()
                self.assertTrue(result["success"], result)
                self.assertNotIn("VLAN_20", self.load(leaf).get("vlan_templates") or [])
                self.assertNotIn("VLAN_20", self.load(self.group_all / "vlan_profiles.yaml")["vlan_profiles"])

    def test_a_broken_host_file_blocks_only_what_it_names(self):
        self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_20\n")
        broken = self.host("broken.yaml", "vlan_templates: [VLAN_20\n")
        before = self.inventory_bytes()
        self.assertEqual(self.delete(), {
            "success": False,
            "error": "VLAN profile VLAN_20 was not deleted. It stands in a file that is no valid YAML, and may be in use there: "
                     "host_vars/broken.yaml (line 2). Correct it in Fabric Editor first."})
        self.assertEqual(self.inventory_bytes(), before)
        broken.write_text("vlan_templates: [VLAN_10\n")
        self.assertTrue(self.delete()["success"])

    def test_access_vlan_profile_in_use_is_kept_and_does_not_block(self):
        # A port on the ACCESS_VLAN_<id> profile, on a device without the VLAN
        # profile, does not depend on the VLAN profile: a refusal would leave
        # a VLAN profile that no page can remove. What the port needs is its
        # port profile, so that one is kept and the reply says so.
        port_file = self.group_all / "sw_port_profiles.yaml"
        port_file.write_text(port_file.read_text() + "  ACCESS_VLAN_20:\n    description: servers\n"
                             "    sw_port_mode: access\n    access_vlan: 20\n    stp_bpduguard: true\n")
        leaf = self.host("leaf1.yaml", "vlan_templates:\n  - VLAN_10\ninterfaces:\n  swp1:\n"
                                       "    sw_port_profile: ACCESS_VLAN_20\n")
        before = port_file.read_bytes(), leaf.read_bytes()
        result = self.delete()
        self.assertIs(result["success"], True, result)
        self.assertIs(result["port_profile_deleted"], False)
        self.assertEqual(result["port_profiles_kept"],
                         [{"profile": "ACCESS_VLAN_20", "reason": "it is still used by 1 port(s)"}])
        self.assertNotIn("VLAN_20", self.load(self.group_all / "vlan_profiles.yaml")["vlan_profiles"])
        self.assertEqual((port_file.read_bytes(), leaf.read_bytes()), before)

    def group(self, name, text):
        path = self.ansible_dir / "inventory" / "group_vars" / name
        path.write_text(text)
        return path

    def test_device_that_may_take_the_profile_from_a_group_file_blocks(self):
        self.group("leaf.yaml", "vlan_templates:\n  - VLAN_20\n")
        self.host("leaf1.yaml", "interfaces:\n  swp1:\n    sw_port_profile: SERVERS\n"
                                "dhcp_relay:\n  - vrf: RED\n    interfaces: [vlan20]\n")
        self.host("leaf2.yaml", ON_SERVERS)
        before = self.inventory_bytes()
        self.assertEqual(self.delete(), {
            "success": False,
            "error": "Cannot delete VLAN profile VLAN_20: 2 device(s) would lose a VLAN they still use: "
                     "leaf1 (via group_vars/leaf.yaml; 1 access port(s): swp1; dhcp_relay[0] (vlan20)); "
                     "leaf2 (1 access port(s): swp1). "
                     "Move the ports to another port profile and take the SVI out of the DHCP entries first.",
            "references": [
                {"device": "leaf1", "ports": [{"vlan": 20, "port": "swp1", "profile": "SERVERS"}],
                 "services": ["dhcp_relay[0] (vlan20)"], "group_files": ["group_vars/leaf.yaml"]},
                {"device": "leaf2", "ports": [{"vlan": 20, "port": "swp1", "profile": "SERVERS"}], "services": []},
            ],
        })
        self.assertEqual(self.inventory_bytes(), before)

    def test_group_file_does_not_block_what_it_cannot_take_away(self):
        port = "interfaces:\n  swp1:\n    sw_port_profile: SERVERS\n"
        cases = {
            "device has a list of its own":
                ("vlan_templates:\n  - VLAN_20\n", "vlan_templates:\n  - VLAN_10\n" + port),
            "device has an empty list of its own":
                ("vlan_templates:\n  - VLAN_20\n", "vlan_templates: []\n" + port),
            "VLAN still defined by vlan_unique":
                ("vlan_templates:\n  - VLAN_20\n", "vlan_unique:\n  g:\n    vlans:\n      20: {}\n" + port),
            "VLAN still defined by another profile of the group list":
                ("vlan_templates:\n  - VLAN_20\n  - VLAN_20_B\n", port),
            "trunk port only":
                ("vlan_templates:\n  - VLAN_20\n", "interfaces:\n  swp2:\n    sw_port_profile: TRUNK_10_20\n"),
            "group list without the profile":
                ("vlan_templates:\n  - VLAN_10\n", port),
        }
        for name, (group_text, host_text) in cases.items():
            with self.subTest(case=name):
                (self.group_all / "vlan_profiles.yaml").write_text(VLAN_PROFILES)
                group = self.group("leaf.yml", group_text)
                self.host("leaf1.yaml", host_text)
                result = self.delete()
                self.assertTrue(result["success"], result)
                # the cascade into the group file is unchanged
                self.assertNotIn("VLAN_20", self.load(group)["vlan_templates"])
                self.assertEqual(result["updated_hosts"],
                                 ["group_vars/leaf.yml"] if "VLAN_20" in group_text else [])

    def test_unknown_profile_keeps_its_error(self):
        self.host("leaf1.yaml", ON_SERVERS)
        self.assertEqual(self.delete("VLAN_99"), {"success": False, "error": "VLAN profile VLAN_99 not found"})


if __name__ == "__main__":
    unittest.main()
