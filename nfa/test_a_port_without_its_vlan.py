#!/usr/bin/env python3
"""A port that lost its VLAN: the link is up, and the host behind it reaches nobody.

Somebody took VLAN 102 off swp21 by hand. LLDP, the configuration and the counters of the port
were as before, so no page said a word. The switch itself has both sides: what NVUE wrote into
/etc/network/interfaces, and the table of the bridge. It is told when a second scan sees it.
"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check_alerts  # noqa: E402
import process_fabric_check_data as fabric_check  # noqa: E402
import test_a_fault_that_comes_and_goes as faults  # noqa: E402

spec = importlib.util.spec_from_file_location("lldp_validate", HERE / "lldp-validate.py")
lldp_validate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lldp_validate)

INTERFACES = """iface lo inet loopback
iface swp20
    bridge-access 102
iface swp21
    bridge-access 102
iface swp22
    bridge-access 103
iface bond1
    bridge-vids 101 103-105
    bridge-pvid 101
iface bond2
iface bond3
    bridge-vids 102
    bridge-allow-untagged no
iface vxlan48
    bridge-vlan-vni-map 101=100101 102-105=100102-100105
iface br_default
    bridge-ports swp20 swp21 swp22 bond1 bond2 bond3 swp99 vxlan48
    bridge-vlan-aware yes
    bridge-vids 101-105
    bridge-pvid 1
iface br_old
    bridge-ports swp30
