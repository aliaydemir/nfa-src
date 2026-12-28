#!/usr/bin/env python3
"""Setup > NetAgent: the archive check and the job that installs NetAgent.

NetAgent is another program. NFA takes one archive of it, makes sure it is
whole and of one version, copies it into ~/netagent of the service user and
lets NetAgent's own installer register the service. The tests run the real
job script against a stand-in NetAgent: a script that answers --version and
--install the way the real one does.
"""

import fcntl
import io
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "html"))

import netagent_setup  # noqa: E402

SETUP_API = (ROOT / "html" / "setup-api.sh").read_text(encoding="utf-8")
INSTALLER = (ROOT / "install.sh").read_text(encoding="utf-8")
JOB = "0123456789abcdef0123456789abcdef"

# Answers like NetAgent: the version last on stdout after its warnings, exit 2
# when the code file beside it is not its own, and an installer that writes
# the unit and says what it did.
STAND_IN = r'''#!/usr/bin/env python3
import os, sys
here = os.path.dirname(os.path.abspath(__file__))
part = open(os.path.join(here, "netagent_part2.py")).read().strip()
if part != "part of __VERSION__":
    print("netagent_part2.py is not the file this netagent was built with; copy both")
    sys.exit(2)
if "--version" in sys.argv:
    print("  Warning: optional dependency openpyxl is missing")
    print("netagent __VERSION__")
elif "--install" in sys.argv:
    print("\x1b[36m  Installing netagent service\x1b[0m")
    open(os.environ["STAND_IN_UNIT"], "w").write(
        "[Service]\nExecStart=%s --no-tty\n" % os.path.join(here, "netagent"))
    print("    Login:  admin / bootstrap")
    sys.exit(int(os.environ.get("STAND_IN_INSTALL_RC", "0")))
'''


def archive(path, version="1.0.0", *, top="", without=(), part=None, extra=None):
    """A NetAgent archive as `git archive` makes it, optionally under one directory."""
    files = {
        "netagent": STAND_IN.replace("__VERSION__", version),
        "netagent_part2.py": part if part is not None else "part of %s\n" % version,
        "netagent_selftest.py": "# checks\n",
        "web/app.html": "<html>app %s</html>" % version,
        "web/login.html": "<html>login</html>",
        "web/requester.html": "<html>requester</html>",
        "README.md": "# NetAgent\n",
    }
    for name in without:
        del files[name]
    with tarfile.open(path, "w:gz") as packed:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(top + name)
            info.size = len(data)
            info.mode = 0o755 if name == "netagent" else 0o644
            packed.addfile(info, io.BytesIO(data))
        for info in extra or ():
            packed.addfile(info)
    return str(path)


class Scratch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="nfa-netagent.")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()


