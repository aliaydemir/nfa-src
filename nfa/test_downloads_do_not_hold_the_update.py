#!/usr/bin/env python3
"""What the installer downloads for the Fabric Editor cannot hold an update.

The web pages are down at that point. Behind a firewall that drops the
connection curl waited more than two minutes for each of the two files, in
every update, because they were still missing; an offline update tried it, too.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


INSTALL = (Path(__file__).resolve().parents[1] / "install.sh").read_text(encoding="utf-8")
BLOCK = INSTALL[INSTALL.index("# Ensure Monaco Editor exists"):INSTALL.index('echo "  - Copying VERSION to $WEB_ROOT/"')]


class DownloadsTests(unittest.TestCase):
    def run_block(self, offline):
        with tempfile.TemporaryDirectory() as folder:
            script = f"""
                sudo() {{ "$@"; }}
                curl() {{ echo "curl $*" >> {folder}/asked; return 28; }}
                WEB_ROOT={folder}/web; mkdir -p $WEB_ROOT/css
                {BLOCK}"""
            result = subprocess.run(["bash", "-ec", script], capture_output=True, text=True, timeout=20,
                                    env={**os.environ, "TMPDIR": folder, "NFA_OFFLINE_UPDATE": offline})
            self.assertEqual(result.returncode, 0, result.stderr)
            asked = Path(folder, "asked")
            return result.stdout, asked.read_text().splitlines() if asked.exists() else []

    def test_a_connection_is_not_waited_for(self):
        said, asked = self.run_block("0")
        self.assertEqual(len(asked), 2)
        for line in asked:
            self.assertIn(" --connect-timeout 10 ", line)
        self.assertIn("the Fabric Editor page needs it", said)

    def test_an_offline_update_asks_nobody(self):
        self.assertEqual(self.run_block("1")[1], [])


if __name__ == "__main__":
    unittest.main()
