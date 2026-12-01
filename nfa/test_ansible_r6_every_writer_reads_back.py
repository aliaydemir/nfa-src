#!/usr/bin/env python3
"""Every inventory writer reads back what it generated before a file changes.

ruamel writes some documents in a way no YAML parser reads: an emptied block
below a comment comes out as {} or [] at column 0 (ruamel 0.17 does that
where 0.19 does not). Half of the actions in fabric-api.sh went through the
atomic writer, which checked the text; the others dumped straight into the
file that replaces the inventory file. create-vrf-bulk so left a host file
that Ansible could not read and answered success.

The check now sits in the guard every writer puts on its ruamel instance:
the text of a dump is parsed by the parser Ansible reads with before the
first byte reaches the stream, and UnreadableYaml is raised otherwise.
"""

from __future__ import annotations

import io
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml as pyyaml
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

import fabric_transactions as tx  # noqa: E402
# Imported as modules: their test classes would run a second time here
import test_ansible_r2_backend_l3vni_vlan as l3vni  # noqa: E402
import test_ansible_r2_backend_scan_loader as scan  # noqa: E402

SCRIPT = (ROOT / "html" / "fabric-api.sh").read_text(encoding="utf-8")
_REAL_DUMP = YAML.dump
# What ruamel 0.17 writes for an emptied block mapping below a comment
GARBAGE = "interfaces:\n  swp1:   # uplink\n{}\n"


def _unreadable_dump(self, data, stream=None, **kwargs):
    _REAL_DUMP(self, data, stream, **kwargs)
    stream.write(GARBAGE)


class Unreadable(YAML):
    """A ruamel instance whose output no parser reads."""

    def dump(self, data, stream=None, **kwargs):
        super().dump(data, stream, **kwargs)
        stream.write(GARBAGE)


class NamedStream(io.StringIO):
    def __init__(self, text, name):
        super().__init__(text)
        self.name = name


SOURCE = "---\nh_name:   leaf-01\nlo_ip: 192.0.2.1/32\n"


