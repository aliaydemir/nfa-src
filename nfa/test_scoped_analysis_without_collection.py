#!/usr/bin/env python3
"""A scoped analysis that collects nothing connects to no device, and a refused one says why.

Seen on a fabric of 572 switches:

- "Run analysis" on the Config Drift page started ``monitor.sh --only
  config-drift``. Nothing of that scope is collected from a device (the
  analysis reads the configuration files get-configs.sh pulled), yet the run
  opened a session to all 572 switches, collected nothing and then failed on
  every one of them with "Could not activate the collection bundle": no
  device bundle is defined for the scopes config-drift, routes and
  fabric-check. The button could not work on any installation.
- A scoped run of a collecting scope is refused while assets.ini is not
  current. The refusal went through the exit trap, so the page and the
  failure log said "monitor exited unexpectedly with status 1".
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
MONITOR = SCRIPT_DIR / "monitor.sh"
SOURCE = MONITOR.read_text(encoding="utf-8")

ANALYSIS_ONLY = ("config-drift", "routes", "fabric-check")


def function_body(name):
    match = re.search(rf"^{re.escape(name)}\(\) \{{\n(.*?)^\}}", SOURCE, re.S | re.M)
    if not match:
        raise AssertionError(f"function {name} not found")
    return match.group(1)


def accepted_scopes():
    """The scopes ``--only`` takes, from the script's own check."""
    match = re.search(r'case "\$MONITOR_SCOPE" in\n    ([a-z|-]+)\) ;;', SOURCE)
    if not match:
        raise AssertionError("the scope check was not found")
    return match.group(1).split("|")


def collects_from_devices(scope):
    script = (
        f'MONITOR_SCOPE="{scope}"\n'
        "scope_collects_from_devices() {\n" + function_body("scope_collects_from_devices") + "}\n"
        "scope_collects_from_devices\n"
    )
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30).returncode == 0


class ScopeContractTests(unittest.TestCase):
    def test_which_scopes_collect_from_devices(self):
        scopes = accepted_scopes()
        self.assertIn("all", scopes)
        for scope in scopes:
            with self.subTest(scope=scope):
                self.assertEqual(collects_from_devices(scope), scope not in ANALYSIS_ONLY)

    def test_every_scope_has_a_device_bundle_or_collects_nothing(self):
        # What let the three scopes fail on every device: accepted by --only,
        # with nothing to put into a device bundle and no bundle defined.
        bundle = function_body("commit_device_bundle")
        bundled = set(re.findall(r"^        ([a-z-]+)\)$", bundle, re.M))
        for scope in accepted_scopes():
            with self.subTest(scope=scope):
                self.assertNotEqual(scope in bundled, scope in ANALYSIS_ONLY)
                self.assertEqual(collects_from_devices(scope), scope in bundled)

    def test_nothing_is_collected_on_a_device_for_these_scopes(self):
        remote = set(re.findall(r"_nfa_scope_selected ([a-z-]+)", SOURCE))
        for scope in ANALYSIS_ONLY:
            with self.subTest(scope=scope):
                self.assertNotIn(scope, remote)

    def test_the_collection_loop_is_left_before_a_device_is_reached(self):
        start = SOURCE.index('for device in "${!devices[@]}"; do\n    # Nothing of this scope')
        loop = SOURCE[start:SOURCE.index("\ndone\n", start)]
        leave = loop.index("scope_collects_from_devices || break")
        self.assertLess(leave, loop.index("run_collection_job"))
        self.assertLess(leave, loop.index("collection_labels+="))
        self.assertEqual(SOURCE.count('for device in "${!devices[@]}"; do'), 1)

    def test_the_asset_inventory_is_asked_for_only_when_devices_are_reached(self):
        self.assertIn(
            'if [[ "$scoped_run" == "true" ]] && scope_collects_from_devices; then\n'
            "    scope_expected_hosts_file=$(mktemp) || exit 1\n", SOURCE)
        self.assertEqual(SOURCE.count("scope_expected_hosts_file=$(mktemp)"), 1)

    def test_a_refused_scoped_run_records_its_reason_before_it_exits(self):
        start = SOURCE.index("Scoped analysis requires a current, inventory-matched assets.ini")
        block = SOURCE[start:SOURCE.index("total_devices=${#devices[@]}", start)]
        reason = block.index('mark_reports_stale "a scoped analysis needs a current asset inventory; '
                             'run the full analysis first"')
        self.assertLess(reason, block.index("exit 1"))


def gnu_date():
    """A date that takes -Is, as the script needs: the system's or coreutils' gdate."""
    for name in ("date", "gdate"):
        path = shutil.which(name)
        if path and subprocess.run([path, "-Is"], capture_output=True).returncode == 0:
            return path
    return None


