#!/usr/bin/env python3
"""What the pages show in red is told in Slack as well.

An EVPN Multihoming segment without a DF sent no message in any mode. A VRF without its
BGP routes and a link with two MTUs were told in immediate mode only: the summary, which
is what NFA is installed with, called the network healthy. A loop between two leaves was
thirty red rows on one page.
"""

import contextlib
import io
import json
import sys
from collections import defaultdict
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Imported as modules: their test classes would run a second time here
import process_evpn_mh_data as evpn_mh  # noqa: E402
import test_alert_delivery_rules as rules  # noqa: E402
import test_evpn_mh_analyzer as segments  # noqa: E402

PAIR = ("leaf-05", "leaf-06")
ESI = "03:44:38:39:ff:06:08:00:00:24"
CRITICAL = ("CRITICAL", "EVPN Multihoming Segment Critical",
            "leaf-05 / leaf-06 bond_1_14_18: no active PE is DF. See the EVPN-MH page.")
RECOVERED = ("RECOVERED", "EVPN Multihoming Segments Recovered", "No segment is critical any more. See the EVPN-MH page.")


def pair(first=True, second=False, unread=()):
    """The two switches of a segment, each with whether it is the DF."""
    return {name: segments.snapshot(name, df=df) for name, df in zip(PAIR, (first, second)) if name not in unread}


class Site(rules.AlertSite):
    def report(self, switches, inventory=PAIR):
        """The analysis of the switches that were read."""
        data = self.root / "monitor-results/evpn-mh-data"
        data.mkdir(exist_ok=True)
        for old in data.iterdir():
            old.unlink()
        for name in switches:
            (data / f"{name}_evpn_mh.txt").write_text(name)
        statuses = {name: "OK" if name in switches else "FAILED" for name in inventory}
        with mock.patch.object(evpn_mh, "read_asset_snapshot", return_value=(statuses, 1.0, True)), \
                mock.patch.object(evpn_mh, "asset_snapshot_is_valid", return_value=True), \
                mock.patch.object(evpn_mh, "asset_snapshot_is_authoritative", return_value=True), \
                mock.patch.object(evpn_mh, "is_current_collection", return_value=True), \
                mock.patch.object(evpn_mh, "parse_snapshot", side_effect=lambda name: {"coverage": {"MLAG": "OK"}, "mlag": {}, **switches[name]}):
            self.assertTrue(evpn_mh.process_evpn_mh_data_files(str(data)))
        return json.loads((data.parent / "summary/evpn-mh-summary.json").read_text())

    def checker(self, inventory=PAIR, **manifest):
        checker = self.alerts()
        checker.send_notification = lambda title, message, severity, device, alert_type="": (
            self.sent.append((severity, title, message)) or True)
        checker.run_manifest = {"skipped": [], "analyses": [], **manifest}
        checker.get_inventory_devices = lambda: list(inventory)
        return checker


