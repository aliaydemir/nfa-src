#!/usr/bin/env python3
"""A port's newest samples are kept apart from the older ones while a
collection is scored.

Seen on a fabric of 51,000 ports that was collected every ten minutes for two
hours: scoring took 140 seconds at the first collection and 200 at the
twelfth, five more with each, while the collection itself stayed as long. The
congestion history keeps a day of samples for every port, 144 of them at ten
minutes, and the optical one 100.

Scoring keeps one port in memory and the others in a file. A port was one
record of that file, and every writer after the first read the whole of it
and wrote it again to touch its newest sample: the current readings, the
published rows, the entries of the BER history, the flap counts, and a last
pass that put every series in time order. Each reading of a history was
looked for among all the samples the port already had.

The newest samples of a port are now a record of their own. The older ones
are put away in records that are read again only when a reading falls among
them or scoring asks for the whole series, which is put in time order as it
is read. With the histories of a full day the same fabric scored in under
half the time, with the same result for every port.
"""

from __future__ import annotations

from dataclasses import dataclass
import io
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import predictive_analyzer  # noqa: E402
from predictive_engine import FeatureExtractor, NFASnapshotLoader  # noqa: E402
from predictive_engine.port_history import CHUNK, TAIL, PortHistory  # noqa: E402

NOW = 1_797_070_000.0
STEP = 600.0
REACH = 120.0


@dataclass
class Sample:
    timestamp: float
    value: int = 0
    seen: bool = False


class Counting(PortHistory):
    """A history that says how many records it read from its file."""

    def __init__(self):
        super().__init__(io.BytesIO())
        self.reads = 0

    def _read(self, place):
        self.reads += 1
        return super()._read(place)

    def _read_newest(self, place):
        self.reads += 1
        return super()._read_newest(place)


def upsert(history, key, timestamp):
    """What the loader does with a reading: the sample it belongs to, or a new one."""
    sample = history.near(key, timestamp, REACH)
    if sample is None:
        sample = Sample(timestamp)
        history.add(key, sample)
    return sample


def upsert_in_a_list(series, timestamp):
    """The same on a series held in memory, as the loader does without a file."""
    for existing in reversed(series):
        if abs(existing.timestamp - timestamp) <= REACH:
            return existing
    sample = Sample(timestamp)
    series.append(sample)
    return sample


def a_day(history, key, samples=144):
    for index in range(samples):
        upsert(history, key, NOW - (samples - 1 - index) * STEP).value = index
    history.flush()


