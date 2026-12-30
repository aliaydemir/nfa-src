#!/usr/bin/env python3
"""A leaf whose VXLAN interface is down is cut off, and BGP is up.

Its hosts of VLAN 102 reached nobody behind the other leaves. Two scans showed nothing: the
sessions were established and the leaf still had its 15 VNIs. "show evpn vni" said it all the
time: no remote VTEP, where the others had two.
"""

import contextlib
import io
import json
import re
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import process_bgp_data  # noqa: E402
import test_alert_delivery_rules as rules  # noqa: E402

HEAD = "VNI        Type VxLAN IF              # MACs   # ARPs   # Remote VTEPs  Tenant VRF      VLAN       BRIDGE\n"
OLD_HEAD = "VNI        Type VxLAN IF              # MACs   # ARPs   # Remote VTEPs  Tenant VRF\n"
SUMMARY = """
IPv4 Unicast Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
{rows}
Total number of neighbors {count}
"""


class VniTests(rules.AlertSite):
    def setUp(self):
        super().setUp()
        self.results = self.root / "monitor-results"
        for folder in ("bgp-data", "evpn-data", "dup-data"):
            (self.results / folder).mkdir(parents=True, exist_ok=True)

    def scan(self, vnis, vtep=None, peers=None, unread=(), old=False, mode=None):
        """vnis: {leaf: {VNI: remote VTEPs}}; every leaf has a session with a spine, that of ``peers`` if it is there."""
        for path in self.results.glob("*-data/*.txt"):
            path.unlink()
        for number, (leaf, table) in enumerate(vnis.items(), 1):
            if leaf in unread:
                continue
            spine = (peers or {}).get(leaf, "spine-01")
            (self.results / f"bgp-data/{leaf}_bgp.txt").write_text(SUMMARY.format(
                rows=f"{spine}(swp1) 4 65000 100 100 0 0 0 01:00:00 5 5 up\n" if spine else "", count=bool(spine) + 0))
            (self.results / f"evpn-data/{leaf}_evpn.txt").write_text("=== EVPN VNI SUMMARY ===\n" + (OLD_HEAD if old else HEAD) + "".join(
                f"{vni:<10} L2   vxlan48               4        4        {remote:<15} RED" + ("\n" if old else f"             {vni % 1000:<10} br_default\n")
                for vni, remote in table.items())
                + "104001     L3   vxlan48               7        7        n/a             RED             4001       br_default\n"
                + "=== EVPN TYPE COUNTS ===\n__NFA_EVPN_ROUTE_COUNT__:2:4\n__NFA_EVPN_ROUTE_COUNT__:5:4\n")
            address = (vtep or {}).get(leaf, f"10.0.0.{number}")
            (self.results / f"dup-data/{leaf}_dup.txt").write_text(
                f"=== DUP VNI MAP ===\n=== DUP SELF ===\n Local VTEP IP: {address}\n  Local Vtep Ip: {address}\n=== DUP ARP ===\n Local VTEP IP: 10.9.9.9\n")
        statuses = {leaf: "FAILED" if leaf in unread else "OK" for leaf in vnis}
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(process_bgp_data, "read_asset_snapshot", return_value=(statuses, 1.0, True)), \
                mock.patch.object(process_bgp_data, "asset_snapshot_is_valid", return_value=True), \
                mock.patch.object(process_bgp_data, "asset_snapshot_is_authoritative", return_value=True), \
                mock.patch.object(process_bgp_data, "is_current_collection", return_value=True), \
                mock.patch.object(process_bgp_data, "get_collection_problem", side_effect=lambda path, host, *a, **k: host in unread and "x"):
            self.assertIsNotNone(process_bgp_data.process_bgp_data_files(str(self.results / "bgp-data")))
        self.page = (self.results / "bgp-analysis.html").read_text()
        summary = json.loads((self.results / "summary/evpn-summary.json").read_text())
        self.assertEqual(summary["isolated_switches"], len({row["device"] for row in summary["isolated_vnis"]}))
        self.assertEqual('id="isolated-vnis"' in self.page, bool(summary["isolated_vnis"]))
        return [(row["device"], row["vni"], row["others"]) for row in summary["isolated_vnis"]]

    GOOD = {"leaf-01": {100102: 2, 100103: 1}, "leaf-02": {100102: 2, 100103: 1}, "leaf-03": {100102: 2}}
    LOST = {"leaf-01": {100102: 1, 100103: 1}, "leaf-02": {100102: 1, 100103: 1}, "leaf-03": {100102: 0}}

    def test_a_leaf_without_a_remote_vtep(self):
        self.assertEqual(self.scan(self.GOOD), [])
        for old in (False, True):
            self.assertEqual(self.scan(self.LOST, old=old), [("leaf-03", 100102, ["leaf-01", "leaf-02"])])
            self.assertRegex(self.page, r"<tr><td>leaf-03</td><td>100102</td><td>%s</td><td class=\"bgp-critical\">none</td><td>leaf-01, leaf-02</td><td><nfa-time" % ("-" if old else "102"))
        self.assertIn('"isolated": ["leaf-03"]', self.page)
        self.assertEqual(self.scan(self.GOOD), [])

    def test_also_when_it_was_so_before_the_first_scan(self):
        self.assertEqual(self.scan(self.LOST), [("leaf-03", 100102, ["leaf-01", "leaf-02"])])

    def test_a_vni_of_two_leaves(self):
        """When one of them is cut off, neither has a remote VTEP, as in a pair with one VTEP address."""
        pair = {"leaf-01": {100300: 1}, "leaf-02": {100300: 1}}
        lost = {"leaf-01": {100300: 0}, "leaf-02": {100300: 0}}
        self.assertEqual(self.scan(lost), [])       # never seen otherwise
        self.assertEqual(self.scan(pair), [])
        self.assertEqual(self.scan(lost), [("leaf-01", 100300, ["leaf-02"]), ("leaf-02", 100300, ["leaf-01"])])
        # The VNI was taken off the other one
        self.assertEqual(self.scan({"leaf-01": {100300: 0}, "leaf-02": {}}), [])

    def test_an_mlag_pair_is_one_vtep(self):
        one = {"leaf-01": "10.0.0.100", "leaf-02": "10.0.0.100"}
        self.assertEqual(self.scan({"leaf-01": {100102: 1}, "leaf-02": {100102: 1}, "leaf-03": {100102: 1}}, one), [])
        # leaf-03 was removed: the pair is alone with the VNI, and right
        self.assertEqual(self.scan({"leaf-01": {100102: 0}, "leaf-02": {100102: 0}}, one), [])
        self.assertEqual(self.scan({"leaf-01": {100102: 0}, "leaf-02": {100102: 1}, "leaf-03": {100102: 1}}, one), [("leaf-01", 100102, ["leaf-03"])])

    def test_another_fabric_with_the_same_number(self):
        other = {"dc2-leaf-01": "dc2-spine-01"}
        tables = {**self.GOOD, "dc2-leaf-01": {100102: 0}}
        self.assertEqual(self.scan(tables, peers=other), [])
        self.assertEqual(self.scan(tables, peers={"dc2-leaf-01": "spine-01"}), [("dc2-leaf-01", 100102, ["leaf-01", "leaf-02", "leaf-03"])])
        # Without a session nobody knows its fabric; that it is cut off stands in the BGP table
        self.assertEqual(self.scan({**self.GOOD, "leaf-09": {100102: 0}}, peers={"leaf-09": None}), [])

    def test_a_switch_that_was_not_read_keeps_its_finding(self):
        self.scan(self.GOOD)
        self.scan(self.LOST)
        self.assertEqual(self.scan(self.LOST, unread=("leaf-03",)), [("leaf-03", 100102, ["leaf-01", "leaf-02"])])
        self.assertEqual(self.scan({name: table for name, table in self.LOST.items() if name != "leaf-03"}), [])

    def events(self):
        return [(event["device"], event["severity"], event["detail"]) for event in
                json.loads((self.results / "events/bgp.json").read_text())["events"] if event["object"] == "evpn"]

    def test_the_timeline_has_its_beginning_and_its_end(self):
        for tables in (self.GOOD, self.LOST, self.LOST, self.GOOD):
            self.scan(tables)
        self.assertCountEqual(self.events(), [("leaf-03", "critical", "VNI 100102 has no remote VTEP any more"),
                                              ("leaf-03", "info", "VNI 100102 is no longer isolated")])

    def told(self, vnis, summary=False, **more):
        self.scan(vnis, **more)
        checker = self.alerts()
        checker.send_notification = lambda title, message, severity, device, alert_type="": (self.sent.append((severity, title, message)) or True)
        checker.run_manifest = {"skipped": [], "analyses": []}
        checker.get_inventory_devices = lambda: list(vnis)
        before = len(self.sent)
        self.assertTrue(checker.check_vni_alerts())
        self.age_delivery("_fabric", "evpn_vni", 3600)
        return self.sent[before:]

    def test_one_message_names_the_switch_and_who_else_has_the_vni(self):
        self.assertEqual(self.told(self.GOOD), [])
        self.assertEqual(self.told(self.LOST), [("CRITICAL", "VXLAN VNI Isolated",
                         "leaf-03: VNI 100102 (VLAN 102) reaches no other switch (leaf-01 and 1 more carry it too). See the BGP page.")])
        self.assertEqual(self.told(self.LOST), [])
        self.assertEqual(self.told(self.LOST, unread=("leaf-03",)), [])
        self.assertEqual(self.told(self.GOOD), [("RECOVERED", "VXLAN VNIs Recovered", "No VNI is isolated any more. See the BGP page.")])

    def test_a_fabric_that_falls_silent_is_one_message(self):
        vnis = [100100 + number for number in range(1, 7)]
        fabric = {f"leaf-{number:02d}": dict.fromkeys(vnis, 9) for number in range(1, 11)}
        self.assertEqual(self.told(fabric), [])
        found = self.told({name: dict.fromkeys(vnis, 0) for name in fabric})
        line = "leaf-{:02d}: VNIs 100101 (VLAN 101), 100102 (VLAN 102), 100103 (VLAN 103) (+3 more) reach no other switch ({} and 8 more carry them too)"
        self.assertEqual(found, [("CRITICAL", "VXLAN VNI Isolated", "; ".join(
            line.format(number, "leaf-02" if number == 1 else "leaf-01") for number in (1, 2, 3)) + " (+7 more). See the BGP page.")])


if __name__ == "__main__":
    import unittest
    unittest.main()