class ImmediateModeTests(Site):
    def scan(self, switches, inventory=PAIR, **frequency):
        self.report(switches, inventory)
        checker = self.checker(inventory)
        checker.config.setdefault("frequency", {}).update(frequency)
        before = len(self.sent)
        self.assertTrue(checker.check_evpn_mh_alerts())
        self.age_delivery("_fabric", "evpn_mh", 3600)
        return self.sent[before:]

    def test_a_segment_is_told_when_it_gets_critical_and_when_it_is_well(self):
        self.assertEqual([self.scan(pair()), self.scan(pair(False)), self.scan(pair(False))], [[], [CRITICAL], []])
        self.assertEqual([self.scan(pair()), self.scan(pair())], [[RECOVERED], []])
        ((_severity, _title, text),) = self.scan(pair(True, True))
        self.assertIn(": both active remote PEs are DF.", text)

    def test_a_switch_that_is_not_read_neither_ends_it_nor_tells_it_again(self):
        self.assertEqual(self.scan(pair(False)), [CRITICAL])
        for unread in (PAIR[:1], PAIR[1:], PAIR):
            self.assertEqual([self.scan(pair(unread=unread)), self.scan(pair(False, unread=unread)), self.scan(pair(False))], [[], [], []])
        self.assertEqual(self.scan(pair()), [RECOVERED])

    def test_the_segment_of_switches_that_left_closes_in_silence(self):
        self.assertEqual(self.scan(pair(False)), [CRITICAL])
        self.assertEqual(self.scan({}, ("leaf-09",)), [])
        self.assertEqual(self.scan(pair(False)), [CRITICAL])
        # No bond of a segment any more on the two: that is an end
        self.assertEqual(self.scan({name: {"errors": [], **dict.fromkeys(("esi", "bgp_esi", "bgp_es_evi", "interfaces", "bypass"), {}), "links": []}
                                    for name in PAIR}), [RECOVERED])

    def test_the_new_one_of_two_is_named_first(self):
        other = {f"leaf-0{number}": json.loads(json.dumps(
            {key: value for key, value in segments.snapshot(f"leaf-0{number}", df=False).items() if key != "bypass"}).replace("00:00:24", "00:00:11"))
            for number in (7, 8)}
        for switch in other.values():
            switch["bypass"] = {}
        everyone = PAIR + tuple(other)
        self.assertEqual(self.scan({**pair(False), **{name: {**switch, "esi": {}} for name, switch in other.items()}}, everyone), [CRITICAL])
        ((_severity, _title, text),) = self.scan({**pair(False), **other}, everyone)
        self.assertTrue(text.startswith("leaf-07 / leaf-08 bond_1_14_18: no active PE is DF; leaf-05 / leaf-06 "), text)

    def test_settings_and_the_place_among_the_other_alerts(self):
        self.report(pair(False))
        for config, manifest in (({"alert_types": {"network_alerts": False}}, {}), ({}, {"skipped": ["evpn-mh"]})):
            checker = self.checker(**manifest)
            checker.config.update(config)
            self.assertTrue(checker.check_evpn_mh_alerts())
        self.assertEqual(self.sent, [])
        checker = self.checker(skipped=["duplicate"])
        checker.check_lldp_alerts = lambda: True
        with contextlib.redirect_stdout(io.StringIO()):
            checker.check_immediate_alerts([])
        self.assertEqual(self.sent, [CRITICAL])

    def test_the_lists_for_the_alerts_stay_out_of_the_export(self):
        summary = self.report(pair(False))
        self.assertEqual((summary["critical_es"], summary["es_open"], summary["es_unread"], summary["es_read"]),
                         (1, [{"esi": ESI, "bond": "bond_1_14_18", "cause": "no active PE is DF", "switches": list(PAIR)}], [], list(PAIR)))
        exported = (self.root / "monitor-results/export/evpn-mh.json").read_text()
        self.assertFalse([key for key in ("es_open", "es_unread", "es_read") if key in exported])


