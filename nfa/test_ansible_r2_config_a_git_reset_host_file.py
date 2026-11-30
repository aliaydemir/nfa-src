"""Git Reset of Fabric Config resets the host_vars file the page shows.

get-device reads <host>.yaml, else <host>.yml, and names the file it read
(host_vars_file), also when it could not parse it; the page posts that name
to git-reset-file. The backend itself does not guess: a path that does not
exist stays "File not found", so the file named in the confirmation is the
only one that can be reset.
"""
import tempfile
import unittest
from pathlib import Path

from test_ansible_config_get_device import get_device
from test_ansible_editor_root_git import AnsibleEditorCgiCase, CGI_TOOLS, CGI_TOOLS_REASON


class GetDeviceNamesTheFileItRead(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        inventory = self.ansible_dir / "inventory"
        self.host_vars = inventory / "host_vars"
        self.host_vars.mkdir(parents=True)
        (inventory / "group_vars" / "all").mkdir(parents=True)
        (inventory / "inventory.ini").write_text("[rack]\ntor-a1\ntor-a2\ntor-a3\ntor-a4\n", encoding="utf-8")

    def _host(self, filename, text="lo_ip: 10.0.0.1/32\n"):
        (self.host_vars / filename).write_text(text, encoding="utf-8")

    def _file(self, hostname):
        data = get_device(self.ansible_dir, hostname)
        self.assertTrue(data["success"], data)
        self.assertIn("host_vars_file", data)
        return data["host_vars_file"]

    def test_the_yml_file_is_named_when_it_is_the_one_read(self):
        self._host("tor-a1.yml")
        self.assertEqual(self._file("tor-a1"), "tor-a1.yml")

    def test_the_yaml_file_is_named(self):
        self._host("tor-a2.yaml")
        self.assertEqual(self._file("tor-a2"), "tor-a2.yaml")

    def test_with_both_files_the_one_shown_and_edited_is_named(self):
        self._host("tor-a3.yaml")
        self._host("tor-a3.yml", "lo_ip: 10.0.0.99/32\n")
        data = get_device(self.ansible_dir, "tor-a3")
        self.assertEqual(data["host_vars_file"], "tor-a3.yaml")
        self.assertEqual(data["config"]["lo_ip"], "10.0.0.1/32")
        self.assertTrue(data["host_vars_warning"].startswith("tor-a3 has two host_vars files"), data)

    def test_a_host_without_a_file_names_none(self):
        self.assertIsNone(self._file("tor-a4"))

    def test_an_empty_file_is_still_named(self):
        self._host("tor-a4.yml", "")
        data = get_device(self.ansible_dir, "tor-a4")
        self.assertEqual((data["config"], data["host_vars_file"]), ({}, "tor-a4.yml"))

    def test_a_file_that_does_not_parse_is_named_in_the_failure_reply(self):
        # the case Git Reset is needed for: the page has no config to show
        self._host("tor-a1.yml", "lo_ip: 10.0.0.1/32\nbroken: [unclosed\n")
        data = get_device(self.ansible_dir, "tor-a1")
        self.assertFalse(data["success"], data)
        self.assertIn("tor-a1.yml", data["error"])
        self.assertEqual(data["host_vars_file"], "tor-a1.yml")

    def test_a_failure_reply_of_a_host_without_a_file_names_none(self):
        (self.ansible_dir / "inventory" / "group_vars" / "all" / "vlan_profiles.yaml").write_text(
            "vlan_profiles: [unclosed\n", encoding="utf-8")
        data = get_device(self.ansible_dir, "tor-a4")
        self.assertFalse(data["success"], data)
        self.assertIn("host_vars_file", data)
        self.assertIsNone(data["host_vars_file"])


@unittest.skipUnless(CGI_TOOLS, CGI_TOOLS_REASON)
class GitResetFileDoesNotGuessTheExtension(AnsibleEditorCgiCase):
    def setUp(self):
        super().setUp()
        self.target = self.repo / "inventory" / "host_vars" / "tor-a1.yml"
        self.target.parent.mkdir(parents=True)
        self.target.write_text("mtu: 9000\n")
        self.git("init", "-q", ".")
        self.commit_all()
        self.target.write_text("mtu: 1\n")

    def test_the_named_yml_file_is_reset(self):
        self.assertEqual(self.post("action=git-reset-file&base=ansible&file=inventory/host_vars/tor-a1.yml"),
                         {"success": True, "output": "File reset to last commit."})
        self.assertEqual(self.target.read_text(), "mtu: 9000\n")
        self.assertEqual(self.git("status", "--short"), "")

    def test_the_yaml_name_of_a_yml_host_is_refused_and_nothing_changes(self):
        self.assertEqual(self.post("action=git-reset-file&base=ansible&file=inventory/host_vars/tor-a1.yaml"),
                         {"success": False, "error": "File not found"})
        self.assertEqual(self.target.read_text(), "mtu: 1\n")


if __name__ == "__main__":
    unittest.main()
