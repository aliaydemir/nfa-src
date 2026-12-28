#!/usr/bin/env python3
"""A web request is run once, by the daemon that receives it, and is not run for ever.

Seen on a fabric of 572 switches whose NFA runs in a container:

- The trigger daemon kept the mark of the request it handled last in the
  install directory. An in-place update replaces that directory and leaves
  the requests in /var/lib/nfa/triggers, so after every update the daemon
  took two requests of the day before for new ones: it collected the
  configuration of all 572 switches and started an analysis nobody had asked
  for, twenty seconds after the restart.
- That analysis could not succeed, and a request that fails stayed pending
  for good: every five minutes the daemon opened a session to every switch
  again, until somebody removed the request file.

The marks are now kept beside the requests, an old request with no mark is
taken for handled, and a request is given up after three failed tries.
Waiting for another analysis to finish is not a try.
"""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
CONFIG_HELPER = ROOT / "bin" / "nfa-config"
TRIGGER = ROOT / "bin" / "nfa-trigger"
ENDPOINT = ROOT / "html" / "trigger-monitor.sh"
CONFIGS_ENDPOINT = ROOT / "html" / "trigger-configs.sh"
GET_CONFIGS = ROOT / "nfa" / "get-configs.sh"
SOURCE = TRIGGER.read_text(encoding="utf-8")

# A request for the BGP analysis alone, as trigger-monitor.sh writes it.
BGP_REQUEST = "1796540000.123456789.4242.7246.1"
OTHER_REQUEST = "1796530000.123456789.4242.7246.1"
CONFIG_REQUEST = "1796540000.555"
TRANSCEIVER_REQUEST = "1796540000.777"

COLLECTOR = """#!/usr/bin/env bash
# Stands in for a collector: says that it ran and ends as the test wants.
name=$(basename "$0")
echo "$name $*" >> "$NFA_TEST_CALLS"
status=$(cat "$NFA_TEST_CONTROL/$name.status" 2>/dev/null || echo 0)
if [[ "$name" == "monitor.sh" && "$status" == "0" && "${1-}" == "--only" ]]; then
    mkdir -p monitor-results/.analysis-state
    printf 'status=current\\ntimestamp=2026-12-06T09:00:00+00:00\\nreason=analysis_complete\\nscope=%s\\npipeline_id=%s\\n' \\
        "$2" "$NFA_PIPELINE_ID" > "monitor-results/.analysis-state/$2.status"
fi
exit "$status"
"""


