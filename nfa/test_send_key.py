#!/usr/bin/env python3
"""send-key.sh against stand-ins for ssh, ssh-copy-id and sshpass.

With one wrong password fifty switches at a time had two or three failed logins each. Where one
server checks the password for all of them, that locks the account everywhere.

It said FAILED without a reason, and the password of the switches stood in
the list of processes, on the NFA host and on every switch.
"""

from pathlib import Path
import os
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "Invented 'quoted' $word"

STAND_IN = r"""#!/bin/bash
# Notes how it was called and what came on stdin, then answers as the switch would.
name=$(basename "$0")
printf '%s\n' "$name$(printf ' [%s]' "$@")" >> "$SEEN/calls"    # in one piece: many run at once
case "$name" in
    sshpass) [ "$1" = -e ] || exit 9; shift; exec "$@" ;;
    ssh-copy-id)
        echo "/usr/bin/ssh-copy-id: INFO: Source of key(s) to be installed: \"key.pub\"" >&2
        echo "Number of key(s) added: 1"
        case "$ANSWER${*: -1}" in
            wrong*|some*192.0.2.1|two*192.0.2.[12]) printf '%s\n' "Authorized use only." "##########" >&2; exit 5 ;;
            off*) printf '\n%s\n\n' "/usr/bin/ssh-copy-id: ERROR: ssh: connect to host 192.0.2.1 port 22: No route to host" >&2; exit 1 ;;
            replaced*) printf '%s\n' "@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @" "cumulus@192.0.2.1: Permission denied (publickey,password)." >&2; exit 1 ;;
        esac ;;
    ssh)
        case "${*: -1}" in
            exit) [ "$ANSWER" != nobody ] || echo "ssh: connect to host 192.0.2.1 port 22: Connection timed out" >&2
                exit 255 ;;
            "sudo -n true") [ "$ANSWER" = ready ] || exit 1 ;;
            sudo\ -S*)
                [ "$SSHPASS" = "$PASSWORD_WANTED" ] || exit 5
                [ "$ANSWER" != no-sudo ] || { printf '%s\n' "Sorry, try again." "sudo: 2 incorrect password attempts" >&2; exit 1; }
                read -r typed; [ "$typed" = "$PASSWORD_WANTED" ] || { echo "Sorry, try again." >&2; exit 1; }
                cat > "$SEEN/sudoers" ;;
        esac ;;
esac
"""