class NewestApartTests(unittest.TestCase):
    def test_a_day_of_samples_is_all_there(self):
        history = Counting()
        a_day(history, "leaf01:swp1")
        series = history["leaf01:swp1"]
        self.assertEqual(len(series), 144)
        self.assertEqual([sample.value for sample in series], list(range(144)))

    def test_the_newest_sample_is_read_without_the_older_ones(self):
        history = Counting()
        a_day(history, "leaf01:swp1")
        before = history.reads
        series = history["leaf01:swp1"]
        self.assertEqual(len(series), 144)
        self.assertEqual(series[-1].value, 143)
        self.assertEqual(next(iter(reversed(series))).value, 143)
        self.assertEqual(history.reads - before, 1)

    def test_a_search_from_the_end_that_goes_on_reads_the_rest(self):
        history = Counting()
        a_day(history, "leaf01:swp1")
        series = history["leaf01:swp1"]
        self.assertEqual([sample.value for sample in reversed(series)], list(range(143, -1, -1)))
        self.assertIs(series[-1], list(series)[-1])

    def test_a_reading_of_the_newest_samples_does_not_read_the_older_ones(self):
        history = Counting()
        a_day(history, "leaf01:swp1")
        a_day(history, "leaf01:swp2")
        before = history.reads
        # The current reading of the collection, and the published row a little after it.
        upsert(history, "leaf01:swp1", NOW + 15.0).seen = True
        upsert(history, "leaf01:swp1", NOW + 400.0).value = 999
        history.flush()
        self.assertEqual(history.reads - before, 1)
        series = history["leaf01:swp1"]
        self.assertEqual(len(series), 145)
        self.assertTrue(series[-2].seen)
        self.assertEqual((series[-2].value, series[-1].value), (143, 999))

    def test_a_reading_among_the_older_samples_finds_its_sample(self):
        history = Counting()
        a_day(history, "leaf01:swp1")
        a_day(history, "leaf01:swp2")
        old = NOW - 100 * STEP
        upsert(history, "leaf01:swp1", old + 30.0).seen = True
        history.flush()
        series = list(history["leaf01:swp1"])
        self.assertEqual(len(series), 144)
        self.assertEqual([sample.value for sample in series if sample.seen], [43])

    def test_a_reading_between_two_older_samples_is_a_sample_of_its_own(self):
        history = Counting()
        a_day(history, "leaf01:swp1")
        a_day(history, "leaf01:swp2")
        upsert(history, "leaf01:swp1", NOW - 100 * STEP + 300.0).value = -1
        history.flush()
        self.assertEqual(history["leaf01:swp1"][-1].value, -1)
        # It was added last; scoring reads it in its place in time.
        history.finalize = lambda samples: samples.sort(key=lambda sample: sample.timestamp)
        series = history["leaf01:swp1"]
        self.assertEqual(len(series), 145)
        self.assertEqual(series[-1].value, 143)
        self.assertEqual([sample.value for sample in series[42:46]], [42, 43, -1, 44])

    def test_a_reading_after_every_sample_is_not_looked_for(self):
        history = Counting()
        a_day(history, "leaf01:swp1", samples=TAIL + CHUNK - 1)
        a_day(history, "leaf01:swp2")
        before = history.reads
        self.assertIsNone(history.near("leaf01:swp1", NOW + REACH + 1.0, REACH))
        self.assertIsNotNone(history.near("leaf01:swp1", NOW + REACH, REACH))
        self.assertEqual(history.reads - before, 1)

    def test_a_port_never_seen_has_no_sample(self):
        history = Counting()
        self.assertIsNone(history.near("leaf01:swp1", NOW, REACH))
        self.assertNotIn("leaf01:swp1", history)
        self.assertEqual(len(history), 0)

    def test_a_series_edited_in_place_is_kept_whole(self):
        history = Counting()
        a_day(history, "leaf01:swp1")
        series = history.setdefault("leaf01:swp1", [])
        self.assertEqual(len(series), 144)
        series.reverse()
        series.append(Sample(NOW - 2000 * STEP, value=-5))
        history.flush()
        self.assertEqual([sample.value for sample in history["leaf01:swp1"]], [143 - index for index in range(144)] + [-5])

    def test_what_scoring_does_to_a_series_is_done_to_every_part_of_it(self):
        history = Counting()
        a_day(history, "leaf01:swp1")

        def mark(samples):
            samples.sort(key=lambda sample: sample.timestamp)
            for sample in samples:
                sample.seen = True

        history.finalize = mark
        series = history["leaf01:swp1"]
        self.assertTrue(series[-1].seen)
        self.assertTrue(all(sample.seen for sample in series))
        self.assertEqual(len(list(series)), 144)

    def test_any_order_of_readings_gives_the_series_of_a_list(self):
        for seed in range(40):
            rng = random.Random(seed)
            history = Counting()
            lists = {}
            keys = [f"leaf01:swp{number}" for number in range(1, 4)]
            for _ in range(rng.randint(1, 4)):
                # A writer goes through the ports one after the other.
                for key in keys:
                    kind = rng.choice(("history", "history", "current", "old", "scattered"))
                    count = rng.choice((1, 3, 13, 40, 100, 160))
                    if kind == "history":
                        stamps = [NOW - (count - 1 - index) * STEP + rng.uniform(-150, 150) for index in range(count)]
                    elif kind == "current":
                        stamps = [NOW + rng.uniform(-200, 500)]
                    elif kind == "old":
                        stamps = [NOW - rng.randint(0, 200) * STEP + rng.uniform(-150, 150) for _ in range(13)]
                    else:
                        stamps = [NOW - rng.uniform(0, 200 * STEP) for _ in range(count)]
                    for stamp in stamps:
                        mark = rng.randint(1, 1_000_000)
                        upsert(history, key, stamp).value += mark
                        upsert_in_a_list(lists.setdefault(key, []), stamp).value += mark
            history.flush()
            history.finalize = lambda samples: samples.sort(key=lambda sample: sample.timestamp)
            for key in keys:
                expected = sorted(lists.get(key, []), key=lambda sample: sample.timestamp)
                with self.subTest(seed=seed, key=key):
                    series = history[key]
                    self.assertEqual(len(series), len(expected))
                    self.assertEqual(list(series), expected)
                    self.assertEqual(list(reversed(history[key])), expected[::-1])
                    if expected:
                        self.assertEqual(history[key][-1], expected[-1])
                        self.assertEqual(history[key][0], expected[0])


