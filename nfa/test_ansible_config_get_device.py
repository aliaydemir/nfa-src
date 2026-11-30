#!/usr/bin/env python3
"""get-device in fabric-api.sh returns what the role renders for the host.

- vxlan_int_mapping is the effective mapping: a host-level vxlan_int replaces
  the group-level one as a whole, as Ansible resolves it.
- A host file with the .yml extension is read like the writers read it.
- When both <host>.yaml and <host>.yml exist, the .yaml is shown (the file
  the writers edit) and host_vars_warning says that Ansible loads the other.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "html" / "fabric-api.sh"
SCRIPT_TEXT = SCRIPT_PATH.read_text(encoding="utf-8")


def _function_heredoc_body(function_marker, opener="python3 << 'PYTHON'\n"):
    """Extract the quoted python heredoc of a bash function by its first line."""
    start = SCRIPT_TEXT.index("\n" + function_marker + "\n")
    open_pos = SCRIPT_TEXT.index(opener, start)
    body_start = open_pos + len(opener)
    body_end = SCRIPT_TEXT.index("\nPYTHON\n", body_start)
    return SCRIPT_TEXT[body_start:body_end]


GET_DEVICE_BODY = _function_heredoc_body("get_device() {")


def get_device(ansible_dir, hostname):
    """Exec the get_device heredoc with its environment set; return its JSON."""
    saved = {k: os.environ.get(k) for k in ("ANSIBLE_DIR", "DEVICE_HOSTNAME")}
    os.environ["ANSIBLE_DIR"] = str(ansible_dir)
    os.environ["DEVICE_HOSTNAME"] = hostname
    stdout = io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout):
            try:
                exec(compile(GET_DEVICE_BODY, str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
            except SystemExit:
                pass
    finally:
        for key, val in saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
    return json.loads(stdout.getvalue().strip().splitlines()[-1])


class GetDeviceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        inventory = self.ansible_dir / "inventory"
        self.host_vars = inventory / "host_vars"
        self.host_vars.mkdir(parents=True)
        (inventory / "group_vars" / "all").mkdir(parents=True)
        (inventory / "inventory.ini").write_text(
            "[leaf]\nleaf-01 ansible_host=192.0.2.11\nleaf-02\nleaf-03\nleaf-04\nleaf-05\n", encoding="utf-8")
        (inventory / "group_vars" / "all" / "vlan_profiles.yaml").write_text(textwrap.dedent("""\
            vxlan_int:
              RED: 4001
              BLUE: 4002
            vlan_profiles: {}
        """), encoding="utf-8")

    def _host(self, filename, text):
        (self.host_vars / filename).write_text(textwrap.dedent(text), encoding="utf-8")

    # --- vxlan_int ----------------------------------------------------------
    def test_host_level_vxlan_int_replaces_the_group_mapping(self):
        self._host("leaf-01.yaml", """\
            lo_ip: 10.0.0.1/32
            vxlan_int:
              RED: 4011
        """)
        data = get_device(self.ansible_dir, "leaf-01")
        self.assertTrue(data["success"], data)
        self.assertEqual(data["vxlan_int_mapping"], {"RED": "4011"})

    def test_host_without_vxlan_int_gets_the_group_mapping(self):
        self._host("leaf-02.yaml", "lo_ip: 10.0.0.2/32\n")
        self.assertEqual(get_device(self.ansible_dir, "leaf-02")["vxlan_int_mapping"],
                         {"RED": "4001", "BLUE": "4002"})

    def test_null_host_vxlan_int_hides_the_group_mapping(self):
        self._host("leaf-02.yaml", "lo_ip: 10.0.0.2/32\nvxlan_int:\n")
        self.assertEqual(get_device(self.ansible_dir, "leaf-02")["vxlan_int_mapping"], {})

    # --- host file extension -------------------------------------------------
    def test_yml_host_file_is_read(self):
        self._host("leaf-02.yml", "lo_ip: 10.0.0.2/32\n")
        data = get_device(self.ansible_dir, "leaf-02")
        self.assertTrue(data["success"], data)
        self.assertEqual(data["config"]["lo_ip"], "10.0.0.2/32")
        self.assertIsNone(data["host_vars_warning"])

    def test_yaml_host_file_has_no_warning(self):
        self._host("leaf-04.yaml", "lo_ip: 10.0.0.4/32\n")
        data = get_device(self.ansible_dir, "leaf-04")
        self.assertEqual(data["config"]["lo_ip"], "10.0.0.4/32")
        self.assertIn("host_vars_warning", data)
        self.assertIsNone(data["host_vars_warning"])

    def test_both_extensions_show_the_yaml_and_warn(self):
        self._host("leaf-03.yaml", "lo_ip: 10.0.0.3/32\n")
        self._host("leaf-03.yml", "lo_ip: 10.0.0.99/32\n")
        data = get_device(self.ansible_dir, "leaf-03")
        self.assertEqual(data["config"]["lo_ip"], "10.0.0.3/32")
        self.assertEqual(data["host_vars_warning"], (
            "leaf-03 has two host_vars files: leaf-03.yaml and leaf-03.yml. Ansible loads only leaf-03.yml; "
            "NFA shows and edits leaf-03.yaml, so this page and any change made here do not reach the generated "
            "config. Merge them into one file and delete the other."))

    def test_host_vars_directory_next_to_the_file_is_named(self):
        # Ansible stops at host_vars/<host> and never loads <host>.yaml
        self._host("leaf-06.yaml", "lo_ip: 10.0.0.6/32\n")
        (self.ansible_dir / "inventory" / "host_vars" / "leaf-06").mkdir()
        self._host("leaf-06/main.yaml", "lo_ip: 10.0.0.66/32\n")
        data = get_device(self.ansible_dir, "leaf-06")
        self.assertTrue(data["success"], data)
        self.assertEqual(data["config"]["lo_ip"], "10.0.0.6/32")
        self.assertEqual(data["host_vars_warning"], (
            "leaf-06 has host_vars/leaf-06/ next to leaf-06.yaml. Ansible loads only host_vars/leaf-06/; "
            "NFA shows and edits leaf-06.yaml, so this page and any change made here do not reach the generated "
            "config. Merge them into one and delete the other."))

    def test_host_vars_file_without_extension_outranks_both_files(self):
        self._host("leaf-07", "lo_ip: 10.0.0.77/32\n")
        self._host("leaf-07.yaml", "lo_ip: 10.0.0.7/32\n")
        self._host("leaf-07.yml", "lo_ip: 10.0.0.70/32\n")
        data = get_device(self.ansible_dir, "leaf-07")
        self.assertEqual(data["config"]["lo_ip"], "10.0.0.7/32")
        self.assertTrue(data["host_vars_warning"].startswith(
            "leaf-07 has host_vars/leaf-07 next to leaf-07.yaml. Ansible loads only host_vars/leaf-07;"),
            data["host_vars_warning"])

    def test_host_vars_directory_alone_is_named(self):
        (self.ansible_dir / "inventory" / "host_vars" / "leaf-08").mkdir()
        self._host("leaf-08/main.yaml", "lo_ip: 10.0.0.8/32\n")
        data = get_device(self.ansible_dir, "leaf-08")
        self.assertTrue(data["success"], data)
        self.assertEqual(data["config"], {})
        self.assertEqual(data["host_vars_warning"], (
            "leaf-08 keeps its variables in host_vars/leaf-08/, which NFA does not read. What this page shows "
            "is not what Ansible loads, and a change made here would be written to leaf-08.yaml, which Ansible "
            "ignores next to host_vars/leaf-08/."))

    def test_host_without_host_vars_still_succeeds_with_empty_config(self):
        data = get_device(self.ansible_dir, "leaf-05")
        self.assertTrue(data["success"], data)
        self.assertEqual(data["config"], {})
        self.assertIsNone(data["host_vars_warning"])
        self.assertEqual(data["device_info"], {"hostname": "leaf-05", "group": "leaf", "ip": None})
        for key in ("port_profiles", "vlan_to_vrf", "vlan_profiles", "vxlan_int_mapping"):
            self.assertIn(key, data)


if __name__ == "__main__":
    unittest.main()
