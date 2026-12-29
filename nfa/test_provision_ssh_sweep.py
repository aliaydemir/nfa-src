"""Discovery asks all switches in one sudo session.

sudo writes every call with its whole command into the login log of the server.
"""
import json
import os
import subprocess
import time
import types
from unittest import mock

from nfa.test_dhcp_multi_pool import ApiFixture, extract_source

SUDO = """#!/bin/bash
echo "$*" >> "$SWEEP/sudo.log"
[ -e "$SWEEP/denied" ] && { echo "sudo: a password is required" >&2; exit 1; }
[ "$1 $2" = "-u collector" ] && shift 2 && exec "$@"
"""
SSH = """#!/bin/bash
[[ "${@: -2:1}" = *hangs ]] && exec sleep 30
[[ "${@: -2:1}" = *slow ]] && { echo x >> "$SWEEP/slow"; sleep 0.5; }
[[ "${@: -2:1}" = *closed ]] && { echo "ssh: connect to host: Connection refused" >&2; exit 255; }
printf '%s\\n' "${@: -2:1}" "${@: -1}" "$(cat)"
"""


class SshSweepTests(ApiFixture):
    def setUp(self):
        super().setUp()
        folder = self.root / "sweep-bin"
        folder.mkdir()
        for name, text in (("sudo", SUDO), ("ssh", SSH)):
            (folder / name).write_text(text)
            (folder / name).chmod(0o755)
        environ = mock.patch.dict(os.environ, SWEEP=str(self.root), PATH=f"{folder}:{os.environ['PATH']}")
        environ.start()
        self.addCleanup(environ.stop)
        self.api.update(NFA_USER="collector", json=json, os=os, subprocess=subprocess)
        for name in ("SSH_SWEEP", "ssh_sweep"):
            exec(extract_source(name), self.api)

    def sweep(self, targets, command="echo NFA_OK", **options):
        return {key: tuple(answer) for key, *answer in self.api["ssh_sweep"](targets, command, **options)}

    def test_one_sudo_call_whatever_the_number_of_switches(self):
        command = "echo NFA_OK; printf 'A=%s\\n' \"$(hostname)\"; test -f '/etc/x y' && echo ü"
        targets = {f"192.0.2.{n}": f"cumulus@192.0.2.{n}" for n in range(1, 61)}
        answers = self.sweep(targets, command)
        self.assertEqual(answers, {ip: (0, f"{target}\n{command}\n\n", "") for ip, target in targets.items()})
        log = (self.root / "sudo.log").read_text()
        self.assertEqual(log.count("-u collector"), 1)
        self.assertNotIn("192.0.2.", log)
        self.assertNotIn("NFA_OK", log)

    def test_a_switch_that_hangs_holds_up_nobody(self):
        started = time.monotonic()
        answers = self.sweep({"a": "x@hangs", "b": "x@b", "c": "x@closed"}, timeout=1)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(answers["a"], (None, "", ""))
        self.assertEqual(answers["b"][0], 0)
        self.assertEqual(answers["c"], (255, "", "ssh: connect to host: Connection refused\n"))

    def test_the_rest_is_not_asked_when_nobody_waits_any_more(self):
        sweep = self.api["ssh_sweep"]({str(n): "x@slow" for n in range(200)}, "true")
        next(sweep)
        sweep.close()
        self.assertLess(len((self.root / "slow").read_text().split()), 70)

    def test_no_answers_when_sudo_refuses(self):
        (self.root / "denied").touch()
        self.assertEqual(self.sweep({str(n): "x@" + "y" * 90 for n in range(3000)}), {})
        self.assertEqual(self.sweep({}), {})


class UpgradeJobsFolderTests(ApiFixture):
    """The scheduler looks at this folder twice a minute."""

    def test_sudo_only_when_the_folder_is_wrong(self):
        folder = self.root / "upgrade-jobs"
        folder.mkdir()
        info = folder.stat()
        self.api.update(
            os=os, NFA_USER="collector", UPGRADE_JOBS_DIR=str(folder),
            pwd=types.SimpleNamespace(getpwnam=lambda name: types.SimpleNamespace(pw_uid=info.st_uid)),
            grp=types.SimpleNamespace(getgrnam=lambda name: types.SimpleNamespace(gr_gid=info.st_gid)))
        exec(extract_source("ensure_upgrade_jobs_dir"), self.api)
        # setgid: what a page of the container (root) makes there is of the scheduler's group, too
        for mode, calls in ((0o2775, 0), (0o775, 2), (0o755, 2)):
            folder.chmod(mode)
            with mock.patch("subprocess.run") as run:
                self.api["ensure_upgrade_jobs_dir"]()
            self.assertEqual(run.call_count, calls, oct(mode))
        self.api["grp"].getgrnam = lambda name: types.SimpleNamespace(gr_gid=info.st_gid + 1)
        folder.chmod(0o2775)
        with mock.patch("subprocess.run") as run:
            self.api["ensure_upgrade_jobs_dir"]()
        self.assertEqual([call.args[0][:3] for call in run.call_args_list],
                         [["sudo", "chown", "collector:www-data"], ["sudo", "chmod", "2775"]])
