#!/usr/bin/env python3
"""A restore replaced the inventory, the settings and the key of a server at one click.

It asked nothing, and what had been there was gone: with the wrong file chosen there was no
way back. Setup says now what the backup would replace, and a copy of what is there stays.
"""

import base64
import hashlib
import io
import os
import re
import sys
import tarfile
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "nfa"))
import backup_import  # noqa: E402
import test_bmc_api as fixture  # noqa: E402

DEVICES = "defaults: {username: cumulus}\ndevices:\n" + "  192.0.2.1: leaf-01\n"
MORE = DEVICES + "  192.0.2.2: leaf-02\n"
TRACKING = "version: 1\ndefault_state: commissioning\nswitches: {}\n"


def bundle(**files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in files.items():
            backup_import.add_regular_tar_member(archive, name.replace("__", "/").replace("_yaml", ".yaml"), content.encode())
    return base64.b64encode(buffer.getvalue()).decode()


class RestoreTests(fixture.BMCSetupBackupRoundTripTest):
    test_setup_export_then_restore_preserves_bmc_mappings_and_managed_link = None

    def setUp(self):
        super().setUp()
        for name in ("parse_devices.py", "addressing.py"):
            (self.application / name).symlink_to(REPO / "nfa" / name)
        self.inventory = self.application / "devices.yaml"
        self.inventory.write_text(MORE)
        (self.application / "tracking.yaml").write_text(TRACKING)
        self.stack.enter_context(mock.patch.object(os.path, "expanduser", side_effect=lambda path: re.sub(r"^~[^/]*", str(self.home), path)))

    def kept(self):
        return sorted(path for path in self.home.glob("nfa-before-restore-*"))

    def test_what_the_backup_would_replace(self):
        self.assertEqual(self.call_setup("backup-inspect", {"data": bundle(devices_yaml=DEVICES, tracking_yaml=TRACKING)}),
                         {"success": True, "files": ["devices.yaml", "tracking.yaml"], "devices": 1, "devices_now": 2, "settings": 0, "key": False})
        self.assertEqual(self.inventory.read_text(), MORE)
        self.assertEqual(self.kept(), [])
        for data, problem in (("eA==", "gzip"), (bundle(devices_yaml="devices: [\n"), "devices.yaml")):
            refused = self.call_setup("backup-inspect", {"data": data})
            self.assertFalse(refused["success"])
            self.assertIn(problem, refused["error"])

    def test_the_copy_brings_back_what_was_there(self):
        restored = self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES)})
        self.assertTrue(restored["success"], restored)
        self.assertEqual(self.inventory.read_text(), DEVICES)
        (copy,) = self.kept()
        self.assertEqual((restored["kept"], copy.stat().st_mode & 0o777), ({"name": copy.name}, 0o600))
        self.assertTrue(self.call_setup("backup-import", {"data": base64.b64encode(copy.read_bytes()).decode()})["success"])
        self.assertEqual(self.inventory.read_text(), MORE)

    def test_the_last_three_stay(self):
        for number in range(1, 6):
            (self.home / f"nfa-before-restore-2026010{number}-000000.tar.gz").write_text("old")
        for name in ("nfa-before-restore-mine.tar.gz", "nfa-config-20260101-000000.tar.gz"):
            (self.home / name).write_text("of somebody")
        self.assertTrue(self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES)})["success"])
        names = [path.name for path in self.kept()]
        self.assertEqual(names[:2] + names[3:], ["nfa-before-restore-20260104-000000.tar.gz", "nfa-before-restore-20260105-000000.tar.gz", "nfa-before-restore-mine.tar.gz"])
        self.assertTrue((self.home / "nfa-config-20260101-000000.tar.gz").exists())

    def test_a_broken_file_is_a_reason_to_restore_and_none_against_a_copy(self):
        self.inventory.write_text("devices: [\n")
        restored = self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES)})
        self.assertTrue(restored["success"], restored)
        with tarfile.open(self.kept()[0]) as archive:
            self.assertEqual(archive.extractfile("devices.yaml").read(), b"devices: [\n")
        with mock.patch.object(backup_import, "keep_before_restore", side_effect=OSError("disk full")):
            restored = self.call_setup("backup-import", {"data": bundle(devices_yaml=MORE)})
        self.assertEqual((restored["success"], restored["kept"]), (True, {"error": "disk full"}))

    def test_a_backup_that_is_refused_leaves_no_copy(self):
        self.assertFalse(self.call_setup("backup-import", {"data": bundle(devices_yaml="devices: [\n")})["success"])
        self.assertEqual(self.kept(), [])

    def test_the_page_knows_the_example_that_nfa_brings(self):
        page = (REPO / "html/setup.html").read_text(encoding="utf-8")
        self.assertEqual(re.search(r"topology: \{ example:'([0-9a-f]{64})'", page)[1], hashlib.sha256((REPO / "nfa/topology.dot").read_bytes()).hexdigest())


if __name__ == "__main__":
    import unittest
    unittest.main()
