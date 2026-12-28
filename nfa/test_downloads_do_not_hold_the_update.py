#!/usr/bin/env python3
"""What the installer downloads for the Fabric Editor cannot hold an update.

The web pages are down at that point. Behind a firewall that drops the
connection curl waited more than two minutes for each of the two files, in
every update, because they were still missing; an offline update tried it, too.

A download that failed at once was not tried again: two of ninety installations
with a good connection were left without one of the files.
"""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


INSTALL = (Path(__file__).resolve().parents[1] / "install.sh").read_text(encoding="utf-8")
BLOCK = INSTALL[INSTALL.index("# Ensure Monaco Editor exists"):INSTALL.index('echo "  - Copying VERSION to $WEB_ROOT/"')]


class DownloadsTests(unittest.TestCase):
    def run_block(self, offline, answer="return 28"):
        with tempfile.TemporaryDirectory() as folder:
            script = f"""
                sudo() {{ "$@"; }}
                curl() {{ echo "curl $*" >> {folder}/asked; {answer}; }}
                WEB_ROOT={folder}/web; mkdir -p $WEB_ROOT/css
                {BLOCK}"""
            result = subprocess.run(["bash", "-ec", script], capture_output=True, text=True, timeout=60,
                                    env={**os.environ, "TMPDIR": folder, "NFA_OFFLINE_UPDATE": offline})
            self.assertEqual(result.returncode, 0, result.stderr)
            asked = Path(folder, "asked")
            self.installed = sorted(path.name for path in Path(folder, "web").rglob("*.js"))
            return result.stdout, asked.read_text().splitlines() if asked.exists() else []

    def test_a_connection_is_not_waited_for(self):
        said, asked = self.run_block("0")
        self.assertEqual(len(asked), 2)
        for line in asked:
            self.assertIn(" --connect-timeout 10 ", line)
            self.assertIn(" --retry-max-time 10 ", line)
        self.assertIn("the Fabric Editor page needs it", said)

    def test_a_download_that_fails_at_once_is_tried_again(self):
        package = io.BytesIO()
        with tarfile.open(fileobj=package, mode="w:gz") as archive:
            archive.addfile(tarfile.TarInfo("package/min/vs/loader.js"))
        seen = []

        class Registry(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                body = package.getvalue() if self.path.endswith(".tgz") else b"yaml"
                self.send_response(200 if seen.count(self.path) > 1 else 503)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Registry) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            site = f"http://127.0.0.1:{server.server_port}/"
            said, asked = self.run_block("0", f'command curl --noproxy "*" "${{@/https:*\\//{site}}}"')
            server.shutdown()
        self.assertEqual(len(asked), 2)
        self.assertEqual(self.installed, ["js-yaml.min.js", "loader.js"], said)

    def test_an_offline_update_asks_nobody(self):
        self.assertEqual(self.run_block("1")[1], [])


if __name__ == "__main__":
    unittest.main()
