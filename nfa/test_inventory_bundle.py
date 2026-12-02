#!/usr/bin/env python3
"""The Inventory designs travel in a Setup backup bundle.

Export adds the design in use of each kind; restore stores it as a version
and puts it in use only where the host has none. The transaction that
restores the configuration files does not know these entries and skips them.
"""

import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(ROOT / "html"))
sys.path.insert(0, str(SCRIPT_DIR))

import backup_import  # noqa: E402
import test_bmc_api as backup_fixture  # noqa: E402
import device_locations  # noqa: E402
import inventory_bundle  # noqa: E402

SETUP_API = (ROOT / "html" / "setup-api.sh").read_text(encoding="utf-8")
SETUP_PAGE = (ROOT / "html" / "setup.html").read_text(encoding="utf-8")
INVENTORY_API = (ROOT / "html" / "inventory-api.sh").read_text(encoding="utf-8")

P2P = {"connections": [{"a": "leaf-01:swp1", "b": "spine-01:swp1"}]}
LOCATIONS = device_locations.parse_upload(b"Hostname,Rack,U-Pos\nleaf-01,R1,12\nspine-01,R2,40-41\n",
                                          "racks.csv")


def wrapper(kind, data, filename="design.xlsx"):
    return {"kind": kind, "filename": filename, "ts": 100, "sha": "0" * 8,
            "summary": {"rows": 1}, "data": data}