@unittest.skipUnless(shutil.which("flock") and gnu_date(), "monitor.sh needs flock and a date that takes -Is")
class ScopedRunTests(unittest.TestCase):
    """monitor.sh --only <scope> in a copy of the install tree, with stand-ins for every way out."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        cls.root = root
        cls.install = root / "nfa"
        shutil.copytree(SCRIPT_DIR, cls.install, ignore=shutil.ignore_patterns(
            "test_*", "__pycache__", "*.pyc", "monitor-results", "lldp-results", ".monitor-bundles"))
        (root / "web").mkdir()
        (root / "bin").mkdir()
        cls.reached = root / "reached.log"
        # Every way to a device says that it was taken, and fails.
        for name in ("ssh", "ping", "ping6", "scp", "sudo"):
            stub = root / "bin" / name
            stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{cls.reached}"\nexit 1\n', encoding="utf-8")
            stub.chmod(0o755)
        shim = root / "bin" / "date"
        shim.write_text(f'#!/bin/sh\nexec "{gnu_date()}" "$@"\n', encoding="utf-8")
        shim.chmod(0o755)
        config = root / "nfa.conf"
        config.write_text(
            f"WEB_ROOT={root / 'web'}\nNFA_USER=tester\nNFA_DIR={cls.install}\n", encoding="utf-8")
        helper = root / "helper"
        helper.write_text(
            f'#!/bin/sh\nexec "{ROOT / "bin" / "nfa-config"}" --config "{config}" "$@"\n', encoding="utf-8")
        helper.chmod(0o755)
        (cls.install / "devices.yaml").write_text(
            "defaults:\n  username: cumulus\ndevices:\n"
            "  192.0.2.11: leaf01 @leaf\n  192.0.2.12: leaf02 @leaf\n", encoding="utf-8")
        cls.env = {
            "PATH": f"{root / 'bin'}:{os.environ['PATH']}", "HOME": str(root), "TMPDIR": str(root),
            "NFA_CONFIG_HELPER": str(helper), "NFA_MONITOR_LOCK_FILE": str(root / "lock"),
        }

    def run_scope(self, scope):
        self.reached.unlink(missing_ok=True)
        (self.install / "monitor-failures.log").unlink(missing_ok=True)
        completed = subprocess.run(
            ["bash", "./monitor.sh", "--only", scope], cwd=self.install, env=self.env,
            capture_output=True, text=True, timeout=300)
        state = self.install / "monitor-results" / ".analysis-state" / f"{scope}.status"
        fields = dict(
            line.split("=", 1) for line in state.read_text(encoding="utf-8").splitlines() if "=" in line
        ) if state.exists() else {}
        log = self.install / "monitor-failures.log"
        failures = log.read_text(encoding="utf-8") if log.exists() else ""
        return completed, fields, failures

    def test_an_analysis_that_collects_nothing_connects_to_no_device(self):
        for scope in ANALYSIS_ONLY:
            with self.subTest(scope=scope):
                completed, fields, failures = self.run_scope(scope)
                said = completed.stdout + completed.stderr
                self.assertFalse(self.reached.exists(), self.reached.read_text() if self.reached.exists() else "")
                self.assertIn("Collected 0 devices", completed.stdout)
                self.assertIn("Collection results: current=0 unavailable=0 failed=0", completed.stdout)
                self.assertNotIn("Could not activate the collection bundle", said)
                self.assertNotIn("collection jobs failed", said + failures)
                self.assertNotIn("assets.ini", said)
                # The analysis itself ran and its files were accepted.
                self.assertRegex(completed.stdout, rf"(?m)^  {re.escape(scope)} +[0-9.]+s$")
                self.assertIn("JSON validation timings", completed.stdout)
                # This tree has no published reports to lay the result over,
                # which is the one thing the run then stops at.
                self.assertEqual(fields.get("reason"), "report publication failed", said)

    def test_a_scope_that_collects_is_refused_with_its_reason(self):
        # No assets.ini here: a full run has to make the inventory first.
        completed, fields, failures = self.run_scope("bgp")
        self.assertEqual(completed.returncode, 1)
        self.assertFalse(self.reached.exists())
        reason = "a scoped analysis needs a current asset inventory; run the full analysis first"
        self.assertEqual(fields.get("status"), "stale")
        self.assertEqual(fields.get("reason"), reason)
        self.assertIn(reason, failures)
        self.assertNotIn("exited unexpectedly", failures + completed.stderr)
        self.assertEqual(len(failures.splitlines()), 1, failures)


if __name__ == "__main__":
    unittest.main()
