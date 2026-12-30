#!/usr/bin/env python3
"""What the security scan of a company lists first: headers, the version, an old library.

No page of another site can show NFA in a frame, no answer is taken for another type than
its own, and the version of nginx is in no answer. nginx passes the headers of a server on
to a location only while that has none of its own, so every location that sets one repeats
them: this is the test that the next one does, too.

js-yaml was downloaded at installation and stayed as it was from then on. It is part of
the release now, which an update replaces: also offline and inside a container.
"""

import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from test_auth_hardening_nginx import SiteFile, directive

ROOT = Path(__file__).resolve().parents[1]
HEADERS = ["add_header X-Frame-Options SAMEORIGIN always", "add_header X-Content-Type-Options nosniff always"]


class HeaderTests(SiteFile):
    def test_every_block_that_sets_a_header_sets_these_two(self):
        blocks = [block for block in self.server.walk()
                  if any(statement.startswith("add_header ") for statement in block.statements)]
        self.assertGreater(len(blocks), 15)
        for block in blocks:
            with self.subTest(block=block.header):
                self.assertEqual([statement for statement in block.statements if statement in HEADERS], HEADERS)

    def test_the_server_sets_them_for_all_others_and_names_no_version(self):
        self.assertIn("server_tokens off", self.server.statements)
        self.assertEqual([statement for statement in self.server.statements if statement in HEADERS], HEADERS)
        self.assertEqual(self.text.count("server_tokens"), 1)
        # What a CGI says itself would stand there twice. A location with a
        # fastcgi_hide_header of its own would not inherit this one.
        self.assertIn("fastcgi_hide_header X-Content-Type-Options", self.server.statements)
        self.assertEqual(self.text.count("fastcgi_hide_header"), 1)
        for uri in ("/setup-api.sh", "/auth-api", "/setup.html", "/nothing-here"):
            self.assertIsNone(directive(self.chain(uri), "fastcgi_hide_header"))

    def test_nfa_shows_only_its_own_pages_in_a_frame(self):
        for path in sorted((ROOT / "html").rglob("*.html")):
            for source in re.findall(r"<iframe[^>]*\bsrc=[\"']([^\"']+)", path.read_text(encoding="utf-8")):
                with self.subTest(page=path.name, source=source):
                    self.assertNotRegex(source, r"^(?:https?:)?//")


class YamlCheckTests(unittest.TestCase):
    FILE = ROOT / "html" / "css" / "js-yaml.min.js"

    def test_the_release_holds_the_file_and_nobody_downloads_it(self):
        head = self.FILE.read_text(encoding="utf-8").splitlines()[0]
        version = tuple(int(part) for part in re.match(r"/\*! js-yaml (\d+)\.(\d+)\.(\d+) \| \(c\) .* \| MIT License \| ", head).groups())
        # CVE-2025-64718 is closed in 4.1.1, CVE-2026-53550 in 4.2.0.
        self.assertGreaterEqual(version, (4, 3, 3))
        for name in ("install.sh", "docker/Dockerfile", "docker/app-layout.sh", "README.md"):
            self.assertNotIn("js-yaml", (ROOT / name).read_text(encoding="utf-8"), name)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_it_judges_the_files_of_a_project(self):
        page = (ROOT / "html" / "fabric-editor.html").read_text(encoding="utf-8")
        start = page.index("        function validateYaml(content) {")
        check = page[start:page.index("\n        }\n", start) + 11]
        ports = "".join(f"  swp{n}:\n    <<: *port\n    description: x\n" for n in range(1, 1025))
        shared = "base: &port\n" + "".join(f"  key{n}: {n}\n" for n in range(20)) + "interfaces:\n" + ports
        cases = {"a: 1\n": True, 'x: "{{ y }}"\n': True, shared: True, "a: 1\na: 2\n": False, "a: [1, 2\n": False,
                 "a:\n\tb: 1\n": False, "a: b: c\n": False}
        script = ("const vm = require('vm'), fs = require('fs'); const page = vm.createContext({});"
                  f"vm.runInContext(fs.readFileSync({json.dumps(str(self.FILE))}, 'utf8'), page);"
                  f"vm.runInContext('const hasJsYaml = typeof jsyaml !== \"undefined\";' + {json.dumps(check)}, page);"
                  f"console.log(JSON.stringify({json.dumps(list(cases))}.map(text => {{ page.text = text; return vm.runInContext('validateYaml(text)', page); }})));")
        run = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60, env=dict(os.environ))
        self.assertEqual(run.returncode, 0, run.stderr[-600:])
        answers = json.loads(run.stdout)
        self.assertEqual([answer["valid"] for answer in answers], list(cases.values()), answers)
        self.assertEqual(answers[3]["line"], 2)


if __name__ == "__main__":
    unittest.main()
