#!/usr/bin/env python3
"""The Inventory designs travel in a Setup backup bundle.

Export adds the design in use of each kind; restore stores it as a version
and puts it in use only where the host has none. The transaction that
restores the configuration files does not know these entries and skips them.
"""

import base64
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
                                        device_locations.validate_design, now=now,
                                        resolve_locations=device_locations.resolve_locations)


class ExportTests(InventoryCase):
    def test_only_the_design_in_use_of_each_kind_is_collected(self):
        self.put("p2p", "100-aaaaaaaa.json", wrapper("p2p", {"old": True}))
        self.put("p2p", "200-bbbbbbbb.json", wrapper("p2p", P2P), in_use=True)
        self.put("ipam", "300-cccccccc.json", wrapper("ipam", {"format": "ipam"}))  # none in use
        collected = inventory_bundle.collect_active(str(self.state))
        self.assertEqual([kind for kind, _content in collected], ["p2p"])
        self.assertEqual(json.loads(collected[0][1])["data"], P2P)

    def test_a_pointer_or_version_that_cannot_be_used_is_reported(self):
        self.put("p2p", "200-bbbbbbbb.json", {"kind": "p2p", "data": "not a design"}, in_use=True)
        (self.state / "ipam").mkdir(parents=True)
        (self.state / "ipam" / "active.json").write_text('{"active": "../../etc/passwd"}')
        (self.state / "locations").mkdir()
        (self.state / "locations" / "active.json").write_text("not json")
        with self.assertRaisesRegex(ValueError, "P2P cabling"):
            inventory_bundle.collect_active(str(self.state))
        warnings = []
        self.assertEqual(inventory_bundle.collect_active(str(self.state), warnings=warnings), [])
        self.assertEqual(len(warnings), 3)
        for label in inventory_bundle.LABELS.values():
            self.assertIn(label, " ".join(warnings))
        self.assertEqual(inventory_bundle.collect_active(str(self.state / "missing")), [])


class RestoreTests(InventoryCase):
    def test_malformed_ipam_is_neither_exported_nor_restored_as_active(self):
        bad = wrapper("ipam", {"format":"ipam", "fabric":"corrupt"})
        self.put("ipam", "100-aaaaaaaa.json", bad, in_use=True)
        warnings = []
        self.assertEqual(inventory_bundle.collect_active(str(self.state), warnings=warnings), [])
        self.assertIn("left out", warnings[0])
        notes = self.restore({"inventory/ipam.json":bad})
        self.assertIn("fabric", " ".join(notes))
        good = wrapper("ipam", {"fabric":[{"hostname":"leaf1"}]})
        self.assertIn("replaced an unusable", " ".join(self.restore({"inventory/ipam.json":good})))
        self.assertNotEqual(self.in_use("ipam"), "100-aaaaaaaa.json")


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

    def test_restore_joins_the_upload_sequence_and_respects_retention(self):
        for sequence in range(1, 11):
            old = dict(wrapper("p2p", {"connections": [], "index": sequence}), sequence=sequence)
            self.put("p2p", f"100-{sequence:08x}.json", old, in_use=sequence == 1)
        with patch.dict(os.environ, {"INVENTORY_KEEP": "10"}):
            self.restore({"inventory/p2p.json": wrapper("p2p", P2P, "restored.json")}, now=100)
            self.restore({"inventory/p2p.json": wrapper("p2p", {"connections": []}, "next.json")}, now=100)
        listed = inventory_bundle.list_versions(str(self.state / "p2p"))
        self.assertEqual([v["sequence"] for v in listed], list(range(12, 2, -1)) + [1])
        self.assertEqual(listed[1]["filename"], "restored.json")
        self.assertTrue(listed[-1]["active"])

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

    def test_a_bundle_that_was_unpacked_and_packed_again(self):
        """tar czf bundle.tgz . writes ./inventory/p2p.json: the files came back, the designs did not."""
        self.assertEqual(self.restore({"./inventory/p2p.json": wrapper("p2p", P2P)}), ["P2P cabling restored and in use"])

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


