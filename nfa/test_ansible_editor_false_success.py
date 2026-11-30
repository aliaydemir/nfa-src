"""Fabric Editor file and git actions report what they really did.

Each test drives the real CGI: Reset All and Reset File touch exactly what
they say, a directory is never written as a file, text that is not UTF-8 is
never handed to the editor, a delete can be tied to the revision that was
read, and Pull reconciles diverged history without leaving conflict markers.
"""

import hashlib
import json
import re
import subprocess
import unittest
from urllib.parse import quote

from test_ansible_editor_root_git import AnsibleEditorCgiCase, CGI_TOOLS, CGI_TOOLS_REASON


def sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()


@unittest.skipUnless(CGI_TOOLS, CGI_TOOLS_REASON)
class ResetTests(AnsibleEditorCgiCase):
    def setUp(self):
        super().setUp()
        self.git("init", "-q", ".")

    def status(self):
        return self.git("-c", "core.quotePath=false", "status", "--porcelain")

    def test_reset_all_discards_staged_changes_and_lists_the_new_files_it_keeps(self):
        for name in "abc":
            (self.repo / f"{name}.yaml").write_text(f"{name}: 1\n")
        self.commit_all()
        (self.repo / "a.yaml").write_text("a: 2\n")                 # unstaged edit
        (self.repo / "b.yaml").write_text("b: 2\n")                 # staged edit
        self.git("add", "b.yaml")
        self.git("rm", "-q", "c.yaml")                              # staged delete
        (self.repo / "d.yaml").write_text("d: 1\n")                 # staged new file
        self.git("add", "d.yaml")
        (self.repo / "e.yaml").write_text("e: 1\n")                 # untracked new file

        result = self.post("action=git-reset")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["untracked"], ["d.yaml", "e.yaml"])
        self.assertEqual(result["output"],
                         "Changes to committed files have been discarded.\n"
                         "2 new file(s) that were never committed were kept:\n"
                         "  d.yaml\n  e.yaml\n"
                         "Delete them in the editor if they are not wanted "
                         "(a file the editor does not show has to be removed from a shell).")
        self.assertEqual(self.status(), "?? d.yaml\n?? e.yaml\n")
        for name in "abc":
            self.assertEqual((self.repo / f"{name}.yaml").read_text(), f"{name}: 1\n")
        # New files are never deleted
        self.assertEqual((self.repo / "d.yaml").read_text(), "d: 1\n")
        self.assertEqual((self.repo / "e.yaml").read_text(), "e: 1\n")

    def test_reset_all_reports_a_clean_tree_only_when_it_is_clean(self):
        (self.repo / "a.yaml").write_text("a: 1\n")
        self.commit_all()
        (self.repo / "a.yaml").write_text("a: 2\n")
        self.assertEqual(self.post("action=git-reset"),
                         {"success": True, "output": "All uncommitted changes have been discarded."})
        self.assertEqual(self.status(), "")
        self.assertEqual((self.repo / "a.yaml").read_text(), "a: 1\n")

    def test_reset_all_with_nothing_committed_keeps_every_file_and_says_so(self):
        (self.repo / "a.yaml").write_text("a: 1\n")
        self.git("add", "a.yaml")                                   # staged, never committed
        (self.repo / "b.yaml").write_text("b: 1\n")
        result = self.post("action=git-reset")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["untracked"], ["a.yaml", "b.yaml"])
        self.assertEqual(self.status(), "?? a.yaml\n?? b.yaml\n")

    def test_reset_all_names_kept_files_as_the_file_tree_shows_them(self):
        (self.repo / "inventory").mkdir()
        (self.repo / "inventory" / "a.yaml").write_text("a: 1\n")
        (self.repo / "site.yaml").write_text("- hosts: all\n")
        self.commit_all()
        (self.repo / "inventory" / "new é.yaml").write_text("n: 1\n")
        (self.repo / "top.yaml").write_text("t: 1\n")
        (self.home / "notes.txt").write_text("outside the repository\n")

        docker = self.post("action=git-reset", self.home)
        self.assertEqual(docker["untracked"], ["ansible/inventory/new é.yaml", "ansible/top.yaml"])
        self.assertIn("  ansible/inventory/new é.yaml\n", docker["output"])
        # With the editor root inside the repository only its subtree is reset and listed
        (self.repo / "site.yaml").write_text("- hosts: leaf\n")
        inside = self.post("action=git-reset", self.repo / "inventory")
        self.assertEqual(inside["untracked"], ["new é.yaml"])
        self.assertEqual((self.repo / "site.yaml").read_text(), "- hosts: leaf\n")

    def test_reset_all_does_not_promise_that_the_editor_deletes_files_it_does_not_show(self):
        host_vars = self.repo / "inventory" / "host_vars"
        host_vars.mkdir(parents=True)
        (host_vars / "leaf1.yaml").write_text("mtu: 9216\n")
        self.commit_all()
        (host_vars / "leaf2.yaml").write_text("mtu: 1500\n")
        (host_vars / "leaf1.yaml.bak").write_text("mtu: 9000\n")
        (self.repo / "files").mkdir()
        (self.repo / "files" / "img.bin").write_bytes(b"\x00\x01\x02")
        kept = ["files/img.bin", "inventory/host_vars/leaf1.yaml.bak", "inventory/host_vars/leaf2.yaml"]

        result = self.post("action=git-reset")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["untracked"], kept)
        self.assertTrue(result["output"].endswith(
            "\nDelete them in the editor if they are not wanted "
            "(a file the editor does not show has to be removed from a shell)."), result["output"])

        # What the sentence is about: the file list leaves the backup out and
        # the binary type is refused, so only the new YAML file can be deleted
        listed = self.call("action=list")["files"]
        self.assertIn("inventory/host_vars/leaf2.yaml", listed)
        self.assertNotIn("inventory/host_vars/leaf1.yaml.bak", listed)
        self.assertEqual(self.post("action=delete&file=files/img.bin"),
                         {"success": False, "error": "Invalid file path"})
        self.assertEqual(self.post("action=delete&file=inventory/host_vars/leaf2.yaml"), {"success": True})
        self.assertEqual(self.status(), "?? files/\n?? inventory/host_vars/leaf1.yaml.bak\n")

    def test_reset_all_refuses_while_a_merge_or_rebase_is_unfinished(self):
        # main and side change a.yaml differently; side also changes b.yaml and adds c.yaml
        (self.repo / "a.yaml").write_text("a: 1\n")
        (self.repo / "b.yaml").write_text("b: 1\n")
        self.commit_all()
        self.git("checkout", "-q", "-b", "side")
        (self.repo / "a.yaml").write_text("a: side\n")
        (self.repo / "b.yaml").write_text("b: side\n")
        (self.repo / "c.yaml").write_text("c: side\n")
        self.commit_all("side")
        self.git("checkout", "-q", "main")
        (self.repo / "a.yaml").write_text("a: main\n")
        self.commit_all("main")
        self.git("format-patch", "-q", "-1", "side", "-o", str(self.root / "patches"))
        patch = str(next((self.root / "patches").iterdir()))

        started = {
            "merge": (("merge", "--no-edit", "side"), "MERGE_HEAD"),
            "cherry-pick": (("cherry-pick", "side"), "CHERRY_PICK_HEAD"),
            "revert": (("revert", "--no-edit", "side"), "REVERT_HEAD"),
            "rebase": (("rebase", "side"), "rebase-merge"),
            "rebase --apply": (("rebase", "--apply", "side"), "rebase-apply"),
            "am": (("am", "-3", patch), "rebase-apply/applying"),
        }
        for name, (command, marker) in started.items():
            with self.subTest(started=name):
                stopped = subprocess.run(
                    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *command],
                    cwd=self.repo, env=self.env, capture_output=True, timeout=30, check=False)
                self.assertNotEqual(stopped.returncode, 0)
                self.assertTrue((self.repo / ".git" / marker).exists())
                before = (self.status(), (self.repo / "a.yaml").read_text())
                self.assertIn("<<<<<<<", before[1])

                operation = name.split()[0]
                self.assertEqual(self.post("action=git-reset"), {
                    "success": False,
                    "error": f"A git {operation} started outside the editor is still in progress in the "
                             f"Ansible directory. Finish it (git {operation} --continue) or cancel it "
                             f"(git {operation} --abort) from a shell, then reset."})
                # Nothing was touched: the unfinished result is still there to finish
                self.assertTrue((self.repo / ".git" / marker).exists())
                self.assertEqual((self.status(), (self.repo / "a.yaml").read_text()), before)

                # The command the message names cancels it
                self.git(operation, "--abort")
                self.assertEqual(self.status(), "")
                self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD"), "main\n")
                self.assertEqual((self.repo / "a.yaml").read_text(), "a: main\n")

    def test_reset_file_resets_exactly_one_literal_file(self):
        host_vars = self.repo / "inventory" / "host_vars"
        host_vars.mkdir(parents=True)
        (self.repo / "inventory" / "group_vars").mkdir()
        files = [host_vars / "leaf-01.yaml", host_vars / "leaf-02.yaml",
                 self.repo / "inventory" / "group_vars" / "all.yaml"]
        for path in files:
            path.write_text("mtu: 9000\n")
        self.commit_all()
        for path in files:
            path.write_text("mtu: 1500\n")

        refusals = {
            "inventory/host_vars": "Not a file: only a single file can be reset",
            "inventory/host_vars/leaf-0*.yaml": "File not found",
            "*": "File not found",
            ":/": "File not found",
            ":(glob)**/*.yaml": "File not found",
        }
        for spec, error in refusals.items():
            with self.subTest(spec=spec):
                self.assertEqual(self.post("action=git-reset-file&file=" + quote(spec, safe="")),
                                 {"success": False, "error": error})
                self.assertEqual([path.read_text() for path in files], ["mtu: 1500\n"] * 3)

        self.assertEqual(self.post("action=git-reset-file&file=inventory/host_vars/leaf-01.yaml"),
                         {"success": True, "output": "File reset to last commit."})
        self.assertEqual([path.read_text() for path in files], ["mtu: 9000\n", "mtu: 1500\n", "mtu: 1500\n"])

    def test_reset_file_takes_glob_characters_in_a_name_literally(self):
        (self.repo / "odd[1].yaml").write_text("a: 1\n")
        (self.repo / "odd1.yaml").write_text("a: 1\n")
        self.commit_all()
        (self.repo / "odd[1].yaml").write_text("a: 2\n")
        (self.repo / "odd1.yaml").write_text("a: 2\n")
        (self.repo / "new.yaml").write_text("n: 1\n")

        self.assertEqual(self.post("action=git-reset-file&file=" + quote("odd[1].yaml")),
                         {"success": True, "output": "File reset to last commit."})
        self.assertEqual((self.repo / "odd[1].yaml").read_text(), "a: 1\n")
        self.assertEqual((self.repo / "odd1.yaml").read_text(), "a: 2\n")
        self.assertEqual(self.post("action=git-reset-file&file=new.yaml"),
                         {"success": False, "error": "File is not tracked by git (new file)"})

    def test_reset_file_finds_a_tracked_file_whose_name_git_prints_quoted(self):
        # git lists a name with a double quote or a backslash in C-quoted form
        names = ('we"ird.yaml', "back\\slash.yaml")
        for name in names:
            (self.repo / name).write_text("a: 1\n")
        self.commit_all()
        for name in names:
            with self.subTest(name=name):
                (self.repo / name).write_text("a: 2\n")
                self.assertEqual(self.post("action=git-reset-file&file=" + quote(name, safe="")),
                                 {"success": True, "output": "File reset to last commit."})
                self.assertEqual((self.repo / name).read_text(), "a: 1\n")
        self.assertEqual(self.status(), "")

    def test_reset_file_restores_a_tracked_file_that_was_deleted(self):
        (self.repo / "a.yaml").write_text("a: 1\n")
        self.commit_all()
        (self.repo / "a.yaml").unlink()
        self.assertEqual(self.post("action=git-reset-file&file=a.yaml"),
                         {"success": True, "output": "File reset to last commit."})
        self.assertEqual((self.repo / "a.yaml").read_text(), "a: 1\n")


