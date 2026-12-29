#!/usr/bin/env python3
"""The rules a new installation comes with put switches of any usual name into rows.

They knew the names of one fabric only: elsewhere "gpu-leaf-01" was drawn as
a server, and "spine-01" stood below the servers.
"""

import sys
import unittest
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import generate_topology  # noqa: E402
import generate_topology_full  # noqa: E402

RULES = yaml.safe_load((SCRIPT_DIR / "topology_config.yaml").read_text(encoding="utf-8"))


class ShippedRulesTests(unittest.TestCase):
    def rows(self, *names):
        return [generate_topology.categorize_device(name, RULES) for name in names]

    def test_the_usual_names(self):
        for row, names in {
            (13, "switch"): ("superspine-01", "super-spine-2", "dc1-sspine-1", "core-01", "dc1-core2", "CORE"),
            (14, "switch"): ("spine-01", "dc2-spine12", "gpu-spine-03", "Spine1"),
            (15, "switch"): ("leaf-01", "gpu-leaf-01", "storage-leaf-2", "dc1-leaf07", "tor-3", "r12-tor1", "access-1", "TOR1"),
        }.items():
            self.assertEqual(self.rows(*names), [row] * len(names), names)

    def test_the_rules_with_a_full_name_still_come_first(self):
        self.assertEqual(self.rows("oobm-leaf-01", "oobm-spine-01", "oobm-tor-1", "border-leaf-01", "ns-sspine-01", "ns-spine-01",
                                   "ns-leaf-01", "ew-p1-spine-01", "ew-p2-leaf-07"),
                         [(1, "switch"), (2, "switch"), (3, "switch"), (12, "router"), (13, "switch"), (14, "switch"),
                          (15, "switch"), (21, "switch"), (23, "switch")])

    def test_a_server_with_such_a_word_in_its_name_is_no_switch(self):
        for generator in (generate_topology, generate_topology_full):
            rules = generator.endpoint_config(RULES)
            for name in ("core-db1", "srv-core-01", "access-server-1", "esx-leaf-2"):
                self.assertEqual(generator.categorize_device(name, rules), (30, "host"), name)
            self.assertEqual(generator.categorize_device("core-fw-01", rules), (11, "firewall"))
            self.assertEqual(generator.categorize_device("core-01", RULES), (13, "switch"))

    def test_servers_stay_servers(self):
        self.assertEqual(self.rows("ns-cpu-01", "ns-storage-02", "ew-gpu-12"), [(17, "host"), (17, "host"), (25, "server")])
        for name in ("monitor-01", "director-2", "collector1", "score-1", "encore", "storage01", "hgx-01", "esx-7"):
            self.assertNotEqual(self.rows(name)[0][1], "switch", name)


if __name__ == "__main__":
    unittest.main()
