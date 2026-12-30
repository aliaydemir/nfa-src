"""Editor root vs. Ansible repository: .git stays closed and paths are mapped.

The Fabric Editor shows and sends paths relative to EDITOR_ROOT, while git
works relative to ANSIBLE_DIR. The two are the same directory on a native
install, but not in the Docker layout (EDITOR_ROOT=/home/nfa,
ANSIBLE_DIR=/home/nfa/ansible) or when the editor root is a subdirectory of
the repository. Every test here runs the real CGI in those three layouts.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SECRET = "https://bot:SECRET_TOKEN@git.invalid/lab/ansible.git"
INSTALLED_HELPER = "/usr/local/bin/nfa-config"


def _realpath_supports_missing():
    try:
        return subprocess.run(["realpath", "-m", "/nonexistent/x"], capture_output=True,
                              timeout=5, check=False).returncode == 0
    except OSError:
        return False


CGI_TOOLS = bool(shutil.which("git") and shutil.which("flock")) and _realpath_supports_missing()
CGI_TOOLS_REASON = "git, flock and a realpath with -m are required"


class AnsibleEditorCgiCase(unittest.TestCase):
    """Runs a private copy of html/ansible-api.sh as a CGI on a temporary git repository."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        html_dir = self.root / "html"
        html_dir.mkdir()
        # The CGI keeps git config, job state and Ansible temp files under fixed
        # /var/lib/nfa/ansible-* paths; this copy keeps them inside the temp directory.
        source = (ROOT / "html" / "ansible-api.sh").read_text(encoding="utf-8")
        # An installed host has /usr/local/bin/nfa-config. The CGI evaluates its
        # output after the environment set below, which would point this copy
        # at the installed Ansible project, where these tests reset and pull.
        # The copy looks for a helper that is not there.
        self.assertIn(INSTALLED_HELPER, source,
                      "html/ansible-api.sh no longer loads its configuration from "
                      "/usr/local/bin/nfa-config; update this test so the CGI copy "
                      "cannot reach an installed /etc/nfa.conf")
        # In /tmp another account could be there first, with settings that run its programs
        self.assertNotIn("/tmp/", source)
        source = source.replace(INSTALLED_HELPER, f"{self.root}/no-nfa-config")
        self.cgi = html_dir / "ansible-api.sh"
        self.cgi.write_text(source.replace("/var/lib/nfa/ansible-", f"{self.root}/state/ansible-"), encoding="utf-8")
        (html_dir / "auth-guard.sh").write_text(
            "#!/usr/bin/env bash\nrequire_admin() { NFA_AUTH_USER=admin; NFA_AUTH_ROLE=admin; }\n",
            encoding="utf-8",
        )
        # Nothing here may run for real: sudo starts playbooks and nothing else,
        # and ansible-playbook only records how it was called.
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        self.playbook_log = self.root / "playbook-calls.log"
        (bin_dir / "sudo").write_text('#!/bin/bash\n[[ "$6" == */run-playbook.sh ]] || exit 1\nshift 4\nexec "$@"\n',
                                      encoding="utf-8")
        (bin_dir / "ansible-playbook").write_text(
            f'#!/bin/sh\necho "$*" >> "{self.playbook_log}"\nexit 0\n', encoding="utf-8")
        for stub in bin_dir.iterdir():
            stub.chmod(0o755)

        self.home = self.root / "home"            # Docker: EDITOR_ROOT=/home/nfa
        self.repo = self.home / "ansible"         # Docker: ANSIBLE_DIR=/home/nfa/ansible
        self.repo.mkdir(parents=True)
        # The CGI runs "git config --global"; without these it would edit the
        # configuration of whoever runs the tests.
        (self.root / "xdg").mkdir()
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            "HOME": str(self.root),
            "XDG_CONFIG_HOME": str(self.root / "xdg"),
            "GIT_CONFIG_GLOBAL": str(self.root / "gitconfig"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "ANSIBLE_DIR": str(self.repo),
            "NFA_DIR": str(ROOT / "nfa"),
            "FABRIC_LOCK_DIR": str(self.root / "locks"),
            "FABRIC_LOCK_FILE": str(self.root / "locks" / "fabric-api.lock"),
        }

    def git(self, *args, cwd=None):
        proc = subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "init.defaultBranch=main", *args],
            cwd=cwd or self.repo, env=self.env, capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def commit_all(self, message="init", cwd=None):
        self.git("add", "-A", cwd=cwd)
        self.git("commit", "-qm", message, cwd=cwd)

    def call(self, query, editor_root=None, body=b"", method=None):
        env = {
            **self.env,
            "REQUEST_METHOD": method or ("POST" if body else "GET"),
            "QUERY_STRING": query,
            "CONTENT_LENGTH": str(len(body)) if body else "",
            "EDITOR_ROOT": str(editor_root or self.repo),
        }
        proc = subprocess.run(["bash", str(self.cgi)], input=body, env=env,
                              capture_output=True, timeout=30, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.headers, _, payload = proc.stdout.decode(errors="replace").partition("\n\n")
        return json.loads(payload)

    def post(self, query, editor_root=None, body=b""):
        return self.call(query, editor_root, body, method="POST")


@unittest.skipUnless(CGI_TOOLS, CGI_TOOLS_REASON)
class EditorRootGitTests(AnsibleEditorCgiCase):
    def setUp(self):
        super().setUp()
        (self.repo / "inventory" / "host_vars").mkdir(parents=True)
        (self.repo / "inventory" / "host_vars" / "leaf1.yaml").write_text("mtu: 9000\n")
        (self.repo / "playbooks").mkdir()
        (self.repo / "playbooks" / "site.yaml").write_text("- hosts: all\n")
        self.git("init", "-q", ".")
        self.commit_all()
        self.git("remote", "add", "origin", SECRET)

    # --- .git is closed at any depth, in every layout -----------------------
    def test_the_state_of_nfa_is_no_file_of_the_project(self):
        """In a container the editor shows the home of NFA."""
        for name in (".nfa-state/update.log", ".ssh/id_ed25519", "ansible/notes.txt"):
            path = self.repo.parent / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x\n")
        listed = self.call("action=list", editor_root=self.repo.parent)["files"]
        self.assertIn("ansible/notes.txt", listed)
        self.assertEqual([name for name in listed if name.startswith((".nfa-state", ".ssh"))], [])

    def test_git_directory_is_closed_at_any_depth(self):
        nested = self.repo / "roles" / "x"
        nested.mkdir(parents=True)
        self.git("init", "-q", ".", cwd=nested)
        nested_config = (nested / ".git" / "config").read_bytes()
        body = json.dumps({"content": "x\n"}).encode()
        for editor_root, prefix in ((self.repo, ""), (self.home, "ansible/")):
            for rel in (".git/config", "roles/x/.git/config", "./roles/x/../.git/config"):
                with self.subTest(root=editor_root.name, rel=rel):
                    self.assertEqual(self.call(f"action=read&file={prefix}{rel}", editor_root),
                                     {"success": False, "error": "Invalid file path"})
            for query in (f"action=write&file={prefix}.git/hooks/pre-commit",
                          f"action=write&file={prefix}roles/x/.git/config",
                          f"action=delete&file={prefix}.git/HEAD"):
                with self.subTest(root=editor_root.name, query=query):
                    self.assertEqual(self.post(query, editor_root, body),
                                     {"success": False, "error": "Invalid file path"})
            self.assertEqual(self.call(f"action=grep&query=url&path={prefix}.git", editor_root),
                             {"success": False, "error": "Invalid search path"})
        self.assertFalse((self.repo / ".git" / "hooks" / "pre-commit").exists())
        self.assertTrue((self.repo / ".git" / "HEAD").is_file())
        self.assertEqual((nested / ".git" / "config").read_bytes(), nested_config)

    def test_git_directory_is_closed_under_any_capitalisation(self):
        # A file system that ignores case (macOS, a bind mount from a macOS or
        # Windows host) opens .git under the name .GIT as well.
        body = json.dumps({"content": "x\n"}).encode()
        for editor_root, prefix in ((self.repo, ""), (self.home, "ansible/")):
            for rel in (".GIT/config", ".Git/config", "inventory/../.gIT/config"):
                with self.subTest(root=editor_root.name, rel=rel):
                    self.assertEqual(self.call(f"action=read&file={prefix}{rel}", editor_root),
                                     {"success": False, "error": "Invalid file path"})
            for query in (f"action=write&file={prefix}.GIT/hooks/pre-commit",
                          f"action=delete&file={prefix}.Git/HEAD",
                          f"action=git-reset-file&file={prefix}.GIT/config"):
                with self.subTest(root=editor_root.name, query=query):
                    self.assertEqual(self.post(query, editor_root, body),
                                     {"success": False, "error": "Invalid file path"})
            self.assertEqual(self.call(f"action=grep&query=url&path={prefix}.GIT", editor_root),
                             {"success": False, "error": "Invalid search path"})
        self.assertFalse((self.repo / ".git" / "hooks" / "pre-commit").exists())
        self.assertTrue((self.repo / ".git" / "HEAD").is_file())
        self.assertEqual([p.name for p in self.repo.iterdir() if p.name.lower() == ".git"], [".git"])

    def test_names_that_only_start_with_dot_git_stay_editable(self):
        (self.repo / ".gitignore").write_text("*.retry\n")
        (self.repo / "roles").mkdir()
        (self.repo / "roles" / ".gitkeep").write_text("")
        self.assertTrue(self.call("action=read&file=.gitignore")["success"])
        self.assertTrue(self.call("action=read&file=ansible/roles/.gitkeep", self.home)["success"])

    def test_grep_never_returns_git_internals(self):
        (self.repo / "inventory" / "notes.txt").write_text("SECRET_TOKEN is not here\n")
        for editor_root in (self.repo, self.home):
            with self.subTest(root=editor_root.name):
                result = self.call("action=grep&query=SECRET_TOKEN&path=.", editor_root)
                self.assertTrue(result["success"])
                self.assertIn("notes.txt", result["output"])
                self.assertNotIn(".git", result["output"])
                self.assertNotIn("git.invalid", result["output"])

    # --- search default follows the Ansible inventory -----------------------
    def test_search_without_path_searches_the_ansible_inventory(self):
        same = self.call("action=grep&query=mtu")
        self.assertIn("inventory/host_vars/leaf1.yaml", same["output"])
        # An explicit path=inventory, which older pages send, is the same search
        self.assertEqual(self.call("action=grep&query=mtu&path=inventory"), same)
        docker = self.call("action=grep&query=mtu", self.home)
        self.assertTrue(docker["success"])
        self.assertIn("ansible/inventory/host_vars/leaf1.yaml", docker["output"])
        inside = self.call("action=grep&query=mtu", self.repo / "inventory")
        self.assertIn("host_vars/leaf1.yaml", inside["output"])
        self.assertNotIn("site.yaml", self.call("action=grep&query=hosts", self.home)["output"])

    def test_search_in_a_missing_path_is_an_error_not_an_empty_result(self):
        self.assertEqual(self.call("action=grep&query=mtu&path=inventory", self.home),
                         {"success": False, "error": "Search path not found"})

    # --- modified files and Reset File use editor paths ---------------------
    def test_modified_files_are_reported_relative_to_the_editor_root(self):
        (self.repo / "inventory" / "host_vars" / "leaf1.yaml").write_text("mtu: 9216\n")
        (self.repo / "playbooks" / "site.yaml").write_text("- hosts: leaf\n")
        (self.repo / "inventory" / "host_vars" / "new leaf é.yaml").write_text("mtu: 1500\n")
        same = self.call("action=get-modified-files")
        self.assertEqual(same["modified_files"], [
            "inventory/host_vars/leaf1.yaml", "inventory/host_vars/new leaf é.yaml", "playbooks/site.yaml"])
        self.assertEqual(same["count"], 3)
        docker = self.call("action=get-modified-files", self.home)
        self.assertEqual(docker["modified_files"], ["ansible/" + p for p in same["modified_files"]])
        self.assertEqual(docker["count"], 3)
        inside = self.call("action=get-modified-files", self.repo / "inventory")
        self.assertEqual(inside["modified_files"], ["host_vars/leaf1.yaml", "host_vars/new leaf é.yaml"])
        self.assertEqual(inside["count"], 2)

    def test_modified_files_when_the_repository_starts_above_the_ansible_directory(self):
        # git diff names files from the top of the repository, git ls-files
        # from the current directory: the two only agree when those are the same.
        mono = self.root / "mono"
        host_vars = mono / "ansible" / "inventory" / "host_vars"
        host_vars.mkdir(parents=True)
        for name in ("leaf1.yaml", "leaf2.yaml"):
            (host_vars / name).write_text("mtu: 9000\n")
        (mono / "notes.md").write_text("lab\n")
        self.git("init", "-q", ".", cwd=mono)
        self.commit_all(cwd=mono)
        self.env["ANSIBLE_DIR"] = str(mono / "ansible")

        (host_vars / "leaf1.yaml").write_text("mtu: 9216\n")                     # unstaged
        (host_vars / "leaf2.yaml").write_text("mtu: 9216\n")                     # staged
        self.git("add", "ansible/inventory/host_vars/leaf2.yaml", cwd=mono)
        (host_vars / "new1.yaml").write_text("mtu: 1500\n")                      # never committed
        (mono / "notes.md").write_text("lab 2\n")                                # outside ANSIBLE_DIR
        changed = [f"inventory/host_vars/{name}" for name in ("leaf1.yaml", "leaf2.yaml", "new1.yaml")]

        top = self.call("action=get-modified-files", mono)
        self.assertEqual(top["modified_files"], ["ansible/" + path for path in changed] + ["notes.md"])
        self.assertEqual(top["count"], 4)
        same = self.call("action=get-modified-files", mono / "ansible")
        self.assertEqual(same["modified_files"], changed)
        self.assertEqual(same["count"], 3)
        inside = self.call("action=get-modified-files", mono / "ansible" / "inventory")
        self.assertEqual(inside["modified_files"], [path.removeprefix("inventory/") for path in changed])
        # The path that is marked is the path Reset File takes
        self.assertEqual(self.post("action=git-reset-file&file=" + top["modified_files"][0], mono),
                         {"success": True, "output": "File reset to last commit."})
        self.assertEqual((host_vars / "leaf1.yaml").read_text(), "mtu: 9000\n")

    def test_a_clean_tree_reports_no_modified_files(self):
        for editor_root in (self.repo, self.home, self.repo / "inventory"):
            with self.subTest(root=editor_root.name):
                self.assertEqual(self.call("action=get-modified-files", editor_root),
                                 {"success": True, "modified_files": [], "count": 0})
        # Changes outside the editor root are not the editor's to show
        (self.repo / "playbooks" / "site.yaml").write_text("- hosts: leaf\n")
        self.assertEqual(self.call("action=get-modified-files", self.repo / "inventory"),
                         {"success": True, "modified_files": [], "count": 0})

    def test_reset_file_takes_the_path_the_editor_shows(self):
        target = self.repo / "inventory" / "host_vars" / "leaf1.yaml"
        for editor_root, shown in ((self.repo, "inventory/host_vars/leaf1.yaml"),
                                   (self.home, "ansible/inventory/host_vars/leaf1.yaml"),
                                   (self.repo / "inventory", "host_vars/leaf1.yaml")):
            with self.subTest(root=editor_root.name):
                target.write_text("mtu: 1\n")
                self.assertEqual(self.post(f"action=git-reset-file&file={shown}", editor_root),
                                 {"success": True, "output": "File reset to last commit."})
                self.assertEqual(target.read_text(), "mtu: 9000\n")

    def test_reset_file_accepts_an_ansible_relative_path_when_told_so(self):
        # fabric-config.html has no file tree: it names inventory/host_vars/<host>.yaml
        # relative to the Ansible directory and marks the request with base=ansible.
        target = self.repo / "inventory" / "host_vars" / "leaf1.yaml"
        query = "action=git-reset-file&base=ansible&file=inventory/host_vars/leaf1.yaml"
        for editor_root in (self.repo, self.home, self.repo / "inventory"):
            with self.subTest(root=editor_root.name):
                target.write_text("mtu: 1\n")
                self.assertEqual(self.post(query, editor_root),
                                 {"success": True, "output": "File reset to last commit."})
                self.assertEqual(target.read_text(), "mtu: 9000\n")
        # The editor root still confines it
        (self.repo / "playbooks" / "site.yaml").write_text("- hosts: leaf\n")
        self.assertEqual(self.post("action=git-reset-file&base=ansible&file=playbooks/site.yaml",
                                   self.repo / "inventory"),
                         {"success": False, "error": "Invalid file path"})
        self.assertEqual((self.repo / "playbooks" / "site.yaml").read_text(), "- hosts: leaf\n")

    def test_reset_file_restores_a_tracked_symlink_not_its_target(self):
        group_vars = self.repo / "inventory" / "group_vars"
        group_vars.mkdir()
        (group_vars / "common.yaml").write_text("ntp: 10.0.0.1\n")
        (group_vars / "all.yaml").symlink_to("common.yaml")
        self.commit_all("link")
        # A save through the editor replaces the link with a regular file
        (group_vars / "all.yaml").unlink()
        (group_vars / "all.yaml").write_text("ntp: 10.0.0.9\n")
        for editor_root, shown in ((self.repo, "inventory/group_vars/all.yaml"),
                                   (self.home, "ansible/inventory/group_vars/all.yaml")):
            with self.subTest(root=editor_root.name):
                self.assertEqual(self.post(f"action=git-reset-file&file={shown}", editor_root),
                                 {"success": True, "output": "File reset to last commit."})
                self.assertTrue((group_vars / "all.yaml").is_symlink())
                self.assertEqual((group_vars / "common.yaml").read_text(), "ntp: 10.0.0.1\n")
                self.assertEqual(self.git("status", "--porcelain"), "")

    def test_reset_file_refusals(self):
        (self.home / "notes.txt").write_text("x\n")
        (self.repo / "new.yaml").write_text("x: 1\n")
        self.assertEqual(self.post("action=git-reset-file&file=notes.txt", self.home),
                         {"success": False, "error": "File is outside the Ansible repository"})
        self.assertEqual(self.post("action=git-reset-file&file=ansible/new.yaml", self.home),
                         {"success": False, "error": "File is not tracked by git (new file)"})
        self.assertEqual(self.post("action=git-reset-file&file=ansible/gone.yaml", self.home),
                         {"success": False, "error": "File not found"})
        self.assertEqual(self.post("action=git-reset-file&file=ansible/.git/config", self.home),
                         {"success": False, "error": "Invalid file path"})
        self.assertEqual(self.post("action=git-reset-file&file=../playbooks/site.yaml", self.repo / "inventory"),
                         {"success": False, "error": "Invalid file path"})


class InstalledConfigurationOutOfReachTests(AnsibleEditorCgiCase):
    def test_the_cgi_copy_cannot_load_an_installed_configuration(self):
        original = (ROOT / "html" / "ansible-api.sh").read_text(encoding="utf-8")
        copy = self.cgi.read_text(encoding="utf-8")
        # The original still loads the helper; the copy must not.
        self.assertIn('eval "$(/usr/local/bin/nfa-config', original)
        self.assertNotIn(INSTALLED_HELPER, copy)
        self.assertNotIn("/etc/nfa.conf", copy)
        # The helper the copy looks for is inside the temp directory and absent.
        self.assertIn(f"[[ -x {self.root}/no-nfa-config ]]", copy)
        self.assertFalse((self.root / "no-nfa-config").exists())


if __name__ == "__main__":
    unittest.main()