class GuardTest(unittest.TestCase):
    def guarded(self, cls=Unreadable):
        yaml = cls()
        yaml.preserve_quotes = True
        return tx.yaml11_guard(yaml)

    def test_text_no_parser_reads_is_not_written(self):
        yaml = self.guarded()
        document = yaml.load(NamedStream(SOURCE, "/srv/project/inventory/host_vars/leaf-01.yaml"))
        document["lo_ip"] = "192.0.2.2/32"
        stream = io.StringIO()
        with self.assertRaises(tx.UnreadableYaml) as caught:
            yaml.dump(document, stream)
        self.assertEqual(stream.getvalue(), "")
        error = caught.exception
        self.assertIsInstance(error, ValueError)
        self.assertEqual(error.name, "leaf-01.yaml")
        # the line of the generated text the parser stopped at
        self.assertIsInstance(error.line, int)
        self.assertGreater(error.line, 3)
        self.assertTrue(error.reason)
        self.assertEqual(str(error),
                         "Refusing to write leaf-01.yaml: the YAML generated for it cannot be read back "
                         "(%s). Nothing was changed. The usual cause is a comment or blank line directly "
                         "under a key whose last entry this change removes: move or remove it in "
                         "leaf-01.yaml and retry." % error.reason)

    def test_document_without_a_file_is_refused_as_well(self):
        for document in ({"h_name": "leaf-01"}, None):
            with self.subTest(document=document):
                yaml = self.guarded()
                if document is None:
                    document = yaml.load(SOURCE)  # a text, no file
                    document["lo_ip"] = "192.0.2.2/32"
                    stream = io.StringIO()
                    with self.assertRaises(tx.UnreadableYaml) as caught:
                        yaml.dump(document, stream)
                    self.assertEqual(stream.getvalue(), "")
                    self.assertTrue(str(caught.exception).startswith("Refusing to write the file: "))
                else:
                    # A plain new document has no text to compare with: ruamel
                    # writes it into the stream itself, as before
                    stream = io.StringIO()
                    yaml.dump(document, stream)
                    self.assertTrue(stream.getvalue().endswith(GARBAGE))

    def test_unchanged_document_is_still_written_as_its_file(self):
        # The text of the file is what is written, whatever ruamel would generate
        yaml = self.guarded()
        document = yaml.load(NamedStream(SOURCE, "leaf-01.yaml"))
        stream = io.StringIO()
        yaml.dump(document, stream)
        self.assertEqual(stream.getvalue(), SOURCE)

    def test_readable_output_is_written(self):
        yaml = self.guarded(YAML)
        document = yaml.load(NamedStream(SOURCE, "leaf-01.yaml"))
        document["lo_ip"] = "192.0.2.2/32"
        stream = io.StringIO()
        yaml.dump(document, stream)
        self.assertEqual(pyyaml.safe_load(stream.getvalue()), {"h_name": "leaf-01", "lo_ip": "192.0.2.2/32"})

    def test_file_only_ruamel_reads_is_written_the_way_ruamel_lays_it_out(self):
        # A NEL character inside a value: ruamel folds it, the parser of
        # Ansible refuses the file. Untouched, it is written as ruamel
        # generates it, which Ansible reads.
        source = "h_name:   leaf-01\nnote: a\u0085b\n"
        self.assertIsNotNone(tx._parse_problem(source))
        yaml = self.guarded(YAML)
        document = yaml.load(NamedStream(source, "leaf-01.yaml"))
        stream = io.StringIO()
        yaml.dump(document, stream)
        self.assertEqual(pyyaml.safe_load(stream.getvalue()), {"h_name": "leaf-01", "note": "a b"})

    def test_atomic_writer_names_the_file_it_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target = root / "new-leaf.yaml"
            yaml = self.guarded()
            document = yaml.load(SOURCE)
            document["lo_ip"] = "192.0.2.2/32"
            with self.assertRaises(tx.UnreadableYaml) as caught:
                tx.atomic_write_many(yaml, [(document, target)], root)
            self.assertTrue(str(caught.exception).startswith("Refusing to write new-leaf.yaml: "))
            self.assertEqual(list(root.iterdir()), [])


class EveryDumpIsGuardedTest(unittest.TestCase):
    """What the dynamic tests below cannot run for every action is read off
    the script: each dump goes through a guarded instance, and a dump that
    is refused leaves the inventory file as it is."""

    def heredocs(self):
        for match in re.finditer(r"python3 << (?:'PYTHON'|PYTHON)\n(.*?)\nPYTHON\n", SCRIPT, re.S):
            body = match.group(1)
            if "yaml.dump(" in body:
                yield SCRIPT.count("\n", 0, match.start()) + 2, body

    def test_every_heredoc_that_dumps_guards_its_instance(self):
        bodies = list(self.heredocs())
        self.assertGreater(len(bodies), 15)
        for line, body in bodies:
            with self.subTest(heredoc_at_line=line):
                self.assertRegex(body, r"yaml11_guard\(yaml\)")

    def test_every_dump_writes_into_memory_or_a_temporary_file(self):
        # An open(path, "w") would have emptied the file before the dump is refused
        dumps = 0
        for line, body in self.heredocs():
            lines = body.split("\n")
            for number, text in enumerate(lines):
                if "yaml.dump(" not in text:
                    continue
                dumps += 1
                target = text.split("yaml.dump(")[1].split(",")[1].strip(" )")
                before = "\n".join(lines[max(0, number - 6):number])
                with self.subTest(line=line + number, target=target):
                    in_memory = re.search(r"\b%s = io\.StringIO\(\)" % re.escape(target), before)
                    temporary = "tempfile.mkstemp(" in before and "os.fdopen(" in before
                    self.assertTrue(in_memory or temporary, before)
        self.assertGreaterEqual(dumps, 20)


