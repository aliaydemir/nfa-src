#!/usr/bin/env python3
"""The names the alias editors take for real: the inventory and the last LLDP scan."""

import json
import os
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = (ROOT / "html" / "setup-api.sh").read_text(encoding="utf-8")


class KnownNamesTests(unittest.TestCase):
    def names(self, scan, inventory):
        space = {"json": json, "os": os, "load_devices": lambda path: inventory}
        exec(re.search(r"^def known_names\(devices_yaml\):\n(?:    .*\n|\n)+", API, re.M)[0], space)
        with tempfile.TemporaryDirectory() as folder:
            if scan is not None:
                (Path(folder) / "lldp-results").mkdir()
                (Path(folder) / "lldp-results" / "lldp_neighbors.json").write_text(
                    scan if isinstance(scan, str) else json.dumps(scan))
            return space["known_names"](os.path.join(folder, "devices.yaml"))

    def test_the_inventory_and_both_ends_of_every_cable(self):
        scan = {"ports": {"leaf-01": {"swp1": {"oper": "UP"}, "swp2": {}}},
                "neighbors": {"leaf-01": {"swp1": {"device": "gpu-7", "port": "enP1"}}}}
        self.assertEqual(self.names(scan, ([{"hostname": "leaf-01"}, {"hostname": "leaf-02"}], None)),
                         {"devices": ["gpu-7", "leaf-01", "leaf-02"], "interfaces": ["enP1", "swp1", "swp2"]})

    def test_before_the_first_scan_and_without_an_inventory(self):
        for scan in (None, "{", {}, {"ports": [], "neighbors": None}):
            self.assertEqual(self.names(scan, ([{"hostname": "leaf-01"}], None)), {"devices": ["leaf-01"], "interfaces": []})
        self.assertEqual(self.names(None, (None, "no inventory")), {"devices": [], "interfaces": []})

    def test_the_editors_get_them_with_the_aliases(self):
        answer = API[API.index("if action == 'get-aliases':"):API.index("if action == 'set-aliases':")]
        self.assertIn("'known': known_names(devices_yaml)", answer)


if __name__ == "__main__":
    unittest.main()
