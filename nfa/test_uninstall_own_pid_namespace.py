#!/usr/bin/env python3
"""A native uninstall leaves the processes of an NFA container on the host alone.

The container runs its programs under the paths of the native installation, and
pgrep and pkill on the host see them. uninstall.sh ended the container's trigger
daemon, collections and AI analysis with its own; where the container started
them again at once, the uninstall also stopped with "NFA background writers did
not quiesce". install.sh had the same fault (test_install_own_pid_namespace.py).
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
UNINSTALL = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
HOST = "pid:[4026531836]"
CONTAINER = "pid:[4026532617]"

# From the process helper to the call of quiesce_nfa_writers, as it stands.
STOP_STEP = UNINSTALL[UNINSTALL.index("own_namespace_pgrep() {"):
                      UNINSTALL.index("\nif ! quiesce_nfa_writers; then")]

PRELUDE = r"""
set -u -o pipefail
run() { if $DRY_RUN; then echo "DRY-RUN  $*"; else eval "$@"; fi; }
sudo() { echo "sudo $1" >> "$CALLS"; "$@"; }
link() { mkdir -p "$NFA_PROC_ROOT/$1/ns" && ln -s "$2" "$NFA_PROC_ROOT/$1/ns/pid"; }
alive() { [[ "$(ps -o stat= -p "$1" 2>/dev/null)" == [!Z]* ]]; }
# The daemon of both installations, as pgrep -f finds it for these patterns.
pgrep() {
    local pid
    [[ "$1" != -P ]] || return 1
    case "${!#}" in
        *nfa-trigger*) for pid in $DAEMONS; do alive "$pid" && echo "$pid"; done ;;
    esac
}
NFA_INSTALL_DIR=/home/tester/nfa
WEB_ROOT=/var/www/html
sleep 60 & native=$!
sleep 60 & container=$!
DAEMONS="$native $container"
"""


class UninstallNamespaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-uninstall-ns-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def run_step(self, links, *, dry_run=False, tail=""):
        result = subprocess.run(
            ["bash", "-c", PRELUDE + links + STOP_STEP + r"""
            quiesce_nfa_writers; echo "QUIESCED=$?"
            for name in native container; do alive "${!name}" && echo "ALIVE=$name"; done
            """ + tail + "\nkill \"$native\" \"$container\" 2>/dev/null; exit 0\n"],
            cwd=self.root, text=True, capture_output=True, timeout=60,
            env=dict(os.environ, NFA_PROC_ROOT=str(self.root / "proc"), CALLS=str(self.root / "calls"),
                     DRY_RUN="true" if dry_run else "false"))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_only_the_native_daemon_is_stopped(self):
        lines = self.run_step(f'link $$ "{HOST}"; link $native "{HOST}"; link $container "{CONTAINER}"\n')
        self.assertEqual(lines, ["  killed nfa-trigger", "QUIESCED=0", "ALIVE=container"])

    def test_a_container_alone_is_not_touched_and_does_not_hold_up_the_uninstall(self):
        lines = self.run_step(f'link $$ "{HOST}"; link $native "{CONTAINER}"; link $container "{CONTAINER}"\n')
        self.assertEqual(lines, ["QUIESCED=0", "ALIVE=native", "ALIVE=container"])

    def test_the_link_of_another_users_process_is_read_as_root(self):
        # Workers of the web service run as www-data; one nobody can read is left alone.
        lines = self.run_step(
            f'link $$ "{HOST}"; sudo() {{ if [[ "$1" == readlink ]]; then '
            f'[[ "$2" == */$native/* ]] && echo "{HOST}"; else "$@"; fi; }}\n')
        self.assertEqual(lines, ["  killed nfa-trigger", "QUIESCED=0", "ALIVE=container"])

    def test_without_procfs_every_match_counts_as_before(self):
        lines = self.run_step("")
        self.assertEqual(lines, ["  killed nfa-trigger", "QUIESCED=0"])

    def test_a_dry_run_stops_nothing(self):
        lines = self.run_step(f'link $$ "{HOST}"; link $native "{HOST}"; link $container "{CONTAINER}"\n',
                              dry_run=True)
        self.assertEqual(lines[-3:], ["QUIESCED=0", "ALIVE=native", "ALIVE=container"])
        self.assertRegex(lines[0], r"^DRY-RUN  sudo kill \d+ +2>/dev/null \|\| true$")
        self.assertIn("DRY-RUN  stop the processes of this host that match: nfa-trigger", lines)

    def test_no_kill_by_name_is_left(self):
        code = [line for line in UNINSTALL.splitlines() if not line.lstrip().startswith("#")]
        self.assertEqual([line for line in code if "pkill" in line], [])
        self.assertEqual([line.strip() for line in code if "pgrep -f" in line],
                         ['done < <(pgrep -f -- "$1" 2>/dev/null || true)'])


if __name__ == "__main__":
    unittest.main()
