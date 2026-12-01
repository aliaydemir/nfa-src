#!/usr/bin/env python3
"""update-interface in fabric-api.sh: a port written without a value.

A hand-written host file may name a port and give it no value (swp30:). The
role renders such a port, Fabric Config lists it and opens Edit Interface for
it, and every mode of that dialog answered a Python TypeError, as did Create
Subinterface on such a parent. The port is edited as an empty mapping: a
save that sets nothing leaves the file byte for byte as it was, and a save
that sets a key writes the keys under the port, with the comment on its line
and the lines that follow it where they were.
"""

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml as pyyaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_ansible_config_interface_edit import UPDATE_INTERFACE_BODY, run_action  # noqa: E402

# Hand-written layout: document marker, aligned values, a list indented under
# its key. swp30 has no value, a comment on its line and lines behind it.
HOST_FILE = textwrap.dedent("""\
    ---
    h_name:  leaf-a1
    lo_ip:   10.0.0.11/32

    bonds:
      bond1:
        bond_members:
          - swp1
    interfaces:
      swp1:
        description: to_srv-01
      swp30:   # spare, cabled later

      # uplinks
      swp41:
        breakout: 2x
""")


class ValuelessPortTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        host_vars = self.ansible_dir / "inventory" / "host_vars"
        host_vars.mkdir(parents=True)
        self.host_file = host_vars / "leaf-a1.yaml"
        self.host_file.write_text(HOST_FILE)

    def save(self, **fields):
        post = {"device": "leaf-a1", "interface_name": "swp30"}
        post.update(fields)
        return run_action(UPDATE_INTERFACE_BODY, post, self.ansible_dir)

    def stored(self):
        return pyyaml.safe_load(self.host_file.read_text())

    def assert_rest_of_file_kept(self):
        before, after = pyyaml.safe_load(HOST_FILE), self.stored()
        for data in (before, after):
            data["interfaces"].pop("swp30")
            data["bonds"]["bond1"]["bond_members"] = [
                m for m in data["bonds"]["bond1"]["bond_members"] if m != "swp30"]
        self.assertEqual(after, before)
        lines = self.host_file.read_text().splitlines()
        port = lines.index("  swp30:   # spare, cabled later")
        uplinks = lines.index("  # uplinks")
        # The keys of the port stand between its line and the lines behind it
        self.assertEqual(lines[uplinks - 1], "")
        self.assertEqual(lines[uplinks + 1], "  swp41:")
        for line in lines[port + 1:uplinks - 1]:
            self.assertTrue(line.startswith("    "), line)

    def test_untouched_save_is_accepted_and_leaves_the_file(self):
        # What Edit Interface posts for the port when Save is pressed untouched
        result = self.save(interface_type="l2", description="", profile="", previous_bond="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.host_file.read_text(), HOST_FILE)

    def test_untouched_breakout_save_leaves_the_file(self):
        result = self.save(interface_type="breakout", description="", breakout="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.host_file.read_text(), HOST_FILE)

    def test_l2_edit_is_written_under_the_port(self):
        result = self.save(interface_type="l2", description="to_srv-30",
                           profile="ACCESS_VLAN_102", previous_bond="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.stored()["interfaces"]["swp30"],
                         {"sw_port_profile": "ACCESS_VLAN_102", "description": "to_srv-30"})
        self.assert_rest_of_file_kept()

    def test_l3_edit_is_written_under_the_port(self):
        result = self.save(interface_type="l3", description="", ip="10.9.9.1/31",
                           vrf="", previous_bond="")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.stored()["interfaces"]["swp30"], {"ip": "10.9.9.1/31"})
        self.assert_rest_of_file_kept()

    def test_breakout_edit_is_written_under_the_port(self):
        result = self.save(interface_type="breakout", description="", breakout="2x")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.stored()["interfaces"]["swp30"], {"breakout": "2x"})
        self.assert_rest_of_file_kept()

    def test_port_joins_a_bond_and_stays_without_a_value(self):
        result = self.save(interface_type="bond-member", description="", target_bond="bond1")
        self.assertTrue(result.get("success"), result)
        stored = self.stored()
        self.assertEqual(stored["bonds"]["bond1"]["bond_members"], ["swp1", "swp30"])
        self.assertIsNone(stored["interfaces"]["swp30"])
        self.assert_rest_of_file_kept()

    def test_port_joins_a_bond_with_a_description(self):
        result = self.save(interface_type="bond-member", description="to srv-9", target_bond="bond1")
        self.assertTrue(result.get("success"), result)
        stored = self.stored()
        self.assertEqual(stored["bonds"]["bond1"]["bond_members"], ["swp1", "swp30"])
        self.assertEqual(stored["interfaces"]["swp30"], {"description": "to srv-9"})
        self.assert_rest_of_file_kept()

    def test_subinterface_is_created_on_the_port(self):
        result = self.save(interface_name="swp30.100", interface_type="subif", vlan_id="100",
                           ip="10.9.9.3/31", vrf="", description="to_fw", create=True)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.stored()["interfaces"]["swp30"], {"subinterfaces": {
            "100": {"vlan": 100, "ip": "10.9.9.3/31", "description": "to_fw"}}})
        self.assert_rest_of_file_kept()

    def test_a_refused_save_leaves_the_file(self):
        result = self.save(interface_type="l3", description="", ip="not-an-ip",
                           vrf="", previous_bond="")
        self.assertFalse(result.get("success"), result)
        self.assertIn("Invalid IP", result.get("error", ""))
        self.assertEqual(self.host_file.read_text(), HOST_FILE)


if __name__ == "__main__":
    unittest.main()
