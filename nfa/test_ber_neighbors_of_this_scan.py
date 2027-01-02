#!/usr/bin/env python3
"""BER page: the neighbors are those of the scan the page belongs to.

A run freezes its LLDP report for the alarms when it is published, which is
after the BER analysis. BER read the frozen one, that of the run before: a
port kept the neighbor it had lost, and stayed without the one it had got
back, for one scan. And as the list of all observed neighbors belongs to the
current scan, it never matched that report and was left out: ports that are
not in the topology file, such as those of servers, had no neighbor at all.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import process_ber_data  # noqa: E402

BEFORE, NOW = ("2026-12-01 10-00-03", "a" * 32), ("2026-12-01 10-10-03", "b" * 32)


def report(scan, neighbor):
    """The LLDP report: only swp1 is in the topology file."""
    row = f"{'swp1':<10} {'Pass':<10} {'spine-a':<28} {'swp7':<16} {neighbor[0]:<28} {neighbor[1]:<12} UP"
    head = f"{'Port':<10} {'Status':<10} {'Exp-Nbr':<28} {'Exp-Nbr-Port':<16} {'Act-Nbr':<28} {'Act-Nbr-Port':<12} Port-Status"
    bar = "-" * 122
    return "\n".join((f"Created on {scan[0]}", f"# NFA LLDP scan: {scan[1]}", "", " leaf-a ".center(96, "="), "",
                      bar, head, bar, row, ""))


def counters(cycle):
    head = ("Inter-|   Receive                                                |  Transmit\n"
            " face |bytes    packets errs drop fifo frame compressed multicast|"
            "bytes    packets errs drop fifo colls carrier compressed\n")
    line = " 1000000 {0} 0 0 0 0 0 0 1000000 {0} 0 0 0 0 0 0\n".format(cycle * 1000000)
    return head + "".join(f"{port:>6}:{line}" for port in ("swp1", "swp2"))


class BerNeighborTests(unittest.TestCase):
    def neighbors(self, frozen=None, live=None, sidecar=None, **sections):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "monitor-results/ber-data"
            data.mkdir(parents=True)
            (root / "lldp-results").mkdir()
            (root / "monitor-results/.pipeline-inputs").mkdir()
            if frozen:
                (root / "monitor-results/.pipeline-inputs/lldp_results.ini").write_text(report(*frozen))
            if live:
                (root / "lldp-results/lldp_results.ini").write_text(report(*live))
            if sidecar:
                (root / "lldp-results/lldp_neighbors.json").write_text(json.dumps({
                    "created": sidecar[0], "scan_id": sidecar[1], "neighbors": {"leaf-a": {
                        "swp1": {"device": "spine-a", "port": "swp7"}, "swp2": {"device": "server-9", "port": "eth3"}}}, **sections}))
            with mock.patch.dict(os.environ), contextlib.redirect_stdout(io.StringIO()):
                for name in ("NFA_ASSETS_FILE", "NFA_DEVICES_FILE", "NFA_COLLECTION_STATUS_FILE", "NFA_PIPELINE_ID"):
                    os.environ.pop(name, None)
                for cycle in (1, 2):
                    (data / "leaf-a_interface_errors.txt").write_text(counters(cycle))
                    self.assertTrue(process_ber_data.process_ber_data_files(str(data)))
            rows = json.loads((root / "monitor-results/export/ber.json").read_text())["rows"]
            self.page = (root / "monitor-results/ber-analysis.html").read_text()
            return {row["interface"]: (row["neighbor_device"], row["neighbor_port"]) for row in rows}

    def test_a_full_run_shows_the_neighbors_of_its_own_scan(self):
        self.assertEqual(
            self.neighbors(frozen=(BEFORE, ("spine-old", "swp9")), live=(NOW, ("spine-a", "swp7")), sidecar=NOW),
            {"swp1": ("spine-a", "swp7"), "swp2": ("server-9", "eth3")})

    def test_a_neighbor_that_is_gone_is_not_shown(self):
        got = self.neighbors(frozen=(BEFORE, ("spine-a", "swp7")), live=(NOW, ("None", "None")))
        self.assertEqual(got["swp1"], (None, None))

    def test_a_list_of_another_scan_is_not_mixed_in(self):
        self.assertEqual(self.neighbors(live=(NOW, ("spine-a", "swp7")), sidecar=BEFORE),
                         {"swp1": ("spine-a", "swp7"), "swp2": (None, None)})

    def test_a_neighbor_without_a_port_still_has_a_name(self):
        # A router that sends the description of its port and the number 541 for it
        half = {"leaf-a": {"swp1": {"device": "router-3", "port": "Unknown"}, "swp2": {"device": "Unknown", "port": "eth3"}}}
        self.assertEqual(self.neighbors(live=(NOW, ("None", "None")), sidecar=NOW, neighbors={}, incomplete_neighbors=half),
                         {"swp1": ("router-3", None), "swp2": (None, None)})
        self.assertIn("<td>router-3</td>", self.page)

    def test_the_frozen_report_is_used_when_there_is_no_other(self):
        self.assertEqual(self.neighbors(frozen=(BEFORE, ("spine-a", "swp7")))["swp1"], ("spine-a", "swp7"))


if __name__ == "__main__":
    unittest.main()
