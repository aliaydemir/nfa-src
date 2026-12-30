#!/usr/bin/env python3
"""The PHY symbol errors of a port are CRITICAL by their rate, not by the
length of the sample that counted them.

Seen on a fabric that is collected by hand, at uneven times: a port of an
out-of-band border switch had 3,164 new symbol errors in 78 minutes and
1,001 in the 451 minutes after. The errors came 18 times slower, and the
report of the link errors graded the port CRITICAL both times: a sample was
CRITICAL from 1,000 new symbol errors, however long it had taken to count
them. Collected every ten minutes, as NFA does unless it is told otherwise,
the second sample is 22 errors and a WARNING.

The 1,000 are now a number per ten minutes: a sample that took longer is
judged by its rate, one of ten minutes or less as it was. Any new symbol
error stays a WARNING.
"""

from __future__ import annotations

from pathlib import Path
import sys
import time
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from ber_analyzer import SYMBOL_ERROR_RATE_SECONDS, symbol_errors_per_ten_minutes  # noqa: E402
from test_audit_beralert_ber import BUSY, BerSiteTestCase  # noqa: E402

MINUTE = 60.0
QUIET = (1, -9)


class RateTests(unittest.TestCase):
    def test_the_two_samples_of_the_fabric(self):
        self.assertAlmostEqual(symbol_errors_per_ten_minutes(3164, 78 * MINUTE), 405.6, delta=0.1)
        self.assertAlmostEqual(symbol_errors_per_ten_minutes(1001, 451 * MINUTE), 22.2, delta=0.1)

    def test_a_sample_of_ten_minutes_or_less_counts_as_it_is(self):
        self.assertEqual(SYMBOL_ERROR_RATE_SECONDS, 600.0)
        for seconds in (600.0, 598.0, 300.0, 60.0, 1.0):
            with self.subTest(seconds=seconds):
                self.assertEqual(symbol_errors_per_ten_minutes(1000, seconds), 1000.0)

    def test_a_longer_sample_is_never_more_than_it_counted(self):
        for seconds in (601.0, 1200.0, 3600.0, 86400.0):
            with self.subTest(seconds=seconds):
                rate = symbol_errors_per_ten_minutes(1000, seconds)
                self.assertLess(rate, 1000.0)
                self.assertAlmostEqual(rate, 1000.0 * 600.0 / seconds)

    def test_a_sample_whose_length_is_not_known_counts_as_it_is(self):
        for seconds in (None, "", "yesterday", float("nan"), float("inf"), 0, -30.0):
            with self.subTest(seconds=seconds):
                self.assertEqual(symbol_errors_per_ten_minutes(1001, seconds), 1001.0)

    def test_no_error_is_no_rate(self):
        self.assertEqual(symbol_errors_per_ten_minutes(0, 451 * MINUTE), 0.0)


