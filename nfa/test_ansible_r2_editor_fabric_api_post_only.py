"""Fabric API actions that change state without a request body refuse GET.

An image or a link in a page of this site issues a GET with the admin's
session, also through a redirect from another server (SameSite=Strict does
not stop that). The three telemetry stack actions need no body, so nothing
else stands between such a GET and "docker compose down -v".
"""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
# The answer of the ansible-api.sh gate. A page that was loaded before the
# update still sends GET and shows the error text: it has to say that nothing
# was done and that the page must be reloaded.
REFUSED = {"success": False, "stale_page": True,
           "error": "POST required. Nothing was changed. If you used a button in an NFA page, that page was "
                    "loaded before NFA was updated: copy any unsaved text, reload the page and try again."}
INSTALLED_HELPER = "/usr/local/bin/nfa-config"
STACK_ACTIONS = ("start-telemetry-stack", "stop-telemetry-stack", "remove-telemetry-stack")


def _grep_supports_perl():
    try:
        return subprocess.run(["grep", "-oP", r"a=\K.", "-"], input=b"a=1", capture_output=True,
                              timeout=5, check=False).stdout.strip() == b"1"
    except OSError:
        return False


@unittest.skipUnless(_grep_supports_perl(), "a grep with -P is required")
class FabricApiPostOnlyTests(unittest.TestCase):
    """Runs a private copy of html/fabric-api.sh as a CGI; docker only records its calls."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        html_dir = self.root / "html"
        html_dir.mkdir()
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        nfa_dir = self.root / "nfa"
        (nfa_dir / "telemetry").mkdir(parents=True)
        (nfa_dir / "telemetry" / "docker-compose.yaml").write_text("services: {}\n", encoding="utf-8")

        # An installed host has /usr/local/bin/nfa-config, and the CGI would
        # act on the installed configuration and collector stack. The copy
        # reads a stand-in that only knows the temporary directory.
        source = (ROOT / "html" / "fabric-api.sh").read_text(encoding="utf-8")
        self.assertIn(INSTALLED_HELPER, source)
        config_stub = bin_dir / "nfa-config"
        config_stub.write_text(
            f'#!/bin/sh\necho \'ANSIBLE_DIR="NoNe"\'\necho \'NFA_DIR="{nfa_dir}"\'\n', encoding="utf-8")
        self.cgi = html_dir / "fabric-api.sh"
        self.cgi.write_text(source.replace(INSTALLED_HELPER, str(config_stub)), encoding="utf-8")
        (html_dir / "auth-guard.sh").write_text(
            "#!/usr/bin/env bash\nrequire_admin() { NFA_AUTH_USER=admin; NFA_AUTH_ROLE=admin; }\n"
            "require_auth() { require_admin; }\n", encoding="utf-8")

        self.config_log = self.root / "config-updates.log"
        write_helper = self.root / "config_write_stub.py"
        write_helper.write_text(
            "import json\n"
            f"def read_nfa_config():\n    return {{'content': 'NFA_DIR=\"{nfa_dir}\"\\n'}}\n"
            "def update_nfa_config(values, **kwargs):\n"
            f"    with open({str(self.config_log)!r}, 'a') as log:\n"
            "        log.write(json.dumps(values, sort_keys=True) + '\\n')\n", encoding="utf-8")

        self.docker_log = self.root / "docker.log"
        for name in ("docker", "docker-compose"):
            (bin_dir / name).write_text(f'#!/bin/sh\necho "$*" >> "{self.docker_log}"\nexit 0\n', encoding="utf-8")
        for stub in bin_dir.iterdir():
            stub.chmod(0o755)

        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            "HOME": str(self.root),
            "NFA_CONFIG_WRITE_HELPER": str(write_helper),
            "FABRIC_LOCK_DIR": str(self.root / "locks"),
            "FABRIC_LOCK_FILE": str(self.root / "locks" / "fabric-api.lock"),
        }

    def call(self, method, query):
        env = {**self.env, "REQUEST_METHOD": method, "QUERY_STRING": query, "CONTENT_LENGTH": ""}
        proc = subprocess.run(["bash", str(self.cgi)], input=b"", env=env,
                              capture_output=True, timeout=60, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        headers, _, body = proc.stdout.decode(errors="replace").partition("\n\n")
        return headers, json.loads(body)

    def docker_calls(self):
        return self.docker_log.read_text().splitlines() if self.docker_log.exists() else []

    def test_get_is_refused_for_the_stack_actions(self):
        for action in STACK_ACTIONS:
            # Alone, behind another parameter (a redirect target), and as the
            # first of two: the dispatcher acts on the first action= as well
            for query in (f"action={action}", f"via=img&action={action}", f"action={action}&action=list-devices"):
                with self.subTest(query=query):
                    headers, body = self.call("GET", query)
                    self.assertIn("Status: 405", headers)
                    self.assertIn("Allow: POST", headers)
                    self.assertEqual(body, REFUSED)
        self.assertEqual(self.docker_calls(), [])
        self.assertFalse(self.config_log.exists())

    def test_the_refusal_is_the_one_the_ansible_api_gives(self):
        ansible_api = (ROOT / "html" / "ansible-api.sh").read_text(encoding="utf-8")
        self.assertIn(json.dumps(REFUSED), ansible_api)

    def test_post_still_removes_the_stack(self):
        headers, body = self.call("POST", "action=remove-telemetry-stack")
        self.assertNotIn("Status: 405", headers)
        self.assertEqual(body, {"success": True, "config_saved": True,
                                "message": "Collector stack removed (containers + stored metrics)"})
        self.assertEqual(self.docker_calls()[1:], ["compose down -v"])
        self.assertIn("label=com.docker.compose.project=telemetry", self.docker_calls()[0])
        self.assertEqual(self.config_log.read_text(), '{"TELEMETRY_ENABLED": "false"}\n')

    def test_a_stack_that_is_still_there_keeps_the_page(self):
        """The page was closed ("Telemetry Not Configured"), and with it the way to disable the switches."""
        for name in ("docker", "docker-compose"):
            (self.root / "bin" / name).write_text("#!/bin/sh\necho 'permission denied' >&2\nexit 1\n", encoding="utf-8")
        _headers, body = self.call("POST", "action=remove-telemetry-stack")
        self.assertEqual(body, {"success": False, "error": "permission denied\n"})
        self.assertFalse(self.config_log.exists())

    def test_read_only_actions_stay_reachable_with_get(self):
        headers, body = self.call("GET", "action=get-telemetry-config")
        self.assertNotIn("Status: 405", headers)
        self.assertNotEqual(body, REFUSED)
        self.assertEqual(self.docker_calls(), [])

    def test_the_page_posts(self):
        page = (ROOT / "html" / "telemetry.html").read_text(encoding="utf-8")
        for action in ("start-telemetry-stack", "remove-telemetry-stack"):
            self.assertIn(f"fetch('/fabric-api.sh?action={action}', {{ method: 'POST' }})", page)
            self.assertNotIn(f"fetch('/fabric-api.sh?action={action}')", page)


if __name__ == "__main__":
    unittest.main()
