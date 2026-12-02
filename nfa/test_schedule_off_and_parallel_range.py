#!/usr/bin/env python3
"""Setup > Run: both schedules can be switched off, parallelism goes to 2000.

"Off" is written as a cron expression that never comes up, so every reader of
NFA_CRON and GETCONF_CRON keeps getting a valid schedule. The fabric scan has
a cron of its own; with the collection off it must not keep scanning the
fabric by itself, while a pipeline run and "scan now" still reach it.
"""

import importlib.machinery
import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
SETUP_API = (ROOT / "html" / "setup-api.sh").read_text(encoding="utf-8")
SETUP_PAGE = (ROOT / "html" / "setup.html").read_text(encoding="utf-8")
FABRIC_SCAN = SCRIPT_DIR / "fabric-scan.sh"
README = (ROOT / "README.md").read_text(encoding="utf-8")
OFF = "0 0 31 2 *"

sys.path.insert(0, str(SCRIPT_DIR))
import backup_import  # noqa: E402


def nfa_config():
    loader = importlib.machinery.SourceFileLoader("nfa_config_cli", str(ROOT / "bin" / "nfa-config"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


CONFIG = nfa_config()


class OffScheduleTests(unittest.TestCase):
    def test_off_is_one_expression_everywhere(self):
        self.assertIn("\nCRON_OFF = '%s'\n" % OFF, SETUP_API)
        self.assertIn('if [[ "${NFA_CRON:-}" == "%s" && ' % OFF, FABRIC_SCAN.read_text(encoding="utf-8"))
        self.assertIn("`%s`" % OFF, README)

    def test_off_is_a_schedule_every_reader_accepts(self):
        self.assertTrue(CONFIG.validate_cron_schedule(OFF))
        for key in ("NFA_CRON", "GETCONF_CRON"):
            self.assertEqual(
                backup_import._validate_portable_preference(key, OFF, CONFIG.validate_cron_schedule),
                "'%s'" % OFF)

    def test_off_names_no_period_so_reports_go_stale_after_the_default(self):
        self.assertEqual(CONFIG._cron_period_minutes(OFF), 0)
        self.assertEqual(CONFIG.derived_values({"NFA_CRON": OFF}), {})

    def test_setup_offers_and_saves_off_for_both_schedules(self):
        self.assertIn("    NFA_PRESETS = {0: CRON_OFF, 5: ", SETUP_API)
        self.assertIn("    GETCONF_PRESETS = {0: CRON_OFF, 6: ", SETUP_API)
        # Reading the cron file back gives the 0 the page selects.
        self.assertEqual(SETUP_API.count("        if e == CRON_OFF:\n            return 0\n"), 2)
        for select in ("sched-nfa", "sched-getconf"):
            start = SETUP_PAGE.index('<select id="%s"' % select)
            markup = SETUP_PAGE[start:SETUP_PAGE.index("</select>", start)]
            self.assertEqual(markup.count('<option value="0">off'), 1, select)


class FabricScanFollowsTheScheduleTests(unittest.TestCase):
    def run_scan(self, schedule, **extra):
        root = Path(tempfile.mkdtemp(prefix="nfa-scan-gate."))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / "nfa").mkdir()
        helper = root / "nfa-config"
        helper.write_text("#!/usr/bin/env bash\necho \"NFA_DIR='%s'\"\necho \"NFA_CRON='%s'\"\n"
                          % (root / "nfa", schedule), encoding="utf-8")
        helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
        self.lock = root / "pipeline.lock"
        env = {key: value for key, value in os.environ.items()
               if key not in ("NFA_FABRIC_SCAN_FORCE", "NFA_MONITOR_LOCK_HELD", "NFA_CRON")}
        env.update(NFA_CONFIG_HELPER=str(helper), NFA_MONITOR_LOCK_FILE=str(self.lock),
                   FABRIC_SCAN_LOCK_FILE=str(root / "scan.lock"),
                   FABRIC_SCAN_DEVICES_FILE=str(root / "no-devices.yaml"), TMPDIR=str(root), **extra)
        return subprocess.run(["bash", str(FABRIC_SCAN)], env=env, capture_output=True, text=True,
                              timeout=60)

    def assert_started(self, result):
        """The scan went on to its locks instead of leaving at the schedule."""
        self.assertNotIn("collection schedule is off", result.stderr)
        if shutil.which("flock"):
            self.assertTrue(self.lock.exists(), result.stderr)
        else:
            self.assertIn("fabric-scan requires flock", result.stderr)

    def test_a_scan_started_by_its_own_cron_stays_off_with_the_collection(self):
        result = self.run_scan(OFF)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fabric scan not started: the collection schedule is off", result.stderr)
        self.assertFalse(self.lock.exists())

    def test_scan_now_and_a_pipeline_run_still_scan(self):
        self.assert_started(self.run_scan(OFF, NFA_FABRIC_SCAN_FORCE="1"))
        self.assert_started(self.run_scan(OFF, NFA_MONITOR_LOCK_HELD="1"))

    def test_a_running_schedule_is_not_held_back(self):
        self.assert_started(self.run_scan("*/10 * * * *"))


class ParallelRangeTests(unittest.TestCase):
    KEYS = ("MONITOR_MAX_PARALLEL", "LLDP_MAX_PARALLEL", "ASSETS_MAX_PARALLEL",
            "GET_CONFIGS_MAX_PARALLEL")

    def test_page_backend_and_backup_import_share_one_upper_bound(self):
        offered = re.search(r"const opts = \[([0-9, ]+)\];", SETUP_PAGE).group(1)
        offered = [int(value) for value in offered.split(",")]
        self.assertEqual(offered[-3:], [1250, 1500, 2000])
        self.assertEqual(offered, sorted(offered))
        self.assertIn("        if not 1 <= v <= %d:\n" % offered[-1], SETUP_API)
        self.assertIn("must be between 1 and %d'" % offered[-1], SETUP_API)
        for key in self.KEYS:
            self.assertEqual(backup_import._PORTABLE_INTEGER_RANGES[key], (1, offered[-1]), key)
        self.assertIn("parallel widths up to %d" % offered[-1], README)

    def test_backup_import_takes_the_largest_choice_and_nothing_above_it(self):
        for key in self.KEYS:
            with self.subTest(key=key):
                self.assertEqual(backup_import._validate_portable_preference(key, "2000", None), "2000")
                with self.assertRaises(backup_import.BackupImportError):
                    backup_import._validate_portable_preference(key, "2001", None)


if __name__ == "__main__":
    unittest.main()
