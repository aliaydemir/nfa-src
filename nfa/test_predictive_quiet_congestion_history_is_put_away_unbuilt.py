#!/usr/bin/env python3
"""The quiet records of a port's congestion history are put away without
building their samples.

Seen on a fabric of 51,000 ports that was collected every ten minutes: with
the newest samples of a port kept apart, scoring a full day of histories
still took 167 seconds on invented data of that size, half of them for the
congestion history. That history keeps a day of records for every port, 144
at ten minutes, and on that fabric every one of them said that the port was
quiet: no pause frame, no marked packet, no loss. 7.3 million samples were
built from them, written to the working file and read back to fit four
trends through zeros.

A record that says nothing but that the port was quiet makes a sample that
differs from an empty one by its time and its length alone. The leading
records of that kind are now kept as those two numbers, and the samples are
built from them only when a reading falls among them or when another sample
of the port has something to fit a trend to. The newest sixteen records stay
samples. The same data scores in 94 seconds, with the same result for every
port.

Three smaller things went with it. The newest samples of a port are written
to the working file as they are, not packed: every writer that touches them
writes them and the next reads them, and packing cost as much as reading.
A port's current reading is taken right after its history, while the port is
at hand, in the optical and the BER history. And the windows of a series are
fitted from the samples a trend has already read, not read again each time.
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
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import predictive_analyzer  # noqa: E402
from predictive_engine import FeatureExtractor, NFASnapshotLoader  # noqa: E402
from predictive_engine import features as F  # noqa: E402
from predictive_engine.port_history import TAIL, PortHistory  # noqa: E402

NOW = 1_797_070_000.0
STEP = 600.0
REACH = 120.0


@dataclass
class Sample:
    timestamp: float
    value: int = 0


def built(stored):
    """The samples a run of plain ones stands for: one for each of its times."""
    built.calls += 1
    return [Sample(stamp, -1) for stamp in stored]


built.calls = 0


def history_with_a_plain_run(count=128, newest=16):
    """A port whose first ``count`` samples were put away unbuilt, and ``newest`` built ones after them."""
    built.calls = 0
    history = PortHistory(io.BytesIO())
    stamps = [NOW - (count + newest - 1 - index) * STEP for index in range(count + newest)]
    history.put_away_plain("leaf01:swp1", stamps[:count], count, stamps[0], stamps[count - 1], built)
    for index, stamp in enumerate(stamps[count:]):
        assert history.near("leaf01:swp1", stamp, REACH) is None
        history.add("leaf01:swp1", Sample(stamp, index))
    history.flush()
    return history, stamps


class PlainRunTests(unittest.TestCase):
    def test_the_series_counts_them_without_building_them(self):
        history, stamps = history_with_a_plain_run()
        series = history["leaf01:swp1"]
        self.assertEqual((len(series), series.plain), (144, 128))
        self.assertEqual(series[-1].value, 15)
        self.assertEqual([sample.value for sample in series.rest()], list(range(16)))
        self.assertEqual(next(iter(reversed(series))).value, 15)
        self.assertEqual(built.calls, 0)

    def test_the_whole_series_builds_them_in_their_place(self):
        history, stamps = history_with_a_plain_run()
        series = history["leaf01:swp1"]
        self.assertEqual([sample.timestamp for sample in series], stamps)
        self.assertEqual([sample.value for sample in series], [-1] * 128 + list(range(16)))
        self.assertEqual(built.calls, 1)
        # Built, they are no longer to be counted apart.
        self.assertEqual(series.plain, 0)

    def test_a_reading_among_them_finds_its_sample(self):
        history, stamps = history_with_a_plain_run()
        sample = history.near("leaf01:swp1", stamps[40] + 30.0, REACH)
        self.assertEqual((sample.timestamp, sample.value), (stamps[40], -1))
        sample.value = 7
        history.flush()
        series = history["leaf01:swp1"]
        self.assertEqual((len(series), series.plain), (144, 0))
        self.assertEqual([s.value for s in series][38:43], [-1, -1, 7, -1, -1])

    def test_a_reading_between_two_of_them_is_a_sample_of_its_own(self):
        history, stamps = history_with_a_plain_run()
        self.assertIsNone(history.near("leaf01:swp1", stamps[40] + 300.0, REACH))
        history.add("leaf01:swp1", Sample(stamps[40] + 300.0, 9))
        history.flush()
        history.finalize = lambda samples: samples.sort(key=lambda sample: sample.timestamp)
        series = history["leaf01:swp1"]
        self.assertEqual(len(series), 145)
        self.assertEqual([s.value for s in series][39:43], [-1, -1, 9, -1])

    def test_a_reading_after_all_of_them_builds_none(self):
        history, stamps = history_with_a_plain_run()
        sample = history.near("leaf01:swp1", NOW + 60.0, REACH)
        self.assertEqual(sample.value, 15)
        self.assertIsNone(history.near("leaf01:swp1", NOW + 400.0, REACH))
        history.add("leaf01:swp1", Sample(NOW + 400.0, 16))
        history.flush()
        self.assertEqual(built.calls, 0)
        series = history["leaf01:swp1"]
        self.assertEqual((len(series), series.plain, series[-1].value), (145, 128, 16))

    def test_only_a_port_without_samples_takes_them(self):
        history, stamps = history_with_a_plain_run()
        with self.assertRaises(ValueError):
            history.put_away_plain("leaf01:swp1", stamps[:8], 8, stamps[0], stamps[7], built)

    def test_the_newest_samples_keep_their_place_in_the_file_as_they_grow(self):
        stream = io.BytesIO()
        history = PortHistory(stream)
        for port in range(50):
            history.add(f"leaf01:swp{port}", Sample(NOW, 1))
        history.flush()
        size = stream.seek(0, 2)
        # Every writer after the first fills in a little more of each sample.
        for value in (10**3, 10**6, 10**9):
            for port in range(50):
                history.near(f"leaf01:swp{port}", NOW, REACH).value = value
            history.flush()
        self.assertEqual(stream.seek(0, 2), size)
        self.assertEqual({history[f"leaf01:swp{port}"][-1].value for port in range(50)}, {10**9})


class PlainRecordTests(unittest.TestCase):
    QUIET = {"timestamp": NOW, "sample_duration_seconds": 601.5, "sample_status": "analyzed", "signal": "quiet",
             "deltas": {"rx_pause_frames": 0, "tx_pause_frames": 0, "ecn_marked_frames": 0, "tx_frames": 123456},
             "ecn_share_percent": 0.0, "loss_delta": 0}

    def test_a_record_that_says_only_that_the_port_was_quiet(self):
        self.assertEqual(F._plain_quiet_seconds(self.QUIET), 601.5)
        self.assertEqual(F._plain_quiet_seconds({"sample_status": "analyzed", "signal": "quiet"}), 600.0)

    def test_any_other_record_is_built(self):
        for name, change in (
            ("a pause frame", {"deltas": {"rx_pause_frames": 3}}),
            ("a pause frame sent", {"deltas": {"tx_pause_frames": 1}}),
            ("a marked packet", {"deltas": {"ecn_marked_frames": 9}}),
            ("a buffer discard", {"deltas": {"tx_uc_buffer_discards": 2}}),
            ("a WRED discard", {"deltas": {"wred_discards": 2}}),
            ("a share of marked packets", {"ecn_share_percent": 0.4}),
            ("a loss", {"loss_delta": 1}),
            ("rates of its own", {"rates": {"rx_pause_frames": 0.0}}),
            ("a signal", {"signal": "pfc"}),
            ("a collection error", {"sample_status": "collection_error"}),
            ("a first sample", {"sample_status": "first_sample"}),
            ("no status", {"sample_status": None}),
            ("a sample over hours", {"sample_duration_seconds": 7200.5}),
            ("counters that are no table", {"deltas": [1, 2]}),
        ):
            with self.subTest(name):
                self.assertIsNone(F._plain_quiet_seconds({**self.QUIET, **change}))
        self.assertIsNone(F._plain_quiet_seconds("quiet"))

    def test_the_samples_built_from_the_times_are_the_loaders(self):
        (sample,) = F._plain_quiet_samples(("leaf01", "swp1", [NOW], [601.5]))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pfc-ecn-history").mkdir()
            (root / "pfc-ecn-history" / "leaf01.json").write_text(
                json.dumps({"history": {"leaf01:swp1": [self.QUIET]}}))
            (loaded,) = NFASnapshotLoader().load(root, now=NOW).congestion["leaf01:swp1"]
        self.assertEqual(sample, loaded)


class SlopeTests(unittest.TestCase):
    def test_a_window_is_fitted_as_linear_slope_fits_it(self):
        rng = random.Random(3)
        for _ in range(300):
            count = rng.randint(2, 60)
            stamps = sorted(NOW - rng.uniform(0, 86400.0) for _ in range(count))
            values = [rng.choice((0.0, rng.uniform(-3, 3), round(rng.uniform(-3, 3), 2))) for _ in range(count)]
            unit = rng.choice((3600.0, 86400.0))
            self.assertEqual(
                F._fitted_slope(list(zip(stamps, values)), unit),
                F.linear_slope(stamps, values, unit_seconds=unit))

    def test_zeros_have_no_trend_however_many_they_are(self):
        rng = random.Random(5)
        for count in (0, 1, 2, 3, 5, 16, 17, 144, 145, 300):
            stamps = sorted(NOW - rng.uniform(0, 90000.0) for _ in range(count))
            zeros = [0.0] * count
            self.assertEqual(repr(F.linear_slope(stamps, zeros, unit_seconds=3600.0)), "0.0")
            self.assertEqual(
                [repr(value) for value in F.windowed_slopes(stamps, zeros, unit_seconds=3600.0)], ["0.0"] * 4)


class ScoringTests(unittest.TestCase):
    """A fabric with a day of congestion history scores the same from the file as from memory."""

    # What each port's history holds beside quiet records: (index of the record, what it is).
    PORTS = {
        "swp1": (),
        "swp2": (),
        "swp3": ((90, "error"),),
        "swp4": ((100, "pause"), (101, "pause"), (102, "pause")),
        "swp5": ((140, "pause"), (143, "pause")),
        "swp6": ((50, "close"),),
        "swp7": ((30, "rates"),),
        "swp8": ((5, "error"),),
        "swp9": ((60, "long"),),
        "swp10": ((127, "marked"),),
        "swp11": ((128, "marked"),),
        "swp12": ((129, "marked"),),
    }
    SHORT = "swp13"

    def record(self, index, kind=None, count=144):
        rec = {"timestamp": NOW - (count - 1 - index) * STEP + 60.0, "sample_duration_seconds": 600.0 + index / 10,
               "sample_status": "analyzed", "signal": "quiet",
               "deltas": {"rx_pause_frames": 0, "tx_pause_frames": 0, "ecn_marked_frames": 0}, "ecn_share_percent": 0.0,
               "loss_delta": 0}
        if kind == "error":
            rec.update(sample_status="collection_error", signal="collection_error")
        elif kind == "pause":
            rec.update(signal="pfc", deltas={"rx_pause_frames": 60_000 * (index - 90), "tx_pause_frames": 0})
        elif kind == "marked":
            rec.update(signal="ecn", deltas={"ecn_marked_frames": 5000}, ecn_share_percent=1.5)
        elif kind == "close":
            # Read again a minute after the record before: a reading of the same sample.
            rec.update(timestamp=NOW - (count - index) * STEP + 120.0, loss_delta=4, signal="loss")
        elif kind == "rates":
            rec.update(rates={"rx_pause_frames": 0.0, "tx_pause_frames": 0.0, "ecn_marked_frames": 0.0})
        elif kind == "long":
            rec.update(sample_duration_seconds=30000.0)
        return rec

    def fabric(self, root):
        rows = []
        for device in ("leaf01", "leaf02", "spine01"):
            history = {}
            for port, others in self.PORTS.items():
                kinds = dict(others)
                history[f"{device}:{port}"] = [self.record(index, kinds.get(index)) for index in range(144)]
                rows.append({"device": device, "interface": port, "sample_status": "analyzed", "signal": "quiet"})
            history[f"{device}:{self.SHORT}"] = [self.record(index, count=20) for index in range(20)]
            rows.append({"device": device, "interface": self.SHORT, "sample_status": "analyzed", "signal": "quiet"})
            (root / "pfc-ecn-history").mkdir(exist_ok=True)
            (root / "pfc-ecn-history" / f"{device}.json").write_text(json.dumps({"history": history}))
        (root / "export").mkdir()
        # The rows were published seven minutes after the readings.
        (root / "export" / "pfc-ecn.json").write_text(json.dumps({"generated_at": NOW + 480.0, "rows": rows}))
        (root / "topology.dot").write_text(
            'graph "fabric" { "leaf01":"swp1" -- "spine01":"swp1" "leaf02":"swp4" -- "spine01":"swp4" }')

    def scored(self, root, spool):
        snapshot = NFASnapshotLoader().load(root, now=NOW + 480.0, port_spool=spool)
        plain = {key: getattr(series, "plain", 0) for key, series in snapshot.congestion.items()}
        features = FeatureExtractor().extract_all(snapshot)
        statuses = predictive_analyzer._build_raw_status_map(snapshot)
        return snapshot, features, statuses, plain

    def test_the_file_and_the_memory_score_alike(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.fabric(root)
            memory, features, statuses, _ = self.scored(root, None)
            calls = []
            build = F._plain_quiet_samples
            with (
                tempfile.TemporaryFile(dir=root) as spool,
                mock.patch.object(F, "_plain_quiet_samples",
                                  side_effect=lambda stored: calls.append(stored[1]) or build(stored)),
            ):
                # The loader hands the working file the function of that moment.
                disk, disk_features, disk_statuses, plain = self.scored(root, spool)
                built_for_scoring = sorted(set(calls))
                samples = {key: list(series) for key, series in disk.congestion.items()}
        self.assertEqual(disk_features, features)
        self.assertEqual(disk_statuses, statuses)
        self.assertEqual(samples, {key: list(series) for key, series in memory.congestion.items()})

        by_port = {key.split(":")[1]: count for key, count in plain.items() if key.startswith("leaf01:")}
        self.assertEqual(by_port, {
            "swp1": 128, "swp2": 128,     # all but the newest sixteen
            "swp3": 89,                   # up to the record before the collection error, less one
            "swp4": 99, "swp5": 128,
            "swp6": 49,                   # the record read again a minute later belongs to the 50th
            "swp7": 29, "swp8": 0, "swp9": 59,
            "swp10": 126, "swp11": 127, "swp12": 128,
            "swp13": 0,                   # twenty records are not worth it
        })
        # Scoring built the samples of the ports that had pause frames or
        # marked packets to fit a trend to, and of no other: a loss alone
        # (swp6) is read off the newest sample.
        self.assertEqual(built_for_scoring, ["swp10", "swp11", "swp12", "swp4", "swp5"])
        slopes = {feature.entity_key: feature.slope_metrics for feature in features if feature.family == "congestion"}
        self.assertGreater(slopes["leaf02:swp4"]["rx_pause_log_slope_per_1h"], 0.0)
        self.assertEqual(set(slopes["leaf01:swp1"].values()), {0.0})
        counts = {feature.entity_key: feature.sample_count for feature in features if feature.family == "congestion"}
        # 144 readings and the published row; the collection error and the sample over hours are none.
        self.assertEqual(
            [counts[f"leaf01:{port}"] for port in ("swp1", "swp3", "swp6", "swp9", "swp13")], [145, 144, 144, 144, 21])
        self.assertEqual(TAIL, 16)


if __name__ == "__main__":
    unittest.main()
