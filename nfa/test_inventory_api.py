#!/usr/bin/env python3
"""Contract tests for the inventory-api.sh python heredoc (html/inventory-api.sh).

The heredoc is extracted and executed as a real subprocess with the same env
contract CGI provides (ACTION/KIND/QS_* + state dirs pointed at a tempdir),
mirroring the extract-heredoc pattern of test_nfa_config_write.py.
"""

import base64
import fcntl
import json
import zipfile
import io
import os
import select
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
INVENTORY_API = ROOT / "html" / "inventory-api.sh"
sys.path.insert(0, str(ROOT / "nfa"))
from stage_inventory_designs import stage_active_designs


def extract_heredoc(source: str, marker: str) -> str:
    lines = source.splitlines()
    start = next(
        index
        for index, line in enumerate(lines)
        if f"<< '{marker}'" in line or f'<< "{marker}"' in line or f"<< {marker}" in line
    ) + 1
    end = next(index for index in range(start, len(lines)) if lines[index] == marker)
    return "\n".join(lines[start:end]) + "\n"


def inventory_api_env(case, action, **env_overrides):
    env = {
        "PATH": str(case.root / "bin") + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TOPOLOGY_FILE": str(case.web_root / "topology.dot"),
        "TOPOLOGY_CONFIG_FILE": str(case.web_root / "topology_config.yaml"),
        "DEVICES_FILE": str(case.root / "devices.yaml"),
        "PARSE_DEVICES": str(ROOT / "nfa" / "parse_devices.py"),
        "TOPOLOGY_EDGES": str(ROOT / "nfa" / "topology_edges.py"),
        "INVENTORY_LOCK": str(case.web_root / ".inventory.lock"),
        "DIRECT_WRITE_STATE_DIR": str(case.root / "journals"),
        "WEB_ROOT": str(case.web_root),
        "AI_STATE_DIR": str(case.state_dir),
        "SETUP_SAFETY": str(ROOT / "html" / "setup_safety.py"),
        "NFA_DIR": str(case.root),
        "ACTION": action,
    }
    env.update({k: str(v) for k, v in env_overrides.items()})
    return env


class InventoryApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = INVENTORY_API.read_text(encoding="utf-8")
        cls.block = extract_heredoc(source, "PYTHON_END")
        compile(cls.block, str(INVENTORY_API), "exec")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.web_root = self.root / "web"
        self.state_dir = self.root / "ai"
        self.web_root.mkdir()
        self.state_dir.mkdir()
        self.script = self.root / "inventory_api_block.py"
        self.script.write_text(self.block, encoding="utf-8")
        # Run the real configuration helper with a local service identity and
        # a temporary host lock. Inventory's per-target locks and atomic writes
        # remain active, including expected-revision checks during Apply.
        bindir = self.root / "bin"
        bindir.mkdir()
        sudo = bindir / "sudo"
        sudo.write_text("#!" + sys.executable + "\n" + textwrap.dedent("""\
            import fcntl, os, sys
            from pathlib import Path
            args = sys.argv[sys.argv.index('--') + 1:]
            assert Path(args[0]).resolve() == Path(os.environ['SETUP_SAFETY']).resolve()
            sys.path.insert(0, str(Path(args[0]).parent))
            import setup_safety
            def acquire_host_lock():
                fd = os.open(Path(os.environ['NFA_DIR']) / '.host.lock', os.O_CREAT | os.O_RDWR, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX)
                return fd
            setup_safety.acquire_global_configuration_lock = acquire_host_lock
            sys.argv = args
            raise SystemExit(setup_safety._main())
            """))
        sudo.chmod(0o755)

    def tearDown(self):
        self.temporary.cleanup()

    def run_api(self, action, **env_overrides):
        proc = subprocess.run(
            [sys.executable, str(self.script)],
            env=inventory_api_env(self, action, **env_overrides), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        try:
            return json.loads(proc.stdout)
        except ValueError:
            self.fail("non-JSON response: %r (stderr: %r)" % (proc.stdout, proc.stderr))

    def seed_version(self, kind, name, data, filename="design.xlsx"):
        directory = self.state_dir / "inventory" / kind
        directory.mkdir(parents=True, exist_ok=True)
        ts = int(name.split("-", 1)[0])
        wrapper = {
            "kind": kind,
            "filename": filename,
            "ts": ts,
            "sha": name.split("-", 1)[1].split(".")[0],
            "summary": {},
            "data": data,
        }
        (directory / name).write_text(json.dumps(wrapper), encoding="utf-8")
        return directory / name

    def set_active(self, kind, name):
        directory = self.state_dir / "inventory" / kind
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "active.json").write_text(
            json.dumps({"active": name, "ts": 1}), encoding="utf-8"
        )

    def test_a_plan_with_switches_that_nfa_does_not_know(self):
        """The plan called leaf-08 "leaf-88": its cables were on no page, and nothing said so."""
        def cable(source, port, dest, dest_port, **more):
            return dict({"source_name": source, "source_port": port, "dest_name": dest, "dest_port": dest_port, "network_type": "eth",
                         "connection_type": "general", "sheet_name": "GPU Rails"}, **more)

        name = "1700000001-aaaaaaaa.json"
        self.seed_version("p2p", name, {"connections": [
            cable("spine-01", "1", "leaf-01.example.com", "49"), cable("spine-01", "2", "leaf-88", "49"), cable("leaf-88", "1", "gpu-01", "HCA 1"),
            cable("leaf-01.example.com", "1", "gpu-02", "eth0", network_type="ib")]})
        self.set_active("p2p", name)
        kinds = lambda: [issue["kind"] for issue in self.run_api("validate", KIND="p2p")["report"]["issues"]]
        self.assertEqual(kinds(), ["unusable-name"])        # no inventory yet: that step comes next
        inventory = self.root / "devices.yaml"
        inventory.write_text("devices:\n  192.0.2.1: SPINE-01\n  192.0.2.2: leaf-01\n", encoding="utf-8")
        self.assertEqual(kinds(), ["unusable-name", "switch-not-monitored"])
        unknown = "1 of the 3 switches in the plan are not in devices.yaml: leaf-88."
        for scope, first in (("full", '1 link(s) are left out of topology.dot, because'), ("eth-only", '1 link(s) are left out of topology.dot, because')):
            preview = self.run_api("generate-topology", QS_SCOPE=scope, QS_MODE="preview")
            self.assertTrue(preview["success"], preview)
            self.assertIn(first, preview["warnings"][0])
            self.assertIn('gpu-01 "HCA 1"', preview["warnings"][0])
            self.assertIn(unknown, preview["warnings"][-1])
            self.assertEqual(any("1 links are left out because their tab counts as InfiniBand: 'GPU Rails'" in text for text in preview["warnings"]), scope == "eth-only")
        inventory.write_text("devices:\n  192.0.2.9: oob-01\n", encoding="utf-8")
        self.assertIn("No switch of the plan is in devices.yaml: leaf-01.example.com, leaf-88, spine-01. NFA does not read them",
                      self.run_api("generate-topology", QS_SCOPE="full", QS_MODE="preview")["warnings"][-1])

    def test_a_file_that_is_no_workbook_says_what_to_do(self):
        body = self.root / "body.json"
        strict = io.BytesIO()
        with zipfile.ZipFile(strict, "w") as archive:
            archive.writestr("xl/workbook.xml", '<workbook xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main"><sheets/></workbook>')
            archive.writestr("xl/_rels/workbook.xml.rels", "<Relationships/>")
        for content, advice in ((strict.getvalue(), "saved as Strict Open XML: save it in Excel as Excel Workbook (.xlsx)"),
                                (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600, "protected with a password, or is an old .xls: save it in Excel as .xlsx without a password"),
                                (b"PK\x03\x04 half of a file", "the file is damaged or no Excel workbook: save or download it once more")):
            for kind in ("p2p", "ipam", "locations"):
                body.write_text(json.dumps({"kind": kind, "filename": "plan.xlsx", "content_b64": base64.b64encode(content).decode()}))
                self.assertIn(advice, self.run_api("upload", POST_DATA_FILE=body)["error"])

    def test_first_report_publication_rebuilds_active_web_designs(self):
        stage = self.web_root / "stage"
        stage.mkdir()
        inventory = self.state_dir / "inventory"
        # A new, as-yet unconfigured instance can publish its first report.
        stage_active_designs(inventory, stage)
        self.assertEqual(list(stage.iterdir()), [])

        version = "1700000001-aaaaaaaa.json"
        designs = {
            "p2p": {"connections": [{"seq": 1024}]},
            "ipam": {"fabric": [{"hostname": "leaf01"}]},
            "locations": {"locations": [{"hostname": "leaf01", "rack": "F01"}]},
        }
        for kind, data in designs.items():
            self.seed_version(kind, version, data)
            self.set_active(kind, version)
        # There is no existing web generation and Inventory has not been opened.
        stage_active_designs(inventory, stage)
        for kind, data in designs.items():
            actual = json.loads((stage / f"active-{kind}.json").read_text())
            self.assertEqual(actual["_active_version"], version)
            self.assertEqual(actual["_source_file"], "design.xlsx")
            for key, value in data.items():
                self.assertEqual(actual[key], value)

    def test_stage_rejects_broken_or_unsafe_active_authority(self):
        stage = self.web_root / "stage"
        stage.mkdir()
        directory = self.state_dir / "inventory" / "ipam"
        self.set_active("ipam", "1700000001-aaaaaaaa.json")
        version = directory / "1700000001-aaaaaaaa.json"
        outside = self.root / "other.json"
        outside.write_text(json.dumps({"kind": "ipam", "data": {"fabric": []}}))
        for bad_reference in ("missing", "symlink", "traversal"):
            with self.subTest(reference=bad_reference):
                if bad_reference == "symlink":
                    version.symlink_to(outside)
                elif bad_reference == "traversal":
                    version.unlink()
                    self.set_active("ipam", "../../../other.json")
                with self.assertRaises((OSError, ValueError)):
                    stage_active_designs(directory.parent, stage)
                self.assertFalse((stage / "active-ipam.json").exists())

    def test_list_repairs_unreadable_and_superseded_design_copies(self):
        version = "1700000002-bbbbbbbb.json"
        self.seed_version("p2p", version, {"connections": [{"dest_port": "swp2"}]})
        self.set_active("p2p", version)
        copy = self.web_root / "monitor-results" / "active-p2p.json"
        copy.parent.mkdir()
        for stale in ('{"_active_version":"1700000001-aaaaaaaa.json"}', '{'):
            copy.write_text(stale)
            self.assertEqual(self.run_api("list")["republished"], {"p2p": True})
            data = json.loads(copy.read_text())
            self.assertEqual(data["_active_version"], version)
            self.assertEqual(data["connections"][0]["dest_port"], "swp2")
            self.assertEqual(self.run_api("list")["republished"], {})

    def test_read_only_p2p_copy_blocks_activation_until_publication_can_succeed(self):
        old, new = "1700000001-aaaaaaaa.json", "1700000002-bbbbbbbb.json"
        for version, port in ((old, "swp1"), (new, "swp2")):
            self.seed_version("p2p", version, {"connections": [{
                "source_name": "leaf", "source_port": "swp1",
                "dest_name": "spine", "dest_port": port,
            }]})
        self.check_read_only_activation("p2p", old, new, "connections", "dest_port", "swp2")

    def test_grouped_cabling_is_readable_in_both_active_copies(self):
        name = "1700000001-aaaaaaaa.json"
        design = {"connections_by_type":{"EW":[{"source_name":"leaf1","source_port":"swp1",
                                                "dest_name":"spine1","dest_port":"swp2"}]}}
        original = self.seed_version("p2p", name, design)
        self.set_active("p2p", name)
        payload = self.run_api("active-design", KIND="p2p")["design"]
        public = json.loads((self.web_root / "monitor-results/active-p2p.json").read_text())
        self.assertEqual(payload["connections"][0]["dest_name"], "spine1")
        self.assertEqual(public["connections"], payload["connections"])
        self.assertEqual(self.run_api("validate", KIND="p2p")["report"]["counts"]["total_records"], 1)
        result = self.run_api("generate-topology", QS_SCOPE="full")
        self.assertEqual(result["stats"]["edges"], 1)
        self.assertIn('"leaf1":"swp1" -- "spine1":"swp2"', result["preview"])
        self.assertEqual(json.loads(original.read_text())["data"], design)

    def test_empty_p2p_cannot_replace_an_existing_topology(self):
        name = "1700000001-aaaaaaaa.json"
        self.seed_version("p2p", name, {"connections_by_type": {"EW": []}})
        self.set_active("p2p", name)
        result = self.run_api("generate-topology", QS_SCOPE="full")
        self.assertFalse(result["success"])
        self.assertNotIn("token", result)

    def test_ipam_without_a_switch_cannot_empty_the_device_list(self):
        devices = self.root / "devices.yaml"
        devices.write_text("devices:\n  192.0.2.1: leaf-01 @leaf\n")
        name = "1700000001-aaaaaaaa.json"
        for fabric in ([], [{"hostname": "leaf-01", "role": "leaf", "mgmt_ip": ""}]):
            self.seed_version("ipam", name, {"fabric": fabric})
            self.set_active("ipam", name)
            result = self.run_api("generate-devices")
            self.assertFalse(result["success"])
            self.assertIn("No switch with a management IP", result["error"])
            self.assertNotIn("token", result)

    def test_a_workbook_without_an_ip_sheet_is_named_in_the_warnings(self):
        sys.path.insert(0, str(ROOT / "html"))
        import ai_ipam
        from test_ai_p2p import build_xlsx
        path = self.root / "cabling.xlsx"
        build_xlsx(path, [("Cables", [["Source Name", "Source Port", "Dest Name", "Dest Port"],
                                      ["leaf-01", "swp1", "spine-01", "swp1"]])])
        result = ai_ipam.parse_workbook(path)
        self.assertEqual((result["total_records"], result["skipped_sheets"]), (0, ["Cables"]))
        self.assertIn("no IP allocation sheet was recognised", result["warnings"][0])
        build_xlsx(path, [("Notes", [["Version"], ["1"]]),
                          ("Switches", [["Hostname", "Role", "Management IP"], ["leaf-01", "leaf", "192.0.2.1"]])])
        self.assertEqual(ai_ipam.parse_workbook(path)["warnings"], [])

    def test_missing_active_mapping_cannot_silently_resolve_a_location_conflict(self):
        name = "1700000001-aaaaaaaa.json"
        self.seed_version("p2p", name, {"connections": [
            {"source_name": "leaf", "source_rack": "R1", "source_ru": "4"}]})
        self.set_active("p2p", name)
        self.assertEqual(self.run_api("device-locations")["locations"]["leaf"]["rack"], "R1")
        mapping = self.seed_version("locations", name, {"locations": [
            {"hostname": "leaf", "rack": "R2", "unit": "4"}]})
        self.set_active("locations", name)
        self.assertTrue(self.run_api("device-locations")["conflicts"])
        mapping.unlink()
        result = self.run_api("device-locations")
        self.assertFalse(result["success"])
        self.assertIn("locations", result["error"])
        self.assertNotIn("locations", result)
        (mapping.parent / "active.json").write_text("{")
        self.assertFalse(self.run_api("device-locations")["success"])
        self.set_active("p2p", "1700000002-bbbbbbbb.json")
        recovered = self.run_api("activate", KIND="p2p", QS_VERSION=name)
        self.assertTrue(recovered["success"])
        self.assertIn("locations", recovered["warnings"][0])
        self.assertFalse(self.run_api("device-locations")["success"])

    def test_ports_that_a_switch_shut_itself_come_with_the_locations(self):
        self.assertEqual(self.run_api("device-locations")["shut_ports"], {})
        sidecar = self.root / "lldp-results" / "lldp_neighbors.json"
        sidecar.parent.mkdir()
        sidecar.write_text(json.dumps({"ports": {
            "Leaf-01": {"swp3": {"oper": "DOWN", "shut_by": "BPDU guard"}, "swp4": {"oper": "UP"}},
            "leaf-02": {"swp3": {"oper": "DOWN"}}}}))
        self.assertEqual(self.run_api("device-locations")["shut_ports"], {"leaf-01": {"swp3": "BPDU guard"}})
        sidecar.write_text("{")
        self.assertEqual(self.run_api("device-locations")["shut_ports"], {})

    def test_bad_ipam_pointer_does_not_hide_valid_versions_or_stop_recovery(self):
        version = "1700000001-aaaaaaaa.json"
        self.seed_version("ipam", version, {"fabric":[]})
        self.seed_version("p2p", version, {"connections":[]})
        self.set_active("p2p", version)
        self.set_active("ipam", "old-broken.json")
        result = self.run_api("list")
        self.assertTrue(result["success"])
        self.assertEqual(set(result["version_errors"]), {"ipam"})
        for kind in ("p2p","ipam"):
            self.assertEqual(len(result["versions"][kind]), 1)
        self.assertTrue(self.run_api("activate", KIND="ipam", QS_VERSION=version)["success"])
        self.assertFalse(self.run_api("list")["version_errors"])

    def test_invalid_ipam_version_cannot_replace_the_active_design(self):
        prior, current = "1700000001-aaaaaaaa.json", "1700000002-bbbbbbbb.json"
        self.seed_version("ipam", prior, {"fabric":[]})
        self.set_active("ipam", prior)
        for field, bad in (("fabric","corrupt"), ("subnets",[None]), ("hosts",[{"assignments":{}}])):
            self.seed_version("ipam", current, {field:bad})
            result = self.run_api("activate", KIND="ipam", QS_VERSION=current)
            self.assertFalse(result["success"])
            self.assertIn("IPAM", result["error"])
            self.assertEqual(self.run_api("active-design", KIND="ipam")["version"], prior)

    def test_read_only_ipam_copy_keeps_ask_ai_and_inventory_on_the_same_address(self):
        old, new = "1700000001-aaaaaaaa.json", "1700000002-bbbbbbbb.json"
        for version, ip in ((old, "192.0.2.1"), (new, "192.0.2.2")):
            self.seed_version("ipam", version, {"fabric": [{"hostname": "leaf-01", "mgmt_ip": ip}]})
        self.check_read_only_activation("ipam", old, new, "fabric", "mgmt_ip", "192.0.2.2")

    def check_read_only_activation(self, kind, old, new, section, key, value):
        self.assertTrue(self.run_api("activate", KIND=kind, QS_VERSION=old)["published"])
        copy = self.web_root / "monitor-results" / f"active-{kind}.json"
        pointer = self.state_dir / "inventory" / kind / "active.json"
        prior = json.loads(pointer.read_text())
        # A read-only mount blocks both the atomic replace and unlink.
        # Root can ignore mode bits in CI, so simulate the same two errors.
        copy.parent.chmod(0o555)
        try:
            if os.access(copy.parent, os.W_OK):
                self.script.write_text(textwrap.dedent("""\
                    import os
                    replace, unlink = os.replace, os.unlink
                    def readonly(fn, path, *args):
                        if os.path.basename(path) in ('active-p2p.json', 'active-ipam.json'):
                            raise PermissionError()
                        return fn(*args, path)
                    os.replace = lambda src, dst: readonly(replace, dst, src)
                    os.unlink = lambda path: readonly(unlink, path)
                    """) + self.block)
            options = {"KIND": kind, "SETUP_SAFETY": ROOT / "html" / "missing-helper"}
            result = self.run_api("activate", QS_VERSION=new, **options)
            self.assertFalse(result["success"], result)
            self.assertIn("Could not remove stale published design", result["error"])
            self.assertEqual(json.loads(pointer.read_text()), prior)
            self.assertEqual(self.run_api("list")["republished"], {})
            api = self.run_api("active-design", **options)
            self.assertEqual(api["version"], old)
            self.assertEqual(api["design"][section], json.loads(copy.read_text())[section])
        finally:
            copy.parent.chmod(0o755)
            self.script.write_text(self.block)
        self.assertTrue(self.run_api("activate", KIND=kind, QS_VERSION=new)["published"])
        self.assertEqual(json.loads(copy.read_text())[section][0][key], value)

    def test_a_workbook_keeps_the_name_of_the_uploaded_file(self):
        # The analysis named the temporary copy: "P2P nfa-upl-m6e7dqxa.xlsx".
        sys.path.insert(0, str(ROOT / "html"))
        import ai_p2p
        from test_ai_p2p import build_xlsx
        path, body = self.root / "any.xlsx", self.root / "body.json"
        sheets = {"p2p": ("Cables", [["Source Name", "Source Port", "Dest Name", "Dest Port"],
                                     ["leaf-01", "swp1", "spine-01", "swp1"]]),
                  "ipam": ("Switches", [["Hostname", "Role", "Management IP"], ["leaf-01", "leaf", "192.0.2.1"]])}
        for kind, sheet in sheets.items():
            with self.subTest(kind=kind):
                build_xlsx(path, [sheet])
                body.write_text(json.dumps({"kind": kind, "filename": "Hall 2 v3.xlsx",
                                            "content_b64": base64.b64encode(path.read_bytes()).decode()}))
                version = self.run_api("upload", POST_DATA_FILE=body)["version"]
                stored = json.loads((self.state_dir / "inventory" / kind / version).read_text())
                self.assertEqual(stored["data"]["source_file"], "Hall 2 v3.xlsx")
        # A design uploaded before that: its published copy has the name beside it
        published = {"source_file": "nfa-upl-m6e7dqxa.xlsx", "_source_file": "Hall 2 v2.xlsx", "connections": []}
        self.assertEqual(ai_p2p.load_connections(json.dumps(published))["source_file"], "Hall 2 v2.xlsx")

    def test_same_second_reupload_keeps_the_active_source_filename(self):
        self.script.write_text(self.block.replace("ts = int(time.time())", "ts = 1700000001"))
        body = self.root / "body.json"

        def upload(filename):
            content = base64.b64encode(b'{"connections": []}').decode()
            body.write_text(json.dumps({"kind": "p2p", "filename": filename, "content_b64": content}))
            return self.run_api("upload", POST_DATA_FILE=body)["version"]

        first = upload("1.json")
        self.assertTrue(self.run_api("activate", KIND="p2p", QS_VERSION=first)["published"])
        second = upload("second.json")
        self.assertNotEqual(first, second)
        listed = self.run_api("list")
        self.assertEqual(listed["republished"], {})
        newest, active = listed["versions"]["p2p"]
        self.assertEqual([newest["version"], active["version"]], [second, first])
        self.assertEqual(newest["sha"], active["sha"])
        self.assertEqual(newest["filename"], "second.json")
        self.assertTrue(active["active"])
        self.assertEqual(active["filename"], "1.json")
        published = json.loads((self.web_root / "monitor-results" / "active-p2p.json").read_text())
        self.assertEqual(published["_source_file"], "1.json")

    def test_retention_orders_same_second_uploads_and_keeps_active_version(self):
        self.script.write_text(self.block.replace("ts = int(time.time())", "ts = 1700000001"))
        body = self.root / "body.json"
        versions = []
        for index in range(17):
            body.write_text(json.dumps({"kind": "p2p", "filename": "test.json",
                                        "data": {"connections": [], "plan": index}}))
            versions.append(self.run_api("upload", POST_DATA_FILE=body)["version"])
            if not index:
                self.set_active("p2p", versions[0])
        current = self.run_api("list")["versions"]["p2p"]
        self.assertEqual([v["version"] for v in current], versions[:-11:-1] + [versions[0]])

    @unittest.skipUnless(shutil.which("flock"), "monitor uses the flock utility")
    def test_activation_during_report_swap_publishes_to_the_new_web_tree(self):
        old = "1700000001-aaaaaaaa.json"
        new = "1700000002-bbbbbbbb.json"
        for version, hostname in ((old, "leaf01"), (new, "leaf02")):
            self.seed_version("ipam", version, {"fabric": [{"hostname": hostname}]})
        self.set_active("ipam", old)
        destination = self.web_root / "monitor-results"
        stage = self.web_root / "stage"
        destination.mkdir()
        stage.mkdir()
        (stage / "new-report.txt").touch()

        # Stop the actual monitor publisher at its last step, inside the lock.
        monitor_source = (ROOT / "nfa/monitor.sh").read_text()
        start = monitor_source.index("\npublish_monitor_results_stage()") + 1
        function = monitor_source[start:monitor_source.index("\nnormalize_web_stage_permissions()", start)]
        bash = '''
NFA_PRIV=()
activate_monitor_results_stage() {
    echo ready-for-swap
    cat >/dev/null
    mv "$2" "$2.old" && mv "$1" "$2"
}
''' + function + '\npublish_monitor_results_stage "$WEB_ROOT/stage" "$WEB_ROOT/monitor-results"\n'
        env = {**os.environ, "WEB_ROOT": str(self.web_root),
               "AI_STATE_DIR": str(self.state_dir), "SCRIPT_DIR": str(ROOT / "nfa")}

        # Expose the exact moment the real CGI attempts the same directory lock.
        # An uncontested acquisition here is a regression, whether or not the
        # process happens to finish before the monitor swaps the directories.
        probe = '''
import fcntl, os
_flock = fcntl.flock
def observed_flock(fd, operation):
    if operation == fcntl.LOCK_EX and os.path.samestat(os.fstat(fd), os.stat(os.environ["WEB_ROOT"])):
        try:
            _flock(fd, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            print("waiting-for-publisher", flush=True)
        else:
            raise RuntimeError("monitor is about to swap reports without the design publication lock")
    return _flock(fd, operation)
fcntl.flock = observed_flock
'''
        self.script.write_text(probe + self.block)
        with subprocess.Popen(["bash", "-c", bash], env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as publisher:
            self.assertTrue(select.select([publisher.stdout], [], [], 10)[0])
            self.assertEqual(publisher.stdout.readline().strip(), "ready-for-swap")
            self.assertEqual(json.loads((stage / "active-ipam.json").read_text())["_active_version"], old)
            with subprocess.Popen([sys.executable, str(self.script)],
                                  env=inventory_api_env(self, "activate", KIND="ipam", QS_VERSION=new),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as cgi:
                try:
                    self.assertTrue(select.select([cgi.stdout], [], [], 10)[0], "activation never attempted the lock")
                    self.assertEqual(cgi.stdout.readline().strip(), "waiting-for-publisher")
                finally:
                    publisher.stdin.close()  # allow the swap and then the activation to finish
                output, error = cgi.communicate(timeout=10)
                self.assertEqual(cgi.returncode, 0, error)
                self.assertTrue(json.loads(output)["published"])
            self.assertEqual(publisher.wait(timeout=10), 0)
        self.assertTrue((destination / "new-report.txt").exists())
        published = json.loads((destination / "active-ipam.json").read_text())
        self.assertEqual(published["_active_version"], new)
        self.assertEqual(published["fabric"], [{"hostname": "leaf02"}])

    # ---- delete ----------------------------------------------------------

    def test_delete_cannot_remove_a_version_between_restore_lookup_and_activation(self):
        version = "1700000000-cccccccc.json"
        path = self.seed_version("p2p", version, {"connections": []})
        with (self.state_dir / "inventory" / ".activation.lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            result = self.run_api("delete", KIND="p2p", QS_VERSION=version)
            self.assertFalse(result["success"])
            self.assertIn("retry", result["error"])
            self.set_active("p2p", version)
        self.assertFalse(self.run_api("delete", KIND="p2p", QS_VERSION=version)["success"])
        self.assertTrue(path.is_file())

    def test_delete_removes_non_active_version(self):
        active = "1700000001-aaaaaaaa.json"
        stale = "1700000000-bbbbbbbb.json"
        self.seed_version("p2p", active, {"connections": []})
        stale_path = self.seed_version("p2p", stale, {"connections": []})
        self.set_active("p2p", active)

        result = self.run_api("delete", KIND="p2p", QS_VERSION=stale)

        self.assertTrue(result.get("success"), result)
        self.assertFalse(stale_path.exists())
        remaining = [v["version"] for v in result.get("versions", [])]
        self.assertEqual(remaining, [active])

    def test_delete_refuses_active_version(self):
        active = "1700000001-aaaaaaaa.json"
        active_path = self.seed_version("ipam", active, {"fabric": []})
        self.set_active("ipam", active)

        result = self.run_api("delete", KIND="ipam", QS_VERSION=active)

        self.assertFalse(result.get("success"))
        self.assertIn("active", result.get("error", "").lower())
        self.assertTrue(active_path.exists())

    def test_delete_rejects_malformed_version_id(self):
        result = self.run_api("delete", KIND="p2p", QS_VERSION="../../etc/passwd")
        self.assertFalse(result.get("success"))
        self.assertIn("invalid version id", result.get("error", ""))

    def test_delete_missing_version_fails(self):
        result = self.run_api("delete", KIND="p2p",
                              QS_VERSION="1700000000-cccccccc.json")
        self.assertFalse(result.get("success"))
        self.assertIn("not found", result.get("error", ""))

    def test_delete_accepts_json_body(self):
        active = "1700000001-aaaaaaaa.json"
        stale = "1700000000-bbbbbbbb.json"
        self.seed_version("p2p", active, {"connections": []})
        stale_path = self.seed_version("p2p", stale, {"connections": []})
        self.set_active("p2p", active)
        body = self.root / "body.json"
        body.write_text(json.dumps({"kind": "p2p", "version": stale}),
                        encoding="utf-8")

        result = self.run_api("delete", POST_DATA_FILE=body)

        self.assertTrue(result.get("success"), result)
        self.assertFalse(stale_path.exists())

    # ---- bootstrap-status probe -------------------------------------------

    def test_bootstrap_status_probe_is_clean_and_unavailable(self):
        result = self.run_api("bootstrap-status")
        self.assertTrue(result.get("success"))
        self.assertFalse(result.get("available"))

    # ---- validate (ipam mgmt_ip checks) -----------------------------------

    def test_validate_ipam_flags_mgmt_ip_issues(self):
        version = "1700000002-dddddddd.json"
        data = {
            "fabric": [
                {"hostname": "leaf01", "mgmt_ip": "10.0.0.1", "role": "leaf"},
                {"hostname": "leaf02", "mgmt_ip": "10.0.0.1", "role": "leaf"},
                {"hostname": "leaf03", "mgmt_ip": "10.0.0.999", "role": "leaf"},
                {"hostname": "leaf04", "role": "leaf"},
                {"hostname": "leaf05", "mgmt_ip": "10.0.0.5", "role": "leaf"},
            ],
            "subnets": [], "hosts": [], "l3_links": [], "warnings": [],
        }
        self.seed_version("ipam", version, data)
        self.set_active("ipam", version)

        result = self.run_api("validate", KIND="ipam")

        self.assertTrue(result.get("success"), result)
        issues = result["report"]["issues"]
        kinds = {i["kind"] for i in issues}
        self.assertIn("duplicate-mgmt-ip", kinds)
        self.assertIn("invalid-mgmt-ip", kinds)
        self.assertIn("missing-mgmt-ip", kinds)
        dup = next(i for i in issues if i["kind"] == "duplicate-mgmt-ip")
        self.assertEqual(dup["severity"], "error")
        self.assertIn("leaf01", dup["message"])
        self.assertIn("leaf02", dup["message"])
        invalid = next(i for i in issues if i["kind"] == "invalid-mgmt-ip")
        self.assertEqual(invalid["severity"], "error")
        self.assertIn("leaf03", invalid["message"])
        missing = next(i for i in issues if i["kind"] == "missing-mgmt-ip")
        self.assertEqual(missing["severity"], "warning")
        self.assertIn("leaf04", missing["message"])
        # A clean record raises nothing about leaf05.
        self.assertFalse(any("leaf05" in i["message"] for i in issues))

    def test_conflicting_addresses_of_one_hostname_block_devices_generation(self):
        version = "1700000003-eeeeeeee.json"
        rows = [{"hostname": "leaf-01", "role": "leaf", "mgmt_ip": "192.0.2.1"},
                {"hostname": "LEAF-01", "role": "leaf", "mgmt_ip": "192.0.2.2"}]
        path = self.root / "devices.yaml"
        before = "devices:\n  192.0.2.3: leaf-old\n"
        path.write_text(before)
        for records in (rows, rows[::-1]):
            self.seed_version("ipam", version, {"fabric": records})
            self.set_active("ipam", version)
            issues = self.run_api("validate", KIND="ipam")["report"]["issues"]
            self.assertEqual([(i["severity"], i["kind"]) for i in issues],
                             [("error", "conflicting-mgmt-ip")])
            for mode in ("preview", "apply"):
                result = self.run_api("generate-devices", QS_MODE=mode, QS_ROLES="ipam")
                self.assertFalse(result["success"])
                self.assertNotIn("token", result)
                self.assertIn("192.0.2.1", result["error"])
                self.assertIn("192.0.2.2", result["error"])
                self.assertEqual(path.read_text(), before)
        rows[0]["mgmt_ip"] = "2001:0db8::1"
        rows[1]["mgmt_ip"] = "2001:db8::1"
        self.seed_version("ipam", version, {"fabric": rows})
        issues = self.run_api("validate", KIND="ipam")["report"]["issues"]
        self.assertEqual([(i["severity"], i["kind"]) for i in issues],
                         [("warning", "duplicate-record")])
        result = self.run_api("generate-devices", QS_ROLES="ipam")
        self.assertEqual(result["preview"].count("2001:db8::1"), 1)

    def test_duplicate_ipam_host_with_different_roles_cannot_pick_by_row_order(self):
        version = "1700000003-eeeeeeee.json"
        rows = [{"hostname": "switch-01", "role": role, "mgmt_ip": "192.0.2.1"}
                for role in ("leaf", "spine")]
        for records in (rows, rows[::-1]):
            self.seed_version("ipam", version, {"fabric": records})
            self.set_active("ipam", version)
            issues = self.run_api("validate", KIND="ipam")["report"]["issues"]
            self.assertEqual([(i["severity"], i["kind"]) for i in issues], [("error", "conflicting-role")])
            for mode in ("preview", "apply"):
                result = self.run_api("generate-devices", QS_MODE=mode, QS_ROLES="ipam")
                self.assertFalse(result["success"])
                self.assertNotIn("token", result)
                self.assertIn("Conflicting roles", result["error"])

    def test_a_sheet_without_roles_is_only_a_duplicate_record(self):
        version = "1700000003-eeeeeeee.json"
        given = {"hostname": "leaf-01", "role": "compute_leaf", "mgmt_ip": "192.0.2.1"}
        bare = {"hostname": "leaf-01", "mgmt_ip": "192.0.2.1", "asn": 65001}
        for rows in ([given, bare], [bare, given]):
            self.seed_version("ipam", version, {"fabric": rows})
            self.set_active("ipam", version)
            issues = self.run_api("validate", KIND="ipam")["report"]["issues"]
            self.assertEqual([(i["severity"], i["kind"]) for i in issues], [("warning", "duplicate-record")])
            result = self.run_api("generate-devices", QS_MODE="preview", QS_ROLES="ipam")
            self.assertIn("leaf-01 @compute_leaf", result["preview"])
        rows = [bare, given, dict(given, role="spine")]
        self.seed_version("ipam", version, {"fabric": rows})
        issues = self.run_api("validate", KIND="ipam")["report"]["issues"]
        self.assertIn(("error", "conflicting-role"), [(i["severity"], i["kind"]) for i in issues])

    def test_validate_ipam_clean_design_has_no_issues(self):
        version = "1700000003-eeeeeeee.json"
        data = {
            "fabric": [
                {"hostname": "leaf01", "mgmt_ip": "10.0.0.1", "role": "leaf"},
                {"hostname": "spine01", "mgmt_ip": "10.0.0.2", "role": "spine"},
            ],
            "subnets": [], "hosts": [], "l3_links": [], "warnings": [],
        }
        self.seed_version("ipam", version, data)
        self.set_active("ipam", version)

        result = self.run_api("validate", KIND="ipam")

        self.assertTrue(result.get("success"), result)
        self.assertEqual(result["report"]["issues"], [])

    def test_validate_ipam_detects_equivalent_ipv6_spelling(self):
        version = "1700000003-eeeeeeee.json"
        data = {"fabric": [
            {"hostname": "leaf01", "mgmt_ip": "2001:db8::10", "role": "leaf"},
            {"hostname": "leaf02", "mgmt_ip": "2001:0DB8:0:0:0:0:0:10", "role": "leaf"},
            {"hostname": "leaf03", "mgmt_ip": "fe80::1%eth0", "role": "leaf"},
            {"hostname": "leaf04", "mgmt_ip": "fe80::1%eth1", "role": "leaf"},
            {"hostname": "leaf05", "mgmt_ip": "192.0.2.10", "role": "leaf"},
        ]}
        self.seed_version("ipam", version, data)
        self.set_active("ipam", version)
        result = self.run_api("validate", KIND="ipam")
        self.assertTrue(result.get("success"), result)
        issues = result["report"]["issues"]
        self.assertEqual(len(issues), 1, issues)
        self.assertEqual(issues[0]["kind"], "duplicate-mgmt-ip")
        self.assertIn("leaf01", issues[0]["message"])
        self.assertIn("leaf02", issues[0]["message"])

    def test_active_p2p_keeps_cabling_matrix_path_in_both_wiring_feeds(self):
        path = {"compute_tray_id": "T1", "shuffle_box_id": "SB-01", "cassette_id": "02", "shuffle_port": "A4"}
        row = dict(path, source_name="leaf01", source_port="swp1", dest_name="gpu01", dest_port="eth1")
        body = self.root / "upload.json"
        body.write_text(json.dumps({
            "kind": "p2p", "filename": "cables.json",
            "content_b64": base64.b64encode(json.dumps([row]).encode()).decode(),
        }))
        upload = self.run_api("upload", POST_DATA_FILE=body)
        self.assertTrue(upload.get("success"), upload)
        activated = self.run_api("activate", KIND="p2p", QS_VERSION=upload["version"])
        self.assertTrue(activated.get("published"), activated)
        published = self.web_root / "monitor-results" / "active-p2p.json"
        direct = json.loads(published.read_text())
        fallback = self.run_api("active-design", KIND="p2p")
        self.assertTrue(fallback.get("success"), fallback)
        for design in (direct, fallback["design"]):
            record, = design["connections"]
            self.assertEqual({k: record[k] for k in path}, path)

    def test_upload_warns_on_equivalent_ipv6_fabric_address(self):
        ansible_dir = self.root / "ansible"
        profiles = ansible_dir / "inventory" / "group_vars" / "all" / "vlan_profiles.yaml"
        profiles.parent.mkdir(parents=True)
        profiles.write_text(
            "vlan_profiles:\n  tenant:\n    vlans:\n      100:\n"
            "        vrr_vip: '2001:0DB8:0:0:0:0:0:1/64'\n"
            "        even_ip: '192.0.2.1/24'\n", encoding="utf-8")
        design = {"format": "ipam", "hosts": [
            {"hostname": "host-v6", "assignments": [{"ip": "2001:db8::1"}]},
            {"hostname": "host-v4", "assignments": [{"ip": "192.0.2.1"}]},
            {"hostname": "host-clean", "assignments": [{"ip": "2001:db8::2"}]},
        ]}
        body = self.root / "upload.json"
        body.write_text(json.dumps({
            "kind": "ipam", "filename": "design.json",
            "content_b64": base64.b64encode(json.dumps(design).encode()).decode(),
        }), encoding="utf-8")
        result = self.run_api("upload", POST_DATA_FILE=body, ANSIBLE_DIR=ansible_dir)
        self.assertTrue(result.get("success"), result)
        stored = self.state_dir / "inventory" / "ipam" / result["version"]
        warnings = json.loads(stored.read_text())["data"]["warnings"]
        self.assertIn("assigns 2 address(es)", warnings[0])
        self.assertIn("host-v6", warnings[0])
        self.assertIn("host-v4", warnings[0])
        self.assertNotIn("host-clean", warnings[0])

    # ---- topology preview source_version -----------------------------------

    def test_topology_preview_reports_top_level_source_version(self):
        version = "1700000004-ffffffff.json"
        data = {
            "connections": [
                {"source_name": "leaf01", "source_port": "swp1",
                 "dest_name": "spine01", "dest_port": "swp1",
                 "connection_type": "fabric", "network_type": "eth"},
            ],
        }
        self.seed_version("p2p", version, data)
        self.set_active("p2p", version)

        result = self.run_api("generate-topology", QS_MODE="preview")

        self.assertTrue(result.get("success"), result)
        self.assertEqual(result.get("source_version"), version)
        self.assertIn(" -- ", result.get("preview", ""))

    def test_apply_requires_the_revision_previewed_for_every_generated_file(self):
        version = "1700000004-ffffffff.json"
        self.seed_version("ipam", version, {"fabric": [
            {"hostname": "leaf-01", "role": "leaf", "mgmt_ip": "192.0.2.1"}]})
        self.seed_version("p2p", version, {"connections": [
            {"source_name": "leaf-01", "source_port": "swp1", "dest_name": "spine-01",
             "dest_port": "swp1", "connection_type": "fabric", "network_type": "eth"}]})
        for kind in ("ipam", "p2p"):
            self.set_active(kind, version)
        cases = [
            ("generate-devices", self.root / "devices.yaml", "devices:\n  192.0.2.1: leaf-01 @leaf\n",
             "  192.0.2.2: leaf-02 @leaf\n"),
            ("generate-topology", self.web_root / "topology.dot", "graph {}\n", "// Edited\n"),
            ("generate-topology-config", self.web_root / "topology_config.yaml", "topology: full\n", "# Edited\n"),
        ]
        for action, target, initial, edit in cases:
            with self.subTest(action=action):
                target.write_text(initial)
                preview = self.run_api(action, QS_SCOPE="full")
                self.assertTrue(preview["success"], preview)
                body = self.root / "confirmation.json"
                body.write_text(json.dumps({"confirm": preview["token"]}))
                target.write_text(initial + edit)
                refused = self.run_api(action, QS_MODE="apply", QS_SCOPE="full", POST_DATA_FILE=body)
                self.assertFalse(refused["success"])
                self.assertEqual(target.read_text(), initial + edit)
                refreshed = self.run_api(action, QS_SCOPE="full")
                self.assertNotEqual(preview["token"], refreshed["token"])
                body.write_text(json.dumps({"confirm": refreshed["token"]}))
                applied = self.run_api(action, QS_MODE="apply", QS_SCOPE="full", POST_DATA_FILE=body)
                self.assertTrue(applied["success"], applied)
                self.assertEqual(target.read_text(), refreshed["preview"])

    def test_device_roles_come_from_the_ansible_inventory_then_from_the_design(self):
        version = "1700000004-ffffffff.json"
        self.seed_version("ipam", version, {"fabric": [
            {"hostname": "ns-leaf-01", "role": "tan_leaf", "mgmt_ip": "192.0.2.1"},
            {"hostname": "ext-fw-01", "role": "external_fw", "mgmt_ip": "192.0.2.2"}]})
        self.set_active("ipam", version)
        ansible = self.root / "ansible"
        (ansible / "inventory").mkdir(parents=True)
        (ansible / "inventory" / "inventory.ini").write_text("[ns_leaf]\nns-leaf-01\n\n[all_leaf:children]\nns_leaf\n")
        target = self.root / "devices.yaml"
        target.write_text("devices:\n  192.0.2.1: ns-leaf-01 @ns_leaf\n  192.0.2.2: ext-fw-01 @external_fw\n")

        # The inventory is asked first, without being told to.
        preview = self.run_api("generate-devices", ANSIBLE_DIR=ansible)
        self.assertTrue(preview["success"], preview)
        self.assertEqual(preview["diff"], {"added": [], "changed": [], "removed": []})
        self.assertEqual(preview["roles"], {
            "wanted": "ansible", "inventory": "inventory.ini", "devices": 2, "from_inventory": 1,
            "renamed": [{"hostname": "ns-leaf-01", "role": "ns_leaf", "ipam": "tan_leaf"}]})
        self.assertEqual(self.run_api("generate-devices", ANSIBLE_DIR=ansible, QS_ROLES="ansible")["token"],
                         preview["token"])

        # The design alone: another file, so another token.
        design = self.run_api("generate-devices", ANSIBLE_DIR=ansible, QS_ROLES="ipam")
        self.assertIn("ns-leaf-01 @tan_leaf", design["preview"])
        self.assertEqual(design["roles"]["wanted"], "ipam")
        self.assertEqual(design["roles"]["inventory"], "")
        self.assertEqual([item["hostname"] for item in design["diff"]["changed"]], ["ns-leaf-01"])
        self.assertNotEqual(design["token"], preview["token"])

        # What was previewed with one source is not written with the other.
        body = self.root / "confirmation.json"
        body.write_text(json.dumps({"confirm": design["token"]}))
        refused = self.run_api("generate-devices", ANSIBLE_DIR=ansible, QS_MODE="apply", POST_DATA_FILE=body)
        self.assertFalse(refused["success"])
        applied = self.run_api("generate-devices", ANSIBLE_DIR=ansible, QS_MODE="apply", QS_ROLES="ipam",
                               POST_DATA_FILE=body)
        self.assertTrue(applied["success"], applied)
        self.assertIn("ns-leaf-01 @tan_leaf", target.read_text())

        # inventory/hosts is read where there is no inventory.ini; without
        # either, or without an Ansible directory, the design decides.
        (ansible / "inventory" / "inventory.ini").rename(ansible / "inventory" / "hosts")
        self.assertEqual(self.run_api("generate-devices", ANSIBLE_DIR=ansible)["roles"]["inventory"], "hosts")
        (ansible / "inventory" / "hosts").unlink()
        for directory in (ansible, "", "none"):
            with self.subTest(ansible_dir=str(directory)):
                without = self.run_api("generate-devices", ANSIBLE_DIR=directory)
                self.assertTrue(without["success"], without)
                self.assertEqual((without["roles"]["inventory"], without["roles"]["from_inventory"]), ("", 0))
                self.assertIn("ns-leaf-01 @tan_leaf", without["preview"])

        unknown = self.run_api("generate-devices", QS_ROLES="lldp")
        self.assertFalse(unknown["success"])
        self.assertEqual(unknown["error"], "roles must be one of: ansible, ipam")

    def test_a_switch_does_not_take_the_role_of_another_with_its_short_name(self):
        # The inventory holds leaf-01.east.example; the design holds a leaf-01.west.example as well.
        version = "1700000004-ffffffff.json"
        self.seed_version("ipam", version, {"fabric": [
            {"hostname": "leaf-01.east.example", "role": "leaf", "mgmt_ip": "192.0.2.1"},
            {"hostname": "leaf-01.west.example", "role": "leaf", "mgmt_ip": "192.0.2.2"}]})
        self.set_active("ipam", version)
        ansible = self.root / "ansible"
        (ansible / "inventory").mkdir(parents=True)
        (ansible / "inventory" / "inventory.ini").write_text("[east_leaf]\nleaf-01.east.example\n")
        target = self.root / "devices.yaml"
        target.write_text("devices: {}\n")

        preview = self.run_api("generate-devices", ANSIBLE_DIR=ansible)
        self.assertTrue(preview["success"], preview)
        self.assertEqual(preview["roles"], {
            "wanted": "ansible", "inventory": "inventory.ini", "devices": 2, "from_inventory": 1,
            "renamed": [{"hostname": "leaf-01.east.example", "role": "east_leaf", "ipam": "leaf"}]})
        body = self.root / "confirmation.json"
        body.write_text(json.dumps({"confirm": preview["token"]}))
        applied = self.run_api("generate-devices", ANSIBLE_DIR=ansible, QS_MODE="apply", POST_DATA_FILE=body)
        self.assertTrue(applied["success"], applied)
        # What a role of devices.yaml selects: parse_devices.py -r.
        selected = subprocess.run(
            [sys.executable, "-B", str(ROOT / "nfa" / "parse_devices.py"), "-f", str(target), "-r", "east_leaf",
             "--format", "json"], capture_output=True, text=True, timeout=60)
        self.assertEqual(selected.returncode, 0, selected.stderr)
        self.assertEqual([device["hostname"] for device in json.loads(selected.stdout)], ["leaf-01.east.example"])
        self.assertIn("192.0.2.2: leaf-01.west.example @leaf\n", target.read_text())

    def test_apply_keeps_two_sites_apart_even_with_shared_device_labels_and_ports(self):
        version = "1700000004-ffffffff.json"
        switches = []
        cables = []
        for i, site in enumerate(("east", "west"), start=1):
            leaf = f"leaf-01.{site}.example"
            switches.append({"hostname": leaf, "device": "leaf-01", "role": site + "_leaf",
                             "mgmt_ip": f"192.0.2.{i}"})
            cables.append({"source_name": leaf, "source_port": "1-1", "dest_name": f"spine-01.{site}.example",
                           "dest_port": "64-2", "network_type": "eth", "connection_type": "fabric"})
        cables.append({"source_name": "leaf-01", "source_port": "2-1", "dest_name": "spine-01",
                       "dest_port": "63-2", "network_type": "eth", "connection_type": "fabric"})
        self.seed_version("ipam", version, {"fabric": switches})
        self.seed_version("p2p", version, {"connections": cables})
        for kind in ("ipam", "p2p"):
            self.set_active(kind, version)
        ansible = self.root / "ansible"
        (ansible / "inventory").mkdir(parents=True)
        (ansible / "inventory" / "inventory.ini").write_text("[east_leaf]\nleaf-01 ansible_host=192.0.2.1\n")
        devices = self.root / "devices.yaml"
        devices.write_text("devices: {}\n")
        topology = self.web_root / "topology.dot"
        topology.write_text("graph {}\n")
        body = self.root / "confirmation.json"
        for action in ("generate-devices", "generate-topology"):
            preview = self.run_api(action, ANSIBLE_DIR=ansible, QS_SCOPE="full")
            body.write_text(json.dumps({"confirm": preview["token"]}))
            result = self.run_api(action, ANSIBLE_DIR=ansible, QS_SCOPE="full", QS_MODE="apply", POST_DATA_FILE=body)
            self.assertTrue(result["success"], result)
        self.assertIn('"leaf-01":"swp2s0" -- "spine-01":"swp63s1"', topology.read_text())
        for switch in switches:
            self.assertIn(f'{switch["hostname"]} @{switch["role"]}', devices.read_text())
            self.assertIn(f'"{switch["hostname"]}":"swp1s0" -- ', topology.read_text())

    def test_a_file_that_is_no_ini_inventory_is_not_named_as_the_source_of_the_roles(self):
        version = "1700000004-ffffffff.json"
        self.seed_version("ipam", version, {"fabric": [
            {"hostname": "leaf-01", "role": "leaf", "mgmt_ip": "192.0.2.1"},
            {"hostname": "spine-01", "role": "spine", "mgmt_ip": "192.0.2.2"}]})
        self.set_active("ipam", version)
        ansible = self.root / "ansible"
        (ansible / "inventory").mkdir(parents=True)
        (self.root / "devices.yaml").write_text("devices: {}\n")
        # Ansible reads a YAML inventory from a file without an extension; NFA reads INI.
        hosts = ansible / "inventory" / "hosts"
        hosts.write_text("all:\n  children:\n    east_leaf:\n      hosts:\n        leaf-01:\n"
                         "    east_spine:\n      hosts:\n        spine-01:\n")
        preview = self.run_api("generate-devices", ANSIBLE_DIR=ansible)
        self.assertTrue(preview["success"], preview)
        self.assertEqual(preview["roles"], {"wanted": "ansible", "inventory": "", "not_ini": "hosts",
                                            "devices": 2, "from_inventory": 0, "renamed": []})
        self.assertIn("leaf-01 @leaf", preview["preview"])
        self.assertIn("spine-01 @spine", preview["preview"])
        # The same inventory as INI is the source of both roles, and is named.
        hosts.write_text("[east_leaf]\nleaf-01\n\n[east_spine]\nspine-01\n")
        preview = self.run_api("generate-devices", ANSIBLE_DIR=ansible)
        self.assertEqual((preview["roles"]["inventory"], preview["roles"]["from_inventory"]), ("hosts", 2))
        self.assertNotIn("not_ini", preview["roles"])
        self.assertIn("leaf-01 @east_leaf", preview["preview"])
        # An INI inventory that lists none of the devices is still the file that was asked.
        hosts.write_text("[east_leaf]\nleaf-09\n")
        preview = self.run_api("generate-devices", ANSIBLE_DIR=ansible)
        self.assertEqual((preview["roles"]["inventory"], preview["roles"]["from_inventory"]), ("hosts", 0))
        self.assertNotIn("not_ini", preview["roles"])

    def test_the_default_scope_says_what_it_leaves_out_as_infiniband(self):
        def links(sheet, network, numbers):
            return [{"source_name": f"leaf{number:02}", "source_port": "swp1", "dest_name": "spine01",
                     "dest_port": f"swp{number}", "sheet_name": sheet, "network_type": network,
                     "connection_type": "compute" if network == "ib" else "general"} for number in numbers]

        version = "1700000005-ffffffff.json"
        self.seed_version("p2p", version, {"connections": links("Leaf to Spine", "ib", range(1, 5))})
        self.set_active("p2p", version)
        result = self.run_api("generate-topology")
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "No links resolved for this topology scope. 4 links between switches are left "
                         "out because their tab counts as InfiniBand: 'Leaf to Spine'. Choose Full fabric to include them.")
        self.assertEqual(self.run_api("generate-topology", QS_SCOPE="full")["stats"]["edges"], 4)

        self.seed_version("p2p", version, {"connections": [
            *links("Converged", "eth", range(1, 5)), *links("SU 1", "ib", [11]), *links("SU 2", "ib", [21, 22]),
            *links("SU 3", "ib", [31]), *links("SU 4", "ib", [41])]})
        result = self.run_api("generate-topology")
        self.assertEqual(result["stats"]["edges"], 4)
        self.assertEqual(result["warnings"], ["5 links between switches are left out because their tab counts as "
                         "InfiniBand: 'SU 2', 'SU 1', 'SU 3' and 1 more. Choose Full fabric to include them."])
        self.assertEqual(self.run_api("generate-topology", QS_SCOPE="full").get("warnings", []), [])

    def test_the_topology_config_names_the_devices_as_the_topology_does(self):
        # display-aliases.json: the gpu-01 of the design is compute02 in LLDP.
        version = "1700000004-ffffffff.json"
        self.seed_version("ipam", version, {"fabric": [
            {"hostname": "leaf-01", "role": "leaf", "mgmt_ip": "192.0.2.1"},
            {"hostname": "spine-01", "role": "spine", "mgmt_ip": "192.0.2.2"}]})
        self.seed_version("p2p", version, {"connections": [
            {"source_name": "leaf-01", "source_port": "swp1", "dest_name": "spine-01", "dest_port": "swp1",
             "connection_type": "fabric", "network_type": "eth"},
            {"source_name": "gpu-01", "source_port": "eth1", "dest_name": "leaf-01", "dest_port": "swp2",
             "connection_type": "fabric", "network_type": "eth"}]})
        for kind in ("ipam", "p2p"):
            self.set_active(kind, version)
        (self.web_root / "topology.dot").write_text("graph {}\n")
        (self.web_root / "topology_config.yaml").write_text("topology: minimal\n")

        plain = self.run_api("generate-topology-config")
        self.assertTrue(plain["success"], plain)
        self.assertIn('pattern: "^gpu"', plain["preview"])

        (self.web_root / "display-aliases.json").write_text(
            json.dumps({"devices": {"compute02": "gpu-01"}, "interfaces": {}}))
        topology = self.run_api("generate-topology", QS_SCOPE="full")
        self.assertIn('"compute02":"eth1" -- "leaf-01":"swp2"', topology["preview"])
        config = self.run_api("generate-topology-config")
        self.assertTrue(config["success"], config)
        self.assertIn('pattern: "^compute02"', config["preview"])
        self.assertNotIn("gpu", config["preview"])
        # Another file than without the alias: the token of that preview does not apply it.
        self.assertNotEqual(config["token"], plain["token"])

    def test_role_labels_in_extended_devices_remain_text_for_collectors(self):
        import parse_devices
        import yaml
        labels = ['on', 'off', 'no', 'leaf']
        version = '1700000004-ffffffff.json'
        rows = [dict(hostname=f'leaf-{i}', role=role, mgmt_ip=f'192.0.2.{i}')
                for i, role in enumerate(labels, 1)]
        self.seed_version('ipam', version, {'fabric': rows})
        self.set_active('ipam', version)
        target = self.root / 'devices.yaml'
        target.write_text(yaml.safe_dump({'devices': {
            entry['mgmt_ip']: dict(hostname=entry['hostname'], username='fabricops')
            for entry in rows}}))
        preview = self.run_api('generate-devices', QS_ROLES='ipam')
        self.assertTrue(preview['success'], preview)
        body = self.root / 'confirmation.json'
        body.write_text(json.dumps({'confirm': preview['token']}))
        result = self.run_api('generate-devices', QS_MODE='apply', QS_ROLES='ipam', POST_DATA_FILE=body)
        self.assertTrue(result['success'], result)
        records = parse_devices.get_all_devices(parse_devices.load_devices_yaml(target))
        self.assertEqual({name: role for _, _, name, role in records},
                         {entry['hostname']: entry['role'] for entry in rows})

    def test_regeneration_preserves_device_access_and_endpoints(self):
        import yaml
        version = "1700000004-ffffffff.json"
        self.seed_version("ipam", version, {"fabric": [
            {"hostname": "leaf-01", "role": "leaf", "mgmt_ip": "192.0.2.1"}]})
        self.set_active("ipam", version)
        target = self.root / "devices.yaml"
        target.write_text("# Site inventory\ndefaults: {username: cumulus}\ndevices:\n"
                          "  192.0.2.1: {hostname: leaf-01, role: leaf, username: fabricops} # leaf owner\n"
                          "endpoint_hosts: [gpu-01, '*-gpu'] # visualization\n")
        preview = self.run_api("generate-devices")
        self.assertTrue(preview["success"], preview)
        self.assertEqual(preview["diff"], {"added": [], "changed": [], "removed": []})
        body = self.root / "confirmation.json"
        body.write_text(json.dumps({"confirm": preview["token"]}))
        applied = self.run_api("generate-devices", QS_MODE="apply", POST_DATA_FILE=body)
        self.assertTrue(applied["success"], applied)
        actual = yaml.safe_load(target.read_text())
        self.assertEqual(actual["devices"]["192.0.2.1"]["username"], "fabricops")
        self.assertEqual(actual["endpoint_hosts"], ["gpu-01", "*-gpu"])
        for comment in ("# Site inventory", "# leaf owner", "# visualization"):
            self.assertIn(comment, target.read_text())

        target.write_text("devices: [")
        invalid = self.run_api("generate-devices")
        self.assertFalse(invalid["success"])
        self.assertIn("invalid YAML in the current devices.yaml at line", invalid["error"])
        self.assertNotIn("token", invalid)
        self.assertEqual(target.read_text(), "devices: [")

    def test_concurrent_edit_between_apply_read_and_write_survives(self):
        version = "1700000004-ffffffff.json"
        self.seed_version("ipam", version, {"fabric": [
            {"hostname": "leaf-01", "role": "leaf", "mgmt_ip": "192.0.2.1"}]})
        self.set_active("ipam", version)
        target = self.root / "devices.yaml"
        original = "devices:\n  192.0.2.1: leaf-01 @leaf\n"
        target.write_text(original)
        preview = self.run_api("generate-devices")
        confirmation = self.root / "confirmation.json"
        confirmation.write_text(json.dumps({"confirm": preview["token"]}))
        # Introduce the competing write immediately before the real save helper
        # takes its locks, after the CGI has already accepted the preview token.
        changed = original + "  192.0.2.2: leaf-02 @leaf\n"
        service = self.root / "bin" / "sudo"
        service.write_text(service.read_text().replace(
            "raise SystemExit(setup_safety._main())",
            "if sys.argv[1] == 'save-devices':\n"
            f"    Path(os.environ['DEVICES_FILE']).write_text({changed!r})\n"
            "raise SystemExit(setup_safety._main())"))
        result = self.run_api("generate-devices", QS_MODE="apply", POST_DATA_FILE=confirmation)
        self.assertFalse(result["success"])
        self.assertIn("changed", result["error"])
        self.assertEqual(target.read_text(), changed)


if __name__ == "__main__":
    unittest.main()
