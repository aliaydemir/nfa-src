"""Exercise both generators with actual capture and inventory formats."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_topology_no_lldp import GENERATORS, SOURCE, capture, neighbor


class WiringTests(unittest.TestCase):
    def graphs(self, captures, design=(), hosts=(), extra_files=None, config=None, inventory=None, assets=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "lldp-results"
            directory.mkdir()
            for name, text in captures.items():
                (directory / f"{name}_lldp_result.ini").write_bytes(text if isinstance(text, bytes) else text.encode())
            for name, text in (extra_files or {}).items():
                (directory / name).write_text(text)
            (root / "assets.ini").write_text("# inventory\n" + "".join(
                f"{name} 192.0.2.1 - - switch v1\n" for name in (captures if assets is None else assets)))
            config_data = {"endpoint_hosts": hosts}
            if inventory is not None:
                config_data["devices"] = inventory
            (root / "devices.yaml").write_text(json.dumps(config_data))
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

    def test_distinct_domains_are_not_collapsed_on_a_short_named_port(self):
        east, west = "leaf-b.east.example", "leaf-b.west.example"
        for first, second in [(east, east), (east, west), (west, east)]:
            peers = neighbor(first) + "-" * 45 + "\n" + neighbor(second)
            data = {"a": capture("UP", peers), "leaf-b": capture("UP", neighbor("a"))}
            for generator, _, links in self.graphs(data, [("a", "leaf-b", "swp1")]):
                with self.subTest(generator=generator, first=first, second=second):
                    planned = [l for l in links if "leaf-b" in (l["srcDevice"], l["tgtDevice"])]
                    self.assertEqual([l["is_missing"] for l in planned],
                                     ["no" if first == second else "yes"])

    def test_a_second_agent_of_a_server_does_not_split_its_node(self):
        firmware = "Interface: swp1, via: LLDP\n  PortID: mac 02:00:00:00:00:01\n"
        bmc = "Interface: swp1, via: LLDP\n  SysName: gpu-01.mgmt.example\n  PortID: mac 02:00:00:00:00:02\n"
        data = {"leaf": capture("UP", neighbor("gpu-01.prod.example", "eth1") + "-" * 45 + "\n" + firmware),
                "oob": capture("UP", bmc)}
        for generator, nodes, links in self.graphs(data, [("leaf", "gpu-01", "eth1")], ["gpu-01"]):
            with self.subTest(generator=generator):
                self.assertEqual([n for n in nodes if n.startswith("gpu")], ["gpu-01"])
                self.assertEqual([(l["is_missing"], l.get("conflict")) for l in links], [("no", None)])

    def test_endpoint_site_pins_short_plan_name(self):
        east, west = "gpu-01.east.example", "gpu-01.west.example"
        data = {"a": capture("UP", neighbor(west, "eth1"))}
        for generator, nodes, links in self.graphs(data, [("a", "gpu-01", "eth1")], [east]):
            with self.subTest(generator=generator):
                self.assertIn(east, nodes)
                self.assertNotIn("gpu-01", nodes)
                self.assertNotIn("no", [l["is_missing"] for l in links])
                self.assertIn("yes", [l["is_missing"] for l in links])

    def test_management_advertisement_does_not_dispute_the_data_peer(self):
        peers = neighbor("b") + "-" * 45 + "\n" + neighbor("aux", "eth0")
        data = {"a": capture("UP", peers), "b": capture("UP", neighbor("a"))}
        for generator, _, links in self.graphs(data, [("a", "b", "swp1")]):
            with self.subTest(generator=generator):
                self.assertEqual([l["is_missing"] for l in links], ["no"])

    def test_full_preserves_planned_endpoint_on_carrier_loss_in_both_orientations(self):
        for a, b in [("leaf", "gpu-01"), ("gpu-01", "leaf")]:
            for generator, nodes, links in self.graphs({"leaf": capture("DOWN")}, [(a, b, "swp1")]):
                if generator == "generate_topology_full.py":
                    self.assertFalse(nodes["gpu-01"]["managed"])
                    self.assertEqual([l["is_missing"] for l in links], ["yes"])

    def test_pattern_matches_raw_unplanned_endpoints_without_an_aggregate(self):
        data = {"leaf-a": capture("UP", neighbor("gpu-01", "eth1"))}
        for generator, nodes, links in self.graphs(data, hosts=["gpu-*"]):
            with self.subTest(generator=generator):
                self.assertEqual(set(nodes), {"leaf-a", "gpu-01"})
                self.assertEqual([l["is_missing"] for l in links], ["fail"])

    def test_distinct_managed_hosts_with_same_first_label_can_share_a_port_number(self):
        names = ["leaf", "leaf.east.example"]
        data = {a: capture("UP", neighbor(b)) for a, b in zip(names, reversed(names))}
        for generator, nodes, links in self.graphs(data, [(*names, "swp1")],
                                                   inventory={"192.0.2.1": names[0], "192.0.2.2": names[1]}):
            with self.subTest(generator=generator):
                self.assertEqual(set(nodes), set(names))
                self.assertEqual([l["is_missing"] for l in links], ["no"])

    def test_short_prefixed_port_ids_match_qualified_plan_in_both_directions(self):
        a, b = "a.east.example", "b.east.example"
        data = {a: capture("UP", neighbor(b, "b-swp1")),
                b: capture("UP", neighbor(a, "a-swp1"))}
        for generator, _, links in self.graphs(data, [(a, b, "swp1")],
                                               inventory={"192.0.2.1": a, "192.0.2.2": b}):
            with self.subTest(generator=generator):
                self.assertEqual([l["is_missing"] for l in links], ["no"])
                self.assertEqual((links[0]["srcIfName"], links[0]["tgtIfName"]), ("swp1", "swp1"))

    def test_current_inventory_replaces_stale_asset_membership(self):
        devices = {"leaf-a": capture("UP", neighbor("leaf-b")),
                   "leaf-b": capture("UNKNOWN", marker="__NFA_LLDP_UNAVAILABLE__")}
        inventory = {"192.0.2.7": "leaf-a @leaf", "192.0.2.8": {"hostname": "leaf-b"}}
        for generator, nodes, _ in self.graphs(devices, [("leaf-a", "leaf-b", "swp1")],
                                               inventory=inventory, assets=["LEAF-A", "leaf-old"]):
            with self.subTest(generator=generator):
                self.assertEqual(set(nodes), {"leaf-a", "leaf-b"})
                self.assertEqual(nodes["leaf-a"]["model"], "switch")
                self.assertEqual(nodes["leaf-a"]["primaryIP"], "192.0.2.7")
                self.assertTrue(nodes["leaf-b"]["managed"])
                self.assertTrue(nodes["leaf-b"]["unreachable"])
        for generator, nodes, _ in self.graphs({}, inventory={}, assets=["leaf-old"]):
            with self.subTest(generator=generator):
                self.assertFalse(nodes)

    def test_foreign_site_cannot_confirm_a_planned_cable(self):
        east, west = "leaf-b.east.example", "leaf-b.west.example"
        devices = {"leaf-a": capture("UP", neighbor(west)), east: capture("UP", neighbor("leaf-a"))}
        for generator, _, links in self.graphs(devices, [("leaf-a", east, "swp1")]):
            with self.subTest(generator=generator):
                planned = [link for link in links if east in (link["srcDevice"], link["tgtDevice"])]
                self.assertEqual([link["is_missing"] for link in planned], ["yes"])

    def test_legacy_description_does_not_drop_data_or_validate_corrupt_identity(self):
        base = capture("UP", neighbor("leaf-b")).encode()
        description = base.replace(b"  PortID", b"  SysDescr: r\xe9seau\n  PortID")
        for raw, state in [(description, "no"), (base.replace(b"leaf-b", b"leaf-b.\xe9"), "yes"),
                           (base.replace(b"ifname swp1", b"ifname swp\xe9"), "yes")]:
            devices = {"leaf-a": raw, "leaf-b": capture("UNKNOWN", marker="__NFA_LLDP_UNAVAILABLE__")}
            for generator, nodes, links in self.graphs(devices, [("leaf-a", "leaf-b", "swp1")]):
                with self.subTest(generator=generator, raw=raw):
                    self.assertEqual(set(nodes), set(devices))
                    self.assertEqual([link["is_missing"] for link in links], [state])

    def test_unavailable_collection_preserves_switch_role(self):
        missing = capture("UNKNOWN", marker="__NFA_LLDP_UNAVAILABLE__")
        devices = {"OOB-MGMT-LEAF-02": missing, "ew-p1-leaf-01": missing, "clos-07": missing, "oob-fw-1": missing,
                   "ew-p1-spine-01": capture("UP", neighbor("ew-p1-leaf-01"))}
        for generator, nodes, _ in self.graphs(devices):
            with self.subTest(generator=generator):
                self.assertEqual(nodes["ew-p1-leaf-01"]["icon"], "switch")
                self.assertFalse(nodes["clos-07"]["matched"])
                self.assertEqual({n for n in nodes if nodes[n].get("unreachable")},
                                 {"OOB-MGMT-LEAF-02", "ew-p1-leaf-01", "clos-07"})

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

    def test_exact_and_pattern_aliases_share_one_endpoint_and_keep_both_ports(self):
        devices = {"leaf-a": capture("UP", neighbor("gpu-01", "eth1")),
                   "leaf-c": capture("UP", neighbor("gpu-01", "eth2"))}
        design = [("leaf-a", "gpu-01", "eth1"), ("leaf-c", "gpu-01", "eth2")]
        files = {"lldp_results.ini": "swp1 Pass gpu-01 eth1 gpu-01 eth1 UP\n"}
        for generator, nodes, links in self.graphs(devices, design, ["GPU-01", "gpu-*"], files):
            with self.subTest(generator=generator):
                self.assertEqual(set(nodes), {*devices, "GPU-01"})
                self.assertEqual(len(links), 2)
                self.assertTrue(all("GPU-01" in (link["srcDevice"], link["tgtDevice"]) for link in links))

    def test_endpoint_role_overrides_builtin_but_not_custom_switch_pattern(self):
        gpu = "gpu-core-01"
        devices = {"leaf-a": capture("UP", neighbor(gpu, "eth1")),
                   "leaf-c": capture("UP", neighbor(gpu, "eth2"))}
        design = [("leaf-a", gpu, "eth1"), ("leaf-c", gpu, "eth2")]
        custom = {"device_categories": [{"pattern": "core", "layer": 6, "icon": "switch"}]}
        for config, role in [(None, "server"), (custom, "switch")]:
            for generator, nodes, links in self.graphs(devices, design, [gpu], config=config):
                with self.subTest(generator=generator, role=role):
                    self.assertFalse(nodes[gpu]["managed"])
                    self.assertEqual(nodes[gpu]["icon"], role)
                    self.assertEqual(len(links), 2)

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

    def test_two_sources_cannot_route_through_one_silent_remote_port(self):
        for silent in [capture("UP"), capture("UNKNOWN", marker="__NFA_LLDP_UNAVAILABLE__")]:
            devices = {"leaf-a": capture("UP", neighbor("leaf-b")), "leaf-b": silent,
                       "leaf-c": capture("UP", neighbor("leaf-b"))}
            for generator, _, links in self.graphs(devices, [("leaf-a", "leaf-b", "swp1")]):
                with self.subTest(generator=generator, silent=silent):
                    self.assertCountEqual([link["is_missing"] for link in links], ["yes", "fail"])
                    self.assertTrue(all(link.get("conflict") for link in links))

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
