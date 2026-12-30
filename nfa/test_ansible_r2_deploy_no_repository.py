"""get-modified-devices tells a project without git from a git fault.

Both answer success:false with git's own text. no_repository is true only
for a directory that has no .git entry here or above; a damaged repository
prints the very same "not a git repository" line and stays a fault.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
HOSTS = ("leaf1", "leaf2")


@unittest.skipUnless(shutil.which("git"), "git is required")
class NoRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.html_dir = self.root / "html"
        self.html_dir.mkdir()
        # The CGI runs beside a stub auth-guard.sh; its scratch files stay in
        # the test directory and no installed NFA configuration is read.
        source = (ROOT / "html" / "ansible-api.sh").read_text(encoding="utf-8")
        source = source.replace("/var/lib/nfa/ansible-", f"{self.root}/ansible-")
        source = source.replace("/usr/local/bin/nfa-config", f"{self.root}/no-nfa-config")
        (self.html_dir / "ansible-api.sh").write_text(source, encoding="utf-8")
        (self.html_dir / "auth-guard.sh").write_text(
            "#!/usr/bin/env bash\nrequire_admin() { NFA_AUTH_USER=admin; NFA_AUTH_ROLE=admin; }\n",
            encoding="utf-8")
        self.ansible = self.root / "ansible"
        (self.ansible / "inventory" / "host_vars").mkdir(parents=True)
        for host in HOSTS:
            (self.ansible / "inventory" / "host_vars" / f"{host}.yaml").write_text("mtu: 9216\n", encoding="utf-8")
        # Git stops looking at the test directory, takes no repository from
        # the caller and reads no developer config.
        self.base_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.base_env["GIT_CEILING_DIRECTORIES"] = str(self.root)
        self.git_env = {**self.base_env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def git(self, *args, cwd=None):
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
            cwd=cwd or self.ansible, env=self.git_env, check=True, capture_output=True)

    def commit_all(self):
        self.git("init", "-q", ".")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "initial")

    def call(self, ansible_dir=None, **extra_env):
        env = {
            **self.base_env,
            # The assertions read git's untranslated messages.
            "LC_ALL": "C",
            "REQUEST_METHOD": "GET",
            "QUERY_STRING": "action=get-modified-devices",
            "ANSIBLE_DIR": str(ansible_dir or self.ansible),
            "EDITOR_ROOT": str(self.ansible),
            "NFA_DIR": str(ROOT / "nfa"),
            "FABRIC_LOCK_DIR": str(self.root / "locks"),
            **extra_env,
        }
        proc = subprocess.run(
            ["bash", str(self.html_dir / "ansible-api.sh")],
            env=env, capture_output=True, timeout=20, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        _, _, payload = proc.stdout.decode("utf-8", errors="replace").partition("\n\n")
        return json.loads(payload)

    def test_project_without_git_is_flagged_as_no_repository(self):
        result = self.call()
        self.assertFalse(result["success"], result)
        self.assertIs(result["no_repository"], True)
        self.assertIn("not a git repository", result["error"])
        self.assertNotIn("modified_devices", result)

    def test_repository_without_head_is_a_fault_with_the_same_git_text(self):
        self.commit_all()
        (self.ansible / ".git" / "HEAD").unlink()
        result = self.call()
        self.assertFalse(result["success"], result)
        self.assertIs(result["no_repository"], False)
        self.assertIn("not a git repository", result["error"])

    def test_corrupt_index_is_a_fault(self):
        self.commit_all()
        (self.ansible / ".git" / "index").write_bytes(b"garbage")
        result = self.call()
        self.assertFalse(result["success"], result)
        self.assertIs(result["no_repository"], False)

    def test_damaged_repository_above_the_project_is_found(self):
        self.commit_all()
        (self.ansible / ".git" / "HEAD").unlink()
        project = self.ansible / "sub"
        (project / "inventory" / "host_vars").mkdir(parents=True)
        result = self.call(ansible_dir=project)
        self.assertFalse(result["success"], result)
        self.assertIs(result["no_repository"], False)

    def test_gitfile_that_points_nowhere_is_a_fault(self):
        # A worktree or submodule keeps a .git file, not a directory.
        (self.ansible / ".git").write_text("gitdir: /nonexistent/worktrees/project\n", encoding="utf-8")
        result = self.call()
        self.assertFalse(result["success"], result)
        self.assertIs(result["no_repository"], False)

    def test_dangling_git_link_is_a_fault(self):
        (self.ansible / ".git").symlink_to(self.root / "gone" / ".git")
        result = self.call()
        self.assertFalse(result["success"], result)
        self.assertIs(result["no_repository"], False)

    def test_git_does_not_look_above_its_ceiling_and_neither_does_the_flag(self):
        # A repository above the ceiling is one git never reaches: the project
        # is as much without git as one with nothing above it.
        self.git("init", "-q", ".", cwd=self.root)
        result = self.call(GIT_CEILING_DIRECTORIES=str(self.ansible.parent))
        self.assertFalse(result["success"], result)
        self.assertIs(result["no_repository"], True)

    def test_project_inside_a_bare_repository_is_a_fault(self):
        # git finds a repository here, only no work tree: not "no git at all".
        bare = self.root / "bare.git"
        self.git("init", "-q", "--bare", str(bare), cwd=self.root)
        project = bare / "project"
        (project / "inventory" / "host_vars").mkdir(parents=True)
        # A system-wide safe.bareRepository=explicit makes git refuse earlier.
        result = self.call(ansible_dir=project, GIT_CONFIG_NOSYSTEM="1")
        self.assertFalse(result["success"], result)
        self.assertIs(result["no_repository"], False)

    def test_missing_git_is_a_fault(self):
        # PATH keeps every tool the CGI needs except git.
        tools = self.root / "tools"
        tools.mkdir()
        for name in ("bash", "python3", "cat", "rm", "mkdir", "dirname", "basename", "date", "id", "sed", "awk",
                     "grep", "tr", "cut", "head", "sort", "wc", "chmod", "chgrp", "touch", "env", "stat", "flock",
                     "find", "mktemp", "xargs"):
            path = shutil.which(name)
            if path:
                (tools / name).symlink_to(path)
        result = self.call(PATH=str(tools))
        self.assertFalse(result["success"], result)
        self.assertIs(result["no_repository"], False)

    def test_healthy_repository_answers_as_before(self):
        self.commit_all()
        self.assertEqual(self.call(), {"success": True, "modified_devices": [], "count": 0})
        (self.ansible / "inventory" / "host_vars" / "leaf1.yaml").write_text("mtu: 1500\n", encoding="utf-8")
        self.assertEqual(self.call(), {"success": True, "modified_devices": ["leaf1"], "count": 1})


if __name__ == "__main__":
    unittest.main()
