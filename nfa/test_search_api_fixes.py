#!/usr/bin/env python3
"""Contracts for search-api.sh audit fixes (query parsing, MAC bond ports,
ARP remote exit status, route table ECMP accounting, run-scan launch
truthfulness) and the related UI wiring in search.html and tracepath.html."""

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def extract_function(text, name, end_marker="\n}\n"):
    """Return the body of a top-level bash function (name() { ... }).

    Functions whose heredoc python contains column-0 braces must be
    extracted with the heredoc terminator as the end marker.
    """
    marker = f"\n{name}() {{\n"
    start = text.index(marker)
    end = text.index(end_marker, start)
    return text[start + 1:end + len(end_marker)]


def extract_heredoc_function(text, name):
    return extract_function(text, name, end_marker="\nPYTHON\n}\n")


def extract_python_heredoc(func_text):
    """Return the python source inside a <<'PYTHON' heredoc."""
    start = func_text.index("<<'PYTHON'\n") + len("<<'PYTHON'\n")
    end = func_text.index("\nPYTHON", start)
    return func_text[start:end]


def extract_remote_script(func_text):
    """Return the single-quoted remote script passed to ssh."""
    marker = '"$ssh_target" \''
    start = func_text.index(marker) + len(marker)
    end = func_text.index("' 2>/dev/null)", start)
    return func_text[start:end]


def extract_stdin_python_heredoc(func_text):
    """Return the python source inside a <<'PYTHON' heredoc fed to python3 -."""
    start = func_text.index("<<'PYTHON'\n") + len("<<'PYTHON'\n")
    end = func_text.index("\nPYTHON", start)
    return func_text[start:end]


def extract_python_def(source, name):
    """Return one top-level def from extracted python heredoc source."""
    start = source.index(f"\ndef {name}(")
    end = source.find("\ndef ", start + 1)
    if end < 0:
        end = len(source)
    return source[start:end]


class SearchApiFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = (ROOT / "html/search-api.sh").read_text(encoding="utf-8")
        cls.search_html = (ROOT / "html/search.html").read_text(encoding="utf-8")
        cls.tracepath_html = (ROOT / "html/tracepath.html").read_text(encoding="utf-8")

    # ── trace-path-ip query parsing ──

    def _run_get_query_param(self, query_string, key):
        func = extract_function(self.api, "get_query_param")
        script = func + f"\nQUERY_STRING={shlex.quote(query_string)} get_query_param {shlex.quote(key)}\n"
        result = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.rstrip("\n")

    def test_query_params_are_key_anchored_in_both_orders(self):
        for qs in (
            "action=trace-path-ip&source_ip=1.1.1.1&dest_ip=2.2.2.2&vrf=red&dst_vrf=blue",
            "action=trace-path-ip&dst_vrf=blue&vrf=red&dest_ip=2.2.2.2&source_ip=1.1.1.1",
        ):
            self.assertEqual(self._run_get_query_param(qs, "vrf"), "red")
            self.assertEqual(self._run_get_query_param(qs, "dst_vrf"), "blue")
            self.assertEqual(self._run_get_query_param(qs, "source_ip"), "1.1.1.1")
            self.assertEqual(self._run_get_query_param(qs, "dest_ip"), "2.2.2.2")

    def test_empty_vrf_is_not_corrupted_by_dst_vrf(self):
        for qs in (
            "source_ip=1.1.1.1&dest_ip=2.2.2.2&vrf=&dst_vrf=blue",
            "dst_vrf=blue&vrf=&source_ip=1.1.1.1&dest_ip=2.2.2.2",
            "dst_vrf=blue&source_ip=1.1.1.1&dest_ip=2.2.2.2",
        ):
            self.assertEqual(self._run_get_query_param(qs, "vrf"), "")
            self.assertEqual(self._run_get_query_param(qs, "dst_vrf"), "blue")

    def test_query_param_values_are_url_decoded(self):
        self.assertEqual(
            self._run_get_query_param("vrf=Tenant%2D1", "vrf"), "Tenant-1"
        )

    def test_trace_path_ip_dispatch_uses_exact_parser(self):
        dispatch = self.api[self.api.index('"trace-path-ip")'):]
        dispatch = dispatch[:dispatch.index(";;")]
        for key in ("source_ip", "dest_ip", "vrf", "dst_vrf"):
            self.assertIn(f"$(get_query_param {key})", dispatch)
        self.assertNotIn("grep -oE 'vrf=", dispatch)

    # ── where a server is connected, by its name ──

    def test_a_server_is_found_by_its_name_also_when_it_is_switched_off(self):
        """"No results found" for a name that LLDP knows; and who looks for one at night looks for one that is off."""
        rows = [("leaf-01", "swp1", "Pass", ("srv-01", "eth0"), ("srv-01", "eth0"), "UP"), ("leaf-02", "swp1", "Fail", ("srv-01", "eth1"), ("None", "None"), "DOWN"),
                ("leaf-01", "swp2", "Fail", ("srv-02", "eth0"), ("srv-03", "eth0"), "UP"), ("leaf-03", "swp1", "No-Info", ("srv-02", "eth1"), ("None", "None"), "N/A"),
                ("leaf-02", "swp2", "No-Info", ("srv-012", "eth0"), ("None", "None"), "UP")]
        with tempfile.TemporaryDirectory() as folder:
            results = Path(folder) / "lldp-results"
            results.mkdir()
            text = ["Created on 2027-01-01 06-00-00"]
            for leaf in ("leaf-01", "leaf-02", "leaf-03"):
                text += [f"======= {leaf} =======", "Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status"]
                text += [" ".join((port, status, *wanted, *seen, state)) for device, port, status, wanted, seen, state in rows if device == leaf]
            (results / "lldp_results.ini").write_text("\n".join(text) + "\n")
            (results / "lldp_neighbors.json").write_text(json.dumps({"created": "2027-01-01 06-00-00", "ports": {
                "leaf-01": {"swp1": {"oper": "UP"}, "swp2": {"oper": "UP"}}, "leaf-02": {"swp1": {"oper": "DOWN"}, "swp2": {"oper": "UP"}}},
                "neighbors": {"leaf-01": {"swp1": {"device": "srv-01", "port": "eth0"}, "swp2": {"device": "srv-03", "port": "eth0"},
                                          "swp9": {"device": "visitor.example", "port": "eth7"}}},
                # As lldp-validate.py writes them: a server whose BMC speaks at the same port, and a router that names no port
                "ambiguous_neighbors": {"leaf-02": {"swp7": [{"device": "hub-a", "port": "1"}, {"device": "hub-b", "port": "2"}]}},
                "incomplete_neighbors": {"leaf-02": {"swp8": {"device": "edge-1", "port": "Unknown"}}}}))
            writer = (ROOT / "nfa/lldp-validate.py").read_text(encoding="utf-8")
            self.assertTrue(all(f"payload['{kind}_neighbors'] = " in writer for kind in ("ambiguous", "incomplete")))
            environment = {"PYTHONPATH": str(ROOT / "nfa"), "NFA_DIR": folder}

            def find(name):
                answer = self._run_mac_parser("", name, "search_neighbor_names", **environment)
                self.assertTrue(answer["success"] and answer["checked"])
                return [(row["name"], row["name_port"], row["device"], row["port"], row["heard"], row["instead"], row["down"], row["unread"]) for row in answer["entries"]]

            # The name itself, not every name that it is a part of
            self.assertEqual(find("SRV-01"), [("srv-01", "eth0", "leaf-01", "swp1", True, "", False, False), ("srv-01", "eth1", "leaf-02", "swp1", False, "", True, False)])
            self.assertEqual(find("srv-02"), [("srv-02", "eth0", "leaf-01", "swp2", False, "srv-03 eth0", False, False), ("srv-02", "eth1", "leaf-03", "swp1", False, "", False, True)])
            self.assertEqual([row[0] for row in find("srv-0")], ["srv-01", "srv-01", "srv-02", "srv-02", "srv-03", "srv-012"])
            # What is not in the design, by its short name, and two neighbors at one port
            self.assertEqual([row[1:5] for name in ("visitor", "hub-b", "edge-1") for row in find(name)],
                             [("eth7", "leaf-01", "swp9", True), ("2", "leaf-02", "swp7", True), ("", "leaf-02", "swp8", True)])
            self.assertEqual(find("nobody"), [])
            # With its domain, as in a ticket, when its LLDP sends the short name. Another domain is another server
            self.assertEqual([row[0] for row in find("srv-01.rack1.example")], ["srv-01", "srv-01"])
            self.assertEqual((find("visitor.other"), find("10.1.2.3")), ([], []))
            (results / "lldp_neighbors.json").unlink()
            self.assertEqual([row[:5] for row in [(row["name"], row["name_port"], row["device"], row["port"], row["heard"]) for row in
                              self._run_mac_parser("", "srv-012", "search_neighbor_names", **environment)["entries"]]], [("srv-012", "eth0", "leaf-02", "swp2", False)])

    # ── live get-mac bond_ports enrichment ──

    def _run_mac_parser(self, payload, search="", function="get_mac_table", **environment):
        func = extract_heredoc_function(self.api, function)
        parser = extract_python_heredoc(func)
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as handle:
            handle.write(parser)
            parser_path = handle.name
        try:
            result = subprocess.run(
                [sys.executable, parser_path, search], env={**os.environ, **environment},
                input=payload, capture_output=True, text=True, check=False,
            )
        finally:
            os.unlink(parser_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_live_mac_table_includes_bond_ports(self):
        payload = (
            "aa:bb:cc:dd:ee:01 dev bond10 vlan 100 master br_default\n"
            "aa:bb:cc:dd:ee:02 dev swp5 vlan 200 master br_default\n"
            "---BOND_MAP---\n"
            "bond10:swp1 swp2\n"
        )
        data = self._run_mac_parser(payload)
        self.assertTrue(data["success"], data)
        by_iface = {entry["interface"]: entry for entry in data["entries"]}
        self.assertEqual(by_iface["bond10"].get("bond_ports"), ["swp1", "swp2"])
        self.assertNotIn("bond_ports", by_iface["swp5"])
        self.assertEqual(data["warnings"], [])

    def test_a_mac_address_is_found_in_the_spelling_of_other_vendors(self):
        """One switch is asked itself; the search in all devices took them already."""
        mac = "44:38:39:0a:8e:54"
        for function, payload in (("get_mac_table", f"{mac} dev swp5 vlan 200 master br_default\n"),
                                  ("get_arp_table", f"10.44.38.39 dev vlan200 lladdr {mac} REACHABLE\n---VRF_MAP---\n---IFACE_VRF---\n"),
                                  ("get_vtep_table", f"{mac} dev vxlan48 dst 192.0.2.4 src_vni 4001 self extern_learn\n")):
            for search, found in (("8e54", 1), ("0A8E", 1), ("4438.390a.8e54", 1), ("4438390a8e54", 1), ("44-38-39-0a-8e-54", 1), ("44-38-39", 1), ("4438.39", 1),
                                  ("38:39", 1), ("443839123456", 0), ("54a6", 0), ("443839", 0), ("4438.38", 0), ("4438-390a-8e54", 1), ("4438-390A", 1), ("44:38-39", 0)):
                with self.subTest(function, search=search):
                    data = self._run_mac_parser(payload, search, function)
                    self.assertEqual((data["success"], len(data["entries"])), (True, found), data)
        data = self._run_mac_parser("44:38:39:00:11:22 dev swp5 vlan 200 master br_default\n", "443839001122")
        self.assertEqual(len(data["entries"]), 1)       # digits only, and all of them
        data = self._run_mac_parser("44:38:39:00:11:22 dev swp5 vlan 200 master br_default\n", "4438-3900-1122")
        self.assertEqual(len(data["entries"]), 1)       # Huawei, H3C, HPE

    def test_live_mac_table_tolerates_missing_bond_map(self):
        payload = "aa:bb:cc:dd:ee:01 dev bond10 vlan 100 master br_default\n"
        data = self._run_mac_parser(payload)
        self.assertTrue(data["success"], data)
        self.assertEqual(len(data["entries"]), 1)
        self.assertNotIn("bond_ports", data["entries"][0])

    def test_live_mac_remote_script_collects_bond_map(self):
        func = extract_heredoc_function(self.api, "get_mac_table")
        remote = extract_remote_script(func)
        self.assertIn('echo "---BOND_MAP---"', remote)
        self.assertIn("/sys/class/net/*/bonding/slaves", remote)
        self.assertTrue(remote.rstrip().endswith("exit 0"))

    # ── live get-mac alignment with the cached fabric-scan parser ──

    def test_live_mac_limit_keeps_local_entries_ahead_of_remote_ones(self):
        remote = "".join(
            "aa:bb:cc:00:%02x:%02x dev vxlan48 vlan 100 master br_default\n" % (i // 256, i % 256)
            for i in range(400)
        )
        payload = remote + "aa:bb:cc:dd:ee:01 dev swp5 vlan 200 master br_default\n"
        data = self._run_mac_parser(payload)
        self.assertTrue(data["truncated"])
        self.assertEqual(data["entries"][0]["interface"], "swp5")
        # The CSV of the page asks for all of them
        data = self._run_mac_parser(payload, NFA_SEARCH_ALL="1")
        self.assertEqual((data["truncated"], len(data["entries"])), (False, 401))

    def test_cached_mac_limit_keeps_local_entries_from_every_device(self):
        func = extract_heredoc_function(self.api, "search_cached_tables")
        parser = extract_stdin_python_heredoc(func)
        with tempfile.TemporaryDirectory() as tmp:
            tables = Path(tmp) / "monitor-results" / "fabric-tables"
            tables.mkdir(parents=True)
            for device in ("leaf-1", "leaf-2", "leaf-3"):
                remote = [{"mac": "aa:bb:cc:00:%02x:%02x" % (i // 256, i % 256),
                           "interface": "vxlan48", "vlan": "100"} for i in range(300)]
                local = [{"mac": "00:00:00:00:00:%02x" % i, "interface": "swp%d" % i,
                          "vlan": "10"} for i in range(1, 6)]
                (tables / (device + ".json")).write_text(
                    json.dumps({"mac": remote + local, "arp": []}), encoding="utf-8")
            result, whole = (subprocess.run(
                [sys.executable, "-", "mac", ""], input=parser, capture_output=True,
                text=True, check=False, env=dict(os.environ, NFA_DIR=tmp, NFA_SEARCH_ALL=every),
            ) for every in ("", "1"))
        self.assertEqual(result.returncode, 0, result.stderr)
        whole = json.loads(whole.stdout)
        self.assertEqual((whole["truncated"], len(whole["entries"]), whole["total"]), (False, 915, 915))
        data = json.loads(result.stdout)
        self.assertTrue(data["truncated"], data.get("error"))
        local = [e for e in data["entries"] if not e["interface"].startswith("vxlan")]
        self.assertEqual(len(local), 15)
        self.assertEqual({e["device"] for e in local}, {"leaf-1", "leaf-2", "leaf-3"})

    def test_live_mac_parser_keeps_physical_permanent_as_static(self):
        payload = (
            "aa:bb:cc:dd:ee:01 dev swp7 vlan 100 master br_default permanent\n"
            "aa:bb:cc:dd:ee:02 dev br_default vlan 1 master br_default permanent\n"
            "aa:bb:cc:dd:ee:03 dev swp5 vlan 200 master br_default\n"
            "aa:bb:cc:dd:ee:04 dev br_default self\n"
        )
        data = self._run_mac_parser(payload)
        self.assertTrue(data["success"], data)
        by_iface = {entry["interface"]: entry for entry in data["entries"]}
        # Permanent entry on a physical port survives, tagged static —
        # matching the cached parser in nfa/fabric-scan.sh.
        self.assertEqual(by_iface["swp7"]["type"], "static")
        self.assertEqual(by_iface["swp5"]["type"], "dynamic")
        # Bridge-local rows (the switch's own MACs) are still dropped.
        self.assertEqual(set(by_iface), {"swp7", "swp5"})

    # ── get-arp remote script exit status ──

    def test_arp_remote_script_exits_zero_on_success(self):
        func = extract_heredoc_function(self.api, "get_arp_table")
        remote = extract_remote_script(func)
        self.assertTrue(remote.rstrip().endswith("exit 0"))

        with tempfile.TemporaryDirectory() as tmp:
            stub_dir = Path(tmp) / "sbin"
            stub_dir.mkdir()
            stub_ip = stub_dir / "ip"
            stub_ip.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub_ip.chmod(0o755)

            # A regular "master" file makes readlink fail, so the final loop
            # iteration ends with a failed test — the historical false-failure.
            net_dir = Path(tmp) / "net" / "eth0"
            net_dir.mkdir(parents=True)
            (net_dir / "master").write_text("", encoding="utf-8")

            script = remote.replace("/usr/sbin/ip", str(stub_ip))
            script = script.replace(
                "/sys/class/net/*/master", str(Path(tmp) / "net") + "/*/master"
            )
            result = subprocess.run(
                ["bash", "-c", script], capture_output=True, text=True, check=False
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("---VRF_MAP---", result.stdout)
        self.assertIn("---IFACE_VRF---", result.stdout)

    def test_arp_remote_script_still_signals_neigh_failure(self):
        func = extract_heredoc_function(self.api, "get_arp_table")
        remote = extract_remote_script(func)
        with tempfile.TemporaryDirectory() as tmp:
            stub_dir = Path(tmp) / "sbin"
            stub_dir.mkdir()
            stub_ip = stub_dir / "ip"
            stub_ip.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            stub_ip.chmod(0o755)
            script = remote.replace("/usr/sbin/ip", str(stub_ip))
            result = subprocess.run(
                ["bash", "-c", script], capture_output=True, text=True, check=False
            )
        self.assertEqual(result.returncode, 41, result.stdout)

    # ── route table ECMP accounting for skipped kernel routes ──

    def _run_route_parser(self, payload, search=""):
        func = extract_heredoc_function(self.api, "get_route_table")
        parser = extract_python_heredoc(func)
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as handle:
            handle.write(parser)
            parser_path = handle.name
        try:
            result = subprocess.run(
                [sys.executable, parser_path, search],
                input=payload, capture_output=True, text=True, check=False,
            )
        finally:
            os.unlink(parser_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_skipped_kernel_route_does_not_inflate_previous_ecmp(self):
        payload = (
            "VRF default:\n"
            "B>* 10.0.0.0/24 [20/0] via 10.1.1.1, swp1, weight 1, 01w0d01h\n"
            "  *                    via 10.1.1.2, swp2, weight 1, 01w0d01h\n"
            "K>* 10.9.9.9/32 [0/0] via 10.1.1.1, swp1, 00:01:01\n"
            "  *                   via 10.1.1.2, swp2, 00:01:01\n"
            "B>* 10.0.1.0/24 [20/0] via 10.1.1.1, swp1, weight 1, 01w0d01h\n"
        )
        data = self._run_route_parser(payload)
        self.assertTrue(data["success"], data)
        routes = {r["prefix"]: r for r in data["vrf_tables"]["default"]}
        self.assertNotIn("10.9.9.9/32", routes)
        self.assertEqual(routes["10.0.0.0/24"]["ecmp"], 2)
        self.assertEqual(routes["10.0.1.0/24"]["ecmp"], 1)

    def test_installed_kernel_reject_precedes_less_specific_forwarding_route(self):
        subnet = "VRF red:\nB>* 10.1.2.0/24 [20/0] via 10.0.0.2, swp2, weight 1, 00:01:01\n"
        for kind in ("unreachable", "blackhole", "prohibit"):
            with self.subTest(kind=kind):
                row = f"K>* 10.1.2.10/32 [0/10] {kind}, 00:01:01\n"
                best = self._run_route_parser(subnet + row, "10.1.2.10")["best_matches"]["red"]
                self.assertEqual((best["prefix"], best["nexthop"]), ("10.1.2.10/32", kind))
        inactive = "B   10.1.2.10/32 [20/0] via 10.0.0.4 inactive, weight 1, 00:01:01\n"
        best = self._run_route_parser(subnet + inactive, "10.1.2.10")["best_matches"]["red"]
        self.assertEqual(best["prefix"], "10.1.2.0/24")

    def test_uninstalled_host_route_cannot_hide_a_forwarding_subnet(self):
        subnet = "VRF red:\nB>* 10.1.2.0/24 [20/0] via 10.0.0.2, swp2, weight 1, 00:01:01\n"
        for flags, expected in (("  ", "10.1.2.0/24"), ("> ", "10.1.2.0/24"), (">*", "10.1.2.10/32")):
            row = f"S{flags} 10.1.2.10/32 [1/0] unreachable, 00:01:01\n"
            routes = self._run_route_parser(subnet + row, "10.1.2.10")
            self.assertEqual(routes["best_matches"]["red"]["prefix"], expected)

    def test_a_next_hop_that_is_some_routers_away(self):
        """FRR prints it "(recursive)", without the "*", and resolves it on the lines below. It was "No Route"."""
        payload = ("VRF default:\n"
                   "B>  0.0.0.0/0 [200/0] via 10.0.0.63 (recursive), weight 1, 01w2d03h\n"
                   "  *                     via 10.0.0.11, swp51 onlink, weight 1, 01w2d03h\n"
                   "  *                     via 10.0.0.12, swp52 onlink, weight 1, 01w2d03h\n"
                   "O>* 10.0.0.63/32 [110/200] via 10.0.0.11, swp51 onlink, weight 1, 01w2d03h\n"
                   "  *                        via 10.0.0.12, swp52 onlink, weight 1, 01w2d03h\n"
                   "B>* 10.0.0.0/8 [200/0] unreachable (blackhole), weight 1, 3d02h11m\n"
                   "S>  10.50.0.0/16 [1/0] via 10.0.0.63 (recursive), weight 1, 3d02h11m\n"
                   "  *                      via fe80::1, swp51, weight 1, 3d02h11m\n"
                   "S   10.60.0.0/16 [1/0] via 10.9.9.9 inactive, weight 1, 3d02h11m\n")
        routes = {row["prefix"]: row for row in self._run_route_parser(payload)["vrf_tables"]["default"]}
        self.assertEqual([(prefix, *(routes[prefix][key] for key in ("nexthop", "interface", "ecmp", "installed"))) for prefix in ("0.0.0.0/0", "10.0.0.63/32", "10.50.0.0/16", "10.60.0.0/16")],
                         [("0.0.0.0/0", "10.0.0.11", "swp51", 2, True), ("10.0.0.63/32", "10.0.0.11", "swp51", 2, True),
                          ("10.50.0.0/16", "link-local", "swp51", 1, True), ("10.60.0.0/16", "10.9.9.9 (inactive)", "-", 1, False)])
        for address, prefix in (("198.51.100.7", "0.0.0.0/0"), ("10.50.1.1", "10.50.0.0/16"), ("10.60.1.1", "10.0.0.0/8")):
            self.assertEqual(self._run_route_parser(payload, address)["best_matches"]["default"]["prefix"], prefix)

    def test_a_route_of_a_table_or_an_instance(self):
        """"T[10]>*" is how the hosts of redistribute neighbor arrive, "O[1]>*" an OSPF instance."""
        payload = ("VRF default:\n"
                   "B>* 0.0.0.0/0 [20/0] via fe80::1, swp51, weight 1, 01:25:29\n"
                   "T[10]>* 10.1.0.101/32 [19/0] is directly connected, swp1, 01:25:29\n"
                   "O[1]>* 10.2.0.0/24 [110/20] via 10.0.0.11, swp51, weight 1, 01:25:29\n")
        for address, expected in (("10.1.0.101", ("10.1.0.101/32", "swp1")), ("10.2.0.9", ("10.2.0.0/24", "swp51"))):
            best = self._run_route_parser(payload, address)["best_matches"]["default"]
            self.assertEqual((best["prefix"], best["interface"]), expected)

    def test_route_parser_keeps_sharp_and_unknown_codes(self):
        payload = (
            "VRF default:\n"
            "B>* 10.0.0.0/24 [20/0] via 10.1.1.1, swp1, weight 1, 01w0d01h\n"
            "D>* 10.7.7.7/32 [150/0] via 10.1.1.1, swp1, weight 1, 01w0d01h\n"
            "F>* 10.8.8.8/32 [200/0] via 10.1.1.1, swp1, weight 1, 01w0d01h\n"
        )
        data = self._run_route_parser(payload)
        self.assertTrue(data["success"], data)
        routes = {r["prefix"]: r for r in data["vrf_tables"]["default"]}
        # D routes were mapped to SHARP but excluded from the parse regex.
        self.assertEqual(routes["10.7.7.7/32"]["protocol"], "SHARP")
        # Codes without a route_codes mapping are kept as-is, not dropped.
        self.assertEqual(routes["10.8.8.8/32"]["protocol"], "F")

    def test_route_age_under_a_day_is_read(self):
        payload = (
            "VRF default:\n"
            "B>* 10.0.0.0/24 [20/0] via 10.1.1.1, swp1, weight 1, 01:17:51\n"
            "C>* 10.1.1.0/31 is directly connected, swp1, 01:17:55\n"
            "B>* 10.0.1.0/24 [20/0] via 10.1.1.1, swp1, weight 1, 01w0d01h\n"
        )
        routes = {r["prefix"]: r for r in self._run_route_parser(payload)["vrf_tables"]["default"]}
        self.assertEqual(routes["10.0.0.0/24"]["age"], "01:17:51")
        self.assertEqual(routes["10.1.1.0/31"]["age"], "01:17:55")
        self.assertEqual(routes["10.0.1.0/24"]["age"], "01w0d01h")

    def test_best_match_is_the_selected_route_not_the_first_listed(self):
        # FRR lists the losing BGP path before the connected route that forwards.
        payload = (
            "VRF default:\n"
            "B   10.99.101.0/29 [20/0] via 10.99.101.4 inactive, weight 1, 01:17:51\n"
            "                          via 10.99.104.4, vlan2004, weight 1, 01:17:51\n"
            "C * 10.99.101.0/29 [0/1024] is directly connected, vlan2001-v0, 01:17:55\n"
            "C>* 10.99.101.0/29 is directly connected, vlan2001, 01:17:55\n"
        )
        data = self._run_route_parser(payload, "10.99.101.2")
        best = data["best_matches"]["default"]
        self.assertEqual(best["protocol"], "connected")
        self.assertEqual(best["interface"], "vlan2001")
        self.assertTrue(best["selected"])

    def test_inactive_next_hop_is_shown_as_inactive(self):
        payload = (
            "VRF default:\n"
            "B   10.99.101.0/29 [20/0] via 10.99.101.4 inactive, weight 1, 01:17:51\n"
        )
        route = self._run_route_parser(payload)["vrf_tables"]["default"][0]
        self.assertEqual(route["nexthop"], "10.99.101.4 (inactive)")
        self.assertEqual(route["interface"], "-")
        self.assertFalse(route["selected"])

    # ── legacy trace-path nexthop VRF scoping ──

    def _load_find_device_by_nexthop(self):
        func = extract_heredoc_function(self.api, "trace_path")
        source = extract_stdin_python_heredoc(func)
        namespace = {}
        exec(
            "import ipaddress\n"
            + extract_python_def(source, "prefix_match")
            + extract_python_def(source, "find_device_by_nexthop"),
            namespace,
        )
        return namespace["find_device_by_nexthop"]

    def test_find_device_by_nexthop_prefers_requested_vrf(self):
        find_device_by_nexthop = self._load_find_device_by_nexthop()
        all_data = {
            "wrong-tenant-leaf": {"routes": {"blue": [
                {"prefix": "172.16.1.0/24", "protocol": "connected", "nexthop": "connected"},
            ]}},
            "right-tenant-leaf": {"routes": {"red": [
                {"prefix": "172.16.1.0/24", "protocol": "connected", "nexthop": "connected"},
            ]}},
        }
        self.assertEqual(
            find_device_by_nexthop("172.16.1.2", all_data, set(), "red"),
            "right-tenant-leaf",
        )

    def test_find_device_by_nexthop_never_hops_via_other_tenant_vrf(self):
        find_device_by_nexthop = self._load_find_device_by_nexthop()
        all_data = {
            "wrong-tenant-leaf": {"routes": {"blue": [
                {"prefix": "172.16.1.0/24", "protocol": "connected", "nexthop": "connected"},
            ]}},
        }
        self.assertIsNone(find_device_by_nexthop("172.16.1.2", all_data, set(), "red"))

    def test_find_device_by_nexthop_resolves_evpn_underlay_via_default(self):
        find_device_by_nexthop = self._load_find_device_by_nexthop()
        all_data = {
            "vtep-leaf": {"routes": {"default": [
                {"prefix": "10.10.10.1/32", "protocol": "local", "nexthop": "connected"},
            ]}},
        }
        self.assertEqual(
            find_device_by_nexthop("10.10.10.1", all_data, set(), "red"),
            "vtep-leaf",
        )

    # ── graph tracer host classification ──

    def _load_build_host_set(self):
        func = extract_heredoc_function(self.api, "trace_path_ip")
        source = extract_stdin_python_heredoc(func)
        namespace = {}
        exec(extract_python_def(source, "build_host_set"), namespace)
        return namespace["build_host_set"]

    def test_build_host_set_does_not_prefix_match_device_names(self):
        build_host_set = self._load_build_host_set()
        all_data = {"leaf-1": {"bonds": {"bond10": "swp31 swp32"}}}
        # leaf-1 has no LLDP section; leaf-10 must NOT be borrowed for it.
        port_neighbors = {"leaf-10": {"swp31": "spine-1", "swp32": "spine-2"}}
        self.assertEqual(build_host_set(all_data, port_neighbors), set())

    def test_build_host_set_does_not_take_an_mlag_peer_for_a_host(self):
        build_host_set = self._load_build_host_set()
        all_data = {
            "border-1": {"bonds": {"peerlink": ["swp31", "swp32"], "bond_fw": ["swp10"]}},
            "border-2": {"bonds": {"peerlink": ["swp31", "swp32"]}},
        }
        port_neighbors = {
            "border-1": {"swp31": "border-2", "swp32": "border-2", "swp10": "fw-1"},
            "border-2": {"swp31": "border-1", "swp32": "border-1"},
        }
        self.assertEqual(build_host_set(all_data, port_neighbors), {"fw-1"})

    def test_a_spelling_difference_does_not_turn_a_switch_into_a_host(self):
        build_host_set = self._load_build_host_set()
        all_data = {"Border-1": {"bonds": {"peerlink": ["swp31"]}}, "border-2": {"bonds": {}}}
        port_neighbors = {"Border-1": {"swp31": "BORDER-2"}}
        self.assertEqual(build_host_set(all_data, port_neighbors), set())

    def test_bond_peers_are_only_peerlink_neighbors(self):
        func = extract_heredoc_function(self.api, "trace_path_ip")
        source = extract_stdin_python_heredoc(func)
        namespace = {}
        exec(extract_python_def(source, "build_bond_peers"), namespace)
        all_data = {
            "leaf-1": {"bonds": {"peerlink": "swp49 swp50", "uplink": ["swp51"]}},
            "leaf-2": {"bonds": {}},
            "spine-1": {"bonds": {}},
        }
        port_neighbors = {"leaf-1": {"swp49": "leaf-2", "swp51": "spine-1", "swp1": "srv-1"}}
        self.assertEqual(
            namespace["build_bond_peers"](all_data, port_neighbors),
            {"leaf-1": {"leaf-2"}, "leaf-2": {"leaf-1"}},
        )

    def test_build_host_set_exact_match_still_finds_hosts(self):
        build_host_set = self._load_build_host_set()
        all_data = {"leaf-1": {"bonds": {"bond10": "swp31 swp32"}}}
        port_neighbors = {
            "leaf-1": {"swp31": "server-1", "swp1": "spine-1"},
            "leaf-10": {"swp31": "spine-2"},
        }
        self.assertEqual(build_host_set(all_data, port_neighbors), {"server-1"})

    # ── dispatch hygiene ──

    def test_trace_path_dispatch_uses_exact_parser(self):
        dispatch = self.api[self.api.index('"trace-path")'):]
        dispatch = dispatch[:dispatch.index(";;")]
        for key in ("ip", "vrf", "source"):
            self.assertIn(f"$(get_query_param {key})", dispatch)
        self.assertNotIn("grep -oE", dispatch)

    def test_caller_less_actions_are_removed(self):
        for action in (
            '"get-all-mac")',
            '"get-all-arp")',
            '"get-bond-members")',
            '"search-cached-vtep")',
            '"search-cached-lldp")',
            '"detect-vrfs")',
        ):
            self.assertNotIn(action, self.api)

    # ── run-scan launch truthfulness ──

    def _run_scan_launcher(self, *, pgrep_rc=1, ps_rc=1, launch_rc=0):
        """Run run_fabric_scan with stubbed pgrep/ps/sudo/sleep.

        launch_rc is what the backgrounded sudo stub exits with, i.e. the
        status fabric-scan.sh would propagate (75 = self-gated on a lock).
        """
        func = extract_function(self.api, "run_fabric_scan")
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "fabric-scan.sh").write_text("#!/bin/bash\n", encoding="utf-8")
            script = (
                f"NFA_DIR={shlex.quote(tmp)}\n"
                "NFA_USER=nobody\n"
                f"pgrep() {{ return {pgrep_rc}; }}\n"
                f"ps() {{ return {ps_rc}; }}\n"
                "sleep() { :; }\n"
                f"sudo() {{ return {launch_rc}; }}\n"
                + func
                + "\nrun_fabric_scan\n"
            )
            result = subprocess.run(
                ["bash", "-c", script], capture_output=True, text=True, check=False
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_run_scan_reports_self_gated_scan_as_busy_not_started(self):
        # fabric-scan.sh exits 75 when the pipeline lock or another scan is
        # held; that is a no-op, not a launch failure.
        data = self._run_scan_launcher(launch_rc=75)
        self.assertFalse(data["success"])
        self.assertIs(data["started"], False)
        self.assertEqual(data["reason"], "busy")
        self.assertNotIn("failed to launch", data["error"])

    def test_run_scan_reports_real_launch_failure(self):
        data = self._run_scan_launcher(launch_rc=1)
        self.assertFalse(data["success"])
        self.assertIs(data["started"], False)
        self.assertEqual(data["reason"], "launch-failed")

    def test_run_scan_reports_live_launch_as_started(self):
        data = self._run_scan_launcher(ps_rc=0)
        self.assertTrue(data["success"])
        self.assertIs(data["started"], True)

    def test_run_scan_instant_clean_exit_is_not_a_failure(self):
        data = self._run_scan_launcher(launch_rc=0)
        self.assertTrue(data["success"])
        self.assertIs(data["started"], True)

    def test_run_scan_already_running_branch_reports_reason(self):
        data = self._run_scan_launcher(pgrep_rc=0)
        self.assertFalse(data["success"])
        self.assertIs(data["started"], False)
        self.assertEqual(data["reason"], "already-running")

    def _run_scan_pgrep_pattern(self):
        func = extract_function(self.api, "run_fabric_scan")
        marker = "local scan_pattern='"
        start = func.index(marker) + len(marker)
        return func[start:func.index("'", start)]

    def test_run_scan_uses_anchored_pgrep_pattern(self):
        func = extract_function(self.api, "run_fabric_scan")
        self.assertIn('pgrep -f "$scan_pattern"', func)
        self.assertNotIn('pgrep -f "fabric-scan.sh"', func)

    def test_run_scan_pgrep_pattern_matches_only_live_scan_processes(self):
        pattern = self._run_scan_pgrep_pattern()
        for cmdline in (
            "bash /opt/nfa/fabric-scan.sh",
            "bash ./fabric-scan.sh",
            "sudo -n -u nfa /usr/bin/bash -c NFA_FABRIC_SCAN_FORCE=1 exec nohup bash \"$1\" nfa /opt/nfa/fabric-scan.sh",
        ):
            self.assertIsNotNone(re.search(pattern, cmdline), cmdline)
        for cmdline in (
            # cron's sh -c wrapper sleeps 30s before dispatch; matching it
            # made run-scan claim "already in progress" with no scan running.
            "/bin/sh -c /bin/sleep 30 && cd /opt/nfa && ./fabric-scan.sh >/dev/null 2>&1",
            "tail -f /tmp/fabric-scan.log",
            "vi /opt/nfa/fabric-scan.sh.bak",
            "bash /opt/nfa/fabric-scanXsh",
        ):
            self.assertIsNone(re.search(pattern, cmdline), cmdline)

    # ── UI contracts ──

    def test_search_page_route_renderer_keeps_warnings(self):
        renderer = self.search_html[self.search_html.index("function renderRouteTable"):]
        renderer = renderer[:renderer.index("// ============ LLDP NEIGHBORS")]
        self.assertIn("let html = renderDataWarnings(data);", renderer)
        self.assertIn("html += '<table class=\"data-table\" id=\"routeTable0\">", renderer)
        self.assertNotIn("html = '<table", renderer)

    def test_search_page_has_run_scan_button_and_live_filter(self):
        self.assertIn('id="runScanBtn"', self.search_html)
        self.assertIn("action=run-scan", self.search_html)
        self.assertIn("function runFabricScan()", self.search_html)
        self.assertIn("function applyLiveFilter(tab)", self.search_html)

    def test_tracepath_supports_url_params_and_dst_vrf_detection(self):
        self.assertIn("function applyUrlParams()", self.tracepath_html)
        self.assertIn("params.get('source_ip')", self.tracepath_html)
        self.assertIn("params.get('dst_vrf')", self.tracepath_html)
        self.assertIn("async function detectDstVrfs()", self.tracepath_html)
        self.assertIn("function cancelDstVrfDetection()", self.tracepath_html)


if __name__ == "__main__":
    unittest.main()
