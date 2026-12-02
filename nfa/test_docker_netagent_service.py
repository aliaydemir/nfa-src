#!/usr/bin/env python3
"""NetAgent inside the NFA container.

No systemd runs there. docker/nfa-netagent-service starts NetAgent the way
NetAgent's own unit says, as the NFA user, and starts it again whenever it
ends; Setup's install job enables it and asks for a restart. The tests run
the real service script and the real job against a stand-in NetAgent.
"""

import io
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "html"))

import netagent_setup  # noqa: E402

SERVICE = ROOT / "docker" / "nfa-netagent-service"
ENTRYPOINT = (ROOT / "docker" / "docker-entrypoint.sh").read_text(encoding="utf-8")
DOCKERFILE = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
SETUP_API = (ROOT / "html" / "setup-api.sh").read_text(encoding="utf-8")
JOB = "0123456789abcdef0123456789abcdef"

# NetAgent as far as the container is concerned: a unit that names its
# environment and its start, and a service that runs until it is told to end.
STAND_IN = r'''#!/usr/bin/env python3
import os, signal, sys, time
here = os.path.dirname(os.path.abspath(__file__))
version = "__VERSION__"
if "--version" in sys.argv:
    print("netagent " + version)
elif "--print-service" in sys.argv:
    print("[Service]\nType=simple\nUser=x\nEnvironment=NETAGENT_DAEMON_ALIGN=1\n"
          "Environment=\"NETAGENT_BATCH_SIZE=20\"\n# Environment=NOT_THIS=1\n"
          "ExecStart=" + os.path.join(here, "netagent") + " --no-tty\nRestart=on-failure\n")
elif "--no-tty" in sys.argv:
    with open(os.path.join(here, "starts"), "a") as record:
        record.write("%s %d %s %s %s\n" % (version, os.getpid(), os.environ.get("NETAGENT_DAEMON_ALIGN"),
                                         os.environ.get("NETAGENT_BATCH_SIZE"), os.environ.get("NOT_THIS")))
    # A version that starts for --version and ends at once as a service.
    if version.endswith("-bad"):
        sys.exit(3)
    # A test leaves these files to say when the first line comes, or that none does.
    late = os.path.join(here, "first-line-after")
    time.sleep(float(open(late).read()) if os.path.exists(late) else 0)
    if not os.path.exists(os.path.join(here, "silent")):
        print("  Login:      admin / bootstrap", file=sys.stderr, flush=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    crash = os.path.join(here, "crash-once")
    if os.path.exists(crash):
        os.unlink(crash)
        sys.exit(3)
    while True:
        time.sleep(0.2)
'''
SETPRIV = '#!/bin/bash\nwhile [ $# -gt 0 ] && [ "$1" != "--" ]; do shift; done\nshift\nexec "$@"\n'


def archive(path, version):
    files = {"netagent": STAND_IN.replace("__VERSION__", version), "netagent_part2.py": "# part\n",
             "web/app.html": "app", "web/login.html": "login", "web/requester.html": "requester"}
    with tarfile.open(path, "w:gz") as packed:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), (0o755 if name == "netagent" else 0o644)
            packed.addfile(info, io.BytesIO(data))
    return str(path)


def wait_for(condition, seconds=20):
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.1)
    return condition()


