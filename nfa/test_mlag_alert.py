#!/usr/bin/env python3
"""A broken MLAG pair is told once, and so is its end.

Both switches of a pair called themselves primary, and the MLAG page was the
only place that said so: no message was sent.
"""

from __future__ import annotations

import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Imported as modules: their test classes would run a second time here
import process_evpn_mh_data as evpn_mh  # noqa: E402
import test_alert_delivery_rules as rules  # noqa: E402
import test_mlag_analysis as mlag  # noqa: E402

SECOND = {"our": "48:b0:2d:00:02:5c", "peer": "48:b0:2d:00:00:04"}
HEALTHY = {"border-01": mlag.clag(), "border-02": mlag.clag("secondary", **SECOND)}
SPLIT = {"border-01": mlag.clag(alive=False), "border-02": mlag.clag(alive=False, **SECOND)}
NO_BACKUP = {**HEALTHY, "border-02": mlag.clag("secondary", backup=False, **SECOND)}
ANOTHER = {"leaf-01": mlag.clag(our="aa", peer="bb", sys_mac="44:38:39:ff:00:77", alive=False),
           "leaf-02": mlag.clag("secondary", our="bb", peer="aa", sys_mac="44:38:39:ff:00:77")}
BROKEN = ("CRITICAL", "MLAG Pair Broken",
          "border-01 / border-02: border-01 does not see its peer alive. See the MLAG page.")
RECOVERED = ("RECOVERED", "MLAG Pairs Recovered", "No MLAG pair has a finding any more. See the MLAG page.")


class MlagSite(rules.AlertSite):
    def report(self, switches, inventory):
        """The analysis of {switch: what clagctl answered}; the rest was not reached."""
        data = self.root / "monitor-results" / "evpn-mh-data"
        data.mkdir(exist_ok=True)
        for old in data.iterdir():
            old.unlink()
        for name, answer in switches.items():
            (data / f"{name}_evpn_mh.txt").write_text(mlag.snapshot_text(answer, mlag.bonds(
                peerlink=(2, mlag.bonding_file()), bond1=(2, mlag.bonding_file(members=(("swp1", 0),))))))
        statuses = {name: "OK" if name in switches else "FAILED" for name in inventory}
        with mock.patch.object(evpn_mh, "read_asset_snapshot", return_value=(statuses, 1.0, True)), \
                mock.patch.object(evpn_mh, "asset_snapshot_is_valid", return_value=True), \
                mock.patch.object(evpn_mh, "asset_snapshot_is_authoritative", return_value=True), \
                mock.patch.object(evpn_mh, "is_current_collection", return_value=True):
            self.assertTrue(evpn_mh.process_evpn_mh_data_files(str(data)))
        return json.loads((data.parent / "summary" / "evpn-mh-summary.json").read_text())

    def alerts(self):
        checker = super().alerts()
        checker.send_notification = lambda title, message, severity, device, alert_type="": (
            self.sent.append((severity, title, message)) or True)
        return checker

    def scan(self, switches, inventory=("border-01", "border-02"), **frequency):
        self.report(switches, inventory)
        checker = self.alerts()
        checker.run_manifest = {"skipped": []}
        checker.config.setdefault("frequency", {}).update(frequency)
        checker.get_inventory_devices = lambda: list(inventory)
        before = len(self.sent)
        self.assertTrue(checker.check_mlag_alerts())
        self.assertFalse(checker.had_error)
        self.age_delivery("_fabric", "mlag", 3600)
        return self.sent[before:]