class LoopTests(Site):
    LOOP = {"switches": ["leaf-05", "leaf-06"], "vlans": ["VLAN 100"], "macs": 30}
    TOLD = ("CRITICAL", "Possible Loop", "Possible loop in VLAN 100: 30 MACs move between leaf-05 and leaf-06. See the Duplicates page.")

    def scan(self, *loops, read=PAIR, inventory=PAIR, **manifest):
        folder = self.root / "monitor-results/summary"
        folder.mkdir(exist_ok=True)
        (folder / "duplicate-summary.json").write_text(json.dumps({"open_loops": loops, "loops_read": read}))
        before = len(self.sent)
        self.assertTrue(self.checker(inventory, **manifest).check_loop_alerts())
        self.age_delivery("_fabric", "loop", 3600)
        return self.sent[before:]

    def test_a_loop_is_one_message_however_many_addresses_move(self):
        self.assertEqual([self.scan(), self.scan(self.LOOP), self.scan({**self.LOOP, "macs": 31, "vlans": ["VLAN 100", "VLAN 200"]})], [[], [self.TOLD], []])
        # A switch that is busy with the loop does not answer
        self.assertEqual([self.scan(read=PAIR[:1]), self.scan(read=())], [[], []])
        self.assertEqual(self.scan(), [("RECOVERED", "Loops Ended", "No loop is seen any more. See the Duplicates page.")])

    def test_another_loop_beside_one_that_is_not_read(self):
        self.scan(self.LOOP)
        other = {"switches": ["leaf-07", "leaf-08", "leaf-09"], "vlans": [f"VLAN {number}" for number in range(101, 151)], "macs": 1500}
        ((_severity, _title, text),) = self.scan(other, read=("leaf-07", "leaf-08", "leaf-09"), inventory=(*PAIR, "leaf-07", "leaf-08", "leaf-09"))
        self.assertEqual(text, "Possible loop in VLAN 101, VLAN 102, VLAN 103 (+47 more): 1500 MACs move between leaf-07 and leaf-08 and leaf-09; "
                               "leaf-05 and leaf-06 in VLAN 100: not read completely in this scan. See the Duplicates page.")

    def test_another_loop_of_one_of_its_switches(self):
        """The cable was moved to another switch, and now it turns there in another VLAN."""
        three = ["leaf-05", "leaf-06", "leaf-07"]
        self.scan(self.LOOP, read=three, inventory=three)
        ((_severity, _title, text),) = self.scan({**self.LOOP, "switches": three[1:], "vlans": ["VLAN 900"]}, read=three, inventory=three)
        self.assertEqual(text, "Possible loop in VLAN 900: 30 MACs move between leaf-06 and leaf-07. See the Duplicates page.")

    def test_fewer_of_its_switches_in_a_scan_are_the_same_loop(self):
        four = ["leaf-05", "leaf-06", "leaf-07", "leaf-08"]
        self.scan({**self.LOOP, "switches": four[1:3]}, read=four, inventory=four)
        self.assertEqual([self.scan({**self.LOOP, "switches": switches}, read=four, inventory=four) for switches in (four, four[:2], four[1:])], [[], [], []])
        # Frozen by FRR: nothing moves, and nothing is well
        self.assertEqual(self.scan({**self.LOOP, "switches": four, "frozen": 30}, read=four, inventory=four), [])
        self.assertEqual(len(self.scan(read=four, inventory=four)), 1)
        ((_severity, _title, text),) = self.scan({**self.LOOP, "switches": four + ["leaf-09"], "frozen": 30}, read=four, inventory=four)
        self.assertEqual(text, "Possible loop in VLAN 100: 30 MACs that moved between leaf-05 and leaf-06 and leaf-07 and leaf-08 (+1 more) "
                               "are frozen as duplicates. See the Duplicates page.")

    def test_where_duplicates_are_not_checked(self):
        self.assertEqual(self.scan(self.LOOP, skipped=["duplicate"]), [])


