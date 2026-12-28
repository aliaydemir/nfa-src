#!/usr/bin/env python3
"""NFA's commands in a shell that has another Python in front of the system's.

An active virtual environment (Ansible is often installed in one), conda or
pyenv has no PyYAML, requests or ruamel.yaml: "nfa" said only "Asset discovery
failed", pping, send-cmd and zzh ended with a traceback.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SYSTEM = "/usr/bin/python3"


@unittest.skipUnless(os.access(SYSTEM, os.X_OK), "needs the Python of the system")
class PythonOfTheShellTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def python(self, name, has_packages):
        folder = self.root / name
        folder.mkdir()
        (folder / "python3").write_text("#!/bin/sh\nexit %d\n" % (0 if has_packages else 1))
        (folder / "python3").chmod(0o755)
        return str(folder)

    def after(self, *path):
        script = 'source "$1/nfa/load_devices.sh"; type -P python3; echo "$PATH"'
        done = subprocess.run(["bash", "-c", script, "-", str(ROOT)], env={"PATH": ":".join(path)},
                              capture_output=True, text=True, timeout=20, check=True)
        return done.stdout.splitlines()

    def test_one_without_the_packages_is_passed_over(self):
        venv, conda, tools = self.python("venv", False), self.python("conda", False), str(self.root / "tools")
        rest = [tools, "/usr/bin", "/bin"]
        for before in ([venv], [venv, conda], [venv, venv]):
            with self.subTest(before=before):
                self.assertEqual(self.after(*before, *rest), [SYSTEM, ":".join(rest)])

    def test_one_with_the_packages_stays(self):
        own = self.python("own", True)
        self.assertEqual(self.after(own, "/usr/bin", "/bin"), [own + "/python3", own + ":/usr/bin:/bin"])

    def test_a_folder_that_cannot_be_taken_out_ends_the_search(self):
        venv = self.python("venv", False)
        self.assertEqual(self.after(venv + "/", "/usr/bin", "/bin")[1], venv + "/:/usr/bin:/bin")

    def test_every_command_takes_the_python_of_the_system(self):
        for name in ("zzh", "nfa-config"):
            self.assertEqual((ROOT / "bin" / name).read_text(encoding="utf-8").splitlines()[0], "#!" + SYSTEM)
        for name in ("bin/nfa", "bin/pping", "nfa/send-cmd.sh"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertLess(text.index("/load_devices.sh"), text.index(" python3 "), name)

    def test_root_reads_nothing_of_the_service_account(self):
        text = (ROOT / "bin/nfa").read_text(encoding="utf-8")
        self.assertLess(text.index("runuser -u"), text.index('source "$NFA_DIR/load_devices.sh"'))


if __name__ == "__main__":
    unittest.main()
