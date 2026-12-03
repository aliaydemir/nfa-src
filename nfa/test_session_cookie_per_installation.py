#!/usr/bin/env python3
"""The session cookie is named after the installation.

A browser keeps cookies per host name, not per port. Every NFA called its
session cookie nfa_session, so with two of them on one host (seen on a lab
host: a native installation on port 80 and a container published on port
8090) a login to one replaced the session of the other. The next request to
the other one, a bundle to restore, was answered "Not authenticated".

The first login of an installation now chooses eight characters, kept with
the sessions (sessions/.cookie-id), and the cookie is nfa_session_<id>.
Everything that reads a session (auth-api.sh, auth-guard.sh, console-pty.py)
asks for that cookie first. A session opened under the earlier name is still
found there, so an update signs nobody out; no other name is read, so a
cookie that something else on the host set cannot take a session's place.

Run against the real scripts, with the store in a temporary directory.
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode

from test_auth_hardening_nginx import AUTH_GUARD, GUARD_SESSIONS_LINE
from test_followup_https_cookie import PASSWORD, scratch_cgi


ROOT = Path(__file__).resolve().parents[1]
AUTH_API = (ROOT / "html" / "auth-api.sh").read_text(encoding="utf-8")
CLEAN_EVERY_TENTH = "if [ $((RANDOM % 10)) -eq 0 ]; then"


class Installation:
    """auth-api.sh and auth-guard.sh of one NFA, with a store of their own."""

    def __init__(self, directory):
        directory.mkdir()
        self.cgi = directory / "auth-api.sh"
        scratch_cgi(directory, self.cgi)
        with (directory / "users.conf").open("a", encoding="utf-8") as users:
            users.write(f"operator:{hashlib.sha256(b'operator-password').hexdigest()}:operator\n")
        self.sessions = directory / "sessions"
        self.guard = directory / "auth-guard.sh"
        self.guard.write_text(
            AUTH_GUARD.read_text(encoding="utf-8").replace(
                GUARD_SESSIONS_LINE, f'NFA_GUARD_SESSIONS_DIR="{self.sessions}"'),
            encoding="utf-8")
        self.counter = 0

    def call(self, action, cookie="", **form):
        """Header lines and JSON body of auth-api.sh."""
        body = urlencode(form)
        environment = {
            "PATH": os.environ["PATH"],
            "QUERY_STRING": f"action={action}",
            "REQUEST_METHOD": "POST" if form else "GET",
            "CONTENT_LENGTH": str(len(body)),
        }
        if cookie:
            environment["HTTP_COOKIE"] = cookie
        result = subprocess.run(
            [shutil.which("bash"), str(self.cgi)], env=environment, input=body,
            capture_output=True, text=True, timeout=30, check=False)
        assert result.returncode == 0, result.stderr
        headers, payload = result.stdout.split("\n\n", 1)
        return headers.split("\n"), json.loads(payload)

    def login(self, password=PASSWORD):
        return self.call("login", username="admin", password=password)

    def user(self, cookie):
        """Who auth-api.sh takes the request for; None when nobody."""
        _, response = self.call("check", cookie)
        return response.get("username") if response["authenticated"] else None

    def gate(self, cookie):
        """The first line auth-guard.sh answers nginx's auth_request with."""
        environment = {"PATH": os.environ["PATH"]}
        if cookie:
            environment["HTTP_COOKIE"] = cookie
        result = subprocess.run(
            [shutil.which("bash"), str(self.guard)], env=environment,
            capture_output=True, text=True, timeout=15, check=False)
        assert result.returncode == 0, result.stderr
        return result.stdout.split("\n", 1)[0]

    def name_it(self, identifier="1a2b3c4d"):
        (self.sessions / ".cookie-id").write_text(identifier + "\n", encoding="utf-8")
        return "nfa_session_" + identifier

    def cookie_name(self):
        return "nfa_session_" + (self.sessions / ".cookie-id").read_text(encoding="utf-8").strip()

    def session(self, user="admin", role="admin", expires_in=3600):
        """A session file as a login writes it; its token."""
        self.counter += 1
        token = f"{self.counter:064x}"
        (self.sessions / token).write_text(
            f"{int(time.time()) + expires_in}\n{user}\n{role}\n", encoding="utf-8")
        return token


class Browser:
    """Cookies as a browser keeps them for one host name: by name, on every port."""

    def __init__(self):
        self.jar = {}

    def take(self, headers):
        for line in headers:
            if not line.startswith("Set-Cookie: "):
                continue
            first, *rest = [part.strip() for part in line.split(": ", 1)[1].split(";")]
            name, _, value = first.partition("=")
            if "Max-Age=0" in rest:
                self.jar.pop(name, None)
            else:
                self.jar[name] = value

    def cookies(self):
        return "; ".join(f"{name}={value}" for name, value in self.jar.items())


class Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()

    def installation(self, name="nfa"):
        return Installation(self.tmp / name)


@unittest.skipUnless(shutil.which("flock"), "login needs util-linux flock")
class TwoOnOneHostTests(Case):
    def test_a_login_to_one_leaves_the_session_of_the_other(self):
        native, container = self.installation("native"), self.installation("container")
        browser = Browser()
        browser.take(container.login()[0])
        self.assertEqual(container.user(browser.cookies()), "admin")
        # What signed the container's page out: a login to the other NFA.
        browser.take(native.login()[0])
        self.assertEqual(len(browser.jar), 2)
        self.assertNotEqual(native.cookie_name(), container.cookie_name())
        for nfa in (native, container):
            self.assertEqual(nfa.user(browser.cookies()), "admin")
            self.assertEqual(nfa.gate(browser.cookies()), "Status: 204 No Content")

    def test_logging_out_of_one_leaves_the_other_signed_in(self):
        native, container = self.installation("native"), self.installation("container")
        browser = Browser()
        browser.take(native.login()[0])
        browser.take(container.login()[0])
        headers, response = native.call("logout", browser.cookies())
        self.assertIs(response["success"], True)
        browser.take(headers)
        self.assertEqual(list(browser.jar), [container.cookie_name()])
        self.assertIsNone(native.user(browser.cookies()))
        self.assertEqual(native.gate(browser.cookies()), "Status: 401")
        self.assertEqual(container.user(browser.cookies()), "admin")

    def test_an_installation_that_was_not_updated_keeps_its_session(self):
        # Its cookie is nfa_session. A login to, and a logout from, an updated
        # NFA on the same host leaves that cookie alone.
        updated = self.installation("updated")
        browser = Browser()
        browser.jar["nfa_session"] = "ab" * 32  # a session of the other NFA
        browser.take(updated.login()[0])
        self.assertEqual(browser.jar["nfa_session"], "ab" * 32)
        headers, _ = updated.call("logout", browser.cookies())
        self.assertEqual([line for line in headers if line.startswith("Set-Cookie")],
                         [f"Set-Cookie: {updated.cookie_name()}=; Path=/; HttpOnly; Max-Age=0"])
        browser.take(headers)
        self.assertEqual(browser.jar, {"nfa_session": "ab" * 32})


@unittest.skipUnless(shutil.which("flock"), "login needs util-linux flock")
class FirstLoginTests(Case):
    def test_the_first_login_names_the_cookie_and_later_ones_keep_the_name(self):
        nfa = self.installation()
        self.assertEqual(list(nfa.sessions.iterdir()), [])
        names = []
        for _ in range(3):
            headers, response = nfa.login()
            self.assertIs(response["success"], True)
            (cookie,) = [line for line in headers if line.startswith("Set-Cookie: ")]
            names.append(cookie.split(": ", 1)[1].split("=", 1)[0])
        self.assertRegex(names[0], r"^nfa_session_[a-f0-9]{8}$")
        self.assertEqual(names, [nfa.cookie_name()] * 3)
        # Kept with the sessions, for the web server's user alone, and nothing else left.
        identifier = nfa.sessions / ".cookie-id"
        self.assertEqual(stat.S_IMODE(identifier.stat().st_mode), 0o600)
        self.assertEqual(sorted(path.name for path in nfa.sessions.glob(".*")), [".cookie-id"])

    def test_logins_at_the_same_moment_agree_on_one_name(self):
        nfa = self.installation()
        with ThreadPoolExecutor(max_workers=8) as pool:
            answers = list(pool.map(lambda _: nfa.login(), range(8)))
        names = set()
        for headers, response in answers:
            self.assertIs(response["success"], True)
            (cookie,) = [line for line in headers if line.startswith("Set-Cookie: ")]
            names.add(cookie.split(": ", 1)[1].split("=", 1)[0])
        self.assertEqual(names, {nfa.cookie_name()})
        self.assertEqual(sorted(path.name for path in nfa.sessions.glob(".*")), [".cookie-id"])

    def test_a_login_that_is_refused_names_nothing(self):
        nfa = self.installation()
        headers, response = nfa.login("not-the-password")
        self.assertIs(response["success"], False)
        self.assertEqual(headers, ["Content-Type: application/json"])
        self.assertEqual(list(nfa.sessions.iterdir()), [])

    def test_a_file_that_holds_no_id_is_replaced(self):
        for content in ("", "\n", "1A2B3C4D\n", "1a2b3c4d5\n", "../../etc\n"):
            with self.subTest(content=content):
                nfa = self.installation("nfa-%d" % len(list(self.tmp.iterdir())))
                (nfa.sessions / ".cookie-id").write_text(content, encoding="utf-8")
                # Until a login, the name is the one every installation had.
                token = nfa.session()
                self.assertEqual(nfa.user(f"nfa_session={token}"), "admin")
                browser = Browser()
                browser.take(nfa.login()[0])
                (name,) = browser.jar
                self.assertRegex(name, r"^nfa_session_[a-f0-9]{8}$")
                self.assertEqual(name, nfa.cookie_name())
                self.assertEqual(nfa.user(browser.cookies()), "admin")


