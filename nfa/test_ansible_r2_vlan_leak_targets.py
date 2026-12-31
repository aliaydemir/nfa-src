#!/usr/bin/env python3
"""get-all-leaked-subnets names every VRF a leak reaches.

A leak is one prefix-list entry named like an import route-map. When several
VRFs use a BGP profile with that route-map, all of them import the subnet, so
the reply lists them in target_vrfs. target_vrf (the first one found) stays
for the callers that read it.

BGP profiles that import from different VRFs can share a route-map name. The
entry then reaches a target only for a subnet of a VRF that target imports
from, so target_sources gives the from_vrf list of every target.
"""

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_fabric_api_integrity import GET_ALL_LEAKED_SUBNETS_BODY, run_action  # noqa: E402

BGP_PROFILES = textwrap.dedent("""\
    bgp_profiles:
      SHARED:
        ipv4_unicast_af:
          route_import:
            from_vrf: [exit]
            route_map: IMPORT_X
      SOLO:
        ipv4_unicast_af:
          route_import:
            from_vrf: [exit]
            route_map: IMPORT_Y
""")
EDGE_1 = textwrap.dedent("""\
    vrfs:
      infra:
        bgp:
          bgp_profile: SHARED
      tenant1:
        bgp:
          bgp_profile: SHARED
      oob:
        bgp:
          bgp_profile: SHARED
      mgmt-net:
        bgp:
          bgp_profile: SOLO
    policies:
      prefix_list:
        IMPORT_X:
          10:
            match: 10.99.100.0/29
            max_prefix_len: 32
        IMPORT_Y:
          10:
            match: 10.99.200.0/24
            max_prefix_len: 32
""")


class LeakTargetsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        group_all = self.ansible_dir / "inventory" / "group_vars" / "all"
        group_all.mkdir(parents=True)
        (group_all / "bgp_profiles.yaml").write_text(BGP_PROFILES)

    def leaked(self):
        result = run_action(GET_ALL_LEAKED_SUBNETS_BODY, {}, self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        return result["leaked_subnets"]

    def test_every_vrf_of_a_shared_route_map_is_named(self):
        (self.host_vars / "edge-1.yaml").write_text(EDGE_1)
        self.assertEqual(self.leaked(), {
            "10.99.100.0/29": {"target_vrf": "infra", "target_vrfs": ["infra", "oob", "tenant1"],
                               "target_sources": {"infra": ["exit"], "oob": ["exit"], "tenant1": ["exit"]},
                               "route_map": "IMPORT_X"},
            "10.99.200.0/24": {"target_vrf": "mgmt-net", "target_vrfs": ["mgmt-net"],
                               "target_sources": {"mgmt-net": ["exit"]}, "route_map": "IMPORT_Y"}})

    def test_vrfs_of_other_devices_are_added_once(self):
        (self.host_vars / "edge-1.yaml").write_text(EDGE_1)
        (self.host_vars / "edge-2.yml").write_text(textwrap.dedent("""\
            vrfs:
              oob:
                bgp:
                  bgp_profile: SHARED
              tenant2:
                bgp:
                  bgp_profile: SHARED
        """))
        self.assertEqual(self.leaked()["10.99.100.0/29"]["target_vrfs"], ["infra", "oob", "tenant1", "tenant2"])

    def test_route_map_shared_by_profiles_of_different_source_vrfs_names_the_sources(self):
        (self.ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml").write_text(textwrap.dedent("""\
            bgp_profiles:
              FROM_EXIT:
                ipv4_unicast_af:
                  route_import:
                    from_vrf: [exit]
                    route_map: IMPORT_X
              FROM_STORAGE:
                ipv4_unicast_af:
                  route_import:
                    from_vrf: [storage, exit2]
                    route_map: IMPORT_X
              NO_SOURCE:
                ipv4_unicast_af:
                  route_import:
                    route_map: IMPORT_X
        """))
        (self.host_vars / "edge-1.yaml").write_text(textwrap.dedent("""\
            vrfs:
              infra:
                bgp:
                  bgp_profile: FROM_EXIT
              tenant2:
                bgp:
                  bgp_profile: FROM_STORAGE
              bare:
                bgp:
                  bgp_profile: NO_SOURCE
            policies:
              prefix_list:
                IMPORT_X:
                  10:
                    match: 10.99.100.0/29
        """))
        # a VRF that uses another profile on another device imports from both sets
        (self.host_vars / "edge-2.yaml").write_text(
            "vrfs:\n  infra:\n    bgp:\n      bgp_profile: FROM_STORAGE\n")
        self.assertEqual(self.leaked(), {"10.99.100.0/29": {
            "target_vrf": "infra", "target_vrfs": ["bare", "infra", "tenant2"],
            "target_sources": {"bare": [], "infra": ["exit", "exit2", "storage"], "tenant2": ["exit2", "storage"]},
            "route_map": "IMPORT_X", "not_on": ["edge-2"]}})

    def test_each_device_has_a_prefix_list_of_its_own(self):
        """The list of the first file in the directory stood for all: "-" beside a leak, or a leak that is none."""
        host = "vrfs:\n  infra:\n    bgp:\n      bgp_profile: SHARED\npolicies:\n  prefix_list:\n    IMPORT_X:\n      type: ipv4\n"
        entry = "      10:\n        match: 10.99.100.0/29\n"
        for first, second in ((host + entry, host), (host, host + entry)):
            for name, text in (("edge-1", first), ("edge-2", second), ("edge-3", "vrfs: {}\npolicies:\n")):
                (self.host_vars / f"{name}.yaml").write_text(text)
            self.assertEqual(self.leaked()["10.99.100.0/29"]["not_on"], ["edge-2" if first.endswith(entry) else "edge-1"])
        # What an expression gives is not known here: the device is not said to lack the subnet
        for text in (entry, "      10:\n        match: '{{ exit_net }}'\n"):
            (self.host_vars / "edge-1.yaml").write_text(host + text)
            self.assertNotIn("not_on", self.leaked()["10.99.100.0/29"])

    def test_the_lists_that_a_device_has_from_its_group(self):
        """edge-2 has the entry from group_vars, and the page of edge-2 said that its prefix-list has none."""
        vrfs = "vrfs:\n  infra:\n    bgp:\n      bgp_profile: SHARED\n"
        lists = "  prefix_list:\n    IMPORT_X:\n      10:\n        match: 10.99.100.0/29\n"
        inventory = self.ansible_dir / "inventory"
        (inventory / "inventory.ini").write_text("[edge]\nedge-1\nedge-2\nedge-3\n")
        (self.host_vars / "edge-1.yaml").write_text(vrfs + "policies:\n" + lists)
        empty = "  prefix_list:\n    IMPORT_X: {type: ipv4}\n"
        for group, own, missing in (
                ("common_policies:\n" + lists, "", None), ("policies:\n" + lists, "", None), ("", "", ["edge-2"]),
                # by name what the device has itself goes before the common ones; its variable goes before that of the group
                ("common_policies:\n" + lists, "policies:\n" + empty, ["edge-2"]), ("policies:\n" + lists, "policies: {}\n", ["edge-2"]),
                ("common_policies:\n" + lists, "policies:\n  prefix_list:\n    OTHER: {type: ipv4}\n", None),
                # what an expression holds is not known here
                ("common_policies: '{{ policies_of_hall_3 }}'\n", "", None), ("common_policies:\n  prefix_list: '{{ lists }}'\n", "", None),
                ("common_policies:\n  prefix_list:\n    IMPORT_X: '{{ list }}'\n", "", None)):
            with self.subTest(group=group, own=own):
                (inventory / "group_vars/edge.yaml").write_text(group)
                (self.host_vars / "edge-2.yaml").write_text(vrfs + own)
                self.assertEqual(self.leaked()["10.99.100.0/29"].get("not_on"), missing)
        # All of it in the file of the group
        (inventory / "group_vars/edge.yaml").write_text(vrfs + "common_policies:\n" + lists)
        for name in ("edge-1", "edge-2"):
            (self.host_vars / f"{name}.yaml").write_text("lo_ip: 10.0.0.1/32\n")
        self.assertEqual(self.leaked()["10.99.100.0/29"]["target_vrfs"], ["infra"])
        # VLAN Report counts a device without a file of its own, or with a folder, and showed no leak for it
        for name in ("edge-1", "edge-2"):
            (self.host_vars / f"{name}.yaml").unlink()
        self.assertEqual(self.leaked()["10.99.100.0/29"]["target_vrfs"], ["infra"])
        (inventory / "group_vars/edge.yaml").unlink()
        for name, own in (("edge-1", lists), ("edge-2", empty)):
            (self.host_vars / name).mkdir()
            (self.host_vars / name / "main.yml").write_text(vrfs + "policies:\n" + own)
        self.assertEqual(self.leaked()["10.99.100.0/29"].get("not_on"), ["edge-2"])

    def test_prefix_list_no_vrf_imports_through_is_not_a_leak(self):
        (self.host_vars / "edge-1.yaml").write_text(
            "policies:\n  prefix_list:\n    IMPORT_X:\n      10:\n        match: 10.99.100.0/29\n")
        self.assertEqual(self.leaked(), {})


if __name__ == "__main__":
    unittest.main()
