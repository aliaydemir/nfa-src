#!/usr/bin/env python3
"""``nfa -h`` started a run over all switches, and ``get-conf -h`` a backup, without a word."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class HelpTests(unittest.TestCase):
    def test_help_is_printed_and_nothing_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            # Without its configuration neither gets further than its first question.
            environment = {**os.environ, "HOME": folder, "NFA_CONFIG_HELPER": f"{folder}/none"}
            for tool in ("nfa", "get-conf"):
                for arguments in (["-h"], ["--help"], ["-", "-h"]):
                    with self.subTest(tool=tool, arguments=arguments):
                        result = subprocess.run(["bash", str(ROOT / "bin" / tool), *arguments], capture_output=True, text=True,
                                                timeout=20, env=environment, stdin=subprocess.DEVNULL)
                        self.assertEqual((result.returncode, result.stderr), (0, ""))
                        self.assertTrue(result.stdout.startswith(f"Usage: {tool} [-]"), result.stdout)
                result = subprocess.run(["bash", str(ROOT / "bin" / tool)], capture_output=True, text=True,
                                        timeout=20, env=environment, stdin=subprocess.DEVNULL)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("Usage", result.stdout)

    def test_an_unknown_argument_is_named_and_does_not_stop_the_schedule(self):
        source = (ROOT / "bin/nfa").read_text(encoding="utf-8")
        flags = source[source.index("QUIET=true\n"):source.index("done\n", source.index("QUIET=true\n")) + 5]
        result = subprocess.run(["bash", "-c", flags + 'echo "$QUIET ${MONITOR_FLAGS[*]}"', "nfa", "-", "-s", "--fast"],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual((result.returncode, result.stdout), (0, "false -s\n"))
        self.assertIn("argument ignored: --fast", result.stderr)


if __name__ == "__main__":
    unittest.main()