class ScoringTests(unittest.TestCase):
    """A fabric with a day of histories scores the same from the file as from memory."""

    PORTS = tuple(f"swp{number}" for number in range(1, 7))

    def fabric(self, root):
        rng = random.Random(11)
        optical_rows, ber_rows, pfc_rows, flap_rows, stats = [], [], [], [], {}
        for device in ("leaf01", "leaf02", "spine01"):
            optical, optical_now, ber, ber_now, pfc = {}, {}, {}, {}, {}
            for number, port in enumerate(self.PORTS):
                key = f"{device}:{port}"
                rx = -2.0 + number / 10
                optical[key] = [
                    {"timestamp": NOW - (99 - index) * STEP + 30.0, "health": "good", "temperature_c": 48.0,
                     "rx_power_dbm": round(rx - index / 400 + rng.uniform(-0.02, 0.02), 3), "tx_power_dbm": 1.2,
                     "bias_current_ma": 7.2 + index / 500, "voltage_v": 3.28, "link_margin_db": 6.5}
                    for index in range(100)]
                optical_now[key] = dict(optical[key][-1], last_updated=NOW + 30.0, health_status="good", link_state="up")
                # The dozen entries of the BER history, one of them between two collections.
                ber[key] = [
                    {"timestamp": NOW - (12 - index) * STEP + (20.0 if index != 4 else 290.0), "raw_ber": 1.5e-9 * (index + 1),
                     "effective_ber": 1e-200, "symbol_errors": 5 * index, "status": "excellent"}
                    for index in range(13)]
                ber_now[key] = dict(ber[key][-1], delta_rx_errors=0, delta_packets=1000)
                pause = 4000.0 if (device, port) == ("leaf02", "swp3") else 0.0
                pfc[key] = [
                    {"timestamp": NOW - (143 - index) * STEP + 60.0, "sample_duration_seconds": 600.0,
                     "sample_status": "collection_error" if index in (7, 90) else "analyzed",
                     "signal": "pfc" if pause and index > 100 else "quiet",
                     "deltas": {"rx_pause_frames": int(pause * (index - 100)) if pause and index > 100 else 0,
                                "tx_pause_frames": 0, "ecn_marked_frames": 0},
                     "ecn_share_percent": 0.0, "loss_delta": 0}
                    for index in range(144)]
                stats[key] = 18000
                optical_rows.append({"device": device, "interface": port, "health": "good", "rx_power_dbm": rx})
                ber_rows.append({"device": device, "interface": port, "status": "excellent", "raw_ber": 2e-8})
                pfc_rows.append({"device": device, "interface": port, "sample_status": "analyzed", "signal": "quiet"})
                flap_rows.append({"device": device, "interface": port, "flaps_1h": 0, "flaps_24h": 0,
                                  "total_transitions": 18000})
            for name, payload in (("optical-history", {"history": optical, "current": optical_now}),
                                  ("ber-history", {"history": ber, "current": ber_now}),
                                  ("pfc-ecn-history", {"history": pfc})):
                (root / name).mkdir(exist_ok=True)
                (root / name / f"{device}.json").write_text(json.dumps(payload))
        (root / "export").mkdir()
        # The rows were published seven minutes after the readings.
        for name, rows in (("optical", optical_rows), ("ber", ber_rows), ("pfc-ecn", pfc_rows), ("flap", flap_rows)):
            (root / "export" / f"{name}.json").write_text(json.dumps({"generated_at": NOW + 420.0, "rows": rows}))
        (root / "flap_history.json").write_text(json.dumps({
            "last_update": NOW,
            "flapping_hist": {"leaf01:swp2": [[NOW - 600.0, 18004, 2, NOW - 1200.0, 600.0]]},
            "carrier_transitions_stats": stats,
        }))
        (root / "topology.dot").write_text(
            'graph "fabric" { "leaf01":"swp1" -- "spine01":"swp1" "leaf02":"swp3" -- "spine01":"swp2" }')

    def scored(self, root, spool):
        snapshot = NFASnapshotLoader().load(root, now=NOW + 420.0, port_spool=spool)
        return (
            FeatureExtractor().extract_all(snapshot),
            predictive_analyzer._build_raw_status_map(snapshot),
            {key: len(series) for key, series in snapshot.physical.items()},
            {key: [(sample.timestamp, sample.signal, sample.neighbor_device) for sample in series]
             for key, series in snapshot.congestion.items()},
        )

    def test_the_file_and_the_memory_score_alike(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.fabric(root)
            in_memory = self.scored(root, None)
            with tempfile.TemporaryFile(dir=root) as spool:
                on_disk = self.scored(root, spool)
        features, statuses, physical, congestion = in_memory
        self.assertEqual(on_disk[0], features)
        self.assertEqual(on_disk[1], statuses)
        self.assertEqual(on_disk[2], physical)
        self.assertEqual(on_disk[3], congestion)
        # 100 optical samples, the BER entry between two collections and the published row.
        self.assertEqual(set(physical.values()), {102})
        self.assertEqual({len(series) for series in congestion.values()}, {145})
        self.assertEqual(congestion["leaf02:swp3"][-1][2], "spine01")
        by_key = {feature.entity_key: feature for feature in features}
        self.assertGreater(by_key["leaf02:swp3"].slope_metrics["rx_pause_log_slope_per_1h"], 0.0)
        self.assertEqual(by_key["leaf01:swp1"].slope_metrics["rx_pause_log_slope_per_1h"], 0.0)


if __name__ == "__main__":
    unittest.main()
