#!/usr/bin/env python3
"""VRF report (get-vrf-report): the L3VNI VLAN is resolved per device.

roles/nvue_yaml renders the L3VNI VLAN of a VRF from the top-level vxlan_int
mapping, for a non-default VRF that has an l3vni. A host that carries its own
vxlan_int (even an empty one) uses it instead of the group-level mapping,
which any group_vars file can carry. The report resolves the value the same
way for every device, falls back to the per-VRF key vrfs.<vrf>.vxlan_int, and
returns value -> devices so the page can show how far a value reaches. The
role does not render the per-VRF key, so next to a mapping the devices that
have only that key are named as well.

The action's Python is taken verbatim from html/fabric-api.sh, through the
harness of test_fabric_api_integrity.py.
"""

from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path

from test_fabric_api_integrity import GET_VRF_REPORT_BODY, run_action


VLAN_PROFILES = """\
    vxlan_int:
      GRP: 3100
      default: 9
      nol3: 7
"""
HOSTS = {
    "leaf1.yaml": """\
        vxlan_int:
          oob: 4060
        vrfs:
          default: {}
          oob:
            l3vni: 60000
          GRP:
            l3vni: 43100
    """,
    "leaf2.yaml": """\
        vrfs:
          default: {}
          oob:
            l3vni: 60000
          GRP:
            l3vni: 43100
          nol3: {}
    """,
    "leaf3.yml": """\
        vrfs:
          default: {}
          legacy:
            l3vni: 5000
            vxlan_int: 4001
            bgp:
              bgp_profile: LEGACY_T
    """,
    "leaf4.yaml": """\
        vxlan_int:
          oob: 4061
        vrfs:
          oob:
            l3vni: 60000
    """,
    "leaf5.yaml": """\
        vxlan_int:
        vrfs:
          GRP:
            l3vni: 43100
    """,
    "spine1.yaml": """\
        vrfs:
          default: {}
    """,
}