# Cabling that says where its devices are, as a P2P workbook with rack columns does.
P2P_PLACED = {"connections": [{"source_name": "leaf-01", "source_rack": "R7", "source_ru": "20",
                               "dest_name": "spine-01", "dest_rack": "R2", "dest_ru": "40-41"}]}


class RestoreUnderTheUmaskOfSetupTests(InventoryCase):
    """setup-api.sh runs with umask 077; the monitor reads as a member of the group.

    A restore onto an NFA that had no design yet made the directories for the
    owner alone. stage_inventory_designs.py could not open them, and Run NFA
    ended with "report publication failed".
    """

    def setUp(self):
        super().setUp()
        self.addCleanup(os.umask, os.umask(0o077))

    def mode(self, path):
        return stat.S_IMODE(Path(path).stat().st_mode) & 0o777

    def test_setup_restores_with_that_umask(self):
        self.assertIn("\numask 077\n", SETUP_API)
        self.assertLess(SETUP_API.index("\numask 077\n"), SETUP_API.index("inventory_bundle.restore("))

    def test_the_directories_a_restore_makes_are_open_to_the_group(self):
        self.restore({"inventory/p2p.json": wrapper("p2p", P2P),
                      "inventory/locations.json": wrapper("locations", LOCATIONS, "racks.csv")})
        for directory in (self.state, self.state / "p2p", self.state / "locations"):
            self.assertEqual(self.mode(directory), 0o750, directory)
        # The files stay what the Inventory page writes.
        (version,) = self.versions("p2p")
        self.assertEqual(self.mode(self.state / "p2p" / version), 0o660)
        self.assertEqual(self.mode(self.state / "p2p" / "active.json"), 0o660)

    def test_a_directory_an_earlier_restore_left_closed_is_opened(self):
        (self.state / "p2p").mkdir(parents=True)
        os.chmod(self.state / "p2p", 0o700)
        os.chmod(self.state, 0o700)
        self.restore({"inventory/p2p.json": wrapper("p2p", P2P)})
        self.assertEqual(self.mode(self.state), 0o750)
        self.assertEqual(self.mode(self.state / "p2p"), 0o750)

    def test_a_directory_that_is_wider_stays_as_it_is(self):
        (self.state / "p2p").mkdir(parents=True)
        os.chmod(self.state / "p2p", 0o770)
        self.restore({"inventory/p2p.json": wrapper("p2p", P2P)})
        self.assertEqual(self.mode(self.state / "p2p"), 0o770)


class RestoreAgainstTheCablingTests(InventoryCase):
    def test_a_mapping_that_moves_a_device_of_the_cabling_is_not_put_in_use(self):
        self.put("p2p", "100-aaaaaaaa.json", wrapper("p2p", P2P_PLACED), in_use=True)
        (note,) = self.restore({"inventory/locations.json": wrapper("locations", LOCATIONS)})
        self.assertTrue(note.startswith(
            "Rack / Unit Mapping restored as a version and not put in use, because it places "
            "devices elsewhere than the P2P cabling in use ("), note)
        # Which device, and the two places.
        for part in ("leaf-01", "R7 / U20 (p2p)", "R1 / U12 (locations)"):
            self.assertIn(part, note)
        self.assertTrue(note.endswith("resolve that in Inventory, then choose Use as Design"))
        self.assertEqual(len(self.versions("locations")), 1)
        self.assertFalse((self.state / "locations" / "active.json").exists())
        self.assertTrue(inventory_bundle.restored_any([note]))

    def test_a_mapping_that_agrees_with_the_cabling_is_put_in_use(self):
        agreeing = dict(P2P_PLACED, connections=[dict(P2P_PLACED["connections"][0],
                                                      source_rack="R1", source_ru="12")])
        self.put("p2p", "100-aaaaaaaa.json", wrapper("p2p", agreeing), in_use=True)
        notes = self.restore({"inventory/locations.json": wrapper("locations", LOCATIONS)})
        self.assertEqual(notes, ["Rack / Unit Mapping restored and in use"])
        self.assertEqual(self.in_use("locations"), self.versions("locations")[0])

    def test_the_cabling_of_the_same_bundle_is_the_one_the_mapping_is_checked_against(self):
        notes = self.restore({"inventory/p2p.json": wrapper("p2p", P2P_PLACED),
                              "inventory/locations.json": wrapper("locations", LOCATIONS)})
        self.assertEqual(notes[0], "P2P cabling restored and in use")
        self.assertIn("not put in use", notes[1])
        self.assertFalse((self.state / "locations" / "active.json").exists())

    def test_cabling_is_put_in_use_and_names_what_the_mapping_in_use_places_elsewhere(self):
        self.put("locations", "100-bbbbbbbb.json", wrapper("locations", LOCATIONS), in_use=True)
        (note,) = self.restore({"inventory/p2p.json": wrapper("p2p", P2P_PLACED)})
        self.assertTrue(note.startswith("P2P cabling restored and in use; the Rack / Unit Mapping "
                                        "in use places devices elsewhere ("), note)
        self.assertIn("leaf-01", note)
        self.assertEqual(self.in_use("p2p"), self.versions("p2p")[0])


