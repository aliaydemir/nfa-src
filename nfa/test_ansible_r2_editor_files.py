"""Fabric Editor file actions: answers the page relies on to stay truthful.

Each test drives the real CGI. A file that is not text says so, and can still
be deleted and reset; a page that was loaded before an update cannot leave a
rename half done; a file name with a space travels as %20; and a search that
grep could not run is an error, not an empty result.
"""

import json
import os
import unittest

from test_ansible_editor_root_git import AnsibleEditorCgiCase, CGI_TOOLS, CGI_TOOLS_REASON

STALE_WRITE = {
    "success": False,
    "stale_page": True,
    "error": "This page was loaded before NFA was updated and can no longer create or rename files. "
             "Nothing was changed. Copy any unsaved text, reload the page and try again.",
}
STALE_GET = {
    "success": False,
    "stale_page": True,
    "error": "POST required. Nothing was changed. If you used a button in an NFA page, that page was "
             "loaded before NFA was updated: copy any unsaved text, reload the page and try again.",
}


@unittest.skipUnless(CGI_TOOLS, CGI_TOOLS_REASON)
class EditorFilesCase(AnsibleEditorCgiCase):
    def setUp(self):
        super().setUp()
        self.host_vars = self.repo / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.leaf = self.host_vars / "leaf1.yaml"
        self.leaf.write_text("mtu: 9216\n", encoding="utf-8")
        self.git("init", "-q", ".")
        self.commit_all()

    def names(self):
        return sorted(p.name for p in self.host_vars.iterdir())

    def write(self, name, body):
        return self.post(f"action=write&file=inventory/host_vars/{name}", body=json.dumps(body).encode())


class NotTextTests(EditorFilesCase):
    def test_a_file_that_is_not_text_says_so_and_can_be_deleted(self):
        picture = self.host_vars / "photo.png"
        picture.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe")
        latin1 = self.host_vars / "old-rack.yaml"
        latin1.write_bytes(b"# caf\xe9\nrack: A1\n")
        for name in ("photo.png", "old-rack.yaml"):
            with self.subTest(name=name):
                result = self.call(f"action=read&file=inventory/host_vars/{name}")
                self.assertFalse(result["success"])
                self.assertIs(result["not_text"], True)
                self.assertIn("not valid UTF-8", result["error"])
                self.assertNotIn("revision", result)
                self.assertNotIn("content", result)
                # The page never read it, so it has no revision to send
                self.assertEqual(self.post(f"action=delete&file=inventory/host_vars/{name}"), {"success": True})
        self.assertEqual(self.names(), ["leaf1.yaml"])

    def test_a_tracked_file_that_stopped_being_text_can_be_reset(self):
        self.leaf.write_bytes(b"mtu: 9216\n# caf\xe9\n")
        self.assertIs(self.call("action=read&file=inventory/host_vars/leaf1.yaml")["not_text"], True)
        self.assertEqual(self.post("action=git-reset-file&file=inventory/host_vars/leaf1.yaml"),
                         {"success": True, "output": "File reset to last commit."})
        result = self.call("action=read&file=inventory/host_vars/leaf1.yaml")
        self.assertTrue(result["success"])
        self.assertEqual(result["content"], "mtu: 9216\n")

    def test_other_read_answers_do_not_claim_that_the_file_is_not_text(self):
        self.assertNotIn("not_text", self.call("action=read&file=inventory/host_vars/leaf1.yaml"))
        self.assertEqual(self.call("action=read&file=inventory/host_vars/absent.yaml"),
                         {"success": False, "error": "File not found"})


class StalePageTests(EditorFilesCase):
    """A tab from before delete was POST only renames with a create_only write and a GET delete."""

    def test_a_page_from_before_post_only_cannot_half_rename(self):
        # Its first step is refused, so nothing is copied
        self.assertEqual(self.write("leaf1-new.yaml", {"content": "mtu: 9216\n", "create_only": True}), STALE_WRITE)
        self.assertEqual(self.names(), ["leaf1.yaml"])
        # Its second step alone is refused as well
        self.assertEqual(self.call("action=delete&file=inventory/host_vars/leaf1.yaml"), STALE_GET)
        self.assertIn("Status: 405", self.headers)
        self.assertIn("Allow: POST", self.headers)
        self.assertEqual(self.leaf.read_text(), "mtu: 9216\n")

        # The current page: the same write with page_api, then a POST delete
        result = self.write("leaf1-new.yaml", {"content": "mtu: 9216\n", "create_only": True, "page_api": 2})
        self.assertTrue(result["success"], result)
        self.assertEqual(self.post("action=delete&file=inventory/host_vars/leaf1.yaml"), {"success": True})
        self.assertEqual(self.names(), ["leaf1-new.yaml"])

    def test_the_refusal_is_not_a_conflict_and_leaves_no_file_behind(self):
        for page_api in (None, 1, "2", True):
            with self.subTest(page_api=page_api):
                body = {"content": "mtu: 1500\n", "create_only": True}
                if page_api is not None:
                    body["page_api"] = page_api
                for name in ("leaf2.yaml", "leaf1.yaml"):           # a new name and an existing file
                    result = self.write(name, body)
                    self.assertEqual(result, STALE_WRITE)
                    self.assertNotIn("conflict", result)
                self.assertEqual(self.names(), ["leaf1.yaml"])
                self.assertEqual(self.leaf.read_text(), "mtu: 9216\n")

    def test_a_page_from_before_post_only_still_saves_existing_files(self):
        revision = self.call("action=read&file=inventory/host_vars/leaf1.yaml")["revision"]
        result = self.write("leaf1.yaml", {"content": "mtu: 1500\n", "expected_revision": revision})
        self.assertTrue(result["success"], result)
        self.assertEqual(self.leaf.read_text(), "mtu: 1500\n")


