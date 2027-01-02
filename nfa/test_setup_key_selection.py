"""Exercise SSH Setup actions with the real inventory parser and mocked SSH.

The fan-out and per-device commands are the production handlers. Only key
storage/locks and external SSH processes are replaced; no switch is contacted.
"""

import ast
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SETUP_API = ROOT / "html/setup-api.sh"
SOURCE = SETUP_API.read_text().split("python3 << 'PYTHON'\n", 1)[1].rsplit("\nPYTHON", 1)[0]
TREE = ast.parse(SOURCE)
FUNCTIONS = compile(ast.Module(body=[
    node for node in TREE.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))
    and node.name in ("load_devices", "select_key_devices", "PasswordTries", "setup_device", "ssh_failure")
], type_ignores=[]), str(SETUP_API), "exec")
HANDLERS = {}
for node in TREE.body:
    if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name) and node.test.left.id == "action"
            and isinstance(node.test.comparators[0], ast.Constant)
            and node.test.comparators[0].value in ("verify", "list-key-devices")):
        HANDLERS[node.test.comparators[0].value] = compile(
            ast.Module(body=[node], type_ignores=[]), str(SETUP_API), "exec")
HANDLERS["setup"] = compile(SOURCE.split(
    "# ─── Action: Generate new key + distribute with password ───\n", 1)[1], str(SETUP_API), "exec")


class SetupKeySelectionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        for filename in ("parse_devices.py", "addressing.py"):
            shutil.copyfile(ROOT / "nfa" / filename, self.directory / filename)
        self.inventory = self.directory / "devices.yaml"
        self.inventory.write_text("""defaults:
  username: cumulus
devices:
  192.0.2.10: SWITCH-V4
  '2001:0DB8:0:0:0:0:0:20': SWITCH-V6
  'fe80::30%eth0': SWITCH-LINKLOCAL
  oob-alias:
    hostname: SWITCH-ALIAS
    username: admin
""")
        self.addresses = ["192.0.2.10", "2001:db8::20", "fe80::30%eth0", "oob-alias"]
        self.commands = []
        self.key_auth = True
        self.refused = None     # what ssh and ssh-copy-id write when they do not get in
        self.copy_ends = 1      # and how sshpass ends then
        self.key_lock = mock.Mock()
        self.key_provider = mock.Mock(return_value=("/test/collector.pub", False, None))
        self.key_validator = mock.Mock(return_value=("ssh-ed25519 test-key", None))
        self.release_lock = mock.Mock()
        self.namespace = {
            "json": json, "sys": sys, "os": os, "importlib": importlib, "random": random,
            "subprocess": SimpleNamespace(run=self.run_process, TimeoutExpired=subprocess.TimeoutExpired),
            "ThreadPoolExecutor": ThreadPoolExecutor, "as_completed": as_completed, "threading": threading, "re": re,
            "devices_yaml": str(self.inventory), "nfa_user": "collector",
            "ensure_ssh_key_lock": self.key_lock, "ensure_ssh_key": self.key_provider,
            "validate_ssh_key_pair": self.key_validator,
            "release_configuration_lock": self.release_lock,
        }
        exec(FUNCTIONS, self.namespace)

    def run_process(self, argv, **kwargs):
        if argv[:2] == [sys.executable, str(self.directory / "parse_devices.py")]:
            return subprocess.run(argv, **kwargs)
        self.commands.append((argv, kwargs))
        self.assertEqual(argv[:4], ["sudo", "-n", "-u", "collector"])
        self.assertIn(argv[4], ("ssh", "/usr/bin/bash"))
        returncode = 1 if argv[4] == "ssh" and argv[-1] == "true" and not self.key_auth else 0
        if self.refused and (returncode or argv[4] == "/usr/bin/bash"):
            return subprocess.CompletedProcess(
                argv, self.copy_ends if argv[4] == "/usr/bin/bash" else 1, stdout="", stderr=self.refused)
        return subprocess.CompletedProcess(argv, returncode, stdout="", stderr="")

    def call(self, action, **request):
        self.commands.clear()
        for method in (self.key_lock, self.key_provider, self.key_validator, self.release_lock):
            method.reset_mock()
        self.namespace.update(action=action, post_data={"action": action, **request})
        if action == "setup":
            self.namespace["post_data"].setdefault("password", "test password")
        output = io.StringIO()
        with redirect_stdout(output):
            try:
                exec(HANDLERS[action], self.namespace)
            except SystemExit as stopped:
                self.assertEqual(stopped.code, 0)
        return json.loads(output.getvalue())

    def assert_no_key_operations(self, *, locked=False):
        self.assertEqual(self.commands, [])
        if locked:
            self.key_lock.assert_called_once_with()
        else:
            self.key_lock.assert_not_called()
        for method in (self.key_provider, self.key_validator, self.release_lock):
            method.assert_not_called()

    def contacted(self):
        return {argument for argv, _kwargs in self.commands for argument in argv
                if argument.startswith(("cumulus@", "admin@"))}

    def test_list_uses_canonical_inventory_without_key_or_ssh_operations(self):
        result = self.call("list-key-devices")
        self.assertTrue(result["success"], result)
        self.assertEqual([device["ip"] for device in result["devices"]], self.addresses)
        self.assertEqual(result["devices"][-1], {
            "ip": "oob-alias", "hostname": "SWITCH-ALIAS", "username": "admin"})
        self.assertTrue(all(set(device) == {"ip", "hostname", "username"} for device in result["devices"]))
        self.assert_no_key_operations()

    def test_list_reports_broken_inventory_without_key_or_ssh_operations(self):
        self.inventory.write_text("devices: [invalid]\n")
        result = self.call("list-key-devices")
        self.assertFalse(result["success"], result)
        self.assert_no_key_operations()

    def test_no_switch_yet_is_no_error(self):
        self.inventory.write_text("defaults:\n  username: cumulus\ndevices: {}\n")
        self.assertEqual(self.call("list-key-devices"), {"success": True, "devices": []})

    def test_verify_only_selected_ipv4_ipv6_scoped_and_alias_devices(self):
        for address in self.addresses:
            with self.subTest(address=address):
                result = self.call("verify", selected_devices=[address])
                self.assertTrue(result["success"], result)
                self.assertEqual((result["total"], result["trusted"], result["sudo_ok"]), (1, 1, 1))
                self.assertEqual(result["results"][0]["ip"], address)
                username = "admin" if address == "oob-alias" else "cumulus"
                self.assertEqual(self.contacted(), {username + "@" + address})
                self.assertEqual(len(self.commands), 2)

    def test_distribution_only_sends_key_and_checks_sudo_on_selected_device(self):
        self.key_auth = False
        for address in self.addresses:
            with self.subTest(address=address):
                result = self.call("setup", selected_devices=[address])
                self.assertTrue(result["success"], result)
                self.assertEqual((result["total"], result["send_key_ok"], result["sudo_fix_ok"]), (1, 1, 1))
                self.assertTrue(result["all_ready"])
                self.assertEqual(result["results"][0]["ip"], address)
                username = "admin" if address == "oob-alias" else "cumulus"
                self.assertEqual(self.contacted(), {username + "@" + address})
                copies = [(argv, kwargs) for argv, kwargs in self.commands if argv[4] == "/usr/bin/bash"]
                self.assertEqual(len(copies), 1)
                self.assertEqual(copies[0][1]["input"], "test password\n")
                self.assertNotIn("trap", copies[0][0][6])
                self.assertTrue(all("ConnectTimeout" in " ".join(argv) for argv, _ in self.commands), self.commands)
                self.assertNotIn("test password", " ".join(copies[0][0]))

    def test_the_key_goes_out_from_a_home_that_is_gone_afterwards(self):
        """ssh-copy-id itself is a stand-in: which HOME and password it gets, and whether its answer comes back."""
        self.key_auth = False
        self.call("setup", selected_devices=[self.addresses[0]])
        command = next(argv for argv, _kwargs in self.commands if argv[4] == "/usr/bin/bash")[4:]
        (self.directory / "bin").mkdir()
        for name, text in (("sshpass", 'shift; exec "$@"'), ("ssh-copy-id", 'ls -A "$HOME"; echo "$HOME $SSHPASS ${*: -1}"; exit $ANSWER')):
            (self.directory / "bin" / name).write_text("#!/bin/bash\n" + text + "\n")
            (self.directory / "bin" / name).chmod(0o755)
        for answer in (0, 5):
            done = subprocess.run(command, input="pass word\n", capture_output=True, text=True, timeout=20, env={
                **os.environ, "ANSWER": str(answer), "TMPDIR": str(self.directory), "PATH": f"{self.directory / 'bin'}:{os.environ['PATH']}"})
            listed, said = done.stdout.splitlines()
            home, *more = said.split()
            self.assertEqual((done.returncode, listed, more), (answer, ".ssh", ["pass", "word", "cumulus@192.0.2.10"]))
            self.assertEqual(Path(home).parent, self.directory)
            self.assertFalse(Path(home).exists())

    def test_a_key_that_cannot_be_sent_or_checked_says_why(self):
        # ssh-copy-id writes 200 characters about itself first: the reason
        # stands behind them and was cut off.
        doing = ('/usr/bin/ssh-copy-id: INFO: Source of key(s) to be installed: "/test/collector.pub"\n'
                 "/usr/bin/ssh-copy-id: INFO: attempting to log in with the new key(s), to filter out any that are already installed\n")
        changed = ("@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\nOffending ED25519 key in /test/known_hosts:3\n"
                   "Password authentication is disabled to avoid man-in-the-middle attacks.\n"
                   "cumulus@192.0.2.10: Permission denied (publickey,password).\n")
        nowhere = "ssh: connect to host 192.0.2.10 port 22: No route to host"
        self.key_auth = False
        for written, sent, checked in (
            (doing + "Welcome to the switch\nPermission denied, please try again.\n",
             "Permission denied, please try again.", "Key not accepted (needs distribution)"),
            (doing + f"\n/usr/bin/ssh-copy-id: ERROR: {nowhere}\n\n", nowhere, nowhere),
            (doing + changed, "ssh-keygen -R 192.0.2.10", "ssh-keygen -R 192.0.2.10"),
            ("", "ssh-copy-id failed", "Key not accepted (needs distribution)"),
        ):
            with self.subTest(written=written[-60:]):
                self.refused = written or " "
                result = self.call("setup", selected_devices=["192.0.2.10"])["results"][0]
                self.assertEqual(result["send_key"], "fail")
                self.assertIn(sent, result["send_key_msg"])
                self.assertNotIn("INFO", result["send_key_msg"])
                result = self.call("verify", selected_devices=["192.0.2.10"])["results"][0]
                self.assertFalse(result["trusted"])
                self.assertIn(checked, result["msg"])

    def test_nobody_there_is_tried_once(self):
        # ssh-copy-id waited for a connection twice more: with 400 switches
        # still to come more than the 300 seconds the web server waits.
        self.key_auth = False
        for reason in ("ssh: connect to host 192.0.2.10 port 22: Connection timed out",
                       "ssh: Could not resolve hostname oob-alias: Name or service not known"):
            with self.subTest(reason=reason):
                self.refused = reason + "\n"
                result = self.call("setup", selected_devices=["192.0.2.10"])["results"][0]
                self.assertEqual((result["send_key"], result["send_key_msg"]), ("fail", reason))
                self.assertEqual(len(self.commands), 1, self.commands)

    def test_a_wrong_password_behind_pam_is_named(self):
        # sshpass ends with 5 when it is asked again, and ssh has written
        # nothing but the notice of the switch.
        self.key_auth, self.refused, self.copy_ends = False, "Authorized use only.\n##########\n", 5
        result = self.call("setup", selected_devices=["192.0.2.10"])["results"][0]
        self.assertEqual((result["send_key"], result["send_key_msg"]),
                         ("fail", "Permission denied: this password was not accepted"))

    def many(self, number, answer):
        """The rows of a setup of so many switches; *answer* says how sending the key ends at an address."""
        self.inventory.write_text("devices:\n" + "".join(f"  192.0.2.{last}: LEAF-{last:02}\n" for last in range(1, number + 1)))
        self.key_auth, running, together = False, [], []

        def run(argv, **kwargs):
            if argv[:2] == [sys.executable, str(self.directory / "parse_devices.py")]:
                return subprocess.run(argv, **kwargs)
            self.commands.append((argv, kwargs))
            if "ssh" == argv[4]:
                return subprocess.CompletedProcess(argv, 1 if argv[-1] == "true" else 0, "", "Permission denied (publickey).\n")
            running.append(argv)
            together.append(len(running))
            time.sleep(0.02)
            running.pop()
            status = answer(argv[-1].split("@")[1])
            return subprocess.CompletedProcess(argv, status, "", "Authorized use only.\n" if status else "")
        self.namespace["subprocess"].run = run
        return [row["send_key_msg"] for row in self.call("setup")["results"]], together

    def test_a_wrong_password_is_tried_on_two_switches(self):
        """Twenty at a time locked the account where one server checks the password for all."""
        said, together = self.many(60, lambda _ip: 5)
        self.assertEqual((said.count("Permission denied: this password was not accepted"), sum(text.startswith("Not tried: two switches refused") for text in said)), (2, 58))
        self.assertEqual((len(together), max(together)), (2, 1))

    def test_two_with_another_password_hold_nobody_up_for_good(self):
        """The first two of the inventory were asked first at each click, and 48 others never."""
        sent = [self.many(8, lambda ip: 5 if ip in ("192.0.2.1", "192.0.2.2") else 0)[0].count("Key sent successfully") for _click in range(12)]
        self.assertIn(6, sent)

    def test_one_that_is_taken_lets_the_others_go_together(self):
        said, together = self.many(30, lambda ip: 5 if ip == "192.0.2.1" else 0)
        self.assertEqual((said.count("Key sent successfully"), len(together)), (29, 30))
        self.assertGreater(max(together), 5)
        # An answer that says nothing about the password, as of a RADIUS server that is away: the others do not wait for ever
        said, together = self.many(24, lambda _ip: 1)
        self.assertEqual((set(said), len(together), together[:3]), ({"Authorized use only."}, 24, [1, 1, 1]))
        self.assertGreater(max(together), 5)

    def test_equivalent_ipv6_selection_deduplicates_before_fanout(self):
        for action in ("verify", "setup"):
            with self.subTest(action=action):
                result = self.call(action, selected_devices=["2001:0DB8:0:0:0:0:0:20", "2001:db8::20"])
                self.assertTrue(result["success"], result)
                self.assertEqual(result["total"], 1)
                self.assertEqual(self.contacted(), {"cumulus@2001:db8::20"})

    def test_missing_selection_preserves_legacy_all_device_operation(self):
        for action in ("verify", "setup"):
            with self.subTest(action=action):
                result = self.call(action)
                self.assertTrue(result["success"], result)
                self.assertEqual(result["total"], len(self.addresses))
                self.assertEqual({row["ip"] for row in result["results"]}, set(self.addresses))
                self.assertEqual(len(self.contacted()), len(self.addresses))

    def test_legacy_retry_is_canonical_and_scoped_to_requested_devices(self):
        for action in ("verify", "setup"):
            with self.subTest(action=action):
                result = self.call(action, retry_devices=["2001:0DB8::20", "192.0.2.10"])
                self.assertTrue(result["success"], result)
                self.assertEqual(result["total"], 2)
                self.assertEqual(self.contacted(), {"cumulus@2001:db8::20", "cumulus@192.0.2.10"})

    def test_invalid_or_partially_unknown_selection_never_creates_keys_or_contacts_devices(self):
        invalid = ([], None, "192.0.2.10", {}, [10], [True], [""], ["invalid address"],
                   ["2001:xyz::1"], ["fe80::30"], ["192.0.2.99"],
                   ["192.0.2.10", "192.0.2.99"], ["192.0.2.10", "invalid address"])
        for action in ("verify", "setup"):
            for field in ("selected_devices", "retry_devices"):
                for values in invalid:
                    with self.subTest(action=action, field=field, values=values):
                        result = self.call(action, **{field: values})
                        self.assertFalse(result["success"], result)
                        self.assert_no_key_operations(locked=True)

    def test_ambiguous_selection_fields_never_create_keys_or_contact_devices(self):
        for action in ("verify", "setup"):
            with self.subTest(action=action):
                result = self.call(action, selected_devices=["192.0.2.10"], retry_devices=["2001:db8::20"])
                self.assertFalse(result["success"], result)
                self.assertIn("not both", result["error"])
                self.assert_no_key_operations(locked=True)

    def test_inventory_is_reloaded_and_stale_selection_is_rejected(self):
        self.assertTrue(self.call("list-key-devices")["success"])
        self.inventory.write_text("devices:\n  192.0.2.10: SWITCH-V4\n")
        for action in ("verify", "setup"):
            with self.subTest(action=action):
                result = self.call(action, selected_devices=["192.0.2.10", "2001:db8::20"])
                self.assertFalse(result["success"], result)
                self.assertIn("reload the device list", result["error"])
                self.assert_no_key_operations(locked=True)

    def test_inventory_is_read_after_waiting_for_key_lock(self):
        def change_inventory_while_waiting():
            self.inventory.write_text("devices:\n  192.0.2.10: SWITCH-V4\n")

        for action in ("verify", "setup"):
            with self.subTest(action=action):
                self.inventory.write_text("devices:\n  '2001:db8::20': SWITCH-V6\n")
                self.key_lock.side_effect = change_inventory_while_waiting
                result = self.call(action, selected_devices=["2001:db8::20"])
                self.assertFalse(result["success"], result)
                self.assertIn("reload the device list", result["error"])
                self.assert_no_key_operations(locked=True)

    def test_key_failure_still_stops_selected_operations(self):
        self.key_provider.return_value = (None, False, "incomplete key pair")
        for action in ("verify", "setup"):
            with self.subTest(action=action):
                result = self.call(action, selected_devices=["192.0.2.10"])
                self.assertFalse(result["success"], result)
                self.assertIn("incomplete key pair", result["error"])
                self.assertEqual(self.commands, [])
                self.release_lock.assert_not_called()


