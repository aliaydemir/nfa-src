#!/usr/bin/env python3
"""The exports, the LLDP results and the topology files can be closed.

They answer without a session, for programs. Whoever did not want that had to take
lines out of the nginx site file, and every update put them back. PUBLIC_EXPORTS in
/etc/nfa.conf, a box in Setup, asks for the session of an account instead. What must
hold: open as before while nothing is set; closed without a gap when it is off; the
three trees behind the session gate never open with it; what a switch fetches for ZTP
never closes; Cable Check goes on with the files of its views.
"""

import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from test_auth_hardening_nginx import GATE_URI, GATED_PREFIXES, SiteFile, directive
from test_cable_check import CABLE_FILES, StateDirectory

ROOT = Path(__file__).resolve().parents[1]
EXPORT_GATE = "/nfa-export-gate"
README = ROOT / "README.md"
SECTION = README.read_text(encoding="utf-8").split("## [02j]", 1)[1].split("\n## [", 1)[0]

DATA_FILES = ("/lldp_results.ini", "/problems-lldp_results.ini", "/topology.dot",
              "/topology_config.yaml", "/display-aliases.json", "/topology/topology.js")
EXPORTS = tuple(sorted(set(re.findall(r"`(/(?:[a-z_-]+/)?export_(?:json|csv))(?:\\?[^`]*)?`", SECTION))))
# The files that the five views of Cable Check read, of those that can be closed.
CABLE_READS = ("/lldp_results.ini", "/problems-lldp_results.ini", "/display-aliases.json",
               "/topology/topology.js", "/ber/export_json", "/flap/export_json")
# A switch that is not set up yet fetches these.
FOR_ZTP = ("/cumulus-ztp.sh", "/serial-mapping.txt", "/generated_config_folder/leaf-01.yaml",
           "/provision-uploads/cumulus-linux-5.16.0-mlx-amd64.bin", "/onie-installer",
           "/onie-installer-x86_64-mlnx")


class SiteFileTests(SiteFile):
    def test_everything_that_can_be_closed_has_the_gate_and_answers_programs(self):
        self.assertGreaterEqual(len(EXPORTS), 28)
        for uri in EXPORTS + DATA_FILES:
            with self.subTest(uri=uri):
                chain = self.chain(uri)
                self.assertEqual(directive(chain, "auth_request"), EXPORT_GATE)
                self.assertEqual(directive(chain, "error_page"), "401 = @nfa_exports_closed")
        closed = [block for block in self.server.blocks if block.header == "location @nfa_exports_closed"]
        self.assertEqual(len(closed), 1)
        answer = directive(closed, "return")
        self.assertTrue(answer.startswith("401 "), answer)
        self.assertIs(json.loads(answer[4:].strip("'"))["success"], False)
        self.assertEqual(directive(closed, "default_type"), "application/json")

    def test_no_other_location_serves_an_export_without_it(self):
        for block in self.server.blocks:
            if "export" in block.header and block.header.startswith("location"):
                with self.subTest(location=block.header):
                    if block.header not in (f"location = {EXPORT_GATE}", "location @nfa_exports_closed"):
                        self.assertIn(f"auth_request {EXPORT_GATE}", block.statements)

    def test_what_a_new_switch_fetches_never_asks_for_a_session(self):
        for uri in FOR_ZTP:
            with self.subTest(uri=uri):
                self.assertIsNone(directive(self.chain(uri), "auth_request"))

    def test_only_the_gate_of_the_exports_may_let_everybody_in(self):
        self.assertEqual(self.text.count("NFA_GATE_PUBLIC"), 1)
        gate = self.chain(EXPORT_GATE)[0]
        self.assertEqual(gate.header, f"location = {EXPORT_GATE}")
        for statement in ("internal", "fastcgi_param NFA_GATE_PUBLIC 1", "fastcgi_param HTTP_COOKIE $http_cookie",
                          "fastcgi_param SCRIPT_FILENAME /var/www/html/auth-guard.sh",
                          "fastcgi_param NFA_GATE_URI $request_uri"):
            self.assertIn(statement, gate.statements)
        for prefix in GATED_PREFIXES:
            self.assertEqual(directive(self.chain(prefix + "x"), "auth_request"), GATE_URI)

    def test_the_files_are_sent_as_they_were(self):
        for uri in ("/topology.dot", "/topology_config.yaml", "/display-aliases.json", "/lldp_results.ini"):
            self.assertIn("Expires", directive(self.chain(uri), "add_header") + "Expires")
            self.assertTrue(any("no-store" in statement for statement in self.chain(uri)[-1].statements), uri)
        chain = self.chain("/topology/topology.js")
        self.assertEqual(directive(chain, "etag"), "on")
        self.assertIn("no-cache", directive(chain, "add_header"))


