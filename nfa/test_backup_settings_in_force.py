#!/usr/bin/env python3
"""A backup holds every setting that step 8 of Setup shows, also one that nobody ever saved.

Only the lines of nfa.conf went into the bundle, and a container has none for most skip
options, Cable Check, the extra models or the interval of the fabric scan. Whoever changed
them after the backup and restored it read "Restored ... settings (27)" and kept the changes.
"""

import base64
import builtins
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tarfile
import tempfile
import types
import unittest

NFA = Path(__file__).resolve().parent
sys.path.insert(0, str(NFA))
import backup_import  # noqa: E402

SOURCE = (NFA.parent / "html/setup-api.sh").read_text(encoding="utf-8")
CONF = "NFA_DIR=/home/nfa/nfa\nMONITOR_MAX_PARALLEL=50\nSKIP_L1=true\nAI_API_KEY=sk-private\n"
CRON = "*/15 * * * * nfa /usr/local/bin/nfa\n0 */12 * * * nfa /usr/local/bin/get-conf\n"


def part(begin, end):
    return begin + SOURCE.split(begin, 1)[1].split(end, 1)[0]


SETTINGS = part("NFA_PREF_KEYS = (", "\naction = post_data")
BUNDLE = part("def config_bundle(", "\n# ─── Action")
EXPORT = BUNDLE + "\n" + part("if action == 'backup-export':", "\n# ─── Action")
SCHEDULES = part("def cron_command(parts):", "\nif action == 'get-schedules':")
GETTERS = {
    "get-hostname": "\n# ─── Action: set dashboard", "get-parallel": "\n# ─── Action: set collection", "get-collection-options": "\nif action == 'set-",
    "get-transceiver-fw": "\nif action == 'set-", "get-cable-check": "\nif action == 'set-", "get-public-exports": "\nif action == 'set-", "get-schedules": "\n# ─── Action: Change cron",
}


class SettingsInForceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "tracking.yaml").write_text("version: 1\ndefault_state: commissioning\nswitches: {}\n")
        self.files = {"/etc/nfa.conf": CONF, "/etc/crontab": CRON}

    def run_action(self, action, code, **more):
        def fake_open(path, *arguments, **options):
            if path in self.files:
                return io.StringIO(self.files[path])
            return builtins.open(path, *arguments, **options)

        output = io.StringIO()
        namespace = {"action": action, "post_data": {"include_key": False}, "json": json, "sys": sys, "os": os, "re": re, "shlex": shlex, "open": fake_open,
                     "nfa_dir": str(self.root), "web_root": str(self.root), "nfa_user": "nobody", "INVENTORY_STATE_DIR": str(self.root),
                     "ensure_configuration_lock": lambda: None, "ensure_backup_locks": lambda: None, "CRON_OFF": "0 0 31 2 *", "valid_cron_schedule": lambda text: True,
                     "load_backup_import_helper": lambda name: backup_import, **more}
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit):
            exec(SETTINGS + "\n" + part("def read_conf():", "\ndef install_text_as_root") + "\n" + SCHEDULES + "\n" + code, namespace)
        return json.loads(output.getvalue())

    def shown(self):
        """What the cards of step 8 show with the present files."""
        answers = {}
        for action, end in GETTERS.items():
            before = {"get-collection-options": "COLLECTION_SKIP_KEYS = {", "get-cable-check": "CABLE_CHECK_OFF_VALUES", "get-public-exports": "CABLE_CHECK_OFF_VALUES",
                      "get-parallel": "def parallel_answer():", "get-transceiver-fw": "def transceiver_fw_answer():"}.get(action)
            before = part(before, "\nif action") if before else ""
            answers[action] = self.run_action(action, before + "\n" + part(f"if action == '{action}':", end))
            self.assertTrue(answers[action]["success"])
        return answers

    def test_the_bundle_names_what_the_page_shows(self):
        exported = self.run_action("backup-export", EXPORT)
        self.assertTrue(exported["success"], exported)
        with tarfile.open(fileobj=io.BytesIO(base64.b64decode(exported["data"]))) as archive:
            settings = archive.extractfile("prefs/nfa.conf").read().decode()
        self.assertEqual([text for text in exported["warnings"] if "Inventory designs" not in text], [])
        self.assertNotIn("sk-private", settings)
        lines = [line for line in settings.splitlines() if not line.startswith("#")]
        names = [line.split("=")[0] for line in lines]
        self.assertEqual(len(names), len(set(names)))
        for line in ("MONITOR_MAX_PARALLEL=50", "SKIP_L1=true", "SKIP_LLDP=false", "CABLE_CHECK=true", "LLDP_MAX_PARALLEL=100", "NFA_CRON='*/15 * * * *'"):
            self.assertIn(line, lines)
        # Written into nfa.conf as they stand in the bundle, they show the same as before
        before = self.shown()
        self.files["/etc/nfa.conf"] = CONF + settings
        self.assertEqual(self.shown(), before)

    def test_a_bundle_that_was_unpacked_and_packed_again(self):
        def entries(*files):
            packed = io.BytesIO()
            with tarfile.open(fileobj=packed, mode="w:gz") as archive:
                for name, text in files:
                    member = tarfile.TarInfo(name)
                    member.size = len(text)
                    archive.addfile(member, io.BytesIO(text.encode()))
            found, settings = backup_import._parse_bundle(packed.getvalue(), {"notifications.yaml": "x"}, set(), {"SKIP_L1"}, None, str(NFA))
            return [entry["name"] for entry in found], settings

        self.assertEqual(entries(("./notifications.yaml", "{}\n"), ("./prefs/nfa.conf", "SKIP_L1=true\n")), (["notifications.yaml"], {"SKIP_L1": "true"}))
        for files, problem in ((("./notifications.yaml", "notifications.yaml"), "Duplicate"), (("./../notifications.yaml",), "unsafe"), ((".//etc/passwd",), "unsafe")):
            with self.subTest(files), self.assertRaisesRegex(backup_import.BackupImportError, problem):
                entries(*((name, "{}\n") for name in files))

    def test_a_restore_names_what_it_changed(self):
        """Cable Check, a page without a password, was open again after a restore, and the page said "settings (45)"."""
        self.files["/etc/nfa.conf"] = CONF + "CABLE_CHECK=false\nNFA_HOSTNAME='core'\n"
        schedules = CRON

        def restore(settings, cron=CRON):
            def apply(*arguments, **options):
                self.files["/etc/nfa.conf"] += settings
                self.files["/etc/crontab"] = cron
                return {"success": True, "prefs": ["CABLE_CHECK"]}

            answer = self.run_action("backup-import", part("CABLE_CHECK_OFF_VALUES", "\n\nif action") + "\n" + part("if action == 'backup-import':", "\n# ─── Action"),
                                     # The copy of what was here before has its own tests
                                     post_data={"data": "eA==", "without_copy": True}, load_backup_import_helper=lambda name: types.SimpleNamespace(
                                         restore_bundle=apply, inspect_bundle=lambda *_arguments, **_options: {}),
                                     ensure_restore_locks=None)
            return answer["changed"], answer.get("cable_check")

        self.assertEqual(restore(""), ([], None))
        # Written for the first time with the value that counts without a line: no change
        self.assertEqual(restore("SKIP_LLDP=false\nMONITOR_MAX_PARALLEL=50\n"), ([], None))
        self.assertEqual(restore("CABLE_CHECK=true\nSKIP_L1=false\n", schedules.replace("*/15", "*/10")), (["NFA_CRON", "SKIP_L1", "CABLE_CHECK"], True))
        self.assertEqual(restore("CABLE_CHECK=off\n", self.files["/etc/crontab"]), (["CABLE_CHECK"], False))
        # The owner wrote "on" and "yes", their own backup says true: "Cable Check is on now"
        self.files["/etc/nfa.conf"] = CONF + "CABLE_CHECK=on\nSKIP_L1=yes\nSKIP_ROUTES=1\nSKIP_ALERTS=No\n"
        self.assertEqual(restore("CABLE_CHECK=true\nSKIP_L1=true\nSKIP_ROUTES=true\nSKIP_ALERTS=false\n", self.files["/etc/crontab"]), ([], None))

    def test_a_schedule_without_its_line_does_not_hold_up_the_restore(self):
        """A bundle names both schedules, and one line taken out of the cron file refused all of it."""
        values = {"NFA_CRON": "*/5 * * * *", "GETCONF_CRON": "0 0 * * *"}
        for kept, missing in ((CRON, []), (CRON.replace("0 */12", "#0 */12"), ["get-conf"]), ("17 * * * * root run-parts /etc/cron.hourly\n", ["nfa", "get-conf"])):
            with self.subTest(missing=missing):
                rendered, found = backup_import._render_cron(values, kept, lambda text: True)
                self.assertEqual(found, missing)
                self.assertEqual("*/5 * * * * nfa /usr/local/bin/nfa\n" in rendered, "nfa" not in missing)
                self.assertEqual(len(rendered.splitlines()), len(kept.splitlines()))

    def test_without_a_file_there_is_nothing_to_name(self):
        self.files["/etc/nfa.conf"] = ""
        self.assertNotIn("prefs/nfa.conf", self.run_action("backup-export", EXPORT)["files"])


if __name__ == "__main__":
    unittest.main()
