"""A cl-support bundle or a capture on its way from a switch to the browser."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FABRIC = (Path(__file__).resolve().parents[1] / "html/fabric-api.sh").read_text(encoding="utf-8")
START = FABRIC.index("python3 << 'PYDOWNLOAD'\n") + len("python3 << 'PYDOWNLOAD'\n")
PROGRAM = FABRIC[START:FABRIC.index("\nPYDOWNLOAD\n", START)]


class DownloadTests(unittest.TestCase):
    def download(self, switch):
        """The program with one second in place of its two minutes, and what the switch sends as a shell script."""
        program = PROGRAM
        for long, short in (("time.monotonic() + 120", "time.monotonic() + 1"), ("proc.wait(timeout=10)", "proc.wait(timeout=0.2)")):
            self.assertIn(long, program)
            program = program.replace(long, short)
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            for tool, text in (("ssh", "#!/bin/bash\n" + switch), ("sudo", '#!/bin/bash\nshift 2\nexec "$@"\n')):
                (home / tool).write_text(text, encoding="utf-8")
                (home / tool).chmod(0o755)
            (home / "fabric_inventory.py").write_text("def command_target(*_):\n    return '192.0.2.10', 'cumulus'\n", encoding="utf-8")
            result = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, timeout=60, env={
                **os.environ, "PATH": f"{home}:{os.environ['PATH']}", "HOME": folder, "NFA_DIR": folder, "WEB_ROOT": folder,
                "QUERY_STRING": "device=leaf-01&file=/var/support/cl_support_leaf-01.txz"})
            self.assertEqual(result.returncode, 0, result.stderr)
            left = {path.name: path.read_text() for path in (home / "downloads").iterdir()}
        return json.loads(result.stdout), left

    def test_a_slow_line_may_take_its_time(self):
        answer, left = self.download("for piece in 1 2 3 4 5 6 7 8 9; do printf $piece; sleep 0.3; done")
        self.assertTrue(answer["success"], answer)
        self.assertEqual(answer["filename"], "cl_support_leaf-01.txz")
        self.assertEqual(left, {answer["download_url"].rsplit("/", 1)[1]: "123456789"})

    def test_a_line_on_which_nothing_arrives_is_given_up(self):
        answer, left = self.download("printf 1; exec sleep 20")
        self.assertEqual(answer, {"success": False, "error": "Download timeout"})
        self.assertEqual(left, {})


if __name__ == "__main__":
    unittest.main()