@unittest.skipUnless(CGI_TOOLS, CGI_TOOLS_REASON)
class FileActionTests(AnsibleEditorCgiCase):
    def test_a_directory_is_never_written_as_a_file(self):
        inventory = self.repo / "inventory"
        (inventory / "host_vars").mkdir(parents=True)
        # page_api: a create_only write without it is refused before the path
        # is looked at (a page from before an update cannot create files)
        bodies = ({"content": "x: 1\n"}, {"content": "x: 1\n", "create_only": True, "page_api": 2},
                  {"content": "x: 1\n", "expected_revision": ""})
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(self.post("action=write&file=inventory/host_vars", body=json.dumps(body).encode()),
                                 {"success": False, "error": "Path is a directory, not a file"})
                self.assertEqual([p.name for p in inventory.iterdir()], ["host_vars"])
                self.assertEqual(list((inventory / "host_vars").iterdir()), [])

    def test_text_that_is_not_utf8_is_not_opened(self):
        raw = b"# caf\xe9\nrack: A1\n"
        (self.repo / "latin1.txt").write_bytes(raw)
        result = self.call("action=read&file=latin1.txt")
        self.assertFalse(result["success"])
        self.assertIn("not valid UTF-8", result["error"])
        self.assertNotIn("revision", result)
        self.assertNotIn("content", result)
        self.assertEqual((self.repo / "latin1.txt").read_bytes(), raw)

    def test_valid_utf8_is_returned_unchanged_with_the_revision_of_its_bytes(self):
        raw = b"\xef\xbb\xbf# caf\xc3\xa9\n"
        (self.repo / "bom.txt").write_bytes(raw)
        self.assertEqual(self.call("action=read&file=bom.txt"),
                         {"success": True, "content": "﻿# café\n",
                          "revision": hashlib.sha256(raw).hexdigest()})

    def test_delete_can_be_tied_to_the_revision_that_was_read(self):
        target = self.repo / "leaf1.yaml"
        target.write_text("a: 1\n")
        stale = self.post("action=delete&file=leaf1.yaml&expected_revision=" + sha256("a: 0\n"))
        self.assertFalse(stale["success"])
        self.assertTrue(stale["conflict"])
        self.assertEqual(stale["error"],
                         "File was modified on disk since it was opened. Reload to review external changes first.")
        self.assertEqual(self.post("action=delete&file=leaf1.yaml&expected_revision=zzz"),
                         {"success": False, "error": "Invalid expected_revision"})
        self.assertEqual(target.read_text(), "a: 1\n")

        self.assertEqual(self.post("action=delete&file=leaf1.yaml&expected_revision=" + sha256("a: 1\n")),
                         {"success": True})
        self.assertFalse(target.exists())

    def test_delete_without_a_revision_is_unconditional(self):
        (self.repo / "leaf2.yaml").write_text("a: 1\n")
        self.assertEqual(self.post("action=delete&file=leaf2.yaml"), {"success": True})
        self.assertFalse((self.repo / "leaf2.yaml").exists())


