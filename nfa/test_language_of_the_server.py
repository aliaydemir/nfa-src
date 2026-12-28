#!/usr/bin/env python3
"""The shell programs do not depend on the language of the server.

In a Turkish locale [a-z] has no "i" and [A-Z] no "I", for the =~ of bash as
well as for grep and sed. A server installed in Turkish refused an account
named "admin" for NFA and a user "ali" on the Setup page, and collected no
configuration at all when one switch had a name like spine-01. Tools such as
git and sudo answer in the language of the server, too, and go by LANGUAGE
even when LC_ALL says C.UTF-8.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTING = "export LC_ALL=C.UTF-8 LANGUAGE=  #"
# Run on the switches, and one that is only read by the others.
ELSEWHERE = {"html/cumulus-ztp.sh", "nfa/load_devices.sh"}


def programs():
    for folder in ("bin", "html", "nfa", "telemetry", "."):
        for path in sorted((ROOT / folder).iterdir()):
            name = path.relative_to(ROOT).as_posix()
            if path.is_file() and name not in ELSEWHERE and not path.name.startswith("test_"):
                with path.open("rb") as handle:
                    if re.match(rb"#!.*\b(?:ba)?sh\b", handle.readline()):
                        yield name, path.read_text(encoding="utf-8")


class LanguageOfTheServerTests(unittest.TestCase):
    def test_every_program_sets_its_language_before_it_does_anything(self):
        found = dict(programs())
        self.assertGreater(len(found), 40)
        for name in ("install.sh", "uninstall.sh", "bin/nfa", "html/auth-guard.sh", "nfa/get-configs.sh"):
            self.assertIn(name, found)
        for name, text in found.items():
            with self.subTest(program=name):
                first = next(line for line in text.splitlines() if line.strip() and not line.startswith("#"))
                self.assertTrue(first.startswith(SETTING), first)


if __name__ == "__main__":
    unittest.main()
