#!/usr/bin/env python3
"""Edit VLAN and Edit BGP Profile: a save that changes nothing writes nothing.

roles/nvue_yaml reads an absent ipv6, vrr.state and peer-group enable_evpn as
off. A dialog that is opened and saved as it is shown therefore adds no
ipv6: false to an SVI, no vrr block to an L2-only profile, and takes no
explicit enable_evpn: false away from a peer group. A key is still written
when the save changes what the role reads.
"""

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

# Imported as modules: a test class imported by name would be collected and
# run a second time from this file
import test_ansible_vlan_update as vlan_update  # noqa: E402
import test_ansible_vrf_bgp_profile_edit as bgp_profile_edit  # noqa: E402
from test_fabric_api_integrity import run_action  # noqa: E402


class UnchangedVlanSaveTest(vlan_update.UpdateVlanTest):
    def test_ipv4_svi_gets_no_ipv6_key(self):
        for name in ("V4_NO_VNI", "V4_VNI"):
            with self.subTest(profile=name):
                vlan_id, fields = self.unchanged_form(name)
                before = self.file.read_bytes()
                result = self.post(name, vlan_id, **fields)
                self.assertTrue(result.get("success"), result)
                self.assertEqual(self.profiles()[name], self.before[name])
                self.assertEqual(self.file.read_bytes(), before)

    def test_l2_only_profile_gets_no_vrr_block(self):
        before = self.file.read_bytes()
        result = self.post("L2_ONLY", 620, description="l2", l2vni=100620, svi_enabled=False, vrr_enabled=False)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["L2_ONLY"], self.before["L2_ONLY"])
        self.assertNotIn("vrr", self.profiles()["L2_ONLY"])
        self.assertEqual(self.file.read_bytes(), before)

    def test_vrr_state_written_the_ansible_way_keeps_its_spelling(self):
        # Ansible (YAML 1.1) reads yes as true; this loader returns the text
        text = self.file.read_text().replace(
            "  V4_VNI:\n    vrr:\n      state: true\n", "  V4_VNI:\n    vrr:\n      state: yes\n")
        self.assertIn("state: yes", text)
        self.file.write_text(text)
        self.before = self.profiles()
        vlan_id, fields = self.unchanged_form("V4_VNI")
        result = self.post("V4_VNI", vlan_id, **fields)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.file.read_text(), text)

    def test_l2_vlan_turned_into_an_svi_gets_ipv6_false_and_no_vrr_block(self):
        result = self.post("L2_ONLY", 620, description="l2", l2vni=100620, svi_enabled=True, vrr_enabled=False,
                           vrf="mgt", gateway_ip="203.0.113.1/24")
        self.assertTrue(result.get("success"), result)
        profile = self.profiles()["L2_ONLY"]
        self.assertEqual(profile["vlans"][620], {
            "description": "l2", "l2vni": 100620, "vrf": "mgt", "ipv6": False, "ip": "203.0.113.1/24"})
        # VRR stays off: the profile had no vrr block and gets none
        self.assertNotIn("vrr", profile)

    def test_vrr_switched_off_is_written(self):
        result = self.post("V4_VNI", 610, description="bmc", l2vni=100610, svi_enabled=True,
                           vrr_enabled=False, vrf="mgt", gateway_ip="198.51.100.1/24")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["V4_VNI"]["vrr"], {"state": False})

    def test_vrr_switched_on_is_written(self):
        result = self.post("L2_ONLY", 620, description="l2", l2vni=100620, svi_enabled=True, vrr_enabled=True,
                           vrf="mgt", vrr_vip="203.0.113.1/24", even_ip="203.0.113.2/24", odd_ip="203.0.113.3/24")
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["L2_ONLY"]["vrr"], {"state": True})


class UnchangedPeerGroupEvpnTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.file = self.ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml"
        self.file.parent.mkdir(parents=True)

    def profiles(self):
        return YAML(typ="safe").load(self.file.read_text())["bgp_profiles"]

    def save(self, name, **form):
        # The fields saveBgpProfile() posts; every checkbox unticked unless given
        post = {"original_name": name, "profile_name": name, "redistribute_connected": False,
                "redistribute_static": False, "export_to_evpn_type5": False, "enable_evpn": False,
                "peer_groups": {}, "removed_peer_groups": []}
        post.update(form)
        return run_action(bgp_profile_edit.UPDATE_BGP_PROFILE_BODY, post, self.ansible_dir)

    def stored(self, value):
        self.file.write_text(textwrap.dedent(f"""\
            bgp_profiles:
              BORDER:
                peer_groups:
                  External:
                    description: x
                    peer_type: external
                    enable_evpn: {value}
        """))
        return self.file.read_text()

    def posted(self, enable_evpn):
        return {"External": {"peer_type": "external", "enable_bfd": False, "enable_evpn": enable_evpn,
                             "description": "x"}}

    def test_explicit_false_stays(self):
        for value in ("false", "no", "off"):
            with self.subTest(stored=value):
                text = self.stored(value)
                result = self.save("BORDER", peer_groups=self.posted(False))
                self.assertIs(result["success"], True, result)
                self.assertEqual(self.file.read_text(), text)

    def test_stored_on_is_removed_when_the_form_switches_it_off(self):
        for value in ("true", "yes"):
            with self.subTest(stored=value):
                self.stored(value)
                result = self.save("BORDER", peer_groups=self.posted(False))
                self.assertIs(result["success"], True, result)
                self.assertNotIn("enable_evpn", self.profiles()["BORDER"]["peer_groups"]["External"])

    def test_stored_on_stays_on(self):
        text = self.stored("true")
        result = self.save("BORDER", peer_groups=self.posted(True))
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.file.read_text(), text)


if __name__ == "__main__":
    unittest.main()
