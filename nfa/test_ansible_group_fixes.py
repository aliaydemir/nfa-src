#!/usr/bin/env python3
"""The Ansible menu group and the places that read its settings."""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_ai_api_contract import load_symbols  # noqa: E402

AI_API = (ROOT / "html/ai-api.sh").read_text(encoding="utf-8")


class AskAiAnsibleDirectoryTests(unittest.TestCase):
    """Setup writes ANSIBLE_DIR="/path" (quoted), the installer writes it bare."""

    def directory_read_from(self, conf_text):
        ns = load_symbols("_ansible_dir_from_conf")
        ns["os"] = os
        with mock.patch("builtins.open", mock.mock_open(read_data=conf_text)):
            return ns["_ansible_dir_from_conf"]()

    def test_a_quoted_directory_is_still_the_directory(self):
        with tempfile.TemporaryDirectory() as project:
            for line in ('ANSIBLE_DIR="%s"\n', "ANSIBLE_DIR='%s'\n", "ANSIBLE_DIR=%s\n"):
                with self.subTest(line=line):
                    self.assertEqual(
                        self.directory_read_from("NFA_USER=nfa\n" + line % project), project)

    def test_disabled_or_missing_integration_reads_as_none(self):
        for conf in ("ANSIBLE_DIR=NoNe\n", 'ANSIBLE_DIR="NoNe"\n', "ANSIBLE_DIR=\n",
                     'ANSIBLE_DIR="/does/not/exist"\n', "NFA_USER=nfa\n"):
            with self.subTest(conf=conf):
                self.assertEqual(self.directory_read_from(conf), "")

    def test_every_ask_ai_path_reads_it_through_the_one_helper(self):
        # Three readers kept the quotes: "No Ansible directory configured" on
        # every installation whose directory was set from the Setup page.
        self.assertNotIn("_ansible_dir = line.strip().split('=', 1)[1]", AI_API)
        self.assertNotIn("ansible_dir = line.strip().split('=', 1)[1]\n", AI_API)
        self.assertEqual(AI_API.count("_ansible_dir_from_conf()"), 4)   # definition + three uses


class AskAiPendingChangesTests(unittest.TestCase):
    """What Ask-AI is told about the nightly Ansible diff."""

    def context(self, cache):
        import json
        ns = load_symbols("build_config_context", "_ansible_dir_from_conf")
        with tempfile.TemporaryDirectory() as tmp:
            project, web = Path(tmp) / "ansible", Path(tmp) / "www"
            (project / "inventory" / "host_vars").mkdir(parents=True)
            web.mkdir()
            (web / "fabric-scan-cache.json").write_text(json.dumps(cache))
            ns.update({"os": os, "WEB_ROOT": str(web), "datetime": datetime, "timezone": timezone,
                       "_ansible_dir_from_conf": lambda: str(project)})
            return ns["build_config_context"]({})

    def test_pending_devices_are_described_as_what_they_are(self):
        stamp = datetime(2026, 11, 30, 3, 34, tzinfo=timezone.utc).timestamp() * 1000
        text = self.context({"timestamp": stamp, "pendingDevices": ["ns-leaf-08"]})
        self.assertIn("--- PENDING CONFIG CHANGES (Ansible diff, checked 2026-11-30 03:34 UTC) ---", text)
        self.assertIn("1 device(s) whose running configuration differs from the configuration "
                      "Ansible generates", text)
        self.assertIn("ns-leaf-08", text)
        # It is not a git state.
        self.assertNotIn("uncommitted", text)

    def test_a_long_list_says_how_many_were_left_out(self):
        names = ["leaf-%02d" % number for number in range(25)]
        text = self.context({"timestamp": "not a number", "pendingDevices": names})
        self.assertIn("--- PENDING CONFIG CHANGES (Ansible diff) ---", text)
        self.assertIn("leaf-19 and 5 more", text)
        self.assertNotIn("leaf-20", text)

    def test_no_pending_device_adds_nothing(self):
        self.assertNotIn("PENDING CONFIG CHANGES", self.context({"timestamp": 1, "pendingDevices": []}))


if __name__ == "__main__":
    unittest.main()