@unittest.skipUnless(shutil.which("flock"), "the trigger daemon needs flock")
class TriggerRequestLifecycleTests(unittest.TestCase):
    # Tries are a second apart here, so three of them need two seconds. The
    # pause between rounds alone makes these rounds last three and a half,
    # however fast a round is: counted in rounds of a slow machine, the third
    # try was not reached on a fast one.
    ROUNDS_FOR_THREE_TRIES = 14
    PAUSE_FOR_THREE_TRIES = "0.25"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.install = root / "nfa"
        self.web = root / "html"
        self.triggers = root / "triggers"
        self.control = root / "control"
        self.calls = root / "calls.log"
        for folder in (self.install, self.web, self.triggers, self.control, root / "bin"):
            folder.mkdir()
        for name in ("monitor.sh", "get-configs.sh", "assets.sh", "check-lldp.sh", "collect-transceiver-fw.sh"):
            script = self.install / name
            script.write_text(COLLECTOR, encoding="utf-8")
            script.chmod(0o755)
        config = root / "nfa.conf"
        config.write_text(
            f"NFA_DIR={self.install}\nNFA_USER=tester\nWEB_ROOT={self.web}\n", encoding="utf-8")
        helper = root / "helper"
        helper.write_text(
            f'#!/usr/bin/env bash\nexec "{CONFIG_HELPER}" "$@" --config "{config}"\n', encoding="utf-8")
        helper.chmod(0o755)
        # BSD date has no -Is; the daemon stamps its states with it.
        gnu_date = shutil.which("gdate")
        if gnu_date:
            shim = root / "bin" / "date"
            shim.write_text(f'#!/bin/sh\nexec "{gnu_date}" "$@"\n', encoding="utf-8")
            shim.chmod(0o755)
        self.monitor_lock = root / "monitor.lock"
        self.env = dict(
            os.environ,
            PATH=f"{root / 'bin'}:{os.environ['PATH']}",
            NFA_CONFIG_HELPER=str(helper),
            NFA_TRIGGER_TOKEN_DIR=str(self.triggers),
            NFA_TRIGGER_DAEMON_LOCK_FILE=str(root / "daemon.lock"),
            NFA_TRIGGER_DAEMON_PID_FILE=str(root / "daemon.pid"),
            NFA_MONITOR_LOCK_FILE=str(self.monitor_lock),
            NFA_CONFIGS_LOCK_FILE=str(root / "configs.lock"),
            NFA_LLDP_JOB_DIR=str(root / "lldp-jobs"),
            NFA_ASSETS_JOB_DIR=str(root / "assets-jobs"),
            NFA_TRIGGER_LOOP_SLEEP_SECONDS="0.05",
            NFA_TRIGGER_RETRY_BASE_SECONDS="1",
            NFA_TRIGGER_RETRY_MAX_SECONDS="1",
            NFA_CONFIG_RETRY_BASE_SECONDS="1",
            NFA_CONFIG_RETRY_MAX_SECONDS="1",
            NFA_TEST_CALLS=str(self.calls),
            NFA_TEST_CONTROL=str(self.control),
        )
        for name in ("NFA_MONITOR_TRIGGER_FILE", "NFA_MONITOR_LAST_CHECK_FILE", "NFA_TRIGGER_RUN_ONCE",
                     "NFA_TRIGGER_MAX_ATTEMPTS", "NFA_TRIGGER_STALE_REQUEST_SECONDS", "NFA_TRIGGER_LIB_ONLY"):
            self.env.pop(name, None)

    # -- helpers -----------------------------------------------------------

    def request(self, name, token, age=0):
        path = self.triggers / name
        path.write_text(token + "\n", encoding="utf-8")
        when = time.time() - age
        os.utime(path, (when, when))
        return path

    def daemon(self, iterations=1, **extra):
        completed = subprocess.run(
            ["bash", str(TRIGGER)], env=dict(self.env, NFA_TRIGGER_ITERATIONS=str(iterations), **extra),
            capture_output=True, text=True, timeout=120)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed.stderr

    def ran(self, name, wait=0.0):
        """How often the collector ``name`` was started."""
        deadline = time.time() + wait
        while True:
            lines = self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []
            count = sum(1 for line in lines if line.split(" ")[0] == name)
            if count or time.time() >= deadline:
                return count
            time.sleep(0.05)

    def mark(self, name):
        path = self.triggers / name
        return path.read_text(encoding="utf-8").strip() if path.exists() else None

    def fails(self, name, status=1):
        (self.control / f"{name}.status").write_text(f"{status}\n", encoding="utf-8")

    # -- the marks ---------------------------------------------------------

    def test_a_new_request_is_run_once_and_marked_beside_the_requests(self):
        self.request(".monitor_web_trigger", BGP_REQUEST)
        self.request(".configs_web_trigger", CONFIG_REQUEST)
        self.request(".transceiver_web_trigger", TRANSCEIVER_REQUEST)
        self.daemon(iterations=3)
        self.assertEqual(self.ran("monitor.sh"), 1)
        self.assertEqual(self.ran("get-configs.sh"), 1)
        self.assertEqual(self.ran("collect-transceiver-fw.sh", wait=5), 1)
        self.assertEqual(self.mark(".last_monitor_trigger_check"), BGP_REQUEST)
        self.assertEqual(self.mark(".last_configs_trigger_check"), CONFIG_REQUEST)
        self.assertEqual(self.mark(".last_transceiver_trigger_check"), TRANSCEIVER_REQUEST)
        # Nothing of it in the directory an update replaces.
        self.assertEqual(sorted(path.name for path in self.install.glob(".last_*")), [])
        # The daemon that comes after an update finds the marks and runs nothing.
        self.calls.unlink()
        self.daemon(iterations=2)
        self.assertFalse(self.calls.exists())

    def test_the_marks_live_where_an_update_leaves_them(self):
        for name in ("MONITOR", "CONFIGS", "TRANSCEIVER"):
            with self.subTest(name=name):
                lower = name.lower()
                self.assertIn(f'$TRIGGER_TOKEN_DIR/.last_{lower}_trigger_check', SOURCE)
                self.assertIn(f'{name}_LEGACY_LAST_CHECK_FILE="$NFA_DIR/.last_{lower}_trigger_check"', SOURCE)

    def test_an_old_request_with_no_mark_is_not_run_again(self):
        # What an update leaves behind: yesterday's requests, and no marks.
        day = 86400
        self.request(".monitor_web_trigger", BGP_REQUEST, age=day)
        self.request(".configs_web_trigger", CONFIG_REQUEST, age=day)
        self.request(".transceiver_web_trigger", TRANSCEIVER_REQUEST, age=day)
        errors = self.daemon(iterations=3)
        time.sleep(0.3)
        self.assertFalse(self.calls.exists(), self.calls.read_text() if self.calls.exists() else "")
        for words in ("monitor", "config", "transceiver"):
            self.assertIn(f"an old {words} request with no handled mark is not run again", errors)
        # They are marked, so the next daemon does not weigh them again.
        self.assertEqual(self.mark(".last_monitor_trigger_check"), BGP_REQUEST)
        self.assertEqual(self.mark(".last_configs_trigger_check"), CONFIG_REQUEST)
        self.assertEqual(self.mark(".last_transceiver_trigger_check"), TRANSCEIVER_REQUEST)

    def test_a_request_of_minutes_ago_with_no_mark_is_run(self):
        # Made while the daemon was restarting: it is still wanted.
        self.request(".monitor_web_trigger", BGP_REQUEST, age=240)
        self.request(".configs_web_trigger", CONFIG_REQUEST, age=240)
        self.daemon(iterations=2)
        self.assertEqual(self.ran("monitor.sh"), 1)
        self.assertEqual(self.ran("get-configs.sh"), 1)

    def test_the_first_config_request_waiting_behind_a_long_monitor_is_run_once(self):
        self.request(".monitor_web_trigger", BGP_REQUEST)
        (self.install / "monitor.sh").write_text(COLLECTOR.replace(
            'exit "$status"',
            f'echo "{CONFIG_REQUEST}" > "$NFA_TRIGGER_TOKEN_DIR/.configs_web_trigger"\n'
            'sleep 2.2\nexit "$status"'), encoding="utf-8")
        errors = self.daemon(iterations=2, NFA_TRIGGER_STALE_REQUEST_SECONDS="1")
        self.assertEqual(self.ran("get-configs.sh"), 1, errors)
        self.assertEqual(self.mark(".last_configs_trigger_check"), CONFIG_REQUEST)

    def test_the_age_that_makes_a_request_old_can_be_set(self):
        self.request(".monitor_web_trigger", BGP_REQUEST, age=240)
        errors = self.daemon(iterations=2, NFA_TRIGGER_STALE_REQUEST_SECONDS="120")
        self.assertFalse(self.calls.exists())
        self.assertIn("is not run again", errors)

    def test_an_old_request_that_is_newer_than_the_mark_is_run(self):
        # A mark is there, for an earlier request: this one was never handled.
        self.request(".monitor_web_trigger", BGP_REQUEST, age=86400)
        (self.triggers / ".last_monitor_trigger_check").write_text(OTHER_REQUEST + "\n", encoding="utf-8")
        self.daemon(iterations=2)
        self.assertEqual(self.ran("monitor.sh"), 1)
        self.assertEqual(self.mark(".last_monitor_trigger_check"), BGP_REQUEST)

    def test_a_mark_an_older_version_left_in_the_install_directory_is_read(self):
        self.request(".monitor_web_trigger", BGP_REQUEST)
        self.request(".configs_web_trigger", CONFIG_REQUEST)
        (self.install / ".last_monitor_trigger_check").write_text(BGP_REQUEST + "\n", encoding="utf-8")
        (self.install / ".last_configs_trigger_check").write_text(CONFIG_REQUEST + "\n", encoding="utf-8")
        self.daemon(iterations=2)
        self.assertFalse(self.calls.exists())

    def test_a_fallback_mark_wins_over_a_stale_primary_even_after_restart(self):
        requests = {"monitor": BGP_REQUEST, "configs": CONFIG_REQUEST, "transceiver": TRANSCEIVER_REQUEST}
        for kind, token in requests.items():
            self.request(f".{kind}_web_trigger", token)
            self.request(f".last_{kind}_trigger_check", OTHER_REQUEST)
            (self.install / f".last_{kind}_trigger_check").write_text(token + "\n")
        self.daemon(iterations=2)
        self.assertFalse(self.calls.exists())
        fresh = "1796540000.999999999.4242.7246.1"
        self.request(".monitor_web_trigger", fresh)
        self.daemon(iterations=2)
        self.assertEqual(self.ran("monitor.sh"), 1)
        self.assertEqual(self.mark(".last_monitor_trigger_check"), fresh)

    def test_success_is_not_retried_when_both_marks_cannot_be_written(self):
        # Fail the rename even when the suite runs as root.
        shim = self.install.parent / "bin/mv"
        shim.write_text('''#!/bin/sh
case "$3" in
    */.last_*_trigger_check) exit 1 ;;
esac
exec /bin/mv "$@"
''')
        shim.chmod(0o755)
        self.request(".monitor_web_trigger", BGP_REQUEST)
        self.request(".configs_web_trigger", CONFIG_REQUEST)
        errors = self.daemon(iterations=3, NFA_TRIGGER_LOOP_SLEEP_SECONDS="0.6")
        self.assertEqual(errors.count("completed but its mark could not be saved"), 2, errors)
        self.assertEqual(self.ran("monitor.sh"), 1)
        self.assertEqual(self.ran("get-configs.sh"), 1)

    # -- giving up ---------------------------------------------------------

    def test_an_analysis_that_keeps_failing_is_given_up_after_three_tries(self):
        self.request(".monitor_web_trigger", BGP_REQUEST)
        self.fails("monitor.sh")
        errors = self.daemon(iterations=self.ROUNDS_FOR_THREE_TRIES,
                             NFA_TRIGGER_LOOP_SLEEP_SECONDS=self.PAUSE_FOR_THREE_TRIES)
        self.assertEqual(self.ran("monitor.sh"), 3, errors)
        self.assertEqual(errors.count("monitor refresh failed; retrying in"), 2, errors)
        self.assertIn("monitor refresh failed 3 times; the request is given up", errors)
        self.assertEqual(self.mark(".last_monitor_trigger_check"), BGP_REQUEST)
        # Nor does the next daemon take it up.
        self.calls.unlink()
        self.daemon(iterations=3)
        self.assertFalse(self.calls.exists())

    def test_a_config_collection_that_keeps_failing_is_given_up_after_three_tries(self):
        self.request(".configs_web_trigger", CONFIG_REQUEST)
        self.fails("get-configs.sh")
        errors = self.daemon(iterations=self.ROUNDS_FOR_THREE_TRIES,
                             NFA_TRIGGER_LOOP_SLEEP_SECONDS=self.PAUSE_FOR_THREE_TRIES)
        self.assertEqual(self.ran("get-configs.sh"), 3, errors)
        self.assertIn("config refresh failed 3 times; the request is given up", errors)
        self.assertEqual(self.mark(".last_configs_trigger_check"), CONFIG_REQUEST)

    def test_the_number_of_tries_can_be_set(self):
        self.request(".monitor_web_trigger", BGP_REQUEST)
        self.fails("monitor.sh")
        errors = self.daemon(iterations=3, NFA_TRIGGER_MAX_ATTEMPTS="1")
        self.assertEqual(self.ran("monitor.sh"), 1, errors)
        self.assertIn("monitor refresh failed 1 times; the request is given up", errors)

    def test_restart_does_not_reset_the_failed_attempt_budget_for_either_job(self):
        self.request(".monitor_web_trigger", BGP_REQUEST)
        self.request(".configs_web_trigger", CONFIG_REQUEST)
        self.fails("monitor.sh")
        self.fails("get-configs.sh")
        for _ in range(5):
            self.daemon(iterations=1)
        self.assertEqual(self.ran("monitor.sh"), 3)
        self.assertEqual(self.ran("get-configs.sh"), 3)
        self.assertEqual(self.mark(".last_monitor_trigger_check"), BGP_REQUEST)
        self.assertEqual(self.mark(".last_configs_trigger_check"), CONFIG_REQUEST)
        self.assertFalse(list(self.triggers.glob("*.retry")))

    def test_retries_match_the_token_and_keep_the_highest_valid_count(self):
        self.request(".monitor_web_trigger", BGP_REQUEST)
        self.request(".configs_web_trigger", CONFIG_REQUEST)
        self.request(".last_monitor_trigger_check.retry", f"{BGP_REQUEST} 1")
        (self.install / ".last_monitor_trigger_check.retry").write_text(f"{BGP_REQUEST} 2\n")
        self.request(".last_configs_trigger_check.retry", f"{OTHER_REQUEST} 2")
        (self.install / ".last_configs_trigger_check.retry").write_text(f"{CONFIG_REQUEST} 2+1\n")
        self.fails("monitor.sh")
        self.fails("get-configs.sh")
        self.daemon()
        self.assertEqual(self.mark(".last_monitor_trigger_check"), BGP_REQUEST)
        self.assertEqual(self.mark(".last_configs_trigger_check.retry"), f"{CONFIG_REQUEST} 1")
        self.assertFalse((self.install / ".last_monitor_trigger_check.retry").exists())
        self.fails("get-configs.sh", status=75)
        self.daemon()
        self.assertEqual(self.mark(".last_configs_trigger_check.retry"), f"{CONFIG_REQUEST} 1")
        self.fails("get-configs.sh", status=0)
        self.daemon()
        self.assertEqual(self.mark(".last_configs_trigger_check"), CONFIG_REQUEST)
        self.assertFalse((self.install / ".last_configs_trigger_check.retry").exists())
        self.assertIsNone(self.mark(".last_configs_trigger_check.retry"))

    def test_a_request_that_fails_once_and_then_works_is_handled(self):
        self.request(".monitor_web_trigger", BGP_REQUEST)
        self.fails("monitor.sh")
        self.daemon(iterations=1)
        self.assertEqual(self.ran("monitor.sh"), 1)
        self.assertIsNone(self.mark(".last_monitor_trigger_check"))
        self.fails("monitor.sh", status=0)
        self.daemon(iterations=1)
        self.assertEqual(self.ran("monitor.sh"), 2)
        self.assertEqual(self.mark(".last_monitor_trigger_check"), BGP_REQUEST)

    def test_a_new_request_starts_with_its_own_tries(self):
        # One daemon, two requests: the second arrives while the first has
        # failed once. It gets three tries of its own, not the two left over.
        self.request(".monitor_web_trigger", OTHER_REQUEST)
        self.fails("monitor.sh")
        script = self.install / "monitor.sh"
        script.write_text(COLLECTOR.replace(
            'exit "$status"',
            'if [[ $(grep -c "^monitor.sh" "$NFA_TEST_CALLS") == 1 ]]; then\n'
            f'    printf "%s\\n" "{BGP_REQUEST}" > "$NFA_TRIGGER_TOKEN_DIR/.monitor_web_trigger"\n'
            'fi\nexit "$status"'), encoding="utf-8")
        errors = self.daemon(iterations=self.ROUNDS_FOR_THREE_TRIES,
                             NFA_TRIGGER_LOOP_SLEEP_SECONDS=self.PAUSE_FOR_THREE_TRIES)
        self.assertEqual(self.ran("monitor.sh"), 4, errors)
        self.assertEqual(errors.count("the request is given up"), 1, errors)
        self.assertEqual(self.mark(".last_monitor_trigger_check"), BGP_REQUEST)

    def test_waiting_for_another_analysis_is_not_a_try(self):
        self.request(".monitor_web_trigger", BGP_REQUEST)
        with open(self.monitor_lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            # More rounds than tries: the lock is busy in each of them.
            errors = self.daemon(iterations=4, NFA_TRIGGER_MAX_ATTEMPTS="1", NFA_TRIGGER_LOOP_SLEEP_SECONDS="0.6")
            # One try is allowed here, and the lock was found busy more often.
            self.assertGreaterEqual(errors.count("another analysis is running; asking again in"), 2, errors)
            self.assertFalse(self.calls.exists())
            self.assertNotIn("given up", errors)
            self.assertIsNone(self.mark(".last_monitor_trigger_check"))
        self.daemon(iterations=1)
        self.assertEqual(self.ran("monitor.sh"), 1)
        self.assertEqual(self.mark(".last_monitor_trigger_check"), BGP_REQUEST)

    def test_a_request_made_during_a_run_asks_again_every_three_seconds(self):
        # The delay grew from 30 seconds to five minutes while another run held
        # the lock: a request made one minute into a run began seven minutes
        # later, and one that met the next scheduled run each time never began.
        self.request(".monitor_web_trigger", BGP_REQUEST)
        with open(self.monitor_lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            errors = self.daemon(iterations=3, NFA_TRIGGER_LOOP_SLEEP_SECONDS="3",
                                 NFA_TRIGGER_RETRY_BASE_SECONDS="30", NFA_TRIGGER_RETRY_MAX_SECONDS="300")
        self.assertEqual(errors.count("another analysis is running; asking again in 3s"), 3, errors)

    # -- requests of several pages -----------------------------------------

    def click(self, scope):
        """Run Analysis on a page: the endpoint itself, behind an open door."""
        served = self.web / "trigger-monitor.sh"
        if not served.exists():
            served.write_text(ENDPOINT.read_text(encoding="utf-8").replace(
                'TRIGGER_DIR="/var/lib/nfa/triggers"', f'TRIGGER_DIR="{self.triggers}"'), encoding="utf-8")
            (self.web / "auth-guard.sh").write_text("require_admin() { :; }\n", encoding="utf-8")
        answer = subprocess.run(
            ["bash", str(served)], capture_output=True, text=True, timeout=30,
            env=dict(self.env, REQUEST_METHOD="POST", QUERY_STRING=f"scope={scope}" if scope else ""))
        self.assertEqual(answer.returncode, 0, answer.stdout + answer.stderr)
        reply = json.loads(answer.stdout.split("\n\n", 1)[1])
        self.assertEqual((reply["status"], reply["scope"]), ("success", scope or "all"))
        return reply["trigger_id"]

    def test_the_requests_of_several_pages_are_all_run_in_their_order(self):
        # Made while another analysis runs. The last click replaced the others,
        # whose pages then waited fifteen minutes for a run that never came.
        clicks = [(scope, self.click(scope)) for scope in ("optical", "bgp", "evpn-mh")]
        self.request(".configs_web_trigger", CONFIG_REQUEST)
        self.daemon(iterations=4)
        self.assertEqual(
            self.calls.read_text(encoding="utf-8").splitlines(),
            # The other collections get their turn between two analyses.
            ["monitor.sh --only optical", "get-configs.sh ", "monitor.sh --only bgp",
             "monitor.sh --only evpn-mh"])
        for scope, token in clicks:
            state = (self.install / f"monitor-results/.analysis-state/{scope}.status").read_text()
            self.assertIn(f"pipeline_id={token}\n", state)
            self.assertEqual(self.mark(f".last_monitor_trigger_check.{scope}"), token)
        self.calls.unlink()
        self.daemon(iterations=3)
        self.assertFalse(self.calls.exists())

    def test_every_scope_of_the_endpoint_has_a_file_the_daemon_reads(self):
        accepted = re.search(r'case "\$TRIGGER_SCOPE" in\n(.*?)\n    \*\)', ENDPOINT.read_text(), re.S)
        scopes = re.findall(r"^    ([a-z-]+)\) SCOPE_CODE=", accepted.group(1), re.M)
        self.assertEqual(len(scopes), 13)
        keys = re.search(r"^MONITOR_REQUEST_KEYS=\((.*?)\)", SOURCE, re.S | re.M).group(1).split()
        self.assertEqual(sorted(keys), sorted(scopes))

    def test_a_full_run_is_asked_for_as_before(self):
        token = self.click("")
        self.assertEqual(self.mark(".monitor_web_trigger"), token)
        self.assertTrue(token.endswith(".7246.0"))
        self.assertEqual([path.name for path in self.triggers.iterdir()], [".monitor_web_trigger"])

    def test_the_second_click_on_one_page_takes_the_place_of_the_first(self):
        self.click("bgp")
        last = self.click("bgp")
        self.daemon(iterations=3)
        self.assertEqual(self.ran("monitor.sh"), 1)
        self.assertEqual(self.mark(".last_monitor_trigger_check.bgp"), last)

    def test_a_page_that_keeps_failing_does_not_hold_up_the_others(self):
        self.click("evpn-mh")
        self.click("bgp")
        script = self.install / "monitor.sh"
        script.write_text(COLLECTOR.replace(
            'status=$(cat', '[[ "${2-}" != evpn-mh ]] || echo 1 > "$NFA_TEST_CONTROL/$name.status"\n'
            '[[ "${2-}" == evpn-mh ]] || rm -f "$NFA_TEST_CONTROL/$name.status"\nstatus=$(cat'), encoding="utf-8")
        errors = self.daemon(iterations=self.ROUNDS_FOR_THREE_TRIES,
                             NFA_TRIGGER_LOOP_SLEEP_SECONDS=self.PAUSE_FOR_THREE_TRIES)
        lines = self.calls.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[:2], ["monitor.sh --only evpn-mh", "monitor.sh --only bgp"])
        self.assertEqual(lines.count("monitor.sh --only evpn-mh"), 3, errors)
        self.assertEqual(lines.count("monitor.sh --only bgp"), 1)
        self.assertEqual(errors.count("the request is given up"), 1, errors)
        self.assertEqual(list(self.triggers.glob("*.retry")), [])

    def test_a_config_collector_that_is_busy_is_not_a_try(self):
        # get-configs.sh answers 75 when another collection holds its lock.
        self.request(".configs_web_trigger", CONFIG_REQUEST)
        self.fails("get-configs.sh", status=75)
        errors = self.daemon(iterations=4, NFA_TRIGGER_MAX_ATTEMPTS="1", NFA_TRIGGER_LOOP_SLEEP_SECONDS="0.6")
        # One try is allowed here, and the collector was asked more often.
        self.assertGreaterEqual(self.ran("get-configs.sh"), 2, errors)
        self.assertNotIn("given up", errors)
        self.assertIsNone(self.mark(".last_configs_trigger_check"))

    # -- what the page that asked for a config collection is told ----------

    def configs_page(self, method="GET", request=""):
        """The endpoint the Dev Conf page asks, behind an open door."""
        served = self.web / "trigger-configs.sh"
        if not served.exists():
            source = CONFIGS_ENDPOINT.read_text(encoding="utf-8")
            self.assertEqual(source.count('TRIGGER_DIR="/var/lib/nfa/triggers"'), 1)
            served.write_text(source.replace(
                'TRIGGER_DIR="/var/lib/nfa/triggers"', f'TRIGGER_DIR="{self.triggers}"'), encoding="utf-8")
            (self.web / "auth-guard.sh").write_text("require_admin() { :; }\n", encoding="utf-8")
        answer = subprocess.run(
            ["bash", str(served)], capture_output=True, text=True, timeout=30,
            env=dict(self.env, REQUEST_METHOD=method, QUERY_STRING=f"request={request}" if request else ""))
        self.assertEqual((answer.returncode, answer.stderr), (0, ""), answer.stdout)
        return json.loads(answer.stdout.split("\n\n", 1)[1])

    def test_the_page_is_told_that_its_config_collection_worked(self):
        self.assertEqual(self.configs_page()["status"], "none")
        clicked = self.configs_page("POST")
        self.assertEqual(clicked["status"], "started")
        self.assertEqual(self.mark(".configs_web_trigger"), clicked["request"])
        self.assertEqual(self.configs_page(request=clicked["request"])["status"], "queued")
        # What the page is told while the switches are read.
        (self.install / "get-configs.sh").write_text(COLLECTOR.replace(
            'exit "$status"', 'cp "$NFA_TRIGGER_TOKEN_DIR/.configs_web_status" "$NFA_TEST_CONTROL/during"\n'
            'exit "$status"'), encoding="utf-8")
        self.daemon()
        self.assertIn("state=running\nattempt=1\nattempts=3\n", (self.control / "during").read_text())
        told = self.configs_page(request=clicked["request"])
        self.assertEqual((told["status"], told["request"], told["attempt"]), ("success", clicked["request"], 1))
        self.assertLess(abs(time.time() - told["updated_at"]), 60)
        # The page that is opened later asks without a request of its own.
        self.assertEqual(self.configs_page()["status"], "success")
        # The next click is not answered with the result of this one.
        again = self.configs_page("POST")
        self.assertEqual(self.configs_page(request=again["request"])["status"], "queued")
        # A later click takes the place of an earlier one and collects the same.
        self.daemon()
        self.assertEqual(self.configs_page(request=clicked["request"])["request"], again["request"])

    def test_the_page_is_told_which_switches_were_not_collected(self):
        (self.install / "get-configs.sh").write_text(
            '#!/bin/sh\necho "NV set command export failed for leaf-07; last-known-good copy kept" >&2\n'
            'echo "Not collected from 1 of 55 device(s): \\"leaf-07\\" \\\\. Their last good files were kept." >&2\n'
            'exit 1\n', encoding="utf-8")
        self.request(".configs_web_trigger", CONFIG_REQUEST)
        cause = 'Not collected from 1 of 55 device(s): "leaf-07" \\. Their last good files were kept.'
        for attempt, state in ((1, "retrying"), (2, "retrying"), (3, "failure")):
            with self.subTest(attempt=attempt):
                self.daemon(NFA_CONFIG_RETRY_BASE_SECONDS="40", NFA_CONFIG_RETRY_MAX_SECONDS="300")
                told = self.configs_page(request=CONFIG_REQUEST)
                self.assertEqual((told["status"], told["attempt"], told["attempts"]), (state, attempt, 3))
                self.assertEqual(told["detail"], cause)
                if state == "retrying":
                    self.assertIn(told["retry_in"], range(30, 41))
                else:
                    self.assertEqual(told["retry_in"], 0)

    def test_the_page_is_told_when_another_collection_runs(self):
        self.request(".configs_web_trigger", CONFIG_REQUEST)
        self.fails("get-configs.sh", status=75)
        self.daemon(NFA_CONFIG_RETRY_BASE_SECONDS="40", NFA_CONFIG_RETRY_MAX_SECONDS="300")
        told = self.configs_page(request=CONFIG_REQUEST)
        self.assertEqual((told["status"], told["attempt"], told["detail"]), ("waiting", 0, ""))
        self.assertIn(told["retry_in"], range(30, 41))

    def test_a_request_given_up_before_a_restart_is_not_reported_as_running(self):
        self.request(".configs_web_trigger", CONFIG_REQUEST)
        self.request(".last_configs_trigger_check.retry", f"{CONFIG_REQUEST} 3")
        self.request(".configs_web_status", f"request={CONFIG_REQUEST}\nstate=running\nattempt=3\nattempts=3")
        self.assertEqual(self.configs_page(request=CONFIG_REQUEST)["status"], "running")
        self.daemon()
        self.assertFalse(self.calls.exists())
        self.assertEqual(self.configs_page(request=CONFIG_REQUEST)["status"], "failure")

    def test_the_collector_names_the_switches_it_did_not_read(self):
        lines = GET_CONFIGS.read_text(encoding="utf-8")
        summary = "\n".join(re.search(rf"^{name}\(\) \{{.*?^\}}$", lines, re.S | re.M).group(0)
                            for name in ("config_collection_incomplete_summary", "first_failure_reason"))
        status = self.control / "status"
        status.mkdir()
        script = summary + '''
declare -A CONFIG_HOSTNAMES_SEEN=()
for name in "$@"; do CONFIG_HOSTNAMES_SEEN[$name]=10.0.0.1; done
config_collection_incomplete_summary "$NFA_TEST_CONTROL"
'''
        names = [f"leaf-{number:02d}" for number in range(1, 9)]

        def summary_of(*complete):
            for path in status.iterdir():
                path.unlink()
            for name in complete:
                (status / f"{name}.yaml.ok").touch()
                (status / f"{name}.set.ok").touch()
            return subprocess.run(["bash", "-c", script, "bash", *names], env=self.env, text=True,
                                  capture_output=True, check=True, timeout=30).stdout

        self.assertEqual(summary_of(*names), "")
        self.assertEqual(summary_of(*names[2:]), "Not collected from 2 of 8 device(s): leaf-01, leaf-02. "
                                                 "Their last good files were kept.\n")
        self.assertEqual(summary_of(names[0]), "Not collected from 7 of 8 device(s): leaf-02, leaf-03, leaf-04, "
                                               "leaf-05, leaf-06 and 2 more. Their last good files were kept.\n")
        # A switch that gave only one of its two files counts as well.
        summary_of(*names)
        (status / "leaf-03.set.ok").unlink()
        partly = subprocess.run(["bash", "-c", script, "bash", *names], env=self.env, text=True,
                                capture_output=True, check=True, timeout=30).stdout
        self.assertIn("1 of 8 device(s): leaf-03.", partly)


if __name__ == "__main__":
    unittest.main()
