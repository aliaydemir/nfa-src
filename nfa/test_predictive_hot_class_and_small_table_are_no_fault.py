#!/usr/bin/env python3
"""A class of hot switches is no outlier, and three routes are no routing table.

Seen on a fabric of 572 switches: all 72 of its backend spines became
findings at once, 35 of them critical with a horizon of a day, for "localized
thermal outlier vs peer group (+12.0 °C above peers)" and "routing table
churn/drop (drop=66.7%)". Both were the model's own.

- Thermal peers are the switches of one hardware model, and the leaves and
  the spines of that fabric were the same model: 370 switches. The spines
  ran at 74 to 79 °C, the leaves at 63 to 70 °C, so every spine was 7 to
  12 °C "above its peers". That was 32 to 38 points, under the list on its
  own, for as long as the fabric had been watched.
- A spine had three routes in the tables that are counted and then one. The
  drop was taken as a share of the table whatever its size: two thirds, and
  the most points a drop gives. The routes analysis itself records a drop
  only of a table of 50 routes or more.

A switch is a thermal outlier when no more than two of its peers are as hot
(within 3 °C of it, or hotter), and a drop counts from a table of 50 routes.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import process_routes_data  # noqa: E402
from predictive_engine import (  # noqa: E402
    FeatureExtractor,
    HardwareControlSample,
    NFASnapshot,
    NFASnapshotLoader,
    PredictiveRiskModel,
)
from predictive_engine.features import (  # noqa: E402
    ROUTE_DROP_MIN_ROUTES,
    THERMAL_AS_HOT_WITHIN_C,
    THERMAL_OUTLIER_MAX_AS_HOT,
    peer_group_z_and_mad,
    peers_as_hot,
)

NOW = 1_796_710_000.0
HOUR = 3600.0

# The ASIC temperatures of that fabric, to the degree: 256 leaves, 72 spines.
LEAF_TEMPS = [63.0] * 11 + [66.0] * 187 + [69.0] * 58
SPINE_TEMPS = [(74.0, 75.0, 76.0, 78.0, 79.0)[index % 5] for index in range(72)]


def fabric_temps(extra=None):
    temps = {"leaf%03d" % index: temp for index, temp in enumerate(LEAF_TEMPS)}
    temps.update({"spine%02d" % index: temp for index, temp in enumerate(SPINE_TEMPS)})
    temps.update(extra or {})
    return temps


class PeersAsHotTests(unittest.TestCase):
    def test_how_many_others_are_as_hot(self):
        got = peers_as_hot({"a": 62.9, "b": 66.0, "c": 69.0, "d": 72.0, "e": 80.0})
        # Within three degrees of it, or hotter; itself is not counted.
        self.assertEqual(got, {"a": 4, "b": 3, "c": 3, "d": 2, "e": 0})
        # 73.1 is hotter than 73.0 and counts for it; 70.0 is 3.1 under 73.1 and does not.
        self.assertEqual(peers_as_hot({"a": 70.0, "b": 73.0, "c": 73.1}), {"a": 2, "b": 2, "c": 1})
        self.assertEqual(peers_as_hot({"only": 50.0}), {"only": 0})
        self.assertEqual(peers_as_hot({}), {})

    def test_the_limits(self):
        self.assertEqual((THERMAL_AS_HOT_WITHIN_C, THERMAL_OUTLIER_MAX_AS_HOT), (3.0, 2))

    def test_every_spine_stood_out_against_the_model_and_none_among_the_spines(self):
        temps = fabric_temps()
        stats = peer_group_z_and_mad(temps, mad_floor=2.0)
        company = peers_as_hot(temps)
        for index in range(72):
            name = "spine%02d" % index
            _z, mad_z, delta = stats[name]
            with self.subTest(spine=name):
                # What made it a localized cooling fault ...
                self.assertGreaterEqual(mad_z, 3.5)
                self.assertGreaterEqual(delta, 7.0)
                # ... while at least fourteen others were as hot.
                self.assertGreaterEqual(company[name], 14)


class ThermalFindingTests(unittest.TestCase):
    """Through the model: switches of one hardware model."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signals(self, temps, models=None):
        snapshot = NFASnapshot(timestamp=NOW)
        for name, temp in temps.items():
            snapshot.hardware_control[name] = [HardwareControlSample(
                device=name, device_model=(models or {}).get(name, "SN5610"), timestamp=NOW,
                overall_grade="good", asic_temp_c=temp, cpu_temp_c=40.0, tlimit_c=105.0,
                memory_pct=20.0, load_per_core=0.1, bgp_total_neighbors=64, bgp_established_neighbors=64)]
        features = self.extractor.extract_all(snapshot)
        return {signal.device: signal for signal in self.model.predict_features(features)}

    def thermal(self, signal):
        return [reason for reason in signal.top_reasons if "thermal outlier" in reason]

    def test_the_spines_of_the_fabric_are_no_findings(self):
        signals = self.signals(fabric_temps())
        spines = [signals["spine%02d" % index] for index in range(72)]
        self.assertEqual({signal.severity for signal in spines}, {"INFO"})
        self.assertEqual([self.thermal(signal) for signal in spines if self.thermal(signal)], [])
        self.assertEqual({signals["leaf%03d" % index].severity for index in range(256)}, {"INFO"})

    def test_a_spine_hotter_than_the_spines_is_an_outlier(self):
        signal = self.signals(fabric_temps({"spine99": 90.0}))["spine99"]
        self.assertEqual(self.thermal(signal),
                         ["localized thermal outlier vs peer group (+24.0 °C above peers, MAD-Z=+12.0)"])
        self.assertNotEqual(signal.severity, "INFO")

    def test_a_leaf_hotter_than_every_switch_is_an_outlier(self):
        signal = self.signals(fabric_temps({"leaf999": 85.0}))["leaf999"]
        self.assertTrue(self.thermal(signal), signal.top_reasons)
        self.assertNotEqual(signal.severity, "INFO")

    def test_a_leaf_as_hot_as_the_spines_is_not_told_from_them(self):
        # Nothing says which job a switch of that model does: a leaf at the
        # level of the spines is one more of them.
        signal = self.signals(fabric_temps({"leaf999": 78.0}))["leaf999"]
        self.assertEqual(self.thermal(signal), [])

    def test_up_to_three_hot_switches_are_outliers_and_four_are_a_class(self):
        cool = {"leaf%02d" % index: 66.0 for index in range(30)}
        for hot, outliers in ((1, True), (2, True), (3, True), (4, False), (8, False)):
            with self.subTest(hot=hot):
                temps = dict(cool)
                temps.update({"hot%d" % index: 80.0 + 0.5 * index for index in range(hot)})
                signals = self.signals(temps)
                found = [bool(self.thermal(signals["hot%d" % index])) for index in range(hot)]
                self.assertEqual(found, [outliers] * hot)

    def test_a_switch_three_degrees_above_the_hot_ones_is_among_them(self):
        temps = {"leaf%02d" % index: 66.0 for index in range(30)}
        temps.update({"hot0": 80.0, "hot1": 80.0, "hot2": 80.0, "hotter": 83.0})
        self.assertEqual(self.thermal(self.signals(temps)["hotter"]), [])
        temps["hotter"] = 83.5
        self.assertTrue(self.thermal(self.signals(temps)["hotter"]))

    def test_a_model_of_two_is_held_against_every_switch(self):
        # Fewer than three of a model have no peers of their own.
        temps = fabric_temps({"border1": 90.0, "border2": 91.0})
        models = {"border1": "MSN4700", "border2": "MSN4700"}
        signals = self.signals(temps, models)
        self.assertTrue(self.thermal(signals["border1"]))
        self.assertTrue(self.thermal(signals["border2"]))
        # At the level of the spines they are one more of those.
        signals = self.signals(fabric_temps({"border1": 77.0, "border2": 78.0}), models)
        self.assertEqual(self.thermal(signals["border1"]) + self.thermal(signals["border2"]), [])

    def test_a_cooler_switch_is_what_it_was(self):
        signals = self.signals(fabric_temps({"leaf999": 40.0}))
        self.assertEqual(signals["leaf999"].severity, "INFO")
        self.assertEqual(self.thermal(signals["leaf999"]), [])