class GateTests(StateDirectory):
    OFF = ("PUBLIC_EXPORTS=false\n", 'PUBLIC_EXPORTS="false"\n', "PUBLIC_EXPORTS=OFF\n", "PUBLIC_EXPORTS=0\n",
           "PUBLIC_EXPORTS=true\nPUBLIC_EXPORTS=no\n", "PUBLIC_EXPORTS = false\n",
           # They stood open for everybody, and nothing said so: a comment behind the value, a typing error, a line for a shell
           "PUBLIC_EXPORTS=false # ticket 4711\n", 'PUBLIC_EXPORTS="false"\t# ticket 4711\n', "PUBLIC_EXPORTS=false;\n", "PUBLIC_EXPORTS=disabled\n", "export PUBLIC_EXPORTS=false\n")
    ON = ("", "PUBLIC_EXPORTS=true\n", "PUBLIC_EXPORTS=\n", "#PUBLIC_EXPORTS=false\n", "CABLE_CHECK=false\n", "PUBLIC_EXPORTS=true # was false until March\n", "PUBLIC_EXPORTS= # as shipped\n")

    def gate(self, uri, cookie=None, public=True):
        environment = {"NFA_GATE_PUBLIC": "1"} if public else {}
        return self.run_script(self.guard, cookie, NFA_GATE_URI=uri, **environment).splitlines()[0]

    def test_open_until_a_line_closes_them(self):
        for content in self.ON:
            self.configure(content)
            for uri in ("/export_json", "/lldp_results.ini", "/topology/topology.js"):
                with self.subTest(content=content, uri=uri):
                    self.assertEqual(self.gate(uri), "Status: 204 No Content")
        self.conf.unlink()
        self.assertEqual(self.gate("/export_json"), "Status: 204 No Content")

    def test_closed_they_need_the_session_of_an_account(self):
        for content in self.OFF:
            self.configure(content)
            for uri in EXPORTS[:3] + DATA_FILES:
                with self.subTest(content=content, uri=uri):
                    self.assertEqual(self.gate(uri), "Status: 401")
                    self.assertEqual(self.gate(uri, cookie="nfa_session=" + "cd" * 32), "Status: 401")
        for role in ("operator", "admin"):
            self.session(role)
            for uri in EXPORTS + DATA_FILES:
                self.assertEqual(self.gate(uri, cookie="nfa_session=" + "ab" * 32), "Status: 204 No Content", uri)
        self.session("operator", expires_in=-5)
        self.assertEqual(self.gate("/export_json", cookie="nfa_session=" + "ab" * 32), "Status: 401")

    @unittest.skipIf(os.geteuid() == 0, "root reads a file of mode 000")
    def test_a_configuration_that_cannot_be_read_closes_them(self):
        self.conf.chmod(0)
        self.addCleanup(self.conf.chmod, 0o600)
        self.assertEqual(self.gate("/export_json"), "Status: 401")

    def test_the_trees_behind_the_session_gate_do_not_open_with_them(self):
        for content in self.ON + self.OFF:
            self.configure(content)
            for uri in ("/configs/leaf-01.txt", "/monitor-results/export/bgp.json", "/export_json"):
                with self.subTest(content=content, uri=uri):
                    self.assertEqual(self.gate(uri, public=False), "Status: 401")

    def test_a_cable_session_keeps_the_files_of_its_views_and_gets_no_other(self):
        self.session()
        cookie = "nfa_session=" + "ab" * 32
        self.configure("PUBLIC_EXPORTS=false\n")
        for uri in EXPORTS + DATA_FILES:
            with self.subTest(uri=uri):
                self.assertEqual(self.gate(uri, cookie=cookie),
                                 "Status: 204 No Content" if uri in CABLE_READS else "Status: 403")
        self.assertEqual(self.gate("/lldp_results.ini?_=17", cookie=cookie), "Status: 204 No Content")
        self.assertEqual(self.gate("/topology/../topology.dot", cookie=cookie), "Status: 403")
        # With its own switch off it is no session, here as elsewhere.
        self.configure("PUBLIC_EXPORTS=false\nCABLE_CHECK=false\n")
        self.assertEqual(self.gate("/lldp_results.ini", cookie=cookie), "Status: 401")

    def test_the_views_read_no_file_that_this_list_forgets(self):
        # What the pages of Cable Check fetch from the web root, outside the session gate.
        fetched = set()
        for name in ("cable.html", "lldp.html", "lldp-problem.html", "matrix.html", "cabling-matrix.js",
                     "cabling-quality.js", "wiring-report.js", "p2p-alias.js", "css/bmc-results.js", "css/analysis-scope.js"):
            text = (ROOT / "html" / name).read_text(encoding="utf-8")
            fetched |= {"/" + path.lstrip("/") for path in re.findall(
                r"""['"`](/?(?:topology/)?[a-z_-]+\.(?:ini|dot|yaml|json|js))(?:\?[^'"`]*)?['"`]""", text)}
        fetched &= set(DATA_FILES)
        self.assertEqual(fetched, set(CABLE_READS) - {"/ber/export_json", "/flap/export_json"})
        quality = (ROOT / "html" / "cabling-quality.js").read_text(encoding="utf-8")
        self.assertIn("get('/' + domain + '/export_json')", quality)
        self.assertEqual(set(re.findall(r"report\('([a-z-]+)'\)", quality)), {"ber", "flap"})
        self.assertFalse(set(CABLE_READS) & set(CABLE_FILES))


