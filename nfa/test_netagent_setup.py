#!/usr/bin/env python3
"""Setup > NetAgent: the archive check and the job that installs NetAgent.

NetAgent is another program. NFA takes one archive of it, makes sure it is
whole and of one version, copies it into ~/netagent of the service user and
lets NetAgent's own installer register the service. The tests run the real
job script against a stand-in NetAgent: a script that answers --version and
--install the way the real one does.
"""

import io
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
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
    open(os.environ["STAND_IN_UNIT"], "w").write("[Service]\n")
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
            env=dict(os.environ, HOME=str(self.home), SUDO_CALLS=str(self.calls),
                     STAND_IN_UNIT=str(self.unit),
                     PATH="%s%s%s" % (self.bin, os.pathsep, os.environ["PATH"]), **env))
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
        self.assertIn("record_pending_upload(archive)", install)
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

    def test_the_web_server_may_run_these_as_the_service_user(self):
        # bash, tee, cat and mkdir are what the actions ask sudo for.
        rule = next(line for line in INSTALLER.splitlines()
                    if line.startswith('echo "www-data ALL=($NFA_USER) NOPASSWD:'))
        for command in ("/usr/bin/bash", "/usr/bin/tee", "/usr/bin/cat", "/usr/bin/mkdir"):
            self.assertIn(command, rule)


if __name__ == "__main__":
    unittest.main()
