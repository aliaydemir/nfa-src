#!/usr/bin/env python3
"""A native update does not end a running deploy, diff or device upgrade.

Fabric Deploy, Diff, Generate and the port bounce of a migration are detached
jobs of the web service, and systemd ends everything in the cgroup of
fcgiwrap.service when the installer restarts it. The jobs keep
.locks/fabric-api.lock until they end; the installer waits for that lock
before it stops anything, and once more when the web requests are drained.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
WAITING = "  Waiting for a running deploy, diff, generate or device upgrade to finish..."
STILL_RUNNING = ("[!] A deploy, diff, generate or device upgrade is still running; update was "
                 "not started. Run it again when that has finished.")

PRELUDE = r"""
export NFA_INSTALL_LIB_ONLY=true
source "$INSTALL_SH"
NFA_TEST_NO_SUDO=true
INSTALL_MODE=update
nginx() { :; }
pgrep() { return 1; }
"""


@unittest.skipUnless(shutil.which("flock"), "flock is required")
class UpdateWaitsForFabricJobTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-fabric-job-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.web = self.root / "html"
        (self.web / ".locks").mkdir(parents=True)
        self.lock = self.web / ".locks/fabric-api.lock"

    def hold(self, seconds, *, shared=False):
        self.lock.touch()
        job = subprocess.Popen(
            ["bash", "-c", 'exec 9>>"$1"; flock $3 9; echo held; sleep "$2"', "_",
             str(self.lock), str(seconds), "-s" if shared else "-x"],
            stdout=subprocess.PIPE, text=True)
        self.addCleanup(job.stdout.close)
        self.addCleanup(job.wait)
        self.addCleanup(job.kill)
        self.assertEqual(job.stdout.readline(), "held\n")
        return job

    def run_install(self, body, **env):
        return subprocess.run(
            ["bash", "-c", PRELUDE + body], cwd=self.root, text=True, capture_output=True,
            timeout=60, env=dict(os.environ, INSTALL_SH=str(ROOT / "install.sh"),
                                 WEB_ROOT=str(self.web), **env))

    def test_the_update_waits_until_the_playbook_has_ended(self):
        job = self.hold(1)
        result = self.run_install("status=0; wait_for_fabric_job || status=$?; echo \"STATUS=$status\"")
        self.assertEqual(result.stdout.splitlines(), [WAITING, "STATUS=0"], result.stderr)
        self.assertEqual(job.poll(), 0)

    def test_a_playbook_that_does_not_end_stops_the_update_before_it_begins(self):
        self.hold(60)
        result = self.run_install("status=0; wait_for_fabric_job || status=$?; echo \"STATUS=$status\"",
                                  NFA_UPDATE_LOCK_TIMEOUT="1")
        self.assertEqual(result.stdout.splitlines(), [WAITING, "STATUS=1"])
        self.assertEqual(result.stderr.splitlines(), [STILL_RUNNING])

    def test_nothing_running_is_no_wait(self):
        # Single devices take the lock shared: their workers have locks of their own.
        for case in ("no lock folder", "no lock", "free lock", "shared lock"):
            with self.subTest(case=case):
                if case == "no lock folder":
                    self.lock.parent.rmdir()
                elif case == "no lock":
                    self.lock.parent.mkdir()
                elif case == "free lock":
                    self.lock.touch()
                else:
                    self.hold(60, shared=True)
                result = self.run_install("status=0; wait_for_fabric_job || status=$?; echo \"STATUS=$status\"")
                self.assertEqual((result.stdout, result.stderr), ("STATUS=0\n", ""))
                self.assertEqual(self.lock.exists(), case in ("free lock", "shared lock"))

    def test_a_job_started_while_the_requests_were_drained_is_waited_for(self):
        # The lock is taken by the last request, after the first check.
        body = """
            systemctl() { [[ "$1" == is-active ]] || echo "$*" >> services; }
            pgrep() { [[ "${!#}" == "$WEB_ROOT/ansible-api.sh" && ! -e drained ]] && echo 4101; }
            ps() { [[ "$2" == 4101 ]] && echo "/bin/bash $WEB_ROOT/ansible-api.sh" || echo 1; }
            sleep() {
                if [[ ! -e drained ]]; then
                    touch drained
                    (exec 9>>"$LOCK"; flock 9; exec sleep 60 >/dev/null 2>&1) & echo "$!" > job
                    until ! flock -n "$LOCK" true; do command sleep 0.05; done
                else
                    command sleep "$1"
                fi
            }
            status=0; quiesce_update_web || status=$?; echo "STATUS=$status"
            kill "$(cat job)"
        """
        result = self.run_install(body, LOCK=str(self.lock), NFA_UPDATE_LOCK_TIMEOUT="2",
                                  NFA_PROC_ROOT=str(self.root / "proc"))
        self.assertEqual(result.stdout.splitlines(), [
            "  Web requests paused for update", WAITING, "STATUS=1"], result.stderr)
        self.assertIn(STILL_RUNNING, result.stderr)
        # The web UI comes back: nothing of the installation was changed.
        self.assertEqual((self.root / "services").read_text(), "stop nginx\nstart nginx\n")

    def test_the_first_wait_is_before_anything_is_stopped(self):
        armed = INSTALL.index("    trap 'nfa_install_exit_handler $?' EXIT")
        wait = INSTALL.index("    wait_for_fabric_job || exit 1\n", armed)
        stop = INSTALL.index("    _UPDATE_PROCESSES_STOPPED=false\n", armed)
        self.assertLess(wait, stop)
        self.assertLess(stop, INSTALL.index("    quiesce_update_web || exit 1", stop))


if __name__ == "__main__":
    unittest.main()
