#!/usr/bin/env python3
"""NFA where the internet is reached only through the proxy of the company.

Docker passes the proxy of its client configuration on to every container. The
container asked that proxy for its own loopback address, took the refusal for a
console that did not start, and ended: NFA could not be started at all. The
pages used the proxy and the programs of cron did not, so the test alert arrived
and no alert after it. On a server it was the other way round.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = (ROOT / "docker/docker-entrypoint.sh").read_text(encoding="utf-8")
STARTUP = ENTRYPOINT[ENTRYPOINT.index("# ─── Proxy ───"):ENTRYPOINT.index("# ─── Cron Setup ───")]
CURL = (ROOT / "docker/curl-vrf").read_text(encoding="utf-8")
SETUP = (ROOT / "html/setup-api.sh").read_text(encoding="utf-8")
PROXY = "http://user:p%40ss@proxy.example.com:3128"
SHIPPED = 'PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"\n'


def clean(**settings):
    environment = {name: value for name, value in os.environ.items()
                   if not name.lower().endswith("_proxy")}
    return {**environment, **settings}


class ContainerTests(unittest.TestCase):
    def start(self, **settings):
        """The environment of the services, and of what cron and sudo start."""
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "environment")
            file.write_text(SHIPPED)
            script = "set -e\n" + STARTUP.replace("/etc/environment", str(file)) + "\nenv\n"
            for _ in range(2):      # a container that is started again
                result = subprocess.run(["bash", "-c", script], env=clean(**settings),
                                        capture_output=True, text=True, timeout=20)
                self.assertEqual(0, result.returncode, result.stderr)
            services = dict(line.split("=", 1) for line in result.stdout.splitlines()
                            if re.match(r"(?i)(https?|no)_proxy=", line))
            self.assertTrue(file.read_text().startswith(SHIPPED))
            others = file.read_text()[len(SHIPPED):]
            self.assertEqual(sorted(others.splitlines()),
                             sorted(f"{name}={value}" for name, value in services.items()))
            return services

    def test_every_program_gets_the_proxy_but_not_for_the_container_itself(self):
        services = self.start(http_proxy=PROXY, https_proxy=PROXY)
        self.assertEqual({"http_proxy": PROXY, "https_proxy": PROXY,
                          "no_proxy": "localhost,127.0.0.1", "NO_PROXY": "localhost,127.0.0.1"}, services)

    def test_the_addresses_of_the_administrator_stay(self):
        for given, expected in (("10.0.0.0/8,.example.com", "10.0.0.0/8,.example.com,localhost,127.0.0.1"),
                                ("127.0.0.1,10.0.0.1", "127.0.0.1,10.0.0.1"), ("*", "*")):
            for name in ("no_proxy", "NO_PROXY"):
                with self.subTest(given=given, name=name):
                    self.assertEqual(expected, self.start(HTTPS_PROXY=PROXY, **{name: given})["no_proxy"])

    def test_the_playbooks_get_the_settings_of_ansible(self):
        # They ran in the environment of the pages. sudo and cron drop it.
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "environment")
            file.write_text(SHIPPED + "ANSIBLE_TIMEOUT=5\n")     # of an earlier start
            subprocess.run(["bash", "-c", "set -e\n" + STARTUP.replace("/etc/environment", str(file))], check=True, timeout=20,
                           env=clean(ANSIBLE_HOST_KEY_CHECKING="False", ANSIBLE_DIR="/home/nfa/ansible", ANSIBLE_PORT=""))
            self.assertEqual(file.read_text(), SHIPPED + "ANSIBLE_HOST_KEY_CHECKING=False\n")

    def test_nothing_changes_without_a_proxy(self):
        self.assertEqual({}, self.start())

    def test_a_probe_of_the_container_does_not_ask_the_proxy(self):
        """`docker exec` and the health check do not have the environment of the services."""
        for settings, expected in (({"http_proxy": PROXY}, "localhost,127.0.0.1"),
                                   ({"http_proxy": PROXY, "no_proxy": "*"}, "*"),
                                   ({"http_proxy": PROXY, "NO_PROXY": ".example.com"},
                                    ".example.com,localhost,127.0.0.1"),
                                   ({}, "")):
            with self.subTest(settings), tempfile.TemporaryDirectory() as folder:
                real = Path(folder, "curl")
                real.write_text('#!/bin/sh\necho "$no_proxy|$*"\n')
                real.chmod(0o755)
                result = subprocess.run(
                    ["bash", "-c", CURL.replace("/usr/bin/curl", str(real)), "curl", "-fsS", "http://127.0.0.1/"],
                    env=clean(NFA_SERVICE_VRF_FILE=f"{folder}/none", **settings),
                    capture_output=True, text=True, timeout=20)
                self.assertEqual(f"{expected}|-fsS http://127.0.0.1/\n", result.stdout, result.stderr)


class CompanyCaTests(unittest.TestCase):
    def test_the_alerts_trust_what_the_system_of_the_container_trusts(self):
        # requests of pip has a list of its own: with the CA of the company in the
        # system, curl and the AI worked, and every alert ended in CERTIFICATE_VERIFY_FAILED
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "system.crt").write_text("the public CAs, and the one of the company\n")
            (root / "cacert.pem").write_text("the public CAs\n")
            (root / "bin").mkdir()
            (root / "bin/python3").write_text('#!/bin/sh\n[ "$*" = "-m certifi" ] && echo "%s/cacert.pem"\n' % root)
            (root / "bin/python3").chmod(0o755)
            script = "set -e\n" + STARTUP.replace("/etc/environment", str(root / "environment")).replace(
                "/etc/ssl/certs/ca-certificates.crt", str(root / "system.crt"))
            for _ in range(2):      # a container that is started again
                subprocess.run(["bash", "-c", script], check=True, timeout=20,
                               env=clean(PATH="%s/bin:%s" % (root, os.environ["PATH"])))
                self.assertEqual((root / "cacert.pem").read_text(), (root / "system.crt").read_text())
            # Without a list of the system the one of the library stays
            (root / "cacert.pem").unlink()
            (root / "cacert.pem").write_text("the public CAs\n")
            (root / "system.crt").write_text("")
            subprocess.run(["bash", "-c", script], check=True, timeout=20,
                           env=clean(PATH="%s/bin:%s" % (root, os.environ["PATH"])))
            self.assertEqual((root / "cacert.pem").read_text(), "the public CAs\n")


class ServerTests(unittest.TestCase):
    def test_the_test_alert_goes_the_way_of_the_alerts(self):
        block = SETUP[SETUP.index("    # cron sends the alerts and takes the proxy"):
                      SETUP.index("    payload = {'text': ':white_check_mark: NFA test alert")]
        for text, given, expected in (
                (f"https_proxy={PROXY}\n", {}, {"https_proxy": PROXY}),
                (f'export HTTPS_PROXY="{PROXY}"  # company\nno_proxy=localhost, .example.com\n', {},
                 {"HTTPS_PROXY": PROXY, "no_proxy": "localhost, .example.com"}),
                (f"# https_proxy={PROXY}\nhttp_proxy={PROXY}\n", {}, {}),
                (f"https_proxy={PROXY}\n", {"https_proxy": "http://own:1"}, {"https_proxy": "http://own:1"}),
                (None, {}, {})):
            with self.subTest(text=text, given=given), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.dict(os.environ, clean(**given), clear=True):
                file = Path(folder, "environment")
                if text is not None:
                    file.write_text(SHIPPED + text)
                code = "if True:\n" + block.replace("/etc/environment", str(file))
                exec(compile(code, "test-alert", "exec"), {"os": os, "re": re})
                self.assertEqual(expected, {name: value for name, value in os.environ.items()
                                            if name.lower().endswith("_proxy")})


if __name__ == "__main__":
    unittest.main()