class ImmediateModeTests(MlagSite):
    def test_a_pair_is_told_when_it_breaks_and_when_it_is_back(self):
        self.assertEqual(self.scan(HEALTHY), [])
        self.assertEqual(self.scan(SPLIT), [BROKEN])
        self.assertEqual(self.scan(SPLIT), [])
        self.assertEqual(self.scan(HEALTHY), [RECOVERED])
        self.assertEqual(self.scan(HEALTHY), [])

    def test_a_pair_that_breaks_again_before_its_recovery_was_told(self):
        pause = {"min_interval_minutes": 600}
        self.assertEqual(self.scan(SPLIT), [BROKEN])
        for between in ((HEALTHY,), (HEALTHY, {}), (HEALTHY, {"border-02": HEALTHY["border-02"]}, HEALTHY)):
            for minutes, told in ((10, []), (61, []), (71, [BROKEN])):     # within an hour it is the same fault
                self.assertEqual([self.scan(switches, **pause) for switches in between], [[]] * len(between))
                self.age_known("_fabric", "mlag", minutes)
                self.assertEqual(self.scan(SPLIT, **pause), told)
            self.assertEqual([self.scan(SPLIT, **pause), self.scan({}, **pause)], [[], []])
        self.assertEqual(self.scan(HEALTHY), [])        # it was back a moment ago: its end is told in an hour
        self.age_known("_fabric", "mlag", 61)
        self.assertEqual(self.scan(HEALTHY), [RECOVERED])

    def test_a_warning_and_then_worse(self):
        (warning,) = self.scan(NO_BACKUP)
        self.assertEqual(warning, ("WARNING", "MLAG Pair Warning", "border-01 / border-02: backup link of "
                                   "border-02 is inactive. See the MLAG page."))
        self.assertEqual(self.scan(SPLIT), [BROKEN])

    def test_the_warning_that_stays_takes_the_place_of_the_break(self):
        """The last word was "MLAG Pair Broken" for as long as its backup link was missing. And a later break was not told."""
        warning = ("WARNING", "MLAG Pair Warning", "border-01 / border-02: backup link of border-02 is inactive. See the MLAG page.")
        self.assertEqual([self.scan(switches) for switches in (SPLIT, NO_BACKUP, NO_BACKUP, SPLIT)], [[BROKEN], [warning], [], [BROKEN]])
        # It comes and goes: the warning waits until the pair has been one for an hour
        self.assertEqual([self.scan(switches) for switches in (NO_BACKUP, SPLIT, NO_BACKUP)], [[], [], []])
        self.pass_time("_fabric", "mlag", 61)
        self.assertEqual([self.scan(switches) for switches in (NO_BACKUP, HEALTHY)], [[warning], [RECOVERED]])

    def test_a_pair_that_is_whole_for_two_scans_and_breaks_again(self):
        """The second good scan threw away what was known: broken for ten minutes of every fifty sent 58 messages a day."""
        self.assertEqual([self.scan(switches) for switches in (SPLIT, HEALTHY, HEALTHY, SPLIT, HEALTHY, HEALTHY, SPLIT, HEALTHY, HEALTHY)],
                         [[BROKEN], [RECOVERED], [], [BROKEN], [], [], [], [], []])

    def test_a_break_soon_after_the_warning_that_took_its_place(self):
        """It was known to come and go, and stayed a warning for an hour. The break after that message was told an hour late."""
        warning = [("WARNING", "MLAG Pair Warning", "border-01 / border-02: backup link of border-02 is inactive. See the MLAG page.")]
        for switches in (SPLIT, NO_BACKUP, SPLIT, NO_BACKUP, SPLIT, NO_BACKUP):
            self.scan(switches)
        self.pass_time("_fabric", "mlag", 61)
        self.assertEqual([self.scan(switches) for switches in (NO_BACKUP, SPLIT, SPLIT)], [warning, [BROKEN], []])

    def test_a_break_that_the_last_message_called_a_warning(self):
        """The message about another pair gave it a lower grade. It broke again, and that was told to nobody."""
        everything = ("border-01", "border-02", "leaf-01", "leaf-02")
        self.assertEqual(self.scan(SPLIT, everything), [BROKEN])
        self.assertIn("backup link of border-02 is inactive", self.scan({**NO_BACKUP, **ANOTHER}, everything)[0][2])
        self.assertIn("border-01 does not see its peer alive", self.scan({**SPLIT, **ANOTHER}, everything)[0][2])
        # One that goes on like that is told once, and once more when it stays
        self.assertEqual([self.scan({**pair, **ANOTHER}, everything) for pair in (NO_BACKUP, SPLIT, NO_BACKUP, SPLIT)], [[], [], [], []])

    def test_one_switch_that_is_not_read_is_no_second_message(self):
        self.assertEqual(self.scan(SPLIT), [BROKEN])
        self.assertEqual(self.scan({"border-02": SPLIT["border-02"]}), [])

    def test_a_pair_that_nobody_read_has_not_recovered(self):
        self.assertEqual(self.scan(SPLIT), [BROKEN])
        self.assertEqual(self.scan({}), [])
        unreadable = {name: ['{"status":{'] for name in SPLIT}
        self.assertEqual(self.scan(unreadable), [])
        self.assertEqual(self.scan(SPLIT), [])
        self.assertEqual(self.scan(HEALTHY), [RECOVERED])

    def test_a_second_pair_joins_and_the_first_waits_for_a_reading(self):
        everything = ("border-01", "border-02", "leaf-01", "leaf-02")
        self.assertEqual(self.scan(SPLIT, everything), [BROKEN])
        (both,) = self.scan({**SPLIT, **ANOTHER}, everything)
        self.assertTrue(both[2].startswith("leaf-01 / leaf-02: leaf-01 does not see its peer alive; border-01 / "), both)
        self.assertEqual(self.scan(ANOTHER, everything), [])
        # One of the two is whole again, which is told with the end of the other
        self.assertEqual([self.scan(switches, everything) for switches in (HEALTHY, {**HEALTHY, **ANOTHER})], [[], []])
        whole = {name: mlag.clag(role, our=our, peer=peer, sys_mac="44:38:39:ff:00:77")
                 for name, role, our, peer in (("leaf-01", "primary", "aa", "bb"), ("leaf-02", "secondary", "bb", "aa"))}
        self.assertEqual(self.scan({**HEALTHY, **whole}, everything), [RECOVERED])

    def test_a_healthy_pair_of_which_one_switch_is_not_read_is_no_finding(self):
        unreadable = {**HEALTHY, "border-01": ['{"status":{']}
        for partly in ({"border-02": HEALTHY["border-02"]}, unreadable):
            self.assertEqual([self.scan(HEALTHY), self.scan(partly), self.scan(HEALTHY)], [[], [], []])
        summary = self.report({"border-02": HEALTHY["border-02"]}, HEALTHY)
        self.assertEqual((summary["mlag_pairs"], summary["mlag_warning"], summary["mlag_open"]), (1, 0, []))
        # Not in the inventory is another matter
        self.assertEqual([title for _severity, title, _text in self.scan({"border-02": HEALTHY["border-02"]}, ("border-02",))],
                         ["MLAG Pair Warning"])

    def test_the_finding_of_a_switch_that_is_not_read_stays_open(self):
        self.assertEqual([title for _severity, title, _text in self.scan(NO_BACKUP)], ["MLAG Pair Warning"])
        self.assertEqual(self.scan({"border-01": NO_BACKUP["border-01"]}), [])
        self.assertEqual(self.scan(HEALTHY), [RECOVERED])

    def test_a_pair_first_seen_from_one_side_is_one_pair(self):
        first, second = ({name: SPLIT[name]} for name in ("border-01", "border-02"))
        self.assertEqual([title for _severity, title, _text in self.scan(second)], ["MLAG Pair Broken"])
        self.assertEqual([self.scan(switches) for switches in (SPLIT, first, SPLIT, second, first)], [[]] * 5)
        self.assertEqual(self.scan(HEALTHY), [RECOVERED])

    def test_a_peer_that_is_not_in_the_inventory_is_told_once(self):
        # Any other switch that misses a scan could be it, and is not
        alone = {"border-02": HEALTHY["border-02"]}
        everyone = {**alone, "leaf-01": ['{"errorMsg": "clagd is not running"}']}
        told = [[title for _severity, title, _text in self.scan(switches, tuple(everyone))]
                for switches in (everyone, alone, everyone, alone, everyone)]
        self.assertEqual(told, [["MLAG Pair Warning"], [], [], [], []])

    def test_of_many_pairs_the_new_one_is_named(self):
        def fabric(*broken):
            switches = {}
            for number, name in enumerate("abcde"):
                ours, theirs = (f"48:b0:2d:00:0{number}:0{side}" for side in (1, 2))
                for role, host, our, peer in (("primary", f"{name}-01", ours, theirs), ("secondary", f"{name}-02", theirs, ours)):
                    switches[host] = mlag.clag(role, our=our, peer=peer, sys_mac=f"44:38:39:ff:00:0{number}", alive=name not in broken)
            return switches
        inventory = tuple(fabric())
        texts = [self.scan(fabric(*broken), inventory)[0][2].split(":")[0] for broken in ("a", "ab", "abc", "abcd", "abcde")]
        self.assertEqual(texts, ["a-01 / a-02", "b-01 / b-02", "c-01 / c-02", "d-01 / d-02", "e-01 / e-02"])

    def test_switches_that_left_the_inventory_close_their_pair_in_silence(self):
        self.assertEqual(self.scan(SPLIT), [BROKEN])
        self.assertEqual(self.scan({}, ("leaf-09",)), [])
        self.assertEqual(self.scan(SPLIT), [BROKEN])

    def test_settings(self):
        self.assertEqual(self.scan(SPLIT), [BROKEN])
        self.assertEqual(self.scan(HEALTHY, send_recovery=False), [])
        self.assertEqual(self.scan(HEALTHY), [])
        self.report(SPLIT, HEALTHY)
        for config, manifest in (({"alert_types": {"network_alerts": False}}, {}),
                                 ({}, {"skipped": ["evpn-mh"]})):
            checker = self.alerts()
            checker.config.update(config)
            checker.run_manifest = manifest
            checker.get_inventory_devices = lambda: list(HEALTHY)
            before = len(self.sent)
            self.assertTrue(checker.check_mlag_alerts())
            self.assertEqual(self.sent[before:], [])

    def test_immediate_mode_asks_for_it(self):
        checker = self.alerts()
        checker.run_manifest = {"skipped": ["duplicate"], "analyses": []}
        checker.check_lldp_alerts = lambda: True
        with mock.patch.object(checker, "check_mlag_alerts", return_value=True) as asked, \
                mock.patch("builtins.print"):
            checker.check_immediate_alerts([])
        asked.assert_called_once_with()


