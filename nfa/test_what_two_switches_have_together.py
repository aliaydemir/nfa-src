#!/usr/bin/env python3
"""A MAC address at two switches was red on a page, and no message said a word of it.

The Timeline had nothing of it either, nor of an IP address that two machines answer for, a loop or
a critical segment of EVPN Multihoming. Each begins and ends now, on every switch that has a part in
it. A server that is moved is at two switches for a moment: the MAC counts when a second scan sees it.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check_alerts  # noqa: E402
import device_reports  # noqa: E402
import problem_events  # noqa: E402
import test_a_fault_that_comes_and_goes as faults  # noqa: E402
import test_audit_dup_fdb_edge_ports as fixture  # noqa: E402

ONE, TWO = "0c:42:a1:00:00:07", "0c:42:a1:00:00:08"


class MacTests(fixture.FabricFixture):
    def scan(self, minute, **macs):
        """One collection at that minute and its report; ``macs``: {switch: [(MAC, port)]}. What counts as "MAC: places"."""
        self.switches = {}
        for name in ("leaf_a", "leaf_b", "leaf_c"):
            self.switch(name.replace("_", "-"), *(fixture.fdb(address, port) for address, port in macs.get(name, ())))
        self.lldp({name: {port: fixture.link(f"server-{name}-{port}", "eth1") for port in ("swp7", "swp9")} for name in self.switches})
        self._write_inputs()
        when = time.time() - 1500 + 60 * minute
        for path in self.dup_dir.iterdir():
            os.utime(path, (when, when))
        analyzer = fixture.DuplicateAnalyzer(str(self.root / "monitor-results"))
        analyzer.parse_all()
        self.report(analyzer)
        self.summary = json.loads((self.root / "monitor-results/summary/duplicate-summary.json").read_text())
        self.confirmed = self.summary["confirmed_mac_total"]
        return [f"{' '.join(item['macs'])} ({item['count']}) {'/'.join(item['vlans'])}: {', '.join(' '.join(place) for place in item['places'])}" for item in self.summary["open_macs"]]

    def test_it_counts_when_a_second_scan_sees_it(self):
        twice = {"leaf_a": [(ONE, "swp7")], "leaf_b": [(ONE, "swp9")]}
        self.assertEqual((self.scan(0), self.confirmed), ([], 0))
        self.assertEqual((self.scan(5, **twice), self.confirmed), ([], 1))       # the page has it at once
        self.assertEqual(self.scan(6, **twice), [])                             # two looks at one moment
        self.assertEqual(self.scan(15, **twice), [f"{ONE} (1) VLAN 20: leaf-a swp7, leaf-b swp9"])
        self.assertEqual(self.summary["fdb_read"], ["leaf-a", "leaf-b", "leaf-c"])
        self.assertEqual((self.scan(20), self.summary["mac_looks"]), ([], {}))

    def test_a_virtual_mac_where_no_vni_connects_the_vlans(self):
        """VRRP makes the MAC of the number of the group: the firewalls of two racks have one, and 10 is taken often."""
        virtual = {"leaf_a": [("00:00:5e:00:01:0a", "swp7")], "leaf_b": [("00:00:5e:00:01:0a", "swp9")]}
        self.assertEqual([(self.scan(minute, **virtual), self.confirmed) for minute in (0, 10, 20)], [([], 0)] * 3)

    def test_two_halls_that_no_session_connects(self):
        twice = {"leaf_a": [(ONE, "swp7")], "leaf_b": [(ONE, "swp9")]}
        path = self.root / "monitor-results/summary/evpn-summary.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        for fabrics, found in (({"leaf-a": "one", "leaf-b": "two"}, 0), ({"leaf-a": "one", "leaf-b": "one"}, 1), ({"leaf-a": "one"}, 1)):
            path.write_text(json.dumps({"fabrics": fabrics}))
            self.scan(0, **twice)
            self.assertEqual(self.confirmed, found)

    def test_machines_that_move_are_none(self):
        """Each scan another one of them is at both switches."""
        self.assertEqual([self.scan(5 * n, leaf_a=[(fixture.mac(n), "swp7")], leaf_b=[(fixture.mac(n), "swp7")]) for n in range(5)], [[]] * 5)

    def test_thirty_of_them_at_the_same_ports_are_one(self):
        many = [(fixture.mac(n), "swp7") for n in range(8)]
        self.scan(0, leaf_a=many, leaf_b=many, leaf_c=[(TWO, "swp9")])
        self.assertEqual(self.scan(10, leaf_a=many + [(TWO, "swp9")], leaf_b=many, leaf_c=[(TWO, "swp9")]),
                         [f"{fixture.mac(0)} {fixture.mac(1)} {fixture.mac(2)} (8) VLAN 20: leaf-a swp7, leaf-b swp7"])


def macs(*places, count=1):
    return {"places": [list(place) for place in places], "vlans": ["VLAN 102"], "macs": ["02:00:00:00:00:01"], "count": count}


AT_TWO = macs(("leaf-03", "swp20"), ("leaf-04", "swp20"))


class MessageTests(faults.Site):
    def duplicate(self, *found, read=faults.LEAVES):
        return {"duplicate": {"open_loops": [], "loops_read": read, "open_macs": list(found), "fdb_read": read}}

    def test_the_summary_names_the_mac_and_its_ports(self):
        self.scan(0)
        [(_minute, severity, lines)] = self.scan(10, self.duplicate(AT_TWO))
        self.assertEqual((severity, lines[0]), ("CRITICAL", "[CRITICAL] Duplicate MAC 02:00:00:00:00:01 in VLAN 102: leaf-03 swp20, leaf-04 swp20"))
        self.assertEqual(self.scan(20, self.duplicate(AT_TWO)), [])
        # Another one is news, and stands in front
        [(_minute, _severity, lines)] = self.scan(90, self.duplicate(AT_TWO, macs(("leaf-05", "swp1"), ("leaf-06", "swp2"), count=12)))
        self.assertEqual(lines[0], "[CRITICAL] Duplicate MAC 02:00:00:00:00:01 (+11 more) in VLAN 102: leaf-05 swp1, leaf-06 swp2; 02:00:00:00:00:01 in VLAN 102: leaf-03 swp20, leaf-04 swp20")

    def test_the_message_of_the_immediate_mode(self):
        sent = []
        for read, found, told in ((faults.LEAVES, [AT_TWO], ("CRITICAL", "Duplicate MAC Address", "The same MAC address at a server port of two switches: "
                                                            "02:00:00:00:00:01 in VLAN 102: leaf-03 swp20, leaf-04 swp20. See the Duplicates page.")),
                                  (faults.LEAVES, [AT_TWO], None), (["leaf-03"], [], None),       # leaf-04 was not read
                                  (faults.LEAVES, [], ("RECOVERED", "Duplicate MAC Addresses Gone", "No MAC address is at a server port of two switches any more. See the Duplicates page."))):
            (self.root / "notifications.yaml").write_text("notifications: {enabled: true, slack: {enabled: true, webhook: 'https://example.invalid/x'}}\nfrequency: {min_interval_minutes: 0, send_recovery: true}\n")
            (self.root / "monitor-results/summary/duplicate-summary.json").write_text(json.dumps({"collection_status": "current", "generated_at": time.time(), **self.duplicate(*found, read=read)["duplicate"]}))
            checker, before = check_alerts.NFAAlerts(self.root), len(sent)
            checker.get_inventory_devices = lambda: list(faults.LEAVES)
            checker.send_notification = lambda title, message, severity, device, alert_type="": (sent.append((severity, title, message)) or True)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(checker.check_mac_alerts())
            self.assertEqual(sent[before:], [told] if told else [])


class TimelineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.results, self.lldp, self.minute = Path(temporary.name) / "monitor-results", Path(temporary.name) / "lldp-results", 0
        for folder in (self.results / "summary", self.results / "export", self.lldp):
            folder.mkdir(parents=True)

    def scan(self, read=faults.LEAVES, segments=(), unread=(), **found):
        """The events that this scan adds: (severity, switch, object, kind, text)."""
        self.minute += 10
        now = int(time.time()) - 86400 + 60 * self.minute
        for name, document in (("duplicate", {"open_loops": [], "loops_read": list(read), "open_macs": [], "active_ip_places": {}, "fdb_read": list(read), **found}),
                               ("evpn-mh", {"es_open": list(segments), "es_read": list(read), "es_unread": list(unread)})):
            (self.results / f"summary/{name}-summary.json").write_text(json.dumps({"generated_at": now, **document}))
        before = self.events()
        problem_events.run(self.results, self.lldp, set(faults.LEAVES))
        return [event[1:] for event in self.events() if event not in before]

    def events(self):
        return sorted((event["ts"], event["severity"], event["device"], event["object"], event["kind"], event["detail"])
                      for path in (self.results / "events").glob("*.json") for event in json.loads(path.read_text())["events"])

    def test_a_mac_and_an_ip_address(self):
        twice = {"10.1.0.5 in VLAN 102": {"switches": ["leaf-01", "leaf-02"], "ports": ["leaf-01 swp1", "leaf-02 swp3"]}}
        self.assertEqual(self.scan(), [])
        self.assertEqual(self.scan(open_macs=[AT_TWO]), [
            ("critical", leaf, "swp20", "address-twice", "02:00:00:00:00:01 in VLAN 102 is at leaf-03 swp20 and at leaf-04 swp20") for leaf in ("leaf-03", "leaf-04")])
        self.assertEqual(self.scan(open_macs=[AT_TWO], active_ip_places=twice), [
            ("critical", leaf, "10.1.0.5 in VLAN 102", "address-twice", "two machines have it: leaf-01 swp1, leaf-02 swp3") for leaf in ("leaf-01", "leaf-02")])
        # It is over after three scans without it, and while leaf-04 is silent nobody knows
        self.assertEqual([self.scan(), self.scan(read=faults.LEAVES[:3]), self.scan()], [[], [], [
            ("info", leaf, "10.1.0.5 in VLAN 102", "address-once", "10.1.0.5 in VLAN 102 is all right again") for leaf in ("leaf-01", "leaf-02")]])
        self.assertEqual(self.scan(), [("info", leaf, "swp20", "address-once", "swp20 is all right again") for leaf in ("leaf-03", "leaf-04")])

    def test_a_loop(self):
        loop = {"switches": ["leaf-01", "leaf-02"], "vlans": ["VLAN 100", "VLAN 200"], "macs": 60, "frozen": 0}
        self.scan()
        text = "60 MACs of VLAN 100, VLAN 200 move between leaf-01, leaf-02"
        self.assertEqual(self.scan(open_loops=[loop]), [("critical", leaf, "loop", "loop-seen", text) for leaf in ("leaf-01", "leaf-02")])
        # Other MACs and VLANs in each scan, and one scan in between without it
        self.assertEqual([self.scan(open_loops=[{**loop, "vlans": ["VLAN 100"], "macs": 30}]), self.scan(), self.scan(open_loops=[loop])], [[]] * 3)
        self.assertEqual([self.scan(), self.scan(), self.scan()], [[], [], [("info", leaf, "loop", "loop-over", "the loop is over") for leaf in ("leaf-01", "leaf-02")]])

    def test_a_segment(self):
        segment = {"esi": "03:44:38:39:be:ef:01:00:00:07", "bond": "bond7", "cause": "leaf-02: Oper Down", "switches": ["leaf-01", "leaf-02"]}
        self.scan()
        self.assertEqual(self.scan(segments=[segment]), [
            ("critical", leaf, "bond7", "segment-critical", "bond7: leaf-02: Oper Down (leaf-01, leaf-02, 03:44:38:39:be:ef:01:00:00:07)") for leaf in ("leaf-01", "leaf-02")])
        self.assertEqual([self.scan(unread=[segment["esi"]]), self.scan(read=["leaf-01"]), self.scan(segments=[segment])], [[]] * 3)
        self.assertEqual(self.scan(), [("info", leaf, "bond7", "segment-recovered", "the segment of bond7 is all right again") for leaf in ("leaf-01", "leaf-02")])

    def test_what_is_there_at_the_first_look_has_no_beginning(self):
        self.assertEqual(self.scan(open_macs=[AT_TWO]), [])
        self.assertEqual([len(self.scan()) for _ in range(3)], [0, 0, 2])

    def test_many_addresses_of_a_switch_are_one_event(self):
        self.scan()
        many = {f"10.1.0.{n} in VLAN 102": {"switches": ["leaf-01"], "ports": []} for n in range(1, 9)}
        [(_severity, _leaf, name, _kind, text)] = self.scan(active_ip_places=many)
        self.assertEqual((name, text), ("8 addresses", "two machines have it; two machines have it; two machines have it (+5 more)"))

    def test_a_report_of_before_says_nothing(self):
        """Written by 0.1.88, before the first scan of this version."""
        (self.results / "summary/duplicate-summary.json").write_text(json.dumps({"generated_at": int(time.time()), "open_loops": []}))
        problem_events.run(self.results, self.lldp, set(faults.LEAVES))
        self.assertEqual(self.events(), [])

    def test_the_page_has_a_name_for_each(self):
        page = (HERE.parent / "html/timeline.html").read_text()
        for kind in ("address-twice", "address-once", "loop-seen", "loop-over", "segment-critical", "segment-recovered"):
            self.assertIn(f"'{kind}': '", page)
        for domain in ("duplicate", "evpn-mh"):
            self.assertIn(f"{{ domain: '{domain}',", page)
            self.assertIn(f".card-{domain} {{", page)


class DetailsTests(unittest.TestCase):
    def test_the_findings_of_a_switch(self):
        with tempfile.TemporaryDirectory() as folder:
            export = Path(folder, "export")
            export.mkdir()
            (export / "duplicate.json").write_text(json.dumps({"generated_at": 1000, "rows": [
                {"finding_type": "mac", "kind": kind, "severity": "CRITICAL", "address": address, "hosts": "leaf-03 leaf-04"}
                for kind, address in (("confirmed", "02:00:00:00:00:01"), ("mobility", "02:00:00:00:00:02"), ("confirmed", "02:00:00:00:00:03"))]}))
            reports = device_reports.reports(Path(folder), "leaf-03")
        self.assertEqual([row["address"] for row in reports["duplicate"]["rows"]], ["02:00:00:00:00:01", "02:00:00:00:00:03"])
        program = ("const D = require(process.argv[1]), a = JSON.parse(require('fs').readFileSync(0, 'utf8')); "
                   "const d = D.device(D.index(a), 'leaf-03', {}); console.log(JSON.stringify([d.level, d.findings.map(f => [f.level, f.text])]));")
        found = subprocess.run(["node", "-e", program, HERE.parent / "html/topology/v2-details.js"], input=json.dumps(reports), capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(found), ["crit", [["crit", "Duplicate MAC 02:00:00:00:00:01, 02:00:00:00:00:03"]]])


if __name__ == "__main__":
    unittest.main()
