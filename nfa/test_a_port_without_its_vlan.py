#!/usr/bin/env python3
"""A port that lost its VLAN: the link is up, and the host behind it reaches nobody.

Somebody took VLAN 102 off swp21 by hand. LLDP, the configuration and the counters of the port
were as before, so no page said a word. The switch itself has both sides: what NVUE wrote into
/etc/network/interfaces, and the table of the bridge. It is told when a second scan sees it.

A file that somebody writes by hand can say more than NFA reads: a template, a range, a glob, a
folder of its own, and a backup beside it that ifupdown2 never opens. A port that NFA cannot
judge from such a file was critical for good.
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

    def test_the_mtu_that_the_file_gives_each_port(self):
        file = "auto swp1\niface swp1\n    mtu 9000\n    mtu 1500\n    bridge-access 102\niface swp2\niface peerlink\n\tmtu 9202\n  %s\niface br_default\n    bridge-vlan-aware yes\n"
        self.assertEqual(lldp_validate._parse_interfaces_file(section(file % "")), ({"swp1": 9000, "peerlink": 9202}, []))
        self.assertEqual(lldp_validate._parse_interfaces_file(section("iface swp1\niface RED\n    vrf-table auto\niface mgmt\n    vrf-table 1001\n")), ({}, ["RED", "mgmt"]))
        # A template, nothing read, an older collector: nobody knows
        for unknown in (section(file % "%for port in range(1, 49):"), section(""), "=== leaf ===\n"):
            self.assertEqual(lldp_validate._parse_interfaces_file(unknown), (None, None))

    def test_a_switch_that_is_well(self):
        self.assertEqual(lldp_validate._parse_bridge_vlans(section()),
                         {"ports": ["bond1", "bond2", "bond3", "swp20", "swp21", "swp22", "swp99", "vxlan48"],
                          "checked": ["bond1", "bond2", "bond3", "swp20", "swp21", "swp22", "vxlan48"], "missing": {}})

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
        self.assertIn("swp21", lldp_validate._parse_bridge_vlans(section(states={"swp21": "down"}))["ports"])       # it is still a port of the bridge

    def test_what_somebody_writes_by_hand(self):
        port, bridge = "iface swp20\n    bridge-access 102\n", "iface br_default\n    bridge-ports {}\n    bridge-vlan-aware yes\n    bridge-vids 101-105\n"
        for name, text, answer in (
                ("a range", port.replace("swp20", "swp[20-21]") + bridge.format("swp20 swp21"), {"ports": ["swp20", "swp21"], "checked": [], "missing": {}}),
                ("a glob", port + bridge.format("glob swp20-21 swp22"), {"checked": [], "missing": {}}),
                ("a template", "%for number in range(20, 22):\niface swp${number}\n    bridge-access 102\n%endfor\n" + bridge.format("swp20 swp21"), None),
                ("with the other sign", "iface bond1\n    bridge_vids 101 103-105\n    bridge_pvid 101\n" + bridge.format("bond1").replace("bridge-", "bridge_").replace("vlan-aware", "vlan_aware"),
                 {"ports": ["bond1"], "checked": ["bond1"], "missing": {}}),
                ("the older name of bridge-vids", "iface bond1\n    bridge-trunk 101 103-105\n    bridge-pvid 101\n" + bridge.format("bond1"), {"ports": ["bond1"], "checked": ["bond1"], "missing": {}})):
            with self.subTest(name):
                self.assertEqual(lldp_validate._parse_bridge_vlans(section(interfaces=text)), answer)

    def test_the_vlan_that_a_radius_server_gave(self):
        """hostapd writes a second stanza for the port, in a file whose name sorts before that of the switch."""
        by_radius = "iface swp21\n    bridge-access 700\n"
        for running, missing in (("700", {}), ("102", {}), ("1", {"swp21": ("102", "102", "1")})):
            for text in (INTERFACES + by_radius, by_radius + INTERFACES, INTERFACES + "iface swp21 inet6 static\n"):
                if running != "700" or by_radius in text:
                    found = self.missing(interfaces=text, running={"swp21": running})
                    self.assertEqual({port: row[2] for port, row in found.items()}, {port: row[2] for port, row in missing.items()})

    def test_an_answer_that_cannot_be_read_says_nothing(self):
        for table in ("", "Error: any valid prefix is expected", "[{}]", '{"swp1": 3}', "null"):
            with self.subTest(table=table):
                self.assertIsNone(lldp_validate._parse_bridge_vlans(section(table=table)))
        self.assertIsNone(lldp_validate._parse_bridge_vlans("===PORT_MTU_START===\n===PORT_MTU_END===\n"))      # an older collector
        # A server without a bridge
        self.assertEqual(lldp_validate._parse_bridge_vlans(section(interfaces="iface eth0 inet dhcp\n", table="[]")), {"ports": [], "checked": [], "missing": {}})

    def test_the_command_that_asks_the_switch(self):
        """The lines of the collector, run on a machine with these files. It reads what ifupdown2 reads."""
        script = (HERE / "check-lldp.sh").read_text()
        lines = script[script.index("echo '===BRIDGE_VLANS_START==='"):script.index("echo '===BRIDGE_VLANS_END==='")] + "echo '===BRIDGE_VLANS_END==='"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "interfaces.d").mkdir()
            (root / "interfaces").write_text(f"# made by NVUE\nsource {folder}/interfaces.d/*.intf\nsource-directory {folder}/interfaces.d\n"
                                            "auto swp20\niface swp20\n\talias to host-7\n\tmtu 9000\n\tbridge_access 102")
            (root / "interfaces.d/more.intf.old").write_text("iface swp20\n    bridge-access 7\n")
            (root / "interfaces.d/ports").write_text("iface swp20\n    bridge-access 7\n")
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
        self.assertEqual(lldp_validate._parse_interfaces_file(answer), ({"swp20": 9000}, []))
        self.assertEqual(lldp_validate._parse_bridge_vlans(answer), {"ports": ["swp20"], "checked": ["swp20"], "missing": {"swp20": {"missing": "102", "configured": "102", "running": "1"}}})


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
        if not again:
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
        self.assertIn(f"not on the port, since {fabric_check.local_time(first)}<", self.page)
        self.assertRegex(self.page, r"card-critical' onclick=\"cardFilter\('vlan', this\)\"><div class='metric'>1</div><div class='metric-label'>PORTS WITHOUT THEIR VLAN"
                                    r"</div><div[^>]*>of 6 bridge ports that are up<")
        self.assertEqual(self.summary["vlans_lacking"], {"leaf1 swp21": "102"})
        self.assertEqual(self.scan(), [])
        self.assertEqual((self.summary["open_checks"], self.summary["vlans_seen"], self.summary["vlans_lacking"], self.summary["checks_retired"]), ([], [], {}, False))

    def test_what_the_first_scan_finds_can_be_weeks_old(self):
        """After an update from 0.1.85 the page said "since" the minute of the update."""
        self.assertEqual([self.scan({"Leaf1": LACKS}), self.scan({"Leaf1": LACKS}, minutes=1), self.scan({"Leaf1": LACKS}), self.scan({"Leaf1": LACKS})], [[], [], self.FOUND, self.FOUND])
        self.assertEqual(self.summary["open_since"], [["vlan-missing", [["leaf1", "swp21"]], 0]])
        self.assertIn("VLAN 102 of its configuration is not on the port<", self.page)
        # What another switch loses later has its time
        self.scan({"Leaf1": LACKS, "Leaf2": LACKS})
        first = self.now
        self.assertEqual(len(self.scan({"Leaf1": LACKS, "Leaf2": LACKS})), 2)
        self.assertEqual(dict((ends[0][0], since) for _kind, ends, since in self.summary["open_since"]), {"leaf1": 0, "leaf2": first})

    def test_one_scan_is_nothing(self):
        """A configuration that is just being applied."""
        for _ in range(3):
            self.assertEqual([self.scan({"Leaf1": LACKS}), self.scan()], [[], []])

    def test_one_collection_is_one_scan_however_often_it_is_analyzed(self):
        self.assertEqual([self.scan({"Leaf1": LACKS}), self.scan({"Leaf1": LACKS}, again=True), self.scan({"Leaf1": LACKS}, again=True)], [[]] * 3)
        self.assertEqual([self.scan({"Leaf1": LACKS}), self.scan({"Leaf1": LACKS}, again=True)], [self.FOUND] * 2)

    def test_two_looks_at_one_moment_are_one(self):
        """The scan falls into the moment in which a configuration is applied, and somebody presses Run Analysis."""
        self.assertEqual([self.scan({"Leaf1": LACKS}), self.scan({"Leaf1": LACKS}, minutes=1), self.scan({"Leaf1": LACKS}, minutes=2)], [[]] * 3)
        self.assertEqual(self.scan({"Leaf1": LACKS}, minutes=1), self.FOUND)

    def test_a_switch_that_was_not_read(self):
        # Two scans in a row have to see it: whoever is away in between begins anew
        self.scan({"Leaf1": LACKS})
        self.assertEqual([self.scan(leaves=("Leaf2",)), self.summary["vlans_seen"]], [[], []])
        self.assertEqual(self.scan({"Leaf1": LACKS}), [])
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
        # The number of the VLANs, not of their ranges: the loss of 200-300 beside six others was no news
        self.assertEqual(fabric_check._few_vlans("101,103,105,107,109,111,200-300,400"), "101,103,105,107,109,111 (+102 more)")

    def test_a_port_with_802_1x_has_the_vlan_of_the_radius_server(self):
        (self.root / "configs/Leaf1.txt").write_text("nv set interface swp20-21 dot1x eap enabled\nnv set interface swp21 bridge domain br_default access 102\n")
        self.assertEqual([self.scan({"Leaf1": LACKS, "Leaf2": LACKS}) for _ in range(2)], [[], [("Leaf2", *self.FOUND[0][1:])]])

    def test_an_older_collector_compares_nothing(self):
        self.scan(old=("Leaf1", "Leaf2"))
        self.assertRegex(self.page, r"card-info noclick'><div class='metric'>N/A</div><div class='metric-label'>PORTS WITHOUT THEIR VLAN|card-info'[^>]*><div class='metric'>N/A</div><div class='metric-label'>PORTS WITHOUT THEIR VLAN")


class MessageTests(faults.Site):
    CHECK = {"fabric-check": {"open_checks": [["vlan-missing", [["leaf-02", "swp21"]]]], "vlans_missing": 1, "vlans_lacking": {"leaf-02 swp21": "102"},
                              "wiring_current": True}}

    def test_the_summary_names_the_port(self):
        self.scan(0)
        [(_minute, severity, lines)] = self.scan(10, self.CHECK)
        self.assertEqual((severity, lines[0]), ("CRITICAL", "[CRITICAL] Fabric Check: 1 port without a VLAN of its configuration (leaf-02/swp21 VLAN 102)"))

    def test_the_message_of_the_immediate_mode(self):
        sent, link = [], ["mtu-mismatch", [["leaf-01", "swp1"], ["spine-01", "swp3"]]]
        one, port = self.CHECK["fabric-check"], ["vlan-missing", [["leaf-02", "bond7"]]]
        two = {**one, "open_checks": [*one["open_checks"], port], "vlans_missing": 2, "vlans_lacking": {**one["vlans_lacking"], "leaf-02 bond7": "10-19"}}
        for checks, title, text in (
                (one, "VLAN Missing on a Port", r"^leaf-02/swp21 VLAN 102: configured, and not on the port\. The host behind it does not reach that VLAN\. See the Fabric-Check"),
                (two, "VLAN Missing on a Port", r"^leaf-02/bond7 VLANs 10-19, leaf-02/swp21 VLAN 102: configured, and not on the ports\. The hosts behind them do not reach those VLANs\. See"),
                ({**two, "open_checks": [*two["open_checks"], link], "mtu_mismatches": 1}, "Fabric Link Mismatches",
                 r"^1 MTU mismatch \(leaf-01/swp1 ↔ spine-01/swp3\); 2 ports without a VLAN of their configuration \(leaf-02/bond7 VLANs 10-19, leaf-02/swp21 VLAN 102\)\. See the Fabric-Check analysis page\.$"),
                ({"open_checks": [], "vlans_missing": 0}, "Fabric Links Consistent", r"^No link that is up has a finding of Fabric Check\. See the Fabric-Check analysis page\.$"),
                (one, "VLAN Missing on a Port", "^leaf-02/swp21 VLAN 102"),
                ({"open_checks": [], "vlans_missing": 0}, "VLAN Back on the Port", r"^leaf-02/swp21 has the VLANs of its configuration again, and no other link that is up has a finding of Fabric Check\. See the Fabric-Check analysis page\.$"),
                (two, "VLAN Missing on a Port", "^leaf-02/bond7 VLANs 10-19, leaf-02/swp21 VLAN 102"),
                ({"open_checks": [], "vlans_missing": 0, "devices_covered": 1}, "VLAN Back on the Port",
                 r"^leaf-02/bond7, leaf-02/swp21 have the VLANs of their configuration again, and .* Only 1 of 2 devices were collected"),
                # The telephone shows the beginning only: "MTU mismatches: 0; speed mismatches: 1; FEC mismatches: 0; ..."
                ({"open_checks": [["speed-mismatch", link[1]], ["autoneg-mismatch", link[1]]], "speed_mismatches": 1, "autoneg_mismatches": 1}, "Fabric Link Mismatches",
                 r"^1 speed mismatch \(leaf-01/swp1 ↔ spine-01/swp3\); 1 autoneg mismatch \(leaf-01/swp1 ↔ spine-01/swp3\)\. See"),
                ({"open_checks": [], "vlans_missing": 0}, "Fabric Links Consistent", r"^No link that is up has a finding of Fabric Check\. ")):
            (self.root / "notifications.yaml").write_text("notifications: {enabled: true, slack: {enabled: true, webhook: 'https://example.invalid/x'}}\nfrequency: {min_interval_minutes: 0, send_recovery: true}\n")
            now = time.time()
            (self.root / "monitor-results/summary/fabric-check-summary.json").write_text(json.dumps(
                {"collection_status": "current", "generated_at": now, "wiring_sample_at": now, "devices_expected": 2, "devices_covered": 2, **checks, "wiring_current": True}))
            checker = check_alerts.NFAAlerts(self.root)
            checker.send_notification = lambda title, message, severity, device, alert_type="": (sent.append((title, message)) or True)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(checker.check_fabric_check_alerts())
            self.assertEqual(sent[-1][0], title)
            self.assertRegex(sent[-1][1], text)
        self.assertEqual(len(sent), 10)

    def test_of_four_ports_that_are_repaired_one_by_one_the_last_one_is_told(self):
        """Each repair was one more critical message."""
        port = lambda *numbers: {"fabric-check": {"open_checks": [["vlan-missing", [["leaf-02", f"swp{number}"]]] for number in numbers], "vlans_missing": len(numbers)}}
        told = []
        for minute, numbers in ((0, ()), (10, (1, 2, 3, 4)), (60, (2, 3, 4)), (120, (3, 4)), (180, (4,)), (190, (4, 9)), (250, ())):
            told.append([severity for _minute, severity, _text in self.scan(minute, port(*numbers), "fabric")])
        self.assertEqual(told, [[], ["CRITICAL"], [], [], [], ["CRITICAL"], ["RECOVERED"]])


if __name__ == "__main__":
    unittest.main()