class EarlierNameTests(Case):
    """Sessions that were opened while the cookie was nfa_session for every NFA."""

    def setUp(self):
        super().setUp()
        self.nfa = self.installation()
        self.own = self.nfa.name_it()

    def test_a_session_under_the_earlier_name_is_still_found(self):
        token = self.nfa.session()
        for cookie in (f"nfa_session={token}", f"theme=dark; nfa_session={token}"):
            self.assertEqual(self.nfa.user(cookie), "admin")
            self.assertEqual(self.nfa.gate(cookie), "Status: 204 No Content")

    def test_the_cookie_of_the_installation_comes_first(self):
        earlier = self.nfa.session("admin", "admin")
        current = self.nfa.session("operator", "operator")
        for cookie in (f"{self.own}={current}; nfa_session={earlier}",
                       f"nfa_session={earlier}; {self.own}={current}"):
            self.assertEqual(self.nfa.user(cookie), "operator")

    def test_a_cookie_of_the_installation_that_holds_no_session_gives_way(self):
        token = self.nfa.session()
        for stale in ("cd" * 32, "deadbeef", ""):
            cookie = f"{self.own}={stale}; nfa_session={token}"
            with self.subTest(stale=stale):
                self.assertEqual(self.nfa.user(cookie), "admin")
                self.assertEqual(self.nfa.gate(cookie), "Status: 204 No Content")

    def test_no_other_name_is_read(self):
        # A session of this store under a name that is not this installation's.
        token = self.nfa.session()
        for name in ("nfa_session_ffffffff", "nfa_session_", "old_nfa_session",
                     "x" + self.own, self.own + "0"):
            with self.subTest(name=name):
                self.assertIsNone(self.nfa.user(f"{name}={token}"))
                self.assertEqual(self.nfa.gate(f"{name}={token}"), "Status: 401")

    def test_logout_ends_a_session_under_the_earlier_name_as_well(self):
        earlier, current = self.nfa.session(), self.nfa.session()
        headers, response = self.nfa.call(
            "logout", f"{self.own}={current}; nfa_session={earlier}")
        self.assertIs(response["success"], True)
        self.assertEqual(headers, [
            "Content-Type: application/json",
            f"Set-Cookie: {self.own}=; Path=/; HttpOnly; Max-Age=0",
            "Set-Cookie: nfa_session=; Path=/; HttpOnly; Max-Age=0",
        ])
        self.assertEqual(list(self.nfa.sessions.glob("[!.]*")), [])

    def test_logout_leaves_the_earlier_cookie_of_another_nfa(self):
        current = self.nfa.session()
        headers, _ = self.nfa.call("logout", f"{self.own}={current}; nfa_session={'ef' * 32}")
        self.assertEqual(headers, [
            "Content-Type: application/json",
            f"Set-Cookie: {self.own}=; Path=/; HttpOnly; Max-Age=0",
        ])

    def test_without_an_id_everything_is_as_it_was(self):
        nfa = self.installation("never-logged-in")
        token = nfa.session()
        self.assertEqual(nfa.user(f"nfa_session={token}"), "admin")
        self.assertEqual(nfa.gate(f"nfa_session={token}"), "Status: 204 No Content")
        headers, _ = nfa.call("logout", f"nfa_session={token}")
        self.assertEqual(headers, ["Content-Type: application/json",
                                   "Set-Cookie: nfa_session=; Path=/; HttpOnly; Max-Age=0"])
        self.assertFalse((nfa.sessions / token).exists())


