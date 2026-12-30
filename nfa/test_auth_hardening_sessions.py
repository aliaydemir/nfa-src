#!/usr/bin/env python3
"""Sessions that must not survive a password change.

auth-api.sh swept the target user's sessions only when an admin reset
ANOTHER user's password. There is exactly one admin account, so every change
of the admin password is a self change and the sweep never ran for it: a
session opened earlier with the default password stayed valid for up to
seven days after the operator had changed that password.

The real CGI runs here against a temporary users file and sessions
directory. A stand-in `sudo` on PATH hands the mutation to the real
nfa/auth_users.py helper pointed at that temporary file.
"""

import hashlib
import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlencode


ROOT = Path(__file__).resolve().parents[1]
AUTH_API = ROOT / "html" / "auth-api.sh"
HELPER = ROOT / "nfa" / "auth_users.py"

OLD_PASSWORD = "default-password"
NEW_PASSWORD = "changed-password"


def password_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


class PasswordChangeSessionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        self.users = self.tmp / "users.conf"
        self.lock = self.tmp / "users.conf.lock"
        self.sessions = self.tmp / "sessions"
        self.sessions.mkdir()
        self.users.write_text(
            f"admin:{password_hash(OLD_PASSWORD)}:admin\n"
            f"operator:{password_hash('operator-password')}:operator\n",
            encoding="utf-8",
        )
        self.users.chmod(0o600)
        # The helper refuses a lock that is not 0660 and owned by the ids it
        # is given (BSD temp directories hand new files the directory group).
        self.lock.touch()
        os.chown(self.lock, os.geteuid(), os.getegid())
        self.lock.chmod(0o660)

        source = AUTH_API.read_text(encoding="utf-8")
        for old, new in (
            ('USERS_FILE="/etc/nfa-users.conf"', f'USERS_FILE="{self.users}"'),
            ('USERS_LOCK_FILE="/etc/nfa-users.conf.lock"',
             f'USERS_LOCK_FILE="{self.lock}"'),
            ('NFA_CONFIG_FILE="/etc/nfa.conf"',
             f'NFA_CONFIG_FILE="{self.tmp}/nfa.conf"'),
            ('SESSIONS_DIR="/var/lib/nfa/sessions"',
             f'SESSIONS_DIR="{self.sessions}"'),
        ):
            self.assertIn(old, source)
            source = source.replace(old, new)
        self.cgi = self.tmp / "auth-api.sh"
        self.cgi.write_text(source, encoding="utf-8")

        # `sudo -n /usr/local/libexec/nfa-auth-users.py` -> the real helper
        # logic, as the invoking user, on the temporary users file.
        self.fail_marker = self.tmp / "helper-must-fail"
        helper = self.tmp / "helper.py"
        helper.write_text(
            "import importlib.util, json, os, sys\n"
            f"spec = importlib.util.spec_from_file_location('auth_users', {str(HELPER)!r})\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(module)\n"
            f"if os.path.exists({str(self.fail_marker)!r}):\n"
            "    print(json.dumps({'success': False, 'error': 'injected failure'}))\n"
            "    sys.exit(2)\n"
            "try:\n"
            "    response = module.mutate_users(\n"
            "        json.load(sys.stdin),\n"
            f"        users_path={str(self.users)!r}, lock_path={str(self.lock)!r},\n"
            "        allowed_config_target=None,\n"
            "        owner_uid=os.geteuid(), owner_gid=os.getegid(),\n"
            "        lock_uid=os.geteuid(), lock_gid=os.getegid(),\n"
            "        direct_mount_detector=lambda path: False)\n"
            "except module.AuthUsersError as exc:\n"
            "    print(json.dumps({'success': False, 'error': str(exc)}))\n"
            "    sys.exit(2)\n"
            "print(json.dumps(response))\n",
            encoding="utf-8",
        )
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        sudo = bin_dir / "sudo"
        sudo.write_text(
            "#!/bin/bash\n"
            '[ "$1" = "-n" ] && [ "$2" = "/usr/local/libexec/nfa-auth-users.py" ] '
            "|| { echo \"unexpected sudo call: $*\" >&2; exit 97; }\n"
            f'exec "{sys.executable}" "{helper}"\n',
            encoding="utf-8",
        )
        sudo.chmod(0o755)
        self.path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
        self.counter = 0

    def session(self, user, role, expires_in=3600):
        self.counter += 1
        token = f"{self.counter:064x}"
        (self.sessions / token).write_text(
            f"{int(time.time()) + expires_in}\n{user}\n{role}\n", encoding="utf-8")
        return token

    def alive(self, token):
        return (self.sessions / token).is_file()

    def call(self, action, token=None, disk_full=False, **form):
        body = urlencode(form)
        environment = {
            "PATH": self.path,
            "QUERY_STRING": f"action={action}",
            "REQUEST_METHOD": "POST" if form else "GET",
            "CONTENT_LENGTH": str(len(body)),
        }
        if token:
            environment["HTTP_COOKIE"] = f"nfa_session={token}"
        result = subprocess.run(
            ["bash", str(self.cgi)], env=environment, input=body,
            capture_output=True, text=True, timeout=30, check=False,
            # No file may grow, and a write says so instead of ending the CGI
            restore_signals=not disk_full,
            preexec_fn=(lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))) if disk_full else None,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        headers, payload = result.stdout.split("\n\n", 1)
        return headers, json.loads(payload)

    def authenticated(self, token):
        return self.call("check", token)[1]["authenticated"]

    def admin_hash(self):
        return self.users.read_text(encoding="utf-8").splitlines()[0].split(":")[1]

    def test_a_login_on_a_full_disk_says_so(self):
        # It said "success" beside an empty session, and the page blamed the
        # cookies of the browser.
        login = {"username": "admin", "password": OLD_PASSWORD, "remember": "false"}
        headers, answer = self.call("login", disk_full=True, **login)
        self.assertFalse(answer["success"])
        self.assertIn("disk full", answer["error"])
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual([entry.name for entry in self.sessions.iterdir() if len(entry.name) == 64], [])
        self.assertTrue(self.call("login", **login)[1]["success"])

    def test_self_change_keeps_this_session_and_drops_the_users_other_ones(self):
        current = self.session("admin", "admin")
        opened_with_default_password = self.session("admin", "admin")
        remembered = self.session("admin", "admin", expires_in=7 * 86400)
        operator = self.session("operator", "operator")

        _, response = self.call(
            "change-password", current,
            target_user="admin", new_password=NEW_PASSWORD)

        self.assertIs(response["success"], True, response)
        self.assertEqual(self.admin_hash(), password_hash(NEW_PASSWORD))
        self.assertTrue(self.alive(current))
        self.assertFalse(self.alive(opened_with_default_password))
        self.assertFalse(self.alive(remembered))
        self.assertTrue(self.alive(operator))
        self.assertTrue(self.authenticated(current))
        self.assertFalse(self.authenticated(opened_with_default_password))
        self.assertFalse(self.authenticated(remembered))
        self.assertTrue(self.authenticated(operator))

    def test_admin_reset_of_another_user_drops_all_of_that_users_sessions(self):
        current = self.session("admin", "admin")
        other_admin = self.session("admin", "admin")
        operator_one = self.session("operator", "operator")
        operator_two = self.session("operator", "operator")

        _, response = self.call(
            "change-password", current,
            target_user="operator", new_password=NEW_PASSWORD)

        self.assertIs(response["success"], True, response)
        self.assertFalse(self.alive(operator_one))
        self.assertFalse(self.alive(operator_two))
        self.assertTrue(self.alive(current))
        self.assertTrue(self.alive(other_admin))

    def test_refused_or_failed_change_drops_no_session(self):
        current = self.session("admin", "admin")
        other = self.session("admin", "admin")
        operator = self.session("operator", "operator")
        before = self.admin_hash()

        # Too short: refused before the helper runs.
        _, response = self.call(
            "change-password", current, target_user="admin", new_password="short")
        self.assertIs(response["success"], False)
        # Helper failure (e.g. a legacy direct-file mount that cannot be
        # replaced atomically): the old password still works, so the other
        # sessions are still legitimate.
        self.fail_marker.touch()
        _, response = self.call(
            "change-password", current,
            target_user="admin", new_password=NEW_PASSWORD)
        self.assertIs(response["success"], False)
        # Only an admin may change passwords at all.
        self.fail_marker.unlink()
        _, response = self.call(
            "change-password", operator,
            target_user="admin", new_password=NEW_PASSWORD)
        self.assertIs(response["success"], False)

        self.assertEqual(self.admin_hash(), before)
        for token in (current, other, operator):
            self.assertTrue(self.alive(token))

    @unittest.skipUnless(shutil.which("flock"), "the check needs util-linux flock")
    def test_an_operator_changes_the_own_password_with_the_current_one(self):
        current = self.session("operator", "operator")
        elsewhere = self.session("operator", "operator")
        admin = self.session("admin", "admin")
        before = self.users.read_text(encoding="utf-8")
        for form, error in (
                ({"current_password": "guess", "new_password": NEW_PASSWORD}, "The current password is wrong"),
                ({"new_password": NEW_PASSWORD}, "The current password is wrong"),
                ({"current_password": "operator-password", "new_password": "short"}, "Password must be at least 6 characters")):
            _, response = self.call("change-own-password", current, **form)
            self.assertEqual(response, {"success": False, "error": error})
        self.assertEqual(self.users.read_text(encoding="utf-8"), before)
        self.assertTrue(self.alive(elsewhere))

        # Whoever the request names, it is the password of the own account
        _, response = self.call("change-own-password", current, target_user="admin",
                                current_password="operator-password", new_password=NEW_PASSWORD)
        self.assertIs(response["success"], True, response)
        self.assertEqual(self.users.read_text(encoding="utf-8"),
                         before.replace(password_hash("operator-password"), password_hash(NEW_PASSWORD)))
        self.assertEqual([self.alive(token) for token in (current, elsewhere, admin)], [True, False, True])
        self.assertFalse(self.call("change-own-password", current_password="x", new_password=NEW_PASSWORD)[1]["success"])

    @unittest.skipUnless(shutil.which("flock"), "login needs util-linux flock")
    def test_login_with_the_old_password_does_not_outlive_the_change(self):
        def login(password):
            headers, response = self.call(
                "login", username="admin", password=password, remember="true")
            if not response["success"]:
                return None
            cookie = next(
                line for line in headers.splitlines()
                if line.startswith("Set-Cookie: nfa_session_"))
            return cookie.split("=", 1)[1].split(";", 1)[0]

        earlier = login(OLD_PASSWORD)
        current = login(OLD_PASSWORD)
        self.assertTrue(earlier and current and earlier != current)
        self.assertTrue(self.authenticated(earlier))

        _, response = self.call(
            "change-password", current,
            target_user="admin", new_password=NEW_PASSWORD)

        self.assertIs(response["success"], True, response)
        self.assertFalse(self.authenticated(earlier))
        self.assertTrue(self.authenticated(current))
        self.assertIsNone(login(OLD_PASSWORD))
        self.assertTrue(login(NEW_PASSWORD))

    @unittest.skipUnless(shutil.which("flock"), "login needs util-linux flock")
    def test_a_name_in_another_spelling_signs_nobody_in(self):
        """awk reads escapes in a -v value. The session kept the spelling, and neither a new password nor the
        deletion of the account found it."""
        for name in ("operator\\", "op\\145rator", "op\\x65rator", "\\operator", "operator ", " operator", "Operator",
                     "operator:", "", "\\", "op.rator", "o*"):
            self.assertFalse(self.call("login", username=name, password="operator-password")[1]["success"], repr(name))
        self.assertEqual(list(self.sessions.glob("*[0-9a-f]")), [])
        self.assertTrue(self.call("login", username="operator", password="operator-password")[1]["success"])

    @unittest.skipUnless(shutil.which("flock"), "login needs util-linux flock")
    def test_names_that_awk_takes_for_the_same_number(self):
        with self.users.open("a", encoding="utf-8") as handle:
            handle.write(f"infinity:{password_hash('one')}:operator\nnan:{password_hash('two')}:operator\n")
        for name, password in (("inf", "one"), ("INFINITY", "one"), ("NaN", "two")):
            self.assertFalse(self.call("login", username=name, password=password)[1]["success"], name)
        self.assertTrue(self.call("login", username="infinity", password="one")[1]["success"])


if __name__ == "__main__":
    unittest.main()
