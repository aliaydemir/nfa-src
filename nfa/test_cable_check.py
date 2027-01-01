#!/usr/bin/env python3
"""Cable Check: the login page's entry without a password.

People who do cabling work need five views (LLDP, Cabling Matrix, Link
Flap, BER and Hardware) and nothing else of NFA. The button under
Sign In opens a session for them without a user name: role "cable", which no
account has. Whoever can reach the login page can open one, so what that
session reaches is the contract, and it is checked from the server's side:

  - the session itself: auth-api.sh is run as the CGI it is;
  - every CGI the site file routes to is run with such a session, and all
    but the two the views call refuse it;
  - the session gate (auth-guard.sh run directly, as the auth_request
    subrequest runs it) lets it read the files the five pages load and no
    other file, however the path is spelled;
  - CABLE_CHECK=false in /etc/nfa.conf closes the entry and the sessions that
    are open, and survives an update, a backup and the Setup page;
  - nginx, opt-in like the other socket tests: the real site file in front
    of the real scripts.
"""

import fcntl
import hashlib
import http.client
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from test_auth_hardening_nginx import (
    GATE_URI, FastCgiStandIn, SiteFile, directive, free_port, render_site,
)


ROOT = Path(__file__).resolve().parents[1]
HTML_DIR = ROOT / "html"
NGINX_SITE = ROOT / "etc" / "nginx" / "sites-available" / "nfa"
AUTH_GUARD = HTML_DIR / "auth-guard.sh"
AUTH_API = HTML_DIR / "auth-api.sh"
SETUP_API = HTML_DIR / "setup-api.sh"
SETUP_HTML = HTML_DIR / "setup.html"
INSTALL_SH = ROOT / "install.sh"
NFA_CONFIG = ROOT / "bin" / "nfa-config"
README = ROOT / "README.md"

TOKEN = "ab" * 32
CABLE_USER = "cable-check@guest"
CABLE_COOKIE = f"nfa_session={TOKEN}"

# Matrix and Results share LLDP data. The extra page adds only static assets.
MATRIX_FILES = ("matrix.html", "wiring-report.js", "cabling-matrix.js",
                "cabling-matrix.css", "cabling-quality.js")

# What a Cable Check session may read behind the session gate.
CABLE_FILES = (
    "/monitor-results/link-flap-analysis.html",
    "/monitor-results/ber-analysis.html",
    "/monitor-results/hardware-analysis.html",
    "/monitor-results/active-p2p.json",
    "/monitor-results/transceiver_inventory.json",
    "/monitor-results/.nfa-stale",
    "/monitor-results/.nfa-current.json",
    "/monitor-results/ber-history/leaf-01.json",
)
# The CGIs that accept it, and what each is asked for by the views.
CABLE_CGIS = {"trigger-lldp.sh", "inventory-api.sh"}
# Not behind a session at all: the documented public exports, and the two
# scripts that are the session check themselves.
OPEN_CGIS = {"export-api.sh", "lldp-export-api.sh", "ai-export-api.sh"}
SESSION_SCRIPTS = {"auth-api.sh", "auth-guard.sh"}

GUARD_SWAPS = (
    ('NFA_GUARD_SESSIONS_DIR="/var/lib/nfa/sessions"', 'NFA_GUARD_SESSIONS_DIR="{state}/sessions"'),
    ('NFA_GUARD_CONFIG_FILE="/etc/nfa.conf"', 'NFA_GUARD_CONFIG_FILE="{state}/nfa.conf"'),
    ('NFA_GUARD_CONFIG_LOCK="/etc/nfa.conf.lock"', 'NFA_GUARD_CONFIG_LOCK="{state}/nfa.conf.lock"'),
)
API_SWAPS = (
    ('USERS_FILE="/etc/nfa-users.conf"', 'USERS_FILE="{state}/users.conf"'),
    ('USERS_LOCK_FILE="/etc/nfa-users.conf.lock"', 'USERS_LOCK_FILE="{state}/users.conf.lock"'),
    ('NFA_CONFIG_FILE="/etc/nfa.conf"', 'NFA_CONFIG_FILE="{state}/nfa.conf"'),
    ('NFA_CONFIG_LOCK="/etc/nfa.conf.lock"', 'NFA_CONFIG_LOCK="{state}/nfa.conf.lock"'),
    ('SESSIONS_DIR="/var/lib/nfa/sessions"', 'SESSIONS_DIR="{state}/sessions"'),
)


def rendered(source_path, swaps, state):
    """A script with its fixed paths pointed at a temporary state directory."""
    text = source_path.read_text(encoding="utf-8")
    for old, new in swaps:
        assert old in text, old
        text = text.replace(old, new.format(state=state))
    return text


def routed_scripts():
    """Every script the site file hands to fcgiwrap."""
    return set(re.findall(
        r"fastcgi_param SCRIPT_FILENAME /var/www/html/([A-Za-z0-9_.-]+);",
        NGINX_SITE.read_text(encoding="utf-8")))


