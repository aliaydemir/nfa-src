#!/usr/bin/env python3
"""A plain y or n of a %YAML 1.1 file stays the text it is for Ansible.

Under a %YAML 1.1 directive ruamel resolves the one-letter y, Y, n and N of
the YAML 1.1 type list as booleans. PyYAML never did, so for Ansible and the
read actions they are text, and true in a template. The guarded instance
read lacp_bypass: n as False: a save of anything else in the file wrote it
back as false, which takes lacp-bypass out of the next generated config of a
bond nobody edited, and Edit Bond saved untouched wrote true over it. With
the box unticked the save was reported and nothing was written, because the
request asked for the state the writer believed the file to hold. The same
for soft_reconfiguration of an external peer.

The guard now reads the booleans of such a document the way PyYAML does.

The actions' Python is taken verbatim from html/fabric-api.sh.
"""

from __future__ import annotations

import io
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml as pyyaml
from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fabric_transactions as tx  # noqa: E402
from test_ansible_yamltyping_actions import _body, run_action  # noqa: E402

ONE_LETTER = ("y", "Y", "n", "N")
# What PyYAML takes as a boolean, and near misses that are text for it
SPELLINGS = ONE_LETTER + (
    "yes", "Yes", "YES", "no", "No", "NO", "on", "On", "ON", "off", "Off", "OFF",
    "true", "True", "TRUE", "false", "False", "FALSE",
    "yEs", "nO", "oN", "tRue", "ye", "of", "t", "f", "T", "F", "o", "O", "0", "1")
V11 = "%YAML 1.1\n---\n"

BODY = _body("    update-interface)")
# Hand-written layout: aligned values, lists under their key
HOST = textwrap.dedent("""\
    {head}h_name:  leaf1
    lo_ip:   192.0.2.11/32

    bonds:
      bond_a:
        description: to_srv-a
        bond_members:
          - swp1
        sw_port_profile: ACCESS_100
      bond_n:
        description: to_srv-n
        bond_members:
          - swp2
        sw_port_profile: ACCESS_100
        lacp_bypass: n
      bond_y:
        description: to_srv-y
        bond_members:
          - swp3
        sw_port_profile: ACCESS_100
        lacp_bypass: y
      bond_no:
        description: to_srv-no
        bond_members:
          - swp4
        sw_port_profile: ACCESS_100
        lacp_bypass: no

    interfaces:
      swp1:
        description: to_srv-a
      swp2:
        description: to_srv-n
      swp3:
        description: to_srv-y
      swp4:
        description: to_srv-no
    """)
PORT_PROFILES = "sw_port_profiles:\n  ACCESS_100:\n    sw_port_mode: access\n"


def guarded():
    yaml = YAML()
    yaml.preserve_quotes = True
    return tx.yaml11_guard(yaml)


def dumped(yaml, document):
    stream = io.StringIO()
    yaml.dump(document, stream)
    return stream.getvalue()


