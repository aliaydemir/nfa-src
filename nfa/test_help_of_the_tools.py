#!/usr/bin/env python3
"""``nfa -h`` started a run over all switches, and ``get-conf -h`` a backup, without a word."""

import os
from pathlib import Path
import subprocess
import sys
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


    def test_the_other_tools_say_what_is_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            environment = {**os.environ, "HOME": folder, "NFA_CONFIG_HELPER": f"{folder}/none", "NFA_DIR": str(ROOT / "nfa")}

            def run(*command):
                result = subprocess.run(["bash", *command], capture_output=True, text=True, timeout=20, env=environment, stdin=subprocess.DEVNULL)
                return result.returncode, result.stdout, result.stderr

            self.assertIn("argument ignored: leaf-01", run(str(ROOT / "bin/get-conf"), "leaf-01")[2])
            self.assertNotIn("ignored", run(str(ROOT / "bin/get-conf"), "-")[2])
            for option in ("-f", "-r", "-v"):
                code, _said, error = run(str(ROOT / "bin/pping"), option)
                self.assertEqual((code, f"Option {option} needs a value" in error), (1, True), error)
            code, said, _error = run(str(ROOT / "nfa/send-cmd.sh"), "--help")
            self.assertEqual((code, "Roles:" in said), (0, True))


class EmptyListTests(unittest.TestCase):
    """zzh with nothing to show: a new installation, a role that nobody has, a wrong file."""

    def zzh(self, folder, *arguments):
        """In a terminal of its own, which curses needs."""
        import pty
        import select
        pid, terminal = pty.fork()
        if pid == 0:
            os.environ.update(TERM="xterm", HOME=folder)
            os.execvp(sys.executable, [sys.executable, str(ROOT / "bin/zzh"), *arguments])
        said = b""
        while select.select([terminal], [], [], 3)[0]:
            try:
                data = os.read(terminal, 65536)
            except OSError:
                break
            if not data:
                break
            said += data
        else:
            os.kill(pid, 15)        # it shows its list and waits for a key
        _pid, status = os.waitpid(pid, 0)
        return os.waitstatus_to_exitcode(status), said.decode(errors="replace")

    def test_it_says_so_instead_of_a_traceback(self):
        with tempfile.TemporaryDirectory() as folder:
            inventory = Path(folder) / "devices.yaml"
            for text, arguments, said in (("devices:\n", [], f"no devices in {inventory}"),
                                          ("devices:\n  192.0.2.1: leaf-01 @leaf\n", ["-r", "spine"], "no devices with the role @spine in"),
                                          (None, [], f"no devices in {inventory} (no such file)")):
                with self.subTest(text=text, arguments=arguments):
                    inventory.unlink(missing_ok=True) if text is None else inventory.write_text(text)
                    code, output = self.zzh(folder, "-f", str(inventory), *arguments)
                    self.assertEqual(code, 1, output)
                    self.assertIn("zzh: " + said, output)
                    self.assertNotIn("Traceback", output)

    def test_without_a_terminal_it_says_what_it_needs(self):
        result = subprocess.run([sys.executable, str(ROOT / "bin/zzh")], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("needs a terminal", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_a_role_is_found_in_any_case(self):
        with tempfile.TemporaryDirectory() as folder:
            inventory = Path(folder) / "devices.yaml"
            inventory.write_text("devices:\n  192.0.2.1: leaf-01 @leaf\n  192.0.2.2: {hostname: leaf-02, role: Leaf}\n  192.0.2.3: spine-01 @spine\n")
            for role in ("leaf", "LEAF", "@Leaf"):
                _code, output = self.zzh(folder, "-f", str(inventory), "-r", role)
                self.assertTrue("leaf-01" in output and "leaf-02" in output and "spine-01" not in output, output[-400:])


if __name__ == "__main__":
    unittest.main()