class StateDirectory(unittest.TestCase):
    """A sessions directory, a configuration file and the two scripts."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve()
        self.sessions = self.state / "sessions"
        self.sessions.mkdir()
        self.conf = self.state / "nfa.conf"
        self.conf.write_text("NFA_HOSTNAME=lab\n", encoding="utf-8")
        self.web = self.state / "web"
        self.web.mkdir()
        self.guard = self.web / "auth-guard.sh"
        self.guard.write_text(rendered(AUTH_GUARD, GUARD_SWAPS, self.state), encoding="utf-8")
        self.api = self.web / "auth-api.sh"
        self.api.write_text(rendered(AUTH_API, API_SWAPS, self.state), encoding="utf-8")
        (self.state / "users.conf").write_text(
            "admin:" + "0" * 64 + ":admin\noperator:" + "1" * 64 + ":operator\n", encoding="utf-8")
        (self.state / "users.conf.lock").touch()

    def session(self, role="cable", user=None, expires_in=3600, token=TOKEN):
        user = user or (CABLE_USER if role == "cable" else role)
        path = self.sessions / token
        path.write_text(f"{int(time.time()) + expires_in}\n{user}\n{role}\n", encoding="utf-8")
        return path

    def configure(self, text):
        self.conf.write_text(text, encoding="utf-8")

    def run_script(self, script, cookie=CABLE_COOKIE, body="", **environment):
        # A clean environment: a developer shell must not leak NFA_AUTH_ROLE.
        env = {"PATH": os.environ["PATH"]}
        if cookie is not None:
            env["HTTP_COOKIE"] = cookie
        env.update(environment)
        result = subprocess.run(
            ["bash", str(script)], env=env, input=body, capture_output=True,
            text=True, timeout=60, check=False)
        return result.stdout

    def auth(self, action, cookie=CABLE_COOKIE, method="GET", **environment):
        output = self.run_script(
            self.api, cookie, QUERY_STRING=f"action={action}", REQUEST_METHOD=method,
            CONTENT_LENGTH="0", **environment)
        headers, payload = output.split("\n\n", 1)
        return headers, json.loads(payload)


# ── the session ─────────────────────────────────────────────────────────────

class UnreadableUsersTests(StateDirectory):
    @unittest.skipIf(os.geteuid() == 0, "root reads a file of mode 000")
    def test_a_list_of_users_that_cannot_be_read_is_no_wrong_password(self):
        """After a restore by hand, or a chown over /etc: "Invalid username or password", for the right ones."""
        body = "username=admin&password=right&remember=false"
        login = lambda: json.loads(self.run_script(self.api, None, body=body, QUERY_STRING="action=login", REQUEST_METHOD="POST", CONTENT_LENGTH=str(len(body))).split("\n\n", 1)[1])
        self.assertEqual(login()["error"], "Invalid username or password")
        users = self.state / "users.conf"
        users.chmod(0)
        self.addCleanup(users.chmod, 0o600)
        self.assertEqual(login(), {"success": False, "error": "The server cannot read its list of users (/etc/nfa-users.conf). No password was checked."})


    def test_a_list_that_was_edited_on_windows(self):
        body = "username=admin&password=right&remember=false"
        (self.state / "users.conf").write_bytes(b"admin:" + hashlib.sha256(b"right").hexdigest().encode() + b":admin\r\n")
        answer = self.run_script(self.api, None, body=body, QUERY_STRING="action=login", REQUEST_METHOD="POST", CONTENT_LENGTH=str(len(body)))
        self.assertEqual(json.loads(answer.split("\n\n", 1)[1])["role"], "admin")
        self.assertEqual({path.read_text().splitlines()[2] for path in self.sessions.iterdir() if path.is_file() and len(path.read_bytes().splitlines()) == 3}, {"admin"})
        # The next request found another role in the list, and ended the session: back to the login page, for ever
        cookie = re.search(r"^Set-Cookie: ([^;]+)", answer, re.M)[1]
        for _ in range(2):
            check = self.auth("check", cookie=cookie)[1]
            self.assertEqual((check["authenticated"], check["role"]), (True, "admin"))
        self.assertEqual(self.auth("list-users", cookie=cookie)[1], {"success": True, "users": [{"username": "admin", "role": "admin"}]})

    def test_the_list_marks_the_two_accounts_that_still_have_the_password_they_came_with(self):
        def users(**passwords):
            (self.state / "users.conf").write_text("".join(
                f"{name}:{hashlib.sha256(password.encode()).hexdigest()}:{'admin' if name == 'admin' else 'operator'}\n"
                for name, password in passwords.items()), encoding="utf-8")
            self.session("admin", token="ab" * 32)
            answer = self.auth("list-users", cookie=CABLE_COOKIE.split("=")[0] + "=" + "ab" * 32)[1]
            return [user["username"] for user in answer["users"] if user.get("shipped_password")]

        self.assertEqual(users(admin="admin", operator="operator", noc="noc"), ["admin", "operator"])
        self.assertEqual(users(admin="Admin", operator="operator"), ["operator"])
        self.assertEqual(users(admin="operator", operator="admin"), [])


class CableSessionTests(StateDirectory):
    def open(self, **environment):
        headers, answer = self.auth("cable", cookie=None, method="POST", **environment)
        self.assertEqual(answer, {"success": True, "role": "cable"}, headers)
        cookies = [line for line in headers.splitlines() if line.startswith("Set-Cookie:")]
        self.assertEqual(len(cookies), 1, headers)
        name, token = cookies[0].split(": ", 1)[1].split(";", 1)[0].split("=", 1)
        return cookies[0], name, token

    def test_the_button_opens_a_session_without_a_user_name_or_password(self):
        before = int(time.time())
        cookie, name, token = self.open()
        self.assertRegex(name, r"^nfa_session_[a-f0-9]{8}$")
        self.assertRegex(token, r"^[a-f0-9]{64}$")
        expiry, user, role = (self.sessions / token).read_text(encoding="utf-8").splitlines()
        self.assertEqual((user, role), (CABLE_USER, "cable"))
        # Twelve hours, so that a click gives a working day (see below).
        self.assertAlmostEqual(int(expiry), before + 12 * 3600, delta=30)
        # Kept like a login without "Remember me", and never readable by a script.
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn("Max-Age", cookie)
        self.assertNotIn("Secure", cookie)
        _, check = self.auth("check", cookie=f"{name}={token}")
        self.assertEqual(
            check, {"authenticated": True, "username": CABLE_USER, "role": "cable",
                    "nfa_hostname": "lab", "cable_check": True})

    def test_over_tls_its_cookie_is_secure_like_the_cookie_of_a_login(self):
        cookie, _, _ = self.open(HTTPS="on")
        self.assertIn("; Secure;", cookie)

    def test_it_is_opened_by_a_post_only(self):
        # A link or an image on another page must not hand a browser a session.
        headers, answer = self.auth("cable", cookie=None, method="GET")
        self.assertIs(answer["success"], False)
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(list(self.sessions.iterdir()), [])

    def test_everybody_gets_the_same_session_so_asking_fills_no_disk(self):
        tokens = {self.open()[2] for _ in range(8)}
        self.assertEqual(len(tokens), 1)
        files = sorted(path.name for path in self.sessions.iterdir())
        self.assertEqual(files, sorted([".cable-token", ".cookie-id", tokens.pop()]))

    def test_a_new_one_is_opened_once_less_than_eight_hours_are_left(self):
        _, _, first = self.open()
        path = self.sessions / first
        lines = path.read_text(encoding="utf-8").splitlines()

        def remaining(seconds):
            path.write_text("\n".join([str(int(time.time()) + seconds)] + lines[1:]) + "\n",
                            encoding="utf-8")

        remaining(8 * 3600 + 120)
        self.assertEqual(self.open()[2], first)
        remaining(8 * 3600 - 120)
        second = self.open()[2]
        self.assertNotEqual(second, first)
        # The earlier one runs out by itself: who holds it is not thrown out.
        self.assertTrue(path.is_file())
        self.assertEqual(self.open()[2], second)

    def test_a_name_that_points_at_no_cable_session_is_not_handed_out(self):
        # An expired or removed session, the session of an account, rubbish.
        admin = "cd" * 32
        self.session("admin", token=admin)
        for content in ("ef" * 32, admin, "../" + admin, "", "x" * 64):
            with self.subTest(content=content):
                (self.sessions / ".cable-token").write_text(content + "\n", encoding="utf-8")
                token = self.open()[2]
                self.assertNotIn(token, ("ef" * 32, admin))
                self.assertEqual(
                    (self.sessions / token).read_text(encoding="utf-8").splitlines()[1:],
                    [CABLE_USER, "cable"])

    def test_leaving_takes_the_cookie_of_this_browser_not_the_session_of_the_others(self):
        _, name, token = self.open()
        headers, answer = self.auth("logout", cookie=f"{name}={token}", method="POST")
        self.assertEqual(answer, {"success": True})
        self.assertIn(f"Set-Cookie: {name}=; Path=/; HttpOnly; Max-Age=0", headers)
        self.assertTrue((self.sessions / token).is_file())
        # The session of an account is ended by its logout, as before.
        account = "cd" * 32
        self.session("operator", token=account)
        self.auth("logout", cookie=f"{name}={account}", method="POST")
        self.assertFalse((self.sessions / account).exists())

    def test_it_manages_no_users(self):
        self.session()
        users = (self.state / "users.conf").read_text(encoding="utf-8")
        for action in ("list-users", "create-user", "delete-user", "change-password", "change-own-password"):
            with self.subTest(action=action):
                _, answer = self.auth(action, method="POST")
                self.assertEqual(answer, {"success": False, "error": "Permission denied"})
        self.assertEqual((self.state / "users.conf").read_text(encoding="utf-8"), users)

    def test_no_account_can_carry_its_name(self):
        source = AUTH_API.read_text(encoding="utf-8")
        self.assertIn(f'CABLE_USER="{CABLE_USER}"', source)
        pattern = re.search(r"grep -qE '(\^\[a-zA-Z\][^']+)'", source).group(1)
        self.assertIsNone(re.match(pattern, CABLE_USER))
        self.assertIsNotNone(re.match(pattern, "cable-check"))

    def test_switched_off_there_is_no_entry_and_the_open_sessions_end(self):
        _, name, token = self.open()
        cookie = f"{name}={token}"
        self.configure("NFA_HOSTNAME=lab\nCABLE_CHECK=false\n")
        _, check = self.auth("check", cookie=cookie)
        self.assertEqual(check, {"authenticated": False, "cable_check": False})
        headers, answer = self.auth("cable", cookie=None, method="POST")
        self.assertEqual(
            answer, {"success": False, "error": "Cable Check is switched off on this NFA"})
        self.assertNotIn("Set-Cookie", headers)
        # The login page reads the switch from the check it makes anyway.
        _, check = self.auth("check", cookie=None)
        self.assertEqual(check, {"authenticated": False, "cable_check": False})
        # Accounts are not touched by it.
        account = "cd" * 32
        self.session("operator", token=account)
        _, check = self.auth("check", cookie=f"{name}={account}")
        self.assertEqual((check["authenticated"], check["role"]), (True, "operator"))
        # Switched on again, the session that was left to expire counts again.
        self.configure("NFA_HOSTNAME=lab\nCABLE_CHECK=true\n")
        _, check = self.auth("check", cookie=cookie)
        self.assertEqual((check["authenticated"], check["role"]), (True, "cable"))

    def test_without_a_session_the_check_says_that_cable_check_is_on(self):
        _, check = self.auth("check", cookie=None)
        self.assertEqual(check, {"authenticated": False, "cable_check": True})


# ── the switch, as both scripts read it ─────────────────────────────────────

class CableSwitchTests(StateDirectory):
    OFF = (
        "CABLE_CHECK=false\n", 'CABLE_CHECK="false"\n', "CABLE_CHECK='false'\n",
        "CABLE_CHECK=FALSE\n", "CABLE_CHECK=off\n", "CABLE_CHECK=no\n", "CABLE_CHECK=0\n",
        "CABLE_CHECK=n\n", "CABLE_CHECK=false\r\n", "CABLE_CHECK= false \n",
        # One line that says off among several
        "CABLE_CHECK=true\nCABLE_CHECK=false\n", "CABLE_CHECK=false\nCABLE_CHECK=true\n",
        "NFA_HOSTNAME=lab\nCABLE_CHECK=false\nSKIP_ALERTS=false\n",
        # Setup reads the key without the blanks around it and shows the switch as off
        " CABLE_CHECK=false\n", "CABLE_CHECK = false\n",
        # What does not say on is off
        "CABLE_CHECK=false # ticket 4711\n", "CABLE_CHECK=false;\n", "CABLE_CHECK=maybe\n", "export CABLE_CHECK=no\n",
    )
    ON = (
        "", "NFA_HOSTNAME=lab\n", "CABLE_CHECK=true\n", 'CABLE_CHECK="true"\n',
        "CABLE_CHECK=on\n", "CABLE_CHECK=\n", "CABLE_CHECK=yes # for the cabling team\n",
        # Not this key
        "#CABLE_CHECK=false\n", "XCABLE_CHECK=false\n", "CABLE_CHECK_X=false\n",
        "SKIP_ALERTS=false\n", "NOT CABLE_CHECK=false\n",
    )

    def setUp(self):
        super().setUp()
        self.session()
        self.caller = self.web / "caller.sh"
        self.caller.write_text(
            '#!/bin/bash\nsource "$(dirname "$0")/auth-guard.sh"\n'
            'require_auth_or_cable\necho "passed:$NFA_AUTH_ROLE"\n', encoding="utf-8")

    def guard_says_on(self):
        return self.run_script(self.caller) == "passed:cable\n"

    def api_says_on(self):
        _, check = self.auth("check")
        self.assertEqual(check["authenticated"], check["cable_check"])
        return check["cable_check"]

    def test_both_scripts_read_the_switch_alike(self):
        for expected, contents in ((False, self.OFF), (True, self.ON)):
            for content in contents:
                with self.subTest(content=content):
                    self.configure(content)
                    self.assertIs(self.guard_says_on(), expected)
                    self.assertIs(self.api_says_on(), expected)

    def test_without_a_configuration_file_cable_check_is_on(self):
        self.conf.unlink()
        self.assertTrue(self.guard_says_on())
        self.assertTrue(self.api_says_on())

    @unittest.skipIf(os.geteuid() == 0, "root reads a file of mode 000")
    def test_a_configuration_that_cannot_be_read_counts_as_off(self):
        self.configure("CABLE_CHECK=true\n")
        self.conf.chmod(0)
        self.addCleanup(self.conf.chmod, 0o600)
        self.assertFalse(self.guard_says_on())
        self.assertFalse(self.api_says_on())

    def test_the_switch_is_read_under_the_lock_of_the_configuration(self):
        # The Docker image writes a bind-mounted file in place, under this lock.
        for path in (AUTH_GUARD, AUTH_API):
            source = path.read_text(encoding="utf-8")
            with self.subTest(script=path.name):
                self.assertRegex(source, r'flock -s -w 1 "\$NFA(?:_GUARD)?_CONFIG_LOCK" awk -F= (?:-v key="\$1" )?"\$program"')
        (self.state / "nfa.conf.lock").touch()
        self.configure("CABLE_CHECK=false\n")
        self.assertFalse(self.guard_says_on())
        self.assertFalse(self.api_says_on())


# ── the guard, as the CGIs use it ───────────────────────────────────────────

class GuardFunctionTests(StateDirectory):
    def call(self, function, cookie=CABLE_COOKIE):
        caller = self.web / "caller.sh"
        caller.write_text(
            '#!/bin/bash\nsource "$(dirname "$0")/auth-guard.sh"\n'
            f'{function}\necho "passed:$NFA_AUTH_USER:$NFA_AUTH_ROLE"\n', encoding="utf-8")
        return self.run_script(caller, cookie)

    def test_a_cable_session_passes_only_where_it_is_named(self):
        self.session()
        for function in ("require_auth", "require_admin"):
            with self.subTest(function=function):
                output = self.call(function)
                self.assertTrue(output.startswith("Status: 403\n"), output)
                self.assertNotIn("passed", output)
                self.assertIs(json.loads(output.split("\n\n", 1)[1])["success"], False)
        self.assertEqual(self.call("require_auth_or_cable"), f"passed:{CABLE_USER}:cable\n")

    def test_switched_off_it_is_no_session(self):
        self.session()
        self.configure("CABLE_CHECK=false\n")
        output = self.call("require_auth_or_cable")
        self.assertTrue(output.startswith("Status: 401\n"), output)
        self.assertNotIn("passed", output)

    def test_accounts_pass_as_they_did(self):
        for role, passes in (("admin", ("require_auth", "require_admin", "require_auth_or_cable")),
                             ("operator", ("require_auth", "require_auth_or_cable"))):
            self.session(role)
            for function in ("require_auth", "require_admin", "require_auth_or_cable"):
                with self.subTest(role=role, function=function):
                    output = self.call(function)
                    if function in passes:
                        self.assertEqual(output, f"passed:{role}:{role}\n")
                    else:
                        self.assertTrue(output.startswith("Status: 403\n"), output)
            # The switch is about Cable Check: off, accounts are what they were.
            self.configure("CABLE_CHECK=false\n")
            self.assertEqual(self.call("require_auth_or_cable"), f"passed:{role}:{role}\n")
            self.configure("")

    def test_no_session_and_an_expired_cable_session_get_401(self):
        for function in ("require_auth", "require_admin", "require_auth_or_cable"):
            with self.subTest(function=function, session="none"):
                self.assertTrue(self.call(function, cookie=None).startswith("Status: 401\n"))
        path = self.session(expires_in=-5)
        output = self.call("require_auth_or_cable")
        self.assertTrue(output.startswith("Status: 401\n"), output)
        self.assertFalse(path.exists())

    def test_a_script_started_by_a_cgi_does_not_widen_it(self):
        # auth-guard.sh exports the role; a child that sources the guard again
        # takes it from there and must refuse it the same way.
        self.session()
        child = self.web / "child.sh"
        child.write_text(
            '#!/bin/bash\nsource "$(dirname "$0")/auth-guard.sh"\nrequire_auth\necho child-passed\n',
            encoding="utf-8")
        parent = self.web / "parent.sh"
        parent.write_text(
            '#!/bin/bash\nsource "$(dirname "$0")/auth-guard.sh"\nrequire_auth_or_cable\n'
            'unset HTTP_COOKIE\nbash "$(dirname "$0")/child.sh"\n', encoding="utf-8")
        output = self.run_script(parent)
        self.assertTrue(output.startswith("Status: 403\n"), output)
        self.assertNotIn("child-passed", output)


# ── every CGI of the site ───────────────────────────────────────────────────

class EveryCgiTests(StateDirectory):
    # Where a script takes an operator for some action, that action is asked
    # for: the refusal then comes from require_auth, not from require_admin.
    QUERIES = {
        "fabric-api.sh": "action=list-devices",
        "search-api.sh": "action=status",
        "bmc-api.sh": "action=results",
        "tracking-api.sh": "action=status",
        "assets-api.sh": "action=snapshot",
        "inventory-api.sh": "action=upload",
    }

    def setUp(self):
        super().setUp()
        self.session()
        for script in HTML_DIR.glob("*.sh"):
            if script.name not in ("auth-guard.sh", "auth-api.sh"):
                shutil.copy(script, self.web / script.name)

    def cgi(self, name, query="", method="GET", **environment):
        return self.run_script(
            self.web / name, QUERY_STRING=query, REQUEST_METHOD=method,
            CONTENT_LENGTH="0", **environment)

    def test_the_site_routes_to_no_script_this_test_does_not_know(self):
        # A new CGI has to be put on one side or the other.
        guarded = {
            script.name for script in HTML_DIR.glob("*.sh")
            if re.search(r"(?m)^\s*(?:source\s|AUTH_GUARD=).*auth-guard\.sh",
                         script.read_text(encoding="utf-8", errors="replace"))
        }
        routed = routed_scripts()
        self.assertEqual(routed - guarded, OPEN_CGIS | SESSION_SCRIPTS)
        self.assertLessEqual(CABLE_CGIS, routed & guarded)
        self.assertGreaterEqual(len(routed & guarded), 20)

    def test_a_cable_session_is_refused_by_every_cgi_but_the_two_its_views_call(self):
        refused = sorted(routed_scripts() - OPEN_CGIS - SESSION_SCRIPTS - {"trigger-lldp.sh"})
        self.assertIn("inventory-api.sh", refused)
        self.assertIn("setup-api.sh", refused)
        self.assertIn("admin-page.sh", refused)
        for name in refused:
            with self.subTest(cgi=name):
                output = self.cgi(name, self.QUERIES.get(name, "action=status"),
                                  NFA_ADMIN_PAGE="/setup.html")
                self.assertTrue(output.startswith("Status: 403\n"), output[:300])
                self.assertIs(json.loads(output.split("\n\n", 1)[1])["success"], False)

    def test_only_those_two_scripts_name_the_cable_session(self):
        callers = {
            script.name for script in HTML_DIR.glob("*.sh")
            if "require_auth_or_cable" in script.read_text(encoding="utf-8", errors="replace")
        }
        self.assertEqual(callers, CABLE_CGIS | {"auth-guard.sh"})

    def test_the_console_bridge_takes_an_admin_session_only(self):
        source = (ROOT / "nfa" / "console-pty.py").read_text(encoding="utf-8")
        self.assertIn('return (lines[2] == "admin", lines[1], lines[2])', source)

    def test_the_lldp_check_can_be_started_and_followed(self):
        jobs = self.state / "lldp-jobs"
        output = self.cgi("trigger-lldp.sh", method="POST", NFA_LLDP_JOB_DIR=str(jobs))
        headers, payload = output.split("\n\n", 1)
        self.assertNotIn("Status:", headers)
        answer = json.loads(payload)
        self.assertEqual(answer["status"], "started")
        self.assertTrue((jobs / f"{answer['token']}.request").is_file())
        followed = self.cgi("trigger-lldp.sh", f"token={answer['token']}", NFA_LLDP_JOB_DIR=str(jobs))
        self.assertEqual(json.loads(followed.split("\n\n", 1)[1])["status"], "queued")
        # Switched off, it starts nothing.
        self.configure("CABLE_CHECK=false\n")
        before = sorted(path.name for path in jobs.iterdir())
        output = self.cgi("trigger-lldp.sh", method="POST", NFA_LLDP_JOB_DIR=str(jobs))
        self.assertTrue(output.startswith("Status: 401\n"), output)
        self.assertEqual(sorted(path.name for path in jobs.iterdir()), before)

    def test_of_the_inventory_it_gets_the_cabling_design_and_the_rack_positions(self):
        source = (HTML_DIR / "inventory-api.sh").read_text(encoding="utf-8")
        head = source.split('echo "Content-Type: application/json"', 1)[0]
        guard = self.web / "inventory-guard.sh"
        guard.write_text(
            head.replace('source "$(dirname "$0")/auth-guard.sh"',
                         f'source "{self.guard}"') + '\necho "passed:$ACTION:$KIND"\n',
            encoding="utf-8")
        self.assertIn(f'source "{self.guard}"', guard.read_text(encoding="utf-8"))
        if not self.grep_reads_perl():
            self.skipTest("the script parses its query with grep -P")
        for query, passes in (
                ("action=device-locations", True),
                ("action=active-design&kind=p2p", True),
                ("action=active-design", True),  # no kind is the cabling design
                ("action=active-design&kind=ipam", False),
                ("action=active-design&kind=locations", False),
                ("action=active-design&kind=p2p&kind=ipam", True),  # the first is the one served
                ("action=active-design&kind=ipam&kind=p2p", False),
                ("action=upload", False), ("action=activate&kind=p2p", False),
                ("action=versions", False), ("", False),
                ("action=upload&action=active-design", False),
        ):
            with self.subTest(query=query):
                output = self.run_script(guard, QUERY_STRING=query, REQUEST_METHOD="GET")
                if passes:
                    self.assertTrue(output.startswith("passed:"), output[:200])
                    # What was let through is what the handlers are given.
                    self.assertIn(output.strip().split(":")[2], ("", "p2p"))
                else:
                    self.assertTrue(output.startswith("Status: 403\n"), output[:200])
        # An operator still reads every design, as before.
        self.session("operator")
        output = self.run_script(guard, QUERY_STRING="action=active-design&kind=ipam",
                                 REQUEST_METHOD="GET")
        self.assertEqual(output, "passed:active-design:ipam\n")

    @staticmethod
    def grep_reads_perl():
        probe = subprocess.run(["grep", "-oP", r"a=\Kb"], input="a=b", capture_output=True,
                               text=True, check=False)
        return probe.stdout.strip() == "b"

    def test_the_kind_that_is_checked_is_the_kind_that_is_served(self):
        source = (HTML_DIR / "inventory-api.sh").read_text(encoding="utf-8")
        # Parsed once, before the guard, and handed to the handlers as it is.
        self.assertEqual(len(re.findall(r"(?m)^KIND=", source)), 1)
        self.assertLess(source.index("KIND=$(echo"), source.index("require_auth_or_cable"))
        self.assertIn("export ACTION KIND ", source)
        self.assertIn("KIND = os.environ.get('KIND', '')", source)
        self.assertIn("kind = KIND or 'p2p'", source)


# ── the session gate ────────────────────────────────────────────────────────

class CableGateTests(StateDirectory):
    REFUSED = (
        # Other reports, the listings and the other two trees
        "/monitor-results/", "/monitor-results/bgp-analysis.html",
        "/monitor-results/log-analysis.html", "/monitor-results/optical-analysis.html",
        "/monitor-results/config-drift-analysis.html", "/monitor-results/fabric-check-analysis.html",
        "/monitor-results/active-ipam.json", "/monitor-results/active-locations.json",
        "/monitor-results/export/ber.json", "/monitor-results/transceiver-export.json",
        "/monitor-results/summary/ber-summary.json", "/monitor-results/hardware_history.json",
        "/monitor-results/.analysis-state/ber.status", "/monitor-results/ber-history/",
        "/configs/", "/configs/leaf-01.txt", "/hstr/", "/hstr/Problems-1.ini",
        # A listed name reached another way: nginx would resolve these
        "/monitor-results/../monitor-results/ber-analysis.html",
        "/monitor-results/./ber-analysis.html", "/monitor-results//ber-analysis.html",
        "//monitor-results/ber-analysis.html", "/monitor-results/%62er-analysis.html",
        "/monitor-results/ber-analysis.html/", "/monitor-results/ber-analysis.html/../bgp-analysis.html",
        "/monitor-results/ber-analysis.html%2f..%2fbgp-analysis.html",
        "/monitor-results/ber-history/../bgp-analysis.html",
        "/monitor-results/ber-history/..%2fbgp-analysis.html",
        "/monitor-results/ber-history/leaf-01/more.json", "/monitor-results/ber-history/.json",
        "/monitor-results/ber-history/leaf-01.json.bak", "/monitor-results/ber-history/leaf 01.json",
        "/MONITOR-RESULTS/ber-analysis.html", "/monitor-results/BER-ANALYSIS.HTML",
        "/monitor-results/ber-analysis.html;x", "/monitor-results/ber-analysis.htmlx",
        "http://other.test/monitor-results/ber-analysis.html", "monitor-results/ber-analysis.html",
        "", "/", "?/monitor-results/ber-analysis.html",
        "/configs/x?/monitor-results/ber-analysis.html",
    )

    def gate(self, uri, cookie=CABLE_COOKIE):
        environment = {} if uri is None else {"NFA_GATE_URI": uri}
        return self.run_script(self.guard, cookie, **environment)

    def test_a_cable_session_reads_the_files_of_its_five_views(self):
        self.session()
        for uri in CABLE_FILES + (
                "/monitor-results/ber-history/Spine_01.rack(2).json",
                # The pages ask past the cache
                "/monitor-results/.nfa-stale?_=1796758387482",
                "/monitor-results/ber-analysis.html?view=x&y=/configs/",
        ):
            with self.subTest(uri=uri):
                self.assertEqual(self.gate(uri), "Status: 204 No Content\n\n")

    def test_and_no_other_file_however_the_path_is_spelled(self):
        self.session()
        for uri in self.REFUSED:
            with self.subTest(uri=uri):
                output = self.gate(uri)
                self.assertTrue(output.startswith("Status: 403\n"), output)
                self.assertNotIn("204", output)
        # No request line at all (a site file that does not pass it): nothing.
        self.assertTrue(self.gate(None).startswith("Status: 403\n"))

    def test_switched_off_it_reads_nothing_and_gets_the_login_page(self):
        # 401 is what the three trees answer with the login page.
        self.session()
        self.configure("CABLE_CHECK=false\n")
        for uri in CABLE_FILES:
            with self.subTest(uri=uri):
                self.assertTrue(self.gate(uri).startswith("Status: 401\n"))

    def test_accounts_read_everything_as_they_did(self):
        for role in ("admin", "operator"):
            self.session(role)
            for uri in CABLE_FILES + self.REFUSED + (None,):
                with self.subTest(role=role, uri=uri):
                    self.assertEqual(self.gate(uri), "Status: 204 No Content\n\n")

    def test_no_session_gets_401_whatever_is_asked(self):
        for uri in CABLE_FILES[:2] + ("/configs/leaf-01.txt",):
            with self.subTest(uri=uri):
                self.assertTrue(self.gate(uri, cookie=None).startswith("Status: 401\n"))


class SiteFileTests(SiteFile):
    def test_the_gate_is_given_the_request_line_of_the_client(self):
        gate = self.chain(GATE_URI)[0]
        # $request_uri is the client's line also inside the subrequest, where
        # $uri is the gate itself; it is neither decoded nor normalised.
        self.assertIn("fastcgi_param NFA_GATE_URI $request_uri", gate.statements)
        self.assertIn("internal", gate.statements)
        self.assertEqual(
            [s for s in gate.statements if "NFA_GATE_URI" in s and "$request_uri" not in s], [])
        # Only the gates are given one: a CGI cannot be told another line.
        self.assertEqual(self.text.count("NFA_GATE_URI $request_uri;"), 2)
        self.assertEqual(self.text.count("NFA_GATE_URI"), 2)

    def test_the_files_of_the_views_are_behind_the_gate_and_the_pages_are_not(self):
        for uri in CABLE_FILES:
            with self.subTest(uri=uri):
                self.assertTrue(self.gated(uri))
        # The shell, LLDP and Matrix pages and their assets are static.
        for uri in ("/cable.html", "/lldp.html", "/lldp_results.ini", "/display-aliases.json",
                    *("/" + name for name in MATRIX_FILES)):
            with self.subTest(uri=uri):
                chain = self.chain(uri)
                self.assertFalse(self.gated(uri))
                self.assertIsNone(directive(chain, "fastcgi_pass"))
        for name in ("cable.html", "lldp.html", *MATRIX_FILES):
            self.assertTrue((HTML_DIR / name).is_file(), name)

    def test_opening_a_cable_session_is_not_counted_as_a_login_attempt(self):
        # It needs no limit: everybody gets the same session (see above).
        maps = [block for block in self.http.blocks if block.header.startswith("map ")]
        self.assertEqual(len(maps), 2)
        for block in maps:
            for statement in block.statements:
                source = statement.rsplit(" ", 1)[0].strip().strip('"')
                if source.startswith("~"):
                    self.assertIsNone(re.search(source.lstrip("~*"), "action=cable"))


# ── the switch: Setup, the configuration, an update, a backup ───────────────

class SwitchSettingTests(unittest.TestCase):
    def handlers(self):
        source = SETUP_API.read_text(encoding="utf-8")
        start = source.index("CABLE_CHECK_OFF_VALUES =")
        end = source.index("# ─── Action: read collection parallelism", start)
        return compile(source[start:end], str(SETUP_API), "exec")

    def request(self, conf, action, written=True, **fields):
        def write_conf(pairs):
            if written:
                conf.update(pairs)
            return written

        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit):
            exec(self.handlers(), {
                "action": action, "post_data": fields, "read_conf": conf.copy,
                "write_conf": write_conf, "sys": sys, "json": json, "re": re,
                "WRITE_CONF_DIVERGED_ERROR": "diverged",
            })
        return json.loads(output.getvalue())

    def test_setup_reads_and_writes_the_switch(self):
        conf = {}
        self.assertEqual(self.request(conf, "get-cable-check"), {"success": True, "enabled": True})
        self.assertEqual(self.request(conf, "set-cable-check", enabled=False),
                         {"success": True, "enabled": False})
        self.assertEqual(conf, {"CABLE_CHECK": "false"})
        self.assertEqual(self.request(conf, "get-cable-check"), {"success": True, "enabled": False})
        self.assertEqual(self.request(conf, "set-cable-check", enabled=True),
                         {"success": True, "enabled": True})
        self.assertEqual(conf, {"CABLE_CHECK": "true"})
        # As auth-guard.sh and auth-api.sh read it, also what read_conf leaves of '"false" # ticket 4711'
        for spelled, on in (("OFF", False), ("no", False), ("0", False), ("N", False), (" False ", False), ("false # ticket 4711", False), ('false" # ticket 4711', False), ("false;", False),
                            ("maybe", False), ("", True), ("Yes", True), ("1", True), ("true # was false", True)):
            with self.subTest(spelled):
                self.assertIs(self.request({"CABLE_CHECK": spelled}, "get-cable-check")["enabled"], on)

    def test_setup_takes_a_json_boolean_only_and_reports_a_failed_write(self):
        for value in ("false", 0, None, "", []):
            conf = {}
            answer = self.request(conf, "set-cable-check", enabled=value)
            self.assertEqual(answer, {"success": False, "error": "Invalid value for enabled"})
            self.assertEqual(conf, {})
        self.assertEqual(self.request({}, "set-cable-check", written=False, enabled=False),
                         {"success": False, "error": "Failed to write config"})
        self.assertEqual(self.request({}, "set-cable-check", written=None, enabled=False),
                         {"success": False, "error": "diverged"})

    def test_setup_is_for_admins(self):
        source = SETUP_API.read_text(encoding="utf-8")
        self.assertLess(source.index("\nrequire_admin\n"), source.index("get-cable-check"))

    def test_the_setup_page_has_the_switch(self):
        page = SETUP_HTML.read_text(encoding="utf-8")
        for element in ("cable-check-enabled", "save-cable-check-btn", "cable-check-status"):
            self.assertIn(f'id="{element}"', page)
        self.assertIn("async function loadCableCheck()", page)
        self.assertIn("async function saveCableCheck()", page)
        self.assertIn("{ action: 'get-cable-check' }", page)
        self.assertIn("{ action: 'set-cable-check', enabled: enabled }", page)
        self.assertIn("if (key === 'run' && !cableCheckLoaded) { cableCheckLoaded = true; loadCableCheck(); }",
                      page)
        # An unsaved change is asked about before the step is left
        self.assertIn("const RUN_CARDS = ['save-hostname-btn', 'save-cable-check-btn',", page)
        # and the card says what the switch opens.
        card = page.split('id="cable-check-enabled"', 1)[0].rsplit('<div class="sched-card">', 1)[1]
        self.assertIn("without a user name or password", card)
        self.assertIn("can start an LLDP check", card)

    def test_the_key_is_one_the_configuration_helpers_carry(self):
        self.assertIn('"CABLE_CHECK",', NFA_CONFIG.read_text(encoding="utf-8"))
        prefs = SETUP_API.read_text(encoding="utf-8").split("NFA_PREF_KEYS = (", 1)[1].split(")", 1)[0]
        self.assertIn("'CABLE_CHECK'", prefs)

    def test_a_backup_carries_the_switch(self):
        spec = importlib.util.spec_from_file_location(
            "backup_import_for_cable_check", ROOT / "nfa" / "backup_import.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        validate = module._validate_portable_preference
        for value, expected in (("false", "false"), ("off", "false"), ("No", "false"),
                                ("0", "false"), ("true", "true"), ("ON", "true")):
            self.assertEqual(validate("CABLE_CHECK", value, None), expected)
        with self.assertRaises(module.BackupImportError):
            validate("CABLE_CHECK", "maybe", None)

    def install_block(self):
        source = INSTALL_SH.read_text(encoding="utf-8")
        start = source.index('    case "${_SAVE_CABLE_CHECK,,}" in')
        end = source.index("    esac\n", start) + len("    esac\n")
        return source, source[start:end]

    def test_an_update_keeps_the_switch(self):
        source, block = self.install_block()
        # Read from the old configuration by the loader that takes known keys only
        self.assertIn("SKIP_FABRIC_SCAN|SKIP_ALERTS|MONITOR_TIMING|CABLE_CHECK|\\", source)
        self.assertIn('_SAVE_CABLE_CHECK="${CABLE_CHECK:-}"', source)
        # and written again inside the update branch, after the defaults.
        update = source.index("# Preserve telemetry settings (update mode)")
        self.assertLess(update, source.index(block))
        self.assertLess(source.index('_SAVE_CABLE_CHECK="${CABLE_CHECK:-}"'), update)
        for saved, written in (("false", "CABLE_CHECK=false\n"), ("OFF", "CABLE_CHECK=false\n"),
                               ("no", "CABLE_CHECK=false\n"), ("0", "CABLE_CHECK=false\n"),
                               ("true", "CABLE_CHECK=true\n"), ("On", "CABLE_CHECK=true\n"),
                               # Never set: the default stays the default
                               ("", ""),
                               # Not one of the words: nothing of it reaches the file
                               ("$(id)", ""), ("false\nPATH=/tmp", "")):
            with self.subTest(saved=saved), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "nfa.conf"
                target.write_text("", encoding="utf-8")
                result = subprocess.run(
                    ["bash", "-c", block],
                    env={"PATH": os.environ["PATH"], "_SAVE_CABLE_CHECK": saved,
                         "_nfa_conf_render": str(target)},
                    capture_output=True, text=True, timeout=15, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(target.read_text(encoding="utf-8"), written)

    def test_what_an_update_and_setup_write_is_what_the_guard_reads_as_off(self):
        # Setup's writer puts a string between double quotes.
        program = AUTH_GUARD.read_text(encoding="utf-8")
        function = program[program.index("_guard_switch_on() {"):]
        function = function[:function.index("\n}\n") + 3]
        for line, on in (('CABLE_CHECK="false"\n', False), ("CABLE_CHECK=false\n", False),
                         ('CABLE_CHECK="true"\n', True), ("CABLE_CHECK=true\n", True)):
            with self.subTest(line=line), tempfile.TemporaryDirectory() as tmp:
                conf = Path(tmp) / "nfa.conf"
                conf.write_text("NFA_HOSTNAME=lab\n" + line, encoding="utf-8")
                result = subprocess.run(
                    ["bash", "-c", function + f'NFA_GUARD_CONFIG_FILE="{conf}"\n'
                     f'NFA_GUARD_CONFIG_LOCK="{conf}.lock"\n_guard_switch_on CABLE_CHECK'],
                    env={"PATH": os.environ["PATH"]}, capture_output=True, timeout=15, check=False)
                self.assertEqual(result.returncode == 0, on)

    def test_nobody_waits_for_an_editor_that_holds_the_lock(self):
        # `flock -x /etc/nfa.conf.lock nano /etc/nfa.conf`: no page and no sign-in answered meanwhile
        def function(path, name):
            program = path.read_text(encoding="utf-8")
            program = program[program.index(f"\n{name}() {{") + 1:]
            return program[:program.index("\n}\n") + 3]
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "nfa.conf"
            conf.write_text("NFA_HOSTNAME=lab\n", encoding="utf-8")
            for path, prefix, name, call, free, held in (
                    (AUTH_GUARD, "NFA_GUARD_CONFIG", "_guard_switch_on", "_guard_switch_on CABLE_CHECK", (0, ""), (1, "")),
                    (AUTH_API, "NFA_CONFIG", "cable_check_enabled", "cable_check_enabled", (0, ""), (1, "")),
                    (AUTH_API, "NFA_CONFIG", "get_nfa_hostname", "get_nfa_hostname", (0, "lab\n"), (0, "nfa\n"))):
                script = function(path, name) + f'{prefix}_FILE="{conf}"\n{prefix}_LOCK="{conf}.lock"\n{call}'
                with open(f"{conf}.lock", "w", encoding="utf-8") as lock:
                    for busy, expected in ((False, free), (True, held)):
                        with self.subTest(name=name, busy=busy):
                            fcntl.flock(lock, fcntl.LOCK_EX if busy else fcntl.LOCK_UN)
                            result = subprocess.run(["bash", "-c", script], env={"PATH": os.environ["PATH"]},
                                                    capture_output=True, text=True, timeout=8, check=False)
                            self.assertEqual((result.returncode, result.stdout), expected, result.stderr)


class ReadmeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = README.read_text(encoding="utf-8")
        cls.section = text.split("## [10] authentication", 1)[1].split("\n## [", 1)[0]

    def test_the_readme_says_what_cable_check_opens_and_how_to_close_it(self):
        self.assertIn("### cable check:", self.section)
        part = self.section.split("### cable check:", 1)[1].split("\n### ", 1)[0]
        for text in (
                "without a user name or password",
                "Anyone who can reach the login page",
                "**Run LLDP Check**",
                "`CABLE_CHECK=false`",
                "HTTP 403",
        ):
            with self.subTest(text=text):
                self.assertIn(text, part)
        # Every file the gate lets through is named, and no other one.
        named = set(re.findall(r"`(/monitor-results/[^`]+)`", part))
        self.assertEqual(named, set(CABLE_FILES[:-1]) | {"/monitor-results/ber-history/<device>.json"})

    def test_the_roles_table_has_its_column(self):
        table = self.section.split("### roles:", 1)[1].split("\n\n", 2)[1]
        header = table.splitlines()[0]
        self.assertEqual(header, "| Capability | Admin | Operator | Cable Check |")
        rows = {line.split("|")[1].strip(): [cell.strip() for cell in line.split("|")[2:5]]
                for line in table.splitlines()[2:]}
        self.assertEqual(rows["View LLDP, Matrix, Link Flap, BER and Hardware"], ["✓", "✓", "✓"])
        self.assertEqual(rows["Run the shared LLDP check"], ["✓", "✓", "✓"])
        for capability, cells in rows.items():
            if capability not in ("View LLDP, Matrix, Link Flap, BER and Hardware", "Run the shared LLDP check"):
                self.assertEqual(cells[2], "—", capability)


# ── nginx itself ────────────────────────────────────────────────────────────

@unittest.skipUnless(os.environ.get("NFA_RUN_SOCKET_TESTS") == "1",
                     "opt-in local nginx socket integration")
class LiveCableCheckTests(unittest.TestCase):
    PASSWORD = "live-test-password"

    def setUp(self):
        for tool in ("nginx", "flock", "openssl"):
            if not shutil.which(tool):
                self.skipTest(f"{tool} is required")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        web = self.tmp / "web"
        self.state = state = self.tmp / "state"
        (state / "sessions").mkdir(parents=True)
        for directory in ("configs", "hstr", "monitor-results/export", "monitor-results/ber-history"):
            (web / directory).mkdir(parents=True)
        for name in ("link-flap-analysis.html", "ber-analysis.html", "hardware-analysis.html",
                     "bgp-analysis.html", "log-analysis.html"):
            (web / "monitor-results" / name).write_text(f"<html>{name}</html>\n")
        for name in ("active-p2p.json", "active-ipam.json", "transceiver_inventory.json",
                     ".nfa-current.json", "ber-history/leaf-01.json", "export/ber.json"):
            (web / "monitor-results" / name).write_text('{"file": "%s"}\n' % name)
        (web / "configs/leaf-01.txt").write_text("hostname leaf-01\n")
        (web / "hstr/Problems-1.ini").write_text("[problems]\n")
        (web / "index.html").write_text("<html>index</html>\n")
        (web / "lldp_results.ini").write_text("Created on 2026-12-08 09-30-00\n")
        for name in ("login.html", "cable.html", "lldp.html", *MATRIX_FILES):
            shutil.copy(HTML_DIR / name, web / name)
        for name in ("trigger-lldp.sh", "trigger-monitor.sh", "setup-api.sh", "disk-status.sh",
                     "search-api.sh", "admin-page.sh", "setup.html"):
            shutil.copy(HTML_DIR / name, web / name)
        script = (web / "trigger-lldp.sh").read_text()
        self.assertIn("/var/lib/nfa/lldp-jobs", script)
        (web / "trigger-lldp.sh").write_text(
            script.replace("/var/lib/nfa/lldp-jobs", f"{state}/lldp-jobs"))
        (web / "auth-guard.sh").write_text(rendered(AUTH_GUARD, GUARD_SWAPS, state))
        (web / "auth-api.sh").write_text(rendered(AUTH_API, API_SWAPS, state))
        digest = subprocess.run(
            ["openssl", "dgst", "-sha256"], input=self.PASSWORD.encode(),
            capture_output=True, check=True).stdout.decode().split()[-1]
        (state / "users.conf").write_text(f"admin:{digest}:admin\n")
        (state / "users.conf.lock").touch()
        (state / "nfa.conf").write_text("NFA_HOSTNAME=lab\n")

        self.fastcgi = FastCgiStandIn()
        self.addCleanup(self.fastcgi.close)
        self.port = free_port()
        conf = render_site(self.tmp, self.port, web_root=web, fastcgi=self.fastcgi.address)
        self.nginx = subprocess.Popen(
            ["nginx", "-p", str(self.tmp), "-c", str(conf)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.addCleanup(self.stop_nginx)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                break
            except OSError:
                if self.nginx.poll() is not None:
                    self.fail("nginx exited: " + self.nginx.stderr.read().decode())
                time.sleep(0.05)
        else:
            self.fail("nginx did not start listening")

    def stop_nginx(self):
        if self.nginx.poll() is None:
            self.nginx.terminate()
        try:
            self.nginx.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            self.nginx.kill()
            self.nginx.communicate()

    def request(self, path, cookie=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {}
        if cookie:
            headers["Cookie"] = cookie
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            connection.request("POST" if body is not None else "GET", path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, response.headers, response.read().decode()
        finally:
            connection.close()

    def cable(self):
        status, headers, body = self.request("/auth-api?action=cable", body="")
        self.assertEqual((status, json.loads(body)), (200, {"success": True, "role": "cable"}))
        return headers["Set-Cookie"].split(";", 1)[0]

    def test_the_five_views_and_nothing_else(self):
        # Without a session: the pages are pages, their data is not there.
        for path in ("/login.html", "/cable.html", "/lldp.html", "/lldp_results.ini",
                     *("/" + name for name in MATRIX_FILES)):
            self.assertEqual(self.request(path)[0], 200, path)
        for path in CABLE_FILES[:5] + ("/monitor-results/ber-history/leaf-01.json",):
            self.assertEqual(self.request(path)[0], 401, path)
        # A page of the administrators asks for the login as a report does.
        status, _, body = self.request("/setup.html")
        self.assertEqual(status, 401)
        self.assertIn('id="login-form"', body)

        cookie = self.cable()
        status, _, body = self.request("/auth-api?action=check", cookie)
        self.assertEqual(json.loads(body)["role"], "cable")
        for path in CABLE_FILES:
            with self.subTest(path=path):
                status, _, body = self.request(path, cookie)
                if path.endswith(".nfa-stale"):
                    self.assertEqual(status, 404)  # no marker: the results are current
                else:
                    self.assertEqual(status, 200)
                    self.assertIn(path.rsplit("/", 1)[1], body)
        self.assertEqual(self.request("/monitor-results/.nfa-current.json?_=1", cookie)[0], 200)

        for path in (
                "/monitor-results/", "/monitor-results/bgp-analysis.html",
                "/monitor-results/log-analysis.html", "/monitor-results/active-ipam.json",
                "/monitor-results/export/ber.json", "/monitor-results/ber-history/",
                "/configs/", "/configs/leaf-01.txt", "/hstr/", "/hstr/Problems-1.ini",
                # nginx resolves each of these to a file the session may read
                # or to one it may not; none of them is let through.
                "/monitor-results/../monitor-results/ber-analysis.html",
                "/monitor-results/./ber-analysis.html", "/monitor-results//ber-analysis.html",
                "/monitor-results/%62er-analysis.html",
                "/monitor-results/ber-analysis.html/../bgp-analysis.html",
                "/monitor-results/ber-history/../bgp-analysis.html",
                "/monitor-results/ber-history/..%2fbgp-analysis.html",
                "/configs/../monitor-results/ber-analysis.html",
                "/monitor-results/bgp-analysis.html?/monitor-results/ber-analysis.html",
        ):
            with self.subTest(path=path):
                status, _, body = self.request(path, cookie)
                self.assertEqual(status, 403)
                self.assertNotIn("bgp-analysis.html</html>", body)
                self.assertNotIn("leaf-01", body)

        # The CGIs: the LLDP check starts, everything else is refused.
        status, _, body = self.request("/trigger-lldp", cookie, body="")
        answer = json.loads(body)
        self.assertEqual((status, answer["status"]), (200, "started"))
        self.assertTrue((self.state / "lldp-jobs" / f"{answer['token']}.request").is_file())
        for path, post in (("/trigger-monitor?scope=ber", True), ("/setup-api.sh", True),
                           ("/disk-status.sh", False), ("/search-api.sh?action=status", False),
                           ("/setup.html", False)):
            with self.subTest(path=path):
                status, _, body = self.request(path, cookie, body="{}" if post else None)
                self.assertEqual(status, 403)
        for action in ("list-users", "create-user"):
            _, _, body = self.request(f"/auth-api?action={action}", cookie, body="username=x&password=y")
            self.assertEqual(json.loads(body), {"success": False, "error": "Permission denied"})

        # An account is what it was.
        status, headers, body = self.request(
            "/auth-api?action=login", body=f"username=admin&password={self.PASSWORD}")
        admin = headers["Set-Cookie"].split(";", 1)[0]
        for path in ("/monitor-results/bgp-analysis.html", "/monitor-results/", "/configs/leaf-01.txt",
                     "/monitor-results/ber-analysis.html", "/monitor-results/active-ipam.json"):
            self.assertEqual(self.request(path, admin)[0], 200, path)

        # Switched off: the open session is none, the login page is the answer.
        (self.state / "nfa.conf").write_text("NFA_HOSTNAME=lab\nCABLE_CHECK=false\n")
        status, _, body = self.request("/monitor-results/ber-analysis.html", cookie)
        self.assertEqual(status, 401)
        self.assertIn('id="login-form"', body)
        self.assertEqual(self.request("/trigger-lldp", cookie, body="")[0], 401)
        _, _, body = self.request("/auth-api?action=check", cookie)
        self.assertEqual(json.loads(body), {"authenticated": False, "cable_check": False})
        status, headers, body = self.request("/auth-api?action=cable", body="")
        self.assertIs(json.loads(body)["success"], False)
        self.assertIsNone(headers["Set-Cookie"])
        self.assertEqual(self.request("/monitor-results/bgp-analysis.html", admin)[0], 200)

    def test_asking_for_a_session_over_and_over_is_answered_and_leaves_one_file(self):
        cookies = {self.cable() for _ in range(30)}
        self.assertEqual(len(cookies), 1)
        sessions = [path for path in (self.state / "sessions").iterdir() if not path.name.startswith(".")]
        self.assertEqual(len(sessions), 1)


if __name__ == "__main__":
    unittest.main()