class DirectWriterTest(unittest.TestCase):
    """The actions that dump straight into the replacement file."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.inventory = self.root / "inventory"
        self.host_vars = self.inventory / "host_vars"
        self.host_vars.mkdir(parents=True)
        group = self.inventory / "group_vars" / "all"
        group.mkdir(parents=True)
        (self.inventory / "inventory.ini").write_text("[leaf]\nsw00\nsw01\n")
        (group / "vlan_profiles.yaml").write_text(
            "vlan_profiles:\n  VLAN_A:\n    vlans:\n      100:\n        description: a\n        l2vni: 100100\n")
        (group / "sw_port_profiles.yaml").write_text("sw_port_profiles: {}\n")
        (group / "bgp_profiles.yaml").write_text("bgp_profiles:\n  OVERLAY_LEAF:\n    peer_groups: {}\n")
        for name in ("sw00", "sw01"):
            (self.host_vars / (name + ".yaml")).write_text(
                "lo_ip: 192.0.2.1/32\nbgp_asn: 65001\nvrfs:\n  default: {}\n  gone:\n    l3vni: 4002\n"
                "vlan_templates:\n- VLAN_A\ninterfaces:\n  swp1:\n    description: x\n")

    def files(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in sorted(self.root.rglob("*")) if p.is_file()}

    REQUESTS = (
        ("create-vlan", scan.CREATE_VLAN_BODY,
         {"profile_name": "P1", "vlan_id": 300, "l2vni": 100300, "svi_enabled": False}),
        ("bulk-create-vlans", scan.BULK_CREATE_VLANS_BODY,
         {"profile_name": "P3", "start_id": 310, "end_id": 312, "l2vni_offset": 100000}),
        ("update-vlan", scan.UPDATE_VLAN_BODY,
         {"original_name": "VLAN_A", "profile_name": "VLAN_A", "vlan_id": 100, "description": "a",
          "l2vni": 199100, "svi_enabled": False}),
        ("update-vlan (rename, host files too)", scan.UPDATE_VLAN_BODY,
         {"original_name": "VLAN_A", "profile_name": "VLAN_B", "vlan_id": 100, "description": "a",
          "l2vni": 100100, "svi_enabled": False}),
        ("delete-vrf-global", scan.DELETE_VRF_GLOBAL_BODY, {"vrf_name": "gone"}),
        ("unassign-vrf", scan.UNASSIGN_VRF_BODY, {"device": "sw00", "vrf": "gone"}),
        ("create-vrf", l3vni.CREATE_VRF_BODY,
         {"device": "sw00", "vrf_name": "green", "l3vni": 10002, "bgp_profile": "OVERLAY_LEAF"}),
        ("create-vrf-bulk", l3vni.CREATE_VRF_BULK_BODY,
         {"devices": ["sw00", "sw01"], "vrf_name": "green", "l3vni": 10002, "bgp_profile": "OVERLAY_LEAF"}),
    )

    def run_action(self, body, request):
        """The answer of the action; an exception it does not catch is
        answered by the hook every CGI heredoc installs (NFA_JSON_EXCEPTHOOK_DEF)."""
        try:
            return scan.run_action(body, request, self.root)[0]
        except Exception as exc:
            return {"success": False, "error": "{}: {}".format(type(exc).__name__, exc)}

    def test_unreadable_result_is_refused_and_no_file_changes(self):
        for name, body, request in self.REQUESTS:
            with self.subTest(action=name):
                before = self.files()
                with mock.patch.object(YAML, "dump", _unreadable_dump):
                    result = self.run_action(body, request)
                # Each file the action meant to write is named in the answer
                self.assertRegex(str(result), r"Refusing to write [\w.-]+\.yaml: the YAML generated for it "
                                              r"cannot be read back", result)
                # nothing was written, and no temporary file is left behind
                self.assertEqual(self.files(), before)

    def test_the_same_requests_are_written_without_the_fault(self):
        # The fixture is one these actions accept, so the refusals above are the read-back
        for name, body, request in self.REQUESTS:
            with self.subTest(action=name):
                self.setUp()
                before = self.files()
                result = self.run_action(body, request)
                self.assertIs(result.get("success"), True, result)
                self.assertNotEqual(self.files(), before)
                for path in sorted(self.root.rglob("*.yaml")):
                    pyyaml.safe_load(path.read_text())


if __name__ == "__main__":
    unittest.main()
