#!/usr/bin/env python3
"""A native update waits for a running AI analysis while the web UI is up.

The installer stops nginx and then waits until every web request has ended.
An AI analysis is one of them: it starts by itself every hour and takes
minutes, and an update that met one kept all pages down until the provider had
answered. The installer now waits for it before it stops anything. The drain
after the stop stays as it was, for whatever starts in between.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
WAITING = "  Waiting for a running AI analysis or answer to finish..."

# pgrep answers from one line of the file "looks" at each look for ai-api.sh,
# the last line for good. A sleep lets the clock of the installer go on.
PRELUDE = r"""
export NFA_INSTALL_LIB_ONLY=true
source "$INSTALL_SH"
NFA_TEST_NO_SUDO=true
INSTALL_MODE=update
nginx() { :; }
systemctl() { [[ "$1" == is-active ]] || echo "systemctl $*"; }
ps() { [[ "$4" == args= ]] && echo "bash $WEB_ROOT/ai-api.sh" || echo 1; }
pgrep() {
    local pids rest
    [[ "${!#}" == "$WEB_ROOT/ai-api.sh" && -s looks ]] || return 1
    { IFS= read -r pids; rest=$(cat); } < looks
    [[ -z "$rest" ]] || printf '%s\n' "$rest" > looks
    [[ "$pids" != none ]] && printf '%s\n' $pids
}
sleep() { echo "sleep $1"; SECONDS=$((SECONDS + $1)); }
"""


class UpdateWaitsForAiRequestTests(unittest.TestCase):
    def run_install(self, body, *looks, **env):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-ai-request-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "html").mkdir()
        (root / "looks").write_text("".join(look + "\n" for look in looks))
        result = subprocess.run(
            ["bash", "-c", PRELUDE + body], cwd=root, text=True, capture_output=True, timeout=30,
            env=dict(os.environ, INSTALL_SH=str(ROOT / "install.sh"), WEB_ROOT=str(root / "html"),
                     NFA_INSTALL_DIR=str(root / "nfa"), NFA_PROC_ROOT=str(root / "proc"), **env))
        self.assertEqual(result.stderr, "")
        return result.stdout.splitlines()

    def stop_block(self):
        """What the update does from its first wait until the web requests are drained."""
        start = INSTALL.index("    # Wait while the web UI is still up")
        end = "    quiesce_update_web || exit 1\n"
        return "set -e\n" + INSTALL[start:INSTALL.index(end, start) + len(end)]

    def test_nginx_is_stopped_when_the_analysis_has_ended(self):
        self.assertEqual(self.run_install(self.stop_block(), "4101", "4101", "none"), [
            WAITING, "sleep 2", "sleep 2",
            "systemctl stop nginx", "  Web requests paused for update"])

    def test_an_analysis_that_starts_after_the_wait_is_still_drained(self):
        self.assertEqual(self.run_install(self.stop_block(), "none", "4101", "none"), [
            "systemctl stop nginx", "  Web requests paused for update", "sleep 1"])

    def test_requests_that_start_during_the_wait_do_not_prolong_it(self):
        lines = self.run_install("wait_for_ai_requests", "4101 4102", "4102 4103", "4103 4104")
        self.assertEqual(lines, [WAITING, "sleep 2", "sleep 2"])

    def test_nothing_running_is_no_wait(self):
        self.assertEqual(self.run_install("wait_for_ai_requests", "none"), [])

    def test_one_that_does_not_end_is_left_to_the_drain(self):
        lines = self.run_install("wait_for_ai_requests; echo STATUS=$?", "4101", NFA_UPDATE_LOCK_TIMEOUT="5")
        self.assertEqual(lines, [WAITING, "sleep 2", "sleep 2", "sleep 2", "STATUS=0"])


if __name__ == "__main__":
    unittest.main()