def bundle(members):
    """A .tar.gz with the given {name: bytes or wrapper} entries."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in members.items():
            if not isinstance(content, bytes):
                content = json.dumps(content).encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


class InventoryCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="nfa-inventory-bundle.")
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name) / "inventory"

    def put(self, kind, name, content, in_use=False):
        directory = self.state / kind
        directory.mkdir(parents=True, exist_ok=True)
        (directory / name).write_text(json.dumps(content), encoding="utf-8")
        if in_use:
            (directory / "active.json").write_text(json.dumps({"active": name, "ts": 1}))

    def versions(self, kind):
        return sorted(path.name for path in (self.state / kind).glob("*-*.json"))

    def in_use(self, kind):
        return json.loads((self.state / kind / "active.json").read_text())["active"]

    def restore(self, members, now=2000):
        return inventory_bundle.restore(bundle(members), str(self.state),
                                        device_locations.validate_design, now=now)


class ExportTests(InventoryCase):
    def test_only_the_design_in_use_of_each_kind_is_collected(self):
        self.put("p2p", "100-aaaaaaaa.json", wrapper("p2p", {"old": True}))
        self.put("p2p", "200-bbbbbbbb.json", wrapper("p2p", P2P), in_use=True)
        self.put("ipam", "300-cccccccc.json", wrapper("ipam", {"format": "ipam"}))  # none in use
        collected = inventory_bundle.collect_active(str(self.state))
        self.assertEqual([kind for kind, _content in collected], ["p2p"])
        self.assertEqual(json.loads(collected[0][1])["data"], P2P)

    def test_a_pointer_or_version_that_cannot_be_used_is_left_out(self):
        self.put("p2p", "200-bbbbbbbb.json", {"kind": "p2p", "data": "not a design"}, in_use=True)
        (self.state / "ipam").mkdir(parents=True)
        (self.state / "ipam" / "active.json").write_text('{"active": "../../etc/passwd"}')
        (self.state / "locations").mkdir()
        (self.state / "locations" / "active.json").write_text("not json")
        self.assertEqual(inventory_bundle.collect_active(str(self.state)), [])
        self.assertEqual(inventory_bundle.collect_active(str(self.state / "missing")), [])


class RestoreTests(InventoryCase):
    def test_a_host_without_designs_gets_them_in_use(self):
        notes = self.restore({"inventory/p2p.json": wrapper("p2p", P2P, "P2P v1.xlsx"),
                              "inventory/locations.json": wrapper("locations", LOCATIONS, "racks.csv")})
        self.assertEqual(notes, ["P2P cabling restored and in use",
                                 "Rack / Unit Mapping restored and in use"])
        (version,) = self.versions("p2p")
        self.assertRegex(version, r"^2000-[0-9a-f]{8}\.json$")
        self.assertEqual(self.in_use("p2p"), version)
        stored = json.loads((self.state / "p2p" / version).read_text())
        self.assertEqual((stored["kind"], stored["filename"], stored["data"], stored["summary"]),
                         ("p2p", "P2P v1.xlsx", P2P, {"rows": 1}))
        self.assertEqual(stat.S_IMODE((self.state / "p2p" / version).stat().st_mode), 0o660)
        # The names are the ones the Inventory page lists and reads.
        self.assertIn(r"_VERSION_RE = re.compile(r'^\d+-[0-9a-f]{8}\.json$')", INVENTORY_API)
        self.assertEqual(self.versions("ipam") if (self.state / "ipam").exists() else [], [])

    def test_a_design_in_use_on_the_host_is_not_replaced(self):
        self.put("p2p", "100-aaaaaaaa.json", wrapper("p2p", {"connections": []}), in_use=True)
        notes = self.restore({"inventory/p2p.json": wrapper("p2p", P2P)})
        self.assertEqual(notes, ["P2P cabling restored as a version; choose Use as Design in "
                                 "Inventory to replace the one in use"])
        self.assertEqual(self.in_use("p2p"), "100-aaaaaaaa.json")
        self.assertEqual(len(self.versions("p2p")), 2)

    def test_the_same_design_restored_again_stays_one_version(self):
        members = {"inventory/p2p.json": wrapper("p2p", P2P)}
        self.restore(members, now=2000)
        self.assertEqual(self.restore(members, now=3000), ["P2P cabling is already the design in use"])
        self.assertEqual(len(self.versions("p2p")), 1)

    def test_a_rack_mapping_is_checked_like_an_upload(self):
        broken = dict(LOCATIONS, locations=[{"hostname": "leaf 01", "rack": "R1", "unit": "12"}])
        notes = self.restore({"inventory/locations.json": wrapper("locations", broken),
                              "inventory/p2p.json": wrapper("p2p", P2P)})
        self.assertEqual(notes[0], "P2P cabling restored and in use")
        self.assertTrue(notes[1].startswith("Rack / Unit Mapping not restored: "), notes[1])
        self.assertFalse((self.state / "locations" / "active.json").exists())

    def test_an_entry_that_is_no_design_of_its_kind_is_named_and_skipped(self):
        notes = self.restore({"inventory/p2p.json": wrapper("ipam", {"format": "ipam"}),
                              "inventory/ipam.json": b"not json"})
        self.assertEqual(notes[0], "P2P cabling not restored: the bundle entry is not a p2p design")
        self.assertTrue(notes[1].startswith("IP allocation not restored: "))
        self.assertFalse((self.state / "p2p").exists() and self.versions("p2p"))

    def test_a_bundle_without_designs_says_nothing(self):
        self.assertEqual(self.restore({"devices.yaml": b"devices: {}\n"}), [])

    def test_export_and_restore_carry_the_design_unchanged(self):
        self.put("locations", "200-bbbbbbbb.json", wrapper("locations", LOCATIONS, "racks.csv"),
                 in_use=True)
        members = {inventory_bundle.member_name(kind): content
                   for kind, content in inventory_bundle.collect_active(str(self.state))}
        other = Path(self._tmp.name) / "other-host"
        notes = inventory_bundle.restore(bundle(members), str(other),
                                         device_locations.validate_design, now=5)
        self.assertEqual(notes, ["Rack / Unit Mapping restored and in use"])
        (version,) = sorted((other / "locations").glob("*-*.json"))
        restored = json.loads(version.read_text())["data"]["locations"]
        key = lambda rows: sorted((row["hostname"], row["rack"], row["unit"]) for row in rows)
        self.assertEqual(key(restored), key(LOCATIONS["locations"]))


class BundleStaysRestorableTests(unittest.TestCase):
    def test_the_configuration_restore_skips_entries_it_does_not_know(self):
        raw = bundle({"inventory/p2p.json": wrapper("p2p", P2P),
                      "inventory/locations.json": wrapper("locations", LOCATIONS),
                      "prefs/nfa.conf": b"MONITOR_MAX_PARALLEL=250\n"})
        with tempfile.TemporaryDirectory() as nfa_dir:
            entries, preferences = backup_import._parse_bundle(
                raw, {}, set(), ("MONITOR_MAX_PARALLEL",), lambda value: True, nfa_dir)[:2]
        # The designs are neither refused nor taken for configuration files.
        self.assertEqual(entries, [])
        self.assertEqual(preferences, {"MONITOR_MAX_PARALLEL": "250"})

    def test_setup_exports_and_restores_through_this_module(self):
        self.assertIn("designs = inventory_bundle.collect_active(INVENTORY_STATE_DIR)", SETUP_API)
        # A design that cannot be read is named in the reply; the bundle is still made.
        self.assertIn("left_out.append('The Inventory designs were left out of the bundle: '",
                      SETUP_API)
        self.assertIn("result['inventory'] = inventory_bundle.restore(", SETUP_API)
        # Same state directory as the Inventory page.
        self.assertIn("os.environ.get('AI_STATE_DIR', '/var/lib/nfa/ai'), 'inventory')", SETUP_API)
        self.assertIn("INVENTORY_DIR = os.path.join(AI_STATE_DIR, 'inventory')", INVENTORY_API)
        self.assertIn("open(os.path.join(INVENTORY_DIR, '.activation.lock'), 'a')", INVENTORY_API)
        # The page names what came with the bundle and has the designs published.
        self.assertIn("' Inventory: '+d.inventory.join('; ')+'.'", SETUP_PAGE)
        self.assertIn("fetch('/inventory-api.sh?action=list')", SETUP_PAGE)


class SetupRoundTripTests(backup_fixture.BMCSetupBackupRoundTripTest):
    """Setup's own export and import handlers, with a design in the state directory."""

    # The fixture's own test runs in its own file.
    test_setup_export_then_restore_preserves_bmc_mappings_and_managed_link = None

    def test_design_in_use_is_exported_and_restored_with_the_configuration(self):
        (self.application / "tracking.yaml").write_text(
            "version: 1\ndefault_state: commissioning\nswitches: {}\n")
        versions = self.inventory_state / "p2p"
        versions.mkdir(parents=True)
        (versions / "100-aaaaaaaa.json").write_text(json.dumps(wrapper("p2p", P2P, "P2P v1.xlsx")))
        (versions / "active.json").write_text(json.dumps({"active": "100-aaaaaaaa.json", "ts": 1}))

        exported = self.call_setup("backup-export", {"include_key": False})
        self.assertTrue(exported["success"], exported)
        self.assertIn("inventory/p2p.json", exported["files"])
        self.assertNotIn("warnings", {k: v for k, v in exported.items() if v})

        # Another host: nothing in Inventory yet.
        for path in versions.iterdir():
            path.unlink()
        restored = self.call_setup("backup-import", {"data": exported["data"]})
        self.assertTrue(restored["success"], restored)
        self.assertEqual(restored["restored"], ["tracking.yaml"])
        self.assertEqual(restored["inventory"], ["P2P cabling restored and in use"])
        (version,) = sorted(path.name for path in versions.glob("*-*.json"))
        self.assertEqual(json.loads((versions / version).read_text())["data"], P2P)
        self.assertEqual(json.loads((versions / "active.json").read_text())["active"], version)

    def test_a_bundle_without_designs_restores_as_before(self):
        (self.application / "tracking.yaml").write_text(
            "version: 1\ndefault_state: commissioning\nswitches: {}\n")
        exported = self.call_setup("backup-export", {"include_key": False})
        self.assertEqual(exported["files"], ["tracking.yaml"])
        restored = self.call_setup("backup-import", {"data": exported["data"]})
        self.assertEqual(restored["inventory"], [])


if __name__ == "__main__":
    unittest.main()
