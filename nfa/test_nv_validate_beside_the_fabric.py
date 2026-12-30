#!/usr/bin/env python3
"""Validate of one device sees what only the other devices show.

A new leaf that was made from a copy of another kept its loopback. The page said "All
Configurations Valid" for it, and for all five leaves once they were ticked one by one: the
devices were compared with each other only when none was chosen.
"""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parent / "nv-validate.py"
spec = importlib.util.spec_from_file_location("nv_validate", SCRIPT)
nv_validate = importlib.util.module_from_spec(spec)
sys.modules["nv_validate"] = nv_validate
spec.loader.exec_module(nv_validate)

LEAF = """\
- header: {{model: VX, nvue-api-version: nvue_v1}}
- set:
    system:
      hostname: {name}
      global:
        system-mac: 44:38:39:00:00:{mac}
    interface:
      swp1:
        description: "server: one"
        bridge:
          domain:
            br_default: {{}}
      # the identity of the switch
      'lo':
        ip:
          address:
            {loopback}/32: {{}}
            {second}/32: {{}}
      swp2: {{}}
    mlag:
      mac-address: 44:38:39:ff:00:{mac}
    bridge:
      domain:
        br_default:
          vlan:
            '10': {{vni: {{'100010': {{}}}}}}
    nve:
      vxlan:
        source:
          address: {loopback}
    router:
      policy:
        route-map:
          ANY: {{rule: {{'10': {{action: {{permit: {{}}}}}}}}}}
      bgp:
        router-id: {loopback}
      ospf: {{router-id: auto}}
    vrf:
      RED:
        evpn:
          vni:
            '{l3vni}': {{}}
        router:
          bgp:
            autonomous-system: 65101
            router-id: {second}
"""


class BesideTheFabricTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for folder in ("all", "chosen"):
            (self.root / folder).mkdir()
        for number in range(1, 6):
            self.leaf(number)

    def leaf(self, number, **change):
        text = LEAF.format(**dict({"name": f"leaf-0{number}", "mac": f"0{number}", "loopback": f"10.255.0.1{number}",
                                   "second": f"10.255.1.1{number}", "l3vni": 104001}, **change))
        (self.root / f"all/leaf-0{number}.yaml").write_text(text)

    def validate(self, *numbers, severity="ERROR"):
        chosen = self.root / "chosen"
        for old in chosen.iterdir():
            old.unlink()
        for number in numbers:
            (chosen / f"leaf-0{number}.yaml").symlink_to(self.root / f"all/leaf-0{number}.yaml")
        result = subprocess.run([sys.executable, str(SCRIPT), "--dir", str(chosen), "--topology-dir", str(self.root / "all"), "--json"],
                                capture_output=True, text=True, timeout=60)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["summary"]["total_files"], len(numbers))
        return [(issue["category"], sorted(issue["devices"])) for issue in answer["topology"]["issues"] if issue["severity"] == severity]

    def test_the_loopback_of_a_copied_leaf(self):
        self.assertEqual(self.validate(5), [])
        self.leaf(5, loopback="10.255.0.13")
        self.assertEqual(self.validate(5), [("Loopback IP Conflict", ["leaf-03", "leaf-05"])])
        self.assertEqual(self.validate(3), [("Loopback IP Conflict", ["leaf-03", "leaf-05"])])
        self.assertEqual(self.validate(1, 2, 3, 4, 5), [("Loopback IP Conflict", ["leaf-03", "leaf-05"])])
        # It is nothing that the others have to do with
        self.assertEqual(self.validate(1), [])

    def test_the_other_things_that_only_two_files_show(self):
        self.leaf(4, l3vni=104002)
        self.assertEqual(self.validate(4), [("VRF L3VNI Mismatch", ["leaf-04"])])
        # One among many is the wrong one, and the others have nothing to repair
        self.assertEqual(self.validate(1), [])
        self.assertEqual(self.validate(1, 2, 3, 4, 5), [("VRF L3VNI Mismatch", ["leaf-04"])])
        for number in (1, 2, 3):
            (self.root / f"all/leaf-0{number}.yaml").unlink()
        self.assertEqual(self.validate(5), [("VRF L3VNI Mismatch", ["leaf-04", "leaf-05"])])

    def test_what_can_be_right_is_a_warning(self):
        """The address of a rendezvous point is on every spine, and a second fabric counts its VNIs itself."""
        for number in (1, 2):
            self.leaf(number)
            path = self.root / f"all/leaf-0{number}.yaml"
            path.write_text(path.read_text().replace("            10.255.1.1", "            10.255.255.1/32: {}\n            10.255.1.1", 1))
        for number in (4, 5):
            self.leaf(number, l3vni=104002)
        self.assertEqual(self.validate(1, 2, 3, 4, 5), [])
        self.assertEqual(self.validate(1, severity="WARNING"),
                         [("Loopback IP Conflict", ["leaf-01", "leaf-02"]), ("MLAG Configuration", ["leaf-01"]),
                          ("VRF L3VNI Mismatch", [f"leaf-0{number}" for number in range(1, 6)])])
        # One that a device calls itself by is not, however many others it has
        self.leaf(2, second="10.255.1.13")
        self.leaf(5, loopback="10.255.0.14", l3vni=104002)
        self.assertEqual(self.validate(1, 2, 3, 4, 5), [("Loopback IP Conflict", ["leaf-02", "leaf-03"]), ("Loopback IP Conflict", ["leaf-04", "leaf-05"])])

    def test_an_ipv6_address_of_its_own_does_not_excuse_a_copied_ipv4_one(self):
        """The router ID that a switch takes for itself is that IPv4 address."""
        for number in (1, 2):
            self.leaf(number, loopback="10.255.0.9", second=f"2001:db8::{number}")
            path = self.root / f"all/leaf-0{number}.yaml"
            path.write_text(path.read_text().replace("router-id: 10.255.0.9", "router-id: auto")
                            .replace(f"router-id: 2001:db8::{number}", "router-id: auto")
                            .replace("address: 10.255.0.9", f"address: 10.255.2.{number}"))
        self.assertEqual(self.validate(2), [("Loopback IP Conflict", ["leaf-01", "leaf-02"])])

    def test_the_short_reading_finds_what_the_long_one_does(self):
        files = [self.root / "all/leaf-01.yaml"]
        for name, text in (("marked", "---\n" + files[0].read_text()),
                           ("flow", '[{"header": {}}, {"set": {"interface": {"lo": {"ip": {"address": {"192.0.2.1/32": {}}}}, "swp1": {}}}}]\n'),
                           ("wide", "-   set:\n        interface:\n            swp1:\n                description: x\n\n            lo:\n                ip:\n"
                                    "                    address:\n                        192.0.2.2/32: {}\n        vrf:\n            BLUE:\n                evpn:\n"
                                    "                    vni:\n                        4001: {}\n"),
                           ("empty", ""), ("no-ports", "- set:\n    system:\n      hostname: x\n")):
            files.append(self.root / f"{name}.yaml")
            files[-1].write_text(text)
        for path in files:
            facts = []
            for load in (nv_validate.load_yaml, nv_validate.load_identity):
                analyzer = nv_validate.TopologyAnalyzer()
                analyzer.add_device("x", nv_validate.expand_names(load(path)))
                facts.append({key: value for key, value in analyzer.report.devices.get("x", {}).items() if key != "vlan_vni"})
            with self.subTest(path.name):
                self.assertEqual(facts[0], facts[1])
        self.assertEqual(facts[0].get("loopback_ips"), [])


if __name__ == "__main__":
    unittest.main()