class SummaryModeTests(MlagSite):
    def summary(self, switches):
        self.report(switches, HEALTHY)
        checker = self.alerts()
        checker.run_manifest = {"pipeline_complete": True, "skipped": ["optical", "duplicate"]}
        for name in ("get_stats_from_html", "get_log_stats_from_json", "get_lldp_stats_from_ini"):
            setattr(checker, name, lambda *_: defaultdict(int, total=2))
        checker.get_asset_stats = lambda *_: defaultdict(int, successful=2, statuses={})
        checker.get_inventory_devices = lambda: list(HEALTHY)
        before = len(self.sent)
        with mock.patch("builtins.print"):
            self.assertTrue(checker.send_summary_alert(list(HEALTHY), include_schedule=False))
        self.age_delivery("network_summary", "last_summary", 3600)
        return self.sent[before:]

    def test_a_broken_pair_changes_the_summary_and_is_named_in_it(self):
        ((severity, _title, text),) = self.summary(HEALTHY)
        self.assertEqual(severity, "INFO")
        self.assertNotIn("MLAG", text)
        ((severity, _title, text),) = self.summary(SPLIT)
        self.assertEqual(severity, "CRITICAL")
        self.assertIn("[CRITICAL] MLAG: 1 pair broken (border-01 / border-02: "
                      "border-01 does not see its peer alive)", text)
        self.assertEqual(self.summary(SPLIT), [])
        ((severity, _title, text),) = self.summary(NO_BACKUP)
        self.assertEqual(severity, "WARNING")
        self.assertIn("[WARNING] MLAG: 1 pair with a warning (border-01 / border-02: backup link", text)
        ((severity, _title, _text),) = self.summary(HEALTHY)
        self.assertEqual(severity, "INFO")

    def test_a_pair_that_nobody_read_is_still_in_the_summary(self):
        unreadable = {name: ['{"status":{'] for name in SPLIT}
        self.assertEqual([len(self.summary(switches)) for switches in (HEALTHY, SPLIT, unreadable, SPLIT, {**SPLIT, "border-01": ['{']}, SPLIT)],
                         [1, 1, 0, 0, 0, 0])
        ((severity, _title, text),) = self.summary(HEALTHY)
        self.assertEqual((severity, "MLAG" in text), ("INFO", False))

    def test_the_lists_for_the_alerts_stay_out_of_the_export(self):
        summary = self.report(SPLIT, HEALTHY)
        self.assertEqual(summary["mlag_open"], [{
            "switches": ["border-01", "border-02"], "severity": "critical",
            "cause": "border-01 does not see its peer alive"}])
        self.assertEqual(summary["mlag_read"], ["border-01", "border-02"])
        export = json.loads((self.root / "monitor-results" / "export" / "evpn-mh.json").read_text())
        self.assertEqual({key: value for key, value in export["counts"].items() if key.startswith("mlag")},
                         {"mlag_pairs": 1, "mlag_critical": 1, "mlag_warning": 0})


if __name__ == "__main__":
    import unittest
    unittest.main()
