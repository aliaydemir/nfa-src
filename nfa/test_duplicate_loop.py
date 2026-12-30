#!/usr/bin/env python3
"""A loop between two leaves is called one on the Duplicate page.

In a loop every MAC of the VLAN moves between the same two switches. FRR flags
a MAC after some moves (five in three minutes by default), so all of them are
flagged within seconds, and a flagged MAC was never counted: the page listed
thirty "recent DAD events", each "no movement observed for <1h" beside "+400".
"""

import json
import random
import re
import sys
import tempfile
import time
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from duplicate_analyzer import DuplicateAnalyzer, LOOP_MIN_MACS  # noqa: E402

VTEPS = {"leaf-01": "10.0.0.1", "leaf-02": "10.0.0.2"}
HEAD = ["VNI 100100 #MACs (local and remote) 30", "",
        "MAC               Type   Flags Intf/Remote ES/VTEP            VLAN  Seq #'s"]


class LoopTests(unittest.TestCase):
    def notes(self, macs, *, detection=True, event_age=60, moves=400, before=None):
        """How often each note stands in the MAC table, one collection after ``before``."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        analyzer = DuplicateAnalyzer(folder.name)
        analyzer.coverage = {"expected": set(VTEPS), "current": set(VTEPS), "failures": [], "partial": False}
        analyzer.vni_to_vlan["100100"] = "100"
        chance = random.Random(1)
        if before is not None:
            analyzer.prev_state = before.new_state
        moved = datetime.now(timezone.utc) - timedelta(seconds=event_age)
        for host, other in (("leaf-01", "leaf-02"), ("leaf-02", "leaf-01")):
            analyzer.self_vteps[host] = {VTEPS[host]}
            rows = list(HEAD)
            for number in range(macs):
                # Each switch sees the address on its own port in one moment and behind the other in the next
                here = chance.random() < .5
                rows.append(f"02:00:00:00:00:{number:02x} {'local ' if here else 'remote'}       "
                            f"{'swp10' if here else VTEPS[other]:<30} {'100' if here else '   '}   {moves}/{moves + 1}")
            analyzer._parse_mac_mobility(host, rows)
            if detection:
                analyzer._parse_mac_dup(host, rows)
                analyzer._parse_log([
                    f"{moved.isoformat()} {host} zebra[2301]: [W54X9-8TBKJ][EC 4043309185] VNI 100100: MAC 02:00:00:00:00:{number:02x} "
                    f"detected as duplicate during local update, last VTEP {VTEPS[other]}" for number in range(macs)])
        analyzer._finalize()
        page = Path(folder.name) / "duplicate-analysis.html"
        analyzer.export_html(str(page))
        table = page.read_text(encoding="utf-8").split('id="mact"', 1)[1].split("</table>", 1)[0]
        self.last, self.folder = analyzer, Path(folder.name)
        return Counter(re.sub("<[^>]+>", "", row[-1]) for row in (
            re.findall(r"<td[^>]*>(.*?)</td>", line) for line in table.split("<tr")[2:]) if len(row) > 5)

    def test_what_frr_has_just_flagged_counts(self):
        self.assertEqual(self.notes(30), {"Possible loop (30 MACs)": 30})
        self.assertEqual(self.notes(LOOP_MIN_MACS), {f"Possible loop ({LOOP_MIN_MACS} MACs)": LOOP_MIN_MACS})
        # Two servers with one address each are none
        self.assertEqual(self.notes(LOOP_MIN_MACS - 1), {"Recent FRR MAC DAD event": LOOP_MIN_MACS - 1})

    def test_old_flags_are_no_loop(self):
        self.assertEqual(self.notes(30, event_age=3 * 86400), {"FRR MAC DAD flag (latched; not proven simultaneous)": 30})
        self.assertEqual(self.last.open_loops(), [])

    def test_thirty_macs_are_one_loop(self):
        """Thirty red rows on this page, and nothing among the open issues of the start page or in Slack."""
        self.notes(30)
        loop = {"switches": ["leaf-01", "leaf-02"], "vlans": ["VLAN 100"], "macs": 30}
        self.assertEqual(self.last.open_loops(), [loop])
        folder = self.folder
        summary = json.loads((folder / "summary/duplicate-summary.json").read_text())
        self.assertEqual((summary["possible_loops"], summary["open_loops"], summary["loops_read"], summary["confirmed_mac_total"]),
                         (1, [loop], ["leaf-01", "leaf-02"], 0))
        self.assertIn(' data-possible-loops="1"', (folder / "duplicate-analysis.html").read_text())
        exported = (folder / "export/duplicate.json").read_text()
        self.assertEqual(('"possible_loops": 1' in exported, "open_loops" in exported), (True, False))
        # Nine addresses are none, and one that ended an hour ago is over
        self.notes(LOOP_MIN_MACS - 1)
        self.assertEqual(self.last.open_loops(), [])
        self.notes(30, event_age=2 * 3600)
        self.assertEqual(self.last.open_loops(), [])

    def test_a_cable_between_two_trunks_is_one_loop_in_all_of_their_vlans(self):
        self.notes(30)
        for key, rec in list(self.last.mac_dups.items()):
            for vni, vlan in (("100200", "200"), ("100900", None)):
                self.last.mac_dups[(vni, key[1])] = {**rec, "vni": vni, "vlan": vlan or vni}
                if vlan:
                    self.last.vni_to_vlan[vni] = vlan
        self.assertEqual(self.last.open_loops(), [{"switches": ["leaf-01", "leaf-02"], "vlans": ["VLAN 100", "VLAN 200", "VNI 100900"], "macs": 90}])

    def test_a_loop_of_yesterday_that_still_turns_is_one(self):
        self.notes(30)
        for age, moves in ((50 * 60, 4000), (70 * 60, 7600), (86400, 11200)):
            self.assertEqual(self.notes(30, event_age=age, moves=moves, before=self.last), {"Possible loop (30 MACs)": 30}, age)

    def test_without_the_detection_of_frr(self):
        self.notes(30, detection=False, moves=20)
        notes = self.notes(30, detection=False, moves=4000, before=self.last)
        self.assertEqual(sum(notes.values()), 30)
        self.assertEqual({re.sub(r"\d+", "N", note) for note in notes},
                         {"Possible loop (N MACs)", "Active MAC mobility at/above DAD move-rate threshold"})

    def test_an_address_that_stands_still_says_so_and_no_other(self):
        """FRR can be told to freeze a flagged MAC: its number stays, and the flag with it."""
        self.notes(30)
        for key, sample in self.last.new_state.items():
            if key.startswith("mac:"):
                sample["ts"] = time.time() - 600
        self.assertEqual(self.notes(30, before=self.last), {"Possible loop (30 MACs) (no movement observed for &lt;1h)": 30})
        self.assertEqual(self.notes(30, moves=800, before=self.last), {"Possible loop (30 MACs)": 30})


if __name__ == "__main__":
    unittest.main()