class SwitchSettingTests(unittest.TestCase):
    def request(self, conf, action, written=True, **fields):
        source = (ROOT / "html" / "setup-api.sh").read_text(encoding="utf-8")
        start = source.index("CABLE_CHECK_OFF_VALUES =")
        code = source[start:source.index("# The cards of the Run step send only", start)]
        output = io.StringIO()

        def write_conf(pairs):
            if written:
                conf.update(pairs)
            return written

        with redirect_stdout(output), self.assertRaises(SystemExit):
            exec(compile(code, "setup-api.sh", "exec"), {
                "action": action, "post_data": fields, "read_conf": conf.copy, "write_conf": write_conf,
                "sys": sys, "json": json, "re": re, "WRITE_CONF_DIVERGED_ERROR": "diverged"})
        return json.loads(output.getvalue())

    def test_setup_reads_and_writes_each_switch_for_itself(self):
        conf = {}
        self.assertEqual(self.request(conf, "get-public-exports"), {"success": True, "enabled": True})
        self.assertEqual(self.request(conf, "set-public-exports", enabled=False), {"success": True, "enabled": False, "cable_check": True})
        self.assertEqual(conf, {"PUBLIC_EXPORTS": "false"})
        self.assertIs(self.request(conf, "get-public-exports")["enabled"], False)
        self.assertIs(self.request(conf, "get-cable-check")["enabled"], True)
        self.request(conf, "set-cable-check", enabled=False)
        # What Cable Check opens is said by what is stored: its box on the page may wait for its own Save
        self.assertIs(self.request(conf, "set-public-exports", enabled=False)["cable_check"], False)
        self.assertIn("(d.cable_check ? ' Cable Check is on: without a password it still opens", (ROOT / "html/setup.html").read_text(encoding="utf-8"))
        self.request(conf, "set-public-exports", enabled=True)
        self.assertEqual(conf, {"PUBLIC_EXPORTS": "true", "CABLE_CHECK": "false"})
        for value in ("false", 0, None):
            self.assertIs(self.request({}, "set-public-exports", enabled=value)["success"], False)
        self.assertEqual(self.request({}, "set-public-exports", written=False, enabled=True)["error"],
                         "Failed to write config")

    def test_an_update_keeps_the_switch(self):
        source = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("            PUBLIC_EXPORTS|\\\n", source)
        self.assertIn('_SAVE_PUBLIC_EXPORTS="${PUBLIC_EXPORTS:-}"', source)
        start = source.index('    case "${_SAVE_PUBLIC_EXPORTS,,}" in')
        block = source[start:source.index("    esac\n", start) + len("    esac\n")]
        self.assertLess(source.index("# Preserve telemetry settings (update mode)"), start)
        for saved, written in (("false", "PUBLIC_EXPORTS=false\n"), ("Off", "PUBLIC_EXPORTS=false\n"),
                               ("true", "PUBLIC_EXPORTS=true\n"), ("", ""), ("$(id)", "")):
            with self.subTest(saved=saved), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "nfa.conf"
                target.write_text("", encoding="utf-8")
                subprocess.run(["bash", "-c", block], check=True, capture_output=True, timeout=15,
                               env={"PATH": os.environ["PATH"], "_SAVE_PUBLIC_EXPORTS": saved, "_nfa_conf_render": str(target)})
                self.assertEqual(target.read_text(encoding="utf-8"), written)

    def test_the_configuration_helpers_and_a_backup_carry_it(self):
        self.assertIn('"PUBLIC_EXPORTS",', (ROOT / "bin" / "nfa-config").read_text(encoding="utf-8"))
        api = (ROOT / "html" / "setup-api.sh").read_text(encoding="utf-8")
        self.assertIn("'PUBLIC_EXPORTS'", api.split("NFA_PREF_KEYS = (", 1)[1].split(")", 1)[0])
        self.assertIn("'PUBLIC_EXPORTS': 'true'", api.split("NFA_PREF_DEFAULTS = {", 1)[1].split("\n}", 1)[0])
        spec = importlib.util.spec_from_file_location("backup_import_for_exports", ROOT / "nfa" / "backup_import.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for value, expected in (("false", "false"), ("off", "false"), ("ON", "true")):
            self.assertEqual(module._validate_portable_preference("PUBLIC_EXPORTS", value, None), expected)
        with self.assertRaises(module.BackupImportError):
            module._validate_portable_preference("PUBLIC_EXPORTS", "maybe", None)


class GuideTests(unittest.TestCase):
    def test_the_guide_names_what_closes_what_stays_and_who_reads_it(self):
        part = SECTION.split("### Close the exports", 1)[1].split("\n### ", 1)[0]
        for text in ("**Offer the exports without a sign-in**", "`PUBLIC_EXPORTS=false`", "HTTP 401", "NetAgent",
                     "ONIE and ZTP", "kept by an update", "travels in a backup"):
            self.assertIn(text, part)
        self.assertEqual(set(re.findall(r"`(/[^`]+)`", part)) - {"/etc/nfa.conf"}, set(CABLE_READS))
        before = SECTION.split("### Close the exports", 1)[0]
        for uri in DATA_FILES:
            self.assertIn(f"`{uri}`", before)


if __name__ == "__main__":
    unittest.main()
