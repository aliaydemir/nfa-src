"""Predictive reads the ports of a large fabric in several processes.

A fabric of 55,000 ports with RoCE traffic and a full day of histories took
one process seven minutes. Whether one process reads the ports or several,
every reading has to be the same: also of a switch with fewer than three
ports, which is held against the whole fabric, of a link whose ends two
processes read, and of a switch that only a report names.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import predictive_analyzer

NOW = 1798000000.0


class PortsInSeveralProcesses(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "monitor-results"
        self.optical, self.ber, self.pfc, rows = {}, {}, {}, {"optical": [], "ber": [], "pfc-ecn": []}
        for number, (device, ports) in enumerate((("leaf-01", 5), ("leaf-02", 2), ("spine-01", 4), ("oob-01", 1))):
            for port in range(1, ports + 1):
                key = f"{device}:swp{port}"
                times = [NOW - 600 * back for back in range(30, 0, -1)]
                light = -1.0 - number - port / 10
                self.optical[key] = [
                    {"timestamp": t, "health": "good", "rx_power_dbm": light, "bias_current_ma": 200.0 + port}
                    for t in times
                ]
                self.ber[key] = [{"timestamp": t, "raw_ber": 10.0 ** -(6 + port), "status": "good"} for t in times[-12:]]
                self.pfc[key] = [
                    {"timestamp": t, "sample_duration_seconds": 600.0, "sample_status": "analyzed",
                     "signal": "pfc" if port == 1 else "quiet", "loss_delta": 0, "ecn_share_percent": 0,
                     "deltas": {"rx_pause_frames": 60000 * step * (port == 1), "tx_pause_frames": 0}}
                    for step, t in enumerate(times)
                ]
                rows["ber"].append({"device": device, "interface": f"swp{port}", "status": "good"})
        # Heard on one side only, by a switch that another process reads
        rows["ber"][0].update(neighbor_device="spine-01", neighbor_port="swp1")
        rows["ber"][5].update(neighbor_device="leaf-01", neighbor_port="swp2")
        # Without a history of its own
        rows["optical"].append({"device": "new-01", "interface": "swp1", "rx_power_dbm": -9.0, "health": "warning"})
        for name, found in rows.items():
            self.write(f"export/{name}.json", {"generated_at": NOW, "rows": found})
        self.write("export/bgp.json", {"generated_at": NOW, "rows": [{"device": "leaf-01", "neighbor": "x", "state": "IDLE"}]})

    def write(self, name, payload):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload))

    def write_histories(self):
        for directory, history in (
            ("optical-history", self.optical), ("ber-history", self.ber), ("pfc-ecn-history", self.pfc),
        ):
            for device in {key.split(":")[0] for key in history}:
                self.write(f"{directory}/{device}.json", {
                    "history": {key: rec for key, rec in history.items() if key.startswith(device + ":")}, "current": {}})

    def measured(self, processes):
        with mock.patch.dict(os.environ, {"PREDICTIVE_MAX_PARALLEL": str(processes)}):
            features, status = predictive_analyzer._measure(self.root, self.root, None, set())
        return [vars(feature) for feature in features], status

    def assert_same(self):
        alone, status = self.measured(1)
        self.assertEqual(
            {(f["entity_key"], f["family"]) for f in alone if f["port"]},
            {(key, family) for key in self.optical for family in ("physical", "congestion")}
            | {("new-01:swp1", "physical")},
        )
        for processes in (2, 3, 9):
            with self.subTest(processes=processes):
                self.assertEqual((alone, status), self.measured(processes))
        return {(f["entity_key"], f["family"]): f for f in alone}

    def test_every_reading_is_the_same(self):
        self.write_histories()
        found = self.assert_same()
        # What needs the rest of the fabric is there, and was compared
        self.assertEqual(found["leaf-02:swp1", "physical"]["peer_group_size"], 13)
        self.assertEqual(found["leaf-01:swp1", "physical"]["peer_group_size"], 5)
        self.assertTrue(found["spine-01:swp1", "physical"]["context"]["switch_link"])
        self.assertEqual(found["spine-01:swp1", "congestion"]["context"]["neighbor_device"], "leaf-01")

    def test_with_the_histories_in_one_old_file(self):
        self.write_histories()
        for name in ("ber-history", "pfc-ecn-history"):
            for path in (self.root / name).iterdir():
                path.unlink()
            (self.root / name).rmdir()
        self.write("ber_history.json", {"ber_history": self.ber})
        self.write("pfc_ecn_history.json", {"history": self.pfc})
        self.assert_same()

    def test_one_process_does_it_where_more_are_refused(self):
        self.write_histories()
        alone = self.measured(1)
        with mock.patch.object(predictive_analyzer, "ProcessPoolExecutor", side_effect=PermissionError):
            self.assertEqual(alone, self.measured(3))

    def test_every_switch_is_read_once(self):
        self.write_histories()
        with mock.patch.dict(os.environ, {"PREDICTIVE_MAX_PARALLEL": "3"}):
            shares = predictive_analyzer._shares_of_switches(self.root)
        self.assertEqual(len(shares), 3)
        for device in ("leaf-01", "leaf-02", "spine-01", "oob-01", "new-01"):
            self.assertEqual(sum(device in share for share in shares), 1, device)
        self.assertTrue(all(shares[1:]))
        # A small fabric is read by one: a second process costs more than it takes over
        with mock.patch.dict(os.environ, {"PREDICTIVE_MAX_PARALLEL": ""}), mock.patch("os.cpu_count", return_value=4):
            self.assertEqual(predictive_analyzer._shares_of_switches(self.root), [])
            with mock.patch.object(predictive_analyzer, "SHARE_MIN_BYTES", 1):
                self.assertEqual(len(predictive_analyzer._shares_of_switches(self.root)), 4)


if __name__ == "__main__":
    unittest.main()
