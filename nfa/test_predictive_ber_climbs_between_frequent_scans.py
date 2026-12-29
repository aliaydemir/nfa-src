#!/usr/bin/env python3
"""A bit error rate that climbs for hours is seen also when NFA scans every ten minutes.

The history of a port ends with its last dozen scans. Ten minutes apart they
span less than the two hours a slope per day needs, so with the usual schedule
no BER ever climbed for Predictive, however bad the link got.
"""

import contextlib
import io
import json
import math
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import process_ber_data  # noqa: E402
from predictive_engine import FeatureExtractor, NFASnapshotLoader  # noqa: E402
from test_audit_beralert_alerts import AlertSiteTestCase, HOST, proc_net_dev  # noqa: E402

START = int(time.time()) - 30 * 3600


def printed(ber):
    """As a switch prints it: one digit and a power of ten."""
    digit, power = f"{ber:.0e}".split("e-")
    return int(digit), int(power)


class ClimbingBerTests(AlertSiteTestCase):
    def scan(self, minute, bers):
        data = self.results / "ber-data"
        data.mkdir(exist_ok=True)
        (data / f"{HOST}_interface_errors.txt").write_text(proc_net_dev(
            {port: (10_000 * minute, 10_000 * minute, 0, 0) for port in bers}))
        (data / f"{HOST}_l1_show.txt").write_text("".join(
            "Port:  %s\n  phy_symbol_errors : 0\n  raw_ber_magnitude : -%d\n  raw_ber_coef : %d\n"
            "  effective_ber_magnitude : -254\n  effective_ber_coef : 15\n" % (port, *reversed(printed(ber)))
            for port, ber in bers.items() if ber))
        with mock.patch("time.time", lambda: START + 60 * minute), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertTrue(process_ber_data.process_ber_data_files(str(data)), output.getvalue())
        self.now = START + 60 * minute

    def history(self, port="swp1"):
        return json.loads((self.results / f"ber-history/{HOST}.json").read_text())["history"][f"{HOST}:{port}"]

    def slopes(self):
        snapshot = NFASnapshotLoader().load(self.results, now=self.now)
        return {row.entity_key.partition(":")[2]: round(row.as_dict()["log10_ber_slope_24h"], 1)
                for row in FeatureExtractor().extract_physical(snapshot)}

    def test_a_day_of_scans(self):
        def bers(hour):
            return {"swp1": 1e-9 * 10 ** (hour / 24), "swp2": 3e-9, "swp3": 3e-9 if int(hour) % 5 else 4e-9}
        self.scan(1, bers(0))
        for number in range(1, 26 * 6 + 1):
            # The reading is missing now and then
            self.scan(10 * number, {port: ber if number % 7 else None for port, ber in bers(number / 6).items()})
            if number in (11, 30):
                early = self.slopes()
                self.assertEqual((early["swp2"], early["swp3"]), (0.0, 0.0))
        self.assertEqual(self.slopes(), {"swp1": 1.0, "swp2": 0.0, "swp3": 0.0})
        records = self.history()
        self.assertLessEqual(len(records), 13)
        hours = [record["ber_hours"] for record in records if "ber_hours" in record]
        self.assertEqual((len(hours), records[-1]["ber_hours"]), (1, hours[0]))
        self.assertTrue(22 <= len(hours[0]) <= 26, len(hours[0]))
        self.assertTrue(all(3300 <= later[0] - earlier[0] <= 4300 for earlier, later in zip(hours[0], hours[0][1:])))
        # What NFA had before: the dozen scans alone
        shard = self.results / f"ber-history/{HOST}.json"
        old = json.loads(shard.read_text())
        for record in old["history"][f"{HOST}:swp1"]:
            record.pop("ber_hours", None)
        shard.write_text(json.dumps(old))
        self.assertEqual(self.slopes()["swp1"], 0.0)

    def test_damaged_hours_are_left_out(self):
        self.scan(1, {"swp1": 2e-9})
        shard = self.results / f"ber-history/{HOST}.json"
        for number, damage in enumerate((5, "x", [5], [[1]], [["a", 2]], [[None, None]], [[START, "2e-9"]], {},
                                         [[START - 7200, "2e-9"]], [[START - 7200, 10 ** 400]], [[10 ** 400, 2e-9]]), 2):
            with self.subTest(damage=damage):
                document = json.loads(shard.read_text())
                document["history"][f"{HOST}:swp1"][-1]["ber_hours"] = damage
                shard.write_text(json.dumps(document))
                self.assertEqual(self.slopes(), {"swp1": 0.0})
                self.scan(10 * number, {"swp1": 2e-9})
                self.assertEqual([[math.floor(at), ber] for at, ber in self.history()[-1]["ber_hours"]],
                                 [[START + 600 * number, 2e-9]])


if __name__ == "__main__":
    unittest.main()
