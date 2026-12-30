#!/usr/bin/env python3
"""A new collector key loses none of the keys that were in ~/.ssh.

Generate, Import and Upload on the Setup page deleted id_ed25519 and id_rsa alike. On a
native server the account of NFA is often that of a person: a key that had nothing to do
with NFA was gone, and with the old collector key the only way back into the switches.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))
SOURCE = (ROOT / "html/provision-api.sh").read_text(encoding="utf-8")
BODY = SOURCE.split("python3 << 'PYTHON_SCRIPT'\n", 1)[1].split("# ======================== ROUTER ========================", 1)[0]


def make_key(path, kind="ed25519"):
    subprocess.run(["ssh-keygen", "-q", "-t", kind, *(["-b", "2048"] if kind == "rsa" else []), "-N", "", "-C", "test", "-f", str(path)],
                   check=True, timeout=60)
    return path.read_text()


class KeptKeyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ssh = self.root / ".ssh"
        environment = mock.patch.dict(os.environ, {"NFA_DIR": str(self.root), "WEB_ROOT": str(self.root), "PROVISION_UPLOAD_DIR": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)
        self.api = {}
        exec(compile(BODY, "provision-api.sh", "exec"), self.api)
        run = self.api["_run_key_command"]
        for lock in ("a.lock", "b.lock"):
            (self.root / lock).touch(0o600)
        self.api.update(_as_collector=lambda command, input_text=None, timeout=15: run(list(command), input_text=input_text, timeout=timeout),
                        CONFIG_LOCK_FILE=str(self.root / "a.lock"), SSH_KEY_LOCK_FILE=str(self.root / "b.lock"))

    def install(self, private_key):
        _, name, derived = self.api["_validate_private_key_content"](private_key)
        return self.api["_install_collector_key_pair"](private_key, derived + " nfa@imported\n", name, ssh_dir=str(self.ssh))

    def files(self):
        return {path.name: path.read_text() for path in self.ssh.iterdir()}

    def test_the_keys_that_were_there_stay_under_another_name(self):
        keys = [make_key(self.root / f"new{number}") for number in range(2)]
        # The first key of an installation replaces nothing.
        public, kept = self.install(keys[0])
        self.assertEqual((kept, sorted(self.files())), ([], ["id_ed25519", "id_ed25519.pub"]))
        own = make_key(self.ssh / "id_rsa", "rsa")
        before = self.files()
        public, kept = self.install(keys[1])
        self.assertEqual(kept, ["id_ed25519.before-new-key", "id_rsa.before-new-key"])
        after = self.files()
        self.assertEqual((after["id_ed25519"], after["id_rsa.before-new-key"]), (keys[1], own))
        for name in ("id_ed25519", "id_rsa"):
            for end in ("", ".pub"):
                self.assertEqual(after[f"{name}.before-new-key{end}"], before[name + end])
        self.assertEqual(len(after), 6)
        self.assertEqual({path.stat().st_mode & 0o777 for path in self.ssh.iterdir() if path.suffix != ".pub"}, {0o600})
        # Nothing that is kept is overwritten, and nothing is kept twice.
        self.assertEqual(self.install(make_key(self.root / "third"))[1], ["id_ed25519.before-new-key-2"])
        self.assertEqual(self.install(keys[0])[1], ["id_ed25519.before-new-key-3"])
        self.assertEqual(self.install(keys[1])[1], [])
        self.assertEqual(self.install(keys[1])[1], [])
        self.assertEqual(self.files()["id_ed25519.before-new-key"], keys[0])
        self.assertEqual([name for name in self.files() if name.startswith(".")], [])

    def test_a_key_file_with_the_line_ends_of_windows(self):
        key = make_key(self.root / "new")
        self.api.update(POST_DATA=json.dumps({"private_key": key.replace("\n", "\r\n")}), collector_key_state=lambda: "absent")
        answers = []

        def answer(data):
            answers.append(data)
            raise SystemExit

        self.api.update(result_json=answer, error_json=lambda text: answer({"success": False, "error": text}))
        with self.assertRaises(SystemExit), mock.patch.object(os.path, "expanduser", lambda path: str(self.root)):
            self.api["action_import_ssh_key"]()
        self.assertTrue(answers[0]["success"], answers)
        self.assertEqual((self.ssh / "id_ed25519").read_text(), key)


if __name__ == "__main__":
    unittest.main()
