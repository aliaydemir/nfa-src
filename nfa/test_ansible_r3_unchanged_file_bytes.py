#!/usr/bin/env python3
"""A save that changes nothing leaves the file byte for byte as it was.

ruamel lays a file out its own way when it writes it: the leading --- goes,
aligned values lose their spaces and indented lists move to the column of
their key. A dialog that is opened and saved untouched would so rewrite a
hand-written file, and git (and Fabric Deploy with it) would show the file
and its device as modified although nothing in it changed. The guard every
inventory writer puts on its ruamel instance writes a document that comes
out as it went in as the text it was read from.
"""

import io
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

import fabric_transactions  # noqa: E402
# Imported as modules: a test class imported by name would run a second time here
import test_ansible_vlan_update as vlan_update  # noqa: E402
import test_ansible_vrf_bgp_profile_edit as bgp_profile_edit  # noqa: E402
import test_ansible_r3_vlan_port_profile as port_profile  # noqa: E402
from test_fabric_api_integrity import run_action  # noqa: E402

# Hand-written layout: document marker, aligned values, lists indented under
# their key, a comment block between entries
HAND_WRITTEN = textwrap.dedent("""\
    ---
    # fabric-wide settings
    h_name:   leaf-a1
    lo_ip:    10.0.0.11/32

    vlan_templates:
      - VLAN_A      # servers
      - VLAN_B

    # uplinks
    interfaces:
      swp1:
        description:  to spine 1
        networks:
          - "{{ lo_ip }}"
""")


def guarded():
    yaml = YAML()
    yaml.preserve_quotes = True
    return fabric_transactions.yaml11_guard(yaml)


def dumped(yaml, document):
    stream = io.StringIO()
    yaml.dump(document, stream)
    return stream.getvalue()


class GuardTest(unittest.TestCase):
    def test_untouched_document_is_written_as_it_was_read(self):
        yaml = guarded()
        for source in (HAND_WRITTEN, io.StringIO(HAND_WRITTEN)):
            self.assertEqual(dumped(yaml, yaml.load(source)), HAND_WRITTEN)

    def test_the_layout_of_ruamel_differs_so_the_test_means_something(self):
        plain = YAML()
        plain.preserve_quotes = True
        self.assertNotEqual(dumped(plain, plain.load(HAND_WRITTEN)), HAND_WRITTEN)

    def test_changed_document_keeps_the_lines_the_change_did_not_reach(self):
        yaml, plain = guarded(), YAML()
        plain.preserve_quotes = True
        document, expected = yaml.load(HAND_WRITTEN), plain.load(HAND_WRITTEN)
        for doc in (document, expected):
            doc["interfaces"]["swp1"]["description"] = "to spine 2"
        text = dumped(yaml, document)
        # One line differs from the file, and it holds what ruamel wrote
        self.assertEqual(text, HAND_WRITTEN.replace("    description:  to spine 1\n",
                                                    "    description: to spine 2\n"))
        self.assertNotEqual(text, dumped(plain, expected))
        # the same data as the output of ruamel alone
        self.assertEqual(plain.load(text), plain.load(dumped(plain, expected)))

    def test_value_that_is_set_to_what_it_was_counts_as_untouched(self):
        # What a writer does that assigns every field of a form
        yaml = guarded()
        document = yaml.load(HAND_WRITTEN)
        document["lo_ip"] = "10.0.0.99/32"
        self.assertNotEqual(dumped(yaml, document), HAND_WRITTEN)
        document["lo_ip"] = "10.0.0.11/32"
        document["interfaces"]["swp1"]["description"] = "to spine 1"
        self.assertEqual(dumped(yaml, document), HAND_WRITTEN)

    def test_a_removed_comment_is_a_change(self):
        yaml = guarded()
        document = yaml.load(HAND_WRITTEN)
        # the same data without the comment of the first entry
        document["vlan_templates"] = list(document["vlan_templates"])
        text = dumped(yaml, document)
        self.assertNotIn("# servers", text)
        self.assertNotEqual(text, HAND_WRITTEN)

    def test_each_document_of_one_instance_is_judged_alone(self):
        yaml = guarded()
        other = "---\nvrfs:\n  red:   {}\n"
        first, second = yaml.load(HAND_WRITTEN), yaml.load(other)
        second["vrfs"]["blue"] = {}
        self.assertEqual(dumped(yaml, first), HAND_WRITTEN)
        self.assertEqual(dumped(yaml, second), "---\nvrfs:\n  red:   {}\n  blue: {}\n")

    def test_document_that_was_not_loaded_is_written_by_ruamel(self):
        yaml = guarded()
        self.assertEqual(dumped(yaml, {"vrfs": {"red": {}}}), "vrfs:\n  red: {}\n")

    def test_stream_opened_for_bytes_gets_bytes(self):
        yaml = guarded()
        stream = io.BytesIO()
        yaml.dump(yaml.load(HAND_WRITTEN), stream)
        self.assertEqual(stream.getvalue(), HAND_WRITTEN.encode())

    def test_added_yaml11_word_is_still_quoted(self):
        yaml = guarded()
        document = yaml.load(HAND_WRITTEN)
        document["interfaces"]["swp1"]["description"] = "no"
        self.assertIn('description: "no"', dumped(yaml, document))

    def test_atomic_writer_keeps_an_untouched_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kept, changed = root / "kept.yaml", root / "changed.yaml"
            kept.write_text(HAND_WRITTEN)
            changed.write_text(HAND_WRITTEN)
            yaml = guarded()
            with open(kept) as handle:
                first = yaml.load(handle)
            with open(changed) as handle:
                second = yaml.load(handle)
            second["lo_ip"] = "10.0.0.12/32"
            fabric_transactions.atomic_write_many(yaml, [(first, kept), (second, changed)], root)
            self.assertEqual(kept.read_text(), HAND_WRITTEN)
            # The changed file differs in the line that changed
            self.assertEqual(changed.read_text(),
                             HAND_WRITTEN.replace("lo_ip:    10.0.0.11/32\n", "lo_ip: 10.0.0.12/32\n"))


