#!/usr/bin/env python3
"""The Routes report is built from the fabric scan of the same run, and tables that are on schedule are not stale.

Seen on a fabric of 572 switches whose collection schedule is off:

- bin/nfa runs monitor.sh and then fabric-scan.sh. With the schedule off the
  scan runs nowhere else, so the routes analysis of a run read the tables of
  the run before it. Every run came more than 30 minutes after the one
  before, so every run published all 572 devices as stale and no history
  sample was taken after the first day.
- The scan runs at most once per FABRIC_SCAN_MIN_INTERVAL_SECONDS (up to an
  hour in Setup), while the analysis called tables older than 30 minutes
  stale. A run inside that hour skipped the scan and then called its
  53-minute-old tables dead.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
NFA_BIN = ROOT / "bin" / "nfa"
MONITOR_SOURCE = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
sys.path.insert(0, str(SCRIPT_DIR))

import process_routes_data as routes  # noqa: E402

NOW = 2_000_000_000


def scan_env(**values):
    """The environment of the analysis with only these two settings in it."""
    cleared = {key: value for key, value in os.environ.items()
               if key not in ("ROUTES_SCAN_MAX_AGE_MINUTES", "FABRIC_SCAN_MIN_INTERVAL_SECONDS")}
    cleared.update(values)
    return mock.patch.dict(os.environ, cleared, clear=True)


class ScanAgeRuleTests(unittest.TestCase):
    def test_tables_turn_stale_two_scan_intervals_after_the_last_scan(self):
        for interval, expected in (("300", 1800), ("600", 1800), ("900", 1800),
                                   ("1800", 3600), ("3600", 7200), ("86400", 172800)):
            with self.subTest(interval=interval), scan_env(FABRIC_SCAN_MIN_INTERVAL_SECONDS=interval):
                self.assertEqual(routes._scan_max_age_seconds(), expected)

    def test_without_a_scan_interval_the_half_hour_stays(self):
        for value in (None, "", "0", "-5", "soon", "12.5"):
            env = {} if value is None else {"FABRIC_SCAN_MIN_INTERVAL_SECONDS": value}
            with self.subTest(value=value), scan_env(**env):
                self.assertEqual(routes._scan_max_age_seconds(), 1800)

    def test_an_age_set_by_hand_is_taken_as_it_is(self):
        with scan_env(ROUTES_SCAN_MAX_AGE_MINUTES="45", FABRIC_SCAN_MIN_INTERVAL_SECONDS="3600"):
            self.assertEqual(routes._scan_max_age_seconds(), 2700)
        with scan_env(ROUTES_SCAN_MAX_AGE_MINUTES="10", FABRIC_SCAN_MIN_INTERVAL_SECONDS="300"):
            self.assertEqual(routes._scan_max_age_seconds(), 600)


class RoutesOfAnOlderScanTests(unittest.TestCase):
    def analyze(self, scan_age_seconds, **env):
        with tempfile.TemporaryDirectory() as tmp:
            tables = Path(tmp) / "monitor-results" / "fabric-tables"
            tables.mkdir(parents=True)
            scanned = NOW - scan_age_seconds
            (tables / "Leaf1.json").write_text(json.dumps({
                "arp": [],
                "routes": {"default": [
                    {"prefix": "10.%d.0.0/24" % index, "nexthop": "10.0.0.1",
                     "interface": "swp1", "protocol": "bgp", "metric": "20"}
                    for index in range(50)
                ]},
                "_collection": {"status": "current", "error": None,
                                "last_success": datetime.fromtimestamp(scanned, tz=timezone.utc).isoformat()},
            }), encoding="utf-8")
            (tables / "summary.json").write_text(json.dumps({
                "timestamp": datetime.fromtimestamp(scanned, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }), encoding="utf-8")
            with scan_env(**env):
                analyzer = routes.RoutesAnalyzer(os.path.join(tmp, "monitor-results"), now=NOW)
                analyzer.managed_devices = ["Leaf1"]
                analyzer.analyze()
                shard = Path(tmp) / "monitor-results" / routes.HISTORY_DIR_NAME / "Leaf1.json"
                return analyzer.collection_status(), analyzer.device_status["Leaf1"], shard.exists()

    def test_tables_inside_the_scan_interval_are_current_and_sampled(self):
        # The run seen on the site: 53 minutes after an hourly scan.
        self.assertEqual(
            self.analyze(53 * 60, FABRIC_SCAN_MIN_INTERVAL_SECONDS="3600"), ("current", "current", True))
        self.assertEqual(
            self.analyze(119 * 60, FABRIC_SCAN_MIN_INTERVAL_SECONDS="3600"), ("current", "current", True))

    def test_a_scan_that_missed_its_turn_is_stale_and_not_sampled(self):
        self.assertEqual(
            self.analyze(121 * 60, FABRIC_SCAN_MIN_INTERVAL_SECONDS="3600"), ("stale", "stale", False))

    def test_a_five_minute_scan_is_judged_as_before(self):
        self.assertEqual(
            self.analyze(29 * 60, FABRIC_SCAN_MIN_INTERVAL_SECONDS="300"), ("current", "current", True))
        self.assertEqual(
            self.analyze(53 * 60, FABRIC_SCAN_MIN_INTERVAL_SECONDS="300"), ("stale", "stale", False))
        self.assertEqual(self.analyze(53 * 60), ("stale", "stale", False))


def monitor_function(name):
    match = re.search(rf"^{re.escape(name)}\(\) \{{\n(.*?)^\}}", MONITOR_SOURCE, re.S | re.M)
    if not match:
        raise AssertionError(f"function {name} not found in monitor.sh")
    return f"{name}() {{\n{match.group(1)}}}\n"


class TheAnalysisIsToldTheScanIntervalTests(unittest.TestCase):
    """monitor.sh reads nfa.conf into shell variables; an analyzer only sees what is exported."""

    def seen_by_an_analyzer(self, assignment):
        script = (
            "SSH_TIMEOUT=60\nCLI_SKIP_OPTICAL=false\n"
            + monitor_function("normalize_bool") + monitor_function("apply_monitor_tuning")
            + "unset FABRIC_SCAN_MIN_INTERVAL_SECONDS\n" + assignment + "\napply_monitor_tuning\n"
            + f'"{sys.executable}" -c \'import os; print(os.environ.get("FABRIC_SCAN_MIN_INTERVAL_SECONDS"))\'\n'
        )
        completed = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed.stdout.strip()

    def test_the_configured_interval_reaches_the_analyzers(self):
        self.assertEqual(self.seen_by_an_analyzer("FABRIC_SCAN_MIN_INTERVAL_SECONDS=3600"), "3600")

    def test_an_interval_that_is_not_configured_is_not_invented(self):
        self.assertEqual(self.seen_by_an_analyzer(":"), "None")

    def test_the_routes_analysis_is_started_after_the_settings_are_applied(self):
        applied = MONITOR_SOURCE.rindex("\napply_monitor_tuning\n")
        started = MONITOR_SOURCE.index("start_analysis routes python3 process_routes_data.py")
        self.assertLess(applied, started)


class PipelineTests(unittest.TestCase):
    """bin/nfa with a stand-in for every stage; each one writes down that it ran."""

    def write_stub(self, path, body):
        path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def make_tree(self, conf=(), scan="publish", routes_refresh_status=0, monitor_status=0):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        nfa_dir = root / "nfa"
        for directory in (nfa_dir, root / "www"):
            directory.mkdir()
        self.order = root / "order"
        lines = [f"echo 'NFA_DIR={nfa_dir}'", f"echo 'NFA_USER={os.environ.get('USER', 'nobody')}'",
                 f"echo 'WEB_ROOT={root / 'www'}'"] + [f"echo '{line}'" for line in conf]
        self.write_stub(root / "nfa-config", "\n".join(lines) + "\n")
        for stage in ("assets.sh", "check-lldp.sh"):
            self.write_stub(nfa_dir / stage, f'echo "{stage}" >> "{self.order}"\n')
        self.write_stub(
            nfa_dir / "monitor.sh",
            f'echo "monitor.sh $*" >> "{self.order}"\n'
            f'if [[ "$1" == "--only" ]]; then exit {routes_refresh_status}; fi\n'
            f'if (( {monitor_status} != 0 )); then exit {monitor_status}; fi\n'
            # A real monitor clears the report-state marker on success.
            "rm -f monitor-results/.nfa-stale\n")
        publish = ('mkdir -p monitor-results\n'
                   'echo "published-$$-$RANDOM" > monitor-results/.fabric-scan-last-success\n')
        scan_body = {
            "publish": publish,
            # Inside its interval the scan leaves at once and publishes nothing.
            "not due": "",
            "fails": "exit 1\n",
            "publishes, then fails": publish + "exit 3\n",
        }[scan]
        self.write_stub(nfa_dir / "fabric-scan.sh", f'echo "fabric-scan.sh" >> "{self.order}"\n' + scan_body)
        (nfa_dir / "check_alerts.py").write_text(
            "import sys\n"
            f"open(r'{self.order}', 'a').write('check_alerts.py ' + ' '.join(sys.argv[1:]) + '\\n')\n",
            encoding="utf-8")
        (nfa_dir / "notifications.yaml").write_text("{}\n", encoding="utf-8")
        return root, nfa_dir

    def run_pipeline(self, root, nfa_dir, verbose=False):
        env = dict(os.environ)
        env.pop("FABRIC_SCAN_LAST_SUCCESS_FILE", None)
        env.update({
            "NFA_CONFIG_HELPER": str(root / "nfa-config"),
            "NFA_MONITOR_LOCK_FILE": str(root / "lock"),
            # Not executable, so the detached AI launch is left out.
            "NFA_AI_ANALYZER": str(root / "missing-analyzer"),
        })
        completed = subprocess.run(
            ["bash", str(NFA_BIN)] + (["-"] if verbose else []), cwd=nfa_dir, env=env,
            capture_output=True, text=True, timeout=60)
        ran = self.order.read_text(encoding="utf-8").splitlines() if self.order.exists() else []
        return completed, [line.strip() for line in ran]

    def test_after_a_scan_that_published_the_routes_report_is_built_again(self):
        root, nfa_dir = self.make_tree()
        completed, ran = self.run_pipeline(root, nfa_dir)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(ran, [
            "assets.sh", "check_alerts.py --assets-only", "check-lldp.sh", "monitor.sh",
            "fabric-scan.sh", "monitor.sh --only routes", "check_alerts.py",
        ], "the alert check must read the report of this run's scan")

    def test_a_second_run_whose_scan_was_not_due_builds_nothing_again(self):
        root, nfa_dir = self.make_tree()
        self.run_pipeline(root, nfa_dir)
        self.order.unlink()
        self.write_stub(nfa_dir / "fabric-scan.sh", f'echo "fabric-scan.sh" >> "{self.order}"\n')
        completed, ran = self.run_pipeline(root, nfa_dir)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(ran.count("fabric-scan.sh"), 1)
        self.assertNotIn("monitor.sh --only routes", ran)

    def test_nothing_is_built_again_when_there_are_no_new_tables(self):
        for scan, status in (("not due", 0), ("fails", 1)):
            with self.subTest(scan=scan):
                root, nfa_dir = self.make_tree(scan=scan)
                completed, ran = self.run_pipeline(root, nfa_dir)
                self.assertEqual(completed.returncode, status, completed.stderr)
                self.assertIn("fabric-scan.sh", ran)
                self.assertNotIn("monitor.sh --only routes", ran)

    def test_tables_published_by_a_scan_that_then_failed_are_used(self):
        root, nfa_dir = self.make_tree(scan="publishes, then fails")
        completed, ran = self.run_pipeline(root, nfa_dir)
        self.assertEqual(completed.returncode, 3, "the pipeline still reports the scan's failure")
        self.assertIn("monitor.sh --only routes", ran)

    def test_a_routes_analysis_that_is_switched_off_is_not_run(self):
        for value in ("true", "yes", "1"):
            with self.subTest(value=value):
                root, nfa_dir = self.make_tree(conf=[f"SKIP_ROUTES={value}"])
                completed, ran = self.run_pipeline(root, nfa_dir)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertNotIn("monitor.sh --only routes", ran)

    def test_without_a_published_analysis_there_is_no_report_to_build_again(self):
        root, nfa_dir = self.make_tree(conf=["SKIP_MONITOR=true"])
        completed, ran = self.run_pipeline(root, nfa_dir)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("fabric-scan.sh", ran)
        self.assertEqual([line for line in ran if line.startswith("monitor.sh")], [])

        root, nfa_dir = self.make_tree(monitor_status=1)
        completed, ran = self.run_pipeline(root, nfa_dir)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual([line for line in ran if line.startswith("monitor.sh")], ["monitor.sh"])

    def test_a_report_that_could_not_be_built_again_does_not_fail_the_run(self):
        root, nfa_dir = self.make_tree(routes_refresh_status=1)
        completed, ran = self.run_pipeline(root, nfa_dir, verbose=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Routes report was not refreshed after the fabric scan", completed.stderr)
        self.assertEqual(ran[-2:], ["monitor.sh --only routes", "check_alerts.py"])
        self.assertFalse((nfa_dir / "monitor-results" / ".nfa-stale").exists())


if __name__ == "__main__":
    unittest.main()
