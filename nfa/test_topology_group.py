#!/usr/bin/env python3
"""The optional "group" of a topology_config.yaml category (Topology v2)."""

import sys
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(SCRIPT_DIR.parent / "html"))

import backup_import
import generate_topology
import generate_topology_full
import setup_safety

CONFIG = {
    "device_categories": [
        {"pattern": "^pod1-", "layer": 3, "icon": "switch", "group": "Frontend/Pod 1"},
        {"pattern": "sspine", "layer": 1, "icon": "switch", "group": " Frontend "},
        {"pattern": "spine", "layer": 2, "icon": "switch"},
    ],
    "default": {"layer": 9, "icon": "server"},
}
YAML = """topology: minimal
device_categories:
  - pattern: "^pod1-"
    layer: 3
    icon: "switch"
    group: %s
default:
  layer: 9
  icon: "server"
"""


class DeviceGroupTests(unittest.TestCase):
    def test_the_first_matching_category_decides(self):
        for module in (generate_topology, generate_topology_full):
            with self.subTest(module=module.__name__):
                self.assertEqual(module.device_group("POD1-leaf-01", CONFIG), "Frontend/Pod 1")
                self.assertEqual(module.device_group("sspine-01", CONFIG), "Frontend")
                # A category without a group, and a device no category matches.
                self.assertEqual(module.device_group("spine-01", CONFIG), "")
                self.assertEqual(module.device_group("server-7", CONFIG), "")
                # Layer and icon are unchanged by the new key.
                self.assertEqual(module.categorize_device("pod1-leaf-01", CONFIG), (3, "switch"))

    def test_capital_letters_make_no_difference(self):
        # Switches named DC1-SPINE-01 get a rule written the same way; it
        # matched nothing and the map drew every switch as a server.
        for pattern in ("SPINE", "Spine", "^DC1-", r"^DC1-SPINE-\d+$", "SPINE("):
            config = {"device_categories": [{"pattern": pattern, "layer": 3, "icon": "switch", "group": "Frontend"}],
                      "default": {"layer": 9, "icon": "server"}}
            for module in (generate_topology, generate_topology_full):
                for name in ("DC1-SPINE-01", "dc1-spine-01") if pattern != "SPINE(" else ("dc1-Spine(1)",):
                    with self.subTest(module=module.__name__, pattern=pattern, name=name):
                        self.assertEqual(module.categorize_device(name, config), (3, "switch"))
                        self.assertEqual(module.device_group(name, config), "Frontend")

    def test_both_generators_tag_the_node_they_build(self):
        for name in ("generate_topology.py", "generate_topology_full.py"):
            source = (SCRIPT_DIR / name).read_text(encoding="utf-8")
            with self.subTest(generator=name):
                self.assertEqual(source.count("_group = device_group("), source.count('["staggerRow"] = _srow'))
                self.assertIn('["group"] = _group', source)


class GroupValidationTests(unittest.TestCase):
    def validators(self):
        yield "setup", setup_safety.validate_topology_config, setup_safety.SetupSafetyError
        yield ("import", lambda text: backup_import._validate_topology_config(
            backup_import._load_yaml_mapping(text, "topology_config.yaml")), backup_import.BackupImportError)

    def test_a_short_text_group_is_accepted(self):
        for label, validate, _error in self.validators():
            with self.subTest(validator=label):
                validate(YAML % '"Frontend/Pod 1"')
                validate(YAML.replace("    group: %s\n", ""))

    def test_other_values_are_refused(self):
        for label, validate, error in self.validators():
            for value in ("7", "[a, b]", '""', '"%s"' % ("x" * 65)):
                with self.subTest(validator=label, value=value[:12]):
                    with self.assertRaises(error):
                        validate(YAML % value)


if __name__ == "__main__":
    unittest.main()
