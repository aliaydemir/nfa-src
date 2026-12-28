#!/usr/bin/env python3
"""nv-validate must survive malformed-but-parseable YAML per file, not abort the run."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPT = SCRIPT_DIR / "nv-validate.py"

FIXTURES = {
    # Unquoted MAC with all octets <=59 parses as a YAML-1.1 sexagesimal int
    "leaf-mac.yaml": (
        "- set:\n"
        "    mlag:\n"
        "      enable: on\n"
        "      peer-ip: linklocal\n"
        "      mac-address: 44:38:39:00:00:01\n"
    ),
    # dict value at an on/off key -> unhashable set-membership TypeError
    "leaf-onoff.yaml": (
        "- set:\n"
        "    interface:\n"
        "      swp1:\n"
        "        link:\n"
        "          auto-negotiate:\n"
        "            some: nested\n"
    ),
    # null vrf under syslog server -> None.lower() AttributeError
    "leaf-vrf.yaml": (
        "- set:\n"
        "    system:\n"
        "      syslog:\n"
        "        server:\n"
        "          1.2.3.4:\n"
        "            vrf: null\n"
    ),
    "leaf-good.yaml": (
        "- set:\n"
        "    system:\n"
        "      hostname: leaf-good\n"
    ),
    # What `nv config show` of a switch writes itself
    "leaf-nvue.yaml": (
        "- header:\n"
        "    model: vx\n"
        "    nvue-api-version: nvue_v1\n"
        "    rev-id: 1.0\n"
        "- set:\n"
        "    vrf:\n"
        "      default:\n"
        "        router:\n"
        "          static:\n"
        "            192.0.2.0/24:\n"
        "              address-family: ipv4-unicast\n"
        "              via:\n"
        "                blackhole:\n"
        "                  type: blackhole\n"
    ),
}
BAD_FILES = ("leaf-mac.yaml", "leaf-onoff.yaml", "leaf-vrf.yaml")


def load_module():
    spec = importlib.util.spec_from_file_location("nv_validate", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MalformedYamlSurvivalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        for name, content in FIXTURES.items():
            (root / name).write_text(content, encoding="utf-8")
        cls.proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPT),
             "--dir", cls.tmp.name, "--json", "--no-topology"],
            capture_output=True, text=True,
        )
        cls.output = json.loads(cls.proc.stdout)
        cls.by_name = {Path(f["filename"]).name: f for f in cls.output["files"]}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_run_not_aborted_and_exit_code_reflects_errors(self):
        self.assertEqual(self.proc.returncode, 1, self.proc.stderr)
        self.assertNotIn("Traceback", self.proc.stderr)
        self.assertEqual(self.output["summary"]["total_files"], len(FIXTURES))
        self.assertFalse(self.output["valid"])

    def test_bad_files_report_per_file_errors(self):
        for name in BAD_FILES:
            entry = self.by_name[name]
            self.assertFalse(entry["valid"], name)
            self.assertGreater(entry["errors"], 0, name)
            self.assertTrue(
                any(i["severity"] == "ERROR" for i in entry["issues"]), name
            )

    def test_misparsed_mac_reported_as_invalid_mac(self):
        messages = [i["message"] for i in self.by_name["leaf-mac.yaml"]["issues"]]
        self.assertTrue(
            any("Invalid MLAG system MAC" in m for m in messages), messages
        )

    def test_healthy_file_still_validated(self):
        entry = self.by_name["leaf-good.yaml"]
        self.assertTrue(entry["valid"])
        self.assertEqual(entry["errors"], 0)

    def test_what_nvue_writes_itself_has_no_issue(self):
        self.assertEqual(self.by_name["leaf-nvue.yaml"]["issues"], [])

    def test_validator_internal_error_reported_per_file(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "leaf-boom.yaml"
            target.write_text(FIXTURES["leaf-good.yaml"], encoding="utf-8")
            original = module.NVUEValidator.validate

            def boom(self, yaml_content, filename):
                raise RuntimeError("boom")

            module.NVUEValidator.validate = boom
            try:
                result = module.validate_file(target)
            finally:
                module.NVUEValidator.validate = original
        self.assertFalse(result.is_valid)
        self.assertTrue(
            any("validator internal error" in i.message for i in result.issues),
            [str(i) for i in result.issues],
        )


    def test_the_c_parser_reads_and_the_line_of_a_mistake_is_named(self):
        # The Python parser takes ten times as long: for a fabric of some
        # hundred switches longer than the web server waits for the page.
        module = load_module()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "leaf-broken.yaml"
            path.write_text("- set:\n    system:\n      hostname: a\n   bridge: x\n")
            with mock.patch.object(module.yaml, "load", wraps=module.yaml.load) as load:
                result = module.validate_file(path)
        self.assertIs(load.call_args.kwargs["Loader"], getattr(module.yaml, "CSafeLoader", module.yaml.SafeLoader))
        self.assertRegex(result.issues[0].message, r"(?s)YAML parse error: .*leaf-broken\.yaml\", line 4, column 4")

    def test_a_syslog_server_may_have_a_name(self):
        # The NVUE reference: "the hostname or IP address of the syslog server"
        module = load_module()
        for server, errors in (("logs.example.com", 0), ("192.0.2.5", 0), ("2001:db8::5", 0), ("logs example", 1), ("-x", 1),
                               ("10.0.0.300", 1), ("192.168.1", 1)):
            with self.subTest(server=server):
                content = [{"set": {"system": {"hostname": "leaf-01", "syslog": {"server": {server: {"port": 514}}}}}}]
                result = module.NVUEValidator().validate(content, "leaf-01.yaml")
                self.assertEqual(result.error_count, errors, [str(issue) for issue in result.issues])

    def test_an_asn_of_its_own_in_a_vrf_is_no_error(self):
        # A border leaf towards a firewall, as the documentation of Cumulus shows it
        bgp = "        router:\n          bgp:\n            enable: on\n            router-id: 192.0.2.1\n            autonomous-system: %d\n"
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "border-01.yaml").write_text(
                "- set:\n    vrf:\n      default:\n" + bgp % 65001 + "      RED:\n" + bgp % 65532, encoding="utf-8")
            result = subprocess.run([sys.executable, str(SCRIPT), "--dir", folder, "--json"],
                                    capture_output=True, text=True, timeout=60)
        report = json.loads(result.stdout)
        self.assertEqual((report["summary"]["total_errors"], report["summary"]["topology_errors"]), (0, 0), result.stdout)
        issue, = report["topology"]["issues"]
        self.assertEqual((issue["severity"], issue["devices"]), ("WARNING", ["border-01"]))
        self.assertIn("default=65001, RED=65532", issue["message"])


if __name__ == "__main__":
    unittest.main()
