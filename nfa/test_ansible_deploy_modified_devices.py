"""get-modified-devices reports git failures instead of an empty device list."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
HOSTS = ("leaf1", "leaf2", "leaf3", "leaf4")


@unittest.skipUnless(shutil.which("git"), "git is required")
class ModifiedDevicesGitErrorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.html_dir = self.root / "html"
        self.html_dir.mkdir()
        # The CGI runs beside a stub auth-guard.sh. Its scratch files
        # (ANSIBLE_HOME, git config) stay inside the test directory, and an
        # installed NFA configuration cannot point it at a real project.
        source = (ROOT / "html" / "ansible-api.sh").read_text(encoding="utf-8")
        source = source.replace("/var/lib/nfa/ansible-", f"{self.root}/ansible-")
        source = source.replace("/usr/local/bin/nfa-config", f"{self.root}/no-nfa-config")
        (self.html_dir / "ansible-api.sh").write_text(source, encoding="utf-8")
        (self.html_dir / "auth-guard.sh").write_text(
            "#!/usr/bin/env bash\nrequire_admin() { NFA_AUTH_USER=admin; NFA_AUTH_ROLE=admin; }\n",
            encoding="utf-8")
        self.ansible = self.root / "ansible"
        (self.ansible / "inventory" / "host_vars").mkdir(parents=True)
        (self.ansible / "inventory" / "group_vars" / "all").mkdir(parents=True)
        for host in HOSTS:
            self.host_file(host).write_text("mtu: 9216\n", encoding="utf-8")
        self.group_file = self.ansible / "inventory" / "group_vars" / "all" / "commons.yaml"
        self.group_file.write_text("ntp: 192.0.2.1\n", encoding="utf-8")
        # Git must not walk up into a repository that happens to hold the
        # temporary directory, inherit one from the caller (GIT_DIR inside a
        # hook), or read the developer's own config.
        self.base_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.base_env["GIT_CEILING_DIRECTORIES"] = str(self.root)
        self.git_env = {**self.base_env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def host_file(self, host, suffix="yaml"):
        return self.ansible / "inventory" / "host_vars" / f"{host}.{suffix}"

    def git(self, *args):
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
            cwd=self.ansible, env=self.git_env, check=True, capture_output=True)

    def commit_all(self):
        self.git("init", "-q", ".")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "initial")

    def call(self, action):
        env = {
            **self.base_env,
            # git translates its messages (LANG=tr_TR.UTF-8, LANGUAGE=de); the
            # assertions read the untranslated ones. LC_ALL=C overrides them all.
            "LC_ALL": "C",
            "REQUEST_METHOD": "GET",
            "QUERY_STRING": f"action={action}",
            "ANSIBLE_DIR": str(self.ansible),
            "EDITOR_ROOT": str(self.ansible),
            "NFA_DIR": str(ROOT / "nfa"),
            "FABRIC_LOCK_DIR": str(self.root / "locks"),
        }
        proc = subprocess.run(
            ["bash", str(self.html_dir / "ansible-api.sh")],
            env=env, capture_output=True, timeout=20, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        _, _, payload = proc.stdout.decode("utf-8", errors="replace").partition("\n\n")
        return json.loads(payload)

    def test_directory_that_is_not_a_repository_is_an_error(self):
        result = self.call("get-modified-devices")
        self.assertFalse(result["success"], result)
        self.assertIn("not a git repository", result["error"])
        self.assertNotIn("modified_devices", result)
        # Same verdict as git-status on the same tree.
        self.assertFalse(self.call("git-status")["success"])

    def test_git_wording_is_read_untranslated_whatever_the_callers_locale(self):
        # A shell with LANG=tr_TR.UTF-8 or LANGUAGE=de makes git translate
        # "fatal: not a git repository"; the CGI sets both for itself.
        self.base_env.update({"LANG": "de_DE.UTF-8", "LC_ALL": "de_DE.UTF-8",
                              "LC_MESSAGES": "de_DE.UTF-8", "LANGUAGE": "de"})
        result = self.call("get-modified-devices")
        self.assertFalse(result["success"], result)
        self.assertIn("not a git repository", result["error"])

    def test_corrupt_index_is_an_error_and_not_an_empty_list(self):
        self.commit_all()
        self.host_file("leaf1").write_text("mtu: 1500\n", encoding="utf-8")
        (self.ansible / ".git" / "index").write_bytes(b"garbage")
        result = self.call("get-modified-devices")
        self.assertFalse(result["success"], result)
        self.assertIn("index", result["error"])
        self.assertEqual(result["error"], result["error"].strip())

    def test_clean_tree_is_an_empty_success(self):
        self.commit_all()
        self.assertEqual(self.call("get-modified-devices"),
                         {"success": True, "modified_devices": [], "count": 0})

    def test_unstaged_staged_untracked_and_deleted_host_vars_are_listed(self):
        self.commit_all()
        self.host_file("leaf1").write_text("mtu: 1500\n", encoding="utf-8")
        self.host_file("leaf2").write_text("mtu: 1500\n", encoding="utf-8")
        self.git("add", "inventory/host_vars/leaf2.yaml")
        self.host_file("new1", "yml").write_text("mtu: 1500\n", encoding="utf-8")
        self.git("rm", "-q", "inventory/host_vars/leaf4.yaml")
        # group_vars never mark a device
        self.group_file.write_text("ntp: 192.0.2.2\n", encoding="utf-8")
        self.assertEqual(
            self.call("get-modified-devices"),
            {"success": True, "modified_devices": ["leaf1", "leaf2", "leaf4", "new1"], "count": 4})

    def test_a_device_whose_variables_are_a_folder_has_the_name_of_the_folder(self):
        """host_vars/leaf5/main.yaml was "main", a file without an inventory host, and the switch had no mark."""
        folder = self.ansible / "inventory/host_vars/leaf5"
        (folder / "more").mkdir(parents=True)
        for name in ("main.yaml", "vault.yml", "more/ports.yaml"):
            (folder / name).write_text("mtu: 9216\n", encoding="utf-8")
        self.commit_all()
        (folder / "main.yaml").write_text("mtu: 1500\n", encoding="utf-8")
        self.host_file("leaf1").write_text("mtu: 1500\n", encoding="utf-8")
        self.assertEqual(self.call("get-modified-devices")["modified_devices"], ["leaf1", "leaf5"])
        (folder / "more/ports.yaml").write_text("a: 1\n", encoding="utf-8")
        self.host_file("leaf1").write_text("mtu: 9216\n", encoding="utf-8")
        self.assertEqual(self.call("get-modified-devices")["modified_devices"], ["leaf5"])

    def test_repository_without_commits_lists_every_host_and_is_not_an_error(self):
        self.git("init", "-q", ".")
        result = self.call("get-modified-devices")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["modified_devices"], list(HOSTS))
        self.assertEqual(result["count"], len(HOSTS))

    def test_scan_takes_no_lock_and_leaves_no_scratch_file(self):
        self.commit_all()
        self.host_file("leaf3").write_text("mtu: 1500\n", encoding="utf-8")
        locks = self.root / "locks"
        locks.mkdir()
        lock_file = locks / "fabric-api.lock"
        lock_file.touch()
        holder = None
        if shutil.which("flock"):
            holder = subprocess.Popen(
                ["flock", str(lock_file), "-c", "echo ready; read -r release"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            self.assertEqual(holder.stdout.readline(), "ready\n")
        try:
            # The periodic scan keeps answering while a deploy holds the lock.
            self.assertEqual(self.call("get-modified-devices"),
                             {"success": True, "modified_devices": ["leaf3"], "count": 1})
        finally:
            if holder is not None:
                holder.communicate("\n", timeout=5)
        self.assertEqual(list((self.root / "ansible-www").glob("git-modified-err.*")), [])


if __name__ == "__main__":
    unittest.main()