def hand_written(text):
    """The file as a person keeps it: document marker and aligned values."""
    out = "---\n" + text
    for key in ("description:", "l2vni:", "vrf:", "peer_type:", "sw_port_mode:"):
        out = out.replace(key + " ", key + "   ")
    return out


class UntouchedVlanSaveTest(vlan_update.UpdateVlanTest):
    def test_file_keeps_its_bytes(self):
        text = hand_written(self.file.read_text())
        self.assertNotEqual(text, self.file.read_text())
        self.file.write_text(text)
        self.before = self.profiles()
        for name in ("V4_NO_VNI", "V4_VNI"):
            with self.subTest(profile=name):
                vlan_id, fields = self.unchanged_form(name)
                result = self.post(name, vlan_id, **fields)
                self.assertTrue(result.get("success"), result)
                self.assertEqual(self.file.read_text(), text)

    def test_real_edit_is_written(self):
        self.file.write_text(hand_written(self.file.read_text()))
        self.before = self.profiles()
        vlan_id, fields = self.unchanged_form("V4_VNI")
        fields["description"] = "changed"
        result = self.post("V4_VNI", vlan_id, **fields)
        self.assertTrue(result.get("success"), result)
        self.assertEqual(self.profiles()["V4_VNI"]["vlans"][610]["description"], "changed")


class UntouchedBgpProfileSaveTest(unittest.TestCase):
    PROFILES = hand_written(textwrap.dedent("""\
        bgp_profiles:
          # tenant overlay
          EDGE:
            ipv4_unicast_af:
              redistribute_connected_routes: true
            peer_groups:
              External:
                peer_type: external
                description: wan
                peers:
                  - swp1      # first uplink
                  - swp2
    """))

    def test_file_keeps_its_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            ansible_dir = Path(tmp)
            file = ansible_dir / "inventory" / "group_vars" / "all" / "bgp_profiles.yaml"
            file.parent.mkdir(parents=True)
            file.write_text(self.PROFILES)
            post = {"original_name": "EDGE", "profile_name": "EDGE", "redistribute_connected": True,
                    "redistribute_static": False, "export_to_evpn_type5": False, "enable_evpn": False,
                    "peer_groups": {"External": {"peer_type": "external", "enable_bfd": False, "enable_evpn": False,
                                                 "description": "wan", "peers": ["swp1", "swp2"]}},
                    "removed_peer_groups": []}
            result = run_action(bgp_profile_edit.UPDATE_BGP_PROFILE_BODY, post, ansible_dir)
            self.assertIs(result["success"], True, result)
            self.assertEqual(file.read_text(), self.PROFILES)


class UntouchedPortProfileSaveTest(port_profile.PortProfileTestBase):
    PROFILES = hand_written(textwrap.dedent("""\
        sw_port_profiles:
          # server trunks
          TRUNK_A:
            description: servers
            sw_port_mode: trunk
            trunk_allowed_vlan_list:
              - 100
              - 101
    """))

    def test_file_keeps_its_bytes(self):
        result = self.update("TRUNK_A", description="servers", trunk_allowed_vlans=[100, 101])
        self.assert_ok(result)
        self.assertEqual(self.file.read_text(), self.PROFILES)


if __name__ == "__main__":
    unittest.main()
