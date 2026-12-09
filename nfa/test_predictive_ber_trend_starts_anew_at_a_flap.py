#!/usr/bin/env python3
"""A link that came up again starts its BER trend anew.

Seen on a fabric with real transceivers, on the port to a server that was
being installed, for the fourth collection: its BER read 5e-12 three times,
then 1e-10 three times, then 1e-11 twice, and the line through them was
"climbing BER velocity (+0.59 decades/24h)". One move had been taken for no
climb, and then a second move that rested on one reading; the second 1e-11
made it two moves that each held. The port had flapped before each of the
three levels.

On that fabric 108 BER readings differed from the one before with a flap of
the port between the two: 54 up, 54 down, 66 of them by more than one step
of the reading. Of the 210 that differed with no flap between, none moved
more than a step. A link that came up again has trained anew and reads at
another level, which is no trend. The BER trend of a port is now read from
the readings since its last flap; the RX power and the laser bias are the
module's and are read as before.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from predictive_engine import (  # noqa: E402
    FeatureExtractor,
    NFASnapshot,
    NFASnapshotLoader,
    PhysicalPortSample,
    PredictiveRiskModel,
)
from predictive_engine.features import SAME_COLLECTION_SECONDS, since_the_last_flap  # noqa: E402

NOW = 1_796_848_380.0
HOUR = 3600.0
PORT = "leaf01:swp1s0"
# The collections of that day, hours before the last.
AGES = (23.77, 21.75, 14.02, 12.72, 11.62, 10.35, 7.52, 6.07, 0.0)

AS_THE_FABRIC_HAD_IT = (5e-12, 5e-12, 5e-12, 1e-10, 1e-10, 1e-10, 1e-11, 0.0, 1e-11)
A_CLIMB = (1e-10, 1e-10, 2e-10, 4e-10, 8e-10, 2e-9, 4e-9, 8e-9, 2e-8)
# The intervals in which that port flapped, as (began, ended, flaps).
ITS_FLAPS = ((38.52, 23.77, 9), (14.02, 12.72, 1), (10.35, 7.52, 3), (7.52, 6.07, 2), (7.52, 0.0, 1), (6.07, 0.0, 7))


def at(hours_ago):
    return NOW - hours_ago * HOUR


def sample(hours_ago, **readings):
    return PhysicalPortSample(device="leaf01", port="swp1s0", timestamp=at(hours_ago), **readings)


def snapshot_of(bers, *, last_flap=None, **port1):
    """Eight ports of one switch; the first read ``bers`` through the day."""
    snapshot = NFASnapshot(timestamp=NOW)
    for number in range(1, 9):
        name = f"swp{number}s0"
        snapshot.physical[f"leaf01:{name}"] = [
            PhysicalPortSample(**{
                "device": "leaf01", "port": name, "timestamp": at(age),
                "rx_power_dbm": 3.57, "tx_power_dbm": 2.10, "bias_current_ma": 105.0,
                "temperature_c": 48.0, "link_margin_db": 9.1, "raw_ber": 1e-10, "effective_ber": 15e-255,
                "health_status": "excellent", "ber_grade": "excellent",
                **({"raw_ber": ber, **{key: value[index] if isinstance(value, tuple) else value
                                       for key, value in port1.items()}} if number == 1 else {}),
            })
            for index, (age, ber) in enumerate(zip(AGES, bers))
        ]
    if last_flap is not None:
        snapshot.last_flap[PORT] = last_flap
    return snapshot


def slopes_of(snapshot, port=PORT):
    features = next(f for f in FeatureExtractor().extract_physical(snapshot) if f.entity_key == port)
    return features.as_dict()


class SinceTheLastFlapTests(unittest.TestCase):
    def test_a_port_that_did_not_flap_keeps_every_reading(self):
        samples = [sample(age) for age in AGES]
        self.assertEqual(since_the_last_flap(samples, None), samples)

    def test_the_readings_from_the_collection_of_the_flap_on(self):
        samples = [sample(age) for age in AGES]
        self.assertEqual(since_the_last_flap(samples, at(7.52)), samples[6:])
        self.assertEqual(since_the_last_flap(samples, at(0.0)), samples[8:])

    def test_the_reading_of_the_collection_before_is_left_out_at_any_pace(self):
        # Collected every ten minutes, and every three.
        for minutes in (10.0, 3.0):
            with self.subTest(minutes=minutes):
                samples = [sample(index * minutes / 60.0) for index in (3, 2, 1, 0)]
                self.assertEqual(since_the_last_flap(samples, at(minutes / 60.0)), samples[2:])

    def test_two_analyzers_of_one_collection_are_seconds_apart(self):
        # The BER of a port may be read before its flaps are, or after.
        flap = at(6.07)
        for seconds in (-SAME_COLLECTION_SECONDS, -20.0, 0.0, 40.0):
            with self.subTest(seconds=seconds):
                reading = PhysicalPortSample(device="leaf01", port="swp1s0", timestamp=flap + seconds)
                self.assertEqual(since_the_last_flap([sample(7.52), reading], flap), [reading])

    def test_a_flap_before_every_reading_leaves_none_out(self):
        samples = [sample(age) for age in AGES]
        self.assertEqual(since_the_last_flap(samples, at(30.0)), samples)


class TrendTests(unittest.TestCase):
    def test_the_port_as_the_fabric_had_it(self):
        before = slopes_of(snapshot_of(AS_THE_FABRIC_HAD_IT))
        self.assertAlmostEqual(before["log10_ber_slope_24h"], 0.59, delta=0.01)
        since = slopes_of(snapshot_of(AS_THE_FABRIC_HAD_IT, last_flap=at(0.0)))
        self.assertEqual(since["log10_ber_slope_24h"], 0.0)

    def test_a_port_that_flapped_before_each_level(self):
        # As the readings came in: no slope at any of the collections.
        for upto in range(4, len(AGES) + 1):
            with self.subTest(readings=upto):
                snapshot = NFASnapshot(timestamp=at(AGES[upto - 1]))
                snapshot.physical[PORT] = [
                    sample(age, raw_ber=ber, health_status="excellent")
                    for age, ber in zip(AGES[:upto], AS_THE_FABRIC_HAD_IT)]
                flapped = [ended for _, ended, _ in ITS_FLAPS if ended >= AGES[upto - 1]]
                snapshot.last_flap[PORT] = at(min(flapped))
                self.assertEqual(slopes_of(snapshot)["log10_ber_slope_24h"], 0.0)

    def test_a_climb_on_a_link_that_did_not_flap(self):
        climb = slopes_of(snapshot_of(A_CLIMB))["log10_ber_slope_24h"]
        self.assertGreater(climb, 2.0)
        # And one that flapped before its first reading.
        self.assertEqual(slopes_of(snapshot_of(A_CLIMB, last_flap=at(30.0)))["log10_ber_slope_24h"], climb)

    def test_a_climb_since_the_flap_is_a_climb(self):
        readings = (5e-12,) + A_CLIMB[1:]
        since = slopes_of(snapshot_of(readings, last_flap=at(21.75)))["log10_ber_slope_24h"]
        self.assertGreater(since, 2.0)
        # The reading before the flap is no part of it.
        self.assertLess(since, slopes_of(snapshot_of(readings))["log10_ber_slope_24h"])
        self.assertEqual(since, slopes_of(snapshot_of((1e-7,) + A_CLIMB[1:], last_flap=at(21.75)))["log10_ber_slope_24h"])

    def test_a_port_that_flapped_since_the_reading_before_has_no_trend_yet(self):
        self.assertEqual(slopes_of(snapshot_of(A_CLIMB, last_flap=at(0.0)))["log10_ber_slope_24h"], 0.0)

    def test_the_flap_of_another_port_changes_nothing(self):
        snapshot = snapshot_of(A_CLIMB)
        snapshot.last_flap["leaf01:swp2s0"] = at(0.0)
        self.assertGreater(slopes_of(snapshot)["log10_ber_slope_24h"], 2.0)
        self.assertEqual(slopes_of(snapshot, "leaf01:swp2s0")["log10_ber_slope_24h"], 0.0)

    def test_the_rx_power_and_the_bias_are_read_across_the_flap(self):
        falling = tuple(3.57 - 0.21 * index for index in range(len(AGES)))
        rising = tuple(105.0 + 1.5 * index for index in range(len(AGES)))
        without = slopes_of(snapshot_of(AS_THE_FABRIC_HAD_IT, rx_power_dbm=falling, bias_current_ma=rising))
        across = slopes_of(snapshot_of(
            AS_THE_FABRIC_HAD_IT, last_flap=at(0.0), rx_power_dbm=falling, bias_current_ma=rising))
        self.assertLess(across["rx_power_slope_24h"], -1.0)
        self.assertGreater(across["bias_current_slope_24h"], 5.0)
        for name in ("rx_power_slope_24h", "bias_current_slope_24h", "temp_slope_24h"):
            self.assertEqual(across[name], without[name], name)


class LoadedSnapshotTests(unittest.TestCase):
    """What the loader makes of the files of a collection."""

    def load(self, flaps, bers=AS_THE_FABRIC_HAD_IT):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "monitor-results"
            (root / "ber-history").mkdir(parents=True)
            (root / "flap_history.json").write_text(json.dumps({
                "last_update": NOW,
                "flapping_hist": {PORT: [
                    [at(ended), 18000, count, at(began), (began - ended) * HOUR] for began, ended, count in flaps]},
                "carrier_transitions_stats": {PORT: 18000},
            }))
            (root / "ber-history" / "leaf01.json").write_text(json.dumps({"history": {PORT: [
                {"timestamp": at(age) + 14.0, "raw_ber": ber, "status": "excellent"}
                for age, ber in zip(AGES, bers)]}}))
            return NFASnapshotLoader().load(root, now=NOW)

    def test_when_the_port_last_flapped(self):
        self.assertEqual(self.load(ITS_FLAPS).last_flap, {PORT: at(0.0)})
        self.assertEqual(self.load(ITS_FLAPS[:4]).last_flap, {PORT: at(6.07)})

    def test_a_port_with_no_flap_kept(self):
        self.assertEqual(self.load(()).last_flap, {})

    def test_an_interval_that_is_no_longer_of_the_day_still_says_when(self):
        snapshot = self.load(ITS_FLAPS[:1])
        self.assertEqual(snapshot.last_flap, {PORT: at(23.77)})
        self.assertEqual(snapshot.physical[PORT][-1].flaps_24h, 0)

    def test_the_port_of_the_fabric_from_its_files(self):
        self.assertEqual(slopes_of(self.load(ITS_FLAPS))["log10_ber_slope_24h"], 0.0)
        self.assertAlmostEqual(slopes_of(self.load(()))["log10_ber_slope_24h"], 0.59, delta=0.01)

    def test_a_climb_from_its_files(self):
        self.assertGreater(slopes_of(self.load((), A_CLIMB))["log10_ber_slope_24h"], 2.0)
        self.assertGreater(slopes_of(self.load(ITS_FLAPS[:1], A_CLIMB))["log10_ber_slope_24h"], 2.0)
        self.assertEqual(slopes_of(self.load(ITS_FLAPS, A_CLIMB))["log10_ber_slope_24h"], 0.0)


class PredictedSeverityTests(unittest.TestCase):
    """The same through the model."""

    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signal(self, bers, **more):
        features = self.extractor.extract_all(snapshot_of(bers, **more))
        return {signal.port: signal for signal in self.model.predict_features(features)}["swp1s0"]

    def ber_words(self, signal):
        return [reason for reason in signal.top_reasons if "rising pre-FEC" in reason or "climbing BER" in reason]

    def test_the_port_as_it_was_listed(self):
        signal = self.signal(AS_THE_FABRIC_HAD_IT, flaps_1h=1, flaps_24h=23)
        self.assertEqual(signal.top_reasons, [
            "climbing BER velocity (+0.59 decades/24h)", "link carrier instability (1 flaps/1h, 23/24h)"])
        self.assertEqual(signal.severity, "WARNING")

    def test_the_port_of_the_fabric_cites_no_climb(self):
        signal = self.signal(AS_THE_FABRIC_HAD_IT, last_flap=at(0.0), flaps_1h=1, flaps_24h=14)
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertEqual(signal.top_reasons, ["link carrier instability (1 flaps/1h, 14/24h)"])
        self.assertEqual(signal.severity, "INFO", signal.risk_score)

    def test_a_port_that_flaps_all_day_is_listed_for_that_alone(self):
        signal = self.signal(AS_THE_FABRIC_HAD_IT, last_flap=at(0.0), flaps_1h=1, flaps_24h=23)
        self.assertEqual(signal.top_reasons, ["link carrier instability (1 flaps/1h, 23/24h)"])
        self.assertEqual((signal.severity, signal.risk_score), ("WARNING", 52.75))

    def test_a_climb_since_the_flap_is_cited(self):
        signal = self.signal((5e-12,) + A_CLIMB[1:], last_flap=at(21.75))
        self.assertEqual(len(self.ber_words(signal)), 1, signal.top_reasons)

    def test_a_bad_level_after_a_flap_is_found_by_its_level(self):
        signal = self.signal(AS_THE_FABRIC_HAD_IT[:-1] + (4e-6,), last_flap=at(0.0))
        self.assertEqual(signal.slope_metrics["log10_ber_slope_per_24h"], 0.0)
        self.assertIn("elevated pre-FEC raw BER (10^-5.4)", signal.top_reasons)


if __name__ == "__main__":
    unittest.main()