class ArchiveCheckTests(Scratch):
    def stage(self, packed):
        target = self.root / "stage"
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir()
        return netagent_setup.stage(packed, str(target))

    def test_archive_of_the_checkout_and_one_under_a_directory_are_both_taken(self):
        for top in ("", "netagent-1.0.0/"):
            with self.subTest(top=top):
                source = Path(self.stage(archive(self.root / "a.tar.gz", top=top)))
                self.assertTrue((source / "netagent").is_file())
                self.assertTrue(os.access(source / "netagent", os.X_OK))
                self.assertTrue((source / "web" / "app.html").is_file())

    def test_a_part_that_is_missing_is_named(self):
        with self.assertRaises(netagent_setup.ArchiveError) as refused:
            self.stage(archive(self.root / "a.tar.gz", without=("web/app.html", "netagent_part2.py")))
        self.assertEqual(str(refused.exception),
                         "the archive lacks netagent_part2.py, web/app.html: copy the code files "
                         "and web/ of one version together")

    def test_an_archive_of_something_else_is_refused(self):
        with self.assertRaises(netagent_setup.ArchiveError) as refused:
            self.stage(archive(self.root / "a.tar.gz", without=("netagent",)))
        self.assertIn("not a NetAgent archive", str(refused.exception))

    def test_links_devices_and_paths_that_leave_the_directory_are_refused(self):
        link = tarfile.TarInfo("web/evil")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        outside = tarfile.TarInfo("../outside")
        absolute = tarfile.TarInfo("/etc/cron.d/x")
        for info, words in ((link, "links and devices"), (outside, "unsafe member path"),
                            (absolute, "unsafe member path")):
            with self.subTest(member=info.name):
                with self.assertRaises(netagent_setup.ArchiveError) as refused:
                    self.stage(archive(self.root / "a.tar.gz", extra=[info]))
                self.assertIn(words, str(refused.exception))
        self.assertFalse((self.root / "outside").exists())

    def test_a_file_that_is_no_archive_is_refused_without_a_traceback(self):
        (self.root / "a.tar.gz").write_bytes(b"not gzip")
        result = subprocess.run([sys.executable, str(ROOT / "html" / "netagent_setup.py"), "stage",
                                 str(self.root / "a.tar.gz"), str(self.root)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertTrue(result.stderr.startswith("ERROR: the archive cannot be unpacked: "))
        self.assertNotIn("Traceback", result.stderr)


class InstallJobTests(Scratch):
    def setUp(self):
        super().setUp()
        self.home = self.root / "home"
        self.state = self.home / ".nfa-state"
        self.state.mkdir(parents=True)
        self.destination = self.home / "netagent"
        self.unit = self.root / "netagent.service"
        self.log = self.state / "netagent.log"
        self.calls = self.root / "sudo.calls"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.stand_in("sudo", 'printf \'%s\\n\' "$*" >> "$SUDO_CALLS"\nexit "${SUDO_RC:-0}"\n')
        self.stand_in("systemctl", 'echo active\n')

    def stand_in(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/bash\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def run_job(self, packed, **env):
        active = self.state / "netagent.active"
        active.mkdir(exist_ok=True)
        (active / "job_id").write_text(JOB + "\n")
        self.log.write_text("__NFA_JOB__:%s\n" % JOB)
        script = netagent_setup.render_install_script(
            archive=packed, log=str(self.log), helper=str(ROOT / "html" / "netagent_setup.py"),
            destination=str(self.destination), active=str(active),
            pid=str(self.state / "netagent.pid"), job=JOB, unit=str(self.unit))
        result = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, timeout=120,
            env=dict(dict(os.environ, HOME=str(self.home), SUDO_CALLS=str(self.calls),
                          STAND_IN_UNIT=str(self.unit), NETAGENT_START_PAUSE="0",
                          PATH="%s%s%s" % (self.bin, os.pathsep, os.environ["PATH"])), **env))
        return result.returncode, self.log.read_text()

    def sudo_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def assert_slot_released(self):
        self.assertFalse((self.state / "netagent.active").exists())
        self.assertFalse((self.state / "netagent.pid").exists())
        self.assertEqual(sorted(path.name for path in self.home.iterdir()
                                if path.name.startswith(".nfa-netagent-src.")), [])

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_first_install_copies_the_archive_and_runs_netagents_installer(self):
        code, log = self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        self.assertEqual(code, 0, log)
        self.assertIn("\nnetagent 1.3.0\n", log)
        self.assertIn("\n--- ./netagent --install ---\n", log)
        # The installer's lines reach the log without their colours.
        self.assertIn("\n  Installing netagent service\n", log)
        self.assertNotIn("\x1b", log)
        self.assertIn("    Login:  admin / bootstrap", log)
        self.assertTrue(log.endswith("--- netagent.service: active (exit 0) ---\n__NFA_DONE__:0\n"))
        self.assertTrue(os.access(self.destination / "netagent", os.X_OK))
        self.assertEqual((self.destination / "web" / "app.html").read_text(), "<html>app 1.3.0</html>")
        self.assertTrue(self.unit.exists())
        # The job itself asked sudo for nothing: the installer does that.
        self.assertEqual(self.sudo_calls(), [])
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_upgrade_keeps_reports_and_settings_and_restarts_the_service(self):
        self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        (self.destination / "reports").mkdir()
        (self.destination / "reports" / "findings.json").write_text("{}")
        (self.destination / "netagent.conf").write_text("NVIDIA_API_KEY=kept\n")
        code, log = self.run_job(archive(self.root / "b.tar.gz", "1.4.0"))
        self.assertEqual(code, 0, log)
        self.assertIn("\nnetagent 1.4.0\n", log)
        self.assertIn("the service is installed already: restarting it", log)
        self.assertNotIn("./netagent --install", log)
        self.assertEqual(self.sudo_calls(), ["-n systemctl restart netagent"])
        self.assertEqual((self.destination / "web" / "app.html").read_text(), "<html>app 1.4.0</html>")
        self.assertEqual((self.destination / "reports" / "findings.json").read_text(), "{}")
        self.assertEqual((self.destination / "netagent.conf").read_text(), "NVIDIA_API_KEY=kept\n")
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_code_files_of_two_versions_install_nothing(self):
        self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        code, log = self.run_job(archive(self.root / "b.tar.gz", "1.4.0", part="part of 1.3.9\n"))
        self.assertEqual(code, 1)
        self.assertIn("netagent_part2.py is not the file this netagent was built with", log)
        self.assertIn("ERROR: NetAgent does not start from this archive; nothing was installed", log)
        self.assertTrue(log.endswith("__NFA_DONE__:1\n"))
        # What was installed before is untouched and was not restarted.
        self.assertEqual((self.destination / "web" / "app.html").read_text(), "<html>app 1.3.0</html>")
        self.assertEqual(self.sudo_calls(), [])
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_a_git_checkout_is_left_to_git(self):
        (self.destination / ".git").mkdir(parents=True)
        (self.destination / "netagent").write_text("# from git\n")
        code, log = self.run_job(archive(self.root / "a.tar.gz"))
        self.assertEqual(code, 1)
        self.assertIn("is a git checkout of NetAgent. Update it with NetAgent itself", log)
        self.assertIn("nothing was changed.", log)
        self.assertEqual((self.destination / "netagent").read_text(), "# from git\n")
        self.assertEqual(self.sudo_calls(), [])
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_an_incomplete_archive_installs_nothing_and_says_what_is_missing(self):
        code, log = self.run_job(archive(self.root / "a.tar.gz", without=("web/login.html",)))
        self.assertEqual(code, 1)
        self.assertIn("ERROR: the archive lacks web/login.html", log)
        self.assertFalse(self.destination.exists())
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_a_failed_installer_is_the_result_of_the_job(self):
        code, log = self.run_job(archive(self.root / "a.tar.gz"), STAND_IN_INSTALL_RC="3")
        self.assertEqual(code, 3)
        self.assertTrue(log.endswith("(exit 3) ---\n__NFA_DONE__:3\n"))
        self.assert_slot_released()

    def installed_version(self):
        answer = subprocess.run([sys.executable, str(self.destination / "netagent"), "--version"],
                                capture_output=True, text=True, timeout=60)
        return answer.returncode, answer.stdout.strip().splitlines()[-1:]

    def leftovers(self):
        return sorted(path.name for path in self.destination.iterdir()
                      if path.name.startswith((".nfa-new.", ".nfa-old.")))

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_a_copy_that_fails_half_way_leaves_the_installed_version(self):
        self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        (self.destination / "reports").mkdir()
        (self.destination / "reports" / "findings.json").write_text("{}")
        # One file of the new version arrives, then the copy fails.
        self.stand_in("cp", 'src="${@: -2:1}"; dst="${@: -1}"\n'
                            '/bin/cp -a "$src/netagent" "$dst"\nexit 1\n')
        code, log = self.run_job(archive(self.root / "b.tar.gz", "1.4.0"))
        self.assertEqual(code, 1, log)
        self.assertIn("ERROR: could not copy NetAgent into %s; what was installed there was "
                      "not touched" % self.destination, log)
        self.assertEqual(self.installed_version(), (0, ["netagent 1.3.0"]))
        self.assertEqual((self.destination / "web" / "app.html").read_text(), "<html>app 1.3.0</html>")
        self.assertEqual((self.destination / "reports" / "findings.json").read_text(), "{}")
        self.assertEqual(self.leftovers(), [])
        # The service that runs the installed version was not restarted.
        self.assertEqual(self.sudo_calls(), [])
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_a_file_that_cannot_be_put_in_place_takes_the_others_back(self):
        self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        self.stand_in("mv", 'case "$2" in */.nfa-new.*/web) exit 1 ;; esac\nexec /bin/mv "$@"\n')
        code, log = self.run_job(archive(self.root / "b.tar.gz", "1.4.0"))
        self.assertEqual(code, 1, log)
        self.assertIn("(web); what was installed there was put back", log)
        self.assertEqual(self.installed_version(), (0, ["netagent 1.3.0"]))
        self.assertEqual((self.destination / "web" / "app.html").read_text(), "<html>app 1.3.0</html>")
        self.assertEqual((self.destination / "netagent_part2.py").read_text(), "part of 1.3.0\n")
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(self.sudo_calls(), [])
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_an_upgrade_replaces_the_pages_and_never_the_reports(self):
        self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        (self.destination / "web" / "gone.html").write_text("a page 1.4.0 no longer has")
        (self.destination / "reports").mkdir()
        (self.destination / "reports" / "findings.json").write_text("{}")
        report = tarfile.TarInfo("reports/findings.json")
        report.size = 0
        code, log = self.run_job(archive(self.root / "b.tar.gz", "1.4.0", extra=[report]))
        self.assertEqual(code, 0, log)
        self.assertEqual(self.installed_version(), (0, ["netagent 1.4.0"]))
        self.assertFalse((self.destination / "web" / "gone.html").exists())
        self.assertEqual((self.destination / "reports" / "findings.json").read_text(), "{}")
        self.assertEqual(self.leftovers(), [])
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_a_service_that_runs_another_netagent_is_left_alone(self):
        self.unit.write_text("[Unit]\nDescription=netagent\n[Service]\nUser=other\n"
                             "ExecStart=/opt/other/netagent --no-tty\n")
        code, log = self.run_job(archive(self.root / "a.tar.gz", "1.4.0"))
        self.assertEqual(code, 1, log)
        self.assertIn("ERROR: netagent.service runs /opt/other/netagent, not %s/netagent. "
                      "That NetAgent was not installed from this page" % self.destination, log)
        self.assertIn("nothing was changed.", log)
        self.assertFalse(self.destination.exists())
        self.assertEqual(self.sudo_calls(), [])
        self.assertEqual(self.unit.read_text().count("/opt/other/netagent"), 1)
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_a_service_that_does_not_come_up_is_the_result_of_the_job(self):
        self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        self.stand_in("systemctl", 'echo activating\n')
        code, log = self.run_job(archive(self.root / "b.tar.gz", "1.4.0"),
                                 NETAGENT_START_ATTEMPTS="2", NETAGENT_START_PAUSE="0")
        self.assertEqual(code, 1, log)
        self.assertIn("ERROR: netagent.service did not come up with netagent 1.4.0", log)
        self.assertTrue(log.endswith("--- netagent.service: activating (exit 1) ---\n__NFA_DONE__:1\n"))
        # The files of the version that ran are back, whatever the service does with them.
        self.assertIn("ERROR: netagent.service did not come up with the version that was "
                      "installed either", log)
        self.assertEqual(self.installed_version(), (0, ["netagent 1.3.0"]))
        self.assertEqual(self.leftovers(), [])
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_a_version_whose_service_does_not_come_up_is_taken_back_and_the_old_one_runs(self):
        self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        (self.destination / "reports").mkdir()
        (self.destination / "reports" / "findings.json").write_text("{}")
        # The service runs with 1.3.0 and not with 1.4.0, which starts for --version.
        self.stand_in("systemctl", 'if grep -q "part of 1.4.0" "%s/netagent_part2.py" 2>/dev/null; '
                                   'then echo inactive; else echo active; fi\n' % self.destination)
        code, log = self.run_job(archive(self.root / "b.tar.gz", "1.4.0"),
                                 NETAGENT_START_ATTEMPTS="3", NETAGENT_START_PAUSE="0")
        self.assertEqual(code, 1, log)
        self.assertIn("\nnetagent 1.4.0\n", log)
        self.assertIn("ERROR: netagent.service did not come up with netagent 1.4.0", log)
        self.assertIn("--- the version that was installed was put back: restarting it ---", log)
        self.assertIn("--- netagent.service runs the version that was installed again ---", log)
        self.assertTrue(log.endswith("--- netagent.service: active (exit 1) ---\n__NFA_DONE__:1\n"))
        self.assertEqual(self.installed_version(), (0, ["netagent 1.3.0"]))
        self.assertEqual((self.destination / "web" / "app.html").read_text(), "<html>app 1.3.0</html>")
        self.assertEqual((self.destination / "reports" / "findings.json").read_text(), "{}")
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(self.sudo_calls(), ["-n systemctl restart netagent"] * 2)
        self.assert_slot_released()

    def looks(self, states):
        """A systemctl whose is-active answers `states` in turn (the last one
        from then on) while 1.4.0 is installed, and active otherwise; every
        look is written down."""
        self.asked = self.root / "systemctl.asked"
        self.stand_in("systemctl", 'echo "$*" >> "%s"\n'
                                   'if ! grep -q "part of 1.4.0" "%s/netagent_part2.py" 2>/dev/null; '
                                   'then echo active; exit 0; fi\n'
                                   'n=$(grep -c . "%s.new" 2>/dev/null); n=${n:-0}; echo x >> "%s.new"\n'
                                   'states=(%s)\n'
                                   '[ "$n" -lt "${#states[@]}" ] || n=$((${#states[@]} - 1))\n'
                                   'echo "${states[$n]}"\n'
                      % (self.asked, self.destination, self.asked, self.asked, " ".join(states)))

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_a_service_that_is_up_at_the_first_look_and_fails_then_is_taken_back(self):
        # Type=simple: active the moment it is started, also when it ends at once.
        self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        self.looks(["active", "failed"])
        code, log = self.run_job(archive(self.root / "b.tar.gz", "1.4.0"))
        self.assertEqual(code, 1, log)
        self.assertIn("ERROR: netagent.service did not come up with netagent 1.4.0", log)
        self.assertIn("--- netagent.service runs the version that was installed again ---", log)
        self.assertTrue(log.endswith("--- netagent.service: active (exit 1) ---\n__NFA_DONE__:1\n"))
        self.assertNotIn("(exit 0)", log.split("=== NetAgent install")[-1])
        self.assertEqual(self.installed_version(), (0, ["netagent 1.3.0"]))
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(self.sudo_calls(), ["-n systemctl restart netagent"] * 2)
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_a_service_that_is_up_between_two_failures_is_not_up(self):
        self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        self.looks(["active", "active", "activating", "active", "activating"])
        code, log = self.run_job(archive(self.root / "b.tar.gz", "1.4.0"))
        self.assertEqual(code, 1, log)
        self.assertEqual(self.installed_version(), (0, ["netagent 1.3.0"]))
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_the_job_ends_with_the_look_it_decided_by(self):
        self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        # Slow to start, then up for good: no look follows the three that decide.
        self.looks(["activating", "active", "active", "active", "failed"])
        code, log = self.run_job(archive(self.root / "b.tar.gz", "1.4.0"))
        self.assertEqual(code, 0, log)
        self.assertTrue(log.endswith("--- netagent.service: active (exit 0) ---\n__NFA_DONE__:0\n"))
        self.assertEqual(self.asked.read_text().splitlines(), ["is-active netagent"] * 4)
        self.assertEqual(self.installed_version(), (0, ["netagent 1.4.0"]))
        self.assertEqual(self.leftovers(), [])
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_a_first_install_whose_service_does_not_stay_up_is_no_install(self):
        self.stand_in("systemctl", 'echo failed\n')
        code, log = self.run_job(archive(self.root / "a.tar.gz", "1.3.0"), NETAGENT_START_ATTEMPTS="3")
        self.assertEqual(code, 1, log)
        self.assertIn("\n--- ./netagent --install ---\n", log)
        self.assertIn("ERROR: netagent.service was installed and did not come up", log)
        self.assertTrue(log.endswith("--- netagent.service: failed (exit 1) ---\n__NFA_DONE__:1\n"))
        self.assert_slot_released()

    @unittest.skipUnless(shutil.which("flock"), "the job releases its slot with flock")
    def test_a_drop_in_that_starts_another_netagent_is_a_service_of_another_netagent(self):
        self.run_job(archive(self.root / "a.tar.gz", "1.3.0"))
        dropins = Path(str(self.unit) + ".d")
        dropins.mkdir()
        (dropins / "override.conf").write_text(
            "[Service]\nExecStart=\nExecStart=/opt/other/netagent --no-tty\n")
        code, log = self.run_job(archive(self.root / "b.tar.gz", "1.4.0"))
        self.assertEqual(code, 1, log)
        self.assertIn("ERROR: netagent.service runs /opt/other/netagent, not %s/netagent."
                      % self.destination, log)
        self.assertEqual(self.installed_version(), (0, ["netagent 1.3.0"]))
        self.assertEqual(self.sudo_calls(), [])
        self.assert_slot_released()


class UnitProgramTests(Scratch):
    def unit(self, text):
        path = self.root / "netagent.service"
        path.write_text(text)
        return str(path)

    def test_the_program_of_the_service_section_is_read(self):
        cases = {
            "[Service]\nExecStart=/home/nfa/netagent/netagent --no-tty\n": "/home/nfa/netagent/netagent",
            "[Service]\nExecStart=-/usr/bin/python3 /srv/na/netagent --no-tty\n": "/srv/na/netagent",
            "[Service]\nExecStart=\nExecStart=/opt/x/run.sh\n": "/opt/x/run.sh",
            "[Unit]\nExecStart=/not/this\n[Service]\nUser=nfa\n": "",
            "[Service]\nExecStart='unterminated\n": "",
        }
        for text, program in cases.items():
            with self.subTest(text=text):
                self.assertEqual(netagent_setup.unit_executable(self.unit(text)), program)
        self.assertEqual(netagent_setup.unit_executable(str(self.root / "none.service")), "")

    def test_a_drop_in_replaces_the_command_of_the_unit(self):
        unit = self.unit("[Service]\nExecStart=/home/nfa/netagent/netagent --no-tty\n")
        dropins = Path(unit + ".d")
        dropins.mkdir()
        (dropins / "10-env.conf").write_text("[Service]\nEnvironment=X=1\n")
        self.assertEqual(netagent_setup.unit_executable(unit), "/home/nfa/netagent/netagent")
        (dropins / "20-other.conf").write_text(
            "[Service]\nExecStart=\nExecStart=/opt/other/netagent --no-tty\n")
        (dropins / "notes.txt").write_text("[Service]\nExecStart=/not/a/drop-in\n")
        self.assertEqual(netagent_setup.unit_executable(unit), "/opt/other/netagent")
        self.assertFalse(netagent_setup.unit_runs(unit, "/home/nfa/netagent"))
        # The last one by name has the last word.
        (dropins / "30-back.conf").write_text(
            "[Service]\nExecStart=\nExecStart=/home/nfa/netagent/netagent --no-tty\n")
        self.assertEqual(netagent_setup.unit_executable(unit), "/home/nfa/netagent/netagent")

    def test_what_systemd_has_loaded_decides(self):
        unit = self.unit("[Service]\nExecStart=/home/nfa/netagent/netagent --no-tty\n")
        self.assertEqual(
            netagent_setup.unit_executable(unit, loaded=lambda path: "/srv/na/netagent --no-tty"),
            "/srv/na/netagent")
        self.assertEqual(netagent_setup.unit_executable(unit, loaded=lambda path: ""),
                         "/home/nfa/netagent/netagent")
        # A unit that is not one of systemd's is read from its file only.
        self.assertEqual(netagent_setup._loaded_command(unit), "")
        shown = ("ExecStart={ path=/srv/na/netagent ; argv[]=/srv/na/netagent --no-tty ; "
                 "ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }")
        binaries = self.root / "bin"
        binaries.mkdir()
        (binaries / "systemctl").write_text(
            '#!/bin/bash\n[ "$1 $2 $3 $4" = "show -p ExecStart netagent.service" ] && echo "%s"\n' % shown)
        (binaries / "systemctl").chmod(0o755)
        path, directory = os.environ["PATH"], netagent_setup.SYSTEM_UNIT_DIRECTORY
        os.environ["PATH"] = "%s%s%s" % (binaries, os.pathsep, path)
        netagent_setup.SYSTEM_UNIT_DIRECTORY = str(self.root)
        try:
            self.assertEqual(netagent_setup._loaded_command(unit), "/srv/na/netagent --no-tty")
            self.assertEqual(netagent_setup.unit_executable(unit), "/srv/na/netagent")
        finally:
            os.environ["PATH"], netagent_setup.SYSTEM_UNIT_DIRECTORY = path, directory

    def test_a_unit_a_package_left_in_another_directory_is_that_service(self):
        etc, run, usr = (self.root / name for name in ("etc", "run", "usr"))
        for place in (etc, run, usr):
            place.mkdir()
        nominal = str(etc / "netagent.service")
        binaries = self.root / "bin"
        binaries.mkdir()
        (binaries / "systemctl").write_text("#!/bin/bash\nexit 0\n")  # systemd tells nothing
        (binaries / "systemctl").chmod(0o755)
        kept = (os.environ["PATH"], netagent_setup.SYSTEM_UNIT_DIRECTORY,
                netagent_setup._OTHER_UNIT_DIRECTORIES)
        os.environ["PATH"] = "%s%s%s" % (binaries, os.pathsep, kept[0])
        netagent_setup.SYSTEM_UNIT_DIRECTORY = str(etc)
        netagent_setup._OTHER_UNIT_DIRECTORIES = (str(run), str(usr))
        try:
            self.assertEqual(netagent_setup.installed_unit(nominal), "")
            self.assertEqual(netagent_setup.main(["x", "unit-runs", nominal, "/home/nfa/netagent"]), 3)
            (usr / "netagent.service").write_text(
                "[Service]\nExecStart=/srv/separate/netagent --no-tty\n")
            self.assertEqual(netagent_setup.installed_unit(nominal), str(usr / "netagent.service"))
            self.assertEqual(netagent_setup.unit_executable(nominal), "/srv/separate/netagent")
            self.assertFalse(netagent_setup.unit_runs(nominal, "/home/nfa/netagent"))
            self.assertEqual(netagent_setup.main(["x", "unit-runs", nominal, "/home/nfa/netagent"]), 4)
            self.assertEqual(netagent_setup.main(["x", "unit-runs", nominal, "/srv/separate"]), 0)
            # A drop-in of /etc applies to it, and the unit of /etc is over it.
            (etc / "netagent.service.d").mkdir()
            (etc / "netagent.service.d" / "override.conf").write_text(
                "[Service]\nExecStart=\nExecStart=/home/nfa/netagent/netagent --no-tty\n")
            self.assertTrue(netagent_setup.unit_runs(nominal, "/home/nfa/netagent"))
            (etc / "netagent.service").write_text("[Service]\nExecStart=/opt/x/netagent\n")
            (etc / "netagent.service.d" / "override.conf").unlink()
            self.assertEqual(netagent_setup.installed_unit(nominal), nominal)
            self.assertEqual(netagent_setup.unit_executable(nominal), "/opt/x/netagent")
        finally:
            (os.environ["PATH"], netagent_setup.SYSTEM_UNIT_DIRECTORY,
             netagent_setup._OTHER_UNIT_DIRECTORIES) = kept

    def test_a_unit_runs_the_netagent_of_a_directory_or_another(self):
        home = self.root / "home" / "netagent"
        home.mkdir(parents=True)
        (self.root / "link").symlink_to(home)
        mine = self.unit("[Service]\nExecStart=%s/netagent --no-tty\n" % (self.root / "link"))
        self.assertTrue(netagent_setup.unit_runs(mine, str(home)))
        self.assertFalse(netagent_setup.unit_runs(mine, str(self.root / "elsewhere")))
        self.assertFalse(netagent_setup.unit_runs(self.unit("[Service]\nUser=nfa\n"), str(home)))

    def test_the_job_asks_with_the_exit_status(self):
        home = self.root / "netagent"
        unit = self.unit("[Service]\nExecStart=%s/netagent --no-tty\n" % home)
        helper = str(ROOT / "html" / "netagent_setup.py")
        for directory, status in ((home, 0), (self.root / "other", 4)):
            with self.subTest(directory=directory.name):
                answer = subprocess.run([sys.executable, helper, "unit-runs", unit, str(directory)],
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(answer.returncode, status)
                self.assertEqual(answer.stdout.strip(), "%s/netagent" % home)
        # No unit of that name: status 3, so that the job installs one.
        answer = subprocess.run([sys.executable, helper, "unit-runs", str(self.root / "none.service"),
                                 str(home)], capture_output=True, text=True, timeout=60)
        self.assertEqual((answer.returncode, answer.stdout), (3, ""))


class JobScriptTests(unittest.TestCase):
    PATHS = dict(archive="/tmp/nfa-upload-src.abc123.tar.gz", log="/home/nfa/.nfa-state/netagent.log",
                 helper="/var/www/html/netagent_setup.py", destination="/home/nfa/netagent",
                 active="/home/nfa/.nfa-state/netagent.active", pid="/home/nfa/.nfa-state/netagent.pid")

    def test_only_plain_paths_and_a_job_id_are_written_into_the_script(self):
        script = netagent_setup.render_install_script(job=JOB, **self.PATHS)
        self.assertNotIn("__", script.replace("__NFA_DONE__", ""))
        self.assertIn('UNIT="/etc/systemd/system/netagent.service"', script)
        for name, value in (("archive", "/tmp/a b.tar.gz"), ("destination", "/home/nfa/$(id)"),
                            ("log", "/home/nfa/../x.log"), ("helper", "relative.py")):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    netagent_setup.render_install_script(job=JOB, **dict(self.PATHS, **{name: value}))
        with self.assertRaises(ValueError):
            netagent_setup.render_install_script(job="x; rm -rf /", **self.PATHS)

    def test_uploaded_archive_is_removed_when_the_job_ends(self):
        script = netagent_setup.render_install_script(job=JOB, **self.PATHS)
        self.assertIn('case "${ARCHIVE:-}" in /tmp/nfa-upload-src.*.tar.gz) rm -f -- "$ARCHIVE";;', script)


class BackendTests(unittest.TestCase):
    def action(self, name):
        start = SETUP_API.index("\nif action == '%s':\n" % name)
        return SETUP_API[start:SETUP_API.index("\n    sys.exit(0)\n\n", start)]

    def test_only_an_upload_of_this_page_can_be_installed(self):
        install = self.action("netagent-install")
        self.assertIn(r"re.fullmatch(r'/tmp/nfa-upload-src\.[A-Za-z0-9]{6}\.tar\.gz', archive)", install)
        self.assertIn("reserve_background_job(state_dir, 'netagent', log_path)", install)
        self.assertIn("record_pending_upload(archive, 'netagent', job_id)", install)
        # Started the way an NFA update is: as the service user, in a unit of its own.
        self.assertIn("'if sudo systemd-run --no-block --collect '", install)

    def test_an_image_that_cannot_run_netagent_is_told_so(self):
        # A container runs NetAgent with the image's own service; an image
        # from before it has none, and nothing is installed there.
        for name in ("netagent-status", "netagent-install", "netagent-uninstall"):
            with self.subTest(action=name):
                self.assertIn("if netagent_in_container() and not netagent_container_ready():",
                              self.action(name))
                self.assertIn("NETAGENT_DOCKER_ERROR", self.action(name))
        self.assertIn("return netagent_in_container() and os.path.isfile(NETAGENT_SUPERVISOR)",
                      SETUP_API)

    def test_removal_is_confirmed_and_keeps_netagents_files(self):
        removal = self.action("netagent-uninstall")
        self.assertIn("if post_data.get('confirm') is not True:", removal)
        self.assertIn("'sudo -n systemctl disable --now netagent 2>&1; '", removal)
        self.assertNotIn("rm -rf", removal)
        self.assertIn("its settings in /etc/netagent were kept", removal)

    def functions(self, *names, **given):
        """The named top-level functions and constants of the CGI, executable."""
        import re as _re
        scope = {"os": os, "re": _re, "stat": stat, "sys": sys}
        scope.update(given)
        for name in names:
            found = _re.search(r"^(?:def %s\(|%s = ).*?(?=^\S)" % (name, name), SETUP_API,
                               _re.M | _re.S)
            self.assertIsNotNone(found, name)
            exec(found.group(0), scope)
        return scope

    def test_a_service_that_runs_another_netagent_is_neither_updated_nor_removed(self):
        for name in ("netagent-install", "netagent-uninstall"):
            with self.subTest(action=name):
                text = self.action(name)
                self.assertIn("foreign = netagent_foreign_unit()", text)
                self.assertIn("'error': netagent_foreign_error(foreign)", text)
        # Before the service is stopped, and before a job is reserved.
        removal = self.action("netagent-uninstall")
        self.assertLess(removal.index("netagent_foreign_unit()"),
                        removal.index("systemctl disable --now netagent"))
        install = self.action("netagent-install")
        self.assertLess(install.index("netagent_foreign_unit()"),
                        install.index("reserve_background_job("))

    def test_the_state_names_the_program_of_a_service_that_is_not_this_pages(self):
        with tempfile.TemporaryDirectory() as scratch:
            unit = os.path.join(scratch, "netagent.service")
            mine = os.path.join(scratch, "home", "netagent")
            scope = self.functions(
                "netagent_foreign_unit", "netagent_foreign_error",
                NETAGENT_UNIT=unit, web_root=str(ROOT / "html"),
                netagent_in_container=lambda: False, netagent_directory=lambda: mine)
            self.assertEqual(scope["netagent_foreign_unit"](), "")  # no unit at all
            Path(unit).write_text("[Service]\nExecStart=%s/netagent --no-tty\n" % mine)
            self.assertEqual(scope["netagent_foreign_unit"](), "")
            Path(unit).write_text("[Service]\nExecStart=/opt/other/netagent --no-tty\n")
            self.assertEqual(scope["netagent_foreign_unit"](), "/opt/other/netagent")
            self.assertIn("netagent.service runs /opt/other/netagent, not %s/netagent." % mine,
                          scope["netagent_foreign_error"]("/opt/other/netagent"))
            scope["netagent_in_container"] = lambda: True
            self.assertEqual(scope["netagent_foreign_unit"](), "")

    def test_the_version_is_read_with_and_without_the_checksum_behind_it(self):
        # NetAgent adds "sha256 ..." to its answer, and the page said "version unknown"
        for answer, version in (("netagent 1.3.0", "1.3.0"), ("netagent 1.4.21 sha256 76a5fdf14a6dce03", "1.4.21"),
                                ("netagent <b>1</b>", ""), ("Traceback", ""), ("", "")):
            with self.subTest(answer=answer):
                result = subprocess.CompletedProcess([], 0, "  Warning: rich is missing\n%s\n" % answer, "")
                scope = self.functions(
                    "netagent_state", NETAGENT_UNIT="/nonexistent/netagent.service", subprocess=subprocess,
                    netagent_directory=lambda: "/home/noc/netagent", netagent_port=lambda: 8787,
                    netagent_foreign_unit=lambda: "", netagent_in_container=lambda: False,
                    _as_service=lambda command, timeout: result)
                state = scope["netagent_state"]()
                self.assertEqual((state["installed"], state["version"]), (True, version))

    def test_a_service_a_package_installed_is_not_this_pages_either(self):
        with tempfile.TemporaryDirectory() as scratch:
            etc, usr = os.path.join(scratch, "etc"), os.path.join(scratch, "usr")
            os.mkdir(etc)
            os.mkdir(usr)
            binaries = os.path.join(scratch, "bin")
            os.mkdir(binaries)
            Path(binaries, "systemctl").write_text("#!/bin/bash\nexit 0\n")
            Path(binaries, "systemctl").chmod(0o755)
            mine = os.path.join(scratch, "home", "netagent")
            scope = self.functions(
                "netagent_foreign_unit", NETAGENT_UNIT=os.path.join(etc, "netagent.service"),
                web_root=str(ROOT / "html"), netagent_in_container=lambda: False,
                netagent_directory=lambda: mine)
            kept = (os.environ["PATH"], netagent_setup.SYSTEM_UNIT_DIRECTORY,
                    netagent_setup._OTHER_UNIT_DIRECTORIES)
            os.environ["PATH"] = "%s%s%s" % (binaries, os.pathsep, kept[0])
            netagent_setup.SYSTEM_UNIT_DIRECTORY = etc
            netagent_setup._OTHER_UNIT_DIRECTORIES = (usr,)
            try:
                self.assertEqual(scope["netagent_foreign_unit"](), "")
                Path(usr, "netagent.service").write_text(
                    "[Service]\nExecStart=/srv/separate/netagent --no-tty\n")
                self.assertEqual(scope["netagent_foreign_unit"](), "/srv/separate/netagent")
                Path(usr, "netagent.service").write_text(
                    "[Service]\nExecStart=%s/netagent --no-tty\n" % mine)
                self.assertEqual(scope["netagent_foreign_unit"](), "")
            finally:
                (os.environ["PATH"], netagent_setup.SYSTEM_UNIT_DIRECTORY,
                 netagent_setup._OTHER_UNIT_DIRECTORIES) = kept
        # The page shows the state of that service, and takes it for none of its own.
        self.assertIn("state['foreign'] = foreign\n        state['unit'] = True", SETUP_API)

    def test_the_link_goes_to_the_port_netagent_is_set_to(self):
        answers = {"": 8787, "NETAGENT_WEB_PORT=9441\n": 9441, 'export NETAGENT_WEB_PORT = "9441"\n': 9441,
                   "NETAGENT_WEB_PORT=0\n": 8787, "NETAGENT_WEB_PORT=99999\n": 8787,
                   "NETAGENT_WEB_PORT=http\n": 8787}
        asked = []
        for line, port in answers.items():
            with self.subTest(line=line):
                def as_service(argv, timeout=10, _line=line):
                    asked.append(argv)
                    return subprocess.CompletedProcess(argv, 0, stdout=_line, stderr="")
                scope = self.functions("netagent_port", nfa_user="nobody", _as_service=as_service)
                self.assertEqual(scope["netagent_port"](), port)
        # Only that one line of the file NetAgent loads is read.
        self.assertIn("NETAGENT_WEB_PORT[[:space:]]*=", asked[0][2])
        self.assertEqual(asked[0][4], "/etc/netagent/netagent.conf")
        self.assertIn("'port': netagent_port()", SETUP_API)

    def test_each_kind_of_job_cleans_up_its_own_upload(self):
        made = []
        def upload():
            descriptor, path = tempfile.mkstemp(prefix="nfa-upload-src.", suffix=".tar.gz", dir="/tmp")
            os.close(descriptor)
            # The CGI names its buffers with six characters.
            short = "/tmp/nfa-upload-src.%s.tar.gz" % os.path.basename(path)[15:21].replace("_", "x")
            os.rename(path, short)
            made.append(short)
            return short
        with tempfile.TemporaryDirectory() as scratch:
            scope = self.functions("cleanup_uploaded_tarball", "_recorded_pending_upload",
                                   "_pending_upload_lock",
                                   "record_pending_upload", "cleanup_pending_upload", fcntl=fcntl,
                                   PENDING_UPLOAD_MARKERS={
                                       "update": os.path.join(scratch, "update.pending"),
                                       "netagent": os.path.join(scratch, "netagent.pending")})
            try:
                update, agent = upload(), upload()
                scope["record_pending_upload"](update)
                scope["record_pending_upload"](agent, "netagent")
                # The log of the update that ended is opened again, twice.
                scope["cleanup_pending_upload"]()
                scope["cleanup_pending_upload"]()
                self.assertFalse(os.path.exists(update))
                self.assertTrue(os.path.exists(agent))
                scope["cleanup_pending_upload"]("netagent")
                self.assertFalse(os.path.exists(agent))
                # A job that no poll cleaned up after: the next of its kind does.
                first, second = upload(), upload()
                scope["record_pending_upload"](first, "netagent")
                scope["record_pending_upload"](second, "netagent")
                self.assertFalse(os.path.exists(first))
                self.assertTrue(os.path.exists(second))
            finally:
                for path in made:
                    if os.path.exists(path):
                        os.unlink(path)
        self.assertIn("cleanup_pending_upload('netagent', log_job_id)", self.action("netagent-log"))
        self.assertIn("cleanup_pending_upload('update', log_job_id)", SETUP_API)
        self.assertIn("record_pending_upload(tarball, 'update', job_id)", SETUP_API)
        self.assertEqual(SETUP_API.count("'/tmp/nfa-upload-src.netagent.pending'"), 1)

    def test_a_poll_of_the_job_before_leaves_the_upload_of_the_next_job(self):
        made = []
        def upload():
            descriptor, path = tempfile.mkstemp(prefix="nfa-upload-src.", suffix=".tar.gz", dir="/tmp")
            os.close(descriptor)
            short = "/tmp/nfa-upload-src.%s.tar.gz" % os.path.basename(path)[15:21].replace("_", "x")
            os.rename(path, short)
            made.append(short)
            return short
        first_job, second_job = "a" * 32, "b" * 32
        with tempfile.TemporaryDirectory() as scratch:
            marker = os.path.join(scratch, "netagent.pending")
            scope = self.functions("cleanup_uploaded_tarball", "_recorded_pending_upload",
                                   "_pending_upload_lock",
                                   "record_pending_upload", "cleanup_pending_upload", fcntl=fcntl,
                                   PENDING_UPLOAD_MARKERS={"update": os.path.join(scratch, "u"),
                                                           "netagent": marker})
            try:
                first, second = upload(), upload()
                scope["record_pending_upload"](first, "netagent", first_job)
                # The poll read that the first job is done; before it cleans
                # up, the second job is started and handed its upload.
                scope["record_pending_upload"](second, "netagent", second_job)
                scope["cleanup_pending_upload"]("netagent", first_job)
                self.assertTrue(os.path.exists(second))
                self.assertEqual(scope["_recorded_pending_upload"]("netagent"), (second, second_job))
                # A log that names no job cleans up for none.
                scope["cleanup_pending_upload"]("netagent", None)
                self.assertTrue(os.path.exists(second))
                scope["cleanup_pending_upload"]("netagent", second_job)
                self.assertFalse(os.path.exists(second))
                self.assertFalse(os.path.exists(marker))
                # A marker written before the id was kept is cleaned up as it was.
                third = upload()
                Path(marker).write_text(third)
                scope["cleanup_pending_upload"]("netagent", first_job)
                self.assertFalse(os.path.exists(third))
            finally:
                for path in made:
                    if os.path.exists(path):
                        os.unlink(path)

    def test_a_clean_up_and_the_record_of_the_next_job_do_not_cross(self):
        made = []
        def upload():
            descriptor, path = tempfile.mkstemp(prefix="nfa-upload-src.", suffix=".tar.gz", dir="/tmp")
            os.close(descriptor)
            short = "/tmp/nfa-upload-src.%s.tar.gz" % os.path.basename(path)[15:21].replace("_", "x")
            os.rename(path, short)
            made.append(short)
            return short
        first_job, second_job = "a" * 32, "b" * 32
        with tempfile.TemporaryDirectory() as scratch:
            marker = os.path.join(scratch, "netagent.pending")
            scope = self.functions("cleanup_uploaded_tarball", "_recorded_pending_upload",
                                   "_pending_upload_lock",
                                   "record_pending_upload", "cleanup_pending_upload", fcntl=fcntl,
                                   PENDING_UPLOAD_MARKERS={"update": os.path.join(scratch, "u"),
                                                           "netagent": marker})
            try:
                first, second = upload(), upload()
                scope["record_pending_upload"](first, "netagent", first_job)
                remove, next_job = scope["cleanup_uploaded_tarball"], []
                def removing(path):
                    # The clean-up for the first job has read the marker. The
                    # second job is handed its upload before it goes on.
                    if not next_job:
                        next_job.append(threading.Thread(
                            target=scope["record_pending_upload"], args=(second, "netagent", second_job)))
                        next_job[0].start()
                        next_job[0].join(0.5)
                    return remove(path)
                scope["cleanup_uploaded_tarball"] = removing
                scope["cleanup_pending_upload"]("netagent", first_job)
                next_job[0].join(30)
                self.assertFalse(next_job[0].is_alive())
                self.assertFalse(os.path.exists(first))
                # The marker of the second job is there for its own clean-up.
                self.assertEqual(scope["_recorded_pending_upload"]("netagent"), (second, second_job))
                scope["cleanup_pending_upload"]("netagent", second_job)
                self.assertFalse(os.path.exists(second))
                self.assertFalse(os.path.exists(marker))
            finally:
                for path in made:
                    if os.path.exists(path):
                        os.unlink(path)

    def test_a_lock_that_cannot_be_had_leaves_the_marker_handled_as_before(self):
        with tempfile.TemporaryDirectory() as scratch:
            marker = os.path.join(scratch, "netagent.pending")
            scope = self.functions("_pending_upload_lock", fcntl=fcntl,
                                   PENDING_UPLOAD_MARKERS={"netagent": marker})
            os.symlink(os.path.join(scratch, "elsewhere"), marker + ".lock")
            self.assertIsNone(scope["_pending_upload_lock"]("netagent"))
            self.assertFalse(os.path.exists(os.path.join(scratch, "elsewhere")))
            os.unlink(marker + ".lock")
            held = scope["_pending_upload_lock"]("netagent")
            self.assertIsNotNone(held)
            os.close(held)

    def test_an_uninstall_waits_for_a_netagent_install(self):
        start = SETUP_API.index("def active_setup_job_names():")
        names = SETUP_API[start:SETUP_API.index("\ndef ", start + 1)]
        self.assertIn("('netagent', os.path.join(state_dir, 'netagent.log')),", names)
        sys.path.insert(0, str(ROOT / "nfa"))
        try:
            import uninstall_web
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as home:
            state = Path(home) / ".nfa-state"
            state.mkdir()
            self.assertFalse(uninstall_web.setup_job_state_active(home))
            (state / "netagent.active").mkdir()
            self.assertTrue(uninstall_web.setup_job_state_active(home))
            (state / "netagent.active").rmdir()
            self.assertFalse(uninstall_web.setup_job_state_active(home))

    def test_the_web_server_may_run_these_as_the_service_user(self):
        # bash, tee, cat and mkdir are what the actions ask sudo for.
        rule = next(line for line in INSTALLER.splitlines()
                    if line.startswith('echo "www-data ALL=($NFA_USER) NOPASSWD:'))
        for command in ("/usr/bin/bash", "/usr/bin/tee", "/usr/bin/cat", "/usr/bin/mkdir"):
            self.assertIn(command, rule)


if __name__ == "__main__":
    unittest.main()
