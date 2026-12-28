#!/usr/bin/env python3
"""`sudo nfa`, or `nfa` in a root shell of the container.

Root has no key for the switches, so the scan reported every one of them as
down. Run before the first scheduled run of a boot it also made the lock file,
and every scheduled run after it ended there: "Permission denied", in the mail
of cron, until the next restart.
"""

import contextlib
import fcntl
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


class RunByRootTests(unittest.TestCase):
    def goes_on_as(self, path, euid, users):
        """What the step does for this caller; ``users`` are the accounts with their numbers."""
        step = re.search(r"^if \(\( EUID == 0 \)\) && .*?^fi$", read(path), re.S | re.M).group(0)
        script = (
            f'who={euid}\nid() {{ case "$2" in {" ".join(f"{n}) echo {u};;" for n, u in users.items())} *) return 1;; esac; }}\n'
            'getent() { echo "$2:x:1000:1000::/srv/$2:/bin/bash"; }\n'
            'runuser() { printf "%s\\n" "$@"; }\n'
            + step.replace("EUID", "who").replace("exec /usr/sbin/runuser", "runuser")
            + "\n")
        answer = subprocess.run(["bash", "-c", script, "/usr/local/bin/tool", "-", "two words"],
                                env=dict(os.environ, NFA_USER="noc", env_skip_predictive="true"),
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(answer.stderr, "")
        return answer.stdout.splitlines()

    def test_root_goes_on_as_the_user_of_the_schedule(self):
        for path in ("bin/nfa", "bin/get-conf"):
            with self.subTest(path=path):
                told = self.goes_on_as(path, 0, {"noc": 1000})
                self.assertEqual(told[:7], ["-u", "noc", "--", "env", "HOME=/srv/noc", "USER=noc", "LOGNAME=noc"])
                self.assertEqual(told[-3:], ["/usr/local/bin/tool", "-", "two words"])

    def test_what_root_asked_for_goes_along(self):
        """The configuration has taken the place of the variable by then."""
        self.assertIn("SKIP_PREDICTIVE=true", self.goes_on_as("bin/nfa", 0, {"noc": 1000}))

    def test_the_crontab_of_root_finds_the_program(self):
        """Its PATH is /usr/bin:/bin."""
        for path in ("bin/nfa", "bin/get-conf"):
            self.assertIn("    exec /usr/sbin/runuser -u", read(path))

    def test_everybody_else_stays_who_they_are(self):
        for path in ("bin/nfa", "bin/get-conf"):
            for name, euid, users in (("the user", 1000, {"noc": 1000}), ("installed for root", 0, {"noc": 0}),
                                      ("an account that is gone", 0, {})):
                with self.subTest(path=path, caller=name):
                    self.assertEqual(self.goes_on_as(path, euid, users), [])

    def test_it_is_decided_before_the_lock_and_before_a_file_is_written(self):
        source = read("bin/nfa")
        self.assertLess(source.index("exec /usr/sbin/runuser"), source.index("NFA_PRIV=()"))
        self.assertLess(source.index("exec /usr/sbin/runuser"), source.index('exec 9>"$LOCK_FILE"'))


@unittest.skipIf(os.geteuid() == 0, "root may write every file")
class LockFileOfAnotherTests(unittest.TestCase):
    """A lock file that cannot be written can still be locked."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.lock = self.root / "nfa-monitor.lock"
        self.lock.touch()
        self.lock.chmod(0o444)

    @contextlib.contextmanager
    def held(self):
        """Another run has the lock."""
        with self.lock.open(encoding="utf-8") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            yield

    def scheduled_run(self):
        nfa = self.root / "nfa"
        nfa.mkdir(exist_ok=True)
        (self.root / "www").mkdir(exist_ok=True)

        def stub(path, body):
            path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IXUSR)

        stub(self.root / "nfa-config", f"echo 'NFA_DIR={nfa}'\necho 'WEB_ROOT={self.root}/www'\n"
             f"echo 'NFA_USER={os.environ.get('USER', 'nobody')}'\n")
        for stage in ("assets.sh", "check-lldp.sh", "monitor.sh", "fabric-scan.sh"):
            # A real monitor clears the report-state marker on success.
            stub(nfa / stage, "rm -f monitor-results/.nfa-stale\n")
        (nfa / "check_alerts.py").write_text("", encoding="utf-8")
        return subprocess.run(["bash", str(ROOT / "bin" / "nfa")], cwd=nfa, capture_output=True, text=True, timeout=60,
                              env=dict(os.environ, NFA_CONFIG_HELPER=str(self.root / "nfa-config"),
                                       NFA_MONITOR_LOCK_FILE=str(self.lock), NFA_AI_ANALYZER="/nonexistent"))

    def test_the_schedule_goes_on(self):
        completed = self.scheduled_run()
        self.assertEqual((completed.returncode, completed.stderr), (0, ""))
        with self.held():
            self.assertEqual(self.scheduled_run().returncode, 75, "it must still see that another run holds the lock")

    def test_so_do_a_request_of_the_page_the_fabric_scan_and_an_update(self):
        function = re.search(r"^run_under_monitor_lock\(\) \{\n.*?^\}\n", read("bin/nfa-trigger"), re.S | re.M).group(0)
        scan = re.search(r'^if \[\[ "\$global_lock_is_inherited" != "true" \]\]; then\n.*?^fi\n',
                         read("nfa/fabric-scan.sh"), re.S | re.M).group(0)
        own = re.search(r'^\{ exec 8>"\$LOCK_FILE".*?^if ! flock -n 8; then\n.*?^fi\n',
                        read("nfa/fabric-scan.sh"), re.S | re.M).group(0)
        configurations = re.search(r"^acquire_config_collection_lock\(\) \{\n.*?^\}\n",
                                   read("nfa/get-configs.sh"), re.S | re.M).group(0)
        update = re.search(r"^acquire_update_process_lock\(\) \{\n.*?^\}\n", read("install.sh"), re.S | re.M).group(0)
        for name, script in (("page", f'MONITOR_LOCK_FILE="$0"\n{function}run_under_monitor_lock echo ran'),
                             ("scan", f'NFA_MONITOR_LOCK_FILE="$0"\n{scan}echo ran'),
                             ("scan, its own lock", f'LOCK_FILE="$0"\n{own}echo ran'),
                             ("configurations", f'NFA_GET_CONFIGS_LOCK_FILE="$0"\n{configurations}'
                                                'acquire_config_collection_lock && echo ran'),
                             ("update", 'NFA_MONITOR_LOCK_FILE="$0" NFA_UPDATE_LOCK_TIMEOUT=1 UPDATE_PROCESS_LOCK_FD=""\n'
                                        f'{update}acquire_update_process_lock > /dev/null && echo ran || exit 75')):
            def ask():
                answer = subprocess.run(["bash", "-c", script, str(self.lock)], capture_output=True, text=True, timeout=10)
                return answer.returncode, answer.stdout

            with self.subTest(caller=name):
                self.assertEqual(ask(), (0, "ran\n"))
                with self.held():
                    self.assertEqual(ask(), (75, ""))


if __name__ == "__main__":
    unittest.main()