"""
RUNNING = {"swp20": "102", "swp21": "102", "swp22": "103", "bond1": "101 103-105", "bond2": "1 101-105", "bond3": "102", "vxlan48": "101-105", "br_default": "1 101-105"}
STATES = {"lo": "unknown", "swp20": "up", "swp21": "up", "swp22": "up", "swp30": "up", "bond1": "up", "bond2": "up", "bond3": "up", "vxlan48": "unknown", "br_default": "up"}


def section(interfaces=INTERFACES, running=None, states=None, table=None):
    """What a switch answers; ``running``: {port: "1 10-20"}, as /sbin/bridge -compressvlans -j vlan show prints it."""
    rows = [{"ifname": port, "vlans": [
        {"vlan": int(first), **({"vlanEnd": int(last)} if last else {}), **({"flags": ["PVID", "Egress Untagged"]} if not number else {})}
        for number, (first, _, last) in enumerate(part.partition("-") for part in vlans.split())]} for port, vlans in {**RUNNING, **(running or {})}.items() if vlans]
    table = json.dumps(rows) if table is None else table
    return ("=== leaf ===\n===BRIDGE_VLANS_START===\n" + interfaces + "---\n" + "".join(
        f"{name}/operstate:{state}\n" for name, state in {**STATES, **(states or {})}.items()) + "---\n" + table + "\n\n===BRIDGE_VLANS_END===\n")


class ReadingTests(unittest.TestCase):
    def missing(self, **more):
        return {port: tuple(row.values()) for port, row in lldp_validate._parse_bridge_vlans(section(**more))["missing"].items()}

    def test_a_switch_that_is_well(self):
        self.assertEqual(lldp_validate._parse_bridge_vlans(section()),
                         {"checked": ["bond1", "bond2", "bond3", "swp20", "swp21", "swp22", "vxlan48"], "missing": {}})

    def test_what_is_missing(self):
        for port, running, said in (
                ("swp21", "", ("102", "102", "")), ("swp21", "1", ("102", "102", "1")),
                ("bond1", "101 103", ("104-105", "101,103-105", "101,103")),
                ("bond2", "101-103", ("1,104-105", "1,101-105", "101-103")),     # the VLANs of its bridge
                ("vxlan48", "101 104-105", ("102-103", "101-105", "101,104-105"))):
            with self.subTest(port=port, running=running):
                self.assertEqual(self.missing(running={port: running}), {port: said})
        self.assertEqual(self.missing(running={"swp21": "102 200"}), {})        # one more than the configuration has is no loss

    def test_a_setting_on_several_lines(self):
        """ifupdown2 joins the ports and the VNIs, and takes the first line of the VLANs."""
        text = INTERFACES.replace("bridge-ports swp20 swp21 ", "bridge-ports swp20\n    bridge-ports swp21 ").replace("=100101 102", "=100101\n    bridge-vlan-vni-map 102") \
            .replace("    bridge-vids 101 103-105\n", "    bridge-vids 101 103-105\n    bridge-vids 300\n")
        self.assertEqual(lldp_validate._parse_bridge_vlans(section(interfaces=text)), lldp_validate._parse_bridge_vlans(section()))

    def test_a_port_that_is_down_or_not_there_is_not_looked_at(self):
        self.assertEqual(self.missing(running={"swp21": ""}, states={"swp21": "down"}), {})
        self.assertNotIn("swp99", lldp_validate._parse_bridge_vlans(section())["checked"])

    def test_an_answer_that_cannot_be_read_says_nothing(self):
        for table in ("", "Error: any valid prefix is expected", "[{}]", '{"swp1": 3}', "null"):
            with self.subTest(table=table):
                self.assertIsNone(lldp_validate._parse_bridge_vlans(section(table=table)))
        self.assertIsNone(lldp_validate._parse_bridge_vlans("===PORT_MTU_START===\n===PORT_MTU_END===\n"))      # an older collector
        # A server without a bridge
        self.assertEqual(lldp_validate._parse_bridge_vlans(section(interfaces="iface eth0 inet dhcp\n", table="[]")), {"checked": [], "missing": {}})

    def test_the_command_that_asks_the_switch(self):
        """The lines of the collector, run on a machine with these files."""
        script = (HERE / "check-lldp.sh").read_text()
        lines = script[script.index("echo '===BRIDGE_VLANS_START==='"):script.index("echo '===BRIDGE_VLANS_END==='")] + "echo '===BRIDGE_VLANS_END==='"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "interfaces.d").mkdir()
            (root / "interfaces").write_text("# made by NVUE\nauto swp20\niface swp20\n\talias to host-7\n\tbridge-access 102\n    mtu 9216\n")
            (root / "interfaces.d/more.intf.old").write_text("iface swp20\n    bridge-access 7\n")
            (root / "interfaces.d/more.intf").write_text("auto br_default\niface br_default\n    bridge-ports swp20\n    bridge-vlan-aware yes\n")
            (root / "net/swp20").mkdir(parents=True)
            (root / "net/swp20/operstate").write_text("up\n")
            (root / "bridge").write_text("#!/bin/sh\n[ \"$*\" = '-compressvlans -j vlan show' ] && echo '[{\"ifname\":\"swp20\",\"vlans\":[{\"vlan\":1}]}]'\n")
            (root / "bridge").chmod(0o755)
            for old, new in (("/etc/network", folder), ("/sys/class/net", f"{folder}/net"), ("/sbin/bridge", f"{folder}/bridge")):
                self.assertIn(old, lines)
                lines = lines.replace(old, new)
            # As ssh gets it: inside double quotes
            said = subprocess.run(["bash", "-c", f'printf %s "{lines}"'], capture_output=True, text=True, check=True).stdout
            answer = subprocess.run(["sh", "-c", said], capture_output=True, text=True).stdout
        self.assertNotIn("alias", answer)
        self.assertEqual(lldp_validate._parse_bridge_vlans(answer), {"checked": ["swp20"], "missing": {"swp20": {"missing": "102", "configured": "102", "running": "1"}}})


LACKS = {"swp21": {"missing": "102", "configured": "102", "running": ""}}


class Fabric(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root, self.now, self.number = Path(temporary.name), int(time.time()), 0
        (self.root / "configs").mkdir()

    def scan(self, missing=None, again=False, minutes=10, checked=("swp20", "swp21", "bond1"), leaves=("Leaf1", "Leaf2"), old=()):
        """One LLDP collection and the analysis; ``missing``: {leaf: {port: what it lacks}}. The findings: [(leaf, port, text)]."""
        self.now += 60 * minutes
        self.number += not again
        sidecar = self.root / "lldp_neighbors.json"
        sidecar.write_text(json.dumps({
            "version": 1, "created": "2026-12-30 18-20-00", "scan_id": f"{self.number:032x}", "neighbors": {},
            "ports": {leaf: {"swp20": {"oper": "UP", "mtu": 9216}, "swp21": {"oper": "UP", "mtu": 9216}} for leaf in leaves},
            "bridge_vlans": {leaf: {"checked": list(checked), "missing": (missing or {}).get(leaf, {})} for leaf in leaves if leaf not in old}}))
        os.utime(sidecar, (self.now, self.now))
        (self.root / "lldp_results.ini").write_text(f"Created on 2026-12-30 18-20-00\n# NFA LLDP scan: {self.number:032x}\n")
        analyzer = fabric_check.FabricCheckAnalyzer(str(self.root / "monitor-results"), sidecar_path=str(sidecar), configs_dir=str(self.root / "configs"), now=self.now)
        analyzer.managed_devices = ["Leaf1", "Leaf2"]
        with contextlib.redirect_stdout(io.StringIO()):
            analyzer.analyze()
            analyzer.export_html(str(self.root / "monitor-results/fabric-check-analysis.html"))
        self.page = (self.root / "monitor-results/fabric-check-analysis.html").read_text()
        self.summary = json.loads((self.root / "monitor-results/summary/fabric-check-summary.json").read_text())
        self.rows = json.loads((self.root / "monitor-results/export/fabric-check.json").read_text())["rows"]
        self.assertEqual([self.summary["vlans_missing"], self.page.count("data-check='vlan-missing'")], [len(self.rows)] * 2)
        return [(row["device_a"], row["port_a"], row["detail"]) for row in self.rows]


class TwoScansTests(Fabric):
    FOUND = [("Leaf1", "swp21", "VLAN 102 of its configuration is not on the port")]

    def test_told_when_a_second_scan_sees_it(self):
        self.assertEqual([self.scan(), self.scan({"Leaf1": LACKS})], [[], []])
        first = self.now
        self.assertEqual([self.scan({"Leaf1": LACKS}), self.scan({"Leaf1": LACKS})], [self.FOUND, self.FOUND])
        self.assertEqual(self.summary["open_since"], [["vlan-missing", [["leaf1", "swp21"]], first]])
        self.assertRegex(self.page, r"<span class='badge badge-red'>critical</span></td><td>VLAN missing on the port</td><td>Leaf1</td><td class='mono'>swp21</td><td class='mono'>none</td>")
        self.assertRegex(self.page, r"card-critical' onclick=\"cardFilter\('vlan', this\)\"><div class='metric'>1</div><div class='metric-label'>PORTS WITHOUT THEIR VLAN")
        self.assertEqual(self.scan(), [])
        self.assertEqual((self.summary["open_checks"], self.summary["vlans_seen"], self.summary["checks_retired"]), ([], [], False))

    def test_one_scan_is_nothing(self):
        """A configuration that is just being applied."""
        for _ in range(3):
            self.assertEqual([self.scan({"Leaf1": LACKS}), self.scan()], [[], []])

    def test_one_collection_is_one_scan_however_often_it_is_analyzed(self):
        self.assertEqual([self.scan({"Leaf1": LACKS}), self.scan({"Leaf1": LACKS}, again=True), self.scan({"Leaf1": LACKS}, again=True)], [[]] * 3)
        self.assertEqual([self.scan({"Leaf1": LACKS}), self.scan({"Leaf1": LACKS}, again=True)], [self.FOUND] * 2)

    def test_a_switch_that_was_not_read(self):
        self.scan({"Leaf1": LACKS})
        self.assertEqual(self.scan(leaves=("Leaf2",)), [])
        self.assertEqual(self.scan({"Leaf1": LACKS}), self.FOUND)
        self.assertEqual(self.scan(leaves=("Leaf2",)), [])
        self.assertEqual((self.summary["open_checks"], self.summary["unverified_checks"]), ([["vlan-missing", [["leaf1", "swp21"]]]], 1))
        # Read, but without this part of the answer: nobody knows either
        self.scan(old=("Leaf1",))
        self.assertEqual(self.summary["unverified_checks"], 1)
        self.assertEqual(self.scan({"Leaf1": LACKS}), self.FOUND)

    def test_a_port_that_went_down_or_left_the_bridge_is_out_of_it(self):
        self.scan({"Leaf1": LACKS})
        self.scan({"Leaf1": LACKS})
        self.assertEqual(self.scan(checked=("swp20",)), [])
        self.assertEqual((self.summary["open_checks"], self.summary["checks_retired"]), ([], True))

    def test_a_bond_and_many_vlans(self):
        many = {"missing": ",".join(map(str, range(10, 40, 2))), "configured": "10-40", "running": ",".join(map(str, range(11, 40, 2)))}
        self.scan({"Leaf2": {"bond1": many}})
        self.assertEqual(self.scan({"Leaf2": {"bond1": many}}), [("Leaf2", "bond1", "VLANs 10,12,14,16,18,20 (+9 more) of its configuration are not on the port")])
        self.assertEqual((self.rows[0]["value_a"], self.rows[0]["value_b"]), ("11,13,15,17,19,21 (+9 more)", "10-40"))

    def test_a_port_with_802_1x_has_the_vlan_of_the_radius_server(self):
        (self.root / "configs/Leaf1.txt").write_text("nv set interface swp20-21 dot1x eap enabled\nnv set interface swp21 bridge domain br_default access 102\n")
        self.assertEqual([self.scan({"Leaf1": LACKS, "Leaf2": LACKS}) for _ in range(2)], [[], [("Leaf2", *self.FOUND[0][1:])]])

    def test_an_older_collector_compares_nothing(self):
        self.scan(old=("Leaf1", "Leaf2"))
        self.assertRegex(self.page, r"card-info noclick'><div class='metric'>N/A</div><div class='metric-label'>PORTS WITHOUT THEIR VLAN|card-info'[^>]*><div class='metric'>N/A</div><div class='metric-label'>PORTS WITHOUT THEIR VLAN")


class MessageTests(faults.Site):
    CHECK = {"fabric-check": {"open_checks": [["vlan-missing", [["leaf-02", "swp21"]]]], "vlans_missing": 1, "wiring_current": True}}

    def test_the_summary_names_the_port(self):
        self.scan(0)
        [(_minute, severity, lines)] = self.scan(10, self.CHECK)
        self.assertEqual((severity, lines[0]), ("CRITICAL", "[CRITICAL] Fabric Check: 1 port without a VLAN of its configuration (leaf-02/swp21)"))

    def test_the_message_of_the_immediate_mode(self):
        sent = []
        for checks, title, text in ((self.CHECK["fabric-check"], "VLAN Missing on a Port", r"ports without a VLAN of their configuration: 1\. .*Open checks: vlan-missing leaf-02/swp21$"),
                                    ({"open_checks": [], "vlans_missing": 0}, "Fabric Links Consistent", r"configured vs running MTU: 0\. ")):
            (self.root / "notifications.yaml").write_text("notifications: {enabled: true, slack: {enabled: true, webhook: 'https://example.invalid/x'}}\nfrequency: {min_interval_minutes: 0, send_recovery: true}\n")
            now = time.time()
            (self.root / "monitor-results/summary/fabric-check-summary.json").write_text(json.dumps(
                {"collection_status": "current", "generated_at": now, "wiring_sample_at": now, "devices_expected": 2, "devices_covered": 2, **checks, "wiring_current": True}))
            checker = check_alerts.NFAAlerts(self.root)
            checker.send_notification = lambda title, message, severity, device, alert_type="": (sent.append((title, message)) or True)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(checker.check_fabric_check_alerts())
            for marker in (self.root / "alert-states").glob("*"):
                if marker.suffix == ".again":
                    marker.unlink()
            self.assertEqual(sent[-1][0], title)
            self.assertRegex(sent[-1][1], text)
        self.assertEqual(len(sent), 2)


if __name__ == "__main__":
    unittest.main()
