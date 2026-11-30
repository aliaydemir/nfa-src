#!/usr/bin/env python3
"""VRF report (get-vrf-report): a host is left out only when its file cannot be read.

Ansible reads a host_vars file that carries a tagged value (!vault, !unsafe),
an empty VRF body or an empty vrfs key. The report reads such a file as well,
so the device stays in the rows of its VRFs. A file that is not YAML is
skipped and named in the warning, which the VRF page shows.

The action's Python is taken verbatim from html/fabric-api.sh, through the
harness of test_fabric_api_integrity.py.
"""

from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path

from test_fabric_api_integrity import GET_VRF_REPORT_BODY, run_action


VAULT = "snmp_secret: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  6162636465666768\n"
HOSTS = {
    "leaf1.yaml": """\
        vrfs:
          default: {}
          oob:
            l3vni: 60000
            bgp:
              bgp_profile: OOB_T
    """,
    "leaf2.yaml": """\
        vrfs:
          default: {}
          oob:
            l3vni: 60000
            bgp:
              bgp_profile: OOB_T
    """,
}


class VrfReportUnreadableHostTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.group_vars = self.ansible_dir / "inventory" / "group_vars"
        (self.group_vars / "all").mkdir(parents=True)
        for name, text in HOSTS.items():
            (self.host_vars / name).write_text(textwrap.dedent(text))

    def report(self):
        result = run_action(GET_VRF_REPORT_BODY, {}, self.ansible_dir)
        self.assertIs(result["success"], True, result)
        return result

    def test_host_file_with_an_ansible_tag_is_reported(self):
        for extra in (VAULT, 'motd: !unsafe "{{ not a template }}"\n', "extra: !site\n  key: [1, 2]\n"):
            with self.subTest(extra=extra):
                (self.host_vars / "leaf9.yaml").write_text("vrfs:\n  oob:\n    l3vni: 60000\n" + extra)
                result = self.report()
                self.assertNotIn("parse_errors", result)
                self.assertNotIn("warning", result)
                self.assertEqual(sorted(result["vrfs"]["oob"]["devices"]), ["leaf1", "leaf2", "leaf9"])
                self.assertEqual(result["device_count"], 3)

    def test_group_file_with_an_ansible_tag_keeps_its_mapping(self):
        (self.group_vars / "all" / "vlan_profiles.yaml").write_text("vxlan_int:\n  oob: 4060\n" + VAULT)
        result = self.report()
        self.assertEqual(result["vrfs"]["oob"]["vxlan_int"], 4060)
        self.assertEqual(result["vrfs"]["oob"]["vxlan_int_devices"], {"4060": ["leaf1", "leaf2"]})

    def test_empty_vrf_body_on_the_first_host_is_not_a_parse_error(self):
        # aaa.yaml is the only file that names stub, so its entry starts there
        (self.host_vars / "aaa.yaml").write_text("vrfs:\n  stub:\n  oob:\n    l3vni: 60000\n")
        result = self.report()
        self.assertNotIn("parse_errors", result)
        self.assertNotIn("warning", result)
        stub = result["vrfs"]["stub"]
        self.assertEqual(stub["devices"], ["aaa"])
        self.assertIsNone(stub["l3vni"])
        self.assertIsNone(stub["bgp_profile"])
        self.assertIn("aaa", result["vrfs"]["oob"]["devices"])

    def test_row_started_by_an_empty_vrf_body_takes_its_fields_from_a_later_host(self):
        # Every .yaml file is read before any .yml file, so the row of late
        # starts at stub1, which has the VRF without a body
        (self.host_vars / "stub1.yaml").write_text("vrfs:\n  late:\n")
        (self.host_vars / "full1.yml").write_text(
            "vrfs:\n  late:\n    l3vni: 60001\n    bgp:\n      bgp_profile: LATE_T\n")
        late = self.report()["vrfs"]["late"]
        self.assertEqual(late["devices"], ["stub1", "full1"])
        self.assertEqual(late["l3vni"], 60001)
        self.assertEqual(late["bgp_profile"], "LATE_T")

    def test_empty_vrfs_key_is_a_device_without_vrfs(self):
        (self.host_vars / "spine1.yaml").write_text("vrfs:\nbgp:\n  asn: 65000\n")
        result = self.report()
        self.assertNotIn("parse_errors", result)
        self.assertNotIn("warning", result)
        self.assertEqual(result["device_count"], 2)
        self.assertEqual(sorted(result["vrfs"]), ["default", "oob"])

    def test_unreadable_host_file_is_named_in_the_warning(self):
        before = self.report()
        (self.host_vars / "broken.yaml").write_text("vrfs: [unclosed\n")
        result = self.report()
        self.assertEqual(result["warning"], "Some host_vars files could not be parsed: broken.yaml")
        self.assertIn("broken.yaml", result["parse_errors"])
        # the rows of the other hosts are as they were
        self.assertEqual(result["vrfs"], before["vrfs"])
        self.assertEqual(result["device_count"], before["device_count"])

    def test_fields_of_a_vrf_are_unchanged(self):
        oob = self.report()["vrfs"]["oob"]
        self.assertEqual(oob["l3vni"], 60000)
        self.assertEqual(oob["bgp_profile"], "OOB_T")
        self.assertEqual(sorted(oob["devices"]), ["leaf1", "leaf2"])


if __name__ == "__main__":
    unittest.main()
