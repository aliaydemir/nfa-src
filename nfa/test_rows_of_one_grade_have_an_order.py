#!/usr/bin/env python3
"""Equal rows of a report stand in the order of their names, not of the disk.

A healthy fabric is one long table of equal rows: which switch came first
depended on the order in which the results had been written.
"""

import os
from pathlib import Path
import re
import tempfile
import unittest

import generate_hardware_html
import process_pfc_ecn_data
from ber_analyzer import BERAnalyzer
from process_log_data import LogAnalyzer


def stats(errors, packets):
    return {name: value for direction in ("rx", "tx") for name, value in (
        (direction + "_errors", errors), (direction + "_dropped", 0),
        (direction + "_packets", packets), (direction + "_bytes", packets * 1500))}


class OrderOfEqualRowsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = temporary.name

    def test_ber_by_grade_then_by_device_and_port(self):
        analyzer = BERAnalyzer(data_dir=self.root)
        ports = ["leaf-02:swp10", "leaf-02:swp2", "leaf-01:swp1s1", "leaf-02:swp1", "leaf-01:swp1s0"]
        for port in ports:
            analyzer.update_interface_ber(port, stats(0, 200000))
        for port in ports:
            analyzer.update_interface_ber(port, stats(9000 if port == "leaf-02:swp10" else 0, 900000))
        analyzer.export_ber_data_for_web(os.path.join(self.root, "ber-analysis.html"))
        self.assertEqual([(row["device"], row["interface"]) for row in analyzer.export_rows], [
            ("leaf-02", "swp10"),  # the one with a problem
            ("leaf-01", "swp1s0"), ("leaf-01", "swp1s1"), ("leaf-02", "swp1"), ("leaf-02", "swp2")])

    def test_logs_by_number_then_by_device(self):
        analyzer = LogAnalyzer(self.root)
        for device, lines in (("spine-01", 2), ("leaf-02", 5), ("leaf-01", 2), ("border-01", 2)):
            analyzer.log_counts[device]["info"] = lines
        self.assertEqual([device for device, _ in analyzer._devices_by_total_logs()],
                         ["leaf-02", "border-01", "leaf-01", "spine-01"])

    def test_pfc_by_device_and_port(self):
        counters = {"ecn_marked_frames": 0, "tx_frames": 0, "tx_uc_buffer_discards": 0, "wred_discards": 0,
                    "rx_pause_frames": 0, "tx_pause_frames": 0}
        report = process_pfc_ecn_data.render_report([
            process_pfc_ecn_data.build_port_record(device, port, counters, {"timestamp": 1000, "counters": counters}, 1010)
            for device, port in (("leaf-02", "swp1"), ("leaf-01", "swp10"), ("leaf-01", "swp2"), ("leaf-01", "swp1s1"))])
        self.assertEqual(re.findall(r'<tr class="port-row"[^>]* data-search="([^ ]+ [^ ]+)', report),
                         ["leaf-01 swp1s1", "leaf-01 swp2", "leaf-01 swp10", "leaf-02 swp1"])

    def test_hardware_reads_the_switches_in_the_order_of_their_names(self):
        source = Path(generate_hardware_html.__file__).read_text(encoding="utf-8")
        self.assertIn("filename for filename in sorted(os.listdir(hardware_data_dir))", source)


if __name__ == "__main__":
    unittest.main()
