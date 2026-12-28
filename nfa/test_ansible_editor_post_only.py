"""State-changing Ansible API actions refuse GET.

A GET needs no script: an image or a link in any page of the site (a Markdown
preview, for example) issues it with the admin's session cookie. Actions that
change files, git state or switches therefore answer 405 unless they are
POSTed; read-only actions stay reachable with GET.
"""

import json
import os
import shutil
import time
import unittest

from test_ansible_editor_root_git import AnsibleEditorCgiCase, CGI_TOOLS, CGI_TOOLS_REASON

# The refusal also tells a page that was loaded before an update (it still
# sends GET) that nothing happened and that it has to be reloaded.
REFUSED = {"success": False, "stale_page": True,
           "error": "POST required. Nothing was changed. If you used a button in an NFA page, that page was "
                    "loaded before NFA was updated: copy any unsaved text, reload the page and try again."}


@unittest.skipUnless(CGI_TOOLS, CGI_TOOLS_REASON)
class PostOnlyTests(AnsibleEditorCgiCase):
    def setUp(self):
        super().setUp()
        self.leaf = self.repo / "inventory" / "host_vars" / "leaf1.yaml"
        self.leaf.parent.mkdir(parents=True)
        self.leaf.write_text("mtu: 9000\n")
        self.git("init", "-q", ".")
        self.commit_all()
        self.leaf.write_text("mtu: 9216\n")                         # uncommitted edit

    def playbook_calls(self):
        return self.playbook_log.read_text().splitlines() if self.playbook_log.exists() else []

    def test_get_is_refused_for_every_state_changing_action(self):
        queries = (
            "action=git-reset",
            "action=delete&file=inventory/host_vars/leaf1.yaml",
            "action=deploy&host=leaf1",
            "action=generate&host=leaf1",
            "action=diff&host=leaf1",
            "action=git-pull",
            "action=git-reset-file&file=inventory/host_vars/leaf1.yaml",
            "action=write&file=inventory/host_vars/leaf1.yaml",
            "action=git-commit",
        )
        for query in queries:
            with self.subTest(query=query):
                self.assertEqual(self.call(query), REFUSED)
                self.assertIn("Status: 405", self.headers)
                self.assertIn("Allow: POST", self.headers)
                self.assertEqual(self.leaf.read_text(), "mtu: 9216\n")
        self.assertEqual(self.git("status", "--porcelain"), " M inventory/host_vars/leaf1.yaml\n")
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1\n")
        self.assertEqual(self.playbook_calls(), [])

    def test_the_last_action_parameter_decides(self):
        # The backend acts on the last action= of the query string
        self.assertEqual(self.call("action=read&file=inventory/host_vars/leaf1.yaml&action=git-reset"), REFUSED)
        self.assertEqual(self.leaf.read_text(), "mtu: 9216\n")

    def test_read_only_actions_stay_reachable_with_get(self):
        queries = (
            "action=list",
            "action=read&file=inventory/host_vars/leaf1.yaml",
            "action=git-status",
            "action=git-log",
            "action=git-diff",
            "action=deploy-status&job=deploy-00000000-000000-1",
            "action=grep&query=mtu",
            "action=get-modified-files",
            "action=get-modified-devices",
            "action=get-jinja-variables",
        )
        for query in queries:
            with self.subTest(query=query):
                result = self.call(query)
                self.assertNotIn("Status: 405", self.headers)
                self.assertNotEqual(result, REFUSED)
        self.assertTrue(self.call("action=read&file=inventory/host_vars/leaf1.yaml")["success"])

    def test_post_needs_no_body(self):
        self.assertEqual(self.post("action=git-reset"),
                         {"success": True, "output": "All uncommitted changes have been discarded."})
        self.assertEqual(self.leaf.read_text(), "mtu: 9000\n")

        self.leaf.write_text("mtu: 9216\n")
        self.assertEqual(self.post("action=git-reset-file&file=inventory/host_vars/leaf1.yaml"),
                         {"success": True, "output": "File reset to last commit."})
        self.assertEqual(self.post("action=delete&file=inventory/host_vars/leaf1.yaml"), {"success": True})
        self.assertFalse(self.leaf.exists())

    @unittest.skipUnless(shutil.which("setsid"), "setsid is required for detached jobs")
    @unittest.skipIf(os.getuid() == 0, "root can read everything")
    def test_reset_all_works_beside_a_run_in_git_that_is_private(self):
        run = self.repo / "backups/run-1/leaf1.yaml"
        run.parent.mkdir(parents=True)
        run.write_text("saved\n")
        self.commit_all("with a run")
        self.leaf.write_text("mtu: 1500\n")
        run.parent.chmod(0)
        self.addCleanup(run.parent.chmod, 0o700)
        self.assertEqual(self.post("action=git-reset"),
                         {"success": True, "output": "All uncommitted changes have been discarded."})
        self.assertEqual(self.leaf.read_text(), "mtu: 9216\n")

    @unittest.skipIf(os.getuid() == 0, "root can read everything")
    def test_a_commit_names_the_file_that_git_cannot_read(self):
        # The saved configurations of a deploy, or a vault password, private to
        # another account: "git add" ended there, nothing was committed, and the
        # page said "Nothing to commit - working tree clean" in green
        origin = self.root / "origin.git"
        self.git("init", "-q", "--bare", str(origin))
        self.git("remote", "add", "origin", str(origin))
        self.git("push", "-q", "-u", "origin", "HEAD")
        closed = self.repo / "a private one"
        closed.write_text("secret\n")
        closed.chmod(0)
        committed = self.post("action=git-commit", body=b"message=Change+the+MTU")
        self.assertTrue(committed["success"], committed)
        self.assertIn("git could not add everything:\nerror: ", committed["output"])
        self.assertIn("a private one", committed["output"])
        self.assertNotIn("secret", committed["output"])
        self.assertEqual(self.git("show", "--format=", "--name-only", "HEAD"),
                         "inventory/host_vars/leaf1.yaml\n")
        again = self.post("action=git-commit", body=b"message=Again")
        self.assertEqual((again["success"], again.get("error")), (False, "Nothing committed"), again)
        self.assertIn("a private one", again["output"])
        closed.unlink()
        clean = self.post("action=git-commit", body=b"message=Again")
        self.assertEqual((clean["success"], clean["output"]), (True, "Nothing to commit - working tree clean"))

    def test_post_deploy_takes_the_host_from_the_query_string_or_the_body(self):
        for query, body in (("action=deploy&host=leaf1", b""),
                            ("action=deploy", json.dumps({"host": "leaf2"}).encode())):
            with self.subTest(query=query):
                started = self.post(query, body=body)
                self.assertTrue(started.get("started"), started)
                # The detached job holds the config lock until the stub exits
                deadline = time.monotonic() + 15
                while not self.call("action=deploy-status&job=" + started["job_id"]).get("done"):
                    self.assertLess(time.monotonic(), deadline, "deploy job did not finish")
                    time.sleep(0.2)
        self.assertEqual(self.playbook_calls(), [
            "playbooks/deploy_switch_configs.yaml -l leaf1,localhost",
            "playbooks/deploy_switch_configs.yaml -l leaf2,localhost",
        ])


if __name__ == "__main__":
    unittest.main()
