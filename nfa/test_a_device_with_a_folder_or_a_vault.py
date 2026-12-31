#!/usr/bin/env python3
"""The variables of a device in a folder of its own, or with an encrypted password among them.

"VRF created on 3 device(s)!" was written to host_vars/leaf-01.yaml, which Ansible does not
read beside a folder host_vars/leaf-01/: the switch never got it. And one inline !vault value,
as ansible-vault encrypt_string makes it, closed the page of its device, and left the device
out of every report.
"""

import itertools
import json
import tempfile
import unittest
from pathlib import Path

from test_ansible_config_get_device import get_device
from test_fabric_api_integrity import _heredoc_body, run_action

PLAIN = "python3 << 'PYTHON'\n"
WRITE = {
    "create_vrf_bulk": (_heredoc_body("create_vrf_bulk() {"), "vrfs", {"devices": ["leaf-01"], "vrf_name": "BLUE", "l3vni": 104001, "vxlan_int": "4001", "bgp_profile": "OVERLAY"}),
    "create_vrf": (_heredoc_body("create_vrf() {"), "vrfs", {"device": "leaf-01", "vrf_name": "BLUE", "l3vni": 104001, "vxlan_int": "4001", "bgp_profile": "OVERLAY"}),
    "assign_vlans": (_heredoc_body("assign_vlans() {"), "vlan_templates", {"device": "leaf-01", "vlans": ["WEB"]}),
    "create-bond": (_heredoc_body("    create-bond)"), "bonds", {"device": "leaf-01", "bond_name": "bond1"}),
    "save-evpn-mh": (_heredoc_body('    "save-evpn-mh")'), "evpn_mh", {"device": "leaf-01", "evpn_mh": {"sysmac": "44:38:39:ff:00:01"}}),
    "save-dhcp-relay": (_heredoc_body('    "save-dhcp-relay")'), "dhcp_relay", {"device": "leaf-01", "vrf": "BLUE", "interfaces": ["vlan101"], "servers": ["192.0.2.9"], "upstream": ["vlan4001_l3"]}),
}
DELETE = {
    "delete-evpn-mh": (_heredoc_body('    "delete-evpn-mh")'), "evpn_mh", {"device": "leaf-01"}),
    "delete-dhcp-relay": (_heredoc_body('    "delete-dhcp-relay")'), "dhcp_relay", {"device": "leaf-01", "index": 0}),
    "delete-bond": (_heredoc_body("    delete-bond)"), "bond9", {"device": "leaf-01", "name": "bond9"}),
    "delete-subinterface": (_heredoc_body("    delete-subinterface)"), "swp9.100", {"device": "leaf-01", "name": "swp9.100"}),
    "delete-external-peer": (_heredoc_body("    delete-external-peer)"), "the peer 192.0.2.0", {"device": "leaf-01", "vrf": "RED", "remote_peer": "192.0.2.0"}),
    "unassign_vlan": (_heredoc_body("unassign_vlan() {"), "VLAN WEB", {"device": "leaf-01", "vlan": "WEB"}),
    "unassign_vrf": (_heredoc_body("unassign_vrf() {"), "VRF RED", {"device": "leaf-01", "vrf": "RED"}),
}
READ = {
    "get_vlan_report": (_heredoc_body("get_vlan_report() {"), {}),
    "get_fabric_port_state": (_heredoc_body("get_fabric_port_state() {", PLAIN), {}),
    "get-all-leaked-subnets": (_heredoc_body('    "get-all-leaked-subnets")'), {}),
    "check-subnet-leak": (_heredoc_body('    "check-subnet-leak")', PLAIN), {"subnet": "10.2.1.0/24"}),
    "get-leaking-targets": (_heredoc_body('    "get-leaking-targets")', PLAIN), {}),
    "list-vtep-devices": (_heredoc_body("    list-vtep-devices)", PLAIN), {}),
    "list-external-peers": (_heredoc_body("    list-external-peers)", PLAIN), {}),
}
SHARED = {
    "bgp_profiles": "bgp_profiles:\n  OVERLAY: {}\n  EXIT:\n    fabric_exit: true\n    peer_groups: {External: {peer_type: external}}\n"
                    "    ipv4_unicast_af: {route_import: {from_vrf: [RED], route_map: LEAK_IN}}\n",
    "vlan_profiles": "vlan_profiles:\n  WEB:\n    vlans:\n      101: {description: web, l2vni: 10101}\n",
    "sw_port_profiles": "sw_port_profiles:\n  SERVER: {sw_port_mode: access, access_vlan: 101}\n",
}
HOST = """vtep: {state: true}
vlan_templates: [WEB]
interfaces:
  swp1: {sw_port_profile: SERVER}
  swp9: {ip: 192.0.2.1/31}
vrfs:
  RED:
    bgp:
      bgp_profile: EXIT
      peers:
        192.0.2.0:
          peer_group: External
          password: PASSWORD
policies:
  prefix_list:
    LEAK_IN:
      10: {match: 10.2.1.0/24, max_prefix_len: 32}
"""
VAULT = "!vault |\n            $ANSIBLE_VAULT;1.1;AES256\n            61626364"


class DeviceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.hosts = self.root / "inventory/host_vars"
        self.hosts.mkdir(parents=True)
        (self.root / "inventory/group_vars/all").mkdir(parents=True)
        (self.root / "inventory/inventory.ini").write_text("[leaf]\nleaf-01\n")
        for name, text in SHARED.items():
            (self.root / f"inventory/group_vars/all/{name}.yaml").write_text(text)

    def test_what_ansible_would_not_read_is_refused(self):
        empty, full = '{"bgp_asn": 65001}\n', '{"vrfs": {"OLD": {"l3vni": 104009}}, "vlan_templates": ["SPARE"], "bonds": {"bond9": {}}}\n'
        for (files, read, why), text in itertools.product(((["leaf-01/main.yml"], "leaf-01/", "leaf-01.yaml, which it does not read beside that"),
                                 (["leaf-01/main.yml", "leaf-01.yaml"], "leaf-01/", "leaf-01.yaml, which it does not read beside that"),
                                 (["leaf-01"], "leaf-01", "leaf-01.yaml, which it does not read beside that"),
                                 (["leaf-01.yml", "leaf-01.yaml"], "leaf-01.yml", "leaf-01.yaml, which it does not read beside that"),
                                 (["leaf-01.json"], "leaf-01.json", "leaf-01.yaml, which would hide them")), (empty, full)):
            for name in files:
                (self.hosts / name).parent.mkdir(exist_ok=True)
                (self.hosts / name).write_text(text)
            before = {path: path.read_text() for path in self.hosts.rglob("*") if path.is_file()}
            for action, (body, key, request) in WRITE.items():
                with self.subTest(action, files=files, text=text):
                    answer = run_action(body, request, self.root)
                    self.assertIs(answer["success"], False, answer)
                    if action != "create-bond" or "leaf-01.yaml" in files:      # that one needs a file to begin with
                        self.assertIn(f"Ansible reads the variables of leaf-01 from host_vars/{read}, and NFA would write to host_vars/{why}. "
                                      f"Add {key} there, in Fabric Editor", json.dumps(answer))
                    self.assertEqual({path: path.read_text() for path in self.hosts.rglob("*") if path.is_file()}, before)
            for name in files:
                (self.hosts / name).unlink()
            if (self.hosts / "leaf-01").is_dir():
                (self.hosts / "leaf-01").rmdir()

    def test_nothing_is_changed_or_deleted_where_ansible_does_not_look(self):
        """Beside the folder of a vault "DHCP relay saved" and "deleted" stood for a file that Ansible does not read."""
        (self.hosts / "leaf-01").mkdir()
        (self.hosts / "leaf-01/vault.yml").write_text("snmp_secret: x\n")
        text = ("evpn_mh: {sysmac: '44:38:39:ff:00:09', df_preference: 50000}\ndhcp_relay:\n  - {vrf: BLUE, interfaces: [vlan101], servers: [192.0.2.8], upstream: [vlan4001_l3]}\n"
                "bonds: {bond9: {bond_members: [swp5]}}\nvlan_templates: [WEB]\ninterfaces:\n  swp9:\n    subinterfaces: {100: {ip: 198.51.100.1/31}}\n"
                "vrfs:\n  RED: {bgp: {bgp_profile: EXIT, peers: {192.0.2.0: {peer_group: External}}}}\n")
        (self.hosts / "leaf-01.yaml").write_text(text)
        edit = {name: (body, key, {**request, "index": 0}) for name, (body, key, request) in WRITE.items() if name in ("save-evpn-mh", "save-dhcp-relay")}
        for action, (body, key, request) in {**edit, **DELETE}.items():
            with self.subTest(action):
                self.assertEqual(run_action(body, request, self.root), {"success": False, "error": (
                    "Ansible reads the variables of leaf-01 from host_vars/leaf-01/, and NFA would write to host_vars/leaf-01.yaml, which it does not read beside that. "
                    f"{'Remove' if action in DELETE else 'Add'} {key} there, in Fabric Editor. Nothing was changed")})
                self.assertEqual((self.hosts / "leaf-01.yaml").read_text(), text)
        (self.hosts / "leaf-01/vault.yml").unlink()
        (self.hosts / "leaf-01").rmdir()
        for action, (body, key, request) in {**edit, **DELETE}.items():
            with self.subTest(action, alone=True):
                self.assertTrue(run_action(body, request, self.root)["success"])

    def test_a_leak_for_a_device_whose_file_is_not_read(self):
        """"added to prefix-list LEAK_IN on 2 device(s)": one of them has a folder beside its file, and never got it."""
        add, remove = (_heredoc_body(f'    "{action}-subnet-leak")') for action in ("add", "remove"))
        (self.hosts / "leaf-01").mkdir()
        (self.hosts / "leaf-01/vault.yml").write_text("snmp_secret: x\n")
        files = [self.hosts / f"leaf-0{number}.yaml" for number in (1, 2)]
        for file in files:
            file.write_text(HOST)
        reads = "Ansible reads the variables of leaf-01 from host_vars/leaf-01/, and NFA would write to host_vars/leaf-01.yaml, which it does not read beside that. "
        new, old = ({"subnet": subnet, "route_map": "LEAK_IN"} for subnet in ("10.2.9.0/24", "10.2.1.0/24"))
        answer = run_action(add, new, self.root)
        self.assertEqual((answer["success"], answer["devices_updated"], answer["not_on"]),
                         (True, ["leaf-02"], f"Not leaked on leaf-01: {reads}Add subnet 10.2.9.0/24 there, in Fabric Editor."))
        self.assertTrue(answer["message"].endswith(". " + answer["not_on"]))
        self.assertEqual(["10.2.9.0/24" in file.read_text() for file in files], [False, True])
        answer = run_action(remove, old, self.root)
        self.assertEqual((answer["success"], answer["devices_updated"], answer["still_in"]),
                         (True, ["leaf-02"], f"Not removed on leaf-01: {reads}Remove subnet 10.2.1.0/24 there, in Fabric Editor."))
        self.assertEqual(["10.2.1.0/24" in file.read_text() for file in files], [True, False])
        # When it is the only one nothing is written
        files[1].unlink()
        self.assertEqual(run_action(add, new, self.root), {"success": False, "devices_updated": [], "error": f"Subnet 10.2.9.0/24 was not leaked. {reads}Add subnet 10.2.9.0/24 there, in Fabric Editor"})
        self.assertIn("Subnet 10.2.1.0/24 was not removed. Not removed on leaf-01: Ansible reads", run_action(remove, old, self.root)["message"])
        self.assertEqual(files[0].read_text(), HOST)

    def test_the_only_file_of_a_device_is_written(self):
        for name in ("leaf-01.yml", "leaf-01.yaml"):
            for action, (body, key, request) in WRITE.items():
                with self.subTest(action, file=name):
                    (self.hosts / name).write_text("bgp_asn: 65001\n")
                    self.assertTrue(run_action(body, request, self.root)["success"])
                    self.assertIn(f"\n{key}:", (self.hosts / name).read_text())
            (self.hosts / name).unlink()

    def test_an_encrypted_value_hides_nothing(self):
        file = self.hosts / "leaf-01.yaml"
        answers = []
        for password in ("open", VAULT):
            file.write_text(HOST.replace("PASSWORD", password))
            answers.append({action: run_action(body, request, self.root) for action, (body, request) in READ.items()})
        # the password of a peer group stands in the file of the BGP profiles
        (self.root / "inventory/group_vars/all/bgp_profiles.yaml").write_text(SHARED["bgp_profiles"].replace(
            "peer_type: external", 'peer_type: external, password: !vault "$ANSIBLE_VAULT;1.1;AES256"'))
        answers.append({action: run_action(body, request, self.root) for action, (body, request) in READ.items()})
        for action in READ:
            with self.subTest(action):
                self.assertTrue(answers[0][action]["success"])
                self.assertIn("RED" if "leak" in action else "leaf-01", json.dumps(answers[0][action]))
                self.assertEqual(answers[1][action], answers[0][action])
                self.assertEqual(answers[2][action], answers[0][action])
        shown = get_device(self.root, "leaf-01")
        self.assertEqual(shown["config"]["vrfs"]["RED"]["bgp"]["peers"]["192.0.2.0"]["password"], "(encrypted)")
        self.assertTrue(run_action(*[WRITE["create-bond"][n] for n in (0, 2)], self.root)["success"])
        self.assertIn(VAULT.splitlines()[1], file.read_text())       # a save leaves it as it is


if __name__ == "__main__":
    unittest.main()
