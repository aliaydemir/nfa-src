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

    def shaped(self, vrr_block, vlan_keys):
        """V4_VNI rewritten with another vrr block and other address keys."""
        text = self.file.read_text()
        start = text.index("  V4_VNI:\n")
        end = text.index("  V6_VRR:\n")
        text = (text[:start] + "  V4_VNI:\n" + vrr_block + "    vlans:\n      610:\n        description: bmc\n"
                "        l2vni: 100610\n" + vlan_keys + "        vrf: mgt\n" + text[end:])
        self.file.write_text(text)
        self.before = self.profiles()
        return text

    def as_shown(self, name):
        """What both dialogs post for a VLAN opened and saved untouched: Enable
        VRR is ticked from the VRR addresses, not from the profile vrr.state."""
        vlan_id, entry = next(iter(self.before[name]["vlans"].items()))
        vrr = bool(entry.get("vrr_vip") or entry.get("even_ip") or entry.get("odd_ip"))
        fields = {"description": entry["description"], "l2vni": entry.get("l2vni"), "svi_enabled": True,
                  "vrr_enabled": vrr, "vrf": entry.get("vrf", "default")}
        if vrr:
            fields.update({key: entry.get(key, "") for key in ("vrr_vip", "even_ip", "odd_ip", "vrr_vmac")})
        else:
            fields["gateway_ip"] = entry.get("ip", "")
        return vlan_id, fields

    def test_vrr_addresses_with_the_state_off_stay_off(self):
        # The role renders no VRR for these; the dialog opens with the box ticked
        addresses = ("        vrr_vip: 198.51.100.1/24\n        even_ip: 198.51.100.2/24\n"
                     "        odd_ip: 198.51.100.3/24\n")
        for name, block in (("state false", "    vrr:\n      state: false\n"), ("no vrr block", ""),
                            ("state no", "    vrr:\n      state: no\n")):
            with self.subTest(case=name):
                text = self.shaped(block, addresses)
                vlan_id, fields = self.as_shown("V4_VNI")
                self.assertIs(fields["vrr_enabled"], True)
                result = self.post("V4_VNI", vlan_id, **fields)
                self.assertTrue(result.get("success"), result)
                self.assertEqual(self.file.read_text(), text)

    def test_even_odd_pair_without_a_vrr_block_gets_none(self):
        before = self.file.read_bytes()
        vlan_id, fields = self.as_shown("PAIR_ONLY")
        result = self.post("PAIR_ONLY", vlan_id, **fields)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.file.read_bytes(), before)

    def test_single_gateway_with_the_state_on_keeps_it(self):
        text = self.shaped("    vrr:\n      state: true\n", "        ip: 198.51.100.1/24\n")
        vlan_id, fields = self.as_shown("V4_VNI")
        self.assertIs(fields["vrr_enabled"], False)
        result = self.post("V4_VNI", vlan_id, **fields)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.file.read_text(), text)

    def test_unticking_vrr_where_the_state_is_off_adds_no_block(self):
        self.shaped("", "        vrr_vip: 198.51.100.1/24\n        even_ip: 198.51.100.2/24\n"
                        "        odd_ip: 198.51.100.3/24\n")
        result = self.post("V4_VNI", 610, description="bmc", l2vni=100610, svi_enabled=True, vrr_enabled=False,
                           vrf="mgt", gateway_ip="198.51.100.1/24")
        self.assertTrue(result.get("success"), result)
        profile = self.profiles()["V4_VNI"]
        self.assertNotIn("vrr", profile)
        self.assertEqual(profile["vlans"][610], {"description": "bmc", "l2vni": 100610, "vrf": "mgt",
                                                 "ip": "198.51.100.1/24"})

    def test_first_vrr_vip_on_an_even_odd_pair_switches_the_state_on(self):
        # The box was ticked already (from the pair): the VIP renders only
        # with vrr.state on
        vlan_id, fields = self.as_shown("PAIR_ONLY")
        fields["vrr_vip"] = "192.0.2.1/29"
        result = self.post("PAIR_ONLY", vlan_id, **fields)
        self.assertTrue(result.get("success"), result)
        profile = self.profiles()["PAIR_ONLY"]
        self.assertEqual(profile["vrr"], {"state": True})
        self.assertEqual(profile["vlans"][3200]["vrr_vip"], "192.0.2.1/29")

    def test_svi_without_a_vrf_key_moved_to_another_vrf_gets_the_key(self):
        vlan_id, fields = self.as_shown("PAIR_ONLY")
        fields["vrf"] = "mgt"
        result = self.post("PAIR_ONLY", vlan_id, **fields)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["PAIR_ONLY"]["vlans"][3200]["vrf"], "mgt")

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
        # yes is on for Ansible; 1 and a word such as enabled are on for the role
        for value in ("true", "yes", "On", "1", "enabled"):
            with self.subTest(stored=value):
                text = self.stored(value)
                result = self.save("BORDER", peer_groups=self.posted(True))
                self.assertIs(result["success"], True, result)
                self.assertEqual(self.file.read_text(), text)

    def test_a_value_the_dialog_shows_as_on_can_be_switched_off(self):
        for value in ("1", "enabled", '"yes"'):
            with self.subTest(stored=value):
                self.stored(value)
                result = self.save("BORDER", peer_groups=self.posted(False))
                self.assertIs(result["success"], True, result)
                self.assertNotIn("enable_evpn", self.profiles()["BORDER"]["peer_groups"]["External"])

    def test_a_stored_off_can_be_switched_on(self):
        for value in ("false", "no", "off"):
            with self.subTest(stored=value):
                self.stored(value)
                result = self.save("BORDER", peer_groups=self.posted(True))
                self.assertIs(result["success"], True, result)
                self.assertIs(self.profiles()["BORDER"]["peer_groups"]["External"]["enable_evpn"], True)

    def test_new_peer_group_stores_evpn_only_when_it_is_on(self):
        self.stored("false")
        for wanted in (False, True):
            with self.subTest(enable_evpn=wanted):
                groups = dict(self.posted(False), **{"Transit": {"peer_type": "external", "enable_bfd": False,
                                                                 "enable_evpn": wanted}})
                result = self.save("BORDER", peer_groups=groups)
                self.assertIs(result["success"], True, result)
                group = self.profiles()["BORDER"]["peer_groups"]["Transit"]
                self.assertEqual(group.get("enable_evpn"), True if wanted else None)
                # the next round starts without the group
                self.stored("false")

    def bfd(self, value):
        self.file.write_text(textwrap.dedent(f"""\
            bgp_profiles:
              BORDER:
                peer_groups:
                  External:
                    peer_type: external
                    enable_bfd: {value}
        """))
        return self.file.read_text()

    def test_bfd_written_as_no_is_off_and_can_be_switched_on(self):
        # Ansible reads no as false: the dialog shows the box unticked
        for value in ("no", "off"):
            with self.subTest(stored=value):
                text = self.bfd(value)
                group = {"External": {"peer_type": "external", "enable_bfd": False, "enable_evpn": False}}
                result = self.save("BORDER", peer_groups=group)
                self.assertIs(result["success"], True, result)
                self.assertEqual(self.file.read_text(), text)

                group["External"]["enable_bfd"] = True
                result = self.save("BORDER", peer_groups=group)
                self.assertIs(result["success"], True, result)
                self.assertIs(self.profiles()["BORDER"]["peer_groups"]["External"]["enable_bfd"], True)

    def test_bfd_written_as_yes_is_on_and_keeps_its_spelling(self):
        text = self.bfd("yes")
        group = {"External": {"peer_type": "external", "enable_bfd": True, "enable_evpn": False}}
        result = self.save("BORDER", peer_groups=group)
        self.assertIs(result["success"], True, result)
        self.assertEqual(self.file.read_text(), text)


if __name__ == "__main__":
    unittest.main()
