#!/usr/bin/env python3
"""The maps draw what the plan has a cable for, and name what they do not draw.

A server that stands in topology.dot and not under endpoint_hosts was on no map: its cable went
missing, LLDP Results said "Fail", and the map called the switch well. And a switch that somebody
plugged into a free port stood on no page at all.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))

import topology_changes  # noqa: E402

PLAN = ('graph { "leaf-a":"swp1" -- "leaf-b":"swp1"; "leaf-a":"swp2" -- "srv-1":"eth1"; "leaf-b":"swp2" -- "srv-2":"eth1";'
        ' "leaf-b":"eth0" -- "oob-9":"swp9"; }\n')


def capture(ports, *neighbors):
    said = "".join(f"{'-' * 79}\nInterface: {port}, via: LLDP\n  Chassis:\n    ChassisID:    mac 02:00:00:00:00:09\n" + (f"    SysName:      {name}\n" if name else "")
                   + f"  Port:\n    PortID:       ifname {its}\n" for port, name, its in neighbors)
    return f"LLDP neighbors:\n{said}\n===PORT_STATUS_START===\n" + "".join(f"{port} {state}\n" for port, state in ports.items()) + "===PORT_STATUS_END===\n"


class TheMapTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "lldp").mkdir()
        (self.root / "devices.yaml").write_text("devices: {192.0.2.1: leaf-a, 192.0.2.2: leaf-b}\n")
        (self.root / "topology.dot").write_text(PLAN)
        (self.root / "assets.ini").write_text("")

    def draw(self, generator, a=(), b=(), down=()):
        up = {port: "DOWN" if port in down else "UP" for port in ("swp1", "swp2", "swp9", "swp10")}
        both = ("swp1", "leaf-b", "swp1"), ("swp1", "leaf-a", "swp1")
        (self.root / "lldp/leaf-a_lldp_result.ini").write_text(capture(up, both[0], ("eth0", "office-switch", "Gi1/0/7"), *a))
        (self.root / "lldp/leaf-b_lldp_result.ini").write_text(capture({port: "UP" for port in up}, both[1], *b))
        result = subprocess.run([sys.executable, str(SOURCE / generator), "lldp", "topology.js"], cwd=self.root,
                                env=dict(os.environ, PYTHONPATH=str(SOURCE)), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        graph = json.loads((self.root / "topology.js").read_text().split(" = ", 1)[1].rstrip(";"))
        cables = {tuple(sorted((link["srcDevice"], link["tgtDevice"]))): link["is_missing"] for link in graph["links"]}
        return [node["name"] for node in graph["nodes"]], cables, graph["notOnMap"]

    def test_a_server_of_the_plan_and_a_stranger(self):
        for generator in ("generate_topology.py", "generate_topology_full.py"):
            with self.subTest(generator):
                names, cables, strangers = self.draw(
                    generator, a=[("swp2", "srv-1", "eth1"), ("swp9", "visitor one", "Ethernet 1/1"), ("swp10", "visitor-3", "eth1")], b=[("swp10", "visitor-2", "eth0"), ("swp9", "", "eth1")])
                seen = generator.endswith("_full.py")
                # The other switch of a management cable is none: these cables are not compared
                self.assertEqual([name for name in names if not name.startswith("visitor")], ["leaf-a", "leaf-b", "srv-1", "srv-2"])
                self.assertEqual({pair: state for pair, state in cables.items() if "srv" in pair[1]}, {("leaf-a", "srv-1"): "no", ("leaf-b", "srv-2"): "no_lldp"})
                # A name of two words is no name for the plan or the maps, and is what somebody looks for
                # The full map draws one that speaks from another port than its eth0
                self.assertEqual(strangers, ["leaf-a\tswp9\tvisitor one\tEthernet1/1", *["leaf-a\tswp10\tvisitor-3\teth1"] * (not seen),
                                             "leaf-b\tswp9\t02:00:00:00:00:09\teth1", "leaf-b\tswp10\tvisitor-2\teth0"])
                self.assertEqual("visitor-3" in names, seen)
        self.assertNotIn("office-switch", str(strangers))

    def test_the_cable_of_a_planned_server(self):
        names, cables, _strangers = self.draw("generate_topology.py", down=("swp2",))
        self.assertEqual(cables["leaf-a", "srv-1"], "yes")
        # Another server in its place, and the management controller of the right one on the same port
        names, cables, strangers = self.draw("generate_topology.py", a=[("swp2", "srv-7", "eth1")])
        self.assertEqual((cables["leaf-a", "srv-1"], strangers), ("yes", ["leaf-a\tswp2\tsrv-7\teth1"]))
        names, cables, strangers = self.draw("generate_topology.py", a=[("swp2", "srv-1", "eth1"), ("swp2", "srv-1-bmc", "eth0")])
        self.assertEqual(strangers, [])

    def test_the_servers_that_an_update_adds_are_no_change_of_the_network(self):
        now = int(time.time())
        node = lambda name, managed: {"name": name, "managed": managed}
        link = lambda a, b: {"srcDevice": a, "srcIfName": "swp2", "tgtDevice": b, "tgtIfName": "eth0", "is_missing": "no", "srcPortStatus": "UP", "tgtPortStatus": "UP"}
        before = {"nodes": [node("leaf-a", True)], "links": [], "generatedEpoch": now - 600}
        after = {"nodes": [node("leaf-a", True), node("leaf-b", True), node("srv-1", False)], "links": [link("leaf-a", "srv-1")], "notOnMap": []}
        told = lambda first: [event.get("device") or event["b"] for event in topology_changes.history(first, now - 600, after, now)["events"]]
        self.assertEqual(told(before), ["leaf-b"])
        self.assertEqual(told({**before, "notOnMap": []}), ["leaf-b", "srv-1", "srv-1"])


if __name__ == "__main__":
    unittest.main()
