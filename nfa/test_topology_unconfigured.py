#!/usr/bin/env python3
"""What the topology generators tell Topology v2 when no rule, or no
configuration file at all, classifies a device."""

import sys
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import generate_topology
import generate_topology_full

CONFIG = {
    "device_categories": [{"pattern": "tor", "layer": 3, "icon": "switch"}],
    "special_rules": [{"pattern": "^gpu", "type": "stagger", "layer": 25, "icon": "server"}],
    "default": {"layer": 30, "icon": "host"},
}


class UnconfiguredTopologyTests(unittest.TestCase):
    def test_a_missing_file_is_marked_and_a_real_one_is_not(self):
        for module in (generate_topology, generate_topology_full):
            with self.subTest(module=module.__name__):
                missing = module.load_topology_config(str(SCRIPT_DIR / "no-such-topology-config.yaml"))
                self.assertIs(missing.get("builtin"), True)
                packaged = module.load_topology_config(str(SCRIPT_DIR / "topology_config.yaml"))
                self.assertNotIn("builtin", packaged)

    def test_only_a_rule_counts_as_classified(self):
        for module in (generate_topology, generate_topology_full):
            with self.subTest(module=module.__name__):
                self.assertTrue(module.category_matched("oobm-tor-01", CONFIG))
                self.assertTrue(module.category_matched("gpu-srv-01", CONFIG))      # a special rule
                self.assertFalse(module.category_matched("mystery-7", CONFIG))
                # Asking does not change how the device is classified.
                self.assertEqual(module.categorize_device("mystery-7", CONFIG), (30, "host"))

    def test_nodes_carry_what_the_page_needs(self):
        for name in ("generate_topology.py", "generate_topology_full.py"):
            source = (SCRIPT_DIR / name).read_text(encoding="utf-8")
            with self.subTest(generator=name):
                # Devices of the inventory first, discovered neighbours second.
                self.assertLess(source.index('["managed"] = True'), source.index('["managed"] = False'))
                self.assertEqual(source.count('["matched"] = category_matched('), 2)
                self.assertIn('topology_data["layerSource"] = "builtin" if topology_config.get("builtin") else "config"',
                              source)


if __name__ == "__main__":
    unittest.main()