class SummaryTests(Site):
    """The summary with everything else healthy."""

    LOST = [{"device": "leaf-04", "vrf": "infra", "kind": "bgp-lost"}]
    MTU = ["mtu-mismatch", [["leaf-01", "swp1"], ["spine-01", "swp3"]]]

    def summary(self, losses=(), checks=(), switches=None, analyses=("routes", "fabric-check"), sent=True, loops=(), vnis=()):
        self.report(switches or pair())
        (self.root / "monitor-results/summary/evpn-summary.json").write_text(json.dumps({"isolated_vnis": vnis, "vnis_read": PAIR}))
        (self.root / "monitor-results/summary/duplicate-summary.json").write_text(json.dumps({"open_loops": loops, "loops_read": PAIR}))
        for name, more in (("routes", {"open_losses": list(losses)}), ("fabric-check", {"open_checks": list(checks)})):
            path = self.root / f"monitor-results/summary/{name}-summary.json"
            path.write_text(json.dumps({"collection_status": "current", **more}))
            if name not in analyses:
                path.unlink()
        checker = self.checker(pipeline_complete=True, skipped=["optical"], analyses=list(analyses))
        for name in ("get_stats_from_html", "get_log_stats_from_json", "get_lldp_stats_from_ini", "get_duplicate_stats"):
            setattr(checker, name, lambda *_: defaultdict(int, total=2))
        checker.get_asset_stats = lambda *_: defaultdict(int, successful=2, statuses={})
        before = len(self.sent)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIs(checker.send_summary_alert(list(PAIR), include_schedule=False), sent)
        self.age_delivery("network_summary", "last_summary", 3600)
        return [(severity, text.partition("Open Issues:\n")[2].splitlines()) for severity, _title, text in self.sent[before:]]

    def test_each_of_them_is_a_line_and_its_end_a_summary(self):
        self.assertEqual(self.summary(), [("INFO", [])])
        for change, line in (({"losses": self.LOST}, "Routes: 1 VRF without its BGP routes (leaf-04 infra)"),
                             ({"loops": [LoopTests.LOOP]}, "Possible loop in VLAN 100: 30 MACs move between leaf-05 and leaf-06"),
                             ({"vnis": [{"device": "leaf-05", "vnis": [100102], "vlans": [None], "others": ["leaf-06"], "others_total": 1}]},
                              "EVPN: 1 switch with isolated VNIs (leaf-05: VNI 100102 reaches no other switch (leaf-06 carries it too))"),
                             ({"checks": [self.MTU]}, "Fabric Check: 1 MTU mismatch (leaf-01/swp1 ↔ spine-01/swp3)"),
                             ({"switches": pair(False)}, "EVPN Multihoming: 1 critical segment (leaf-05 / leaf-06 bond_1_14_18: no active PE is DF)")):
            with self.subTest(line):
                self.assertEqual(self.summary(**change), [("CRITICAL", ["[CRITICAL] " + line])])
                self.assertEqual(self.summary(**change), [])
                self.assertEqual(self.summary(), [("INFO", [])])

    def test_another_vrf_or_link_is_another_summary_although_the_number_is_the_same(self):
        self.assertEqual(len(self.summary(self.LOST, [self.MTU])), 1)
        self.assertEqual(self.summary([{**self.LOST[0], "vrf": "red"}], [self.MTU])[0][1][0],
                         "[CRITICAL] Routes: 1 VRF without its BGP routes (leaf-04 red)")
        speed = ["speed-mismatch", self.MTU[1]]
        # What the last summary did not say comes first
        self.assertEqual(self.summary([{**self.LOST[0], "vrf": "red"}], [speed, ["autoneg-mismatch", self.MTU[1]]])[0][1],
                         ["[CRITICAL] Fabric Check: 1 speed mismatch (leaf-01/swp1 ↔ spine-01/swp3)",
                          "[CRITICAL] Routes: 1 VRF without its BGP routes (leaf-04 red)"])

    def test_many_are_counted_and_three_are_named(self):
        ((_severity, lines),) = self.summary([{"device": f"leaf-{number:02}", "vrf": "red", "kind": "vrf-disappeared"} for number in range(9)],
                                             [["mtu-mismatch", [["leaf-01", f"swp{port}"], ["spine-01", f"swp{port}"]]] for port in (1, 2)])
        self.assertEqual(lines, ["[CRITICAL] Routes: 9 VRFs disappeared (leaf-00 red, leaf-01 red, leaf-02 red (+6 more))",
                                 "[CRITICAL] Fabric Check: 2 MTU mismatches (leaf-01/swp1 ↔ spine-01/swp1, leaf-01/swp2 ↔ spine-01/swp2)"])

    def test_an_analysis_that_is_switched_off_is_not_missing(self):
        self.assertEqual(self.summary(analyses=()), [("INFO", [])])
        # One that ran and left nothing to read is, as every other report
        self.report(pair())
        (self.root / "monitor-results/summary/routes-summary.json").unlink(missing_ok=True)
        checker = self.checker(pipeline_complete=True, skipped=["optical", "duplicate"], analyses=["routes"])
        for name in ("get_stats_from_html", "get_log_stats_from_json", "get_lldp_stats_from_ini"):
            setattr(checker, name, lambda *_: defaultdict(int, total=2))
        checker.get_asset_stats = lambda *_: defaultdict(int, successful=2, statuses={})
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertFalse(checker.send_summary_alert(list(PAIR), include_schedule=False))
        self.assertIn("missing or invalid: routes-summary.json", said.getvalue())


if __name__ == "__main__":
    import unittest
    unittest.main()
