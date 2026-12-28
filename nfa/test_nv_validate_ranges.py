#!/usr/bin/env python3
"""nv-validate reads the keys that stand for several names, as NVUE writes them.

`nv config show` puts ports of one setting into one key, "swp1-4,49", and VLANs
into "10,20,30-32"; the documentation of Cumulus writes them so as well. Validate
called them errors: "VLAN ID must be numeric", "Interface name does not match".
"""

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

SCRIPT = Path(__file__).resolve().parent / "nv-validate.py"
SPEC = importlib.util.spec_from_file_location("nv_validate_ranges", SCRIPT)
VALIDATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VALIDATE)

LEAF = """
- set:
    bridge:
      domain:
        br_default:
          vlan:
            10,20:
              vni:
                auto: {}
            20,30-32: {}
          vlan-vni-offset: 10000
    interface:
      bond1-2:
        bond:
          mode: lacp
        bridge:
          domain:
            br_default:
              vlan:
                10,20,30-32: {}
        type: bond
      bond2:
        bond:
          member:
            swp3-4: {}
      swp1-4,49:
        type: swp
      swp1:
        link:
          mtu: 9216
      swp5s0-1:
        type: swp
    service:
      dhcp-relay:
        RED:
          downstream-interface:
            vlan10-12: {}
    vrf:
      default:
        router:
          bgp:
            autonomous-system: 65101
            enable: on
            neighbor:
              swp49-50:
                remote-as: external
                type: unnumbered
            router-id: 192.0.2.1
"""