def write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


class RouteDropTests(unittest.TestCase):
    """Through the loader: the route history and the events of a switch."""

    def load(self, histories=None, events=None, hardware=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "monitor-results"
            root.mkdir()
            for host, totals in (histories or {}).items():
                write(root / "routes-history" / (host + ".json"), {"host": host, "history": [
                    {"timestamp": NOW - (len(totals) - 1 - index) * 3 * HOUR, "vrfs": {"tenant": {"total": total}}}
                    for index, total in enumerate(totals)]})
            if events is not None:
                write(root / "routes_events.json", {"updated_at": NOW, "events": events})
            if hardware is not None:
                write(root / "export" / "hardware.json", {"generated_at": NOW, "rows": hardware})
            return NFASnapshotLoader().load(root, now=NOW)

    def drop(self, snapshot, device):
        return max(sample.routes_drop_fraction for sample in snapshot.hardware_control[device])

    def test_the_floor_is_the_one_of_the_routes_analysis(self):
        self.assertEqual(ROUTE_DROP_MIN_ROUTES, process_routes_data.DROP_MIN_ROUTES)
        self.assertEqual(ROUTE_DROP_MIN_ROUTES, 50)

    def test_three_routes_that_became_one_are_no_drop(self):
        snapshot = self.load({"spine01": [3, 3, 3, 1]})
        self.assertEqual(self.drop(snapshot, "spine01"), 0.0)
        self.assertEqual(snapshot.hardware_control["spine01"][-1].routes_delta, -2)

    def test_a_table_of_fifty_can_drop_and_one_of_forty_nine_cannot(self):
        snapshot = self.load({"leaf01": [50, 20], "leaf02": [49, 20], "leaf03": [6, 4]})
        self.assertAlmostEqual(self.drop(snapshot, "leaf01"), 0.6)
        self.assertEqual(self.drop(snapshot, "leaf02"), 0.0)
        self.assertEqual(self.drop(snapshot, "leaf03"), 0.0)

    def test_the_frontend_leaf_of_the_fabric_did_drop(self):
        snapshot = self.load({"leaf01": [4099, 4102, 4095, 4098, 1814, 1691]})
        self.assertAlmostEqual(self.drop(snapshot, "leaf01"), (4098 - 1814) / 4098.0)

    def test_a_recorded_drop_counts_by_the_same_floor(self):
        events = [
            {"ts": NOW - HOUR, "host": "leaf01", "vrf": "tenant", "kind": "route-drop", "prev": 2298, "current": 66},
            {"ts": NOW - HOUR, "host": "spine01", "vrf": "tenant", "kind": "route-drop", "prev": 3, "current": 1},
            {"ts": NOW - HOUR, "host": "spine02", "vrf": "tenant", "kind": "route-drop", "prev": 49, "current": 0},
        ]
        snapshot = self.load(events=events)
        self.assertAlmostEqual(self.drop(snapshot, "leaf01"), (2298 - 66) / 2298.0)
        self.assertEqual(self.drop(snapshot, "spine01"), 0.0)
        self.assertEqual(self.drop(snapshot, "spine02"), 0.0)

    def test_the_spines_of_that_collection_are_no_findings(self):
        # As the collection had them: the hardware of 328 switches of one
        # model, and the routes of the spines three and then one.
        temps = fabric_temps()
        hardware = [{"device": name, "model": "SN5610", "health": "good", "asic_temp_c": temp, "cpu_temp_c": 43.0}
                    for name, temp in temps.items()]
        histories = {"spine%02d" % index: [3, 3, 3, 1] for index in range(72)}
        histories["leaf000"] = [4098, 4098, 1814]
        snapshot = self.load(histories, hardware=hardware)
        model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        signals = {signal.device: signal for signal in model.predict_features(FeatureExtractor().extract_all(snapshot))
                   if not getattr(signal, "port", None)}
        spines = [signals["spine%02d" % index] for index in range(72)]
        self.assertEqual({signal.severity for signal in spines}, {"INFO"})
        for signal in spines:
            self.assertFalse([reason for reason in signal.top_reasons
                              if "thermal outlier" in reason or "routing table" in reason], signal.top_reasons)
        # The leaf that lost more than half of 4,098 routes is one.
        self.assertTrue([reason for reason in signals["leaf000"].top_reasons if "routing table churn/drop" in reason],
                        signals["leaf000"].top_reasons)
        self.assertNotEqual(signals["leaf000"].severity, "INFO")


if __name__ == "__main__":
    unittest.main()
