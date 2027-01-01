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
import subprocess
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import process_bgp_data  # noqa: E402
import test_alert_delivery_rules as rules  # noqa: E402

HEAD = "VNI        Type VxLAN IF              # MACs   # ARPs   # Remote VTEPs  Tenant VRF      VLAN       BRIDGE\n"
OLD_HEAD = "VNI        Type VxLAN IF              # MACs   # ARPs   # Remote VTEPs  Tenant VRF\n"
SUMMARY = """
{family} Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
{rows}
Total number of neighbors {count}
"""


def sessions(family, names):
    rows = "".join(f"{name}(swp{number}) 4 65000 100 100 0 0 0 01:00:00 5 5 up\n" for number, name in enumerate(names, 1))
    return SUMMARY.format(family=family, rows=rows, count=len(names))


class VniTests(rules.AlertSite):
    def setUp(self):
        super().setUp()
        self.results = self.root / "monitor-results"
        for folder in ("bgp-data", "evpn-data", "dup-data", "evpn-mh-data"):
            (self.results / folder).mkdir(parents=True, exist_ok=True)
        self.clock = 1_750_000_000

    def scan(self, vnis, vtep=None, peers=None, unread=(), old=False, routers=None, no_bgp=(), type3=9, minutes=10, dup=True):
        """vnis: {leaf: {VNI: remote VTEPs}}; every leaf has an EVPN session with a spine, those of ``peers`` if they are
        there, and one for IPv4 alone with its router. A scan every ten minutes."""
        self.clock += 60 * minutes
        for path in self.results.glob("*-data/*.txt"):
            path.unlink()
        for number, (leaf, table) in enumerate(vnis.items(), 1):
            if leaf in unread:
                continue
            spines, router = (peers or {}).get(leaf, "spine-01"), (routers or {}).get(leaf)
            spines = [spines] if isinstance(spines, str) else spines or []
            (self.results / f"bgp-data/{leaf}_bgp.txt").write_text("" if leaf in no_bgp else sessions(
                "IPv4 Unicast", spines + [router] * bool(router)) + sessions("L2VPN EVPN", spines))
            (self.results / f"evpn-data/{leaf}_evpn.txt").write_text("=== EVPN VNI SUMMARY ===\n" + (OLD_HEAD if old else HEAD) + "".join(
                f"{vni:<10} L2   vxlan48               4        4        {remote:<15} RED" + ("\n" if old else f"             {vni % 1000:<10} br_default\n")
                for vni, remote in table.items())
                + "104001     L3   vxlan48               7        7        n/a             RED             4001       br_default\n"
                + "=== EVPN TYPE COUNTS ===\n__NFA_EVPN_ROUTE_COUNT__:2:4\n" + f"__NFA_EVPN_ROUTE_COUNT__:3:{type3}\n" * (type3 is not None)
                + "__NFA_EVPN_ROUTE_COUNT__:5:4\n")
            address = (vtep or {}).get(leaf, f"10.0.0.{number}")
            if dup:
                (self.results / f"dup-data/{leaf}_dup.txt").write_text(
                    f"=== DUP VNI MAP ===\n=== DUP SELF ===\n Local VTEP IP: {address}\n  Local Vtep Ip: {address}\n=== DUP ARP ===\n Local VTEP IP: 10.9.9.9\n")
            elif leaf in (vtep or {}):
                (self.results / f"evpn-mh-data/{leaf}_evpn_mh.txt").write_text(f'{{"status": {{"vxlanAnycast": "{address}"}}}}')
        statuses = {leaf: "FAILED" if leaf in unread else "OK" for leaf in vnis}
        with contextlib.redirect_stdout(io.StringIO()), mock.patch("time.time", lambda: self.clock), \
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
        self.rows = summary["isolated_vnis"]
        self.assertTrue(all(len(row["vnis"]) == len(row["vlans"]) and len(row["others"]) == min(4, row["others_total"]) for row in self.rows))
        return [(row["device"], vni, row["others"]) for row in self.rows for vni in row["vnis"]]

    def twice(self, *args, **more):
        self.scan(*args, **more)
        return self.scan(*args, **more)

    GOOD = {"leaf-01": {100102: 2, 100103: 1}, "leaf-02": {100102: 2, 100103: 1}, "leaf-03": {100102: 2}}
    LOST = {"leaf-01": {100102: 1, 100103: 1}, "leaf-02": {100102: 1, 100103: 1}, "leaf-03": {100102: 0}}

    def test_a_leaf_without_a_remote_vtep(self):
        self.assertEqual(self.scan(self.GOOD), [])
        self.assertEqual(self.scan(self.LOST), [])      # it may be starting
        for old in (False, True):
            self.assertEqual(self.scan(self.LOST, old=old), [("leaf-03", 100102, ["leaf-01", "leaf-02"])])
            self.assertRegex(self.page, r'<tr data-device="leaf-03" data-vnis="1"><td>leaf-03</td><td>100102</td><td>%s</td><td class="bgp-critical">none</td>'
                                        r"<td>leaf-01, leaf-02</td><td><nfa-time" % ("-" if old else "102"))
        self.assertIn('"isolated": ["leaf-03"]', self.page)
        self.assertEqual(self.scan(self.GOOD), [])

    def test_one_scan_after_a_reboot_is_no_finding(self):
        for tables in (self.GOOD, self.LOST, self.GOOD, self.LOST):
            self.assertEqual(self.scan(tables), [])
        self.assertEqual(self.scan(self.LOST, minutes=2), [])       # "Run Analysis" on the page
        self.assertEqual(self.scan(self.LOST, minutes=4), [("leaf-03", 100102, ["leaf-01", "leaf-02"])])
        self.assertEqual([event[2] for event in self.events()], ["VNI 100102 has no remote VTEP any more"])

    def test_also_when_it_was_so_before_the_first_scan(self):
        self.assertEqual(self.twice(self.LOST), [("leaf-03", 100102, ["leaf-01", "leaf-02"])])
        # Nobody knows since when
        self.assertIsNone(self.rows[0]["since"])
        self.assertRegex(self.page, r"<td>leaf-01, leaf-02</td><td>before <nfa-time")
        self.assertEqual(self.events(), [])

    def test_a_vni_of_two_leaves(self):
        """When one of them is cut off, neither has a remote VTEP, as in a pair with one VTEP address."""
        pair = {"leaf-01": {100300: 1}, "leaf-02": {100300: 1}}
        lost = {"leaf-01": {100300: 0}, "leaf-02": {100300: 0}}
        self.assertEqual(self.twice(lost), [])       # never seen otherwise
        self.assertEqual(self.scan(pair), [])
        self.assertEqual(self.twice(lost), [("leaf-01", 100300, ["leaf-02"]), ("leaf-02", 100300, ["leaf-01"])])
        # The VNI was taken off the other one
        self.assertEqual(self.scan({"leaf-01": {100300: 0}, "leaf-02": {}}), [])

    def test_an_mlag_pair_is_one_vtep(self):
        one = {"leaf-01": "10.0.0.100", "leaf-02": "10.0.0.100"}
        for dup in (True, False):       # without the duplicate analysis the MLAG data has the address
            with self.subTest(dup=dup):
                self.assertEqual(self.scan({"leaf-01": {100102: 1}, "leaf-02": {100102: 1}, "leaf-03": {100102: 1}}, one, dup=dup), [])
                # leaf-03 was removed, or the VLAN taken off it: the pair is alone with the VNI, and right
                self.assertEqual(self.twice({"leaf-01": {100102: 0}, "leaf-02": {100102: 0}}, one, dup=dup), [])
                self.assertEqual(self.twice({"leaf-01": {100102: 0}, "leaf-02": {100102: 0}, "leaf-03": {}}, one, dup=dup), [])
                self.assertEqual(self.twice({"leaf-01": {100102: 0}, "leaf-02": {100102: 1}, "leaf-03": {100102: 1}}, one, dup=dup),
                                 [("leaf-01", 100102, ["leaf-03"])])

    def test_another_fabric_with_the_same_number(self):
        other = {"dc2-leaf-01": "dc2-spine-01"}
        tables = {**self.GOOD, "dc2-leaf-01": {100102: 0}}
        self.assertEqual(self.twice(tables, peers=other), [])
        self.assertEqual(self.twice(tables, peers={"dc2-leaf-01": "spine-01"}), [("dc2-leaf-01", 100102, ["leaf-01", "leaf-02", "leaf-03"])])
        # Without a session nobody knows its fabric; that it is cut off stands in the BGP table
        self.assertEqual(self.twice({**self.GOOD, "leaf-09": {100102: 0}}, peers={"leaf-09": None}), [])

    def test_a_vlan_that_was_taken_off_in_one_of_two_fabrics(self):
        dc2 = {"dc2-leaf-01": "dc2-spine-01", "dc2-leaf-02": "dc2-spine-01"}
        self.assertEqual(self.scan({**self.GOOD, "dc2-leaf-01": {100102: 1}, "dc2-leaf-02": {100102: 1}}, peers=dc2), [])
        self.assertEqual(self.twice({**self.GOOD, "dc2-leaf-01": {100102: 0}, "dc2-leaf-02": {}}, peers=dc2), [])

    def test_two_sites_that_exchange_no_more_than_routes_between_networks(self):
        """VLAN 102 stood on both, each for itself, and was taken off the second leaf of one: "isolated", critical, for good."""
        peers = {"a-1": "spine-a", "a-2": "spine-a", "b-1": "spine-b", "b-2": "spine-b", "spine-a": "spine-b", "spine-b": "spine-a"}
        spines = {"spine-a": {}, "spine-b": {}}
        table = lambda a, b1, b2, **more: {**{leaf: {100102: a} for leaf in ("a-1", "a-2")}, "b-1": {100102: b1}, "b-2": {100102: b2} if b2 is not None else {}, **spines}
        self.assertEqual(self.twice(table(1, 1, 1), peers=peers), [])
        for _ in range(3):
            self.assertEqual(self.scan(table(1, 0, None), peers=peers), [])
        # One that carries the VLAN over both is cut off from the other site, also where its own has no other leaf with it
        self.assertEqual(self.twice(table(3, 3, 3), peers=peers), [])
        self.assertEqual(self.scan(table(1, 0, None), peers=peers), [])
        for _ in range(2):
            self.assertEqual(self.scan(table(1, 0, None), peers=peers), [("b-1", 100102, ["a-1", "a-2"])])
        # Pairs with one VTEP address each
        pairs = {"a-1": "10.0.1.1", "a-2": "10.0.1.1", "b-1": "10.0.1.2", "b-2": "10.0.1.2"}
        self.assertEqual(self.twice(table(1, 1, 1), peers=peers, vtep=pairs), [])
        self.assertEqual(self.twice(table(0, 0, 0), peers=peers, vtep=pairs), [
            ("a-1", 100102, ["b-1", "b-2"]), ("a-2", 100102, ["b-1", "b-2"]), ("b-1", 100102, ["a-1", "a-2"]), ("b-2", 100102, ["a-1", "a-2"])])

    def test_a_router_of_two_fabrics_does_not_make_them_one(self):
        """The borders of both have a session with core-a, for IPv4."""
        tables = {**self.GOOD, "border-01": {}, "dc2-border-01": {}, "dc2-leaf-01": {100102: 0}}
        peers = {"dc2-leaf-01": "dc2-spine-01", "dc2-border-01": "dc2-spine-01"}
        self.assertEqual(self.twice(tables, peers=peers, routers={"border-01": "core-a", "dc2-border-01": "core-a"}), [])
        # Over EVPN they are one fabric, and a VNI that has always been alone there is no fault
        self.assertEqual(self.twice(tables, peers={**peers, "border-01": ["spine-01", "core-a"], "dc2-border-01": ["dc2-spine-01", "core-a"]}), [])

    def test_the_same_hostnames_in_two_fabrics(self):
        """devices.yaml tells them apart; the switches call themselves spine01 in both."""
        tables = {"leaf01.dc1": {100102: 1}, "leaf02.dc1": {100102: 1}, "spine01.dc1": {}, "leaf01.dc2": {100102: 0}, "spine01.dc2": {}}
        self.assertEqual(self.twice(tables, peers={name: "leaf01" if "spine" in name else "spine01" for name in tables}), [])
        # One of them alone is the one that is meant
        one = {"leaf01.dc1": {100102: 1}, "leaf02.dc1": {100102: 1}, "leaf03.dc1": {100102: 0}, "spine01.dc1": {}}
        self.assertEqual(self.twice(one, peers={"spine01.dc1": "leaf01", "leaf01.dc1": "spine01", "leaf02.dc1": "spine01.dc1", "leaf03.dc1": "SPINE01"}),
                         [("leaf03.dc1", 100102, ["leaf01.dc1", "leaf02.dc1"])])

    def test_without_replication_to_each_vtep(self):
        """Multicast or no BUM traffic at all: a VNI without a host behind the other leaves has no remote VTEP."""
        self.scan(self.GOOD, type3=0)
        self.assertEqual(self.twice(self.LOST, type3=0), [])
        self.assertEqual(self.twice(self.LOST, type3=None), [("leaf-03", 100102, ["leaf-01", "leaf-02"])])

    def test_the_count_of_the_type_3_routes(self):
        script = (Path(__file__).resolve().parent / "monitor.sh").read_text(encoding="utf-8")
        program = re.search(r"awk '\\''(\s*/\^EVPN type-/.*?)'\\''", script, re.S)[1]
        said = subprocess.run(["awk", program], capture_output=True, text=True, input=(
            "EVPN type-3 prefix: [3]:[EthTag]:[IPlen]:[OrigIP]\n *>  [2]:[0]:[48]:[44:38:39:00:00:01]:[32]:[10.1.0.3]\n"
            " *>  [3]:[0]:[32]:[10.0.0.1]\n *=  [3]:[0]:[32]:[10.0.0.2]\n *>  [5]:[0]:[24]:[10.1.0.0]\n"))
        self.assertEqual(said.stdout.splitlines(), [f"__NFA_EVPN_ROUTE_COUNT__:{kind}:{count}" for kind, count in ((2, 1), (3, 2), (5, 1))])

    def test_a_switch_that_was_not_read_keeps_its_finding(self):
        self.scan(self.GOOD)
        self.twice(self.LOST)
        found = [("leaf-03", 100102, ["leaf-01", "leaf-02"])]
        self.assertEqual(self.scan(self.LOST, unread=("leaf-03",)), found)
        self.assertEqual(self.scan(self.LOST, no_bgp=("leaf-03",)), found)      # its sessions were not read, its VNIs were
        self.assertEqual(self.scan({name: table for name, table in self.LOST.items() if name != "leaf-03"}), [])

    def events(self):
        return [(event["device"], event["severity"], event["detail"]) for event in
                json.loads((self.results / "events/bgp.json").read_text())["events"] if event["object"] == "evpn"]

    def test_the_timeline_has_its_beginning_and_its_end(self):
        for tables in (self.GOOD, self.LOST, self.LOST, self.LOST, self.GOOD, self.LOST, self.LOST, {**self.LOST, "leaf-03": {}}):
            self.scan(tables)
        self.assertCountEqual(self.events(), [("leaf-03", "critical", "VNI 100102 has no remote VTEP any more")] * 2 + [
            ("leaf-03", "info", "VNI 100102 is no longer isolated"), ("leaf-03", "info", "VNI 100102 is not on the switch any more")])
        begun = [event["ts"] for event in json.loads((self.results / "events/bgp.json").read_text())["events"] if event["kind"] == "vni-isolated"]
        self.assertEqual(sorted(begun), [1_750_000_000 + 600 * scan for scan in (2, 6)])

    def test_two_ends_of_one_scan_are_one_event(self):
        good = {"leaf-01": {100102: 2, 100103: 2}, "leaf-02": {100102: 2, 100103: 2}, "leaf-03": {100102: 2, 100103: 2}}
        lost = {**good, "leaf-03": {100102: 0, 100103: 0}}
        for tables in (good, lost, lost, {**good, "leaf-03": {100102: 2}}):
            self.scan(tables)
        self.assertIn(("leaf-03", "info", "VNI 100102 is no longer isolated; VNI 100103 is not on the switch any more"), self.events())

    def test_a_route_reflector_that_does_not_say_its_name(self):
        real = sessions
        with mock.patch.dict(globals(), sessions=lambda family, names: real(family, names).replace("spine-01(swp1)", "10.0.0.250")):
            self.scan(self.GOOD)
            self.assertEqual(self.twice(self.LOST), [("leaf-03", 100102, ["leaf-01", "leaf-02"])])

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
        self.assertEqual([self.told(self.GOOD), self.told(self.LOST)], [[], []])
        self.assertEqual(self.told(self.LOST), [("CRITICAL", "VXLAN VNI Isolated",
                         "leaf-03: VNI 100102 (VLAN 102) reaches no other switch (leaf-01 and 1 more carry it too). See the BGP page.")])
        self.assertEqual(self.told(self.LOST), [])
        self.assertEqual(self.told(self.LOST, unread=("leaf-03",)), [])
        self.assertEqual(self.told(self.GOOD), [("RECOVERED", "VXLAN VNIs Recovered", "No VNI is isolated any more. See the BGP page.")])

    def test_the_others_of_the_first_vni_are_not_those_of_all(self):
        good = {"leaf-01": {100102: 3, 100103: 1}, "leaf-02": {100102: 3}, "leaf-03": {100102: 3}, "leaf-04": {100102: 3, 100103: 1}}
        self.told(good)
        lost = {**good, "leaf-04": {100102: 0, 100103: 0}}
        self.told(lost)
        self.assertIn(("CRITICAL", "VXLAN VNI Isolated", "leaf-01: VNI 100103 (VLAN 103) reaches no other switch (leaf-04 carries it too); "
                       "leaf-04: VNIs 100102 (VLAN 102), 100103 (VLAN 103) reach no other switch (leaf-01 and 2 more carry 100102 too). See the BGP page."),
                      self.told({**lost, "leaf-01": {100102: 2, 100103: 0}}) + self.told({**lost, "leaf-01": {100102: 2, 100103: 0}}))

    def test_a_fabric_that_falls_silent_is_one_message(self):
        vnis = [100100 + number for number in range(1, 7)]
        fabric = {f"leaf-{number:02d}": dict.fromkeys(vnis, 9) for number in range(1, 11)}
        silent = {name: dict.fromkeys(vnis, 0) for name in fabric}
        self.assertEqual([self.told(fabric), self.told(silent)], [[], []])
        found = self.told(silent)
        line = "leaf-{:02d}: VNIs 100101 (VLAN 101), 100102 (VLAN 102), 100103 (VLAN 103) (+3 more) reach no other switch ({} and 8 more carry them too)"
        self.assertEqual(found, [("CRITICAL", "VXLAN VNI Isolated", "; ".join(
            line.format(number, "leaf-02" if number == 1 else "leaf-01") for number in (1, 2, 3)) + " (+7 more). See the BGP page.")])
        # One row for each switch, with four names: 128 leaves with 100 VNIs each were 37 MB
        self.assertEqual([(row["device"], row["vnis"], row["others_total"]) for row in self.rows], [(name, vnis, 9) for name in fabric])
        self.assertIn("<td>leaf-02, leaf-03, leaf-04, leaf-05 (+5 more)</td>", self.page)


if __name__ == "__main__":
    import unittest
    unittest.main()
