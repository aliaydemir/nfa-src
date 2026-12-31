#!/usr/bin/env python3
"""An Ansible project in which the files are still to be written.

A file that has only comments so far lost them with the first save, and "ask the NOC before
you enter them" was gone. Without bgp_profiles.yaml the pages offered OVERLAY_LEAF, which
does not exist: "VRF created", and Generate failed. The first BGP profile could not be saved,
"No such file or directory".
"""

import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from ruamel.yaml import YAML

import fabric_transactions
from test_fabric_api_integrity import _heredoc_body, run_action

BODIES = {name: _heredoc_body(name + "() {") for name in ("answer_without_file", "get_vlan_report", "create_bgp_profile", "create_vrf_bulk", "assign_vlans", "create_port_profile", "create_vlan", "bulk_create_vlans")}
BODIES["get_bgp_profiles"] = _heredoc_body("get_bgp_profiles() {", opener="python3 << 'PYTHON'\n")
FIRST = {   # what the first one of each kind is saved with, and where
    "create_bgp_profile": ("bgp_profiles", {"profile_name": "EXIT", "peer_groups": {}}),
    "create_port_profile": ("sw_port_profiles", {"profile_name": "ACCESS_101", "sw_port_mode": "access", "access_vlan": 101}),
    "create_vlan": ("vlan_profiles", {"profile_name": "WEB", "vlan_id": 101, "description": "web", "l2vni": 10101}),
    "bulk_create_vlans": ("vlan_profiles", {"profile_name": "MANY", "start_id": 101, "end_id": 103, "l2vni_offset": 10000}),
}
NOTE = "# leaf-01, rack 12, ordered for hall 3\n#\n# lo_ip and bgp_asn: ask the NOC before you enter them\n"


class CommentTests(unittest.TestCase):
    def write(self, text, change):
        yaml = YAML()
        yaml.preserve_quotes = True
        fabric_transactions.yaml11_guard(yaml)
        document = yaml.load(io.StringIO(text)) or {}
        change(document)
        out = io.StringIO()
        yaml.dump(document, out)
        return out.getvalue()

    def test_the_first_key_comes_below_the_comments(self):
        for text, written in (
                (NOTE, NOTE + "bgp_asn: 65001\n"), ("---\n" + NOTE, "---\n" + NOTE + "bgp_asn: 65001\n"), (NOTE.rstrip("\n"), NOTE + "bgp_asn: 65001\n"),
                ("", "bgp_asn: 65001\n"), ("---\n", "bgp_asn: 65001\n"), ("\n\n", "bgp_asn: 65001\n"), ("null\n", "bgp_asn: 65001\n")):
            with self.subTest(text):
                self.assertEqual(self.write(text, lambda document: document.update({"bgp_asn": 65001})), written)

    def test_what_was_empty_and_stays_so(self):
        yaml = fabric_transactions.yaml11_guard(YAML())
        self.assertIsNone(yaml.load(io.StringIO("")))
        blank = yaml.load(io.StringIO(NOTE))
        self.assertEqual((dict(blank), len(blank), bool(blank)), ({}, 0, True))


class NewProjectTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inventory = self.root / "inventory"
        (self.inventory / "host_vars").mkdir(parents=True)
        (self.inventory / "inventory.ini").write_text("[leaf]\nleaf-01\n")
        self.host = self.inventory / "host_vars/leaf-01.yaml"
        self.host.write_text(NOTE)
        self.profiles = self.inventory / "group_vars/all/bgp_profiles.yaml"

    def act(self, name, **request):
        return run_action(BODIES[name], request, self.root)

    def new_vrf(self):
        return self.act("create_vrf_bulk", devices=["leaf-01"], vrf_name="BLUE", l3vni=104001, vxlan_int="", bgp_profile="OVERLAY")

    def test_the_first_profile_and_the_first_vrf(self):
        refused = self.new_vrf()
        self.assertEqual((refused["success"], refused["error"]), (
            False, "BGP profile 'OVERLAY' is not defined: this project has no BGP profiles yet. Create one in VRF Report, under BGP Profiles, first"))
        self.assertEqual(self.host.read_text(), NOTE)
        self.assertTrue(self.act("create_bgp_profile", profile_name="OVERLAY", peer_groups={})["success"])
        self.assertEqual(list(YAML(typ="safe").load(self.profiles.read_text())["bgp_profiles"]), ["OVERLAY"])
        self.assertTrue(self.new_vrf()["success"])
        text = self.host.read_text()
        self.assertTrue(text.startswith(NOTE + "vrfs:\n"), text)

    def test_profiles_that_stand_in_another_group_file(self):
        (self.inventory / "group_vars").mkdir()
        (self.inventory / "group_vars/leaf.yaml").write_text("bgp_profiles:\n  OVERLAY: {}\n")
        self.assertTrue(self.new_vrf()["success"])

        (self.inventory / "group_vars/leaf.yaml").write_text("bgp_profiles:\n  EXIT: {}\n")
        self.assertEqual(self.new_vrf()["error"], "BGP profile 'OVERLAY' is not defined in group_vars/leaf.yaml")
        self.host.write_text(NOTE)
        (self.inventory / "group_vars/leaf.yaml").write_text("bgp_profiles: '{{ profiles_of_hall_3 }}'\n")     # nobody knows here
        self.assertTrue(self.new_vrf()["success"])

    def test_a_device_without_a_file_of_its_own(self):
        """"[Errno 2] No such file" for its first bond, port, relay; "Unknown device(s)" for a VRF where the inventory has leaf[01:04]."""
        for name, text in (("vlan_profiles", "vlan_profiles:\n  WEB: {vlans: {101: {description: web, l2vni: 10101}}}\n"),
                           ("sw_port_profiles", "sw_port_profiles:\n  SERVER: {sw_port_mode: access, access_vlan: 101}\n"), ("bgp_profiles", "bgp_profiles: {OVERLAY: {}}\n")):
            path = self.inventory / f"group_vars/all/{name}.yaml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        first = {**{name: BODIES[name] for name in ("create_vrf_bulk", "assign_vlans")}, "create-bond": _heredoc_body("    create-bond)"), "update-interface": _heredoc_body("    update-interface)"),
                 "save-dhcp-relay": _heredoc_body('    "save-dhcp-relay")'), "save-evpn-mh": _heredoc_body('    "save-evpn-mh")')}
        port = {"interface_type": "l2", "interface_name": "swp1", "profile": "SERVER", "description": "x"}
        requests = {"create_vrf_bulk": {"vrf_name": "BLUE", "l3vni": 104001, "vxlan_int": "4001", "bgp_profile": "OVERLAY"}, "assign_vlans": {"vlans": ["WEB"]}, "create-bond": {"bond_name": "bond1"},
                    "update-interface": port, "save-dhcp-relay": {"vrf": "default", "interfaces": ["vlan101"], "servers": ["10.0.0.9"], "upstream": ["swp1"]},
                    "save-evpn-mh": {"evpn_mh": {"sysmac": "44:38:39:ff:00:01"}}}
        file = self.inventory / "host_vars/leaf02.yaml"
        for inventory, folder in (("[leaf]\nleaf02 ansible_host=192.0.2.2\n", True), ("[leaf]\nleaf[01:04]\n", True), ("[leaf]\nleaf[01:04]\n", False)):
            (self.inventory / "inventory.ini").write_text(inventory)
            for action, body in first.items():
                with self.subTest(action, inventory=inventory, folder=folder):
                    shutil.rmtree(self.inventory / "host_vars", ignore_errors=True)
                    if folder:
                        file.parent.mkdir()
                    for device, known in (("leaf07", False), ("leaf02", True)):
                        answer = run_action(body, {**requests[action], **({"devices": [device]} if action == "create_vrf_bulk" else {"device": device})}, self.root)
                        self.assertIs(answer["success"], known, answer)
                        self.assertEqual([path.name for path in (self.inventory / "host_vars").glob("*")], ["leaf02.yaml"] if known else [])

    def test_a_device_of_an_inventory_that_is_no_ini_file(self):
        """hosts.yml, or a second file beside inventory.ini: "Unknown device" for the first VRF, and for the first VLAN since 0.1.87."""
        path = self.inventory / "group_vars/all/vlan_profiles.yaml"
        path.parent.mkdir(parents=True)
        path.write_text("vlan_profiles:\n  WEB: {vlans: {101: {description: web, l2vni: 10101}}}\n")
        yaml, ini = "all:\n  hosts:\n    leaf07: {}\n", "[leaf]\nleaf-01\n"
        for files, known in (({"hosts.yml": yaml}, True), ({"hosts": yaml}, True), ({"inventory.ini": ini, "fabric.yaml": yaml}, True), ({"hosts.ini": "[leaf]\nleaf07\n"}, True),
                             ({"inventory.ini": ini}, False), ({"inventory.ini": ini, "README.md": "leaf07", ".hosts.yml.swp": yaml, "inventory.ini.bak": ini}, False)):
            with self.subTest(files=sorted(files)):
                for old in (*self.inventory.glob("*.*"), self.inventory / "hosts", self.inventory / "host_vars/leaf07.yaml"):
                    old.unlink(missing_ok=True)
                for name, text in files.items():
                    (self.inventory / name).write_text(text)
                answer = self.act("assign_vlans", device="leaf07", vlans=["WEB"])
                self.assertEqual((answer["success"], answer.get("error")), (True, None) if known else (False, "Unknown device: leaf07"))
                self.assertIs((self.inventory / "host_vars/leaf07.yaml").exists(), known)

    def test_the_first_one_of_each_kind(self):
        """"No such file or directory" for the first VLAN and the first port profile."""
        for action, (key, request) in FIRST.items():
            with self.subTest(action):
                self.assertTrue(self.act(action, **request)["success"])
                written = YAML(typ="safe").load((self.profiles.parent / f"{key}.yaml").read_text())
                self.assertEqual(list(written[key]), [request["profile_name"]])
                shutil.rmtree(self.inventory / "group_vars")

    def test_the_others_of_its_kind_stand_in_another_file(self):
        """Ansible takes the file that comes last, as a whole: all profiles were gone, or the new one was never seen."""
        for action, (key, request) in FIRST.items():
            for name in ("leaf.yaml", "all/base.yml", "all/zone.yaml"):
                with self.subTest(action, file=name):
                    file = self.inventory / "group_vars" / name
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text(f"{key}: {{OLD: {{}}}}\n")
                    before = sorted(self.inventory.rglob("*"))
                    self.assertEqual(self.act(action, **request)["error"], (
                        f"The {key} of this project stand in group_vars/{name}, and NFA reads and writes those of group_vars/all/{key}.yaml only. "
                        "Move them there first, in Fabric Editor. Nothing was saved"))
                    self.assertEqual(sorted(self.inventory.rglob("*")), before)
                    shutil.rmtree(self.inventory / "group_vars")

    def test_the_pages_say_where_the_others_stand(self):
        """"No VLAN profiles found" for a project that has them in vlan_profiles.yml."""
        def shown(key):
            return (run_action(BODIES["get_vlan_report"], {}, self.root) if key == "vlan_profiles" else run_action(BODIES["answer_without_file"], [key, {"success": True}], self.root))

        for key in ("vlan_profiles", "sw_port_profiles", "bgp_profiles"):
            for name in ("all/base.yml", "leaf.yaml"):
                with self.subTest(key, file=name):
                    file = self.inventory / "group_vars" / name
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text("ntp_servers: [192.0.2.1]\n")
                    self.assertEqual((shown(key)["success"], shown(key)["elsewhere"]), (True, ""))      # none yet
                    file.write_text(f"{key}: {{OLD: {{}}}}\n")
                    self.assertEqual(shown(key)["elsewhere"], f"The {key} of this project stand in group_vars/{name}, and NFA reads and writes those of "
                                                              f"group_vars/all/{key}.yaml only. Move them there, in Fabric Editor.")
                    (self.inventory / f"group_vars/all/{key}.yaml").parent.mkdir(exist_ok=True)
                    (self.inventory / f"group_vars/all/{key}.yaml").write_text(f"{key}: {{}}\n")
                    self.assertEqual(shown(key)["elsewhere"], "")
                    shutil.rmtree(self.inventory / "group_vars")

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_files_that_hold_up_nothing(self):
        """A vault that only its owner may read, a group that the inventory does not have, an all.yml that is left beside the folder."""
        for action, (key, request) in FIRST.items():
            for name, mode in (("all/vault.yml", 0), ("old_hall.yml", 0o644), ("all.yml", 0o644)):
                with self.subTest(action, file=name):
                    file = self.inventory / "group_vars" / name
                    (self.inventory / "group_vars/all").mkdir(parents=True)
                    file.write_text(f"{key}: {{OLD: {{}}}}\n")
                    file.chmod(mode)
                    self.assertTrue(self.act(action, **request)["success"])
                    shutil.rmtree(self.inventory / "group_vars")

    def test_a_vlan_without_its_port_profile(self):
        """The port profiles stand in a file of another name: no VLAN at all could be created any more."""
        ports = self.inventory / "group_vars/all/ports.yaml"
        ports.parent.mkdir(parents=True)
        ports.write_text("sw_port_profiles: {SERVER: {sw_port_mode: access, access_vlan: 5}}\n")
        answer = self.act("create_vlan", **FIRST["create_vlan"][1])
        self.assertEqual((answer["success"], answer["port_profile"], answer["port_profile_created"], answer["warning"]), (
            True, None, False, "Port profile ACCESS_VLAN_101 was not created. The sw_port_profiles of this project stand in group_vars/all/ports.yaml, "
                               "and NFA reads and writes those of group_vars/all/sw_port_profiles.yaml only. Move them there first, in Fabric Editor"))
        self.assertEqual(sorted(path.name for path in ports.parent.iterdir()), ["ports.yaml", "vlan_profiles.yaml"])

    def test_the_variables_of_all_devices_stand_in_a_file(self):
        """The first profile made a folder group_vars/all, and Ansible read all.yml no more: NTP and DNS were gone from every switch."""
        (self.inventory / "group_vars").mkdir()
        for name in ("all", "all.yml", "all.yaml"):
            everything = self.inventory / "group_vars" / name
            everything.write_text("ntp_servers: [192.0.2.1]\n")
            for action, (_key, request) in FIRST.items():
                with self.subTest(action, file=name):
                    refused = self.act(action, **request)
                    self.assertIs(refused["success"], False)
                    self.assertIn(f"This project has its variables in group_vars/{name}, which Ansible does not read any more once there is a folder", refused["error"])
                    self.assertTrue(refused["error"].endswith(" belong. " + ("Make that folder on the server and move the file into it first" if name == "all" else
                                    f"Rename the file to all/{name} in Fabric Editor first") + ". Nothing was saved"), refused["error"])
                    self.assertEqual([path.name for path in (self.inventory / "group_vars").iterdir()], [name])
            everything.unlink()

    def test_profiles_that_an_expression_puts_together(self):
        self.profiles.parent.mkdir(parents=True)
        for text in ('bgp_profiles: "{{ company_profiles | combine(site_profiles) }}"\n', "bgp_profiles: [OVERLAY]\n"):
            with self.subTest(text):
                self.profiles.write_text(text)
                self.assertIn("is an expression or a list", self.act("create_bgp_profile", profile_name="EXIT", peer_groups={})["error"])
                shown = self.act("get_bgp_profiles")        # each letter of the expression was a profile
                self.assertEqual((shown["success"], shown["profiles"], shown["bgp_profiles"]), (True, [], {}))
                self.assertEqual(self.profiles.read_text(), text)

    def test_every_file_that_begins(self):
        self.profiles.parent.mkdir(parents=True)
        for text in ("", "# our profiles\n", "bgp_profiles:\n", "---\nbgp_profiles:\n# more to come\n"):
            with self.subTest(text):
                self.profiles.write_text(text)
                self.assertTrue(self.act("create_bgp_profile", profile_name="OVERLAY", peer_groups={})["success"])
                self.assertEqual(list(YAML(typ="safe").load(self.profiles.read_text())["bgp_profiles"]), ["OVERLAY"])
                self.assertEqual([line for line in self.profiles.read_text().splitlines() if "#" in line], [line for line in text.splitlines() if "#" in line])
        (self.profiles.parent / "vlan_profiles.yaml").write_text("vlan_profiles:\n  WEB:\n    vlans:\n      101: {description: web, l2vni: 10101}\n")
        self.assertTrue(self.act("assign_vlans", device="leaf-01", vlans=["WEB"])["success"])
        self.assertEqual(self.host.read_text(), NOTE + "vlan_templates:\n- WEB\n")
        ports = self.profiles.parent / "sw_port_profiles.yaml"
        ports.write_text("# ACCESS_nn: one VLAN\n")
        self.assertTrue(self.act("create_port_profile", profile_name="ACCESS_101", sw_port_mode="access", access_vlan=101)["success"])
        self.assertTrue(ports.read_text().startswith("# ACCESS_nn: one VLAN\nsw_port_profiles:\n"), ports.read_text())

    def test_a_new_profile_stands_with_the_others(self):
        """It was written below the comment that introduces the next section."""
        self.profiles.parent.mkdir(parents=True)
        rest = "\n# VRFs of the infrastructure, do not remove\ninfra_vrfs:\n  - default\n"
        first = "bgp_profiles:\n  # tenants\n  OVERLAY:\n    ipv4_unicast_af:\n      redistribute_connected_routes: true\n"
        self.profiles.write_text(first + rest)
        self.assertTrue(self.act("create_bgp_profile", profile_name="EXIT", redistribute_connected=True, redistribute_static=False, peer_groups={})["success"])
        text = self.profiles.read_text()
        self.assertTrue(text.startswith(first + "  EXIT:\n"), text)
        self.assertTrue(text.endswith(rest), text)


if __name__ == "__main__":
    unittest.main()
