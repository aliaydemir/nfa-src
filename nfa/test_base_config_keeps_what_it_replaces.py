#!/usr/bin/env python3
"""The first Base Config on a switch keeps the files that it replaces.

It wrote over /etc/bash.bashrc with the automatic logout of the site in it, over the .profile of
cumulus and the banner, and nothing was left of them. A Scan does it by itself on a switch of
Inventory that has no mark of NFA.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "html/provision-api.sh").read_text(encoding="utf-8")


def part(first, last):
    return API[API.index(first):API.index(last, API.index(first))]


class BaseConfigTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "bin").mkdir()
        # Only root sees what lies in the home of cumulus
        (self.root / "bin/sudo").write_text(f'#!/bin/bash\nchmod 700 "{self.root}/home" 2>/dev/null\nshift; "$@"\n')
        (self.root / "bin/sudo").chmod(0o755)
        self.sent = []
        self.api = dict(hashlib=hashlib, json=json, os=os, re=re, shlex=shlex, subprocess=subprocess, uuid=uuid, NFA_USER="nfa",
                        remote_identity_guard_shell=lambda _mac, _serial: "true", normalize_identity_mac=str, normalize_identity_serial=str)
        exec(part("FILE_DEPLOY_MAP = {", "def disable_ztp_shell"), self.api)
        exec(part("def _send_base_snapshot", "@contextmanager\ndef device_mutation_lock"), self.api)

    def deploy(self, files):
        """What the script for the switch does before it installs the first file, with / below a folder."""
        def run(argv, **kwargs):
            self.sent.append(kwargs.get("input") or "")
            return subprocess.CompletedProcess(argv, 0, "ok\nNFA_BASE_OK\n", "")
        with mock.patch("subprocess.run", side_effect=run):
            result = self.api["_send_base_snapshot"]({"ip": "192.0.2.11", "hostname": "leaf01", "username": "cumulus"}, files, False, str(ROOT / "nfa/sw-base"), "a" * 64)
        self.assertTrue(result["success"], result)
        script = next(text for text in self.sent if "NFA_BASE_OK" in text)
        keep = next(line for line in script.splitlines() if "before-nfa" in line)
        self.assertLess(script.index(keep), script.index("sudo -n install "))
        keep = re.sub(r"(?<= )/(?=etc|home|usr)", f"{self.root}/", keep)
        if (self.root / "home").exists():
            (self.root / "home").chmod(0)
        ran = subprocess.run(["bash", "-euc", keep], env={"PATH": f"{self.root}/bin:/usr/bin:/bin"}, capture_output=True, text=True, timeout=20)
        if (self.root / "home").exists():
            (self.root / "home").chmod(0o700)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        return {str(path.relative_to(self.root)): path.read_text() for path in sorted(self.root.rglob("*.before-nfa"))}

    def write(self, **files):
        for name, text in files.items():
            path = self.root / {"bashrc": "etc/bash.bashrc", "motd": "etc/profile.d/motd.sh", "profile": "home/cumulus/.profile", "login": "home/cumulus/.bash_login",
                                "mark": "etc/nfa-base-deployed"}[name]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(0o640)

    def test_the_files_of_the_site_stay_beside_those_of_nfa(self):
        self.write(bashrc="TMOUT=600\n", motd="echo Property of the site\n", profile="export http_proxy=x\n", login="source oncall\n")
        files = list(self.api["FILE_DEPLOY_MAP"])
        kept = {"etc/bash.bashrc.before-nfa": "TMOUT=600\n", "etc/profile.d/motd.sh.before-nfa": "echo Property of the site\n",
                "home/cumulus/.bash_login.before-nfa": "source oncall\n", "home/cumulus/.profile.before-nfa": "export http_proxy=x\n"}
        self.assertEqual(self.deploy(files), kept)
        self.assertEqual((self.root / "etc/bash.bashrc.before-nfa").stat().st_mode & 0o777, 0o640)
        # The next one has those of NFA before it: the first copy counts
        self.write(bashrc="of NFA\n", profile="of NFA\n")
        self.assertEqual(self.deploy(files), kept)

    def test_a_switch_that_has_them_from_nfa_gets_no_copies(self):
        self.write(bashrc="of NFA\n", mark="")
        self.assertEqual(self.deploy(["bash.bashrc", "motd.sh"]), {})

    def test_only_what_is_replaced(self):
        self.write(bashrc="TMOUT=600\n", motd="echo Property of the site\n", profile="export http_proxy=x\n")
        self.assertEqual(list(self.deploy(["motd.sh"])), ["etc/profile.d/motd.sh.before-nfa"])


if __name__ == "__main__":
    unittest.main()
