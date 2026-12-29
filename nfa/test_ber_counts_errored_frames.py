#!/usr/bin/env python3
"""A port is graded by the share of its frames that have errors.

The errors were divided by the bits that had passed. With frames of 9,216
bytes a port lost 7 of 100 frames before it left "Good".
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ber_analyzer import BERAnalyzer, one_in  # noqa: E402
from test_audit_beralert_alerts import AlertSiteTestCase, HOST  # noqa: E402

MILLION = 1_000_000


class ShareTests(unittest.TestCase):
    def test_grades(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        analyzer = BERAnalyzer(temporary.name)
        cases = (
            # (errored, good) frames received and sent: share, direction, grade
            ((0, 5000), (0, 5000), 0, "", "excellent"),
            ((9, 991), (0, 5000), 0.009, "rx", "good"),               # too few to tell
            ((10, 990), (0, 5000), 0.01, "rx", "critical"),
            ((10, 20 * MILLION), (0, 9), 5e-7, "rx", "good"),
            ((10, 10 * MILLION - 10), (0, 9), 1e-6, "rx", "warning"),
            ((0, 9), (99, MILLION - 99), 9.9e-5, "tx", "warning"),
            ((0, 9), (100, MILLION - 100), 1e-4, "tx", "critical"),
            # The worse direction is the one that says more, not the larger share
            ((5, 95), (2000, 998000), 0.002, "tx", "critical"),
            # Errors without a good frame have no share, a clean direction does not clear them
            ((40, 0), (0, 5000), None, "", "unknown"),
            ((40, 0), (50, MILLION - 50), 5e-5, "tx", "warning"),
        )
        for received, sent, share, direction, grade in cases:
            with self.subTest(received=received, sent=sent):
                found = analyzer.frame_errors({
                    "delta_rx_errors": received[0], "delta_rx_packets": received[1],
                    "delta_tx_errors": sent[0], "delta_tx_packets": sent[1]})
                self.assertEqual((found[1], found[2].value), (direction, grade))
                if share is None:
                    self.assertIsNone(found[0])
                else:
                    self.assertAlmostEqual(found[0], share, delta=share * 1e-6)

    def test_words(self):
        self.assertEqual([one_in(share) for share in (1e-6, 1e-4, 0.005, 0.1)],
                         ["1 in 1,000,000 frames", "1 in 10,000 frames", "1 in 200 frames", "1 in 10 frames"])
        self.assertEqual((one_in(0.7, "rx"), one_in(1, "tx")), ("70% of received frames", "100% of sent frames"))


class PageTests(AlertSiteTestCase):
    def test_a_port_that_damages_half_a_percent_is_critical_everywhere(self):
        self.collect_ber({"swp1": (0, 0, 0, 0), "swp2": (0, 0, 0, 0), "swp3": (0, 0, 0, 0)})
        self.collect_ber({"swp1": (995_000, MILLION, 5000, 0), "swp2": (MILLION, MILLION, 0, 0), "swp3": (500, 0, 2, 0)})
        page = (self.results / "ber-analysis.html").read_text()
        self.assertIn('<td data-sort="0.005" data-filter="1 in 200 frames">1 in 200 frames</td>', page)
        self.assertIn('<td data-sort="0">0</td>', page)
        self.assertIn(">1 in 251 frames (500/1,000)</span></td>", page)
        self.assertIn("1 in 200 frames with errors (thr 1 in 10,000)", page)
        self.assertIn("Warning from 1 in 1,000,000 frames; Critical from 1 in 10,000 frames", page)
        self.assertNotIn("Density", page)
        self.assertEqual(self.immediate().get_device_ber_status(HOST), "critical")
        rows = {row["interface"]: row for row in json.loads(
            (self.results / "export/ber.json").read_text())["rows"]}
        self.assertEqual((rows["swp1"]["status"], rows["swp1"]["frame_error_share"]), ("CRITICAL", 0.005))
        self.assertIn("1 in 200 received frames with errors", rows["swp1"]["severity_reasons"])
        self.assertLess(rows["swp1"]["frame_error_density"], 1e-6)
        self.assertEqual((rows["swp2"]["status"], rows["swp2"]["frame_error_share"]), ("EXCELLENT", 0))
        # A program that reads the CSV by position finds the columns where they were
        head = (self.results / "export/ber.csv").read_text().splitlines()[0]
        self.assertTrue(head.endswith(",sample_window,severity_reasons,frame_error_share,graded_at"), head)


if __name__ == "__main__":
    unittest.main()