class GuardReadsBooleansAsPyYAMLTest(unittest.TestCase):
    def test_a_boolean_is_what_pyyaml_reads_as_one(self):
        for head in (V11, "%YAML 1.1\n%TAG !e! tag:example.com,2000:\n---\n"):
            for spelling in SPELLINGS:
                source = head + "value: {0}\nitems:\n  - {0}\n{0}: key\n".format(spelling)
                with self.subTest(head=head, spelling=spelling):
                    want = pyyaml.safe_load(source)
                    got = guarded().load(source)
                    self.assertIs(isinstance(got["value"], bool), isinstance(want["value"], bool))
                    self.assertIs(isinstance(got["items"][0], bool), isinstance(want["items"][0], bool))
                    self.assertEqual([type(key) is bool for key in got], [type(key) is bool for key in want])

    def test_a_changed_document_keeps_every_value_for_pyyaml(self):
        for spelling in SPELLINGS:
            source = V11 + "value: {0}\nitems:\n  - {0}\n{0}: key\nname: a\n".format(spelling)
            with self.subTest(spelling=spelling):
                yaml = guarded()
                document = yaml.load(source)
                document["name"] = "changed"
                want = pyyaml.safe_load(source)
                want["name"] = "changed"
                self.assertEqual(pyyaml.safe_load(dumped(yaml, document)), want)

    def test_one_letter_scalars_are_written_back_as_they_stand(self):
        source = V11 + "a: y\nb: Y\nc: n\nd: N\ny: 1\nlist:\n  - n\n  - y\nname: a\n"
        yaml = guarded()
        document = yaml.load(source)
        self.assertEqual(dumped(yaml, document), source)
        document["name"] = "changed"
        # and the list stays indented the way the file has it
        self.assertEqual(dumped(yaml, document),
                         V11 + "a: y\nb: Y\nc: n\nd: N\ny: 1\nlist:\n  - n\n  - y\nname: changed\n")

    def test_truth_of_a_one_letter_scalar_is_the_one_ansible_sees(self):
        document = guarded().load(V11 + "a: n\nb: N\nc: y\nd: no\ne: yes\nf: off\n")
        self.assertEqual([tx.yaml11_truth(document[key]) for key in "abcdef"],
                         [True, True, True, False, True, False])

    def test_the_other_documents_of_the_instance_are_read_as_before(self):
        # Without the directive ruamel reads YAML 1.2: yes and no are text
        # there, and written back plain because the file held them
        plain = "flag: no\nletter: n\nname: b\n"
        for first in (V11 + "a: n\n", plain):
            with self.subTest(first=first):
                yaml = guarded()
                yaml.load(first)
                document = yaml.load(plain)
                self.assertEqual((document["flag"], document["letter"]), ("no", "n"))
                document["name"] = "changed"
                self.assertEqual(dumped(yaml, document), "flag: no\nletter: n\nname: changed\n")

    def test_a_string_the_request_adds_is_text_for_pyyaml(self):
        for added in ONE_LETTER + ("yes", "no", "on", "off"):
            with self.subTest(added=added):
                yaml = guarded()
                document = yaml.load(V11 + "name: a\n")
                document["description"] = added
                document["members"] = [added]
                read = pyyaml.safe_load(dumped(yaml, document))
                self.assertEqual((read["description"], read["members"]), (added, [added]))

    def test_an_instance_that_read_a_document_before_it_was_guarded(self):
        yaml = YAML()
        yaml.preserve_quotes = True
        self.assertIs(yaml.load(V11 + "a: n\n")["a"], False)  # ruamel by itself
        tx.yaml11_guard(yaml)
        document = yaml.load(V11 + "a: n\nname: a\n")
        self.assertEqual(document["a"], "n")
        document["name"] = "changed"
        self.assertEqual(dumped(yaml, document), V11 + "a: n\nname: changed\n")


class EditBondKeepsOneLetterValuesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        inventory = self.ansible_dir / "inventory"
        (inventory / "host_vars").mkdir(parents=True)
        (inventory / "group_vars" / "all").mkdir(parents=True)
        (inventory / "inventory.ini").write_text("[leaf]\nleaf1 ansible_host=192.0.2.11\n")
        (inventory / "group_vars" / "all" / "sw_port_profiles.yaml").write_text(PORT_PROFILES)
        self.host = inventory / "host_vars" / "leaf1.yaml"

    def save(self, head, bond, **changed):
        self.host.write_text(HOST.format(head=head))
        # What Edit Bond sends for a bond it shows as stored: the page gets
        # the values PyYAML reads and ticks LACP Bypass for every true one
        stored = pyyaml.safe_load(self.host.read_text())["bonds"][bond]
        request = {"device": "leaf1", "interface_name": bond, "interface_type": "bond",
                   "description": stored["description"], "profile": stored["sw_port_profile"],
                   "bond_members": stored["bond_members"], "evpn_mh_id": "",
                   "lacp_bypass": bool(stored.get("lacp_bypass"))}
        result = run_action(BODY, dict(request, **changed), self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        return self.host.read_text()

    def bypass(self):
        bonds = pyyaml.safe_load(self.host.read_text())["bonds"]
        return {name: bond.get("lacp_bypass") for name, bond in bonds.items()}

    def test_a_save_of_another_bond_leaves_the_values_as_ansible_reads_them(self):
        for head in (V11, "---\n", ""):
            with self.subTest(head=head):
                written = self.save(head, "bond_a", description="to_srv-a-new")
                self.assertIn("description: to_srv-a-new\n", written)
                # 'n' is text, and true for bonding_ports.j2
                self.assertEqual(self.bypass(), {"bond_a": None, "bond_n": "n", "bond_y": "y", "bond_no": False})
                self.assertIn("    lacp_bypass: n\n", written)
                self.assertIn("    lacp_bypass: y\n", written)

    def test_a_bond_saved_untouched_leaves_the_file_as_it_is(self):
        for head in (V11, "---\n", ""):
            for bond in ("bond_n", "bond_y", "bond_no", "bond_a"):
                with self.subTest(head=head, bond=bond):
                    self.assertEqual(self.save(head, bond), HOST.format(head=head))

    def test_unticking_the_box_takes_the_key_out(self):
        for head in (V11, ""):
            with self.subTest(head=head):
                self.save(head, "bond_n", lacp_bypass=False)
                self.assertEqual(self.bypass(), {"bond_a": None, "bond_n": None, "bond_y": "y", "bond_no": False})

    def test_ticking_the_box_writes_true(self):
        for head in (V11, ""):
            with self.subTest(head=head):
                self.save(head, "bond_no", lacp_bypass=True)
                self.assertEqual(self.bypass(), {"bond_a": None, "bond_n": "n", "bond_y": "y", "bond_no": True})


UPDATE_EXTERNAL_PEER = _body("    update-external-peer)")
BGP_PROFILES = "bgp_profiles:\n  TENANT:\n    peer_groups:\n      External:\n        peer_type: external\n"
EDGE = textwrap.dedent("""\
    {head}h_name:  edge-01

    vrfs:
      default: {{}}
      BLUE:
        l3vni: 4001
        bgp:
          bgp_profile: TENANT
          peers:
            198.51.100.1:
              peer_group: External
              soft_reconfiguration: n

    interfaces:
      swp1:
        description:  wan
        subinterfaces:
          1001:
            ip: 198.51.100.0/31
            vlan: 1001
            vrf: BLUE
    """)
PEER = {"device": "edge-01", "vrf": "BLUE", "original_peer": "198.51.100.1", "interface": "swp1.1001",
        "original_interface": "swp1.1001", "local_ip": "198.51.100.0", "remote_peer": "198.51.100.1",
        "weight": None, "policy_name": None, "policy_direction": None, "bfd_enabled": False}


class ExternalPeerKeepsOneLetterFlagTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        inventory = self.ansible_dir / "inventory"
        (inventory / "host_vars").mkdir(parents=True)
        (inventory / "group_vars" / "all").mkdir(parents=True)
        (inventory / "inventory.ini").write_text("[edge]\nedge-01 ansible_host=192.0.2.7\n")
        (inventory / "group_vars" / "all" / "bgp_profiles.yaml").write_text(BGP_PROFILES)
        self.host = inventory / "host_vars" / "edge-01.yaml"

    def save(self, head, **changed):
        self.host.write_text(EDGE.format(head=head))
        result = run_action(UPDATE_EXTERNAL_PEER, dict(PEER, **changed), self.ansible_dir)
        self.assertTrue(result.get("success"), result)
        return pyyaml.safe_load(self.host.read_text())["vrfs"]["BLUE"]["bgp"]["peers"]["198.51.100.1"]

    def test_flag_the_request_confirms_stays_as_written(self):
        # 'n' is text, which the page shows switched on
        for head in (V11, "---\n"):
            with self.subTest(head=head):
                self.save(head, soft_reconfiguration=True)
                self.assertEqual(self.host.read_text(), EDGE.format(head=head))
                self.assertEqual(self.save(head, soft_reconfiguration=True, weight=200),
                                 {"peer_group": "External", "soft_reconfiguration": "n", "weight": 200})

    def test_switching_off_takes_the_key_out(self):
        for head in (V11, "---\n"):
            with self.subTest(head=head):
                self.assertEqual(self.save(head, soft_reconfiguration=False), {"peer_group": "External"})


if __name__ == "__main__":
    unittest.main()
