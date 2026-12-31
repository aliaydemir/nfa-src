#!/usr/bin/env python3
"""An inventory that Ansible reads is read by every page of NFA.

A comment behind a section header, "[leafs]  # hall 2", left NFA without the groups of the
devices: the SVI that the DHCP relay of the group uses could be taken off. A comment that is
not UTF-8, from an editor that saves in Windows-1254, closed Fabric Config: "Cannot expand
Ansible inventory: 'utf-8' codec can't decode byte".
"""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fabric_inventory  # noqa: E402
import fabric_scan  # noqa: E402
import test_ansible_config_interface_edit as cases  # noqa: E402
import test_console_probe as console  # noqa: E402
import test_fabric_api_integrity as functions  # noqa: E402

LEAFS = "leaf01 ansible_host=192.0.2.11\nleaf02 ansible_host=192.0.2.12\n"
SPINES = "\n[spines]\nspine01 ansible_host=192.0.2.1\n[dc:children]\nleafs\nspines\n"
NOTATIONS = {
    "plain": "[leafs]\n" + LEAFS + SPINES,
    "a comment behind the header": "[leafs]   # hall 2\n" + LEAFS + SPINES.replace("[dc:children]", "[dc:children] # both"),
    "a comment glued to the host": "[leafs]\n" + LEAFS.replace("leaf02 ansible_host=192.0.2.12", "leaf02# ansible_host=192.0.2.99") + SPINES,
    "a host in quotes": "[leafs]\n" + LEAFS.replace("leaf02", '"leaf02"') + SPINES,
    "a comment in Windows-1254": b"# Salon \xddki\n[leafs]\n" + (LEAFS + SPINES).encode(),
    "the same behind a host": b"[leafs]\n" + LEAFS.encode().replace(b".11\n", b".11  # \xddstanbul\n") + SPINES.encode(),
}


class InventoryNotationsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inventory = self.root / "inventory"
        (self.inventory / "host_vars").mkdir(parents=True)
        (self.inventory / "host_vars/leaf01.yaml").write_text("vtep: {state: true}\n")

    def each(self, check):
        for title, text in NOTATIONS.items():
            with self.subTest(title):
                (self.inventory / "inventory.ini").write_bytes(text if isinstance(text, bytes) else text.encode())
                check(title)

    def test_the_groups_of_a_device(self):
        def check(_title):
            names = {}
            exec(functions._bash_single_quoted_var("NFA_REF_SCAN_DEF"), names)
            for host, group in (("leaf01", "leafs"), ("leaf02", "leafs"), ("spine01", "spines")):
                self.assertEqual(set(names["_inventory_host_groups"](str(self.inventory), host)), {group, "dc", "all"})
            self.assertEqual(names["_inventory_host_names"](str(self.inventory), []), {"leaf01", "leaf02", "spine01"})
            self.assertLessEqual({"leafs", "spines", "dc"}, names["_inventory_group_names"](str(self.inventory), _include_commented=True))
        self.each(check)

    def test_a_range(self):
        for text in ("[leafs]\nleaf[01:02]# hall 2\n", '[leafs] # hall 2\n"leaf[01:02]"\n', "[leafs]\nleaf[01:02]:2222   # hall 2\n"):
            with self.subTest(text):
                (self.inventory / "inventory.ini").write_text(text)
                names = {}
                exec(functions._bash_single_quoted_var("NFA_REF_SCAN_DEF"), names)
                self.assertEqual(set(names["_inventory_host_groups"](str(self.inventory), "leaf02")), {"leafs", "all"})
                self.assertIsNone(names["_inventory_host_groups"](str(self.inventory), "leaf03"))

    def test_the_lists_of_the_pages(self):
        def check(title):
            glued = title == "a comment glued to the host"
            groups, parents = fabric_inventory.read_inventory(self.inventory / "inventory.ini")
            self.assertEqual(groups, {"leafs": {"leaf01": "192.0.2.11", "leaf02": None if glued else "192.0.2.12"}, "spines": {"spine01": "192.0.2.1"}})
            self.assertEqual(parents, {"leafs": ["dc"], "spines": ["dc"]})
            self.assertEqual(fabric_scan.inventory_hosts(self.inventory), {"leaf01", "leaf02", "spine01"})
            vteps = cases.run_action(cases._heredoc_body("    list-vtep-devices)", "python3 << 'PYTHON'\n"), {}, self.root)
            self.assertEqual(vteps["devices"], [{"hostname": "leaf01", "ip": "192.0.2.11"}])
        self.each(check)

    def test_a_console_of_every_device(self):
        nfa, sessions = self.root / "nfa", self.root / "sessions"
        nfa.mkdir()
        sessions.mkdir()
        module = console.load_console_module(sessions, nfa)
        with mock.patch.object(module, "_ansible_inventory_path", lambda: str(self.inventory / "inventory.ini")):
            self.each(lambda _title: self.assertLessEqual({"leaf01", "spine01"}, set(module._load_ansible_devices())))

    def test_a_device_nobody_knows(self):
        def check(_title):
            names = {}
            exec(functions._bash_single_quoted_var("NFA_VALIDATORS_DEF") + "\n" + functions._bash_single_quoted_var("NFA_REF_SCAN_DEF"), names)
            self.assertEqual(names["_v_unknown_devices"](["leaf01", "leaf02", "spine01", "leaf09"]), ["leaf09"])
        with mock.patch.dict(os.environ, ANSIBLE_DIR=str(self.root)):
            self.each(check)


if __name__ == "__main__":
    unittest.main()
