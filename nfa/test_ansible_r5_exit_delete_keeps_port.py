#!/usr/bin/env python3
"""Deleting a Fabric Exit peer takes its sub-interface and leaves the port.

delete-external-peer removed the parent port as well when the sub-interface
was its only key. add-external-peer gives a port it creates a description, so
a port without any other key was in the file before the peer: hand-written,
or written without a value (swp3:), which Fabric Exit accepts as a parent.
Adding a peer there and deleting it again took the port out of the file and
out of the generated config (the role renders swp3: as a plain port), and
with it the comment lines that follow the port and introduce the next one.

The port now stays, as an empty mapping when nothing else is in it (the way
delete-subinterface leaves it), and the comment lines that follow the
sub-interface stay in the file.

Made-up names and documentation address ranges. The Python of each action is
taken verbatim from html/fabric-api.sh.
"""

from __future__ import annotations

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml as pyyaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_ansible_yamltyping_actions import _body, run_action  # noqa: E402

ADD_EXTERNAL_PEER = _body("    add-external-peer)")
DELETE_EXTERNAL_PEER = _body("    delete-external-peer)")

BGP_PROFILES = textwrap.dedent("""\
    bgp_profiles:
      TENANT:
        peer_groups:
          External:
            peer_type: external
    """)
# Hand-written layout: document marker, aligned values, a comment block in
# front of the uplinks. {peer} and {port} are filled in by each test.
EDGE = textwrap.dedent("""\
    ---
    h_name:  edge-01

    vrfs:
      default: {{}}
      BLUE:
        l3vni: 4001
        bgp:
          bgp_profile: TENANT
          peers:
            198.51.100.1:
              peer_group: External
    {peer}
    interfaces:
      swp1:
        description:  wan
        subinterfaces:
          1001:
            ip: 198.51.100.0/31
            vlan: 1001
            vrf: BLUE
    {port}
      # uplinks
      # (two spines)
      swp49:
        description:  spine-01
      swp50:
        description:  spine-02
    """)
PEER3 = "        198.51.100.3:\n          peer_group: External\n"
SUB_1002 = ("      1002:\n        ip: 198.51.100.2/31\n"
            "        vlan: 1002\n        vrf: BLUE\n")
SUB_1003 = ("      1003:\n        ip: 198.51.100.4/31\n"
            "        vlan: 1003\n        vrf: BLUE\n")
REQUEST = {"device": "edge-01", "vrf": "BLUE", "interface": "swp3.1002", "remote_peer": "198.51.100.3"}


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ansible_dir = Path(tmp.name)
        inventory = self.ansible_dir / "inventory"
        (inventory / "host_vars").mkdir(parents=True)
        group = inventory / "group_vars" / "all"
        group.mkdir(parents=True)
        (inventory / "inventory.ini").write_text("[edge]\nedge-01 ansible_host=192.0.2.1\n")
        (group / "bgp_profiles.yaml").write_text(BGP_PROFILES)
        self.host = inventory / "host_vars" / "edge-01.yaml"

    def write(self, port, peer=PEER3):
        self.host.write_text(EDGE.format(peer=peer, port=port))

    def ok(self, body, request):
        result = run_action(body, request, self.ansible_dir)
        self.assertIs(result.get("success"), True, result)
        return result

    def data(self):
        return pyyaml.safe_load(self.host.read_text())

    def assert_peer_and_subinterface_gone(self, result):
        self.assertIs(result["peer_removed"], True)
        self.assertIs(result["subinterface_removed"], True)
        data = self.data()
        self.assertEqual(list(data["vrfs"]["BLUE"]["bgp"]["peers"]), ["198.51.100.1"])
        self.assertNotIn("1002", self.host.read_text())
        return data

    def assert_lines_around_the_port_stay(self):
        """The comment block is still what introduces swp49, behind swp3."""
        text = self.host.read_text()
        self.assertRegex(text, r"\n\n  # uplinks\n  # \(two spines\)\n  swp49:\n")
        self.assertLess(text.index("\n  swp3:"), text.index("# uplinks"))
        self.assertEqual(list(self.data()["interfaces"]), ["swp1", "swp3", "swp49", "swp50"])


class DeleteKeepsThePortTest(Inventory):
    def test_add_then_delete_on_a_port_without_a_value_leaves_the_port(self):
        self.write("  swp3:   # spare, cabled later\n", peer="")
        self.ok(ADD_EXTERNAL_PEER, {"device": "edge-01", "vrf": "BLUE", "interface": "swp3.1002", "vlan_id": 1002,
                                    "local_ip": "198.51.100.2/31", "remote_peer": "198.51.100.3"})
        self.assertIn(1002, self.data()["interfaces"]["swp3"]["subinterfaces"])
        data = self.assert_peer_and_subinterface_gone(self.ok(DELETE_EXTERNAL_PEER, REQUEST))
        # the role renders a port without a key as a plain port, {} or no value
        self.assertIn(data["interfaces"]["swp3"], ({}, None))
        self.assertRegex(self.host.read_text(), r"\n  swp3:.*# spare, cabled later\n")
        self.assert_lines_around_the_port_stay()

    def test_hand_written_port_that_holds_only_the_sub_interface_stays(self):
        self.write("  swp3:   # to the firewall\n    subinterfaces:\n" + SUB_1002)
        data = self.assert_peer_and_subinterface_gone(self.ok(DELETE_EXTERNAL_PEER, REQUEST))
        self.assertEqual(data["interfaces"]["swp3"], {})
        self.assertRegex(self.host.read_text(), r"\n  swp3: \{\} +# to the firewall\n")
        self.assert_lines_around_the_port_stay()

    def test_port_with_a_key_of_its_own_loses_only_the_subinterfaces_key(self):
        self.write("  swp3:\n    description: fw\n    subinterfaces:\n" + SUB_1002)
        data = self.assert_peer_and_subinterface_gone(self.ok(DELETE_EXTERNAL_PEER, REQUEST))
        self.assertEqual(data["interfaces"]["swp3"], {"description": "fw"})
        self.assert_lines_around_the_port_stay()

    def test_other_sub_interface_of_the_port_stays(self):
        self.write("  swp3:\n    subinterfaces:\n" + SUB_1003 + SUB_1002)
        data = self.assert_peer_and_subinterface_gone(self.ok(DELETE_EXTERNAL_PEER, REQUEST))
        self.assertEqual(data["interfaces"]["swp3"],
                         {"subinterfaces": {1003: {"ip": "198.51.100.4/31", "vlan": 1003, "vrf": "BLUE"}}})
        self.assert_lines_around_the_port_stay()

    def test_peer_is_deleted_when_the_named_port_has_no_value(self):
        # A row the page still holds after the sub-interface was taken out of
        # the file by hand: the peer goes, the port stays as it is written
        self.write("  swp3:   # spare, cabled later\n")
        result = self.ok(DELETE_EXTERNAL_PEER, REQUEST)
        self.assertIs(result["peer_removed"], True)
        self.assertIs(result["subinterface_removed"], False)
        data = self.data()
        self.assertEqual(list(data["vrfs"]["BLUE"]["bgp"]["peers"]), ["198.51.100.1"])
        self.assertIsNone(data["interfaces"]["swp3"])
        self.assertIn("\n  swp3:   # spare, cabled later\n", self.host.read_text())
        self.assert_lines_around_the_port_stay()


if __name__ == "__main__":
    unittest.main()
