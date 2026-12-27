"""The install tree keeps its .gitignore across an update.

The nightly cron commit runs "git add -A" in the install tree. An update
removes and recopies that tree, so the .gitignore that keeps collection output
out of the history has to be put back. Runs the real install.sh sections
against temporary directories with a pass-through sudo.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from nfa.test_dhcp_multi_pool import shell_function

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text()


def section(start, end):
    _, found, rest = INSTALL.partition(start)
    assert found, start
    body, found, _ = rest.partition(end)
    assert found, end
    return start + body


UPDATE = "\n".join((
    "set -e",
    'sudo() { "$@"; }',
    shell_function(INSTALL, "runtime_gitignore"),
    'NFA_INSTALL_DIR=$1; _preserved_dir=$2',
    section("    # Preserve git history (tracks config changes over time)\n",
            "    # Web mutations are now quiesced"),
    # The update's remove and recopy of the packaged tree.
    'rm -rf "$NFA_INSTALL_DIR"; mkdir "$NFA_INSTALL_DIR"; echo code > "$NFA_INSTALL_DIR/monitor.sh"',
    section("# Restore git history (update mode)\n", "# Clean up preserved temp dir"),
))


@unittest.skipUnless(shutil.which("git"), "needs git")
class RuntimeGitignoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.install_dir = Path(folder.name) / "nfa"
        self.install_dir.mkdir()
        self.preserved = Path(folder.name) / "preserved"
        self.preserved.mkdir()
        self.git("init", "-q")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.install_dir), *args], text=True,
                              capture_output=True, check=True, timeout=10).stdout

    def update(self):
        result = subprocess.run(
            ["bash", "-c", UPDATE, "update", str(self.install_dir), str(self.preserved)],
            text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_update_restores_a_lost_gitignore(self):
        self.update()
        for path in ("monitor-results/bgp_history.json", "lldp-results/leaf-01.txt",
                     "__pycache__/monitor.pyc", "collect.log", "devices.yaml"):
            target = self.install_dir / path
            target.parent.mkdir(exist_ok=True)
            target.write_text("data\n")
        self.git("add", "-A")
        staged = set(self.git("diff", "--cached", "--name-only").split())
        self.assertEqual(staged, {".gitignore", "devices.yaml", "monitor.sh"})

    def test_update_keeps_the_operator_gitignore(self):
        (self.install_dir / ".gitignore").write_text("monitor-results/\nsite-notes/\n")
        self.update()
        self.assertEqual((self.install_dir / ".gitignore").read_text(),
                         "monitor-results/\nsite-notes/\n")

    def test_tree_without_git_history_gets_no_gitignore(self):
        shutil.rmtree(self.install_dir / ".git")
        self.update()
        self.assertFalse((self.install_dir / ".gitignore").exists())

    def test_fresh_install_commits_beside_a_lock_it_cannot_read(self):
        # nfa-recovery.service makes it as root for the group www-data, which
        # the shell that runs the installer has only after the next login.
        (self.install_dir / "devices.yaml").write_text("devices: {}\n")
        lock = self.install_dir / "bmc.yaml.lock"
        lock.touch()
        lock.chmod(0)
        script = "\n".join((
            "set -e", "step() { :; }", shell_function(INSTALL, "runtime_gitignore"),
            "NFA_INSTALL_DIR=$1; NFA_USER=nfa",
            section('step "Initializing git repository in $NFA_INSTALL_DIR..."',
                    "    # Configure git for group permissions"),
            "fi"))
        scratch = str(self.preserved)
        result = subprocess.run(
            ["bash", "-c", script, "install", str(self.install_dir)], text=True, capture_output=True, timeout=20,
            env=dict(os.environ, HOME=scratch, XDG_CONFIG_HOME=scratch, GIT_CONFIG_GLOBAL=scratch + "/gitconfig"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("ls-files").split(), [".gitignore", "devices.yaml"])
        self.assertEqual(self.git("log", "--format=%s").strip(), "Initial NFA configuration")

    def start_history(self, mode, *, user="$(id -un)", admin="false", config=""):
        """The end of the installer, for a folder that holds a file and no history."""
        shutil.rmtree(self.install_dir)
        self.install_dir.mkdir()
        (self.install_dir / "devices.yaml").write_text("devices: {}\n")
        scratch = self.preserved
        (scratch / "gitconfig").write_text(config)
        script = "\n".join((
            "set -e", "step() { :; }", shell_function(INSTALL, "runtime_gitignore"),
            f'NFA_INSTALL_DIR=$1; NFA_SRC_DIR=$PWD; INSTALL_MODE={mode}; NFA_USER="{user}"; ADMIN_UPDATE={admin}',
            section("# An update starts the history where the first installation was cut off.\n",
                    "# Fresh telemetry choices use privileged"),
            '[[ "$PWD" == "$NFA_SRC_DIR" ]]', "echo the installer went on"))
        result = subprocess.run(
            ["bash", "-c", script, "install", str(self.install_dir)], cwd=scratch, text=True, capture_output=True,
            timeout=20, env=dict(os.environ, HOME=str(scratch), XDG_CONFIG_HOME=str(scratch),
                                 GIT_CONFIG_GLOBAL=str(scratch / "gitconfig")))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("the installer went on", result.stdout)
        return result

    def test_an_update_starts_the_history_a_cut_installation_did_not(self):
        for mode in ("fresh", "update"):
            with self.subTest(mode=mode):
                self.start_history(mode)
                self.assertEqual(self.git("ls-files").split(), [".gitignore", "devices.yaml"])
                self.assertEqual(self.git("log", "--format=%s").strip(), "Initial NFA configuration")
                self.assertTrue(os.access(self.install_dir / ".git/hooks/post-merge", os.X_OK))

    def test_only_the_account_of_the_folder_starts_it(self):
        for options in ({"admin": "true"}, {"user": "somebody-else"}):
            with self.subTest(options=options):
                self.start_history("update", **options)
                self.assertFalse((self.install_dir / ".git").exists())

    def test_a_commit_that_fails_does_not_end_the_installation(self):
        (self.preserved / "pre-commit").write_text("#!/bin/sh\nexit 1\n")
        (self.preserved / "pre-commit").chmod(0o755)
        for mode in ("fresh", "update"):
            with self.subTest(mode=mode):
                result = self.start_history(mode, config=f"[core]\n\thooksPath = {self.preserved}\n")
                self.assertIn("The first commit failed", result.stderr)
                self.assertTrue((self.install_dir / ".git/hooks/post-merge").exists())

    def test_an_account_that_signs_its_commits_has_a_history_too(self):
        # The nightly job has nobody who types a passphrase.
        sign = "[commit]\n\tgpgSign = true\n[gpg]\n\tprogram = /bin/false\n"
        self.assertEqual(self.start_history("fresh", config=sign).stderr, "")
        self.assertEqual(self.git("log", "--format=%s").strip(), "Initial NFA configuration")
        nightly = next(line for line in INSTALL.splitlines() if "auto: " in line and "git add -A" in line)
        self.assertIn("|| git -c commit.gpgsign=false commit ", nightly)
        # Without the folder it must not commit what lies in the home folder.
        self.assertIn("cd $q_install || exit 0; ", nightly)

    def test_fresh_install_writes_the_same_list(self):
        fresh = section('step "Initializing git repository in $NFA_INSTALL_DIR..."',
                        "git init -q -b main")
        self.assertIn("runtime_gitignore > .gitignore", fresh)


if __name__ == "__main__":
    unittest.main()