@unittest.skipUnless(CGI_TOOLS, CGI_TOOLS_REASON)
class PullTests(AnsibleEditorCgiCase):
    """A bare remote, the Ansible repository and a second clone that pushes upstream changes."""

    def setUp(self):
        super().setUp()
        self.remote = self.root / "remote.git"
        self.other = self.root / "other"
        self.git("init", "-q", "--bare", str(self.remote), cwd=self.root)
        self.git("init", "-q", ".")
        for name in ("x", "y", "z"):
            (self.repo / f"{name}.yaml").write_text(f"{name}: 1\n")
        self.commit_all()
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-q", "-u", "origin", "HEAD")
        self.git("clone", "-q", str(self.remote), str(self.other), cwd=self.root)

    def upstream(self, name, text):
        (self.other / name).write_text(text)
        self.commit_all("upstream " + name, cwd=self.other)
        self.git("push", "-q", cwd=self.other)

    def local_commit(self, name, text):
        (self.repo / name).write_text(text)
        self.commit_all("local " + name)

    def merge_in_progress(self):
        return (self.repo / ".git" / "MERGE_HEAD").exists()

    def test_fast_forward_is_unchanged(self):
        self.upstream("x.yaml", "x: 2\n")
        result = self.post("action=git-pull")
        self.assertTrue(result["success"], result)
        self.assertIn("Fast-forward", result["output"])
        self.assertEqual((self.repo / "x.yaml").read_text(), "x: 2\n")

    def test_diverged_history_is_merged_and_local_edits_are_kept(self):
        self.upstream("x.yaml", "x: 2\n")
        self.local_commit("y.yaml", "y: 2\n")
        (self.repo / "z.yaml").write_text("z: unsaved work\n")      # uncommitted, unrelated

        result = self.post("action=git-pull")
        self.assertTrue(result["success"], result)
        self.assertFalse(self.merge_in_progress())
        self.assertEqual(self.git("rev-list", "--left-right", "--count", "HEAD...@{u}").split(), ["2", "0"])
        self.assertEqual((self.repo / "x.yaml").read_text(), "x: 2\n")
        self.assertEqual((self.repo / "y.yaml").read_text(), "y: 2\n")
        self.assertEqual((self.repo / "z.yaml").read_text(), "z: unsaved work\n")

    def test_a_conflicting_pull_is_cancelled_without_touching_any_file(self):
        self.upstream("x.yaml", "x: upstream\n")
        self.local_commit("x.yaml", "x: local\n")
        (self.repo / "z.yaml").write_text("z: unsaved work\n")
        head = self.git("rev-parse", "HEAD")

        result = self.post("action=git-pull")
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "Git pull failed")
        self.assertEqual(result["output"],
                         "Pull stopped: local commits and remote changes modify the same lines in:\n"
                         "x.yaml\n"
                         "The merge was cancelled and no file was changed. Resolve it from a shell in the "
                         "Ansible directory (git pull --no-rebase, fix the conflicts, git commit), "
                         "then use Commit to push.\n")
        self.assertFalse(self.merge_in_progress())
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual((self.repo / "x.yaml").read_text(), "x: local\n")
        self.assertEqual((self.repo / "z.yaml").read_text(), "z: unsaved work\n")

        # The command the message names gets as far as the conflict: a plain
        # "git pull" stops earlier, because git is not told how to reconcile.
        command = re.search(r"\(git (pull[^,]*),", result["output"]).group(1).split()
        self.assertNotEqual(self.git_may_fail(*command), 0)
        self.assertTrue(self.merge_in_progress())
        self.assertIn("<<<<<<<", (self.repo / "x.yaml").read_text())

    def test_a_merge_that_fails_without_a_conflict_shows_what_git_said(self):
        self.upstream("x.yaml", "x: 2\n")
        self.local_commit("y.yaml", "y: 2\n")
        # The merge itself is clean; the hook refuses the merge commit
        hook = self.repo / ".git" / "hooks" / "commit-msg"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho 'subject must start with feat: or fix:' >&2\nexit 1\n")
        hook.chmod(0o755)
        head = self.git("rev-parse", "HEAD")

        result = self.post("action=git-pull")
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "Git pull failed")
        self.assertNotIn("Pull stopped", result["output"])
        self.assertNotIn("same lines", result["output"])
        self.assertIn("subject must start with feat: or fix:", result["output"])
        self.assertTrue(result["output"].endswith("\nThe merge was cancelled and no file was changed.\n"),
                        result["output"])
        self.assertFalse(self.merge_in_progress())
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual((self.repo / "x.yaml").read_text(), "x: 1\n")
        self.assertEqual((self.repo / "y.yaml").read_text(), "y: 2\n")

    def test_a_merge_started_in_a_shell_is_not_cancelled(self):
        self.upstream("x.yaml", "x: upstream\n")
        self.local_commit("x.yaml", "x: local\n")
        self.git("fetch", "-q")
        merge = self.git_may_fail("merge", "origin/main")
        self.assertNotEqual(merge, 0)
        self.assertTrue(self.merge_in_progress())

        result = self.post("action=git-pull")
        self.assertFalse(result["success"])
        self.assertNotIn("Pull stopped", result["output"])
        self.assertTrue(self.merge_in_progress())
        self.assertIn("<<<<<<<", (self.repo / "x.yaml").read_text())

    def git_may_fail(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=self.repo, env=self.env, capture_output=True, timeout=30, check=False).returncode


if __name__ == "__main__":
    unittest.main()
