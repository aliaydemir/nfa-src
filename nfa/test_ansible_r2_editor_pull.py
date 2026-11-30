"""Editor Pull follows the pull strategy and the identity the repository sets.

Naming a strategy and a committer on the command line overrides pull.rebase,
pull.ff=only and the repository's user.name/user.email, so the CGI names them
only where nothing is configured. Each test drives the real CGI on a bare
remote, the Ansible repository and a second clone that pushes upstream changes.
"""

import subprocess
import unittest

from test_ansible_editor_root_git import AnsibleEditorCgiCase, CGI_TOOLS, CGI_TOOLS_REASON

NETOPS = "NetOps <netops@example.invalid>"


@unittest.skipUnless(CGI_TOOLS, CGI_TOOLS_REASON)
class PullConfigurationTests(AnsibleEditorCgiCase):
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

    def diverge(self):
        """One upstream commit and one unpushed local commit, in different files."""
        self.upstream("x.yaml", "x: 2\n")
        self.local_commit("y.yaml", "y: 2\n")

    def netops_identity(self):
        self.git("config", "user.name", "NetOps")
        self.git("config", "user.email", "netops@example.invalid")

    def merges(self):
        return self.git("rev-list", "--merges", "--count", "HEAD").strip()

    def rebase_in_progress(self):
        return (self.repo / ".git" / "rebase-merge").exists() or (self.repo / ".git" / "rebase-apply").exists()

    def git_may_fail(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=self.repo, env=self.env, capture_output=True, timeout=30, check=False).returncode

    def test_a_repository_set_to_rebase_is_rebased_with_its_own_identity(self):
        self.git("config", "pull.rebase", "true")
        self.netops_identity()
        self.diverge()

        result = self.post("action=git-pull")
        self.assertTrue(result["success"], result)
        self.assertEqual(self.merges(), "0")
        self.assertEqual(self.git("rev-list", "--left-right", "--count", "HEAD...@{u}").split(), ["1", "0"])
        self.assertEqual(self.git("log", "-1", "--format=%cn <%ce>").strip(), NETOPS)
        self.assertEqual((self.repo / "x.yaml").read_text(), "x: 2\n")
        self.assertEqual((self.repo / "y.yaml").read_text(), "y: 2\n")

    def test_a_branch_set_to_rebase_is_rebased(self):
        self.git("config", "branch.main.rebase", "true")
        self.diverge()

        result = self.post("action=git-pull")
        self.assertTrue(result["success"], result)
        self.assertEqual(self.merges(), "0")
        self.assertEqual(self.git("rev-list", "--left-right", "--count", "HEAD...@{u}").split(), ["1", "0"])

    def test_a_fast_forward_only_repository_is_never_merged(self):
        self.git("config", "pull.ff", "only")
        self.diverge()
        head = self.git("rev-parse", "HEAD")

        result = self.post("action=git-pull")
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "Git pull failed")
        self.assertIn("Not possible to fast-forward", result["output"])
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.merges(), "0")

    def test_a_merge_commit_carries_the_identity_the_repository_configured(self):
        self.netops_identity()
        self.diverge()

        result = self.post("action=git-pull")
        self.assertTrue(result["success"], result)
        self.assertEqual(self.merges(), "1")
        self.assertEqual(self.git("log", "-1", "--format=%an <%ae> / %cn <%ce>").strip(), f"{NETOPS} / {NETOPS}")

    def test_a_repository_that_configures_nothing_is_merged_as_the_editor(self):
        self.diverge()

        result = self.post("action=git-pull")
        self.assertTrue(result["success"], result)
        self.assertEqual(self.merges(), "1")
        editor = "Ansible Editor <ansible-editor@nfa.local>"
        self.assertEqual(self.git("log", "-1", "--format=%an <%ae> / %cn <%ce>").strip(), f"{editor} / {editor}")

    def test_a_conflicting_rebase_is_cancelled_without_touching_any_file(self):
        self.git("config", "pull.rebase", "true")
        self.upstream("x.yaml", "x: upstream\n")
        self.local_commit("x.yaml", "x: local\n")
        head = self.git("rev-parse", "HEAD")

        result = self.post("action=git-pull")
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "Git pull failed")
        self.assertEqual(result["output"],
                         "Pull stopped: local commits and remote changes modify the same lines in:\n"
                         "x.yaml\n"
                         "The rebase was cancelled and no file was changed. Resolve it from a shell in the "
                         "Ansible directory (git pull, fix the conflicts, git rebase --continue), "
                         "then use Commit to push.\n")
        self.assertFalse(self.rebase_in_progress())
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD").strip(), "main")
        self.assertEqual((self.repo / "x.yaml").read_text(), "x: local\n")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_a_rebase_that_stops_while_recreating_a_merge_is_cancelled_as_a_rebase(self):
        # pull.rebase=merges replays a local merge commit, and a conflict in
        # that step leaves MERGE_HEAD inside the unfinished rebase.
        self.git("config", "pull.rebase", "merges")
        self.git("checkout", "-q", "-b", "side")
        self.local_commit("x.yaml", "x: side\n")
        self.git("checkout", "-q", "main")
        self.local_commit("x.yaml", "x: main\n")
        self.assertNotEqual(self.git_may_fail("merge", "--no-ff", "side"), 0)
        (self.repo / "x.yaml").write_text("x: resolved\n")
        self.commit_all("merge side")
        self.upstream("y.yaml", "y: 2\n")
        head = self.git("rev-parse", "HEAD")

        result = self.post("action=git-pull")
        self.assertFalse(result["success"])
        self.assertTrue(result["output"].startswith(
            "Pull stopped: local commits and remote changes modify the same lines in:\nx.yaml\n"
            "The rebase was cancelled and no file was changed."), result["output"])
        self.assertFalse(self.rebase_in_progress())
        self.assertFalse((self.repo / ".git" / "MERGE_HEAD").exists())
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD").strip(), "main")
        self.assertEqual((self.repo / "x.yaml").read_text(), "x: resolved\n")
        self.assertEqual((self.repo / "y.yaml").read_text(), "y: 1\n")

    def test_a_rebase_started_in_a_shell_is_not_cancelled(self):
        self.git("config", "pull.rebase", "true")
        self.upstream("x.yaml", "x: upstream\n")
        self.local_commit("x.yaml", "x: local\n")
        self.git("fetch", "-q")
        self.assertNotEqual(self.git_may_fail("rebase", "origin/main"), 0)
        self.assertTrue(self.rebase_in_progress())

        result = self.post("action=git-pull")
        self.assertFalse(result["success"])
        self.assertNotIn("Pull stopped", result["output"])
        self.assertNotIn("was cancelled", result["output"])
        self.assertTrue(self.rebase_in_progress())
        self.assertIn("<<<<<<<", (self.repo / "x.yaml").read_text())

    # --- a saved edit is never stashed and put back over the pulled change ---
    # With rebase.autoStash or merge.autoStash git stashes the saved edit,
    # pulls and re-applies it. When that re-apply conflicts git still exits 0:
    # the file keeps conflict markers, a stash entry stays behind and no merge
    # or rebase is left to cancel.
    def save_over_an_upstream_change(self):
        """Upstream and a saved, uncommitted edit change the same line of x.yaml."""
        self.upstream("x.yaml", "x: upstream\n")
        (self.repo / "x.yaml").write_text("x: saved-in-editor\n")

    def assert_pull_refused_with_the_saved_edit_untouched(self):
        head = self.git("rev-parse", "HEAD")
        result = self.post("action=git-pull")
        self.assertFalse(result["success"], result)
        self.assertEqual(result["error"], "Git pull failed")
        self.assertEqual((self.repo / "x.yaml").read_bytes(), b"x: saved-in-editor\n")
        self.assertEqual(self.git("stash", "list"), "")
        self.assertEqual(self.git("diff", "--name-only", "--diff-filter=U"), "")
        self.assertEqual(self.git("status", "--porcelain"), " M x.yaml\n")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertFalse(self.rebase_in_progress())
        self.assertFalse((self.repo / ".git" / "MERGE_HEAD").exists())

    def test_a_saved_edit_is_not_autostashed_when_a_rebase_repository_fast_forwards(self):
        self.git("config", "pull.rebase", "true")
        self.git("config", "rebase.autoStash", "true")
        self.save_over_an_upstream_change()
        self.assert_pull_refused_with_the_saved_edit_untouched()

    def test_a_saved_edit_is_not_autostashed_when_local_commits_are_rebased(self):
        self.git("config", "pull.rebase", "true")
        self.git("config", "rebase.autoStash", "true")
        self.local_commit("y.yaml", "y: 2\n")
        self.save_over_an_upstream_change()
        self.assert_pull_refused_with_the_saved_edit_untouched()

    def test_a_saved_edit_is_not_autostashed_when_the_repository_merges(self):
        self.git("config", "merge.autoStash", "true")
        self.save_over_an_upstream_change()
        self.assert_pull_refused_with_the_saved_edit_untouched()

    def test_a_merge_still_leaves_a_saved_edit_in_another_file_alone(self):
        self.git("config", "merge.autoStash", "true")
        self.upstream("x.yaml", "x: upstream\n")
        (self.repo / "y.yaml").write_text("y: saved-in-editor\n")

        result = self.post("action=git-pull")
        self.assertTrue(result["success"], result)
        self.assertEqual((self.repo / "x.yaml").read_text(), "x: upstream\n")
        self.assertEqual((self.repo / "y.yaml").read_text(), "y: saved-in-editor\n")
        self.assertEqual(self.git("stash", "list"), "")


if __name__ == "__main__":
    unittest.main()
