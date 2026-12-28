#!/usr/bin/env python3
"""A page that cannot reach a switch says why, not what the switch greets with.

ssh writes the login banner of a switch (its legal notice) to the same place as
its errors, and before them. The pages show the first 200 characters of it. The
same goes for the 17 lines about a changed host key, which every switch has
after its system was installed again.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


HTML = Path(__file__).resolve().parents[1] / "html"
FABRIC = (HTML / "fabric-api.sh").read_text(encoding="utf-8")
SSH = """#!/bin/bash
[[ " $* " == *" LogLevel=ERROR "* ]] || printf '%s\\n' \
    '####################################################################################' \
    '#  NOTICE: private system, for authorized use only. Confirm your identity. All use  #' \
    '#  may be monitored and recorded. Unauthorized use may result in prosecution.       #' \
    '####################################################################################' >&2
[[ " $* " == *" UserKnownHostsFile=/dev/null "* ]] || printf '%s\\n' \
    '@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@' \
    '@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @' \
    '@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@' \
    'IT IS POSSIBLE THAT SOMEONE IS DOING SOMETHING NASTY!' >&2
echo 'cumulus@192.0.2.10: Permission denied (publickey).' >&2
exit 255
"""
SUDO = '#!/bin/bash\n[ "$1" = -u ] && shift 2\nexec "$@"\n'


class LoginBannerTest(unittest.TestCase):
    def ask(self, name, body=None, query=""):
        opener = f"python3 << '{name}'\n"
        start = FABRIC.index(opener) + len(opener)
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            for tool, text in (("ssh", SSH), ("sudo", SUDO)):
                (home / tool).write_text(text, encoding="utf-8")
                (home / tool).chmod(0o755)
            (home / "fabric_inventory.py").write_text(
                "def command_target(conf, ansible_dir, device):\n    return '192.0.2.10', 'cumulus'\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-c", FABRIC[start:FABRIC.index(f"\n{name}\n", start)]],
                capture_output=True, text=True, timeout=30,
                env={**os.environ, "PATH": f"{home}:{os.environ['PATH']}", "HOME": folder, "NFA_DIR": folder,
                     "WEB_ROOT": folder, "TMPDIR": folder, "QUERY_STRING": query,
                     "POST_DATA": json.dumps({"device": "leaf-01", **(body or {})})})
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_the_reason_is_shown(self):
        for name, body, query in (
                ("PYTHON_LIVE", {"interface": "swp1", "duration": 10, "count": 10}, ""),
                ("PYTHON_PCAP", {"interface": "swp1", "duration": 10}, ""),
                ("PYTHON_TAIL", {"duration": 10}, ""),
                ("PYTHON_CLSUPPORT", {}, ""),
                ("PYDOWNLOAD", {}, "device=leaf-01&file=/var/support/cl_support_leaf-01.txz")):
            with self.subTest(name):
                answer = self.ask(name, body, query)
                self.assertFalse(answer["success"])
                self.assertIn("Permission denied (publickey)", answer["error"])
                self.assertNotIn("NOTICE", answer["error"])
                self.assertNotIn("IDENTIFICATION", answer["error"])

    def test_every_call_leaves_banner_and_host_key_out(self):
        for page in ("fabric-api.sh", "provision-api.sh"):
            source = (HTML / page).read_text(encoding="utf-8")
            calls = re.findall(r"""(?:'(?:ssh|scp)',|ssh_opts = \[)[^\]]*?(?:@|\])""", source)
            self.assertGreater(len(calls), 5)
            for call in calls:
                if "'-o'" in call or "ssh_opts" in call:
                    self.assertTrue("LogLevel=ERROR" in call, f"{page}: {call}")
                    self.assertTrue("UserKnownHostsFile=/dev/null" in call, f"{page}: {call}")


if __name__ == "__main__":
    unittest.main()
