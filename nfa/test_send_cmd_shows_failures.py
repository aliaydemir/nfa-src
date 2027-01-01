#!/usr/bin/env python3
"""send-cmd says what became of a command on every switch.

It threw away what a command wrote to stderr and showed a block only when
something was left. A command that failed, one without output and a switch that
refused the key were all the same: nothing, then "All commands have been
executed. All hosts are reachable." And a switch that does not answer a ping
was called unreachable without a try.
"""

import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parent / "send-cmd.sh"

# ssh: user@address is the last but one argument, the command the last. With -q
# it keeps its own words to itself.
SSH = r"""#!/bin/bash
target=${@: -2:1} command=${!#}
echo "$target $command ${*//$command/}" >> "$CALLS"
own() { [[ " $* " == *" -q "* ]] || echo "$1" >&2; }
case "$target" in
    *192.0.2.3) own "somebody@192.0.2.3: Permission denied (publickey)." "$@"; exit 255 ;;
    *192.0.2.4) own "ssh: connect to host 192.0.2.4 port 22: Connection timed out" "$@"; exit 255 ;;
    *192.0.2.5) if [ "$command" = true ]; then own "ssh: connect to host 192.0.2.5 port 22: Connection refused" "$@"
                else echo "half of it"; own "Connection to 192.0.2.5 closed by remote host." "$@"; fi; exit 255 ;;
    *192.0.2.6) own "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @" "$@" ;;
esac
bash -c "$command"
"""


class SendCmdTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name, text in (("ssh", SSH), ("ping", '#!/bin/bash\n[[ "$*" != *192.0.2.[24]* ]]\n')):
            (self.root / name).write_text(text)
            (self.root / name).chmod(0o755)
        self.calls = self.root / "calls"

    def send(self, devices, *commands):
        inventory = self.root / "devices.yaml"
        inventory.write_text("defaults:\n  username: cumulus\ndevices:\n" + "".join(
            "  192.0.2.%d: leaf-%02d @leaf\n" % (n, n) for n in devices))
        arguments = [part for command in commands for part in ("-c", command)]
        self.calls.write_text("")
        result = subprocess.run(["bash", str(SCRIPT), "-f", str(inventory), *arguments], capture_output=True, text=True, timeout=30,
                                stdin=subprocess.DEVNULL, env={**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}", "CALLS": str(self.calls)})
        # A script that goes on after it has to hear that a switch was not reached
        self.assertEqual(result.returncode, int("Unreachable hosts:" in result.stdout), result.stderr)
        return re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)

    def test_what_changes_a_switch_is_refused_wherever_it_stands(self):
        """README: "refuses high-impact commands". "nv config apply; nv show system" applied, and "/sbin/reboot" was asked of every switch."""
        refused = ("sudo reboot", "sudo reboot; hostname", "/sbin/reboot", "(reboot)", "uptime&&reboot", "sudo bash -c 'reboot'", "sudo /usr/sbin/shutdown -r now", "sudo poweroff", "sudo init 6", "sudo ztp -R", "sudo /usr/sbin/ztp;id",
                   "nv config apply", "nv config apply; nv show system", "nv config apply&& id", "nv  config  save|cat", "/usr/bin/nv config replace /tmp/x", "echo $(nv config save)", "sudo mlxlink -d x", "sudo /usr/bin/mlxlink -d x", "sudo onie-install -a",
                   'grep "$(reboot)" /etc/hosts', "grep -c x /etc/hosts; reboot", "grep -E 'a|b' /etc/hosts | sudo shutdown -r now", "bash -c \"grep 'x' /etc/hosts; reboot\"",
                   "last reboot; reboot", "last -x reboot && sudo reboot", "which reboot\nreboot", "nv show system $(reboot)", "nv show system | sudo ztp -R", "systemctl status ztp; sudo ztp -R", "sudo systemctl start ztp", "sudo systemctl stop reboot", "last; (shutdown -r now)")
        runs = ("uptime", "nv show interface", "nv config diff", "nv config history", "grep -c rebooted /var/log/syslog", "sudo grep -i 'reboot' /var/log/syslog", 'grep -c "reboot" /var/log/syslog', "sudo grep -c 'nv config apply' /var/log/syslog", "cat /var/log/ztp.log", "nv show system reboot-reason", "ls /etc/init.d",
                # What grep looks for, also one of several words
                'last -x | grep -E "reboot|shutdown"', "grep -iE 'panic|reboot' /var/log/syslog | tail -5", 'zgrep -h "system reboot" /var/log/syslog', "journalctl -b | grep halt", "pgrep -a ztp",
                'nv config diff | grep -v "nv config apply"',
                # What a command that only reads is asked about
                "last reboot", "last -x reboot | head -5", "sudo /usr/bin/last -n 3 reboot", "which reboot", "systemctl status ztp", "systemctl is-enabled ztp --no-pager", "nv show system reboot", "nv show system reboot reason")
        inventory = self.root / "devices.yaml"
        inventory.write_text("defaults:\n  username: cumulus\ndevices:\n  192.0.2.1: leaf-01 @leaf\n")
        (self.root / "ssh").write_text('#!/bin/bash\necho "${!#}" >> "$CALLS"\n')
        for commands, code in ((refused, 1), (runs, 0)):
            for command in commands:
                with self.subTest(command):
                    self.calls.write_text("")
                    result = subprocess.run(["bash", str(SCRIPT), "-f", str(inventory), "-c", command], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                                            env={**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}", "CALLS": str(self.calls), "NFA_ALLOW_DANGEROUS_COMMANDS": "false"})
                    self.assertEqual((result.returncode, "Refusing high-impact" in result.stdout, command in self.calls.read_text().splitlines()), (code, bool(code), not code), result.stdout)

    def test_a_command_without_the_option_runs_nothing(self):
        """"send-cmd uptime" ran what stands in the commands file, on every switch."""
        self.calls.write_text("")
        (self.root / "devices.yaml").write_text("devices:\n  192.0.2.1: leaf-01 @leaf\n")
        for arguments, said in ((["uptime"], 'send-cmd -c "uptime"'), (["-c", "true", "nv", "show", "system"], 'send-cmd -c "nv show system"'),
                                (["-c"], "requires an argument"), (["-x"], "send-cmd -h")):
            with self.subTest(arguments=arguments):
                result = subprocess.run(["bash", str(SCRIPT), "-f", str(self.root / "devices.yaml"), *arguments], capture_output=True, text=True, timeout=30,
                                        stdin=subprocess.DEVNULL, env={**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}", "CALLS": str(self.calls)})
                self.assertEqual((result.returncode, self.calls.read_text()), (1, ""), result.stdout)
                self.assertIn(said, result.stderr)

    def test_a_command_that_fails_shows_its_error_and_its_exit_status(self):
        said = self.send([1], r"ls /nonexistent; printf 'A\\tB\n'; exit 3")
        self.assertIn("No such file or directory", said)
        self.assertIn("A\\tB\n", said)      # as the switch wrote it
        self.assertIn("exit status 3\n", said)
        self.assertIn("All hosts are reachable.", said)

    def test_pping_ends_with_1_when_a_switch_does_not_answer(self):
        def ping(*arguments):
            return subprocess.run(["bash", str(SCRIPT.parents[1] / "bin/pping"), *arguments], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                                  env={**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}", "NFA_DIR": str(SCRIPT.parent), "NFA_IN_VRF": "1"}).returncode
        inventory = self.root / "devices.yaml"
        for devices, code in (((1, 3), 0), ((1, 2), 1), ((2, 4), 1)):       # the stand-in for ping hears no .2 and no .4
            inventory.write_text("devices:\n" + "".join(f"  192.0.2.{n}: leaf-0{n}\n" for n in devices))
            with self.subTest(devices=devices):
                self.assertEqual(ping("-f", str(inventory)), code)
        self.assertEqual([ping("192.0.2.4"), ping("192.0.2.1")], [1, 0])
        # Of a range most addresses are free
        self.assertEqual([ping("192.0.2.1", "192.0.2.5"), ping("192.0.2.4", "192.0.2.4")], [0, 1])

    def test_a_command_without_output_says_so(self):
        self.assertIn("(no output)\n", self.send([1], "true"))
        # 255 of the command itself is no lost connection
        # also where ssh warns of a new host key beside it
        for switch in (1, 6):
            said = self.send([switch], "exit 255", "echo next")
            self.assertIn("exit status 255\n", said)
            self.assertIn("\nnext\n", said)
            self.assertIn("All hosts are reachable.", said)
            self.assertNotIn("WARNING", said)

    def test_a_switch_that_took_no_command_is_named_with_the_reason(self):
        said = self.send([1, 3, 4], "echo fine", "echo second")
        self.assertEqual(said.count("fine\n"), 1 + said.count("Command: echo fine\n"))
        end = said[said.index("Unreachable hosts:"):]
        self.assertRegex(end, r"\[192\.0\.2\.3 +\]\t\[leaf-03\]\tsomebody@192\.0\.2\.3: Permission denied \(publickey\)\.")
        self.assertRegex(end, r"\[192\.0\.2\.4 +\]\t\[leaf-04\]\tssh: connect to host 192\.0\.2\.4 port 22: Connection timed out")
        self.assertNotIn("[ leaf-03 ]", said)
        # One try and one look, not every command again
        for switch in ("192.0.2.3", "192.0.2.4"):
            calls = [call for call in self.calls.read_text().splitlines() if switch in call]
            self.assertEqual((len(calls), "BatchMode=yes" in calls[1]), (2, True))      # no second password prompt

    def test_what_came_before_the_connection_was_lost_is_shown(self):
        said = self.send([5], "a long job", "echo never")
        self.assertIn("half of it\n", said)
        self.assertIn("Connection refused", said[said.index("Unreachable hosts:"):])
        self.assertNotIn("never", said)

    def test_a_switch_that_answers_no_ping_still_takes_the_command(self):
        self.assertIn("reached\n", self.send([2], "echo reached"))
        self.assertIn("ConnectTimeout=3", self.calls.read_text())
        self.assertNotIn("ConnectTimeout=10", self.calls.read_text())      # the first one counts for ssh
        self.send([1], "echo reached")
        self.assertIn("ConnectTimeout=10", self.calls.read_text())


if __name__ == "__main__":
    unittest.main()
