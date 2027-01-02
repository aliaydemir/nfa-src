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
import re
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


class ClearedFilesTest(unittest.TestCase):
    """The start of a live view, a log tail or a capture clears what closed pages have left on the switch.

    As root it took every capture_*.pcap in /tmp, also the one that somebody made before a change.
    """

    def test_only_files_with_a_name_that_nfa_gives(self):
        commands = [re.sub(r"^sudo -n ", "", eval(block)) for block in re.findall(r"^sweep_cmd = (\(.*?^\))", SOURCE, re.M | re.S)]
        self.assertEqual(len(commands), 3)
        names = [eval(f"f{line!r}", {"safe_device": "leaf-01.dc1", "capture_device": "leaf-01", "timestamp": "20270101-101010", "secrets": secrets})
                 for line in re.findall(r"^(?:output|pcap)_file = f'/tmp/(.*)'$", SOURCE, re.M)]
        self.assertEqual(sorted(name.partition("_")[0] for name in names), ["capture", "live", "tail"])
        names += [name + ".err" for name in names if name.endswith(".pcap")]
        others = ["capture_before_change.pcap", "capture_swp1_case4711.pcap", "live_bgp_before.txt", "tail_syslog_case4711.txt", "mytrace.pcap",
                  "capture_leaf-01_20270101-101010.pcap"]
        with tempfile.TemporaryDirectory() as folder:
            for command in commands:
                for name in names + others + ["capture_leaf-01_20270101-111111_0123456789ab.pcap"]:
                    path = Path(folder) / name
                    path.touch()
                    if "111111" not in name:
                        os.utime(path, (time.time() - 7200,) * 2)
                subprocess.run(["bash", "-c", command.replace("/tmp", folder)], check=True, timeout=20)
                # One that is an hour old at most can be in use
                self.assertEqual(sorted(os.listdir(folder)), sorted([*others, "capture_leaf-01_20270101-111111_0123456789ab.pcap"]))


if __name__ == "__main__":
    unittest.main()
