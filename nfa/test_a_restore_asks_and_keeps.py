#!/usr/bin/env python3
"""A restore replaced the inventory, the settings and the key of a server at one click.

It asked nothing, and what had been there was gone: with the wrong file chosen there was no
way back. Setup says now what the backup would replace, and a copy of what is there stays.
"""

import base64
import hashlib
import io
import json
import os
import re
import resource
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
            for one, other in (("__json", ".json"), ("__conf", ".conf"), ("__txt", ".txt"), ("_yaml", ".yaml"), ("__", "/")):
                name = name.replace(one, other)
            backup_import.add_regular_tar_member(archive, name, content.encode())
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
                         {"success": True, "files": ["devices.yaml", "tracking.yaml"], "devices": 1, "devices_now": 2, "settings": {}, "clears": [], "key": False,
                          "designs": [], "designs_new": []})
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
        self.assertEqual((restored["kept"], copy.stat().st_mode & 0o777), ({"name": copy.name, "folder": str(self.home), "lacking": [], "new": []}, 0o600))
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
        restored = self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES, tracking_yaml="# of the backup\n" + TRACKING)})
        self.assertTrue(restored["success"], restored)
        with tarfile.open(self.kept()[0]) as archive:
            self.assertEqual(archive.extractfile("unreadable/devices.yaml").read(), b"devices: [\n")
        self.assertEqual(len(restored["kept"]["lacking"]), 1)
        self.assertRegex(restored["kept"]["lacking"][0], r"^devices\.yaml cannot be read \(.+\) and is in it as unreadable/devices\.yaml\.$")
        # The one broken file made the whole copy one that was refused
        back = self.call_setup("backup-import", {"data": base64.b64encode(self.kept()[0].read_bytes()).decode()})
        self.assertEqual((back["success"], back["restored"]), (True, ["tracking.yaml"]), back)
        self.assertEqual((self.application / "tracking.yaml").read_text(), TRACKING)

    def test_without_a_copy_it_asks_again(self):
        """The question had promised one; it was given up in the last line of a restore that was done."""
        full = mock.patch.object(backup_import, "keep_before_restore", side_effect=OSError("disk full"))
        with full:
            refused = self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES)})
        self.assertEqual((refused["success"], refused["no_copy"], self.inventory.read_text()), (False, "disk full", MORE))
        with full:
            restored = self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES), "without_copy": True})
        self.assertEqual((restored["success"], restored["kept"], self.inventory.read_text()), (True, {"error": "disk full"}, DEVICES))

    def test_a_damaged_key_costs_the_key_and_not_the_copy(self):
        keys = lambda *arguments, **_options: fixture.SimpleNamespace(
            returncode=int("ssh-keygen" in arguments[0]), stdout=b"-----BEGIN OPENSSH PRIVATE KEY-----" if str(arguments[0][-1]).endswith("id_rsa") else b"")
        with mock.patch.object(fixture, "SimpleNamespace", side_effect=lambda **names: type("Run", (), {"run": staticmethod(keys)}) if "run" in names
                               else type("Answer", (), names)):
            restored = self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES)})
        self.assertEqual((restored["success"], restored["kept"]["lacking"]), (True, ["~/.ssh/id_rsa is damaged and not in it."]), restored)
        with tarfile.open(self.kept()[0]) as archive:
            self.assertEqual(sorted(archive.getnames()), ["devices.yaml", "tracking.yaml"])

    def test_what_was_not_here_before_stays(self):
        self.inventory.write_text("devices: {}\n")
        restored = self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES, notifications_yaml="notifications: {enabled: false}\n", tracking_yaml=TRACKING)})
        self.assertTrue(restored["success"], restored)
        self.assertEqual((restored["kept"]["lacking"], restored["kept"]["new"]),
                         (["devices.yaml was left out of the bundle: it has no devices."], ["notifications.yaml"]))

    CABLING = json.dumps({"kind": "p2p", "filename": "cabling.xlsx", "summary": {}, "data": {"format": "p2p", "connections": [
        {"source_name": "leaf-01", "source_port": "swp1", "dest_name": "srv-01", "dest_port": "eth0"}]}})

    def test_a_design_that_was_not_here_is_asked_for_and_stays(self):
        """It was put in use without a word, and after going back it was in use all the same."""
        data = bundle(devices_yaml=DEVICES, inventory__p2p__json=self.CABLING)
        asked = self.call_setup("backup-inspect", {"data": data})
        self.assertEqual([asked["designs"], asked["designs_new"], "designs_only" in asked], [["P2P cabling"], ["P2P cabling"], False])
        restored = self.call_setup("backup-import", {"data": data})
        self.assertEqual((restored["inventory"], restored["kept"]["new"]), (["P2P cabling restored and in use"], ["the P2P cabling"]))
        asked = self.call_setup("backup-inspect", {"data": data})
        self.assertEqual([asked["designs"], asked["designs_new"]], [["P2P cabling"], []])
        self.assertEqual(self.call_setup("backup-import", {"data": data})["kept"]["new"], [])

    def test_a_key_that_was_not_here_stays(self):
        restore = backup_import.restore_bundle
        for lacking, new in (([], ["the SSH key"]), (["~/.ssh/id_rsa is damaged and not in it."], [])):
            with mock.patch.object(backup_import, "restore_bundle", side_effect=lambda *a, **k: {**restore(*a, **k), "keys": ["id_ed25519"]}), \
                    mock.patch.object(backup_import, "export_preferences", side_effect=lambda _lines, _keys, _cron, left_out: left_out.extend(lacking) or []):
                self.assertEqual(self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES)})["kept"]["new"], new)

    def test_on_a_full_disk_no_half_copy_counts_as_one_of_the_last_three(self):
        """Two restores into a full home left two halves, and the good copy from before was deleted for them."""
        good = [self.home / f"nfa-before-restore-2026010{number}-000000.tar.gz" for number in range(1, 4)]
        for path in good:
            path.write_text("good")
        (self.application / "topology.dot").write_text("graph {\n" + "\n".join(f'"{os.urandom(12).hex()}":"swp1" -- "{os.urandom(12).hex()}":"swp1"' for _ in range(4000)) + "\n}\n")
        limit = resource.getrlimit(resource.RLIMIT_FSIZE)
        try:
            resource.setrlimit(resource.RLIMIT_FSIZE, (65536, limit[1]))
            refused = self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES)})
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, limit)
        self.assertEqual((refused["success"], self.inventory.read_text(), sorted(self.home.glob("nfa-before*"))), (False, MORE, good), refused)
        self.assertRegex(refused["no_copy"], "File (too large|size limit)")
        self.assertTrue(self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES)})["success"])
        self.assertEqual(self.kept()[:2], good[1:])

    def test_a_file_that_is_no_backup(self):
        """It asked about "designs of the Inventory only" and ended with "name 'before' is not defined"."""
        for action in ("backup-inspect", "backup-import"):
            refused = self.call_setup(action, {"data": bundle(readme__txt="hello")})
            self.assertEqual((refused["success"], refused["error"]), (False, "Backup restore failed: No recognized config files inside the archive"), action)
        self.assertEqual(self.kept(), [])

    def test_a_backup_of_designs_only(self):
        sys.path.insert(0, str(REPO / "html"))
        import device_locations
        design = {"kind": "locations", "filename": "racks.json", "summary": {}, "data": {
            "format": device_locations.FORMAT, "locations": [{"hostname": "leaf-01", "rack": "R1", "unit": "10"}]}}
        for name in ("inventory_bundle.py", "device_locations.py"):
            if not (self.web / name).exists():
                (self.web / name).symlink_to(REPO / "html" / name)
        data = bundle(inventory__locations__json=json.dumps(design)).encode().decode()
        asked = self.call_setup("backup-inspect", {"data": data})
        self.assertEqual((asked["success"], asked["files"], asked["designs"], asked["designs_new"], asked["designs_only"]),
                         (True, [], ["Rack / Unit Mapping"], ["Rack / Unit Mapping"], True), asked)
        restored = self.call_setup("backup-import", {"data": data})
        self.assertTrue(restored["success"], restored)
        self.assertRegex(restored["inventory"][0], r"^Rack / Unit Mapping")
        self.assertEqual((restored["restored"], self.kept()), ([], []))

    def test_only_the_settings_that_get_another_value(self):
        self.settings = {"SKIP_L1": "true", "CABLE_CHECK": "false", "AI_PROVIDER": "nvidia", "NFA_HOSTNAME": "nfa"}
        data = bundle(prefs__nfa__conf="SKIP_L1=yes\nCABLE_CHECK=true\nAI_PROVIDER=openai\nNFA_HOSTNAME=nfa\n")
        self.assertEqual(self.call_setup("backup-inspect", {"data": data})["settings"], {"CABLE_CHECK": "true", "AI_PROVIDER": "openai"})

    def test_the_key_of_ask_ai_that_goes(self):
        conf = self.home / "nfa.conf"
        conf.write_text("AI_PROVIDER=nvidia\nAI_API_KEY=x\n")
        ask = lambda provider: backup_import.inspect_bundle(bundle(prefs__nfa__conf=f"AI_PROVIDER={provider}\n"), nfa_dir=str(self.application), web_root=str(self.web),
                                                            pref_keys=["AI_PROVIDER"], validate_cron=lambda _value: True, conf=str(conf))["clears"]
        self.assertEqual((ask("openai"), ask("nvidia")), (["AI_API_KEY"], []))

    def test_a_container_keeps_the_copy_on_its_volume(self):
        """Its home is part of the image: the copy was gone with the next one."""
        volume = self.application / "config"
        volume.mkdir()
        with mock.patch.object(os.path, "ismount", side_effect=lambda path: path == str(volume)):
            restored = self.call_setup("backup-import", {"data": bundle(devices_yaml=DEVICES)})
        self.assertEqual((restored["kept"]["folder"], len(list(volume.glob("nfa-before-restore-*"))), self.kept()), (str(volume), 1, []))

    def test_a_backup_that_is_refused_leaves_no_copy(self):
        self.assertFalse(self.call_setup("backup-import", {"data": bundle(devices_yaml="devices: [\n")})["success"])
        self.assertEqual(self.kept(), [])

    def test_the_page_knows_the_example_that_nfa_brings(self):
        page = (REPO / "html/setup.html").read_text(encoding="utf-8")
        self.assertEqual(re.search(r"topology: \{ example:'([0-9a-f]{64})'", page)[1], hashlib.sha256((REPO / "nfa/topology.dot").read_bytes()).hexdigest())


if __name__ == "__main__":
    import unittest
    unittest.main()
