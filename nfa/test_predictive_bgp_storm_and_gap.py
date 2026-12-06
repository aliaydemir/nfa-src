#!/usr/bin/env python3
"""A session's usual traffic is not an update storm, and drops found over ten hours are not flaps of the last hour.

On a fabric of 572 switches, after seven collections in 22 hours:

- 235 devices carried the full score for "BGP session flaps / update storm
  velocity". The BGP analyzer held a session against 20 msgs/min (the
  keepalives of a 3 s timer) until it had fallen under that; 792 sessions
  never did, running at a steady 82 msgs/min, and were recorded as an update
  storm in every collection. 19 of the 103 warnings and one of the six
  criticals rested on those storms.
- Two devices had a session that dropped five times between two collections
  10.3 hours apart. All five were counted as flaps of the last hour, which
  made one finding critical.

The analyzer now holds a session against its own lowest rate and records it
with the storm; storms recorded by an older version against its assumption
do not count. What a collection found is spread over the time since the
collection before it.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from predictive_engine import (  # noqa: E402
    FeatureExtractor,
    NFASnapshotLoader,
    PredictiveRiskModel,
)
from predictive_engine.features import (  # noqa: E402
    _gap_before,
    _share_of_last_hour,
    _storm_above_keepalives,
)

NOW = 1_796_540_700
HOUR = 3600


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def history(collected, flap_counts=None):
    """History entries of one device, one per collection."""
    return [
        {"timestamp": iso(ts), "total_neighbors": 4, "established_count": 4, "down_count": 0,
         "flap_count": (flap_counts or {}).get(ts, 0)}
        for ts in collected
    ]


def current(device_names):
    return {
        name: {"last_update": NOW, "total_neighbors": 4, "established_neighbors": 4, "neighbors": []}
        for name in device_names
    }


def load(bgp_history=None, events=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "monitor-results"
        root.mkdir()
        if bgp_history is not None:
            write(root / "bgp_history.json", bgp_history)
        if events is not None:
            write(root / "events" / "bgp.json", {"version": 1, "domain": "bgp", "updated_at": NOW, "events": events})
        return NFASnapshotLoader().load(root, now=NOW)


def latest(snapshot, device):
    return max(snapshot.hardware_control[device], key=lambda sample: sample.timestamp)


def most(snapshot, device, field):
    return max(getattr(sample, field) for sample in snapshot.hardware_control.get(device, []) or [None]
               if sample is not None) if snapshot.hardware_control.get(device) else 0


class AssumedRateStormTests(unittest.TestCase):
    def test_which_recorded_storms_count(self):
        # Held against a rate the session had shown.
        self.assertTrue(_storm_above_keepalives(35.8, 55.0))
        self.assertTrue(_storm_above_keepalives("35.8", "55.0"))
        # Held against the 20 msgs/min an older analyzer assumed.
        self.assertFalse(_storm_above_keepalives(61.1, 81.1))
        self.assertFalse(_storm_above_keepalives("61.1", "81.1"))
        self.assertFalse(_storm_above_keepalives(61.1, 81.2))
        # Recorded with its quiet rate: measured, whatever it is.
        self.assertTrue(_storm_above_keepalives(40.0, 60.0, 20.0))
        self.assertTrue(_storm_above_keepalives("40.0", "60.0", "20.0"))
        # Before a quiet rate was tracked: as it was.
        self.assertTrue(_storm_above_keepalives(None, 75.0))
        self.assertFalse(_storm_above_keepalives(None, 32.0))
        # Numbers that cannot be read leave the event as it was taken before.
        self.assertTrue(_storm_above_keepalives(61.1, None))

    def test_storms_in_the_history_file(self):
        def storm(**fields):
            return {"ts": NOW - 300, "vrf": "default", "neighbor": "swp1", "severity": "warning", **fields}
        snapshot = load({
            "current_bgp_stats": current(["always-fast", "measured", "recorded", "both"]),
            "update_storms": {
                # 82 msgs/min in every collection, each time 62 "above quiet".
                "always-fast": [storm(rate=82.1, above_quiet=62.1, ts=NOW - age) for age in (300, 3900, 7500)],
                "measured": [storm(rate=55.0, above_quiet=35.8)],
                "recorded": [storm(rate=60.0, above_quiet=40.0, quiet=20.0)],
                "both": [storm(rate=81.1, above_quiet=61.1), storm(rate=117.0, above_quiet=35.0, quiet=82.0)],
            },
        })
        self.assertEqual(most(snapshot, "always-fast", "bgp_update_storms"), 0)
        self.assertEqual(most(snapshot, "measured", "bgp_update_storms"), 1)
        self.assertEqual(most(snapshot, "recorded", "bgp_update_storms"), 1)
        self.assertEqual(most(snapshot, "both", "bgp_update_storms"), 1)

    def test_storms_in_the_timeline(self):
        def storm(device, detail, age=600):
            return {"ts": NOW - age, "severity": "warning", "device": device, "object": "swp1",
                    "kind": "bgp-update-storm", "detail": "BGP update storm: %s vrf default swp1 (%s)" % (device, detail)}
        snapshot = load(events=[
            storm("always-fast", "82.1 msgs/min received, 62.1 above its quiet rate", age=600),
            storm("always-fast", "80.6 msgs/min received, 60.6 above its quiet rate", age=4200),
            storm("measured", "55.0 msgs/min received, 35.8 above its quiet rate"),
            storm("recorded", "60.0 msgs/min received, 40.0 above its quiet rate of 20.0"),
            storm("recorded", "117.0 msgs/min received, 35.0 above its quiet rate of 82.0", age=4200),
        ])
        self.assertEqual(most(snapshot, "always-fast", "bgp_update_storms"), 0)
        self.assertEqual(most(snapshot, "measured", "bgp_update_storms"), 1)
        self.assertEqual(most(snapshot, "recorded", "bgp_update_storms"), 2)


class LastHourShareTests(unittest.TestCase):
    def test_the_share(self):
        self.assertEqual(_share_of_last_hour(600), 1.0)
        self.assertEqual(_share_of_last_hour(3600), 1.0)
        self.assertEqual(_share_of_last_hour(7200), 0.5)
        self.assertAlmostEqual(_share_of_last_hour(10.3 * HOUR), 1 / 10.3)
        # Nothing known of the collection before: as it was counted.
        self.assertEqual(_share_of_last_hour(None), 1.0)

    def test_the_gap(self):
        collected = [NOW - 10 * HOUR, NOW - 13 * HOUR, NOW]
        self.assertEqual(_gap_before(collected, NOW), 10 * HOUR)
        # An event is stamped a moment before its collection's history entry.
        self.assertEqual(_gap_before(collected, NOW - 1), 10 * HOUR - 1)
        self.assertEqual(_gap_before(collected, NOW - 10 * HOUR), 3 * HOUR)
        self.assertIsNone(_gap_before(collected, NOW - 13 * HOUR))
        self.assertIsNone(_gap_before([], NOW))

    def flaps(self, gap, drops, **extra):
        """One device collected ``gap`` seconds ago and now, when ``drops`` were found."""
        collected = [NOW - gap - 600, NOW - gap, NOW]
        return load({
            "bgp_history": {"leaf-1": history(collected, {NOW: drops})},
            "current_bgp_stats": current(["leaf-1"]),
            "flap_events": {"leaf-1": [{"ts": NOW - 1, "vrf": "default", "neighbor": "swp1", "count": drops}]},
        }, **extra)

    def test_drops_found_ten_minutes_after_the_last_collection_are_of_the_last_hour(self):
        sample = latest(self.flaps(600, 5), "leaf-1")
        self.assertEqual((sample.bgp_flaps_1h, sample.bgp_flaps_24h), (5, 5))

    def test_drops_found_ten_hours_after_the_last_collection_are_spread_over_them(self):
        # What the fabric had: 5 drops in 10.3 hours, half a drop an hour.
        snapshot = self.flaps(int(10.3 * HOUR), 5)
        self.assertEqual(most(snapshot, "leaf-1", "bgp_flaps_1h"), 0)
        self.assertEqual(latest(snapshot, "leaf-1").bgp_flaps_24h, 5)

    def test_drops_found_two_hours_after_the_last_collection(self):
        snapshot = self.flaps(2 * HOUR, 8)
        self.assertEqual(most(snapshot, "leaf-1", "bgp_flaps_1h"), 4)
        self.assertEqual(latest(snapshot, "leaf-1").bgp_flaps_24h, 8)

    def test_the_timeline_is_spread_the_same_way(self):
        def flap(neighbor):
            return {"ts": NOW - 1, "severity": "warning", "device": "leaf-1", "object": neighbor,
                    "kind": "bgp-session-flap", "detail": "BGP session flap: leaf-1 vrf default %s (1 drop)" % neighbor}
        events = [flap("swp%d" % n) for n in range(1, 5)]
        near = self.flaps(600, 0, events=events)
        self.assertEqual(most(near, "leaf-1", "bgp_flaps_1h"), 4)
        far = self.flaps(10 * HOUR, 0, events=events)
        self.assertEqual(most(far, "leaf-1", "bgp_flaps_1h"), 0)
        self.assertEqual(most(far, "leaf-1", "bgp_flaps_24h"), 4)

    def test_without_the_history_file_the_timeline_counts_as_before(self):
        events = [{"ts": NOW - 60, "severity": "warning", "device": "leaf-1", "object": "swp1",
                   "kind": "bgp-session-flap", "detail": "BGP session flap: leaf-1 vrf default swp1 (1 drop)"}]
        self.assertEqual(most(load(events=events), "leaf-1", "bgp_flaps_1h"), 1)


class PredictedSeverityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = PredictiveRiskModel.load(SCRIPT_DIR / "predictive_model.json")
        cls.extractor = FeatureExtractor()

    def signal(self, snapshot, device):
        features = self.extractor.extract_all(snapshot)
        return {s.device: s for s in self.model.predict_features(features)}[device]

    def flap_words(self, signal):
        return [reason for reason in signal.top_reasons if "BGP session flaps" in reason]

    def test_a_session_that_always_runs_fast_is_no_finding(self):
        collected = [NOW - age for age in (22 * HOUR, 14 * HOUR, 13 * HOUR, 10 * HOUR, 0)]
        storms = [
            {"ts": ts, "vrf": "default", "neighbor": "swp%d" % port, "rate": 82.0, "above_quiet": 62.0,
             "severity": "warning"}
            for ts in collected for port in (1, 2)
        ]
        snapshot = load({
            "bgp_history": {"leaf-1": history(collected)},
            "current_bgp_stats": current(["leaf-1"]),
            "update_storms": {"leaf-1": storms},
        })
        signal = self.signal(snapshot, "leaf-1")
        self.assertEqual(self.flap_words(signal), [], signal.top_reasons)
        self.assertEqual(signal.severity, "INFO", signal.top_reasons)

    def test_a_storm_against_a_measured_rate_is_still_a_finding(self):
        collected = [NOW - 1200, NOW - 600, NOW]
        snapshot = load({
            "bgp_history": {"leaf-1": history(collected)},
            "current_bgp_stats": current(["leaf-1"]),
            "update_storms": {"leaf-1": [
                {"ts": NOW, "vrf": "default", "neighbor": "swp1", "rate": 117.0, "above_quiet": 35.0,
                 "quiet": 82.0, "severity": "warning"},
            ]},
        })
        signal = self.signal(snapshot, "leaf-1")
        self.assertEqual(self.flap_words(signal), ["BGP session flaps / update storm velocity (3.0)"])

    def flapped(self, gap):
        collected = [NOW - gap - 600, NOW - gap, NOW]
        return load({
            "bgp_history": {"leaf-1": history(collected, {NOW: 5})},
            "current_bgp_stats": current(["leaf-1"]),
            "flap_events": {"leaf-1": [{"ts": NOW - 1, "vrf": "default", "neighbor": "swp1", "count": 5}]},
        })

    def test_five_drops_in_ten_minutes_are_a_finding(self):
        signal = self.signal(self.flapped(600), "leaf-1")
        self.assertEqual(self.flap_words(signal), ["BGP session flaps / update storm velocity (6.2)"])

    def test_five_drops_in_ten_hours_are_not_five_flaps_an_hour(self):
        signal = self.signal(self.flapped(int(10.3 * HOUR)), "leaf-1")
        self.assertEqual(self.flap_words(signal), [], signal.top_reasons)


if __name__ == "__main__":
    unittest.main()
