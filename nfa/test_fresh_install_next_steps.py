#!/usr/bin/env python3
"""What a new user is told after the installation works in their shell.

The installer puts the account into the group www-data and then said "Test:
nfa". A shell has the groups of its login: that test ended with "Could not
mark monitoring reports as in-progress" and no reason.
"""

from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
NFA = (ROOT / "bin/nfa").read_text(encoding="utf-8")


def between(text, start, end):
    return text[text.index(start):text.index(end, text.index(start))]


@unittest.skipIf(subprocess.run(["id", "-u"], capture_output=True, text=True).stdout.strip() == "0", "root needs no group")
class NextStepsTests(unittest.TestCase):
    def run_as(self, groups, block):
        script = f'id() {{ [[ "$*" == -nG ]] && echo "{groups}"; }}\n{block}'
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=10)

    def test_the_installer_says_when_a_new_login_is_needed(self):
        steps = between(INSTALL, '    echo "  Next steps:"', '    echo "  For detailed configuration examples')
        steps = "_web_address=192.0.2.10\n" + steps
        shown = self.run_as("noc sudo", steps).stdout
        self.assertLess(shown.index("2. Log in again"), shown.index("3. The same from the shell: nfa"))
        shown = self.run_as("noc www-data sudo", steps).stdout
        self.assertIn("2. The same from the shell: nfa", shown)
        self.assertNotIn("Log in again", shown)
        # Setup does all of it, and was not mentioned at all
        self.assertIn("1. Open http://192.0.2.10/ and follow Setup", shown)

    def test_nfa_names_the_reason(self):
        step = between(NFA, "    if ! write_pipeline_report_marker collecting", "\nfi\n")
        stubs = "write_pipeline_report_marker() { return 1; }\nmark_pipeline_reports_stale() { :; }\n"
        for groups, expected in (("noc sudo", True), ("noc www-data-old", True), ("noc www-data", False)):
            with self.subTest(groups=groups):
                result = self.run_as(groups, stubs + step)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Could not mark monitoring reports as in-progress.", result.stderr)
                self.assertEqual("log in again" in result.stderr, expected)

    def test_nfa_names_a_full_disk(self):
        step = between(NFA, "    if ! write_pipeline_report_marker collecting", "\nfi\n")
        stubs = "write_pipeline_report_marker() { return 1; }\nmark_pipeline_reports_stale() { :; }\n"
        table = "Filesystem 1024-blocks Used Available Capacity Mounted on\\n"
        for free, expected in (("0", ["The disk of /var is full."]), ("900000", [])):
            with self.subTest(free=free):
                rows = f"/dev/sda1 1000 1000 {free} 100%% /var\\n" * 2
                result = self.run_as("noc www-data", stubs + f"df() {{ printf '{table}{rows}'; }}\n" + step)
                self.assertEqual(result.stderr.splitlines()[1:], expected)

    def test_an_update_in_a_shell_from_before_the_installation_names_the_reason(self):
        locks = between(INSTALL, "acquire_update_provision_locks() {", "\n}\n") + "\n}\n"
        for groups, expected in (("noc sudo", True), ("noc www-data", False)):
            with self.subTest(groups=groups), tempfile.TemporaryDirectory() as jobs:
                stubs = (f"NFA_PROVISION_JOBS_DIR={jobs} NFA_UPGRADE_JOBS_DIR=/nonexistent\n"
                         "prepare_shared_lock_files() { touch \"$@\" && chmod 000 \"$@\"; }\n"
                         "release_update_provision_locks() { :; }\n")
                result = self.run_as(groups, stubs + locks + "acquire_update_provision_locks")
                self.assertEqual(result.returncode, 1)
                self.assertIn("Could not open Provision update lock", result.stderr)
                self.assertEqual("log in again" in result.stderr, expected)


class AnsibleQuestionTests(unittest.TestCase):
    def ask(self, home, typed):
        guards = "".join(between(INSTALL, f"\n{name}() {{\n", "\n}\n") + "\n}\n"
                         for name in ("canonical_path", "paths_overlap", "guard_managed_path", "guard_recursive_target"))
        block = between(INSTALL, 'ask_ansible_dir() {', "# Configure Ansible directory permissions (if not NoNe and exists)")
        script = f"INSTALL_MODE=fresh; ADMIN_UPDATE=false; AUTO_YES=false\n{guards}\n{block}\necho \"chosen: $ANSIBLE_DIR\""
        return subprocess.run(["bash", "-ec", script], input=typed, capture_output=True, text=True, timeout=10,
                              env={"HOME": str(home), "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})

    def test_an_answer_that_cannot_be_used_does_not_end_the_installation(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            (home / "my-ansible").mkdir()
            for typed, chosen, refused in (
                ("n\n", "NoNe", 0), ("\n", "NoNe", 0), ("skip\n", "NoNe", 0), ("", "NoNe", 0),
                ("~/my-ansible\n", home / "my-ansible", 0),
                (f"ansible\n/\n{home}/my-ansible\n", home / "my-ansible", 2),
                ("/etc\nno\n", "NoNe", 1),
                (f"{home}/made-later\n", home / "made-later", 0),
            ):
                with self.subTest(typed=typed):
                    result = self.ask(home, typed)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"chosen: {chosen}\n", result.stdout)
                    self.assertEqual(result.stderr.count("Refusing"), refused, result.stderr)


class SecondTryTests(unittest.TestCase):
    def test_telemetry_is_not_copied_into_itself(self):
        # A first installation that was cut off left the folder there.
        copy = INSTALL[INSTALL.index("copy_telemetry() {\n"):]
        copy = copy[:copy.index("\nsudo chown")]
        self.assertIn("copy_telemetry -rT telemetry ", copy)
        with tempfile.TemporaryDirectory() as folder:
            script = f'sudo() {{ "$@"; }}\nNFA_INSTALL_DIR={folder}\n{copy}\n{copy}'
            result = subprocess.run(["bash", "-ec", script], cwd=ROOT, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(sorted(path.name for path in Path(folder, "telemetry").iterdir()),
                             sorted(path.name for path in (ROOT / "telemetry").iterdir()))


if __name__ == "__main__":
    unittest.main()
