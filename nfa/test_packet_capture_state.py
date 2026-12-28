#!/usr/bin/env python3
"""pcap-status in fabric-api.sh notices that a capture has ended.

The page asks every two seconds whether tcpdump still runs. The question goes to
the switch as one line, which its shell carries as its own arguments: `pgrep -f`
found the capture's path in that shell, so every capture "ran" until the page
gave up 30 seconds after its time, and a wrong filter was never explained.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


SOURCE = (Path(__file__).resolve().parents[1] / "html" / "fabric-api.sh").read_text(encoding="utf-8")
OPENER = "python3 << 'PYTHON_PCAP_STATUS'\n"
QUESTION = SOURCE[SOURCE.index(OPENER) + len(OPENER):SOURCE.index("\nPYTHON_PCAP_STATUS\n")]
# ssh gives the last argument to the login shell of the switch, as this does.
SSH = '#!/bin/bash\nexec bash -c "${!#}"\n'
SUDO = '#!/bin/bash\n[ "$1" = -u ] && shift 2\nexec "$@"\n'


@unittest.skipUnless(shutil.which("pgrep") and shutil.which("base64"), "needs pgrep and base64")
class PacketCaptureStateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        for name, text in (("ssh", SSH), ("sudo", SUDO)):
            (self.home / name).write_text(text, encoding="utf-8")
            (self.home / name).chmod(0o755)
        (self.home / "fabric_inventory.py").write_text(
            "def command_target(conf, ansible_dir, device):\n    return '192.0.2.10', 'cumulus'\n", encoding="utf-8")
        self.capture = Path(f"/tmp/capture_nfa-test_{secrets.token_hex(6)}.pcap")
        self.errors = Path(f"{self.capture}.err")
        self.addCleanup(self.errors.unlink, missing_ok=True)
        self.addCleanup(self.capture.unlink, missing_ok=True)

    def ask(self):
        result = subprocess.run(
            [sys.executable, "-c", QUESTION], capture_output=True, text=True, timeout=30,
            env={**os.environ, "PATH": f"{self.home}:{os.environ['PATH']}", "HOME": str(self.home),
                 "NFA_DIR": str(self.home),
                 "POST_DATA": json.dumps({"device": "leaf-01", "pcap_file": str(self.capture)})})
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_a_capture_that_runs_and_ends(self):
        self.capture.write_bytes(b"x" * 24)
        # The worker on the switch carries the path of its file, too.
        worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(self.capture)])
        try:
            time.sleep(0.2)
            answer = self.ask()
            self.assertEqual((answer["running"], answer["finished"], answer["size"]), (True, False, 24))
        finally:
            worker.kill()
            worker.wait()
        answer = self.ask()
        self.assertEqual((answer["running"], answer["finished"], answer["size"]), (False, True, 24))

    def test_a_capture_that_could_not_start_says_why(self):
        self.errors.write_text("tcpdump: can't parse filter expression: syntax error\n", encoding="utf-8")
        answer = self.ask()
        self.assertEqual((answer["finished"], answer["size"]), (True, 0))
        self.assertEqual(answer["error_output"], "tcpdump: can't parse filter expression: syntax error")


if __name__ == "__main__":
    unittest.main()
