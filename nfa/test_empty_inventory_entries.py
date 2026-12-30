#!/usr/bin/env python3
"""A name with nothing under it in a vars file is an empty entry for the pages.

YAML reads `VLANS:` without anything below as null. One such profile, VRF or
port in a file that was edited by hand stopped Fabric Config for every device
("'NoneType' object has no attribute 'keys'"), the VLAN Report, the BGP profiles
of the VRF Report, and Fabric Exit. A dialog that saved below such a name
refused with "argument of type 'NoneType' is not iterable".
"""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from fabric_inventory import filled  # noqa: E402
from fabric_transactions import yaml11_guard  # noqa: E402
from test_dhcp_multi_pool import shell_function  # noqa: E402

API = (ROOT / "html/fabric-api.sh").read_text(encoding="utf-8")
FILES = {
    "inventory.ini": "[leafs]\nleaf1 ansible_host=192.0.2.1\n",
    "group_vars/all/bgp_profiles.yaml": """
bgp_profiles:
  NOTHING:
  NO_GROUPS:
    peer_groups:
    ipv4_unicast_af:
  EMPTY_GROUP:
    peer_groups:
      External:
    ipv4_unicast_af:
      route_import:
  NO_PEERS:
    peer_groups:
      External:
        peers:
    ipv4_unicast_af:
      route_import:
        from_vrf:
        route_map: RM
""",
    "group_vars/all/vlan_profiles.yaml": """
vlan_profiles:
  NOTHING:
  NO_VLANS:
    vlans:
  EMPTY_VLAN:
    vrr:
    vlans:
      100:
  FULL:
    vlans:
      200: {vrf: A}
""",
    "group_vars/all/sw_port_profiles.yaml": "sw_port_profiles:\n  NOTHING:\n  FULL:\n    access_vlan: 200\n",
    "host_vars/leaf1.yaml": """
lo_ip:
vtep:
vlan_templates:
vrfs:
  A:
  B:
    bgp:
  C:
    bgp:
      bgp_profile: EMPTY_GROUP
      peers:
        192.0.2.9:
interfaces:
  swp1:
  swp2:
    subinterfaces:
      600:
bonds:
  bond1:
evpn_mh:
""",
    "host_vars/leaf2.yaml": "vtep: {state: true}\nvrfs:\ninterfaces:\nbonds:\n",
}


class EmptyEntryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name, text in FILES.items():
            path = self.root / "inventory" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def run_shell(self, script):
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, cwd=ROOT,
                                env={**os.environ, "ANSIBLE_DIR": str(self.root), "NFA_DIR": str(ROOT / "nfa"),
                                     "DEVICE_HOSTNAME": "leaf1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(answer["success"], answer)
        self.assertNotIn("warning", answer)
        return answer

    def function(self, name):
        shared = API[API.index("NFA_REF_SCAN_DEF='"):]
        return self.run_shell(shared[:shared.index("'\n", len("NFA_REF_SCAN_DEF='")) + 2] + shell_function(API, name) + name)

    def action(self, name):
        start = API.index("    %s)\n" % name)
        start = API.index("python3 << 'PYTHON'\n", start)
        return self.run_shell(API[start:API.index("\nPYTHON\n", start) + 8])

    def test_the_device_opens(self):
        start = API.index("\nget_device() {\n")
        start = API.index("python3 << 'PYTHON'\n", start)
        answer = self.run_shell(API[start:API.index("\nPYTHON\n", start) + 8])
        self.assertEqual(answer["config"]["vrfs"]["A"], {})
        self.assertEqual(answer["config"]["vrfs"]["B"], {"bgp": {}})
        # The page knows a port without a value: it opens for a profile, not for an address
        self.assertEqual(answer["config"]["interfaces"], {"swp1": None, "swp2": {"subinterfaces": {"600": None}}})
        self.assertEqual(answer["config"]["bonds"], {"bond1": {}})
        # Not configured is not the same as configured with nothing
        self.assertIsNone(answer["config"]["evpn_mh"])
        self.assertEqual(sorted(answer["vlan_profiles"]), ["EMPTY_VLAN", "FULL"])
        self.assertEqual(answer["port_profiles"]["NOTHING"], {})

    def test_the_lists_of_profiles_hold_no_null(self):
        for name, key in (("get_vlan_report", "vlan_profiles"), ("get_vlan_profiles", "vlan_profiles"),
                          ("get_port_profiles", "port_profiles"), ("get_bgp_profiles", "bgp_profiles")):
            with self.subTest(reader=name):
                profiles = self.function(name)[key]
                self.assertEqual(profiles["NOTHING"], {})
                self.assertNotIn(None, profiles.values())
        self.assertEqual(self.function("get_bgp_profiles")["bgp_profiles"]["EMPTY_GROUP"]["peer_groups"], {"External": {}})

    def test_the_other_readers_answer(self):
        self.assertEqual(self.function("get_leaking_vrfs")["vrfs"], [])
        self.assertEqual(sorted(vrf["name"] for vrf in self.function("get_available_vrfs")["vrfs"]), ["A", "B", "C"])
        self.assertEqual(self.action('"get-leaking-targets"')["leaking_map"], {})
        self.assertEqual([d["hostname"] for d in self.action("list-vtep-devices")["devices"]], ["leaf2"])
        answer = self.action("list-external-peers")
        self.assertEqual([(p["device"], p["vrf"], p["remote_peer"]) for p in answer["peers"]], [("leaf1", "C", "192.0.2.9")])
        self.assertEqual(sorted(answer["bgp_profiles"]), ["EMPTY_GROUP", "NO_PEERS"])

    def test_a_writer_adds_to_an_empty_block_and_leaves_the_others(self):
        from ruamel.yaml import YAML

        text = ("# leaf1\ndhcp_relay:\nvrfs:   # none yet\n  A:\n  B:\n    bgp:\ninterfaces:\nbonds:\n"
                "  bond1:   # to the server\n  bond2:\nevpn_mh:\nlo_ip:\n")
        writer = YAML()
        writer.preserve_quotes = True
        yaml11_guard(writer)
        document = writer.load(text)
        self.assertNotIn("swp9", document["interfaces"])
        self.assertIsNone(document["evpn_mh"])

        def written():
            stream = io.StringIO()
            writer.dump(document, stream)
            return stream.getvalue()

        self.assertEqual(written(), text)
        document["interfaces"]["swp2"] = {"sw_port_profile": "SERVER"}
        document["dhcp_relay"].append({"vrf": "B"})
        document["vrfs"]["B"]["bgp"]["bgp_profile"] = "BLUE"
        expected = text.replace("dhcp_relay:\n", "dhcp_relay:\n- vrf: B\n").replace(
            "    bgp:\n", "    bgp:\n      bgp_profile: BLUE\n").replace(
            "interfaces:\n", "interfaces:\n  swp2:\n    sw_port_profile: SERVER\n")
        self.assertEqual(written(), expected)
        # What was written can be changed further, and emptied again
        del document["interfaces"]["swp2"]
        document["dhcp_relay"].clear()
        del document["vrfs"]["B"]["bgp"]["bgp_profile"]
        self.assertEqual(written(), text)

    def test_a_document_without_empty_entries_stays_as_it_is(self):
        document = yaml.safe_load("vrfs: {A: {l3vni: 1, note: , bgp: {peers: [swp1]}}}\nlo_ip:\nvlan_templates: [x]\n")
        self.assertEqual(filled(document), document)
        self.assertIsNone(filled(document)["vrfs"]["A"]["note"])


if __name__ == "__main__":
    unittest.main()