@unittest.skipUnless(shutil.which("flock"), "the install job releases its slot with flock")
class ContainerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="nfa-netagent-svc.")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.directory = self.home / "netagent"
        self.directory.mkdir(parents=True)
        (self.home / ".nfa-state").mkdir()
        self.pidfile = self.root / "run" / "netagent.pid"
        self.pidfile.parent.mkdir()
        self.log = self.root / "log" / "netagent.log"
        self.config = self.root / "etc-netagent"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, body in (("setpriv", SETPRIV), ("chown", "#!/bin/bash\nexit 0\n"),
                           ("getent", '#!/bin/bash\necho "u:x:1:1::%s:/bin/bash"\n' % self.home)):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.home),
                        PATH="%s%s%s" % (self.bin, os.pathsep, os.environ["PATH"]),
                        NETAGENT_DIR=str(self.directory), NETAGENT_USER="u",
                        NETAGENT_PIDFILE=str(self.pidfile), NETAGENT_LOG_FILE=str(self.log),
                        NETAGENT_CONFIG_DIR=str(self.config), NETAGENT_RESTART_SECONDS="1",
                        NETAGENT_POLL_SECONDS="1", NETAGENT_START_PAUSE="0.3")
        self.service = subprocess.Popen(["bash", str(SERVICE)], env=self.env,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(self.stop_service)

    def stop_service(self):
        if self.service.poll() is None:
            self.service.terminate()
            try:
                self.service.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.service.kill()

    def install(self, version):
        active = self.home / ".nfa-state" / "netagent.active"
        active.mkdir(exist_ok=True)
        (active / "job_id").write_text(JOB + "\n")
        log = self.home / ".nfa-state" / "netagent.log"
        log.write_text("")
        script = netagent_setup.render_install_script(
            archive=archive(self.root / ("%s.tar.gz" % version), version), log=str(log),
            helper=str(ROOT / "html" / "netagent_setup.py"), destination=str(self.directory),
            active=str(active), pid=str(self.home / ".nfa-state" / "netagent.pid"), job=JOB,
            unit=str(self.root / "no-unit"), supervisor_pid=str(self.pidfile),
            service_log=str(self.log))
        result = subprocess.run(["bash", "-c", script], env=self.env, capture_output=True,
                                text=True, timeout=120)
        return result.returncode, log.read_text()

    def starts(self):
        record = self.directory / "starts"
        return record.read_text().splitlines() if record.exists() else []

    def running_pid(self):
        try:
            pid = int(self.pidfile.read_text())
            os.kill(pid, 0)
            return pid
        except (OSError, ValueError):
            return None


class ServiceTests(ContainerCase):
    def test_nothing_runs_until_an_install_enabled_it(self):
        shutil.copy(archive(self.root / "a.tar.gz", "1.0"), self.root / "x")
        (self.directory / "netagent").write_text(STAND_IN.replace("__VERSION__", "1.0"))
        (self.directory / "netagent").chmod(0o755)
        (self.directory / "netagent_part2.py").write_text("# part\n")
        time.sleep(2.5)
        self.assertEqual(self.starts(), [])
        self.assertFalse(self.pidfile.exists())

    def test_install_starts_netagent_the_way_its_unit_says(self):
        code, log = self.install("1.3.0")
        self.assertEqual(code, 0, log)
        self.assertIn("--- enabling NetAgent; the container starts it ---", log)
        self.assertRegex(log, r"--- NetAgent is running \(pid \d+\); what it printed at its start: ---")
        # What NetAgent printed when it started is shown, as its installer would.
        self.assertIn("  Login:      admin / bootstrap", log)
        self.assertTrue(log.endswith("__NFA_DONE__:0\n"))
        self.assertNotIn("--install", log)
        pid = self.running_pid()
        self.assertIsNotNone(pid)
        # The unit's environment and arguments; a commented line is no setting.
        self.assertEqual(self.starts(), ["1.3.0 %d 1 20 None" % pid])
        self.assertTrue((self.directory / ".nfa-service" / "enabled").exists())
        self.assertFalse((self.directory / ".nfa-service" / "restart").exists())
        # Its settings directory is a link into the volume.
        self.assertEqual(os.readlink(self.config), str(self.directory / ".etc"))

    def test_a_first_line_that_comes_late_is_waited_for(self):
        # Longer than the pause between two looks at the log.
        (self.directory / "first-line-after").write_text("1.5")
        code, log = self.install("1.3.0")
        self.assertEqual(code, 0, log)
        self.assertRegex(log, r"--- NetAgent is running \(pid \d+\); what it printed at its start: ---\n"
                              r"  Login:      admin / bootstrap\n__NFA_DONE__:0\n$")

    def test_only_what_the_new_netagent_printed_is_shown(self):
        self.install("1.3.0")
        with open(self.log, "a") as service_log:
            service_log.write("a line of the NetAgent that ran before\n")
        code, log = self.install("1.4.0")
        self.assertEqual(code, 0, log)
        self.assertNotIn("a line of the NetAgent that ran before", log)
        self.assertEqual(log.count("  Login:      admin / bootstrap"), 1)
        self.assertEqual(self.log.read_text().count("=== NetAgent start "), 2)

    def test_a_netagent_that_prints_nothing_is_reported_as_running(self):
        (self.directory / "silent").write_text("")
        self.env["NETAGENT_SAID_ATTEMPTS"] = "3"
        code, log = self.install("1.3.0")
        self.assertEqual(code, 0, log)
        self.assertRegex(log, r"--- NetAgent is running \(pid \d+\); it has printed nothing yet, see %s ---"
                              % re.escape(str(self.log)))
        self.assertNotIn("what it printed at its start", log)

    def test_a_version_the_container_cannot_keep_running_is_taken_back(self):
        self.install("1.3.0")
        self.env["NETAGENT_START_ATTEMPTS"] = "12"
        code, log = self.install("1.4.0-bad")
        self.assertEqual(code, 1, log)
        self.assertIn("\nnetagent 1.4.0-bad\n", log)
        self.assertIn("ERROR: the container did not start netagent 1.4.0-bad; the version that was "
                      "installed was put back and is started again; see %s" % self.log, log)
        self.assertEqual(sorted(path.name for path in self.directory.iterdir()
                                if path.name.startswith((".nfa-new.", ".nfa-old."))), [])
        self.assertIn('version = "1.3.0"', (self.directory / "netagent").read_text())
        # The container runs what was installed before again.
        self.assertTrue(wait_for(lambda: self.running_pid() is not None
                                 and self.starts()[-1].startswith("1.3.0 %d " % self.running_pid())))

    def test_upgrade_ends_the_running_netagent_and_the_new_one_starts_at_once(self):
        self.install("1.3.0")
        first = self.running_pid()
        began = time.time()
        code, log = self.install("1.4.0")
        self.assertEqual(code, 0, log)
        second = self.running_pid()
        self.assertNotIn(second, (None, first))
        self.assertEqual([line.split()[0] for line in self.starts()], ["1.3.0", "1.4.0"])
        # Not after the restart delay of a failure, and the first one is gone.
        self.assertLess(time.time() - began, 15)
        with self.assertRaises(OSError):
            os.kill(first, 0)

    def test_netagent_that_ends_is_started_again(self):
        self.install("1.3.0")
        first = self.running_pid()
        # What the Restart button of its web UI does: end with a failure.
        (self.directory / "crash-once").write_text("")
        os.kill(first, signal.SIGTERM)
        self.assertTrue(wait_for(lambda: len(self.starts()) >= 3))
        self.assertTrue(wait_for(lambda: self.running_pid() not in (None, first)))

    def test_removed_service_is_not_started_again(self):
        self.install("1.3.0")
        pid = self.running_pid()
        (self.directory / ".nfa-service" / "enabled").unlink()
        os.kill(pid, signal.SIGTERM)
        self.assertTrue(wait_for(lambda: not self.pidfile.exists()))
        time.sleep(2.5)
        self.assertEqual(len(self.starts()), 1)
        self.assertIsNone(self.running_pid())

    def test_stopping_the_container_ends_netagent(self):
        self.install("1.3.0")
        pid = self.running_pid()
        self.stop_service()
        self.assertEqual(self.service.returncode, 0)
        self.assertTrue(wait_for(lambda: self._gone(pid)))

    @staticmethod
    def _gone(pid):
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        return False


class WiringTests(unittest.TestCase):
    def test_image_carries_the_service_and_the_entrypoint_starts_it(self):
        self.assertIn("COPY --chown=root:root docker/nfa-netagent-service "
                      "/usr/local/libexec/nfa-netagent-service\n", DOCKERFILE)
        self.assertIn("RUN chmod 0755 /usr/local/libexec/nfa-netagent-service\n", DOCKERFILE)
        self.assertIn("if [ -x /usr/local/libexec/nfa-netagent-service ]; then\n"
                      "    /usr/local/libexec/nfa-netagent-service &\nfi\n", ENTRYPOINT)
        # After the VRF re-exec and before nginx takes over the process.
        self.assertLess(ENTRYPOINT.index("_supervise_services &"),
                        ENTRYPOINT.index("/usr/local/libexec/nfa-netagent-service &"))
        self.assertLess(ENTRYPOINT.index("/usr/local/libexec/nfa-netagent-service &"),
                        ENTRYPOINT.index("\nexec nginx -g 'daemon off;'\n"))

    def test_a_new_volume_on_the_directory_belongs_to_the_service_user(self):
        self.assertIn("RUN install -d -o nfa -g nfa -m 0755 /home/nfa/netagent\n", DOCKERFILE)
        for name in ("docker-compose.yml", "docker-compose.provisioning.yml"):
            compose = (ROOT / "docker" / name).read_text(encoding="utf-8")
            self.assertIn("      - nfa-netagent:/home/nfa/netagent\n", compose, name)
            self.assertRegex(compose, r"(?m)^  nfa-netagent:", name)

    def test_packages_netagent_can_use_are_in_the_image(self):
        self.assertIn('        openpyxl rich "websocket-client>=1.8,<2" \\\n', DOCKERFILE)

    def test_setup_uses_the_same_paths_as_the_service(self):
        service = SERVICE.read_text(encoding="utf-8")
        for constant, default in (("NETAGENT_SUPERVISOR_PID", "/run/nfa-netagent.pid"),
                                  ("NETAGENT_SERVICE_LOG", "/var/log/nfa/netagent.log")):
            self.assertIn("%s = '%s'" % (constant, default), SETUP_API)
            self.assertIn(":-%s}" % default, service)
        self.assertIn("NETAGENT_SUPERVISOR = '/usr/local/libexec/nfa-netagent-service'", SETUP_API)
        self.assertIn('NETAGENT_DIR=${NETAGENT_DIR:-/home/nfa/netagent}', service)
        # An image from before the service says so instead of installing.
        self.assertIn("if netagent_in_container() and not netagent_container_ready():", SETUP_API)

    def test_service_is_checked_with_the_other_shell_files(self):
        self.assertEqual(stat.S_IMODE(SERVICE.stat().st_mode) & 0o111, 0o111)
        self.assertIn("docker/nfa-netagent-service; do", (ROOT / "Makefile").read_text())


if __name__ == "__main__":
    unittest.main()
