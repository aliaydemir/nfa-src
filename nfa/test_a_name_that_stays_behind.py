#!/usr/bin/env python3
"""A rename that did not reach every file said "updated successfully".

Ansible reads a file with a key that is there twice: it warns and takes the last one. The
loader that writes the files refuses such a file, and the renames passed over it: the device
kept the old name, its VLAN or its port profile was gone with the next Generate, and a BGP
profile that only it uses could be deleted. All of them are refused before the first write
now, with the file, the key and the line.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_fabric_api_integrity import _heredoc_body, run_action

BODIES = {name: _heredoc_body(name + "() {") for name in
          ("update_bgp_profile", "delete_bgp_profile", "update_port_profile", "delete_port_profile", "update_vlan", "delete_vlan")}
SHARED = {
    "bgp_profiles": "bgp_profiles:\n  TENANT:\n    ipv4_unicast_af: {redistribute_connected_routes: true}\n",
    "sw_port_profiles": "sw_port_profiles:\n  SERVER:\n    sw_port_mode: access\n    access_vlan: 101\n",
    "vlan_profiles": "vlan_profiles:\n  WEB:\n    vlans:\n      101: {description: web, l2vni: 10101}\n",
}
HOST = "vlan_templates:\n  - WEB\nvrfs:\n  BLUE:\n    bgp:\n      bgp_profile: TENANT\ninterfaces:\n  swp1:\n    sw_port_profile: SERVER\n"
TWICE = "snmp_location: hall 1\nsnmp_location: hall 2\n"
ACTIONS = {
    "update_bgp_profile": {"original_name": "TENANT", "profile_name": "TENANT2", "peer_groups": {}},
    "update_port_profile": {"original_name": "SERVER", "profile_name": "SERVER2", "sw_port_mode": "access", "access_vlan": 101},
    "update_vlan": {"original_name": "WEB", "profile_name": "WEB2", "vlan_id": 101, "description": "web", "l2vni": 10101},
}


class RenameTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inventory = self.root / "inventory"
        (self.inventory / "host_vars").mkdir(parents=True)
        (self.inventory / "group_vars/all").mkdir(parents=True)

    def project(self, **hosts):
        for name, text in SHARED.items():
            (self.inventory / f"group_vars/all/{name}.yaml").write_text(text)
        for name, text in hosts.items():
            (self.inventory / f"host_vars/{name}.yaml").write_text(text)

    def files(self):
        return {str(path.relative_to(self.inventory)): path.read_text() for path in self.inventory.rglob("*.yaml")}

    def test_a_file_with_a_key_that_is_there_twice(self):
        for action, request in ACTIONS.items():
            with self.subTest(action):
                self.project(leaf1=HOST + TWICE, leaf2=HOST, leaf3=TWICE)
                before = self.files()
                answer = run_action(BODIES[action], request, self.root)
                self.assertEqual((answer["success"], answer["error"]), (
                    False, f"Nothing was saved. {request['original_name']} stands in a file that NFA cannot write: host_vars/leaf1.yaml has snmp_location twice (line 11). "
                           "Ansible takes the last one. Remove the other one in Fabric Editor first."))
                self.assertEqual(self.files(), before)
                # In leaf3 the name does not stand, so it holds up nobody
                self.project(leaf1=HOST)
                self.assertTrue(run_action(BODIES[action], request, self.root)["success"])
                self.assertEqual([request["profile_name"] in self.files()[f"host_vars/leaf{number}.yaml"] for number in (1, 2, 3)], [True, True, False])

    def test_what_ansible_reads_and_the_loader_that_writes_does_not(self):
        """Two merge keys in one mapping, and a tab: the rename passed over the file without a word."""
        for more, said in (("a: &a {x: 1}\nb: &b {y: 2}\nc:\n  <<: *a\n  <<: *b\n", "host_vars/leaf1.yaml has << twice (line 14; <<: [*one, *other] is the same). Correct this"),
                           ("snmp_location:\thall 1\n", "host_vars/leaf1.yaml has a tab where blanks belong (line 10). Correct this"),
                           ("snmp_location:\thall 1\n" + TWICE, "host_vars/leaf1.yaml has a tab where blanks belong (line 10). Correct this")):
            for action, request in ACTIONS.items():
                with self.subTest(said, action=action):
                    self.project(leaf1=HOST + more, leaf2=HOST)
                    before = self.files()
                    answer = run_action(BODIES[action], request, self.root)
                    self.assertEqual((answer["success"], answer.get("error")), (
                        False, f"Nothing was saved. {request['original_name']} stands in a file that NFA cannot write: {said} in Fabric Editor first."))
                    self.assertEqual(self.files(), before)

    def test_a_file_that_is_no_yaml(self):
        """A quotation mark was missing at its end. The profile of its port could be deleted, and Generate left out the port when the file was right again."""
        for action, kind, name in (("delete_bgp_profile", "BGP profile", "TENANT"), ("delete_port_profile", "Port profile", "SERVER")):
            with self.subTest(action):
                self.project(leaf1="", leaf2=HOST + 'snmp_location: "hall 1\n', leaf3='snmp_location: "hall 3\n')
                before = self.files()
                line = len(HOST.splitlines()) + 2
                self.assertEqual(run_action(BODIES[action], {"profile_name": name}, self.root), {"success": False, "error": (
                    f"{kind} {name} was not deleted. It stands in a file that is no valid YAML, and may be in use there: "
                    f"host_vars/leaf2.yaml (line {line}). Correct it in Fabric Editor first.")})
                self.assertEqual(self.files(), before)
                # The profile does not stand in leaf3, which is broken as well
                self.project(leaf2="")
                self.assertTrue(run_action(BODIES[action], {"profile_name": name}, self.root)["success"])
        # Nor the VLAN profile that a device has, and the peer group that its peer names
        broken = HOST + 'vlan_templates: [WEB]\nsnmp_location: "hall 1\n'
        rename = {"original_name": "TENANT", "profile_name": "TENANT", "peer_groups": {"EXT": {"peer_type": "external"}}, "renamed_peer_groups": {"WAN": "EXT"}}
        for action, request, text in (("delete_vlan", {"profile_name": "WEB"}, "VLAN profile WEB was not deleted"), ("update_bgp_profile", rename, "Peer group WAN was not changed")):
            with self.subTest(action):
                self.project(leaf1="", leaf2=broken + "# WAN\n", leaf3="")
                shared = self.inventory / "group_vars/all/bgp_profiles.yaml"
                shared.write_text("bgp_profiles:\n  TENANT:\n    peer_groups: {WAN: {peer_type: external}}\n")
                before = self.files()
                answer = run_action(BODIES[action], request, self.root)
                self.assertEqual((answer["success"], self.files()), (False, before))
                self.assertTrue(answer["error"].startswith(f"{text}. It stands in a file that is no valid YAML, and may be in use there: host_vars/leaf2.yaml"), answer)
                self.project(leaf2="")
                shared.write_text("bgp_profiles:\n  TENANT:\n    peer_groups: {WAN: {peer_type: external}}\n")
                self.assertTrue(run_action(BODIES[action], request, self.root)["success"])

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_a_file_that_the_web_server_may_not_read(self):
        """An administrator wrote it with mode 600. Its port profile could be deleted, and Generate leaves out the port."""
        self.project(leaf1="", leaf2=HOST)
        hidden = self.inventory / "host_vars/leaf2.yaml"
        for action, request in {**ACTIONS, "delete_bgp_profile": {"profile_name": "TENANT"}, "delete_port_profile": {"profile_name": "SERVER"}, "delete_vlan": {"profile_name": "WEB"}}.items():
            with self.subTest(action):
                hidden.chmod(0)
                answer = run_action(BODIES[action], request, self.root)
                hidden.chmod(0o600)
                name = request.get("original_name") or request["profile_name"]
                self.assertEqual((answer["success"], answer.get("error")), (
                    False, f"Nothing was changed. The web server may not read host_vars/leaf2.yaml, and {name} can stand there as well. Give it read access first."))
                self.assertEqual([self.files()[f"group_vars/all/{shared}.yaml"] for shared in SHARED], list(SHARED.values()))

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_a_vault_holds_up_nothing(self):
        """ansible-vault makes a file that only its owner may read: no profile could get another name, or be deleted."""
        for name in ("group_vars/all/vault.yml", "host_vars/leaf1/vault.yml"):
            vault = self.inventory / name
            vault.parent.mkdir(exist_ok=True)
            vault.write_text("snmp_secret: x\n")
            vault.chmod(0)
        (self.inventory / "host_vars/leaf9.yaml").symlink_to("nowhere.yaml")
        for action, request in {**ACTIONS, "delete_bgp_profile": {"profile_name": "TENANT"}, "delete_port_profile": {"profile_name": "SERVER"}, "delete_vlan": {"profile_name": "WEB"}}.items():
            with self.subTest(action):
                self.project(leaf1="")
                answer = run_action(BODIES[action], request, self.root)
                self.assertTrue(answer["success"], answer)
                self.assertEqual(answer["warning"], f"NFA may not read group_vars/all/vault.yml, host_vars/leaf1/vault.yml. Look whether {request.get('original_name') or request['profile_name']} stands there.")

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_a_folder_that_the_web_server_cannot_look_into(self):
        """The folder of a device or of a group: the VLAN of a port in it was deleted without a word."""
        self.project(leaf1="")
        for name in ("host_vars/leaf7", "group_vars/hall2"):
            folder = self.inventory / name
            folder.mkdir()
            (folder / "main.yml").write_text(HOST)
            folder.chmod(0)
            self.addCleanup(folder.chmod, 0o700)
        answer = run_action(BODIES["delete_vlan"], {"profile_name": "WEB"}, self.root)
        self.assertEqual((answer["success"], answer.get("warning")), (True, "NFA may not read group_vars/hall2, host_vars/leaf7. Look whether WEB stands there."))

    def test_nothing_that_such_a_file_uses_is_deleted(self):
        self.project(leaf1=HOST + TWICE)
        answer = run_action(BODIES["delete_bgp_profile"], {"profile_name": "TENANT"}, self.root)
        self.assertEqual((answer["success"], answer["in_use"]), (False, [{"device": "leaf1", "vrf": "BLUE"}]))
        self.project(leaf1=HOST.partition("vrfs:")[0] + "interfaces:\n  swp1: {description: a}\n  swp1: {description: b}\n")
        answer = run_action(BODIES["delete_vlan"], {"profile_name": "WEB"}, self.root)
        self.assertIn("host_vars/leaf1.yaml has swp1 twice (line 5)", answer["error"])
        self.assertIn("WEB", self.files()["group_vars/all/vlan_profiles.yaml"])

    def test_an_edit_that_keeps_the_name_does_not_ask(self):
        self.project(leaf1=HOST + TWICE)
        for action, request in ACTIONS.items():
            self.assertTrue(run_action(BODIES[action], {**request, "profile_name": request["original_name"], "description": "x"}, self.root)["success"], action)

    @unittest.skipIf(os.geteuid() == 0, "root writes everywhere")
    def test_a_file_that_could_not_be_written_is_named(self):
        """The answer had a list of them that no page read."""
        self.project(leaf2=HOST)
        folder = self.inventory / "host_vars/leaf1"         # the files of a device in a folder of its own
        folder.mkdir()
        (folder / "main.yaml").write_text(HOST)
        folder.chmod(0o555)
        self.addCleanup(folder.chmod, 0o755)
        for action, request in ACTIONS.items():
            answer = run_action(BODIES[action], request, self.root)
            self.assertTrue(answer["success"], answer)
            self.assertRegex(answer["warning"], rf"^{request['original_name']} still stands in host_vars/leaf1/main\.yaml \(.*Permission denied.*\), which NFA could not write\. Change it there before you deploy\.$")

    def test_a_name_that_is_part_of_another_one(self):
        """VLAN_1 counted as standing in a broken file that has VLAN_10 alone: no deletion, and a warning after a new name."""
        other = "vlan_templates: [WEB_B]\nvrfs: {RED: {bgp: {bgp_profile: TENANT.B}}}\ninterfaces: {swp1: {sw_port_profile: SERVER-B}}\nmotd: \"x\n"
        for action, request in ACTIONS.items():
            self.project(leaf1=HOST, leaf2=other)
            answer = run_action(BODIES[action], request, self.root)
            self.assertEqual((answer["success"], answer.get("warning")), (True, None), answer)
        self.project(leaf1="vlan_templates:\n  - WEB\n", leaf2=other)
        for action, name in (("delete_vlan", "WEB"), ("delete_port_profile", "SERVER"), ("delete_bgp_profile", "TENANT")):
            answer = run_action(BODIES[action], {"profile_name": name}, self.root)
            self.assertEqual((answer["success"], answer.get("warning")), (True, None), answer)

    def test_of_a_file_with_broken_yaml_the_line_is_said(self):
        """The error text brought the path on the server and was cut in the middle of a word."""
        self.project(leaf1=HOST, leaf2=HOST + "snmp_location: \"hall 1\nnote: no end\n")
        for action, request in ACTIONS.items():
            answer = run_action(BODIES[action], request, self.root)
            self.assertEqual((answer["success"], answer.get("warning")), (
                True, f"{request['original_name']} still stands in host_vars/leaf2.yaml (no valid YAML, line 12), which NFA could not write. Change it there before you deploy."))


if __name__ == "__main__":
    unittest.main()