class StoreWalkTests(Case):
    """The id lives in the session store and is no session."""

    def test_cleaning_the_store_keeps_the_id(self):
        nfa = self.installation()
        nfa.name_it()
        source = nfa.cgi.read_text(encoding="utf-8")
        self.assertEqual(source.count(CLEAN_EVERY_TENTH), 1)
        nfa.cgi.write_text(source.replace(CLEAN_EVERY_TENTH, "if true; then"), encoding="utf-8")
        expired, alive = nfa.session(expires_in=-5), nfa.session()
        nfa.call("check")
        self.assertEqual(sorted(path.name for path in nfa.sessions.iterdir()),
                         sorted([".cookie-id", alive]))
        self.assertNotIn(expired, os.listdir(nfa.sessions))

    def test_every_walk_of_the_store_matches_session_files_only(self):
        # "*" leaves names that begin with a dot out.
        walks = re.findall(r'^.*"\$SESSIONS_DIR"/.*$', AUTH_API, re.M)
        self.assertEqual([line.strip() for line in walks],
                         ['for session_file in "$SESSIONS_DIR"/*; do'] * 3)
        self.assertNotIn("dotglob", AUTH_API)
        self.assertIn('COOKIE_ID_FILE="$SESSIONS_DIR/.cookie-id"', AUTH_API)


class ConsoleTests(Case):
    """console-pty.py takes the session of a WebSocket handshake the same way."""

    @classmethod
    def setUpClass(cls):
        kept = {name: os.environ.get(name) for name in ("NFA_SESSIONS_DIR", "NFA_CONF")}
        cls._tmp = tempfile.TemporaryDirectory()
        nfa_dir = Path(cls._tmp.name)
        (nfa_dir / "nfa.conf").write_text(f"NFA_DIR={nfa_dir}\nANSIBLE_DIR=none\n", encoding="utf-8")
        os.environ["NFA_SESSIONS_DIR"] = str(nfa_dir)
        os.environ["NFA_CONF"] = str(nfa_dir / "nfa.conf")
        try:
            spec = importlib.util.spec_from_file_location(
                "console_pty_cookie_name", ROOT / "nfa" / "console-pty.py")
            cls.console = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = cls.console
            spec.loader.exec_module(cls.console)
        finally:
            for name, value in kept.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop("console_pty_cookie_name", None)
        cls._tmp.cleanup()

    def setUp(self):
        super().setUp()
        self.nfa = self.installation()
        previous = self.console.SESSIONS_DIR
        self.console.SESSIONS_DIR = str(self.nfa.sessions)
        self.addCleanup(setattr, self.console, "SESSIONS_DIR", previous)

    def test_without_an_id_the_name_is_the_one_it_was(self):
        token = self.nfa.session()
        self.assertEqual(self.console._session_cookie_names(), ["nfa_session"])
        self.assertEqual(self.console._extract_session_token(f"a=b; nfa_session={token}"), token)
        self.assertIsNone(self.console._extract_session_token("nfa_session=deadbeef"))
        self.assertIsNone(self.console._extract_session_token(f"old_nfa_session={token}"))
        self.assertEqual(self.console.validate_admin(f"nfa_session={token}"),
                         (True, "admin", "admin"))

    def test_the_cookie_of_the_installation_comes_first(self):
        own = self.nfa.name_it()
        earlier = self.nfa.session("admin", "admin")
        current = self.nfa.session("operator", "operator")
        self.assertEqual(self.console._session_cookie_names(), [own, "nfa_session"])
        for cookie in (f"{own}={current}; nfa_session={earlier}",
                       f"nfa_session={earlier}; {own}={current}"):
            self.assertEqual(self.console._extract_session_token(cookie), current)
            # The console is for administrators: the operator's session is the one asked.
            self.assertEqual(self.console.validate_admin(cookie), (False, "operator", "operator"))

    def test_the_earlier_name_is_asked_where_the_first_holds_no_session(self):
        own = self.nfa.name_it()
        token = self.nfa.session()
        self.assertEqual(self.console._extract_session_token(f"nfa_session={token}"), token)
        for stale in ("cd" * 32, "deadbeef", ""):
            cookie = f"{own}={stale}; nfa_session={token}"
            self.assertEqual(self.console._extract_session_token(cookie), token, stale)
        self.assertEqual(self.console.validate_admin(f"{own}={token}"), (True, "admin", "admin"))

    def test_no_other_name_is_read(self):
        own = self.nfa.name_it()
        token = self.nfa.session()
        for name in ("nfa_session_ffffffff", "nfa_session_", "x" + own, own + "0"):
            self.assertIsNone(self.console._extract_session_token(f"{name}={token}"), name)

    def test_an_id_that_is_none_is_not_used(self):
        token = self.nfa.session()
        for content in ("", "1A2B3C4D\n", "1a2b3c4d5\n", " 1a2b3c4d\n"):
            (self.nfa.sessions / ".cookie-id").write_text(content, encoding="utf-8")
            self.assertEqual(self.console._session_cookie_names(), ["nfa_session"], content)
            self.assertEqual(self.console._extract_session_token(f"nfa_session={token}"), token)


if __name__ == "__main__":
    unittest.main()
