#!/usr/bin/env python3
"""Fabric Deploy runs reach the Timeline as events of the system domain.

Nothing on the Timeline said when a configuration was deployed, so a burst
of BGP flaps right after a change read like a fault of its own. The deploy
playbook of the Ansible project leaves backups/<run>/<host>-result.json for
every switch; the results that changed a switch become config-deploy
events, the page marks what a switch reports in the 20 minutes after.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "nfa"))

import analysis_events  # noqa: E402
import deploy_events  # noqa: E402

NOW = int(datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc).timestamp())


def result(host, finished="2026-12-01T08:21:06Z", changed=True, status="applied", **extra):
    data = {"apply_needed": changed, "changed": changed, "deploy_timestamp": "20261201-081802",
            "finished_utc": finished, "host": host, "playbook": "deploy", "status": status,
            "msg": "config applied, confirmed and saved" if changed else "no changes (already in sync)",
            "nvue_rolled_back": False}
    data.update(extra)
    return data


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def run_dir(self, name="20261201-081802", age=0, **results):
        path = self.root / "backups" / name
        path.mkdir(parents=True, exist_ok=True)
        for host, data in results.items():
            host = host.replace("_", "-")
            (path / f"{host}-result.json").write_text(data if isinstance(data, str) else json.dumps(data))
            (path / f"{host}.yaml").write_text("- set: {}\n")
        os.utime(path, (NOW - age, NOW - age))
        return path

    def test_changed_switch_is_an_event_unchanged_is_not(self):
        self.run_dir(leaf_01=result("leaf-01"), leaf_02=result("leaf-02", changed=False))
        self.assertEqual(deploy_events.collect(self.root, now=NOW), [{
            "ts": int(datetime(2026, 12, 1, 8, 21, 6, tzinfo=timezone.utc).timestamp()),
            "severity": "info", "device": "leaf-01", "object": "20261201-081802", "kind": "config-deploy",
            "detail": "Fabric Deploy 20261201-081802: config applied, confirmed and saved"}])

    def test_result_that_did_not_end_as_applied_is_a_warning(self):
        self.run_dir(leaf_01=result("leaf-01", status="failed", msg="nv config apply timed out"),
                     leaf_02=result("leaf-02", nvue_rolled_back=True, msg="confirm not received"),
                     leaf_03=result("leaf-03", changed=False, status="unreachable", msg=""))
        events = {event["device"]: event for event in deploy_events.collect(self.root, now=NOW)}
        self.assertEqual({event["kind"] for event in events.values()}, {"config-deploy-failed"})
        self.assertEqual({event["severity"] for event in events.values()}, {"warning"})
        self.assertEqual(events["leaf-01"]["detail"], "Fabric Deploy 20261201-081802: failed (nv config apply timed out)")
        self.assertEqual(events["leaf-02"]["detail"], "Fabric Deploy 20261201-081802: rolled back (confirm not received)")
        self.assertEqual(events["leaf-03"]["detail"], "Fabric Deploy 20261201-081802: unreachable")

    def test_what_is_not_a_deploy_result_is_skipped(self):
        self.run_dir(leaf_01=result("leaf-01", playbook="diff"), leaf_02="{not json",
                     leaf_03=result("someone-else"), leaf_04=result("leaf-04", finished="yesterday"),
                     leaf_05=json.dumps(["a", "list"]))
        self.assertEqual(deploy_events.collect(self.root, now=NOW), [])

    def test_only_recent_runs_are_read(self):
        self.run_dir("20261101-000000", age=4 * 86400, leaf_01=result("leaf-01", finished="2026-11-01T00:01:00Z"))
        self.run_dir("20261130-000000", age=86400, leaf_02=result("leaf-02", finished="2026-11-30T00:01:00Z"))
        self.assertEqual([event["device"] for event in deploy_events.collect(self.root, now=NOW)], ["leaf-02"])

    def test_number_of_runs_is_bounded(self):
        for index in range(deploy_events.MAX_RUNS + 5):
            self.run_dir(f"run-{index:03d}", age=index * 60, **{f"sw_{index}": result(f"sw-{index}")})
        events = deploy_events.collect(self.root, now=NOW)
        self.assertEqual(len(events), deploy_events.MAX_RUNS)
        self.assertIn("sw-0", {event["device"] for event in events})  # the newest runs

    def test_missing_project_or_backups_is_no_event(self):
        self.assertEqual(deploy_events.collect(self.root, now=NOW), [])
        self.assertEqual(deploy_events.collect(self.root / "nowhere", now=NOW), [])
        self.assertEqual(deploy_events.collect(None, now=NOW), [])

    @unittest.skipIf(os.geteuid() == 0, "root reads every directory")
    def test_a_run_that_cannot_be_read_is_named(self):
        closed = self.run_dir("20261201-070000-x1", leaf_01=result("leaf-01"))
        half = self.run_dir("20261201-080000-x2", leaf_02=result("leaf-02"), leaf_03=result("leaf-03"))
        (half / "leaf-03-result.json").chmod(0)
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            events = deploy_events.collect(self.root, now=NOW)
        self.assertEqual([event["device"] for event in events], ["leaf-02"])
        line, = said.getvalue().splitlines()
        self.assertIn("deploy results not readable by this account", line)
        self.assertIn("20261201-080000-x2", line)
        self.assertIn("20261201-070000-x1", line)

    def test_a_readable_project_says_nothing(self):
        self.run_dir(leaf_01=result("leaf-01"), leaf_02="{not json")
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            deploy_events.collect(self.root, now=NOW)
            deploy_events.collect(self.root / "nowhere", now=NOW)
        self.assertEqual(said.getvalue(), "")

    def test_events_are_published_once(self):
        self.run_dir(leaf_01=result("leaf-01"), leaf_02=result("leaf-02", finished="2026-12-01T08:22:00Z"))
        out = self.root / "monitor-results"
        for _ in range(2):  # every collection reads the same result files again
            self.assertTrue(analysis_events.publish_events(
                str(out), "system", deploy_events.collect(self.root, now=NOW), now=NOW))
        payload = json.loads((out / "events" / "system.json").read_text())
        self.assertEqual([(event["device"], event["kind"]) for event in payload["events"]],
                         [("leaf-01", "config-deploy"), ("leaf-02", "config-deploy")])


class AnsibleDirTest(unittest.TestCase):
    def test_environment_then_nfa_conf(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "nfa.conf"
            conf.write_text('WEB_ROOT=/var/www/html\nANSIBLE_DIR="/srv/fabric"\n')
            self.assertEqual(deploy_events.ansible_dir({"ANSIBLE_DIR": "/opt/x"}, str(conf)), "/opt/x")
            self.assertEqual(deploy_events.ansible_dir({}, str(conf)), "/srv/fabric")
            self.assertEqual(deploy_events.ansible_dir({"ANSIBLE_DIR": "NoNe"}, str(conf)), "/srv/fabric")
            conf.write_text("ANSIBLE_DIR=NoNe\n")
            self.assertIsNone(deploy_events.ansible_dir({}, str(conf)))
            self.assertIsNone(deploy_events.ansible_dir({}, str(Path(tmp) / "missing.conf")))

    def test_installation_without_a_project_has_no_events(self):
        saved = os.environ.pop("ANSIBLE_DIR", None)
        try:
            real = deploy_events.ansible_dir
            deploy_events.ansible_dir = lambda *args, **kwargs: None
            self.assertEqual(deploy_events.recent_events(now=time.time()), [])
        finally:
            deploy_events.ansible_dir = real
            if saved is not None:
                os.environ["ANSIBLE_DIR"] = saved


class WiringTest(unittest.TestCase):
    def test_hardware_analysis_publishes_them_with_the_system_events(self):
        source = (ROOT / "nfa" / "generate_hardware_html.py").read_text(encoding="utf-8")
        self.assertIn('"monitor-results", "system", deploy_events.recent_events())', source)
        # Not inside the watchdog block: a failure there must not hide them
        watchdog = source.index("watchdog_hosts, watchdog_timeline = update_system_watchdog(")
        self.assertGreater(source.index("deploy_events.recent_events()"),
                           source.index("system watchdog detection failed", watchdog))

    def test_timeline_names_both_kinds(self):
        page = (ROOT / "html" / "timeline.html").read_text(encoding="utf-8")
        self.assertIn("'config-deploy': 'Config deployed'", page)
        self.assertIn("'config-deploy-failed': 'Config deploy failed'", page)
        self.assertIn("var DEPLOY_WINDOW = 1200;", page)


if __name__ == "__main__":
    unittest.main()
