#!/usr/bin/env python3
"""The write path of the inventory actions, with files that are not plain.

A file that starts with %YAML 1.1 next to one that does not, a file with a
YAML error, a file with CR LF line ends and a file that ruamel reads but the
parser of Ansible does not. The guard itself is tested in memory in
test_ansible_r4_guard_documents.py; here the files are on disk and the
actions are the real ones.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import yaml as pyyaml
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

import fabric_transactions as tx  # noqa: E402
# Imported as a module: a test class imported by name would run a second time here
import test_ansible_r2_backend_scan_loader as scan  # noqa: E402


VLANS = ("---\nvlan_profiles:\n  VLAN_100:\n    vlans:\n      100:\n        description:  servers\n"
         "        l2vni:        100100\n        arp_suppress: off\n")
PORTS = ("---\nsw_port_profiles:\n  ACCESS_EDGE:\n    sw_port_mode:   access\n    access_vlan:    100\n"
         "    stp_bpduguard:  no\n    trunk_allowed_vlan_all: off\n")
HOST = "vrfs:\n  default: {}\ninterfaces:\n  swp1:\n    description: x\n"
NEW_VLAN = {"profile_name": "VLAN_300", "vlan_id": 300, "l2vni": 100300, "svi_enabled": False}
YAML11 = "%YAML 1.1\n"


def guarded():
    yaml = YAML()
    yaml.preserve_quotes = True
    return tx.yaml11_guard(yaml)


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.group = self.root / "inventory" / "group_vars" / "all"
        self.group.mkdir(parents=True)
        (self.root / "inventory" / "host_vars").mkdir()
        (self.root / "inventory" / "host_vars" / "sw01.yaml").write_text(HOST)
        self.vlans = self.group / "vlan_profiles.yaml"
        self.ports = self.group / "sw_port_profiles.yaml"
        (self.group / "bgp_profiles.yaml").write_text("bgp_profiles: {}\n")
        self.vlans.write_text(VLANS)
        self.ports.write_text(PORTS)

    def run_action(self, body, request):
        return scan.run_action(body, request, self.root)[0]


class DirectiveNextToAnotherFileTest(Project):
    def create(self):
        was = {path: pyyaml.safe_load(path.read_text()) for path in (self.vlans, self.ports)}
        result = self.run_action(scan.CREATE_VLAN_BODY, NEW_VLAN)
        self.assertIs(result.get("success"), True, result)
        now = {path: pyyaml.safe_load(path.read_text()) for path in (self.vlans, self.ports)}
        # What was there reads as it did; the request added one entry to each
        self.assertIn("VLAN_300", now[self.vlans]["vlan_profiles"])
        self.assertIn("ACCESS_VLAN_300", now[self.ports]["sw_port_profiles"])
        del now[self.vlans]["vlan_profiles"]["VLAN_300"]
        del now[self.ports]["sw_port_profiles"]["ACCESS_VLAN_300"]
        self.assertEqual(now, was)

    def test_port_profiles_keep_their_flags_next_to_yaml_1_1_vlan_profiles(self):
        self.vlans.write_text(YAML11 + VLANS)
        self.create()
        text = self.ports.read_text()
        self.assertFalse(text.startswith("%"), text)
        # as the file has them: the save did not reach these lines
        self.assertIn("    stp_bpduguard:  no\n", text)
        self.assertIn("    trunk_allowed_vlan_all: off\n", text)
        profile = pyyaml.safe_load(text)["sw_port_profiles"]["ACCESS_EDGE"]
        self.assertIs(profile["stp_bpduguard"], False)
        self.assertIs(profile["trunk_allowed_vlan_all"], False)
        # and the file with the directive keeps it
        self.assertTrue(self.vlans.read_text().startswith(YAML11 + "---\n"))

    def test_vlan_profiles_keep_their_flags_next_to_yaml_1_1_port_profiles(self):
        # The file with the directive is the one that is loaded last here
        self.ports.write_text(YAML11 + PORTS)
        self.create()
        text = self.vlans.read_text()
        self.assertFalse(text.startswith("%"), text)
        self.assertIn("        arp_suppress: off\n", text)
        self.assertIs(pyyaml.safe_load(text)["vlan_profiles"]["VLAN_100"]["vlans"][100]["arp_suppress"], False)
        self.assertTrue(self.ports.read_text().startswith(YAML11 + "---\n"))

    def test_host_file_with_the_directive_does_not_reach_the_file_that_is_written(self):
        # update-vlan reads every host file for the uniqueness check
        host = self.root / "inventory" / "host_vars" / "sw01.yaml"
        host.write_text(YAML11 + "---\n" + HOST + "vlan_unique:\n  g1:\n    vlans:\n      2000:\n"
                        "        l2vni: 123456\n")
        result = self.run_action(scan.UPDATE_VLAN_BODY, {
            "original_name": "VLAN_100", "profile_name": "VLAN_100", "vlan_id": 100,
            "description": "servers", "l2vni": 199100, "svi_enabled": False})
        self.assertIs(result.get("success"), True, result)
        text = self.vlans.read_text()
        self.assertFalse(text.startswith("%"), text)
        self.assertIn("        arp_suppress: off\n", text)
        vlan = pyyaml.safe_load(text)["vlan_profiles"]["VLAN_100"]["vlans"][100]
        self.assertIs(vlan["arp_suppress"], False)
        self.assertEqual(vlan["l2vni"], 199100)

    def test_atomic_writer_writes_each_file_with_its_own_directive(self):
        self.vlans.write_text(YAML11 + VLANS)
        yaml = guarded()
        with open(self.vlans) as handle:
            vlans = yaml.load(handle)
        with open(self.ports) as handle:
            ports = yaml.load(handle)
        vlans["vlan_profiles"]["VLAN_300"] = {"vlans": {300: {"l2vni": 100300}}}
        ports["sw_port_profiles"]["ACCESS_VLAN_300"] = {"sw_port_mode": "access", "access_vlan": 300}
        tx.atomic_write_many(yaml, [(vlans, self.vlans), (ports, self.ports)], self.root)
        self.assertTrue(self.vlans.read_text().startswith(YAML11 + "---\n"))
        self.assertFalse(self.ports.read_text().startswith("%"))
        self.assertIs(pyyaml.safe_load(self.ports.read_text())["sw_port_profiles"]["ACCESS_EDGE"]["stp_bpduguard"],
                      False)


class ErrorNamesTheFileTest(Project):
    def test_create_vlan_tells_which_of_its_two_files_is_broken(self):
        for broken in (self.ports, self.vlans):
            with self.subTest(broken=broken.name):
                self.vlans.write_text(VLANS)
                self.ports.write_text(PORTS)
                broken.write_text(broken.read_text() + "  BROKEN:\n    descr: a: b\n")
                was = (self.vlans.read_bytes(), self.ports.read_bytes())
                result = self.run_action(scan.CREATE_VLAN_BODY, NEW_VLAN)
                self.assertIs(result.get("success"), False, result)
                self.assertIn(str(broken), result["error"])
                self.assertNotIn("<unicode string>", result["error"])
                self.assertEqual((self.vlans.read_bytes(), self.ports.read_bytes()), was)


class LineEndsTest(Project):
    SAME = {"original_name": "VLAN_100", "profile_name": "VLAN_100", "vlan_id": 100,
            "description": "servers", "l2vni": 100100, "svi_enabled": False}

    def test_untouched_save_keeps_a_crlf_file_byte_for_byte(self):
        data = VLANS.replace("\n", "\r\n").encode()
        self.vlans.write_bytes(data)
        result = self.run_action(scan.UPDATE_VLAN_BODY, self.SAME)
        self.assertIs(result.get("success"), True, result)
        self.assertEqual(self.vlans.read_bytes(), data)

    def test_real_edit_of_a_crlf_file_is_written(self):
        self.vlans.write_bytes(VLANS.replace("\n", "\r\n").encode())
        result = self.run_action(scan.UPDATE_VLAN_BODY, dict(self.SAME, l2vni=199100))
        self.assertIs(result.get("success"), True, result)
        vlan = pyyaml.safe_load(self.vlans.read_text())["vlan_profiles"]["VLAN_100"]["vlans"][100]
        self.assertEqual(vlan, {"description": "servers", "l2vni": 199100, "arp_suppress": False})

    def test_atomic_writer_keeps_an_untouched_crlf_file(self):
        data = PORTS.replace("\n", "\r\n").encode()
        self.ports.write_bytes(data)
        yaml = guarded()
        with open(self.ports) as handle:
            ports = yaml.load(handle)
        tx.atomic_write_many(yaml, [(ports, self.ports)], self.root)
        self.assertEqual(self.ports.read_bytes(), data)


# ruamel reads a NEL (U+0085, pasted from a document) inside a plain value as
# a line break and folds it; the parser Ansible reads with refuses the file
ONLY_RUAMEL = "h_name:   leaf-a1\nnote: a\u0085b\n"


class FileOnlyRuamelReadsTest(Project):
    def setUp(self):
        super().setUp()
        self.host = self.root / "inventory" / "host_vars" / "sw01.yaml"
        self.host.write_text(ONLY_RUAMEL, encoding="utf-8")
        with self.assertRaises(pyyaml.YAMLError):
            for _ in pyyaml.parse(ONLY_RUAMEL, Loader=getattr(pyyaml, "CSafeLoader", pyyaml.SafeLoader)):
                pass

    def write(self, change):
        yaml = guarded()
        with open(self.host, encoding="utf-8") as handle:
            document = yaml.load(handle)
        if change:
            document["h_name"] = "leaf-a2"
        tx.atomic_write_many(yaml, [(document, self.host)], self.root)
        return pyyaml.safe_load(self.host.read_text())

    def test_untouched_save_is_not_refused(self):
        # As before the text of an unchanged document was kept: the file is
        # written the way ruamel lays it out, which Ansible reads
        self.assertEqual(self.write(False), {"h_name": "leaf-a1", "note": "a b"})

    def test_real_edit_is_written(self):
        self.assertEqual(self.write(True), {"h_name": "leaf-a2", "note": "a b"})

    def test_document_keeps_its_text_for_the_next_dump(self):
        yaml = guarded()
        with open(self.host, encoding="utf-8") as handle:
            document = yaml.load(handle)
        tx.atomic_write_many(yaml, [(document, self.host)], self.root)
        self.assertEqual(getattr(document, "_nfa_source_text"), ONLY_RUAMEL)

    def test_output_no_reader_takes_is_still_refused(self):
        # An emptied mapping that keeps a comment: ruamel writes {} at column 0
        self.host.write_text("interfaces:\n  # uplinks\n  swp1:\n    description: x\nh_name: leaf-a1\n")
        yaml = guarded()
        with open(self.host) as handle:
            document = yaml.load(handle)
        del document["interfaces"]["swp1"]
        was = self.host.read_bytes()
        try:
            tx.atomic_write_many(yaml, [(document, self.host)], self.root)
        except ValueError as exc:
            self.assertIn("Refusing to write sw01.yaml", str(exc))
            self.assertEqual(self.host.read_bytes(), was)
        else:
            # This ruamel lays the emptied mapping out in a way that reads
            self.assertEqual(pyyaml.safe_load(self.host.read_text()), {"interfaces": {}, "h_name": "leaf-a1"})


class PathTest(Project):
    def test_loaded_document_is_dumped_to_a_path(self):
        yaml = guarded()
        document = yaml.load(PORTS)
        target = self.root / "out.yaml"
        yaml.dump(document, target)
        self.assertEqual(pyyaml.safe_load(target.read_text()), pyyaml.safe_load(PORTS))

    def test_document_loaded_from_a_path_is_written_by_ruamel(self):
        yaml = guarded()
        document = yaml.load(self.ports)
        target = self.root / "out.yaml"
        with open(target, "w") as handle:
            yaml.dump(document, handle)
        self.assertEqual(pyyaml.safe_load(target.read_text()), pyyaml.safe_load(PORTS))


if __name__ == "__main__":
    unittest.main()