class RestoreOntoTheSameHostTests(InventoryCase):
    def test_the_design_in_use_restored_from_its_own_backup_stays_one_version(self):
        # As the Inventory page stores an upload: named after the bytes of the workbook.
        stored = dict(wrapper("ipam", {"subnets": [{"name": "loopbacks", "cidr": "10.0.0.0/24"}]}),
                      sha="5ca1ab1e", ts=100)
        self.put("ipam", "100-5ca1ab1e.json", stored, in_use=True)
        ((kind, content),) = inventory_bundle.collect_active(str(self.state))
        members = {inventory_bundle.member_name(kind): content}
        self.assertEqual(self.restore(members), ["IP allocation is already the design in use"])
        self.assertEqual(self.restore(members, now=3000), ["IP allocation is already the design in use"])
        self.assertEqual(self.versions("ipam"), ["100-5ca1ab1e.json"])
        self.assertEqual(self.in_use("ipam"), "100-5ca1ab1e.json")

    def test_of_two_versions_of_one_workbook_the_one_in_use_is_the_one_meant(self):
        # The same workbook uploaded twice: two versions, the second in use.
        stored = dict(wrapper("ipam", {"subnets": [{"name": "loopbacks", "cidr": "10.0.0.0/24"}]}),
                      sha="5ca1ab1e")
        self.put("ipam", "100-5ca1ab1e.json", dict(stored, ts=100))
        self.put("ipam", "200-5ca1ab1e.json", dict(stored, ts=200), in_use=True)
        ((kind, content),) = inventory_bundle.collect_active(str(self.state))
        notes = self.restore({inventory_bundle.member_name(kind): content})
        self.assertEqual(notes, ["IP allocation is already the design in use"])
        self.assertEqual(self.versions("ipam"), ["100-5ca1ab1e.json", "200-5ca1ab1e.json"])
        self.assertEqual(self.in_use("ipam"), "200-5ca1ab1e.json")

    def test_restore_matches_an_active_reupload_with_a_distinct_version_suffix(self):
        stored = dict(wrapper("ipam", {"subnets": []}), sha="5ca1ab1e")
        self.put("ipam", "100-5ca1ab1e.json", stored)
        self.put("ipam", "100-00abcdef.json", dict(stored, filename="second.json"), in_use=True)
        notes = self.restore({"inventory/ipam.json": stored})
        self.assertEqual(notes, ["IP allocation is already the design in use"])
        self.assertEqual(self.in_use("ipam"), "100-00abcdef.json")
        self.assertEqual(len(self.versions("ipam")), 2)

    def test_a_design_whose_data_changed_is_another_version(self):
        stored = dict(wrapper("ipam", {"subnets": [{"name": "loopbacks", "cidr": "10.0.0.0/24"}]}),
                      sha="5ca1ab1e", ts=100)
        self.put("ipam", "100-5ca1ab1e.json", stored, in_use=True)
        changed = dict(stored, data={"subnets": [{"name": "loopbacks", "cidr": "10.0.1.0/24"}]})
        (note,) = self.restore({"inventory/ipam.json": changed})
        self.assertIn("restored as a version; choose Use as Design", note)
        self.assertEqual(len(self.versions("ipam")), 2)
        self.assertEqual(self.in_use("ipam"), "100-5ca1ab1e.json")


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
        self.assertIn("designs = inventory_bundle.collect_active(INVENTORY_STATE_DIR, warnings=left_out)", SETUP_API)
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

    def test_backup_during_uncommitted_activation_must_retry(self):
        import fcntl
        self.inventory_state.mkdir()
        (self.application / "tracking.yaml").write_text("switches: {}\n")
        with (self.inventory_state / ".activation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            response = self.call_setup("backup-export", {"include_key": False})
            self.assertFalse(response["success"], response)
            self.assertIn("Retry", response["error"])
        self.assertTrue(self.call_setup("backup-export", {"include_key": False})["success"])

    def test_p2p_must_be_usable_on_export_and_restore(self):
        versions = self.inventory_state / "p2p"
        versions.mkdir(parents=True)
        (versions / "active.json").write_text(json.dumps({"active": "100-aaaaaaaa.json"}))
        item = wrapper("p2p", {"connections": "broken"})
        (versions / "100-aaaaaaaa.json").write_text(json.dumps(item))
        exported = self.call_setup("backup-export", {"include_key": False})
        self.assertFalse(exported["success"])
        self.assertIn("P2P cabling", exported["error"])
        raw = bundle({"inventory/p2p.json": item})
        imported = self.call_setup("backup-import", {"data": base64.b64encode(raw).decode()})
        self.assertFalse(imported["success"])

    def test_restore_repairs_dangling_ipam_version(self):
        versions = self.inventory_state / "ipam"
        versions.mkdir(parents=True)
        pointer = versions / "active.json"
        pointer.write_text(json.dumps({"active": "100-aaaaaaaa.json"}))
        raw = bundle({"inventory/ipam.json": wrapper("ipam", {"fabric": []})})
        result = self.call_setup("backup-import", {"data": base64.b64encode(raw).decode()})
        self.assertTrue(result["success"])
        self.assertIn("replaced an unusable", result["inventory"][0])
        active = versions / json.loads(pointer.read_text())["active"]
        self.assertEqual(json.loads(active.read_text())["data"], {"fabric": []})

    def test_invalid_locations_are_skipped_without_promising_an_empty_backup(self):
        versions = self.inventory_state / "locations"
        versions.mkdir(parents=True)
        (versions / "active.json").write_text(json.dumps({"active": "100-aaaaaaaa.json"}))
        data = wrapper("locations", {"locations": []})  # missing the required format
        (versions / "100-aaaaaaaa.json").write_text(json.dumps(data))
        empty = self.call_setup("backup-export", {"include_key": False})
        self.assertFalse(empty["success"], empty)
        self.assertIn("Rack / Unit Mapping was left out", empty["error"])
        (self.application / "tracking.yaml").write_text("switches: {}\n")
        result = self.call_setup("backup-export", {"include_key": False})
        self.assertTrue(result["success"], result)
        self.assertEqual(result["files"], ["tracking.yaml"])
        self.assertIn("Rack / Unit Mapping was left out", " ".join(result["warnings"]))

    def test_missing_active_version_warns_and_preserves_the_other_design(self):
        for kind in ("p2p", "ipam"):
            versions = self.inventory_state / kind
            versions.mkdir(parents=True)
            (versions / "active.json").write_text(json.dumps({"active": "100-aaaaaaaa.json"}))
        (versions / "100-aaaaaaaa.json").write_text(json.dumps(wrapper("ipam", {"fabric": []})))
        result = self.call_setup("backup-export", {"include_key": False})
        self.assertTrue(result["success"], result)
        self.assertEqual(result["files"], ["inventory/ipam.json"])
        self.assertIn("P2P cabling", " ".join(result["warnings"]))

    def test_export_enforces_restore_limit_on_the_complete_compressed_bundle(self):
        (self.application / "tracking.yaml").write_text("switches: {}\n")
        versions = self.inventory_state / "p2p"
        versions.mkdir(parents=True)
        (versions / "active.json").write_text(json.dumps({"active": "100-aaaaaaaa.json"}))
        (versions / "100-aaaaaaaa.json").write_text(json.dumps(wrapper("p2p", P2P)))
        original = self.call_setup("backup-export", {"include_key": False})
        self.assertEqual(original["files"], ["tracking.yaml", "inventory/p2p.json"])
        size = len(base64.b64decode(original["data"]))
        # Exercise both sides of the actual gzip boundary without a 32 MiB fixture.
        with patch.object(backup_import, "MAX_BUNDLE_BYTES", size):
            exported = self.call_setup("backup-export", {"include_key": False})
            self.assertTrue(exported["success"], exported)
            restored = self.call_setup("backup-import", {"data": exported["data"]})
            self.assertTrue(restored["success"], restored)
        with patch.object(backup_import, "MAX_BUNDLE_BYTES", size - 1):
            refused = self.call_setup("backup-export", {"include_key": False})
            self.assertFalse(refused["success"], refused)
            self.assertIn("restore limit", refused["error"])
            self.assertNotIn("data", refused)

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

    def test_a_backup_of_designs_only_is_restored(self):
        designs = {"p2p": P2P, "ipam": {"subnets": [{"name": "loopbacks", "cidr": "10.0.0.0/24"}]},
                   "locations": LOCATIONS}
        for kind, data in designs.items():
            with self.subTest(kind=kind):
                versions = self.inventory_state / kind
                versions.mkdir(parents=True, exist_ok=True)
                (versions / "100-aaaaaaaa.json").write_text(json.dumps(wrapper(kind, data)))
                (versions / "active.json").write_text(
                    json.dumps({"active": "100-aaaaaaaa.json", "ts": 1}))
                exported = self.call_setup("backup-export", {"include_key": False})
                self.assertTrue(exported["success"], exported)
                self.assertEqual(exported["files"], ["inventory/%s.json" % kind])
                # An empty host.
                for path in versions.iterdir():
                    path.unlink()
                restored = self.call_setup("backup-import", {"data": exported["data"]})
                self.assertTrue(restored["success"], restored)
                self.assertEqual(restored["restored"], [])
                self.assertEqual(restored["inventory"],
                                 ["%s restored and in use" % inventory_bundle.LABELS[kind]])
                (version,) = sorted(path.name for path in versions.glob("*-*.json"))
                self.assertEqual(json.loads((versions / "active.json").read_text())["active"], version)
                for path in versions.iterdir():
                    path.unlink()

    def test_an_archive_that_holds_nothing_is_still_refused(self):
        for members in ({}, {"README.txt": b"nothing of a backup\n"},
                        {"inventory/p2p.json": b"not a design"}):
            with self.subTest(members=sorted(members)):
                answer = self.call_setup(
                    "backup-import", {"data": base64.b64encode(bundle(members)).decode()})
                self.assertFalse(answer["success"], answer)
                self.assertIn("No recognized config files inside the archive", answer["error"])
        self.assertIn("' Inventory: '+d.inventory.join('; ')+'.'", SETUP_PAGE)
        self.assertIn("Restored the Inventory designs of the backup", SETUP_PAGE)

    def test_a_bundle_without_designs_restores_as_before(self):
        (self.application / "tracking.yaml").write_text(
            "version: 1\ndefault_state: commissioning\nswitches: {}\n")
        exported = self.call_setup("backup-export", {"include_key": False})
        self.assertEqual(exported["files"], ["tracking.yaml"])
        restored = self.call_setup("backup-import", {"data": exported["data"]})
        self.assertEqual(restored["inventory"], [])


if __name__ == "__main__":
    unittest.main()