class _Inventory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        self.group_all.mkdir(parents=True)

    def report(self):
        result = run_action(GET_VRF_REPORT_BODY, {}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        return result


class VrfReportVxlanIntTest(_Inventory):
    def setUp(self):
        super().setUp()
        for name, text in HOSTS.items():
            (self.host_vars / name).write_text(textwrap.dedent(text))
        (self.group_all / "vlan_profiles.yaml").write_text(textwrap.dedent(VLAN_PROFILES))

    def test_value_is_resolved_per_device_the_way_the_role_renders_it(self):
        result = self.report()
        vrfs = result["vrfs"]
        self.assertNotIn("parse_errors", result)
        self.assertEqual(result["device_count"], 6)

        # two host-level values, none on leaf2 (GRP mapping has no oob entry)
        self.assertIsNone(vrfs["oob"]["vxlan_int"])
        self.assertEqual(vrfs["oob"]["vxlan_int_devices"], {"4060": ["leaf1"], "4061": ["leaf4"]})
        self.assertEqual(sorted(vrfs["oob"]["devices"]), ["leaf1", "leaf2", "leaf4"])

        # the group value reaches leaf2 only: leaf1 has its own mapping and
        # the empty vxlan_int of leaf5 hides the group mapping as well
        self.assertEqual(vrfs["GRP"]["vxlan_int"], 3100)
        self.assertEqual(vrfs["GRP"]["vxlan_int_devices"], {"3100": ["leaf2"]})

        # per-VRF key of an inventory that has no mapping for the VRF
        self.assertEqual(vrfs["legacy"]["vxlan_int"], 4001)
        self.assertEqual(vrfs["legacy"]["vxlan_int_devices"], {"4001": ["leaf3"]})

        # the role renders no L3VNI VLAN for default or for a VRF without l3vni
        for name in ("default", "nol3"):
            self.assertIsNone(vrfs[name]["vxlan_int"], name)
            self.assertEqual(vrfs[name]["vxlan_int_devices"], {}, name)

    def test_other_fields_of_a_vrf_are_unchanged(self):
        legacy = self.report()["vrfs"]["legacy"]
        self.assertEqual(legacy, {"name": "legacy", "l3vni": 5000, "l3vni_devices": {"5000": ["leaf3"]}, "bgp_profile": "LEGACY_T",
                                  "devices": ["leaf3"], "vxlan_int": 4001,
                                  "vxlan_int_devices": {"4001": ["leaf3"]},
                                  "vxlan_int_vrf_key_only": ["leaf3"]})

    def test_report_answers_without_a_readable_group_mapping(self):
        for text in (None, "vxlan_int: [unclosed\n", "- not\n- a mapping\n"):
            with self.subTest(vlan_profiles=text):
                target = self.group_all / "vlan_profiles.yaml"
                if text is None:
                    target.unlink()
                else:
                    target.write_text(text)
                vrfs = self.report()["vrfs"]
                self.assertEqual(vrfs["GRP"]["vxlan_int_devices"], {})
                self.assertEqual(vrfs["oob"]["vxlan_int_devices"], {"4060": ["leaf1"], "4061": ["leaf4"]})
                self.assertEqual(vrfs["legacy"]["vxlan_int_devices"], {"4001": ["leaf3"]})

    def test_empty_vrf_body_on_a_later_host_is_not_a_parse_error(self):
        # *.yml files are read after every *.yaml file, so oob is known by then
        (self.host_vars / "late.yml").write_text("vrfs:\n  oob:\n")
        result = self.report()
        self.assertNotIn("parse_errors", result)
        self.assertIn("late", result["vrfs"]["oob"]["devices"])
        self.assertEqual(result["vrfs"]["oob"]["vxlan_int_devices"], {"4060": ["leaf1"], "4061": ["leaf4"]})


class VrfReportGroupMappingTest(_Inventory):
    """The group-level vxlan_int can sit in any group_vars file."""

    def setUp(self):
        super().setUp()
        for name in ("leaf1", "leaf2"):
            (self.host_vars / f"{name}.yaml").write_text("vrfs:\n  GRP:\n    l3vni: 43100\n")

    def group_file(self, target, text):
        path = self.ansible_dir / "inventory" / "group_vars" / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def grp(self):
        return self.report()["vrfs"]["GRP"]["vxlan_int_devices"]

    def test_mapping_in_any_file_of_group_all_is_resolved(self):
        for target in ("all/vxlan.yml", "all.yaml", "all/vlan_profiles.yaml"):
            with self.subTest(target=target):
                self.group_file(target, "vxlan_int:\n  GRP: 3100\n")
                self.assertEqual(self.grp(), {"3100": ["leaf1", "leaf2"]})
                (self.ansible_dir / "inventory" / "group_vars" / target).unlink()

    def test_mapping_of_one_group_only_is_not_reported(self):
        # NFA does not know which hosts are in that group
        self.group_file("leaf/vxlan.yaml", "vxlan_int:\n  GRP: 3100\n")
        self.assertEqual(self.grp(), {})

    def test_group_mappings_must_agree_on_the_vrf(self):
        self.group_file("all/vlan_profiles.yaml", "vxlan_int:\n  GRP: 3100\n")
        self.group_file("leaf/vxlan.yaml", "vxlan_int:\n  GRP: 3100\n  other: 5\n")
        self.assertEqual(self.grp(), {"3100": ["leaf1", "leaf2"]})
        self.group_file("leaf/vxlan.yaml", "vxlan_int:\n  GRP: 3999\n")
        self.assertEqual(self.grp(), {})
        self.group_file("leaf/vxlan.yaml", "vxlan_int:\n  other: 5\n")
        self.assertEqual(self.grp(), {})


class VrfReportVrfKeyOnlyTest(_Inventory):
    """vrfs.<vrf>.vxlan_int alone is not rendered by the role."""

    PINNED = "vxlan_int:\n  t2: 4002\nvrfs:\n  t2:\n    l3vni: 40002\n    vxlan_int: 4002\n"
    KEY_ONLY = "vrfs:\n  t2:\n    l3vni: 40002\n    vxlan_int: 4002\n"

    def test_device_with_only_the_vrf_key_is_named_next_to_a_mapping(self):
        # Create VRF writes the mapping and the key; Assign VRFs copies the key alone
        (self.host_vars / "leaf1.yaml").write_text(self.PINNED)
        (self.host_vars / "leaf2.yaml").write_text(self.KEY_ONLY)
        t2 = self.report()["vrfs"]["t2"]
        self.assertEqual(t2["vxlan_int_devices"], {"4002": ["leaf1", "leaf2"]})
        self.assertEqual(t2["vxlan_int_vrf_key_only"], ["leaf2"])

    def test_group_mapping_counts_as_a_mapping(self):
        (self.host_vars / "leaf2.yaml").write_text(self.KEY_ONLY)
        (self.group_all / "vlan_profiles.yaml").write_text("vxlan_int:\n  other: 5\n")
        self.assertEqual(self.report()["vrfs"]["t2"]["vxlan_int_vrf_key_only"], ["leaf2"])

    def test_inventory_without_any_mapping_is_not_marked(self):
        # Such a project keeps the L3VNI VLAN in the VRF key by design
        for name in ("leaf1", "leaf2"):
            (self.host_vars / f"{name}.yaml").write_text(self.KEY_ONLY)
        t2 = self.report()["vrfs"]["t2"]
        self.assertEqual(t2["vxlan_int_devices"], {"4002": ["leaf1", "leaf2"]})
        self.assertEqual(t2["vxlan_int_vrf_key_only"], [])


class VrfReportL3vniTest(_Inventory):
    def put(self, name, text):
        path = self.ansible_dir / "inventory" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_a_leaf_with_another_l3vni_is_seen(self):
        """The cell had the number of whatever file the directory lists first."""
        for odd in range(1, 6):
            with self.subTest(odd=odd):
                for number in range(1, 6):
                    self.put(f"host_vars/leaf{number}.yaml", f"vrfs:\n  default: {{}}\n  red:\n    l3vni: {4002 if number == odd else 4001}\n")
                vrfs = self.report()["vrfs"]
                self.assertEqual((vrfs["red"]["l3vni"], vrfs["default"]["l3vni"], vrfs["default"]["l3vni_devices"]), (4001, None, {}))
                self.assertEqual(vrfs["red"]["l3vni_devices"], {"4001": [f"leaf{number}" for number in range(1, 6) if number != odd], "4002": [f"leaf{odd}"]})

    def test_a_device_with_a_folder_of_its_own_counts(self):
        self.put("inventory.ini", "[leaf]\nleaf1\nleaf2\n")
        self.put("host_vars/leaf1/vrfs.yaml", "vrfs:\n  red: {l3vni: 4001}\n")
        self.put("host_vars/leaf2.yaml", "vrfs:\n  red: {l3vni: 4001}\n")
        self.put("host_vars/retired/leaf9.yaml", "vrfs:\n  red: {l3vni: 9}\n")
        result = self.report()
        self.assertEqual((result["vrfs"]["red"]["devices"], result["device_count"]), (["leaf1", "leaf2"], 2))
        self.assertEqual(result["group_vrfs"], {})
        # An inventory in YAML names its devices as well. The files of last year are none, and a plugin names nobody
        (self.ansible_dir / "inventory/inventory.ini").unlink()
        for name, text, devices in (("hosts.yml", "all:\n  hosts:\n    leaf1:\n    leaf2:\n", ["leaf1", "leaf2"]), ("hosts.yml", "all:\n  hosts:\n    leaf[1:2]:\n", ["leaf1", "leaf2"]),
                                    ("hosts", "---\nleaf: {hosts: {leaf1: {}, leaf2: {}}}\n", ["leaf1", "leaf2"]), ("netbox.yml", "plugin: netbox.netbox.nb_inventory\n", ["leaf1", "leaf2", "retired"]),
                                    ("production", "[leaf]\nleaf1\nleaf2 ansible_host=192.0.2.2\n", ["leaf1", "leaf2"]), ("hosts.py", "#!/usr/bin/env python3\n", ["leaf1", "leaf2", "retired"])):
            with self.subTest(text):
                self.put(name, text)
                self.assertEqual(self.report()["vrfs"]["red"]["devices"], devices)
                # A script beside it can name others
                self.put("cmdb.py", "#!/usr/bin/env python3\n")
                self.assertEqual(self.report()["vrfs"]["red"]["devices"], ["leaf1", "leaf2", "retired"])
                for file in (name, "cmdb.py"):
                    (self.ansible_dir / "inventory" / file).unlink()

    def test_a_vrf_without_an_l3vni(self):
        for nothing in ("0", "''", "false", "", "null"):
            self.put("host_vars/leaf1.yaml", f"vrfs:\n  red: {{l3vni: {nothing}}}\n")
            red = self.report()["vrfs"]["red"]
            self.assertEqual((red["l3vni"], red["l3vni_devices"]), (None, {}), nothing)

    def test_what_a_group_has_is_named(self):
        self.put("inventory.ini", "[leaf]\nleaf1\n")
        self.put("group_vars/leaf/vrfs.yaml", "vrfs:\n  red: {l3vni: 4001}\n  blue: {l3vni: 4002}\n")
        self.put("group_vars/spine.yml", "vrfs:\n")
        self.put("host_vars/leaf1.yaml", "hostname: leaf1\n")
        result = self.report()
        self.assertEqual((result["vrfs"], result["group_vrfs"]), ({}, {"group_vars/leaf/vrfs.yaml": ["blue", "red"]}))


class VrfReportCoverageTest(_Inventory):
    def test_value_pinned_on_most_devices_keeps_the_single_value_and_lists_them(self):
        pinned = [f"tor{index:02d}" for index in range(1, 13)]
        for name in pinned:
            (self.host_vars / f"{name}.yaml").write_text(
                "vxlan_int:\n  oob: 4060\nvrfs:\n  oob:\n    l3vni: 60000\n")
        for name in ("edge01", "edge02"):
            (self.host_vars / f"{name}.yaml").write_text("vrfs:\n  oob:\n    l3vni: 60000\n")
        oob = self.report()["vrfs"]["oob"]
        self.assertEqual(oob["vxlan_int"], 4060)
        self.assertEqual(oob["vxlan_int_devices"], {"4060": pinned})
        self.assertEqual(len(oob["devices"]), 14)


if __name__ == "__main__":
    unittest.main()
