#!/usr/bin/env python3
"""The collection script of monitor.sh stays below what one argument may hold.

monitor.sh hands the script it runs on a switch to ssh as one single-quoted
argument. Linux allows 128 KiB for a single argument (MAX_ARG_STRLEN): one
byte more and ssh is not started at all ("Argument list too long"), for
every device, which reads like a fabric that stopped answering. Each
collector that is added grows the script, so the room that is left is
checked here.
"""

import unittest
from pathlib import Path

MONITOR = (Path(__file__).resolve().parent / "monitor.sh").read_text(encoding="utf-8")
MAX_ARG_STRLEN = 131072
# Values spliced into the script when it is sent (flags, limits, a scope name)
SPLICED_ROOM = 8 * 1024


class RemoteScriptSizeTest(unittest.TestCase):
    def test_remote_script_fits_into_one_argument(self):
        opener = '$SSH_OPTS "$user@$device" \'\n'
        self.assertEqual(MONITOR.count(opener), 1)
        start = MONITOR.index(opener) + len(opener)
        end = MONITOR.index("\n    ' > \"$raw_file\"", start)
        size = len(MONITOR[start:end].encode("utf-8"))
        self.assertGreater(size, 50000)  # the whole script was measured
        self.assertLess(size + SPLICED_ROOM, MAX_ARG_STRLEN,
                        f"the remote script is {size} bytes: move collectors out of it before adding more")


if __name__ == "__main__":
    unittest.main()