class SendKeyTests(unittest.TestCase):
    def send(self, answer, *options, switches=1):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bin").mkdir()
            for name in ("ssh", "ssh-copy-id", "sshpass"):
                (root / "bin" / name).write_text(STAND_IN)
                (root / "bin" / name).chmod(0o755)
            (root / "key.pub").write_text("ssh-ed25519 AAAA test\n")
            (root / "load_devices.sh").write_text("load_devices() { declare -gA devices=(%s); }\n" % " ".join(
                f"[192.0.2.{number}]='cumulus demo-leaf-{number:02}'" for number in range(1, switches + 1)))
            (root / "send-key.sh").write_text((ROOT / "nfa/send-key.sh").read_text(encoding="utf-8"))
            result = subprocess.run(
                ["bash", str(root / "send-key.sh"), "-k", str(root / "key.pub"), *options],
                input=PASSWORD + "\n", capture_output=True, text=True, timeout=20,
                env=dict(os.environ, HOME=directory, SEEN=directory, ANSWER=answer, PASSWORD_WANTED=PASSWORD,
                         PATH=f"{root / 'bin'}:{os.environ['PATH']}"))
            self.assertEqual(result.returncode, 0, result.stderr)
            sudoers = root / "sudoers"
            self.rows = sorted(line for line in result.stdout.splitlines() if "Key: " in line)
            return (next(line for line in result.stdout.splitlines() if "Key: " in line),
                    (root / "calls").read_text(), sudoers.read_text() if sudoers.exists() else None)

    def test_the_password_is_in_no_command_and_not_in_the_rule(self):
        row, calls, rule = self.send("fresh")
        self.assertIn("SENT", row)
        self.assertIn("Sudo: \033[0;32mOK", row)
        self.assertEqual(rule, "cumulus ALL=(ALL) NOPASSWD:ALL\n")
        self.assertNotIn("Invented", calls)
        row, calls, rule = self.send("ready")       # sudo wants no password: nothing to write
        self.assertIn("Sudo: \033[0;32mOK", row)
        self.assertIsNone(rule)
        self.assertNotIn("sudo -S", calls)

    def test_with_a_password_nobody_is_asked(self):
        """"Non-interactive mode", says the help: it asked "Use this key? [Y/n]" and waited."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bin").mkdir()
            (root / ".ssh").mkdir(mode=0o700)
            for name in ("ssh", "ssh-copy-id", "sshpass"):
                (root / "bin" / name).write_text(STAND_IN)
                (root / "bin" / name).chmod(0o755)
            (root / "load_devices.sh").write_text("load_devices() { declare -gA devices=([192.0.2.1]='cumulus demo-leaf-01'); }\n")
            (root / "send-key.sh").write_text((ROOT / "nfa/send-key.sh").read_text(encoding="utf-8"))
            environment = dict(os.environ, HOME=directory, SEEN=directory, ANSWER="fresh", PASSWORD_WANTED=PASSWORD, PATH=f"{root / 'bin'}:{os.environ['PATH']}")
            for state in ("a new key", "the key that is there"):
                with self.subTest(state):
                    result = subprocess.run(["bash", str(root / "send-key.sh"), "-p", PASSWORD, "--no-sudo"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20, env=environment)
                    self.assertEqual((result.returncode, "[Y/n]" in result.stdout, "SENT" in result.stdout), (0, False, True), result.stdout + result.stderr)
                    self.assertTrue((root / ".ssh/id_ed25519.pub").is_file())

    def test_a_failure_says_why(self):
        # A wrong password behind PAM: ssh gives no reason, the last line is the notice
        for answer, reason in (("wrong", "(Permission denied: this password was not accepted)"),
                               ("off", "(ssh: connect to host 192.0.2.1 port 22: No route to host)"),
                               ("replaced", "ssh-keygen -R 192.0.2.1")):
            with self.subTest(answer):
                row = self.send(answer, "--no-sudo")[0]
                self.assertIn("FAILED", row)
                self.assertIn(reason, row)
                self.assertNotIn("INFO", row)

    def test_nobody_there_is_tried_once(self):
        # ssh-copy-id and sudo each waited for a connection again: in a fabric
        # with some hundred switches still to come that took many minutes.
        row, calls, rule = self.send("nobody")
        self.assertIn("FAILED\033[0m (ssh: connect to host 192.0.2.1 port 22: Connection timed out)", row)
        self.assertEqual(calls.count("\n"), 1, calls)
        self.assertIsNone(rule)

    def test_a_switch_that_does_not_answer_costs_seconds(self):
        # Without a limit of its own ssh waits for more than two minutes.
        calls = [line for line in self.send("fresh")[1].splitlines() if not line.startswith("sshpass")]
        self.assertGreaterEqual(len(calls), 4)
        for call in calls:
            self.assertRegex(call, r"\[ConnectTimeout=\d+\]")

    def test_a_wrong_password_is_tried_on_two_switches(self):
        calls = self.send("wrong", switches=40)[1].splitlines()
        self.assertEqual(len([call for call in calls if call.startswith("sshpass")]), 2, calls)
        self.assertEqual(len([call for call in calls if "sudo" in call]), 0)
        self.assertEqual((sum("this password was not accepted" in row for row in self.rows), sum("not tried: two switches refused" in row for row in self.rows)), (2, 38))
        # The keys are there, and sudo refuses it
        calls = self.send("no-sudo", "--sudo-only", switches=20)[1].splitlines()
        self.assertEqual(len([call for call in calls if call.startswith("sshpass") and "sudo -S" in call]), 2, calls)
        self.assertEqual(sum("not tried: two switches refused" in row for row in self.rows), 18)

    def test_a_switch_with_another_password_holds_nobody_up(self):
        calls = self.send("some", switches=12)[1]
        self.assertEqual((sum("SENT" in row for row in self.rows), sum("this password was not accepted" in row for row in self.rows)), (11, 1), calls)

    def test_two_with_another_password_hold_nobody_up_for_good(self):
        """The same two were asked first at each run."""
        refused = [sum("not tried" in row for row in self.rows) for _run in range(12) if self.send("two", "--no-sudo", switches=5)]
        self.assertIn(0, refused)

    def test_an_answer_that_says_nothing_holds_nobody_up(self):
        calls = self.send("off", switches=12)[1].splitlines()
        self.assertEqual(len([call for call in calls if call.startswith("sshpass")]), 12)
        self.assertEqual(sum("No route to host" in row for row in self.rows), 12)

    def test_keys_that_are_there_ask_for_no_turn(self):
        """Four hundred switches one after the other would take minutes."""
        calls = self.send("ready", "--sudo-only", switches=5)[1].splitlines()
        self.assertEqual([call for call in calls if call.startswith("sshpass")], [])
        self.assertEqual(sum("Sudo: \033[0;32mOK" in row for row in self.rows), 5)


if __name__ == "__main__":
    unittest.main()
