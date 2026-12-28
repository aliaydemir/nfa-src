#!/usr/bin/env python3
"""A switch that gives no configuration is named with the reason.

"Failed to execute commands on leaf-01 (192.0.2.1)" was the same for a switch
that is off, a key that is not on it, an account without password-free sudo
and one that has no NVUE startup file.
"""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = (Path(__file__).resolve().parent / "get-configs.sh").read_text(encoding="utf-8")


def function(name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", SOURCE, re.S | re.M).group(0)


class ConfigurationReasonTests(unittest.TestCase):
    def collect(self, startup, commands="echo 'nv set system hostname leaf-01'"):
        """What is said about leaf-01 when its ssh behaves like these two lines."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("nv-yaml", "nv-set", "status"):
                (root / name).mkdir()
            ssh = root / "ssh"
            ssh.write_text('#!/bin/bash\ncase "$*" in\n'
                           f'    *startup.yaml) {startup} ;;\n    *) {commands} ;;\nesac\n', encoding="utf-8")
            ssh.chmod(0o755)
            answer = subprocess.run(
                ["bash", "-c", "set -euo pipefail\n" + function("failure_reason") + function("execute_commands")
                 + "safe_config_filename() { true; }\n"
                 "if execute_commands 192.0.2.1 cumulus leaf-01; then echo collected; fi"],
                env=dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", STAGING_DIR=folder, GET_CONFIGS_SSH_TIMEOUT="1"),
                capture_output=True, text=True, timeout=30)
            self.assertEqual(answer.returncode, 0, answer.stderr)
            return re.sub(r"\x1b\[[0-9;]*m", "", answer.stdout + answer.stderr).splitlines()

    def test_the_reason_is_the_last_thing_ssh_or_the_switch_said(self):
        for startup, reason in (
                ("echo 'stty: standard input: Inappropriate ioctl for device' >&2; "
                 "echo 'cat: /etc/nvue.d/startup.yaml: No such file or directory' >&2; exit 1",
                 ": cat: /etc/nvue.d/startup.yaml: No such file or directory"),
                ("echo 'cumulus@192.0.2.1: Permission denied (publickey,password).' >&2; echo >&2; exit 255",
                 ": cumulus@192.0.2.1: Permission denied (publickey,password)."),
                ("exec sleep 5", ": no answer within 1 s"),
                ("true", ": the answer was empty"),
                ("exit 3", "")):
            with self.subTest(startup=startup):
                self.assertEqual(self.collect(startup), [
                    f"Failed to execute commands on leaf-01 (192.0.2.1){reason}; last-known-good copy kept"])

    def test_a_configuration_without_its_nv_set_form_says_why(self):
        said = self.collect("echo '- header:'", "echo \"nv: 'show' is not a command\" >&2; exit 2")
        self.assertIn("collected", said)
        self.assertIn("NV set command export failed for leaf-01: nv: 'show' is not a command; "
                      "last-known-good copy kept", said)

    def test_nothing_is_said_about_a_switch_that_answers(self):
        self.assertEqual(self.collect("echo '- header:'"),
                         ["Config of leaf-01 device has been pulled...", "collected"])

    def test_the_page_is_told_the_reason_of_the_first_switch(self):
        """It shows the last line of the errors, whatever was collected."""
        with tempfile.TemporaryDirectory() as folder:
            status = Path(folder) / "status"
            status.mkdir()
            for name in ("leaf-01", "leaf-04"):
                (status / f"{name}.yaml.ok").touch()
                (status / f"{name}.set.ok").touch()
            (status / "leaf-02.reason").write_text("", encoding="utf-8")
            (status / "leaf-03.reason").write_text(": Permission denied", encoding="utf-8")
            answer = subprocess.run(
                ["bash", "-c", "set -euo pipefail\n" + function("config_collection_incomplete_summary")
                 + function("first_failure_reason") + "declare -A CONFIG_HOSTNAMES_SEEN=()\n"
                 "for name in leaf-0{1..4}; do CONFIG_HOSTNAMES_SEEN[$name]=192.0.2.1; done\n"
                 "config_collection_incomplete_summary \"$0\"", folder],
                capture_output=True, text=True, timeout=30)
        self.assertEqual(answer.stdout, "Not collected from 2 of 4 device(s): leaf-02, leaf-03. "
                                        "leaf-03: Permission denied. Their last good files were kept.\n", answer.stderr)
        self.assertIn('configs were preserved.$(first_failure_reason "$STAGING_DIR")" >&2', SOURCE)

    def test_ssh_may_name_its_reason(self):
        """-q hides "Permission denied" as well; LogLevel=ERROR hides the login notice only."""
        self.assertNotIn("ssh -q", function("execute_commands"))
        self.assertEqual(function("execute_commands").count("-o LogLevel=ERROR"), 2)


if __name__ == "__main__":
    unittest.main()
