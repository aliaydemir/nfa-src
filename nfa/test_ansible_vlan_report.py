#!/usr/bin/env python3
"""get-vlan-report: VLANs a host defines itself (vlan_unique) are part of the report.

The role renders host_vars vlan_unique.<group>.vlans.<id> like a profile VLAN.
The report lists them as host_vlans and counts their devices and VRFs, while
vlan_device_map stays the vlan_templates view the delete and unassign flows use.
"""

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_fabric_api_integrity import _heredoc_body, run_action  # noqa: E402

GET_VLAN_REPORT_BODY = _heredoc_body("get_vlan_report() {")

VLAN_PROFILES = textwrap.dedent("""\
    vlan_profiles:
      VLAN_A_100:
        vlans:
          100:
            description: a
            vrf: red
      VLAN_MULTI:
        vlans:
          2001:
            vrr_vip: 192.0.2.1/29
          2002:
            vrr_vip: 192.0.2.9/29
            vrf: core
""")

HOSTS = {
    "leaf1.yaml": "vlan_templates:\n  - VLAN_MULTI\n",
    "leaf2.yaml": textwrap.dedent("""\
        vlan_unique:
          local:
            vlans:
              300:
              100:
                description: local-100
                l2vni: 100100
                ip: 198.51.100.2/24
                vrr_vip: 198.51.100.254/24
                vrf: blue
    """),
    # shapes the role cannot render either: skipped, not reported as parse errors
    "leaf4.yaml": "vlan_unique:\n  g1:\n  g2:\n    vlans:\n  g3: []\n",
    "leaf5.yaml": "vlan_unique: []\n",
    "spine1.yaml": "vrfs:\n  default: {}\n",
}


class VlanReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        group_all.mkdir(parents=True)
        self.vlan_file = group_all / "vlan_profiles.yaml"
        self.vlan_file.write_text(VLAN_PROFILES)
        for name, text in HOSTS.items():
            (self.host_vars / name).write_text(text)

    def report(self):
        result = run_action(GET_VLAN_REPORT_BODY, {}, self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        return result

    def test_host_local_vlans_are_listed_and_counted(self):
        report = self.report()
        self.assertEqual(report["host_vlans"], [
            {"device": "leaf2", "group": "local", "vlan_id": "100", "description": "local-100",
             "l2vni": 100100, "vrf": "blue", "ip": "198.51.100.2/24", "vrr_vip": "198.51.100.254/24",
             "ip6": None, "vrr_vip6": None},
            {"device": "leaf2", "group": "local", "vlan_id": "300", "description": None, "l2vni": None,
             "vrf": None, "ip": None, "vrr_vip": None, "ip6": None, "vrr_vip6": None},
        ])
        # leaf1 through vlan_templates, leaf2 through vlan_unique
        self.assertEqual(report["device_count"], 2)
        # red and core from the profiles, blue from the host-local VLAN
        self.assertEqual(report["vrf_count"], 3)
        self.assertNotIn("parse_errors", report)
        self.assertNotIn("warning", report)

    def test_vlan_device_map_stays_the_vlan_templates_view(self):
        report = self.report()
        self.assertEqual(report["vlan_device_map"], {"VLAN_A_100": [], "VLAN_MULTI": ["leaf1"]})
        self.assertEqual(sorted(report["vlan_profiles"]), ["VLAN_A_100", "VLAN_MULTI"])

    def test_host_vlans_are_ordered_by_id_device_and_group(self):
        (self.host_vars / "leaf0.yaml").write_text(
            "vlan_unique:\n  zeta:\n    vlans:\n      100: {}\n  alpha:\n    vlans:\n      100: {}\n      20: {}\n")
        self.assertEqual([(v["vlan_id"], v["device"], v["group"]) for v in self.report()["host_vlans"]], [
            ("20", "leaf0", "alpha"), ("100", "leaf0", "alpha"), ("100", "leaf0", "zeta"),
            ("100", "leaf2", "local"), ("300", "leaf2", "local")])

    def test_yaml_wins_over_yml_for_host_local_vlans(self):
        (self.host_vars / "leaf2.yml").write_text("vlan_unique:\n  stale:\n    vlans:\n      999: {}\n")
        self.assertEqual([v["vlan_id"] for v in self.report()["host_vlans"]], ["100", "300"])

    def test_report_without_host_local_vlans_has_an_empty_list(self):
        (self.host_vars / "leaf2.yaml").unlink()
        report = self.report()
        self.assertEqual(report["host_vlans"], [])
        self.assertEqual(report["device_count"], 1)
        self.assertEqual(report["vrf_count"], 2)

    def test_groups_that_nfa_does_not_know(self):
        """With an inventory in YAML every VLAN of a group was "0 devices" and unused, and its deletion reached no device."""
        inventory = self.ansible_dir / "inventory"
        (inventory / "group_vars" / "leafs").mkdir()
        (inventory / "group_vars" / "leafs" / "vlans.yaml").write_text("vlan_templates: [VLAN_A_100, VLAN_MULTI]\n")
        (inventory / "group_vars" / "all" / "more.yaml").write_text("vlan_templates: [VLAN_A_100]\n")
        yaml_hosts = "all:\n  children:\n    leafs:\n      hosts:\n        leaf1:\n        leaf5:\n"
        for name in ("hosts.yml", "hosts"):
            (inventory / name).write_text(yaml_hosts)
            self.assertEqual(self.report()["group_files"], {"VLAN_A_100": ["group_vars/leafs/vlans.yaml"], "VLAN_MULTI": ["group_vars/leafs/vlans.yaml"]}, name)
            (inventory / name).unlink()
        (inventory / "hosts").write_text("[leafs]\nleaf1\nleaf5\n")
        report = self.report()
        self.assertEqual((report["group_files"], report["vlan_device_map"]["VLAN_MULTI"]), ({}, ["leaf1", "leaf5"]))

    def test_report_answers_without_a_vlan_profiles_file(self):
        self.vlan_file.unlink()
        report = self.report()
        self.assertEqual(report["vlan_profiles"], {})
        self.assertEqual([v["vlan_id"] for v in report["host_vlans"]], ["100", "300"])


if __name__ == "__main__":
    unittest.main()