class RangeTests(unittest.TestCase):
    def test_a_key_is_one_name_or_all_it_stands_for(self):
        for key, names in {
                "swp1-4,49": ["swp1", "swp2", "swp3", "swp4", "swp49"], "swp5s0-3": ["swp5s0", "swp5s1", "swp5s2", "swp5s3"],
                "swp1-2s0-1": ["swp1s0", "swp1s1", "swp2s0", "swp2s1"], "bond01-03": ["bond01", "bond02", "bond03"],
                "vlan10,20": ["vlan10", "vlan20"], "10,20,30-32": ["10", "20", "30", "31", "32"]}.items():
            self.assertEqual(VALIDATE.names_in_key(key), names)
        self.assertEqual(len(VALIDATE.names_in_key("1-4094")), 4094)
        # A name of its own with a dash, an address, a sub-interface, a range too long or the wrong way round
        for key in ("swp1", 10, "10", "leaf-01", "10.0.0.0/24", "2001:db8::1", "swp1.100", "65001:100", "swp4-1", "1-99999", "", None):
            self.assertEqual(VALIDATE.names_in_key(key), [key])

    def test_each_name_gets_the_settings_of_every_key_it_is_in(self):
        data = VALIDATE.expand_names(yaml.safe_load(LEAF))[0]["set"]
        self.assertEqual(sorted(data["interface"]), ["bond1", "bond2", "swp1", "swp2", "swp3", "swp4", "swp49", "swp5s0", "swp5s1"])
        self.assertEqual(data["interface"]["swp1"], {"type": "swp", "link": {"mtu": 9216}})
        self.assertEqual(data["interface"]["swp2"], {"type": "swp"})
        self.assertEqual(data["interface"]["bond2"]["bond"], {"mode": "lacp", "member": {"swp3": {}, "swp4": {}}})
        self.assertNotIn("member", data["interface"]["bond1"]["bond"])
        vlans = data["bridge"]["domain"]["br_default"]["vlan"]
        self.assertEqual({vlan: list(value.get("vni", {})) for vlan, value in vlans.items()},
                         {10: ["auto"], 20: ["auto"], 30: [], 31: [], 32: []})
        self.assertEqual(sorted(data["vrf"]["default"]["router"]["bgp"]["neighbor"]), ["swp49", "swp50"])
        self.assertEqual(list(data["service"]["dhcp-relay"]["RED"]["downstream-interface"]), ["vlan10", "vlan11", "vlan12"])

    def test_what_has_another_form_is_left_as_it_is(self):
        for content in (None, [], "text", [None], [{"set": None}], [{"set": {"interface": ["swp1-2"], "bridge": None, "vrf": {"default": None}}}]):
            self.assertEqual(VALIDATE.expand_names(copy.deepcopy(content)), content)

    def file(self, text):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name, "leaf-01.yaml")
        path.write_text(text, encoding="utf-8")
        return path

    def errors(self, text):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "leaf-01.yaml").write_text(text, encoding="utf-8")
            result = subprocess.run([sys.executable, str(SCRIPT), "--dir", folder, "--json"],
                                    capture_output=True, text=True, timeout=60)
        return {issue["message"] for file in json.loads(result.stdout)["files"]
                for issue in file["issues"] if issue["severity"] == "ERROR"}

    def test_such_a_configuration_is_valid_and_mistakes_in_it_are_found(self):
        members = LEAF.replace("bond1-2:\n        bond:\n", "bond1-2:\n        bond:\n          member:\n            swp1: {}\n")
        self.assertEqual(self.errors(members), set())
        self.assertEqual(self.errors(LEAF), {"Bond 'bond1' 'member' is not defined"})  # bond2 has some
        # In the bridge and in the trunk of the bonds
        self.assertEqual(self.errors(members.replace("20,30-32: {}", "20,4094-4095: {}")),
                         {"Invalid VLAN ID: 4095", "Range end VLAN ID invalid: 4095"})
        self.assertEqual(self.errors(members.replace("10,20,30-32: {}", "10,20,32-30: {}")),
                         {"Range start (32) must be less than end (30)"})

    def test_a_mistake_in_one_of_two_keys_is_not_hidden_by_the_other(self):
        ports = "- set:\n    interface:\n      %s\n      %s\n"
        good, empty = "swp1-4: {type: swp}", "swp1:"
        for pair in ((empty, good), (good, empty)):
            self.assertIn("Field 'swp1' is null/empty - this will likely cause an error", self.errors(ports % pair))
        self.assertEqual(self.errors(ports % ("swp1: {link: up}", "swp1-4: {type: swp, link: {mtu: 9216}}")),
                         self.errors(ports % ("swp1: {link: up, type: swp}", "swp2: {type: swp}")))

    def test_one_mistake_counts_once_under_the_key_in_the_file(self):
        result = VALIDATE.validate_file(self.file("- set:\n    interface:\n      swp1-64: {type: swp, link: {mtu: 99999}}\n"))
        issue, = [issue for issue in result.issues if issue.severity is VALIDATE.Severity.ERROR]
        self.assertTrue(issue.path.startswith("[0].set.interface.swp1-64.link"), issue.path)
        result = VALIDATE.validate_file(self.file("- set:\n    interface:\n      bond1-9:\n        type: bond\n        bond:\n"
                                                  "          mode: lacp\n          member:\n            swp1-2:\n"))
        self.assertEqual([(issue.path, issue.message) for issue in result.issues if issue.severity is VALIDATE.Severity.ERROR],
                         [("root[0].set.interface.bond1-9.bond.member.swp1-2",
                           "Field 'swp1-2' is null/empty - this will likely cause an error")])
        # Only one of the two: it is named
        result = VALIDATE.validate_file(self.file("- set:\n    interface:\n      swp1-2: {type: swp}\n      swp2: {link: {mtu: 99999}}\n"))
        self.assertEqual([issue.path for issue in result.issues if issue.severity is VALIDATE.Severity.ERROR],
                         ["[0].set.interface.swp2.link.mtu"])

    def test_numbers_where_names_belong_do_not_end_the_check_of_the_file(self):
        for text in ("    interface:\n      1-4: {type: swp}\n",
                     "    interface:\n      bond1: {type: bond, bond: {mode: lacp, member: {5-6: {}}}}\n",
                     "    vrf:\n      default:\n        router:\n          bgp:\n            neighbor:\n              49-50: {type: unnumbered}\n",
                     "    service:\n      dhcp-relay:\n        RED:\n          downstream-interface:\n            10,20: {}\n"):
            with self.subTest(text=text):
                self.assertFalse([error for error in self.errors("- set:\n" + text) if "internal" in error])

    def test_a_vlan_with_nothing_under_it_does_not_end_the_check_of_the_file(self):
        # "validator internal error: 'int' object has no attribute 'lower'"
        plain = "- set:\n    bridge:\n      domain:\n        br_default:\n          vlan:\n            10: {}\n"
        self.assertEqual(self.errors(plain), set())
        self.assertEqual(self.errors(plain + "            20:\n"), {"Field '20' is null/empty - this will likely cause an error"})


if __name__ == "__main__":
    unittest.main()
