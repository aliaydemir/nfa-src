#!/usr/bin/env python3
"""An uninstall ends on a host without Docker and keeps every file it names.

Every installation has the files of the telemetry stack, Docker only one with
telemetry. The uninstaller took the missing Docker for a stack that could not
be removed: it ended as incomplete, with exit code 1, and left the
configuration in /etc, however often it was started again.

Whoever had started a job on the Setup page, a run or an update, kept
~/.nfa-state: the files of these jobs are writable by the account's own group,
which the uninstaller refused, with a traceback and then "removed".

"Keep selected data" promised bmc.yaml and deleted it. And whoever started the
uninstaller again, as it had asked to, lost everything that was kept: the
second run found no live files and put an empty snapshot in place of the first.
"""

from __future__ import annotations

import getpass
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
UNINSTALL = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
START = 'step "Removing telemetry stack..."\n'
STEP = START + UNINSTALL.split(START, 1)[1].split("# ─── Optional source checkout pre-commit", 1)[0]


class StateFolderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-uninstall-state-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.state = self.home / ".nfa-state"
        # What a run on the Setup page leaves on Ubuntu, cut off by a restart
        (self.state / "run.active").mkdir(parents=True)
        for name in ("run.last-job", "run.start.lock", "run.pid", "run.active/job_id"):
            (self.state / name).write_text("x\n")
            (self.state / name).chmod(0o664)
        (self.state / "run.active").chmod(0o775)
        self.state.chmod(0o775)

    def remove(self, dry_run="false"):
        start = UNINSTALL.index("remove_native_nfa_state() {\n")
        function = UNINSTALL[start:UNINSTALL.index("remove_native_nfa_fixed_tree() {\n", start)]
        home = "home = account.pw_dir\n"
        self.assertEqual(function.count(home), 1)
        script = "sudo() { \"$@\"; }\nDRY_RUN=%s\n%s\nremove_native_nfa_state %s && echo DONE\n" % (
            dry_run, function.replace(home, "home = %r\n" % str(self.home)), getpass.getuser())
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)

    def test_what_the_jobs_of_setup_left_is_removed(self):
        rehearsal = self.remove(dry_run="true")
        self.assertIn("DRY-RUN  validated safe removal", rehearsal.stdout, rehearsal.stderr)
        self.assertTrue((self.state / "run.active/job_id").exists())
        result = self.remove()
        self.assertEqual((result.stdout, result.stderr), ("DONE\n", ""))
        self.assertFalse(self.state.exists())

    def test_a_refusal_is_not_reported_as_removed(self):
        os.chmod(self.state / "run.pid", 0o666)
        for dry_run in ("true", "false"):
            with self.subTest(dry_run=dry_run):
                result = self.remove(dry_run)
                self.assertEqual(result.stdout, "")
                self.assertIn("world-writable entry in .nfa-state: run.pid", result.stderr)
                self.assertTrue((self.state / "run.pid").exists())

    def test_no_step_loses_the_status_of_its_program(self):
        # Each of these functions says more after its program
        for name in ("NATIVE_STATE", "NATIVE_TREE", "TEMP_FILES", "WEB_RUNTIME"):
            self.assertRegex(UNINSTALL, r"(?m)^    sudo python3 - .* <<'PYTHON_REMOVE_%s' \|\| return 1$" % name)


class TelemetryStepTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-uninstall-telemetry-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "nfa/telemetry").mkdir(parents=True)
        (self.root / "nfa/telemetry/docker-compose.yaml").write_text("services: {}\n")
        (self.root / "bin").mkdir()

    def tool(self, name, body):
        path = self.root / "bin" / name
        path.write_text("#!/bin/bash\n" + body)
        path.chmod(0o755)

    def run_step(self, dry_run="false"):
        # No tool of this machine is found, only what the test puts into bin.
        script = f"""
            step() {{ :; }}
            sudo() {{ "$@"; }}
            record_cleanup_failure() {{ echo "FAILED: $1"; }}
            DRY_RUN={dry_run}; NFA_INSTALL_DIR={self.root}/nfa
            {STEP}"""
        result = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, timeout=20,
                                env={"PATH": str(self.root / "bin"), "CALLS": str(self.root / "calls")})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_a_host_without_docker_has_no_stack_to_remove(self):
        for dry_run in ("false", "true"):
            with self.subTest(dry_run=dry_run):
                self.assertEqual(self.run_step(dry_run), "Docker Compose is not installed, no telemetry stack to remove")

    def test_docker_without_compose_cannot_have_started_it(self):
        self.tool("docker", "echo \"docker: 'compose' is not a docker command.\" >&2; exit 1\n")
        self.assertEqual(self.run_step(), "Docker Compose is not installed, no telemetry stack to remove")

    def test_containers_without_compose_are_reported(self):
        self.tool("docker", '[ "$1" = ps ] && echo 0123456789ab\n')
        self.assertEqual(self.run_step(), "FAILED: Telemetry containers remain, and Docker Compose that started them is not found")

    def test_the_stack_is_removed_with_its_volumes(self):
        for name, prefix in (("docker", "compose "), ("docker-compose", "")):
            with self.subTest(tool=name):
                self.tool(name, 'echo "$PWD: $*" >> "$CALLS"\n')
                self.assertEqual(self.run_step(), "telemetry containers + volumes removed")
                self.assertIn(f"{self.root}/nfa/telemetry: {prefix}down -v", (self.root / "calls").read_text())
                (self.root / "bin" / name).unlink()

    def test_a_stack_that_cannot_be_removed_is_still_reported(self):
        self.tool("docker", '[ "$2" = version ] || [ "$1" = ps ]\n')
        self.assertEqual(self.run_step(), "FAILED: Telemetry compose project/volumes could not be removed")


