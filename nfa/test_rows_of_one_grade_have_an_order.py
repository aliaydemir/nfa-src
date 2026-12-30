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


class OrderOfEqualRowsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = temporary.name

    def test_ber_by_grade_then_by_device_and_port(self):
        analyzer = BERAnalyzer(data_dir=self.root)
        ports = ["leaf-02:swp10", "leaf-02:swp2", "leaf-01:swp1s1", "leaf-02:swp1", "leaf-01:swp1s0"]
        for port in ports:
            analyzer.current_ber_stats[port] = {
                "sample_status": "analyzed", "delta_packets": 700000, "delta_rx_packets": 700000,
                "delta_rx_errors": 9000 if port == "leaf-02:swp10" else 0}
        analyzer.export_ber_data_for_web(os.path.join(self.root, "ber-analysis.html"))
        self.assertEqual([(row["device"], row["interface"]) for row in analyzer.export_rows], [
            ("leaf-02", "swp10"),  # the one with a problem
            ("leaf-01", "swp1s0"), ("leaf-01", "swp1s1"), ("leaf-02", "swp1"), ("leaf-02", "swp2")])

    def test_logs_by_the_worst_lines_then_by_device(self):
        analyzer = LogAnalyzer(self.root)
        for device, lines in (("spine-01", {"info": 2}), ("leaf-02", {"info": 500, "warning": 1}), ("leaf-01", {"info": 2}),
                              ("border-01", {"info": 2}), ("leaf-04", {"critical": 1}), ("leaf-03", {"error": 3, "critical": 1}),
                              ("leaf-05", {"error": 1, "info": 1}), ("leaf-06", {"info": 900})):
            analyzer.log_counts[device].update(lines)
        self.assertEqual([device for device, _ in analyzer._devices_worst_first()],
                         ["leaf-03", "leaf-04", "leaf-05", "leaf-02", "leaf-06", "border-01", "leaf-01", "spine-01"])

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
