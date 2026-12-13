"""Exercise both generators with actual capture and inventory formats."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_topology_no_lldp import GENERATORS, SOURCE, capture, neighbor


class WiringTests(unittest.TestCase):
    def graphs(self, captures, design=(), hosts=(), extra_files=None, config=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "lldp-results"
            directory.mkdir()
            for name, text in captures.items():
                (directory / f"{name}_lldp_result.ini").write_text(text)
            for name, text in (extra_files or {}).items():
                (directory / name).write_text(text)
            (root / "assets.ini").write_text("# inventory\n" + "".join(
                f"{name} 192.0.2.1 - - switch v1\n" for name in captures))
            (root / "devices.yaml").write_text(json.dumps({"endpoint_hosts": hosts}))
            (root / "topology.dot").write_text("graph {\n" + "".join(
                f'"{a}":"swp1" -- "{b}":"{port}";\n' for a, b, port in design) + "}\n")
            if config is not None:
                (root / "topology_config.yaml").write_text(json.dumps(config))
            output = root / "topology.js"
            for generator in GENERATORS:
                result = subprocess.run([sys.executable, str(SOURCE / generator), str(directory),
                                         str(output)], cwd=root, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                doc = json.loads(output.read_text().split(" = ", 1)[1].rstrip(";"))
                yield generator, {n["name"]: n for n in doc["nodes"]}, doc["links"]

    def test_unavailable_collection_preserves_switch_role(self):
        missing = capture("UNKNOWN", marker="__NFA_LLDP_UNAVAILABLE__")
        devices = {"ew-p1-leaf-01": missing, "clos-07": missing, "oob-fw-1": missing,
                   "ew-p1-spine-01": capture("UP", neighbor("ew-p1-leaf-01"))}
        for generator, nodes, _ in self.graphs(devices):
            with self.subTest(generator=generator):
                self.assertEqual(nodes["ew-p1-leaf-01"]["icon"], "switch")
                self.assertFalse(nodes["clos-07"]["matched"])
                self.assertEqual({n for n in nodes if nodes[n].get("unreachable")},
                                 {"ew-p1-leaf-01", "clos-07"})

    def test_exact_and_wildcard_hosts_are_unmanaged_unless_in_inventory(self):
        devices = {"leaf-a": capture("UP", neighbor("gpu-srv-01", "eth1")),
                   "leaf-b": capture("UP", neighbor("gpu-srv-01", "eth2"))}
        design = [("leaf-a", "gpu-srv-01", "eth1"), ("leaf-b", "gpu-srv-01", "eth2")]
        files = {"lldp_results.ini": "swp1 OK gpu-srv-01 eth1 gpu-srv-01 eth1 UP\n"}
        for entry in ("gpu-srv-01", "gpu-srv-*"):
            hosts = [entry, "gpu-idle", "LEAF-A"]
            for generator, nodes, links in self.graphs(devices, design, hosts, files):
                with self.subTest(generator=generator, entry=entry):
                    self.assertEqual(set(nodes), {*devices, "gpu-srv-01", "gpu-idle"})
                    self.assertEqual({n for n in nodes if nodes[n]["managed"]}, set(devices))
                    self.assertEqual(nodes["gpu-srv-01"]["icon"], "server")
                    self.assertFalse(any(n.get("unreachable") for n in nodes.values()))
                    self.assertEqual([e["is_missing"] for e in links], ["no", "no"])

    def test_directed_conflict_is_not_a_confirmed_cable(self):
        for other, remote, expected in [("leaf-c", "swp1", "yes"), ("leaf-a", "swp2", "yes"),
                                        ("LEAF-A.example.net", "swp1", "no")]:
            devices = {"leaf-a": capture("UP", neighbor("leaf-b")),
                       "leaf-b": capture("UP", neighbor(other, remote)),
                       "leaf-c": capture("UP", neighbor("leaf-b"))}
            for generator, _, links in self.graphs(devices, [("leaf-a", "leaf-b", "swp1")]):
                with self.subTest(generator=generator, peer=other, port=remote):
                    states = {frozenset(((e["srcDevice"], e["srcIfName"]),
                                        (e["tgtDevice"], e["tgtIfName"]))): e["is_missing"] for e in links}
                    self.assertEqual(states[frozenset([("leaf-a", "swp1"), ("leaf-b", "swp1")])], expected)
                    if other == "leaf-c":
                        self.assertEqual(states[frozenset([("leaf-b", "swp1"), ("leaf-c", "swp1")])], "fail")

    def test_unexpected_stale_peer_cannot_displace_the_real_link(self):
        devices = {"leaf-a": capture("UP", neighbor("leaf-b")),
                   "leaf-b": capture("UP", neighbor("leaf-c")),
                   "leaf-c": capture("UP", neighbor("leaf-b"))}
        for generator, _, links in self.graphs(devices, [("leaf-b", "leaf-c", "swp1")]):
            with self.subTest(generator=generator):
                stale, = [link for link in links if link["is_missing"] == "fail"]
                self.assertTrue(stale["conflict"])
                real, = [link for link in links if link["is_missing"] == "no"]
                self.assertNotIn("conflict", real)

    def test_explicit_unknown_endpoint_is_not_an_unreachable_switch(self):
        config = {"device_categories": [{"pattern": "^ups-", "icon": "unknown", "layer": 5}]}
        for generator, nodes, _ in self.graphs({"ups-01": capture("UNKNOWN", marker="__NFA_LLDP_UNAVAILABLE__")},
                                               config=config):
            with self.subTest(generator=generator):
                self.assertTrue(nodes["ups-01"]["matched"])
                self.assertFalse(nodes["ups-01"].get("unreachable"))

    def test_fractional_gigabit_speed_survives_serialization(self):
        def data(peer, mbps):
            return (capture("UP", neighbor(peer)) +
                    f"===PORT_SPEED_START===\nswp1 {mbps}\n===PORT_SPEED_END===\n")
        devices = {"leaf-a": data("leaf-b", 2500), "leaf-b": data("leaf-a", 100000)}
        for generator, _, links in self.graphs(devices, [("leaf-a", "leaf-b", "swp1")]):
            with self.subTest(generator=generator):
                link, = links
                self.assertEqual({link[side + "Device"]: link[side + "PortSpeed"]
                                  for side in ("src", "tgt")},
                                 {"leaf-a": "2500Mbps", "leaf-b": "100Gbps"})