KEEP_START = 'KEEP_DATA_ROOT="$NFA_INSTALL_DIR/uninstall-kept-data"\n'
KEEP_STEP = KEEP_START + UNINSTALL.split(KEEP_START, 1)[1].split("# The retained copy is committed.", 1)[0]
SNAPSHOT_CHECK = "valid_keep_data_snapshot() {" + UNINSTALL.split("valid_keep_data_snapshot() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"


class KeepDataStepTests(unittest.TestCase):
    """The step that copies the data, as often as the uninstaller is started."""

    LIVE = {"nfa/devices.yaml": "setup/devices.yaml", "nfa/bmc.yaml": "setup/bmc.yaml",
            "nfa/alert-states/state.json": "runtime/alert-states/state.json",
            "web/topology.dot": "setup/topology.dot", "web/configs/leaf-01.txt": "history/configs/leaf-01.txt"}

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-uninstall-keep-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.kept = self.root / "nfa/uninstall-kept-data"
        self.install("first")

    def install(self, text):
        for name in [*self.LIVE, "nfa/monitor.sh", "web/index.html"]:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{text} {name}")

    def take_away(self, tree):
        for path in (self.root / tree).iterdir():
            if path != self.kept:
                subprocess.run(["rm", "-r", str(path)], check=True, timeout=10)

    def keep(self):
        complete = (self.root / "nfa/devices.yaml").exists() and (self.root / "nfa/monitor.sh").exists()
        script = f"""
            step() {{ :; }}
            run() {{ eval "$1"; }}
            sudo() {{ if [[ "$1" == install ]]; then mkdir -p -- "${{@:9}}"; else "$@"; fi; }}
            rollback_keep_data_quiesce() {{ :; }}
            {SNAPSHOT_CHECK}
            KEEP_DATA=true; DRY_RUN=false; NFA_USER=nfa; PARTIAL_INSTALL_TREE={"false" if complete else "true"}
            NFA_INSTALL_DIR={self.root}/nfa; WEB_ROOT={self.root}/web
            {KEEP_STEP}"""
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return {str(path.relative_to(self.kept)): path.read_text() for path in self.kept.rglob("*") if path.is_file()}

    def test_a_second_run_keeps_what_the_first_one_has_saved(self):
        expected = {kept: f"first {live}" for live, kept in self.LIVE.items()}
        self.assertEqual(self.keep(), expected)
        self.take_away("web")
        self.assertEqual(self.keep(), expected, "stopped after the web files")
        self.take_away("nfa")
        self.assertEqual(self.keep(), expected, "everything was removed")
        self.assertEqual(self.keep(), expected, "and once more")

    def test_a_folder_that_was_only_emptied_does_not_replace_the_kept_one(self):
        # A folder on a mount of its own stays, and a delete can be interrupted.
        (self.root / "web/configs/leaf-02.txt").write_text("first leaf-02")
        expected = self.keep()
        self.assertEqual(expected["history/configs/leaf-02.txt"], "first leaf-02")
        for gone in ("nfa/monitor.sh", "web/index.html", "nfa/alert-states/state.json", "web/configs/leaf-01.txt"):
            (self.root / gone).unlink()
        (self.root / "nfa/devices.yaml").write_text("changed since")
        self.assertEqual(self.keep(), dict(expected, **{"setup/devices.yaml": "changed since"}))

    def test_a_link_in_the_kept_data_is_replaced_and_not_followed(self):
        self.keep()
        elsewhere = self.root / "elsewhere"
        elsewhere.write_text("of somebody else")
        kept = self.kept / "history/configs/leaf-01.txt"
        kept.unlink()
        kept.symlink_to(elsewhere)
        (self.root / "nfa/monitor.sh").unlink()
        self.assertEqual(self.keep()["history/configs/leaf-01.txt"], "first web/configs/leaf-01.txt")
        self.assertEqual(elsewhere.read_text(), "of somebody else")

    def test_a_new_installation_replaces_what_an_older_one_left(self):
        self.keep()
        self.install("second")
        (self.root / "nfa/bmc.yaml").unlink()
        self.assertEqual(self.keep(), {kept: f"second {live}" for live, kept in self.LIVE.items() if live != "nfa/bmc.yaml"})


class KeptDataTests(unittest.TestCase):
    def test_every_file_that_the_guide_promises_is_kept(self):
        promised = README.split("The retained set is exactly:", 1)[1].split("- Setup configuration:", 1)[1].split(";", 1)[0]
        kept = re.findall(r'\$KEEP_DATA_STAGE/setup/([\w.-]+)"', UNINSTALL)
        self.assertEqual(sorted(kept), sorted(re.findall(r"`([\w.-]+)`", promised)))
        self.assertIn("bmc.yaml", kept)
        for name in kept:
            self.assertRegex(UNINSTALL, rf'preserve_keep_file "\$(?:NFA_INSTALL_DIR|WEB_ROOT)/{re.escape(name)}" ')


if __name__ == "__main__":
    unittest.main()