class FileNameTests(EditorFilesCase):
    def test_a_name_with_a_space_is_read_and_deleted_when_sent_as_percent_20(self):
        spaced = self.host_vars / "my leaf 77.yaml"
        spaced.write_text("mtu: 1500\n", encoding="utf-8")
        query = "file=inventory%2Fhost_vars%2Fmy%20leaf%2077.yaml"
        result = self.call("action=read&" + query)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["content"], "mtu: 1500\n")
        self.assertEqual(self.post("action=delete&" + query), {"success": True})
        self.assertFalse(spaced.exists())


    def test_a_new_name_can_stand_in_a_folder_that_is_not_there_yet(self):
        # A message says "Rename the file to all/all.yml": the same write, then the deletion
        body = {"content": "mtu: 9216\n", "create_only": True, "page_api": 2}
        self.assertTrue(self.write("leaf1/main.yml", {**body, "renamed_from": "inventory/host_vars/leaf1.yaml"})["success"])
        self.assertEqual((self.host_vars / "leaf1/main.yml").read_text(), "mtu: 9216\n")
        # Not below a file, and not by a save
        for name, sent in (("leaf1.yaml/main.yml", body), ("leaf9/main.yml", {"content": "x: 1\n", "expected_revision": ""})):
            self.assertEqual(self.write(name, sent), {"success": False, "error": "Failed to write file"})
        self.assertEqual(self.names(), ["leaf1", "leaf1.yaml"])
        self.assertEqual(self.leaf.read_text(), "mtu: 9216\n")

    def test_a_new_folder_does_not_hide_the_file_of_a_device(self):
        """host_vars/leaf1/vault.yml beside leaf1.yaml: "Saved", and Ansible had no VLAN, VRF or port of that switch any more."""
        body = {"content": "x: 1\n", "create_only": True, "page_api": 2}
        groups = self.repo / "inventory/group_vars"
        groups.mkdir()
        (groups / "all.yml").write_text("ntp: [192.0.2.1]\n")
        (self.host_vars / "DC1.Leaf.02.json").write_text("{}\n")
        before = sorted(map(str, self.repo.joinpath("inventory").rglob("*")))
        for name, folder, old in (("leaf1/vault.yml", "leaf1", "leaf1.yaml"), ("leaf1/vars/more/vault.yml", "leaf1", "leaf1.yaml"), ("./leaf1/vault.yml", "leaf1", "leaf1.yaml"),
                                  ("DC1.Leaf.02/x.yml", "DC1.Leaf.02", "DC1.Leaf.02.json"), ("../group_vars/all/x.yml", "all", "all.yml")):
            for more in ({}, {"renamed_from": "inventory/host_vars/leaf2.yaml"}):
                with self.subTest(name, **more):
                    self.assertEqual(self.write(name, {**body, **more}), {"success": False, "error": (
                        f"Not created: once there is a folder {folder}/, Ansible reads nothing of {old} any more. "
                        f"Write into {old}, or rename that file to {folder}/{old} first")})
        # The name of a folder is not that of a file, and leaves none behind
        for name in ("leaf1/", "leaf7/", "leaf7/vars/"):
            self.assertEqual(self.write(name, body), {"success": False, "error": "Path is a directory, not a file"})
        self.assertEqual(sorted(map(str, self.repo.joinpath("inventory").rglob("*"))), before)
        # A device without a file, and a folder of another kind
        self.assertTrue(self.write("leaf7/vault.yml", body)["success"])
        self.assertTrue(self.write("../leaf1/readme.yml", body)["success"])


class SearchTests(EditorFilesCase):
    def setUp(self):
        super().setUp()
        self.leaf.write_text("mtu: 9216\ntrunk_allowed_vlan_list: [50-255]\n", encoding="utf-8")

    def test_search_with_a_pattern_grep_rejects_is_an_error_not_an_empty_result(self):
        for term in ("%5B", "%5B50", "list%3A%20%5B50", "%5C"):     # [  [50  list: [50  \
            for editor_root in (None, self.home):
                with self.subTest(term=term, root=editor_root):
                    result = self.call(f"action=grep&query={term}", editor_root)
                    self.assertFalse(result["success"], result)
                    self.assertTrue(result["error"].startswith("Search failed: "), result)
                    self.assertGreater(len(result["error"]), len("Search failed: "))
                    self.assertNotIn("grep: ", result["error"])
                    self.assertNotIn("output", result)

    def test_search_results_and_plain_misses_are_unchanged(self):
        # The escaped form finds the line (the colour codes split the match)
        self.assertIn("trunk_allowed_vlan_list", self.call("action=grep&query=%5C%5B50")["output"])
        self.assertIn("leaf1.yaml", self.call("action=grep&query=mtu%3A%20%5B0-9%5D")["output"])
        self.assertEqual(self.call("action=grep&query=zz_no_such_term_zz"), {"success": True, "output": ""})

    @unittest.skipIf(os.geteuid() == 0, "root reads a file without read permission")
    def test_a_file_grep_cannot_read_fails_the_search_only_when_nothing_else_matched(self):
        closed = self.host_vars / "leaf2.yaml"
        closed.write_text("mtu: 1500\n", encoding="utf-8")
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o644)

        found = self.call("action=grep&query=mtu")
        self.assertTrue(found["success"], found)
        self.assertIn("leaf1.yaml", found["output"])

        missed = self.call("action=grep&query=zz_no_such_term_zz")
        self.assertFalse(missed["success"], missed)
        self.assertTrue(missed["error"].startswith("Search failed: "), missed)
        self.assertIn("leaf2.yaml", missed["error"])


if __name__ == "__main__":
    unittest.main()
