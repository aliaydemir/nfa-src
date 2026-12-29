#!/usr/bin/env python3
"""Beside a port that the switch holds down itself stands why.

BPDU guard, link flap protection or port security take a port down and say so
once in the log. Every page called such a port "down", like one without a cable.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import topology_edges  # noqa: E402

# Every release from 5.0 to 5.19 prints it like this.
IP_LINK = r"""1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue state UNKNOWN mode DEFAULT group default qlen 1000\    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00
5: swp3: <NO-CARRIER,BROADCAST,MULTICAST,UP> mtu 9216 qdisc pfifo_fast state DOWN mode DEFAULT group default qlen 1000\    link/ether 00:00:5e:00:53:03 brd ff:ff:ff:ff:ff:ff protodown on  protodown_reason <bpduguard> 
6: swp4s0: <NO-CARRIER,BROADCAST,MULTICAST,UP> mtu 9216 qdisc pfifo_fast master bond4 state DOWN mode DEFAULT group default qlen 1000\    link/ether 00:00:5e:00:53:04 brd ff:ff:ff:ff:ff:ff protodown on  protodown_reason <linkflap,portsecurity> 
7: swp5: <NO-CARRIER,BROADCAST,MULTICAST,UP> mtu 9216 qdisc pfifo_fast state DOWN mode DEFAULT group default qlen 1000\    link/ether 00:00:5e:00:53:05 brd ff:ff:ff:ff:ff:ff
9: vxlan48@NONE: <NO-CARRIER,BROADCAST,MULTICAST,UP> mtu 9216 qdisc noqueue master br_default state DOWN mode DEFAULT group default qlen 1000\    link/ether 00:00:5e:00:53:09 brd ff:ff:ff:ff:ff:ff protodown on  protodown_reason <clag> 
"""
RAW = """=========================================leaf-01=========================================

===PORT_STATUS_START===
swp3 DOWN
swp4s0 DOWN
swp5 DOWN
===PORT_STATUS_END===

===PORT_SHUT_START===
swp3 bpduguard
swp4s0 linkflap,portsecurity
vxlan48 clag
swp5 <script>alert(1)</script>
===PORT_SHUT_END===
"""


def module(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPT_DIR / f"{name}.py")
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


class ShutPortTests(unittest.TestCase):
    def test_the_line_of_the_collector(self):
        script = (SCRIPT_DIR / "check-lldp.sh").read_text(encoding="utf-8")
        begin = script.index("        echo '===PORT_SHUT_START==='")
        block = script[begin:script.index("        echo '===PORT_SHUT_END==='", begin)]
        with tempfile.TemporaryDirectory() as folder:
            command = Path(folder) / "ip"
            command.write_text("#!/bin/sh\n[ \"$*\" = \"-o link show\" ] || exit 1\ncat <<'END'\n" + IP_LINK + "END\n")
            command.chmod(0o755)
            # The block stands in the double quotes of the ssh command
            remote = subprocess.run(["bash", "-c", f'printf %s "{block}"'], text=True, check=True,
                                    capture_output=True).stdout
            told = subprocess.run(["sh", "-c", remote], text=True, check=True, capture_output=True,
                                  env={**os.environ, "PATH": folder + ":" + os.environ["PATH"]}).stdout
        self.assertEqual(told.splitlines(), ["===PORT_SHUT_START===", "swp3 bpduguard",
                                             "swp4s0 linkflap,portsecurity", "vxlan48 clag"])

    def test_the_words_of_the_switch_become_a_reason(self):
        self.assertEqual(topology_edges.parse_shut_ports(RAW), {
            "swp3": "BPDU guard", "swp4s0": "link flap protection, port security", "vxlan48": "MLAG"})
        self.assertEqual(topology_edges.parse_shut_ports("===PORT_STATUS_START===\nswp3 DOWN\n"), {})

    def test_the_neighbor_file_has_it_beside_the_state(self):
        validate = module("lldp-validate")
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder) / "leaf-01_lldp_result.ini"
            raw.write_text(RAW)
            neighbors, status, attrs = validate.parse_lldp_output(str(raw), ["leaf-01"])
            target = Path(folder) / "lldp_neighbors.json"
            validate.write_neighbors_sidecar(
                str(target), {"leaf-01": neighbors}, topology_edges.DeviceNameResolver(["leaf-01"]),
                "2026-12-29 12:00:00", {"leaf-01": status}, {"leaf-01": attrs})
            ports = json.loads(target.read_text())["ports"]
        self.assertEqual(ports, {"leaf-01": {
            "swp3": {"oper": "DOWN", "shut_by": "BPDU guard"},
            "swp4s0": {"oper": "DOWN", "shut_by": "link flap protection, port security"},
            "swp5": {"oper": "DOWN"}}})

    def test_the_map_has_it_at_the_end_of_the_cable(self):
        links = [{"srcDevice": "server-1", "srcIfName": "swp3", "tgtDevice": "Leaf-01", "tgtIfName": "swp3"},
                 {"srcDevice": "leaf-01", "srcIfName": "swp5", "tgtDevice": "server-2", "tgtIfName": "eth1"}]
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "leaf-01_lldp_result.ini").write_text(RAW)
            topology_edges.add_shut_ports(links, folder, topology_edges.DeviceNameResolver(["Leaf-01"]))
        self.assertEqual([{key: value for key, value in link.items() if key.endswith("Shut")} for link in links],
                         [{"tgtPortShut": "BPDU guard"}, {}])
        for name in ("generate_topology", "generate_topology_full"):
            self.assertIn("add_shut_ports(unique_links_filtered, directory, resolver)",
                          (SCRIPT_DIR / f"{name}.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