@unittest.skipUnless(shutil.which("ssh-keygen"), "needs ssh-keygen")
class KeyOfAPersonTests(unittest.TestCase):
    """NFA installed with the account of a person finds the key of that person."""

    def functions(self, **scope):
        names = ("ensure_ssh_key", "validate_ssh_key_pair", "_public_key_identity", "_read_service_file")
        scope.update(_as_service=lambda argv, input_text=None, timeout=10: subprocess.run(
            [shutil.which(Path(argv[0]).name), *argv[1:]], input=input_text or "", capture_output=True, text=True, timeout=timeout))
        exec(compile(ast.Module(body=[node for node in TREE.body if isinstance(node, ast.FunctionDef) and node.name in names],
                                type_ignores=[]), str(SETUP_API), "exec"), scope)
        return scope

    def test_a_key_that_others_can_read_is_named_as_the_reason(self):
        with tempfile.TemporaryDirectory() as folder:
            key = os.path.join(folder, "key")
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
            os.chmod(key, 0o640)
            self.assertEqual(self.functions()["validate_ssh_key_pair"](key),
                             (None, "others can read it, so ssh refuses it: chmod 600 " + key))

    def test_a_new_key_is_closed_under_a_default_access_list(self):
        # Folders for a team have one; ssh-keygen's key is readable by the group there.
        with tempfile.TemporaryDirectory() as home:
            if not shutil.which("setfacl") or subprocess.run(
                    ["setfacl", "-d", "-m", "u::rwX,g::rwX,o::-", home], capture_output=True).returncode:
                self.skipTest("no default access lists here")
            expand = mock.Mock(wraps=os.path, expanduser=lambda path: path.replace("~nfa", home))
            scope = self.functions(os=mock.Mock(path=expand))
            public, made, error = scope["ensure_ssh_key"]("nfa")
            self.assertEqual((public, made, error), (home + "/.ssh/id_ed25519.pub", True, None))
            self.assertEqual(os.stat(home + "/.ssh/id_ed25519").st_mode & 0o777, 0o600)
            self.assertEqual(scope["ensure_ssh_key"]("nfa"), (public, False, None))

    def test_a_passphrase_is_named_as_the_reason(self):
        scope = self.functions()
        with tempfile.TemporaryDirectory() as folder:
            for passphrase in ("", "secret words"):
                key = os.path.join(folder, "key" + str(len(passphrase)))
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-f", key], check=True)
                public, error = scope["validate_ssh_key_pair"](key)
                with self.subTest(passphrase=passphrase):
                    if passphrase:
                        self.assertIsNone(public)
                        self.assertIn("it has a passphrase", error)
                        self.assertIn("ssh-keygen -p -f " + key, error)
                    else:
                        self.assertTrue(public.startswith("ssh-ed25519 "), error)


if __name__ == "__main__":
    unittest.main()
