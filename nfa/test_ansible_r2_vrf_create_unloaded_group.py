#!/usr/bin/env python3
"""Create VRF (create-vrf-bulk, create-vrf): which unreadable file refuses the create.

A create is refused while a file that may define VRFs cannot be read, because
the L3VNI cannot be shown to be free. A group_vars file of a group the INI
inventory does not declare is never loaded by Ansible, so such a file does not
refuse the create; it is named in a warning instead. Whenever the groups of
the inventory cannot be told for sure, every file counts.

The actions' Python is taken verbatim from html/fabric-api.sh, through the
harness of test_fabric_api_integrity.py.
"""

from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

from test_fabric_api_integrity import _heredoc_body, run_action


CREATE_VRF_BULK_BODY = _heredoc_body("create_vrf_bulk() {")
CREATE_VRF_BODY = _heredoc_body("create_vrf() {")

HOST = """\
    vrfs:
      default: {}
"""
BGP_PROFILES = """\
    bgp_profiles:
      OVERLAY_T:
        ipv4_unicast_af:
          redistribute_connected_routes: true
"""
INI = "[leaf]\nleaf1\nleaf2\nleaf3\n\n[pod:children]\nleaf\n\n[pod:vars]\nx=1\n"
BAD = "pod_note: [unclosed\n"
REFUSAL = "Cannot check that L3VNI 10002 is free: {} could not be read as YAML; fix the file first"
WARNING = ("Not checked, because the inventory has no such group and Ansible does not load it: "
           "{} could not be read as YAML")


class UnloadedGroupFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.inventory = self.ansible_dir / "inventory"
        for name in ("leaf1", "leaf2", "leaf3"):
            self.put(f"host_vars/{name}.yaml", textwrap.dedent(HOST))
        self.put("group_vars/all/bgp_profiles.yaml", textwrap.dedent(BGP_PROFILES))

    def put(self, rel, text=BAD):
        path = self.inventory / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def files(self):
        return {str(p.relative_to(self.inventory)): p.read_bytes()
                for p in sorted(self.inventory.rglob("*")) if p.is_file()}

    def host(self, name):
        return YAML(typ="safe").load((self.inventory / "host_vars" / f"{name}.yaml").read_text())

    def bulk(self, **post):
        data = {"devices": ["leaf2"], "vrf_name": "green", "l3vni": 10002, "bgp_profile": "OVERLAY_T"}
        data.update(post)
        return run_action(CREATE_VRF_BULK_BODY, data, self.ansible_dir)

    def single(self, **post):
        data = {"device": "leaf3", "vrf_name": "green", "l3vni": 10002, "bgp_profile": "OVERLAY_T"}
        data.update(post)
        return run_action(CREATE_VRF_BODY, data, self.ansible_dir)

    def assert_refused(self, result, before, error):
        self.assertIs(result.get("success"), False, result)
        self.assertEqual(result["error"], error)
        self.assertEqual(self.files(), before)

    def test_unreadable_file_of_a_group_the_inventory_lacks_does_not_block(self):
        self.put("inventory.ini", INI)
        for rel in ("group_vars/retired_pod.yaml", "group_vars/retired_pod/main.yml"):
            with self.subTest(rel=rel):
                self.put(rel)
                for result, device in ((self.bulk(vxlan_int=4002), "leaf2"), (self.single(vxlan_int=4002), "leaf3")):
                    self.assertIs(result.get("success"), True, result)
                    self.assertEqual(result["warning"], WARNING.format(rel))
                    self.assertEqual(self.host(device)["vrfs"]["green"]["l3vni"], 10002)
                    self.assertEqual(self.host(device)["vxlan_int"], {"green": 4002})
                (self.inventory / rel).unlink()
                for device in ("leaf2", "leaf3"):
                    self.put(f"host_vars/{device}.yaml", textwrap.dedent(HOST))

    def test_the_warning_is_added_to_the_other_warnings(self):
        self.put("inventory.ini", INI)
        self.put("group_vars/retired_pod.yaml")
        self.put("host_vars/leaf1.yaml", textwrap.dedent(HOST) + "  green:\n    l3vni: 10002\n")
        result = self.bulk(devices=["leaf1", "leaf2"])
        self.assertIs(result["success"], True, result)
        self.assertEqual(result["warning"], "VRF already existed (skipped) on: leaf1; "
                         + WARNING.format("group_vars/retired_pod.yaml"))

    def test_a_create_that_fails_keeps_its_own_error(self):
        # The VRF page shows the warning of a failed create in place of its
        # error: the note about the skipped file must not stand there
        self.put("inventory.ini", INI)
        self.put("group_vars/retired_pod.yaml")
        self.put("host_vars/leaf2.yaml", textwrap.dedent(HOST) + "  blue:\n    l3vni: 10001\nvxlan_int:\n  blue: 4002\n")
        before = self.files()
        result = self.bulk(vxlan_int=4002)
        self.assertIs(result["success"], False, result)
        self.assertEqual(result["error"], "VRF was not created on any device: "
                         "leaf2: VLAN 4002 is already the L3VNI VLAN of VRF blue")
        self.assertNotIn("warning", result)
        self.assertEqual(self.files(), before)

    def test_no_warning_when_every_file_is_read(self):
        self.put("inventory.ini", INI)
        self.put("group_vars/retired_pod.yaml", "pod_note: kept for reference\n")
        for result in (self.bulk(), self.single()):
            self.assertIs(result["success"], True, result)
            self.assertNotIn("warning", result)

    def test_unreadable_file_ansible_loads_still_refuses(self):
        self.put("inventory.ini", INI)
        # pod is declared by its :children and :vars sections only
        for rel in ("group_vars/leaf.yaml", "group_vars/pod/x.yaml", "group_vars/all/extra.yaml",
                    "group_vars/all.yml", "host_vars/ghost.yaml"):
            with self.subTest(rel=rel):
                self.put(rel)
                before = self.files()
                for result in (self.bulk(), self.single()):
                    self.assert_refused(result, before, REFUSAL.format(rel))
                (self.inventory / rel).unlink()

    def test_without_a_readable_ini_inventory_every_file_counts(self):
        self.put("group_vars/retired_pod.yaml")
        yaml_inventory = "all:\n  children:\n    leaf:\n      hosts:\n        leaf1:\n"
        for ini in (None, yaml_inventory, "[leaf\nleaf1\n", "[leaf] # access\nleaf1\n", "[leaf:hosts]\nleaf1\n"):
            with self.subTest(ini=ini):
                if ini is not None:
                    self.put("inventory.ini", ini)
                before = self.files()
                for result in (self.bulk(), self.single()):
                    self.assert_refused(result, before, REFUSAL.format("group_vars/retired_pod.yaml"))

    def test_hosts_file_is_read_when_there_is_no_inventory_ini(self):
        self.put("hosts", INI)
        self.put("group_vars/retired_pod.yaml")
        result = self.bulk()
        self.assertIs(result["success"], True, result)
        self.assertEqual(result["warning"], WARNING.format("group_vars/retired_pod.yaml"))
        self.put("group_vars/leaf.yaml")
        before = self.files()
        self.assert_refused(self.single(), before, REFUSAL.format("group_vars/leaf.yaml"))

    def test_readable_file_of_such_a_group_is_still_checked(self):
        self.put("inventory.ini", INI)
        self.put("group_vars/retired_pod.yaml", "vrfs:\n  old:\n    l3vni: 10002\n")
        before = self.files()
        for result in (self.bulk(), self.single()):
            self.assertIs(result.get("success"), False, result)
            self.assertIn("L3VNI 10002 is already used by VRF old on group_vars/retired_pod.yaml", result["error"])
            self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