class ReportTests(BerSiteTestCase):
    """Through the real analyzer, from the collector files to the export."""

    def setUp(self):
        super().setUp()
        # Two days back, so that no reading of a test lies in the future.
        self.started = time.time() - 48 * 3600.0
        self.cycle = 0

    def read(self, minutes, symbols, *, raw=QUIET, l1=True):
        """One collection ``minutes`` after the first: the row of swp1."""
        self.cycle += 1
        with mock.patch("time.time", return_value=self.started + minutes * MINUTE):
            self.collect({"swp1": (self.cycle * BUSY, self.cycle * BUSY, 0, 0)},
                         l1={"swp1": (*raw, symbols)} if l1 else None)
        return self.rows()["swp1"]

    def graded(self, readings, **more):
        for minutes, symbols in readings[:-1]:
            self.read(minutes, symbols, **more)
        row = self.read(*readings[-1], **more)
        return row["status"], row["severity_reasons"]

    def test_the_port_as_the_fabric_had_it(self):
        self.read(0, 4_000_000)
        first = self.read(78, 4_003_164)
        self.assertEqual(first["symbol_error_delta"], 3164)
        self.assertEqual((first["status"], first["severity_reasons"]),
                         ("WARNING", "PHY symbol errors +3164 (406 per ten minutes)"))
        second = self.read(78 + 451, 4_004_165)
        self.assertEqual(second["symbol_error_delta"], 1001)
        self.assertEqual((second["status"], second["severity_reasons"]),
                         ("WARNING", "PHY symbol errors +1001 (22 per ten minutes)"))

    def test_every_ten_minutes_it_reads_as_before(self):
        self.assertEqual(self.graded(((0, 0), (10, 999))), ("WARNING", "PHY symbol errors +999"))
        self.assertEqual(self.graded(((20, 1999),)), ("CRITICAL", "PHY symbol errors +1000"))
        self.assertEqual(self.graded(((30, 8000),)), ("CRITICAL", "PHY symbol errors +6001"))
        self.assertEqual(self.graded(((40, 8003),)), ("WARNING", "PHY symbol errors +3"))

    def test_every_five_minutes_it_reads_as_before(self):
        self.assertEqual(self.graded(((0, 0), (5, 999))), ("WARNING", "PHY symbol errors +999"))
        self.assertEqual(self.graded(((10, 1999),)), ("CRITICAL", "PHY symbol errors +1000"))

    def test_a_long_sample_at_a_critical_rate(self):
        # 1,000 every ten minutes for 451 minutes, and a little more.
        self.assertEqual(self.graded(((0, 0), (451, 45_100))),
                         ("CRITICAL", "PHY symbol errors +45100 (1,000 per ten minutes)"))
        self.assertEqual(self.graded(((902, 45_100 + 45_050),)),
                         ("WARNING", "PHY symbol errors +45050 (999 per ten minutes)"))

    def test_any_error_of_a_long_sample_is_a_warning(self):
        for symbols in (1, 3, 15, 227):
            with self.subTest(symbols=symbols):
                self.setUp()
                self.assertEqual(self.graded(((0, 100), (451, 100 + symbols))),
                                 ("WARNING", f"PHY symbol errors +{symbols}"))

    def test_no_new_error_is_no_finding(self):
        status, reasons = self.graded(((0, 500), (451, 500)))
        self.assertNotIn(status, ("WARNING", "CRITICAL"))
        self.assertEqual(reasons, "")

    def test_the_sample_reaches_back_to_the_reading_that_had_the_counter(self):
        # No L1 data in the collection between: 1,500 errors in twenty minutes.
        self.read(0, 0)
        self.read(10, None, l1=False)
        row = self.read(20, 1500)
        self.assertEqual(row["symbol_error_delta"], 1500)
        self.assertEqual((row["status"], row["severity_reasons"]),
                         ("WARNING", "PHY symbol errors +1500 (750 per ten minutes)"))

    def test_a_bad_raw_ber_is_critical_whatever_the_rate(self):
        # The leaf port of that fabric with a raw BER of 6e-5.
        status, reasons = self.graded(((0, 10_000), (451, 43_696)), raw=(6, -5))
        self.assertEqual(status, "CRITICAL")
        self.assertEqual(reasons, "raw PHY BER 6.00e-05; PHY symbol errors +33696 (747 per ten minutes)")

    def test_the_summary_counts_the_grade(self):
        self.graded(((0, 0), (451, 1001)))
        summary = self.read_json("summary/ber-summary.json")
        self.assertEqual((summary["critical"], summary["warning"]), (0, 1))

    def test_symbol_errors_alone_are_told_apart(self):
        """Any new one is a warning on the page. Slack got two messages for each, 108 in five days for one port."""
        def alone():
            summary = self.read_json("summary/ber-summary.json")
            self.assertIn(f'data-ber-symbols-only="{summary["warning_symbols_only"]}"', self.page())
            return summary["warning"], summary["warning_symbols_only"]
        self.read(0, 0)
        self.read(10, 3)
        self.assertEqual(alone(), (1, 1))
        # l1-show does not answer: the warning stays for the same reason
        self.assertEqual(self.read(20, None, l1=False)["status"], "WARNING")
        self.assertEqual(alone(), (1, 1))
        # Another reason beside it, first in this sample and then in the one before
        self.assertEqual(self.read(30, 5, raw=(3, -6))["status"], "WARNING")
        self.assertEqual(alone(), (1, 0))
        self.assertEqual(self.read(40, None, l1=False)["status"], "WARNING")
        self.assertEqual(alone(), (1, 0))
        self.read(50, 7)
        self.assertEqual(alone(), (1, 1))
        self.assertEqual(self.read(60, 7)["status"], "GOOD")
        self.assertEqual(alone(), (0, 0))
        self.assertEqual(self.read(70, 9000)["status"], "CRITICAL")
        self.assertEqual(alone(), (0, 0))

    def test_the_page_says_what_the_number_is(self):
        self.graded(((0, 0), (451, 1001)))
        page = self.page()
        self.assertIn("Critical &ge; 1,000 per ten minutes", page)
        self.assertIn("a sample longer than ten minutes is Critical by its rate", page)
        self.assertIn("PHY symbol errors +1001 (22 per ten minutes)", page)


if __name__ == "__main__":
    unittest.main()
