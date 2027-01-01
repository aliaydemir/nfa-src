#!/usr/bin/env python3
"""The page of a switch did not say what was wrong with it.

It had the number of optics and of log lines, and whoever came from an alarm went from
report to report. The maps list the findings of a switch; the Details page does now, with
the same program, from the reports without the other switches.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

import device_reports  # noqa: E402

CABLES = """Created on 2026-12-30T10:00:00+00:00
======= leaf-01 =======
Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status
swp1 Pass spine-01 swp1 spine-01 swp1 UP
swp2 Fail spine-02 swp1 spine-01 swp9 UP
swp3 {third}
swp4 No-Info spine-04 swp1 None None N/A
======= leaf-02 =======
Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status
swp1 Fail spine-01 swp2 None None DOWN
"""


class ReportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.results = self.root / "web/monitor-results"
        for folder in (self.results / "export", self.results / "summary", self.root / "nfa/lldp-results"):
            folder.mkdir(parents=True)
        write = lambda name, document: (self.results / name).write_text(json.dumps({"generated_at": 1000, **document}))
        both = lambda **row: {"rows": [{"device": leaf, **row} for leaf in ("leaf-01", "LEAF-02")]}
        write("export/bgp.json", {**both(neighbor="spine-01(swp1)", state="IDLE", health="CRITICAL"),
                                  "extra": {"evpn": {"total_vnis": 9, "isolated_vnis": [{"device": leaf, "vnis": [100102], "others": []} for leaf in ("leaf-01", "leaf-03")]}}})
        write("export/hardware.json", both(health="CRITICAL", services="frr is not running"))
        write("export/evpn-mh.json", {"rows": [{"esi": number, "device_a": a, "device_b": b, "status": "healthy"}
                                               for number, a, b in ((1, "leaf-01", "leaf-02"), (2, "leaf-02", "leaf-01"), (3, "leaf-03", "leaf-04"))]})
        write("summary/evpn-mh-summary.json", {"mlag_open": [{"switches": ["leaf-01", "leaf-02"], "severity": "critical", "cause": "peer is not alive"},
                                                             {"switches": ["leaf-03", "leaf-04"], "severity": "warning", "cause": "x"}]})
        write("export/fabric-check.json", {"rows": [{"check": check, "severity": severity, "device_a": "Leaf-01", "port_a": port, "device_b": "spine-01", "port_b": "swp1"}
                                                    for check, severity, port in (("mtu-mismatch", "critical", "swp31"), ("mtu-mismatch", "critical", "swp32"),
                                                                                  ("config-mtu-mismatch", "warning", "swp7"), ("vlan-missing", "critical", "bond1"),
                                                                                  ("maintenance-mode", "warning", "all-protocols"), ("not-the-same", "critical", "VNI 100102"),
                                                                                  ("used-twice", "critical", "router ID"), ("address-missing", "critical", "vlan102"),
                                                                                  ("rule-by-hand", "critical", "swp21"), ("not-saved", "warning", "startup.yaml"))]})
        write("export/duplicate.json", {"rows": [
            {"finding_type": "ip", "severity": severity, "address": address, "hosts": hosts} for severity, address, hosts in (
                ("CRITICAL", "10.1.1.7", "leaf-01 leaf-02"), ("WARNING", "10.1.1.8", "leaf-01"), ("CRITICAL", "10.1.1.9", "leaf-011"), ("OK", "10.1.1.10", "leaf-01"), ("CRITICAL", "x", None))]
            + [{"finding_type": "mac", "severity": "CRITICAL", "address": "02:00:00:00:00:01", "hosts": "leaf-01"}]})
        write("summary/duplicate-summary.json", {"open_loops": [{"switches": ["leaf-01", "leaf-02"], "vlans": ["VLAN 100"], "macs": 30},
                                                                {"switches": ["leaf-03", "leaf-04"], "vlans": ["VLAN 200"], "macs": 30}]})
        write("export/pfc-ecn.json", {"rows": [{"device": device, "interface": f"swp{port}", "loss_delta": lost} for device, port, lost in (
            ("leaf-01", 5, 1_200_000), ("leaf-01", 6, 0), ("leaf-01", 7, None), ("leaf-01", 8, 34), ("leaf-02", 5, 9))]})
        (self.results / "log_summary.json").write_text(json.dumps({"timestamp": "2026-12-30T10:00:00+00:00", "messages": ["much"],
                                                                   "device_counts": {"leaf-01": {"critical": 2}, "leaf-02": {"critical": 9}}}))
        self.cables("Fail spine-03 swp1 None None DOWN")

    def cables(self, third):
        (self.root / "nfa/lldp-results/lldp_results.ini").write_text(CABLES.format(third=third))

    def ask(self, device):
        answer = subprocess.run([sys.executable, ROOT / "nfa/device_reports.py", self.root / "web", self.root / "nfa", device],
                                capture_output=True, text=True, check=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        return json.loads(answer.stdout)

    def test_only_the_rows_of_the_switch(self):
        answer = self.ask("leaf-01")
        reports = answer["reports"]
        self.assertEqual(sorted(reports), ["bgp", "duplicate", "fabric", "hardware", "logs", "mh", "mlag", "pfc"])
        self.assertEqual(([row["address"] for row in reports["duplicate"]["rows"]], [loop["vlans"] for loop in reports["duplicate"]["open_loops"]]),
                         (["10.1.1.7", "10.1.1.8", "10.1.1.10"], [["VLAN 100"]]))
        self.assertEqual({row["device"] for row in reports["pfc"]["rows"]}, {"leaf-01"})
        self.assertEqual({row["device"] for name in ("bgp", "hardware") for row in reports[name]["rows"]}, {"leaf-01"})
        self.assertEqual(reports["bgp"]["extra"], {"evpn": {"isolated_vnis": [{"device": "leaf-01", "vnis": [100102], "others": []}]}})
        self.assertEqual([row["esi"] for row in reports["mh"]["rows"]], [1, 2])
        self.assertEqual([pair["switches"] for pair in reports["mlag"]["mlag_open"]], [["leaf-01", "leaf-02"]])
        self.assertEqual(reports["logs"], {"timestamp": "2026-12-30T10:00:00+00:00", "device_counts": {"leaf-01": {"critical": 2}}})
        self.assertEqual(answer["wiring"], {"problems": 2, "missing": True})
        self.assertEqual(self.ask("LEAF-02")["reports"]["bgp"]["rows"][0]["device"], "LEAF-02")

    def test_a_bond_without_a_backup_is_told_on_the_switch_that_is_left(self):
        (self.results / "export/evpn-mh.json").write_text(json.dumps({"rows": [
            {"esi": 1, "device_a": "leaf-02", "bond_a": "bond7", "device_b": "LEAF-01", "bond_b": "bond1", "status": "healthy"},
            {"esi": 2, "device_a": "leaf-03", "bond_a": "bond1", "device_b": "leaf-04", "bond_b": "bond1", "status": "healthy"}]}))
        lacking = lambda device: [(row["device_a"], row["port_a"]) for row in self.ask(device)["reports"]["fabric"]["rows"] if row["check"] == "vlan-missing"]
        self.assertEqual(lacking("leaf-02"), [("Leaf-01", "bond1")])
        self.assertEqual(lacking("leaf-01"), [("Leaf-01", "bond1")])        # its own finding, once
        self.assertEqual(lacking("leaf-03"), [])

    def test_a_wrong_cable_is_none_that_is_missing(self):
        self.cables("Pass spine-03 swp1 spine-03 swp1 UP")
        self.assertEqual(device_reports.wiring(self.root / "nfa/lldp-results/lldp_results.ini", "leaf-01"), {"problems": 1, "missing": False})
        self.assertEqual(device_reports.wiring(self.root / "missing.ini", "leaf-01"), {})

    def test_before_the_first_scan(self):
        for path in self.results.rglob("*.json"):
            path.unlink()
        self.assertEqual(self.ask("leaf-01")["reports"], {})

    def test_the_findings_as_the_map_writes_them(self):
        """The answer through html/topology/v2-details.js, as the page does it."""
        program = ("const D = require(process.argv[1]), a = JSON.parse(require('fs').readFileSync(0, 'utf8')); "
                   "const d = D.device(D.index(a.reports), 'leaf-01', a.wiring); console.log(JSON.stringify([d.level, d.findings.map(f => [f.level, f.text])]));")
        found = subprocess.run(["node", "-e", program, ROOT / "html/topology/v2-details.js"], input=json.dumps(self.ask("leaf-01")),
                               capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(found), ["crit", [
            ["crit", "2 links with a wiring problem"], ["crit", "BGP: 1 critical of 1 session"], ["crit", "VNI 100102 reaches no other switch"],
            ["crit", "Hardware health critical: frr is not running"], ["crit", "MLAG with leaf-02: peer is not alive"],
            ["crit", "MTU mismatch on swp31, swp32"], ["warn", "Running MTU is not the configured one on swp7"],
            ["crit", "VLAN missing on bond1"], ["warn", "In maintenance mode: all-protocols"],
            ["crit", "Not as on the other switches: VNI 100102"], ["crit", "Also of another switch: router ID"],
            ["crit", "Address missing on vlan102"], ["crit", "Firewall rule typed by hand on swp21"], ["warn", "Applied and not saved: startup.yaml"], ["crit", "Duplicate IP 10.1.1.7"],
            ["crit", "Possible loop in VLAN 100 with leaf-02"], ["crit", "1,200,034 packets discarded on swp5, swp8"], ["warn", "2 critical log messages"]]])

    def test_the_action_takes_a_name_and_nothing_else(self):
        api = (ROOT / "html/fabric-api.sh").read_text(encoding="utf-8")
        body = api[api.index("    get-device-reports)\n"):api.index("    get-device-data)\n")]
        body = body[body.index("\n") + 1:body.rindex("        ;;")].replace("/usr/local/bin/nfa-config", str(self.root / "none"))
        ask = lambda query: json.loads(subprocess.run(["bash", "-c", body], capture_output=True, text=True, env={
            **os.environ, "QUERY_STRING": query, "WEB_ROOT": str(self.root / "web"), "NFA_DIR": str(ROOT / "nfa")}).stdout)
        self.assertTrue(ask("action=get-device-reports&device=leaf-01")["success"])
        self.assertTrue(ask("action=get-device-reports&device=leaf-01%28R5%29")["success"])
        for name in ("", "..%2Fx", "a%20b", "-x", "a%3Bid"):
            self.assertEqual(ask("device=" + name), {"success": False, "error": "Invalid device name format"})


if __name__ == "__main__":
    unittest.main()
