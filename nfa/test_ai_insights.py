#!/usr/bin/env python3
"""Focused contract tests for Ask-AI evidence and timeline helpers."""

import itertools
import json
import re
import sys
import tempfile
import time
import tracemalloc
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "html"))

import ai_insights  # noqa: E402
from ai_insights import build_evidence, build_timeline, timeline_prompt_context  # noqa: E402


NOW = 1_800_000_000.0


class AskAiInsightsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.web = self.root / "web"
        self.web.mkdir()
        self.monitor = self.web / "monitor-results"
        self.monitor.mkdir()

    def write_monitor(self, name, value):
        (self.monitor / name).parent.mkdir(exist_ok=True)
        (self.monitor / name).write_text(json.dumps(value), encoding="utf-8")

    def write_web(self, name, value):
        (self.web / name).write_text(json.dumps(value), encoding="utf-8")

    def populate_history(self):
        self.write_monitor("bgp_history.json", {
            "bgp_history": {
                "leaf01": [
                    {
                        "timestamp": NOW - 200,
                        "established_count": 8,
                        "down_count": 0,
                        "warning_neighbors": 0,
                        "critical_neighbors": 0,
                    },
                    {
                        "timestamp": NOW - 100,
                        "established_count": 7,
                        "down_count": 1,
                        "warning_neighbors": 0,
                        "critical_neighbors": 1,
                    },
                ]
            }
        })
        self.write_monitor("optical_history.json", {
            "optical_history": {
                "leaf01:swp1": [
                    {"timestamp": NOW - 210, "health": "good", "rx_power_dbm": -3.0},
                    {"timestamp": NOW - 90, "health": "warning", "rx_power_dbm": -7.0},
                ]
            }
        })
        self.write_monitor("ber_history.json", {
            "ber_history": {
                "leaf01:swp1": [
                    {
                        "timestamp": NOW - 220,
                        "grade": "excellent",
                        "delta_errors": 0,
                        "sample_status": "analyzed",
                    },
                    {
                        "timestamp": NOW - 80,
                        "grade": "critical",
                        "delta_errors": 4,
                        "sample_status": "analyzed",
                        "ber_value": 1e-7,
                    },
                ]
            }
        })
        self.write_monitor("flap_history.json", {
            "flapping_hist": {"leaf01:swp1": [[NOW - 70, 20, 2, NOW - 370, 300]]}
        })
        self.write_monitor("pfc_ecn_history.json", {
            "history": {
                "leaf01:swp1": [
                    {
                        "timestamp": NOW - 180,
                        "sample_status": "analyzed",
                        "signal": "quiet",
                        "loss_delta": 0,
                    },
                    {
                        "timestamp": NOW - 60,
                        "sample_status": "analyzed",
                        "signal": "loss",
                        "loss_delta": 3,
                    },
                ]
            }
        })
        self.write_monitor("log_summary.json", {
            "timestamp": NOW - 50,
            "totals": {"critical": 1},
            "recent_messages": {"leaf01": ["SECRET raw log must never enter timeline"]},
        })
        self.write_web("fabric-scan-cache.json", {
            # Browser-authored cache uses Date.now() epoch milliseconds.
            "timestamp": (NOW - 95) * 1000,
            "pendingDevices": ["leaf01"],
        })

    def test_builds_multi_source_timeline_and_noncausal_correlation(self):
        self.populate_history()
        timeline = build_timeline(
            monitor_dir=self.monitor,
            web_root=self.web,
            window="1h",
            now=NOW,
        )

        self.assertEqual(timeline["window"], "1h")
        self.assertEqual(
            {event["category"] for event in timeline["events"]},
            {"bgp", "optical", "ber", "link", "pfc_ecn", "config"},
        )
        self.assertTrue(all(event["device"] == "leaf01" for event in timeline["events"]))
        self.assertTrue(timeline["correlations"])
        correlation = timeline["correlations"][0]
        self.assertGreaterEqual(len(correlation["categories"]), 2)
        self.assertIn("causality is not established", correlation["note"])
        self.assertNotIn("SECRET", json.dumps(timeline))
        log_coverage = next(row for row in timeline["coverage"] if row["source"] == "logs")
        self.assertEqual(log_coverage["status"], "unsupported")

        prompt = timeline_prompt_context(timeline)
        self.assertIn("UNTRUSTED OBSERVATION METADATA", prompt)
        self.assertIn("Correlation is not causation", prompt)
        self.assertNotIn("SECRET raw log", prompt)

    def test_fail_closed_for_malformed_ambiguous_and_future_timestamps(self):
        self.write_monitor("bgp_history.json", {
            "bgp_history": {
                "leaf01": [
                    {"timestamp": "2027-01-15T12:00:00", "down_count": 0},
                    {"timestamp": NOW + 10_000, "down_count": 1},
                ]
            }
        })
        (self.monitor / "optical_history.json").write_text("{not-json", encoding="utf-8")
        self.write_web("fabric-scan-cache.json", {
            "timestamp": NOW + 10_000,
            "pendingDevices": ["leaf01"],
        })

        timeline = build_timeline(
            monitor_dir=self.monitor,
            web_root=self.web,
            window="1h",
            now=NOW,
        )

        self.assertEqual(timeline["events"], [])
        statuses = {row["source"]: row["status"] for row in timeline["coverage"]}
        self.assertEqual(statuses["bgp"], "empty")
        self.assertEqual(statuses["optical"], "invalid")
        self.assertEqual(statuses["config"], "invalid")
        self.assertEqual(statuses["ber"], "missing")

    def test_event_fields_are_bounded_single_line_and_control_free(self):
        hostile = "leaf01\n\x00" + ("x" * 300)
        self.write_web("fabric-scan-cache.json", {
            "timestamp": NOW - 10,
            "pendingDevices": [hostile],
        })
        timeline = build_timeline(
            monitor_dir=self.monitor,
            web_root=self.web,
            window="1h",
            now=NOW,
        )
        event = timeline["events"][0]
        for key in ("device", "subject", "summary", "source"):
            self.assertNotIn("\n", event[key])
            self.assertNotIn("\x00", event[key])
        self.assertLessEqual(len(event["device"]), 96)
        self.assertLessEqual(len(event["summary"]), 280)

    def test_keeps_newest_events_when_capped_and_reports_truncation(self):
        def told(ports):
            self.write_monitor("pfc_ecn_history.json", {"history": {f"leaf01:{port}": [
                {"timestamp": NOW - 500 + index, "sample_status": "analyzed", "signal": "quiet" if index % 2 == 0 else "loss", "loss_delta": index % 2}
                for index in indexes] for port, indexes in ports.items()}})
            return build_timeline(monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW, max_events=3)
        timeline = told({f"swp{index}": (index - 1, index) for index in (1, 3, 5, 7, 9)})
        self.assertTrue(timeline["truncated"])
        self.assertEqual([event["ts"] for event in timeline["events"]], [NOW - 495, NOW - 493, NOW - 491])
        # The same port again and again is one event, and nothing is lost with it
        timeline = told({"swp1": range(10)})
        self.assertEqual([(event["ts"], event["times"], event["since"]) for event in timeline["events"]], [(NOW - 491, 5, NOW - 499)])
        self.assertFalse(timeline["truncated"])

    def test_one_flap_in_the_night_does_not_make_the_history_partial(self):
        coverage = {"expected_devices": 1, "current_devices": 1, "unavailable_devices": []}
        self.write_monitor("flap_history.json", {"flapping_hist": {"leaf-01:swp1": [[NOW - 9000, 8, 1, NOW - 9600, 600]]}, "last_update": NOW - 60, "collection_coverage": coverage})
        def told(window):
            timeline = build_timeline(monitor_dir=self.monitor, web_root=self.web, window=window, now=NOW)
            return next(row["status"] for row in timeline["coverage"] if row["source"] == "flaps"), [event["summary"] for event in timeline["events"]]
        flap = "1 link flap detected on swp1 during a 600s collection interval"
        self.assertEqual(told("24h"), ("partial", [flap]))
        # Somebody has looked since before that day, and the page has what is older
        self.write_monitor("events/flap.json", {"updated_at": NOW - 60, "since": NOW - 9 * 86400, "dropped_through": 0, "events": [
            {"ts": NOW - 3 * 86400, "device": "leaf-01", "object": "swp7", "kind": "link-flap", "severity": "warning", "detail": "2 flap(s)"}]})
        self.assertEqual(told("24h"), ("ok", [flap]))
        self.assertEqual(told("7d"), ("ok", ["2 flap(s)", flap]))

    def test_a_morning_of_faults_does_not_push_out_the_night(self):
        """Of 530 events the newest 200 were read, and of those 13 had room: the last six minutes of a night."""
        def row(seconds, device, detail, severity="warning"):
            return {"ts": NOW - seconds, "device": device, "kind": "x", "object": "bgp", "severity": severity, "detail": detail}
        self.write_monitor("events/mlag.json", {"updated_at": NOW, "since": NOW - 90000, "events": [row(30000, "leaf-night", "the pair is broken", "critical")]})
        self.write_monitor("events/routes.json", {"updated_at": NOW, "since": NOW - 90000, "events": [
            row(600 + n, f"leaf-{n:03}", f"routes of {chr(97 + n % 26)}{chr(97 + n // 26)} lost", "critical" if n == 400 else "warning") for n in range(500)]})
        timeline = build_timeline(monitor_dir=self.monitor, web_root=self.web, window="24h", now=NOW, max_events=200)
        told = json.loads(timeline_prompt_context(timeline, 10000).split("\n", 1)[1])
        for events in (timeline["events"], told["events"]):
            self.assertEqual([event["device"] for event in events if event["severity"] == "critical"], ["leaf-night", "leaf-400"])
            self.assertEqual([event["device"] for event in events], [event["device"] for event in sorted(timeline["events"], key=lambda event: event["ts"]) if event["device"] in {row["device"] for row in events}])
        self.assertEqual((len(timeline["events"]), timeline["truncated"], told["truncated"]), (200, True, True))
        self.assertGreater(len(told["events"]), 40)
        self.assertIn("of 200 events", told["events_without_room"])

    def test_pfc_shard_directory_is_preferred_and_merged(self):
        # A leftover monolith must be ignored once the shard store exists;
        # events from every shard land in the same timeline.
        self.write_monitor("pfc_ecn_history.json", {"history": {
            "stale01:swp9": [{
                "timestamp": NOW - 100,
                "sample_status": "analyzed",
                "signal": "loss",
                "loss_delta": 9,
            }],
        }})
        shard_dir = self.monitor / "pfc-ecn-history"
        shard_dir.mkdir()
        for host, port in (("leaf01", "swp1"), ("leaf02", "swp2")):
            (shard_dir / f"{host}.json").write_text(json.dumps({
                "version": 1,
                "host": host,
                "history": {f"{host}:{port}": [
                    {
                        "timestamp": NOW - 200,
                        "sample_status": "analyzed",
                        "signal": "quiet",
                        "loss_delta": 0,
                    },
                    {
                        "timestamp": NOW - 100,
                        "sample_status": "analyzed",
                        "signal": "loss",
                        "loss_delta": 7,
                    },
                ]},
            }), encoding="utf-8")
        timeline = build_timeline(
            monitor_dir=self.monitor,
            web_root=self.web,
            window="1h",
            now=NOW,
        )
        subjects = {
            (event["device"], event["subject"])
            for event in timeline["events"]
            if event["category"] == "pfc_ecn"
        }
        self.assertIn(("leaf01", "swp1"), subjects)
        self.assertIn(("leaf02", "swp2"), subjects)
        self.assertNotIn(("stale01", "swp9"), subjects)

    def _write_ber_shard(self, shard_dir, host, history):
        (shard_dir / f"{host}.json").write_text(json.dumps({
            "version": 1,
            "host": host,
            "history": history,
        }), encoding="utf-8")

    def test_truncated_shard_merges_without_crash_and_is_disclosed(self):
        shard_dir = self.monitor / "ber-history"
        shard_dir.mkdir()
        self._write_ber_shard(shard_dir, "leaf01", {"leaf01:swp1": [
            {"timestamp": NOW - 200, "grade": "excellent", "sample_status": "analyzed"},
            {"timestamp": NOW - 100, "grade": "critical", "sample_status": "analyzed"},
        ]})
        self._write_ber_shard(shard_dir, "leaf02", {"leaf02:swp9": [
            {"timestamp": NOW - 1200 + index, "grade": "good",
             "sample_status": "analyzed"}
            for index in range(1001)
        ]})
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        source = next(row for row in timeline["coverage"] if row["source"] == "ber")
        events = [event for event in timeline["events"] if event["category"] == "ber"]
        self.assertEqual(source["status"], "partial")
        self.assertTrue(source["truncated"])
        self.assertIn("sample limit", source["detail"])
        self.assertEqual(source["samples"], 1002)
        self.assertEqual(
            [(event["device"], event["subject"]) for event in events],
            [("leaf01", "swp1")],
        )

    def test_oversized_series_counts_sum_across_shards(self):
        shard_dir = self.monitor / "ber-history"
        shard_dir.mkdir()
        for host in ("leaf01", "leaf02"):
            self._write_ber_shard(shard_dir, host, {
                f"{host}:swp1": [
                    {"timestamp": NOW - 200, "grade": "excellent",
                     "sample_status": "analyzed"},
                    {"timestamp": NOW - 100, "grade": "critical",
                     "sample_status": "analyzed"},
                ],
                f"{host}:swp9": [
                    {"timestamp": NOW - 90, "grade": "good", "padding": "x" * 700},
                ],
            })
        with mock.patch.object(ai_insights, "MAX_SERIES_BYTES", 512), \
                mock.patch.object(ai_insights, "MAX_WHOLE_SHARD_BYTES", 0):
            timeline = build_timeline(
                monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
            )
        source = next(row for row in timeline["coverage"] if row["source"] == "ber")
        subjects = {
            (event["device"], event["subject"])
            for event in timeline["events"] if event["category"] == "ber"
        }
        self.assertEqual(source["status"], "partial")
        self.assertIn("2 oversized series skipped", source["detail"])
        self.assertEqual(subjects, {("leaf01", "swp1"), ("leaf02", "swp1")})

    def test_every_history_gets_its_share_of_the_time_budget(self):
        names = {"optical-history": "optical", "ber-history": "ber", "pfc-ecn-history": "pfc_ecn"}
        for name in names:
            (self.monitor / name).mkdir()
            for host in range(40):
                self._write_ber_shard(self.monitor / name, f"leaf{host:02}", {})
        clock = itertools.count(0, 0.1)
        with mock.patch.object(ai_insights.time, "monotonic", lambda: next(clock)):
            timeline = build_timeline(
                monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW, time_budget_seconds=6)
        read = {row["source"]: re.search(r"after (\d+) of 40 shards", row["detail"]) for row in timeline["coverage"]}
        for source in names.values():
            self.assertIn(int(read[source][1]), range(17, 22), source)
        # What the others do not need is for the optics, the largest of them
        for name in ("ber-history", "pfc-ecn-history"):
            for shard in (self.monitor / name).glob("leaf[1-3]*.json"):
                shard.unlink()
        clock = itertools.count(0, 0.1)
        with mock.patch.object(ai_insights.time, "monotonic", lambda: next(clock)):
            timeline = build_timeline(
                monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW, time_budget_seconds=6)
        read = {row["source"]: re.search(r"after (\d+) of 40 shards", row["detail"]) for row in timeline["coverage"]}
        self.assertIn(int(read["optical"][1]), range(33, 40))

    def test_a_shard_decoded_at_once_says_what_the_stream_says(self):
        sample = '{"timestamp": 1, "grade": "good", "b": [1.5, null, true, "\\u00e9 \\" }"]}'
        long = ", ".join(sample for _ in range(ai_insights.MAX_SAMPLES_PER_SERIES + 5))
        path = self.monitor / "shard.json"

        def read(reader, *arguments):
            seen = []
            status, state = reader(path, *arguments, lambda key, samples, count: seen.append((key, list(samples), count)))
            counted = (state.series_seen, state.series_processed, state.decoded_samples, state.invalid_series, state.truncated)
            return (status, seen, counted) if status == "loaded" else status

        for text, expected in (
                ('{"version": 1, "history": {"leaf01:swp1": [%s], "leafé:swp2": []}}' % sample, "loaded"),
                ('{"history": {"a": [%s], "b": {"no": "list"}, "c": [1, "x"]}, "current": {"a": {}}}\n' % long, "loaded"),
                ('{"history": {}}', "loaded"), ("", "invalid"), ("[]", "invalid"), ("{}", "invalid"),
                ('{"history": []}', "invalid"), ('{"history": {"a": [%s]}' % sample, "invalid"),
                ('{"history": {"a": [%s]}} x' % sample, "invalid"), ('{"history": {"a": [], "a": []}}', "invalid"),
                ('{"history": {"a": [{"t": NaN}]}}', "invalid"), ('{"history": {"a": [{"t": 1e999}]}}', "invalid"),
                ('{"history": {"a": [{"t": %s}]}}' % ("9" * 400 + ".0"), "invalid"),
                ('{"history": {"a": [%s]}}' % ("[" * 5000 + "]" * 5000), "invalid"),
                ('{"history": {"a": [%s 1 %s]}}' % ("[[]," * 70, "]" * 70), "invalid"),
                ('{"history": {"a": [%s%s]}}' % ('{"b": [' * 40, "]}" * 40), "invalid"),
                ('{"history": {"a": ["[", "}}"]}}', "loaded"),
                ('{"history": {"a": [{"t": "\x01"}]}}', "invalid"),
                ('{"history": {"a": [{"t": 1}]}}'.encode("utf-16"), "invalid"), (b'{"history": {"\xff": []}}', "invalid"),
                (None, "missing")):
            with self.subTest(text=(text or "")[:60]):
                path.unlink(missing_ok=True)
                if text is not None:
                    path.write_bytes(text if isinstance(text, bytes) else text.encode())
                at_once = read(ai_insights._load_history_shard)
                self.assertEqual(at_once, read(ai_insights._stream_history, "history", ()))
                self.assertEqual(at_once if isinstance(at_once, str) else at_once[0], expected)
        with mock.patch.object(ai_insights, "MAX_WHOLE_SHARD_BYTES", 10), \
                mock.patch.object(ai_insights, "_stream_history", return_value=("loaded", None)) as stream:
            path.write_text('{"history": {}}')
            self.assertEqual(ai_insights._load_history_shard(path, print), ("loaded", None))
            stream.assert_called_once_with(path, "history", (), print)

    def test_corrupt_shard_does_not_blank_other_device_shards(self):
        shard_dir = self.monitor / "ber-history"
        shard_dir.mkdir()
        self._write_ber_shard(shard_dir, "leaf01", {"leaf01:swp1": [
            {"timestamp": NOW - 200, "grade": "excellent", "sample_status": "analyzed"},
            {"timestamp": NOW - 100, "grade": "critical", "sample_status": "analyzed"},
        ]})
        (shard_dir / "zz-corrupt.json").write_bytes(b"")
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        source = next(row for row in timeline["coverage"] if row["source"] == "ber")
        events = [event for event in timeline["events"] if event["category"] == "ber"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["device"], "leaf01")
        self.assertEqual(source["status"], "partial")
        self.assertIn("1 device shard(s) could not be read", source["detail"])

        # Per-file fail-closed still stands when no shard loads at all.
        (shard_dir / "leaf01.json").unlink()
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        source = next(row for row in timeline["coverage"] if row["source"] == "ber")
        self.assertEqual(source["status"], "invalid")
        self.assertFalse(any(event["category"] == "ber" for event in timeline["events"]))

    def test_time_budget_stops_shard_sweep_and_discloses_partial(self):
        shard_dir = self.monitor / "ber-history"
        shard_dir.mkdir()
        for host in ("leaf01", "leaf02"):
            self._write_ber_shard(shard_dir, host, {f"{host}:swp1": [
                {"timestamp": NOW - 200, "grade": "excellent",
                 "sample_status": "analyzed"},
                {"timestamp": NOW - 100, "grade": "critical",
                 "sample_status": "analyzed"},
            ]})
        # Budget 0 to 1, for BER the half of it, as PFC/ECN comes after it: the
        # first shard check at 0.4 passes, the second at 2 stops.
        with mock.patch.object(
            ai_insights.time, "monotonic", side_effect=[0.0, 0.0, 0.0, 0.4, 2.0, 2.0]
        ):
            timeline = build_timeline(
                monitor_dir=self.monitor, web_root=self.web, window="1h",
                now=NOW, time_budget_seconds=1,
            )
        source = next(row for row in timeline["coverage"] if row["source"] == "ber")
        events = [event for event in timeline["events"] if event["category"] == "ber"]
        self.assertEqual(source["status"], "partial")
        self.assertIn("time budget reached after 1 of 2 shards", source["detail"])
        self.assertEqual([event["device"] for event in events], ["leaf01"])

        # Without a budget the whole sweep still runs and nothing is disclosed.
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        source = next(row for row in timeline["coverage"] if row["source"] == "ber")
        events = [event for event in timeline["events"] if event["category"] == "ber"]
        self.assertNotIn("time budget", source.get("detail") or "")
        self.assertEqual(
            sorted(event["device"] for event in events), ["leaf01", "leaf02"]
        )

    def test_modern_ber_schema_detects_combined_grade_and_error_onset(self):
        self.write_monitor("ber_history.json", {
            "ber_history": {
                "leaf01:swp9": [
                    {
                        "timestamp": NOW - 50,
                        "effective_grade": "excellent",
                        "frame_grade": "excellent",
                        "delta_rx_errors": 0,
                        "delta_tx_errors": 0,
                        "sample_status": "analyzed",
                    },
                    {
                        "timestamp": NOW - 40,
                        "status": "critical",
                        "frame_grade": "warning",
                        "delta_rx_errors": 2,
                        "delta_tx_errors": 3,
                        "sample_status": "analyzed",
                        "effective_ber": 1e-9,
                    },
                ]
            }
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        events = [event for event in timeline["events"] if event["category"] == "ber"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["severity"], "critical")
        self.assertIn("grade excellent→critical", events[0]["summary"])
        self.assertIn("5 new interface error events", events[0]["summary"])
        self.assertIn("effective PHY BER", events[0]["summary"])

    def test_modern_ber_component_only_degradation_is_not_missed(self):
        history = {}
        for index, key in enumerate(("raw_grade", "effective_grade", "symbol_grade"), 1):
            history["leaf01:swp%d" % index] = [
                {"timestamp": NOW - 20, key: "excellent", "sample_status": "analyzed"},
                {"timestamp": NOW - 10, key: "critical", "sample_status": "analyzed"},
            ]
        self.write_monitor("ber_history.json", {"ber_history": history})
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        events = [event for event in timeline["events"] if event["category"] == "ber"]
        self.assertEqual(len(events), 3)
        self.assertTrue(all(event["severity"] == "critical" for event in events))

    def test_a_ber_sample_without_a_grade_is_no_change_of_the_port(self):
        # A port with too little traffic has no grade for that sample. On an
        # idle fabric every return of the traffic was reported as a change.
        def series(*grades, first=NOW - 600):
            return [
                {"timestamp": first + 60 * index, "sample_status": "analyzed", "status": grade}
                for index, grade in enumerate(grades)
            ]

        expected = {
            "swp1": (series("excellent", "unknown", "unknown", "excellent", "unknown"), None),
            "swp2": (series("unknown", "excellent"), None),
            "swp3": (series("unknown", "good"), None),
            "swp4": (series("warning", "unknown", "warning"), None),
            "swp5": (series("critical", "unknown", "excellent"), ("info", "grade critical→excellent")),
            "swp6": (series("excellent", "unknown", "critical"), ("critical", "grade excellent→critical")),
            "swp7": (series("unknown", "critical"), ("critical", "grade unknown→critical")),
            "swp8": (series("unknown", "warning"), ("warning", "grade unknown→warning")),
            "swp9": (series("excellent", "good"), ("info", "grade excellent→good")),
            # The grade from before the window is where the port comes from.
            "swp10": (series("critical", first=NOW - 4000) + series("unknown", "excellent"),
                      ("info", "grade critical→excellent")),
        }
        self.write_monitor("ber_history.json", {"ber_history": {
            "leaf01:" + port: samples for port, (samples, _event) in expected.items()}})
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        events = {}
        for event in timeline["events"]:
            if event["category"] == "ber":
                events.setdefault(event["subject"], []).append(
                    (event["severity"], event["summary"].split(": ", 1)[1]))
        for port, (_samples, event) in expected.items():
            with self.subTest(port=port):
                self.assertEqual(events.get(port, []), [event] if event else [])

    def test_the_config_scan_is_judged_by_its_daily_schedule(self):
        cases = (
            # The scan of this morning is the current one all day long,
            # whichever window is asked for.
            (60, "1h", "partial", "Point-in-time scan does not retain full-window change history", 1),
            (8 * 3600, "24h", "partial", "Point-in-time scan does not retain full-window change history", 1),
            (8 * 3600, "1h", "partial", "The last configuration scan ran before the requested window", 0),
            (24 * 3600 + 1800, "24h", "partial",
             "The last configuration scan ran before the requested window", 0),
            (25 * 3600 + 60, "24h", "stale", "Configuration scan is older than the freshness limit", 0),
            (3 * 24 * 3600, "7d", "stale", "Configuration scan is older than the freshness limit", 1),
        )
        for age, window, status, detail, count in cases:
            with self.subTest(age=age, window=window):
                self.write_web("fabric-scan-cache.json", {
                    "timestamp": (NOW - age) * 1000, "pendingDevices": ["leaf01"]})
                timeline = build_timeline(
                    monitor_dir=self.monitor, web_root=self.web, window=window, now=NOW
                )
                row = next(row for row in timeline["coverage"] if row["source"] == "config")
                self.assertEqual((row["status"], row["detail"]), (status, detail))
                self.assertEqual(
                    len([event for event in timeline["events"] if event["category"] == "config"]), count)

    def test_the_config_scan_limit_is_the_one_of_the_source_list(self):
        text = (REPO_ROOT / "html" / "ai-api.sh").read_text(encoding="utf-8")
        self.assertIn("\nSCHEDULED_SOURCE_MAX_AGE_SECONDS = 25 * 3600\n", text)
        self.assertEqual(ai_insights.CONFIG_SCAN_MAX_AGE_SECONDS, 25 * 3600)

    def test_repeated_congestion_samples_do_not_spam_and_nonloss_is_info(self):
        self.write_monitor("pfc_ecn_history.json", {
            "history": {
                "leaf01:swp2": [
                    {"timestamp": NOW - 50, "sample_status": "analyzed", "signal": "quiet"},
                    {"timestamp": NOW - 40, "sample_status": "analyzed", "signal": "pfc"},
                    {"timestamp": NOW - 30, "sample_status": "analyzed", "signal": "pfc"},
                    {"timestamp": NOW - 20, "sample_status": "analyzed", "signal": "combined"},
                ]
            }
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        events = [event for event in timeline["events"] if event["category"] == "pfc_ecn"]
        self.assertEqual(len(events), 2)
        self.assertTrue(all(event["severity"] == "info" for event in events))

    def test_the_evening_before_is_in_the_timeline_of_the_morning(self):
        """The BGP history has fifty scans, the BER history a dozen: eight and two hours."""
        def row(hours, kind, detail, obj="bgp", device="leaf01", severity="warning"):
            return {"ts": NOW - 3600 * hours, "device": device, "kind": kind, "object": obj, "severity": severity, "detail": detail}

        def told(source):
            timeline = build_timeline(monitor_dir=self.monitor, web_root=self.web, window="24h", now=NOW)
            coverage = next(entry for entry in timeline["coverage"] if entry["source"] == source)
            return [(round((NOW - event["ts"]) / 3600), event["device"], event["subject"], event["summary"], event["severity"])
                    for event in timeline["events"] if event["source"] == source], coverage
        self.write_monitor("bgp_history.json", {
            "collection_coverage": {"expected_devices": 2, "current_bgp_devices": 2, "unavailable_bgp_devices": []},
            "bgp_history": {name: [
                {"timestamp": NOW - 3600 * hours, "established_count": 8 - down, "down_count": down, "critical_neighbors": 0}
                for hours, down in ((8, 0), (2, int(name == "leaf01")), (0, int(name == "leaf01")))] for name in ("leaf01", "leaf02")}})
        now_told = [(2, "leaf01", "BGP", "BGP snapshot changed: established 8→7; down 0→1", "warning")]
        events, coverage = told("bgp")
        self.assertEqual((events, coverage["status"]), (now_told, "partial"))
        self.write_monitor("events/bgp.json", {"updated_at": NOW, "since": NOW - 90000, "dropped_through": 0, "events": [
            row(30, "bgp-neighbors-down", "of two days ago"), row(11, "bgp-session-flap", "leaf02 vrf default 192.0.2.9 (1 drop)", "192.0.2.9", "leaf02"),
            row(10, "bgp-neighbors-down", "down neighbors 0 → 1 (of 8)"), row(9, "bgp-neighbors-recovered", "down neighbors 1 → 0 (of 8)", severity="info"),
            row(8, "bgp-update-storm", "too many updates"), row(2, "bgp-neighbors-down", "down neighbors 0 → 1 (of 8)"),
            row(1, "bgp-session-flap", "leaf02 vrf default 192.0.2.9 (2 drops)", "192.0.2.9", "leaf02")]})
        # A session that was back at the next scan: the history of the scans does not have it
        now_told.append((1, "leaf02", "192.0.2.9", "leaf02 vrf default 192.0.2.9 (2 drops)", "warning"))
        events, coverage = told("bgp")
        self.assertEqual(events, [
            (11, "leaf02", "192.0.2.9", "leaf02 vrf default 192.0.2.9 (1 drop)", "warning"),
            (10, "leaf01", "bgp", "down neighbors 0 → 1 (of 8)", "warning"),
            (9, "leaf01", "bgp", "down neighbors 1 → 0 (of 8)", "info"),
            (8, "leaf01", "bgp", "too many updates", "warning"), *now_told])
        self.assertEqual((coverage["status"], coverage["detail"]), ("ok", ""))
        # Cut, not old enough, from before anybody noted since when, not written for a day
        for page in ({"since": NOW - 90000, "dropped_through": NOW - 3600 * 12}, {"since": NOW - 7200}, {},
                     {"since": NOW - 900000, "updated_at": NOW - 86000}):
            with self.subTest(page=page):
                self.write_monitor("events/bgp.json", {"updated_at": NOW, "events": [], **page})
                self.assertEqual(told("bgp")[1]["status"], "partial")

        (self.monitor / "ber-history").mkdir()
        self._write_ber_shard(self.monitor / "ber-history", "leaf01", {f"leaf01:swp{port}": [
            {"timestamp": NOW - 60 * minutes, "grade": "excellent", "sample_status": "analyzed"}
            # One sample of the other port was kept for its symbol counter
            for minutes in ((110, 60, 0) if port == 1 else (1300, 110, 60, 0))] for port in (1, 2)})
        self.write_monitor("events/ber.json", {"updated_at": NOW, "since": NOW - 90000, "events": [
            row(7, "link-errors", "raw PHY BER 2.00e-06", "swp1"), row(5, "link-errors-ended", "No new errors in a complete sample", "swp1", severity="info"),
            row(4, "link-errors", "raw PHY BER 3.00e-05", "swp9", severity="critical"), row(3, "link-errors", "raw PHY BER 2.00e-06", "swp2")]})
        events, coverage = told("ber")
        self.assertEqual([event[:3] for event in events],
                         [(7, "leaf01", "swp1"), (5, "leaf01", "swp1"), (4, "leaf01", "swp9"), (3, "leaf01", "swp2")])
        self.assertEqual(coverage["status"], "ok")
        for damage in ([], {"events": 5}, {"events": [5, {"ts": "x"}, {"ts": NOW - 9000}]}):
            self.write_monitor("events/ber.json", damage)
            self.assertEqual(told("ber")[0], [])

    def test_what_a_busy_fabric_does_all_day_leaves_room_for_what_happened(self):
        def busy(samples):
            self.write_monitor("pfc_ecn_history.json", {"history": {
                **{f"leaf01:swp{port}": [
                    {"timestamp": NOW - 600 * n, "sample_status": "analyzed", "signal": ("ecn", "pfc", "quiet")[(port + n) % 3], "loss_delta": 0}
                    for n in range(samples, 0, -1)] for port in range(1, 41)},
                "leaf02:swp1": [
                    {"timestamp": NOW - 7100, "sample_status": "analyzed", "signal": "ecn", "loss_delta": 0},
                    {"timestamp": NOW - 7000, "sample_status": "analyzed", "signal": "loss", "loss_delta": 9}]}})
            self.write_monitor("optical_history.json", {"optical_history": {"leaf01:swp1": [
                {"timestamp": NOW - 6900 + 60 * n, "health": ("excellent", "good")[n % 2]} for n in range(60)] + [
                {"timestamp": NOW - 60, "health": "critical"}, {"timestamp": NOW - 30, "health": "good"}]}})
            timeline = build_timeline(monitor_dir=self.monitor, web_root=self.web, window="6h", now=NOW, max_events=200)
            told = json.loads(timeline_prompt_context(timeline, 10000).split("\n", 1)[1])
            return timeline, told
        happened = [("pfc_ecn", "leaf02", "warning"), ("optical", "leaf01", "critical"), ("optical", "leaf01", "info")]
        for limit in (1000, 300):
            with self.subTest(limit=limit), mock.patch.object(ai_insights._EventAccumulator.__init__, "__defaults__", (limit,)):
                timeline, told = busy(30)
                for listed in (timeline["events"], told["events"]):
                    self.assertEqual([(event["category"], event["device"], event["severity"]) for event in listed], happened)
                self.assertFalse(timeline["truncated"] or told["truncated"])
                self.assertIn("ECN marks", told["not_listed"])
                self.assertIn("ECN marks", timeline["limitations"][-1])
        # Events of forty switches that coincide: what happened comes before that
        for routine in (True, False):
            with self.subTest(routine=routine):
                hosts = [f"leaf{number:02}" for number in range(40)]
                self.write_monitor("pfc_ecn_history.json", {"history": {f"{host}:swp1": [
                    {"timestamp": NOW - 700, "sample_status": "analyzed", "signal": "quiet"},
                    {"timestamp": NOW - 100, "sample_status": "analyzed", "signal": "ecn" if routine else "loss", "loss_delta": int(not routine)}]
                    for host in hosts}})
                self.write_monitor("optical_history.json", {"optical_history": {f"{host}:swp1": [
                    {"timestamp": NOW - 700, "health": "excellent"}, {"timestamp": NOW - 100, "health": "good" if routine else "warning"}]
                    for host in hosts}})
                self.write_monitor("flap_history.json", {"flapping_hist": {"leaf99:swp9": [[NOW - 60, 20, 2, NOW - 360, 300]]}})
                timeline = build_timeline(monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW, max_events=200)
                text = timeline_prompt_context(timeline, 10000)
                told = json.loads(text.split("\n", 1)[1])
                self.assertIn("leaf99", [event["device"] for event in told["events"]])
                # What the forty have in common is one event of each kind
                self.assertEqual(sorted(event["device"] for event in told["events"]), ["leaf99"] if routine else ["40 switches", "40 switches", "leaf99"])
                self.assertEqual(bool(told["correlations"]), not routine)
        (self.monitor / "flap_history.json").unlink()
        # A port that flaps all night, and a supply that failed at its beginning
        self.write_monitor("flap_history.json", {"flapping_hist": {"leaf01:swp3": [
            [NOW - 600 * n, 20, 2 + n % 4, NOW - 600 * n - 600, 600] for n in range(30, 0, -1)]}})
        self.write_monitor("pfc_ecn_history.json", {"history": {}})
        self.write_monitor("optical_history.json", {"optical_history": {}})
        self.write_monitor("events/system.json", {"updated_at": NOW, "events": [
            {"ts": NOW - 20000, "device": "leaf07", "kind": "hardware-problem", "object": "PSU1", "severity": "critical", "detail": "PSU1: bad"}]})
        timeline = build_timeline(monitor_dir=self.monitor, web_root=self.web, window="6h", now=NOW, max_events=200)
        self.assertEqual(len(timeline["events"]), 31)
        told = json.loads(timeline_prompt_context(timeline, 3000).split("\n", 1)[1])
        # As the clock of the server shows it: a report quoted "1798588911" to its reader
        clock = lambda seconds, form="%m-%d %H:%M:%S": time.strftime(form, time.localtime(seconds))
        self.assertEqual([(event["device"], event.get("times"), event.get("since")) for event in told["events"]],
                         [("leaf07", None, None), ("leaf01", 30, clock(NOW - 18000))])
        self.assertEqual((told["events"][1]["time"], told["truncated"]), (clock(NOW - 600), False))
        self.assertEqual(told["to"], clock(NOW, "%Y-%m-%d %H:%M:%S %Z"))
        self.assertNotRegex(json.dumps(told), r"\b1[0-9]{9}\b")
        whole = json.loads(timeline_prompt_context(timeline, 20000).split("\n", 1)[1])
        self.assertEqual((len(whole["events"]), any("times" in event for event in whole["events"])), (31, False))
        # Three other switches every hour are no repetition: each name stays
        self.write_monitor("events/system.json", {"updated_at": NOW, "events": [
            {"ts": NOW - 1800 * n, "device": f"leaf-{3 * n + k:02}", "kind": "device-reboot", "object": "system", "severity": "warning",
             "detail": f"Switch rebooted (uptime {n} minutes)"} for n in range(1, 11) for k in range(3)]})
        timeline = build_timeline(monitor_dir=self.monitor, web_root=self.web, window="6h", now=NOW, max_events=200)
        self.assertEqual(sorted(re.findall(r"leaf-\d\d", timeline_prompt_context(timeline, 6000))), [f"leaf-{n:02}" for n in range(3, 33)])
        for name in ("flap_history.json", "events/system.json"):
            (self.monitor / name).unlink()
        # Where there is room they are listed, as long as the AI can be told all of them
        timeline, told = busy(3)
        self.assertTrue(100 < len(timeline["events"]) < 200)
        self.assertNotIn("not_listed", timeline)
        self.assertEqual(len(told["events"]), 3)
        self.assertIn("not_listed", told)

    def test_flap_history_does_not_invent_unpersisted_critical_threshold(self):
        self.write_monitor("flap_history.json", {
            "flapping_hist": {"leaf01:swp3": [[NOW - 10, 100, 99, NOW - 20, 10]]}
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        event = next(event for event in timeline["events"] if event["category"] == "link")
        self.assertEqual(event["severity"], "warning")

    def test_flap_interval_must_be_fully_inside_requested_window(self):
        self.write_monitor("flap_history.json", {
            "flapping_hist": {
                "leaf01:swp3": [[NOW - 10, 100, 2, NOW - 3610, 3600]]
            }
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        self.assertFalse(any(event["category"] == "link" for event in timeline["events"]))

    def test_current_complete_empty_flap_history_proves_zero_retained_events(self):
        self.write_monitor("flap_history.json", {
            "flapping_hist": {},
            "last_update": NOW - 5,
            "collection_coverage": {
                "expected_devices": 2,
                "current_devices": 2,
                "unavailable_devices": [],
            },
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        flap = next(row for row in timeline["coverage"] if row["source"] == "flaps")
        self.assertEqual(flap["status"], "partial")
        self.assertEqual(flap["events"], 0)
        self.assertIn("no retained flap events", flap["detail"])
        self.assertIn("No retained baseline", flap["detail"])

    def test_a_question_about_the_last_hour_does_not_read_the_day(self):
        """Of 145 samples it needs seven, and the one before them."""
        def day(kind, port):
            for n in range(144, -1, -1):
                bad = (n + port) % 7 == 0
                yield {"timestamp": NOW - 600 * n - 0.5, **(
                    {"sample_status": "analyzed", "signal": "loss" if bad else "quiet", "loss_delta": int(bad)} if kind == "pfc_ecn"
                    else {"health": "critical" if bad else "good", "rx_power_dbm": -3.0})}

        def told(kind, window, text):
            folder = self.monitor / {"pfc_ecn": "pfc-ecn-history", "optical": "optical-history"}[kind]
            folder.mkdir(exist_ok=True)
            (folder / "leaf01.json").write_text(text)
            timeline = build_timeline(monitor_dir=self.monitor, web_root=self.web, window=window, now=NOW, max_events=500)
            coverage = next(row for row in timeline["coverage"] if row["source"] == kind)
            return [event for event in timeline["events"] if event["source"] == kind], coverage["status"], coverage["samples"]
        for kind in ("pfc_ecn", "optical"):
            whole = {"history": {f"leaf01:swp{port}": list(day(kind, port)) for port in range(1, 4)},
                     "current": {"leaf01:swp1": {"timestamp": NOW, "health": "good"}}}
            shuffled, as_text, one_new = json.loads(json.dumps(whole)), json.loads(json.dumps(whole)), json.loads(json.dumps(whole))
            shuffled["history"]["leaf01:swp1"].insert(0, shuffled["history"]["leaf01:swp1"].pop(142))
            as_text["history"]["leaf01:swp2"][5]["timestamp"] = "2027-01-15T07:30:00Z"
            del one_new["history"]["leaf01:swp3"][:-2]
            compact = {"separators": (",", ":")}
            for name, text, read in (
                    ("as written", json.dumps(whole, **compact), {"1h": 21, "6h": 111, "24h": 435}),
                    ("one out of order", json.dumps(shuffled, **compact), {"1h": 159, "6h": 219, "24h": 435}),
                    ("one written in another way", json.dumps(as_text, **compact), {"1h": 159, "6h": 219, "24h": 435}),
                    ("a new port", json.dumps(one_new, **compact), {"1h": 16, "6h": 76, "24h": 292}),
                    ("with spaces", json.dumps(whole), {"1h": 435, "6h": 435, "24h": 435})):
                for window, samples in read.items():
                    with self.subTest(kind=kind, history=name, window=window):
                        events, status, count = told(kind, window, text)
                        with mock.patch.object(ai_insights, "_recent_part", lambda raw, start: raw):
                            self.assertEqual((events, status), told(kind, window, text)[:2])
                        self.assertEqual(count, samples)
                        self.assertTrue(events)

    def test_history_pruned_at_its_retention_limit_covers_the_window(self):
        # A 24 h history sampled every 10 minutes always starts a little
        # inside a 24 h window; that is not a gap.
        rows = [{"timestamp": NOW - 86400 + 600 + index * 600, "sample_status": "analyzed",
                 "signal": "quiet", "loss_delta": 0} for index in range(143)]
        rows.append({"timestamp": NOW - 30, "sample_status": "analyzed",
                     "signal": "quiet", "loss_delta": 0})
        self.write_monitor("pfc_ecn_history.json", {"history": {"leaf01:swp1": rows}})
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="24h", now=NOW
        )
        pfc = next(row for row in timeline["coverage"] if row["source"] == "pfc_ecn")
        self.assertEqual(pfc["status"], "ok", pfc)
        self.assertNotIn("window_limited", pfc)

    def test_history_that_starts_hours_late_is_window_limited_not_failed(self):
        rows = [{"timestamp": NOW - 7200 + index * 600, "sample_status": "analyzed",
                 "signal": "quiet", "loss_delta": 0} for index in range(12)]
        rows.append({"timestamp": NOW - 30, "sample_status": "analyzed",
                     "signal": "quiet", "loss_delta": 0})
        self.write_monitor("pfc_ecn_history.json", {"history": {"leaf01:swp1": rows}})
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="24h", now=NOW
        )
        pfc = next(row for row in timeline["coverage"] if row["source"] == "pfc_ecn")
        self.assertEqual(pfc["status"], "partial")
        self.assertIs(pfc["window_limited"], True)
        self.assertIn("begins after the requested window", pfc["detail"])

    def test_a_one_hour_window_missing_half_its_history_is_partial(self):
        rows = [{"timestamp": NOW - 1900 + index * 300, "sample_status": "analyzed",
                 "signal": "quiet", "loss_delta": 0} for index in range(7)]
        self.write_monitor("pfc_ecn_history.json", {"history": {"leaf01:swp1": rows}})
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        pfc = next(row for row in timeline["coverage"] if row["source"] == "pfc_ecn")
        self.assertEqual(pfc["status"], "partial", pfc)

    def test_a_check_that_was_not_run_gives_medium_whatever_the_timeline(self):
        metadata = {"complete": True, "sources": {
            "bgp": {"required": True, "available": True, "current": True,
                    "complete": True, "age_seconds": 1},
        }}
        skipped = [{"kind": "command", "status": "error", "source": "not-executed",
                    "label": "Live device command", "detail": "nv show interface"}]
        levels = {}
        for name, coverage in (("complete", [{"source": "bgp", "status": "ok"}]),
                               ("partial", [{"source": "bgp", "status": "ok"},
                                            {"source": "ber", "status": "partial"}])):
            timeline = {"window": "1h", "to": NOW, "events": [], "correlations": [],
                        "truncated": False, "coverage": coverage}
            levels[name] = ai_insights._confidence(metadata, skipped, timeline)["level"]
        levels["none"] = ai_insights._confidence(metadata, skipped, None)["level"]
        self.assertEqual(levels, {"complete": "medium", "partial": "medium", "none": "medium"})

    def test_window_limited_history_gives_medium_confidence_not_low(self):
        metadata = {"complete": True, "sources": {
            "bgp": {"required": True, "available": True, "current": True,
                    "complete": True, "age_seconds": 1},
        }}
        timeline = {
            "window": "24h", "to": NOW, "events": [], "correlations": [], "truncated": False,
            "coverage": [
                {"source": "pfc_ecn", "status": "ok"},
                {"source": "ber", "status": "partial", "window_limited": True},
                {"source": "flaps", "status": "partial", "window_limited": True},
                {"source": "optical", "status": "empty"},
                {"source": "config", "status": "stale"},
                {"source": "logs", "status": "unsupported"},
            ],
        }
        confidence = build_evidence(metadata, timeline=timeline, now=NOW)["confidence"]
        self.assertEqual(confidence["level"], "medium")
        self.assertEqual(confidence["reason"], "Timeline coverage is incomplete.")

    def test_a_fabric_without_optics_does_not_lower_confidence(self):
        metadata = {"complete": True, "sources": {
            "bgp": {"required": True, "available": True, "current": True,
                    "complete": True, "age_seconds": 1},
        }}
        timeline = {
            "window": "1h", "to": NOW, "events": [], "correlations": [], "truncated": False,
            "coverage": [{"source": "bgp", "status": "ok"}, {"source": "optical", "status": "empty"}],
        }
        confidence = build_evidence(metadata, timeline=timeline, now=NOW)["confidence"]
        self.assertEqual(confidence["level"], "high")

    def test_bounded_retention_marks_long_window_partial(self):
        self.write_monitor("bgp_history.json", {
            "bgp_history": {
                "leaf01": [
                    {"timestamp": NOW - 3600, "down_count": 0},
                    {"timestamp": NOW - 60, "down_count": 1},
                ]
            },
            "collection_coverage": {
                "expected_devices": 1,
                "current_bgp_devices": 1,
                "unavailable_bgp_devices": [],
            },
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="24h", now=NOW
        )
        bgp = next(row for row in timeline["coverage"] if row["source"] == "bgp")
        self.assertEqual(bgp["status"], "partial")
        self.assertGreater(bgp["covers_from"], timeline["from"])

        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="7d", now=NOW
        )
        bgp = next(row for row in timeline["coverage"] if row["source"] == "bgp")
        self.assertEqual(bgp["status"], "partial")
        self.assertIn("retention", bgp["detail"])

    def test_bgp_down_increase_is_warning_without_producer_critical_grade(self):
        self.write_monitor("bgp_history.json", {
            "bgp_history": {
                "leaf01": [
                    {
                        "timestamp": NOW - 20,
                        "down_count": 0,
                        "critical_neighbors": 0,
                    },
                    {
                        "timestamp": NOW - 10,
                        "down_count": 1,
                        "critical_neighbors": 0,
                    },
                ]
            },
            "collection_coverage": {
                "expected_devices": 1,
                "current_bgp_devices": 1,
                "unavailable_bgp_devices": [],
            },
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        bgp_event = next(event for event in timeline["events"] if event["category"] == "bgp")
        self.assertEqual(bgp_event["severity"], "warning")

    def test_common_coverage_begins_at_latest_series_baseline(self):
        self.write_monitor("bgp_history.json", {
            "bgp_history": {
                "leaf01": [
                    {"timestamp": NOW - 3700, "down_count": 0},
                    {"timestamp": NOW - 10, "down_count": 0},
                ],
                "leaf02": [
                    {"timestamp": NOW - 100, "down_count": 0},
                    {"timestamp": NOW - 10, "down_count": 0},
                ],
            },
            "collection_coverage": {
                "expected_devices": 2,
                "current_bgp_devices": 2,
                "unavailable_bgp_devices": [],
            },
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        bgp = next(row for row in timeline["coverage"] if row["source"] == "bgp")
        self.assertEqual(bgp["status"], "partial")
        self.assertEqual(bgp["covers_from"], NOW - 100)

    def test_right_edge_freshness_gap_marks_history_stale(self):
        self.write_monitor("bgp_history.json", {
            "bgp_history": {
                "leaf01": [
                    {"timestamp": NOW - 3700, "down_count": 0},
                    {"timestamp": NOW - 1900, "down_count": 1},
                ]
            },
            "collection_coverage": {
                "expected_devices": 1,
                "current_bgp_devices": 1,
                "unavailable_bgp_devices": [],
            },
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        bgp = next(row for row in timeline["coverage"] if row["source"] == "bgp")
        self.assertEqual(bgp["status"], "stale")
        self.assertEqual(bgp["covers_to"], NOW - 1900)

    def test_common_coverage_end_uses_stalest_series(self):
        self.write_monitor("bgp_history.json", {
            "bgp_history": {
                "leaf01": [
                    {"timestamp": NOW - 3700, "down_count": 0},
                    {"timestamp": NOW - 10, "down_count": 0},
                ],
                "leaf02": [
                    {"timestamp": NOW - 3700, "down_count": 0},
                    {"timestamp": NOW - 1900, "down_count": 0},
                ],
            },
            "collection_coverage": {
                "expected_devices": 2,
                "current_bgp_devices": 2,
                "unavailable_bgp_devices": [],
            },
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        bgp = next(row for row in timeline["coverage"] if row["source"] == "bgp")
        self.assertEqual(bgp["status"], "stale")
        self.assertEqual(bgp["latest_timestamp"], NOW - 10)
        self.assertEqual(bgp["covers_to"], NOW - 1900)

    def test_history_of_a_device_that_left_the_inventory_does_not_date_bgp(self):
        self.write_monitor("bgp_history.json", {
            "bgp_history": {
                "leaf01": [{"timestamp": NOW - 3700, "down_count": 0}, {"timestamp": NOW - 10, "down_count": 0}],
                "leaf02": [{"timestamp": NOW - 3700, "down_count": 0}, {"timestamp": NOW - 12, "down_count": 0}],
                "retired-fw": [{"timestamp": NOW - 40000, "down_count": 1},
                               {"timestamp": NOW - 30000, "down_count": 1}],
            },
            "collection_coverage": {
                "expected_devices": 2,
                "current_bgp_devices": 2,
                "unavailable_bgp_devices": [],
            },
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        bgp = next(row for row in timeline["coverage"] if row["source"] == "bgp")
        self.assertEqual(bgp["status"], "ok")
        self.assertEqual(bgp["covers_to"], NOW - 12)

    def test_flap_source_freshness_uses_producer_poll_not_last_event(self):
        self.write_monitor("flap_history.json", {
            "flapping_hist": {
                "leaf01:swp1": [[NOW - 2700, 10, 1, NOW - 2800, 100]]
            },
            "last_update": NOW - 5,
            "collection_coverage": {
                "expected_devices": 1,
                "current_devices": 1,
                "unavailable_devices": [],
            },
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        flap = next(row for row in timeline["coverage"] if row["source"] == "flaps")
        self.assertNotEqual(flap["status"], "stale")
        self.assertEqual(flap["latest_timestamp"], NOW - 5)
        self.assertEqual(flap["covers_to"], NOW - 5)

    def test_quiet_fabric_with_fresh_flap_poll_is_not_stale(self):
        # Newest flap EVENT predates the window, but the producer polled
        # moments ago: that is a quiet fabric, not a stale source.
        self.write_monitor("flap_history.json", {
            "flapping_hist": {
                "leaf01:swp1": [[NOW - 7200, 10, 1, NOW - 7300, 100]]
            },
            "last_update": NOW - 5,
            "collection_coverage": {
                "expected_devices": 1,
                "current_devices": 1,
                "unavailable_devices": [],
            },
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        flap = next(row for row in timeline["coverage"] if row["source"] == "flaps")
        self.assertEqual(flap["status"], "ok")
        self.assertEqual(flap["latest_timestamp"], NOW - 5)
        self.assertFalse(any(event["category"] == "link" for event in timeline["events"]))

    def test_fresh_flap_poll_does_not_hide_incomplete_device_coverage(self):
        self.write_monitor("flap_history.json", {
            "flapping_hist": {
                "leaf01:swp1": [[NOW - 10, 10, 1, NOW - 3700, 3690]]
            },
            "last_update": NOW - 5,
            "collection_coverage": {
                "expected_devices": 2,
                "current_devices": 1,
                "unavailable_devices": ["leaf02"],
            },
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        flap = next(row for row in timeline["coverage"] if row["source"] == "flaps")
        self.assertEqual(flap["status"], "partial")
        self.assertIn("incomplete", flap["detail"])

    def test_series_and_sample_limits_are_disclosed_as_truncation(self):
        optical = {
            "leaf%05d:swp1" % index: [{"timestamp": NOW - 1, "health": "good"}]
            for index in range(10_001)
        }
        self.write_monitor("optical_history.json", {"optical_history": optical})
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        source = next(row for row in timeline["coverage"] if row["source"] == "optical")
        self.assertTrue(source["truncated"])
        self.assertTrue(timeline["truncated"])
        self.assertIn("series limit", source["detail"])

        samples = [
            {"timestamp": NOW - 1100 + index, "grade": "good"}
            for index in range(1001)
        ]
        self.write_monitor("ber_history.json", {"ber_history": {"leaf01:swp1": samples}})
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        source = next(row for row in timeline["coverage"] if row["source"] == "ber")
        self.assertTrue(source["truncated"])
        self.assertIn("sample limit", source["detail"])

        flap_samples = [
            [NOW - 1100 + index, index * 2, 1, NOW - 1101 + index, 1]
            for index in range(1001)
        ]
        self.write_monitor("flap_history.json", {
            "flapping_hist": {"leaf01:swp1": flap_samples},
            "last_update": NOW - 1,
            "collection_coverage": {
                "expected_devices": 1,
                "current_devices": 1,
                "unavailable_devices": [],
            },
        })
        timeline = build_timeline(
            monitor_dir=self.monitor,
            web_root=self.web,
            window="1h",
            now=NOW,
            max_events=500,
        )
        source = next(row for row in timeline["coverage"] if row["source"] == "flaps")
        self.assertEqual(source["samples"], 1000)
        self.assertTrue(source["truncated"])
        self.assertIn("sample limit", source["detail"])

    def test_evidence_redacts_paths_credentials_and_raw_output(self):
        metadata = {
            "complete": True,
            "sources": {
                "bgp": {
                    "path": "/private/secret/bgp_history.json",
                    "required": True,
                    "available": True,
                    "current": True,
                    "complete": True,
                    "age_seconds": 20,
                    "coverage": {"expected_devices": 2, "current_devices": 2},
                }
            },
        }
        tools = [{
            "device": "leaf01",
            "command": (
                "show /etc/shadow token=super-secret community public "
                "password 7 typed-secret"
            ),
            "ok": True,
            "output": "raw output must not appear",
        }]
        result = build_evidence(metadata, tools, now=NOW)
        serialized = json.dumps(result)

        self.assertEqual(result["confidence"]["level"], "high")
        self.assertEqual(result["records"][0]["coverage"], "2/2")
        self.assertNotIn("/private/secret", serialized)
        self.assertNotIn("/etc/shadow", serialized)
        self.assertNotIn("super-secret", serialized)
        self.assertNotIn("public", serialized)
        self.assertNotIn("typed-secret", serialized)
        self.assertNotIn("raw output must not appear", serialized)
        self.assertIn("[redacted]", serialized)
        self.assertIn("[path]", serialized)
        tool_record = next(record for record in result["records"] if record["kind"] == "command")
        self.assertEqual(tool_record["observed_at"], NOW)
        self.assertEqual(tool_record["age_seconds"], 0)

    def test_a_live_check_that_never_ran_is_not_a_failed_check(self):
        metadata = {
            "complete": True,
            "sources": {"bgp": {"required": True, "available": True, "current": True,
                                "complete": True, "age_seconds": 1}},
        }
        ran = [{"device": "leaf01", "command": "nv show vrf default router bgp neighbor", "ok": True}] * 4
        skipped = {"dispatch": "not-executed", "devices": 0, "ok": False,
                   "command": "Requested live check skipped because the tool limit or deadline was reached"}
        result = build_evidence(metadata, ran + [skipped], now=NOW)["confidence"]
        self.assertEqual(result["level"], "medium")
        self.assertFalse(result["complete"])
        self.assertIn("1 requested live check was not run", result["reason"])
        self.assertNotIn("failed", result["reason"])
        # A check that ran and failed still makes the answer need verification.
        failed = build_evidence(
            metadata, ran + [{"device": "leaf01", "command": "nv show evpn vni", "ok": False}], now=NOW
        )["confidence"]
        self.assertEqual(failed["level"], "low")
        self.assertIn("1 live check failed", failed["reason"])

    def test_unknown_live_tool_prevents_high_confidence(self):
        metadata = {
            "complete": True,
            "sources": {
                "bgp": {
                    "required": True,
                    "available": True,
                    "current": True,
                    "complete": True,
                    "age_seconds": 1,
                }
            },
        }
        result = build_evidence(
            metadata,
            [{"dispatch": "all", "command": "show version"}],
            now=NOW,
        )
        self.assertEqual(result["confidence"]["level"], "medium")
        self.assertFalse(result["confidence"]["complete"])

    def test_incomplete_collection_lowers_confidence_and_timeline_is_evidence(self):
        metadata = {
            "complete": False,
            "sources": {
                "bgp": {
                    "required": True,
                    "available": True,
                    "current": False,
                    "complete": False,
                    "age_seconds": 9999,
                }
            },
        }
        timeline = {
            "window": "1h",
            "to": NOW,
            "events": [],
            "correlations": [],
            "coverage": [{"source": "bgp", "status": "stale"}],
            "truncated": False,
        }
        result = build_evidence(metadata, timeline=timeline, now=NOW)
        self.assertEqual(result["confidence"]["level"], "low")
        self.assertFalse(result["confidence"]["complete"])
        self.assertEqual(result["records"][-1]["kind"], "timeline")
        self.assertEqual(result["records"][-1]["status"], "warning")
        self.assertEqual(result["records"][-1]["observed_at"], None)

    def test_timeline_confidence_requires_current_historical_coverage(self):
        metadata = {
            "complete": True,
            "sources": {
                "bgp": {
                    "required": True,
                    "available": True,
                    "current": True,
                    "complete": True,
                    "age_seconds": 1,
                }
            },
        }
        partial = {
            "window": "1h",
            "to": NOW,
            "events": [],
            "correlations": [],
            "coverage": [
                {"source": "bgp", "status": "ok"},
                {"source": "optical", "status": "missing"},
                {"source": "logs", "status": "unsupported"},
            ],
            "truncated": False,
        }
        result = build_evidence(metadata, timeline=partial, now=NOW)
        self.assertEqual(result["confidence"]["level"], "medium")
        self.assertFalse(result["confidence"]["complete"])

        unusable = dict(partial)
        unusable["coverage"] = [
            {"source": "bgp", "status": "stale"},
            {"source": "optical", "status": "empty"},
        ]
        result = build_evidence(metadata, timeline=unusable, now=NOW)
        self.assertEqual(result["confidence"]["level"], "low")

    def test_the_timeline_knows_what_happened_to_the_switches_themselves(self):
        def timeline(**more):
            self.write_monitor("events/system.json", {"updated_at": NOW - 60, "dropped_through": 0, "events": [
                {"ts": NOW - 90000, "severity": "critical", "device": "leaf09", "object": "FAN1", "kind": "hardware-problem", "detail": "FAN1: bad"},
                {"ts": NOW - 700, "severity": "critical", "device": "leaf01", "object": "PSU2", "kind": "hardware-problem", "detail": "PSU2: bad"},
                {"ts": NOW - 600, "severity": "warning", "device": "leaf02", "object": "system", "kind": "device-reboot", "detail": "Device rebooted (uptime 5m)"},
                {"severity": "critical"}, "damaged"], **more})
            built = build_timeline(monitor_dir=self.monitor, web_root=self.web, window="24h", now=NOW)
            return built["events"], next(row for row in built["coverage"] if row["source"] == "system")
        events, coverage = timeline()
        self.assertEqual([(event["category"], event["severity"], event["device"], event["subject"], event["summary"]) for event in events], [
            ("hardware", "critical", "leaf01", "PSU2", "PSU2: bad"),
            ("system", "warning", "leaf02", "system", "Device rebooted (uptime 5m)")])
        self.assertEqual((coverage["status"], coverage["events"]), ("ok", 2))
        coverage = timeline(dropped_through=NOW - 800)[1]
        self.assertEqual((coverage["status"], coverage["window_limited"]), ("partial", True))
        self.assertEqual(timeline(updated_at=NOW - 7200)[1]["status"], "stale")
        self.assertEqual(timeline(events=None)[1]["status"], "invalid")

    def test_what_many_switches_had_at_once_leaves_room_for_the_rest(self):
        def event(seconds, name, kind, detail, **more):
            return {"ts": NOW - seconds, "severity": "info", "device": name, "object": "system", "kind": kind, "detail": detail, **more}
        hosts = ["leaf%03d" % n for n in range(1, 301)]
        self.write_monitor("events/system.json", {"updated_at": NOW - 60, "dropped_through": 0, "events": (
            [event(5000, "leaf01", "hardware-problem", "PSU2: bad", object="PSU2", severity="critical")]
            + [event(4000 - n / 10, host, "config-deploy", "Fabric Deploy 7: config applied") for n, host in enumerate(hosts)]
            + [event(3500 + n, host, "device-reboot", "Device rebooted (uptime %dm); counter resets expected" % n) for n, host in enumerate(hosts[:9])]
            + [event(3000, host, "device-silent", host + " does not answer: ping and SSH failed", severity="critical") for host in hosts[:3]]
            + [event(2000 - n, host, "device-answers", host + " answers again") for n, host in enumerate(hosts[:2])]
            + [event(200, "leaf009", "device-silent", "leaf009 does not answer: ping and SSH failed", severity="critical"),
               event(100, "leaf009", "config-deploy-failed", "Fabric Deploy 8: failed ('hunter2' is too short)", severity="warning")])})
        built = build_timeline(monitor_dir=self.monitor, web_root=self.web, window="24h", now=NOW)
        self.assertEqual([(row["device"], row["summary"]) for row in built["events"]], [
            ("leaf01", "PSU2: bad"),
            ("300 switches", "Fabric Deploy 7: config applied (leaf001, leaf002, leaf003, leaf004, leaf005, leaf006, leaf007, leaf008, ...)"),
            ("9 switches", "Device rebooted; counter resets expected (leaf001, leaf002, leaf003, leaf004, leaf005, leaf006, leaf007, leaf008, ...)"),
            ("3 switches", "each does not answer: ping and SSH failed (leaf001, leaf002, leaf003)"),
            ("leaf001", "leaf001 answers again"), ("leaf002", "leaf002 answers again"),
            ("leaf009", "leaf009 does not answer: ping and SSH failed"),
            ("leaf009", "Fabric Deploy 8: failed")])  # its reason quotes the configuration
        # It leaves the window as a whole: the half of it would be a new event, and a reason for a report
        def reboots(later):
            line = build_timeline(monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW + later)
            return [(row["id"], row["device"]) for row in line["events"] if "rebooted" in row["summary"]]
        self.assertEqual([len(reboots(0)), reboots(96), reboots(100), reboots(120)], [1, reboots(0), reboots(0), []])

    def test_fully_healthy_fixture_reaches_high_confidence(self):
        quiet = {"down_count": 0, "critical_neighbors": 0}
        self.write_monitor("bgp_history.json", {
            "bgp_history": {"leaf01": [
                dict(quiet, timestamp=NOW - 4000),
                dict(quiet, timestamp=NOW - 100),
            ]},
            "collection_coverage": {
                "expected_devices": 1,
                "current_bgp_devices": 1,
                "unavailable_bgp_devices": [],
            },
        })
        self.write_monitor("optical_history.json", {
            "optical_history": {"leaf01:swp1": [
                {"timestamp": NOW - 4000, "health": "good", "rx_power_dbm": -3.0},
                {"timestamp": NOW - 100, "health": "good", "rx_power_dbm": -3.0},
            ]}
        })
        self.write_monitor("ber_history.json", {
            "ber_history": {"leaf01:swp1": [
                {"timestamp": NOW - 4000, "grade": "excellent",
                 "sample_status": "analyzed"},
                {"timestamp": NOW - 100, "grade": "excellent",
                 "sample_status": "analyzed"},
            ]}
        })
        self.write_monitor("flap_history.json", {
            "flapping_hist": {
                "leaf01:swp1": [[NOW - 7200, 10, 1, NOW - 7300, 100]]
            },
            "last_update": NOW - 5,
            "collection_coverage": {
                "expected_devices": 1,
                "current_devices": 1,
                "unavailable_devices": [],
            },
        })
        self.write_monitor("pfc_ecn_history.json", {
            "history": {"leaf01:swp1": [
                {"timestamp": NOW - 4000, "sample_status": "analyzed",
                 "signal": "quiet", "loss_delta": 0},
                {"timestamp": NOW - 100, "sample_status": "analyzed",
                 "signal": "quiet", "loss_delta": 0},
            ]}
        })
        self.write_monitor("log_summary.json", {"timestamp": NOW - 50})
        self.write_monitor("events/system.json", {"updated_at": NOW - 60, "dropped_through": 0, "events": []})
        self.write_web("fabric-scan-cache.json", {
            "timestamp": (NOW - 95) * 1000,
            "pendingDevices": [],
        })
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        statuses = {row["source"]: row["status"] for row in timeline["coverage"]}
        for source in ("bgp", "optical", "ber", "flaps", "pfc_ecn", "system"):
            self.assertEqual(statuses[source], "ok", source)
        # The daily point-in-time scan stays visible as partial reference
        # data in coverage, but must not cap confidence.
        self.assertEqual(statuses["config"], "partial")

        metadata = {
            "complete": True,
            "sources": {
                "bgp": {
                    "required": True,
                    "available": True,
                    "current": True,
                    "complete": True,
                    "age_seconds": 20,
                }
            },
        }
        result = build_evidence(metadata, timeline=timeline, now=NOW)
        self.assertEqual(result["confidence"]["level"], "high")
        self.assertTrue(result["confidence"]["complete"])
        timeline_record = next(
            record for record in result["records"] if record["kind"] == "timeline"
        )
        self.assertEqual(timeline_record["status"], "ok")
        self.assertEqual(timeline_record["freshness"], "current")

    def test_prompt_smallest_allowed_limit_remains_valid_json(self):
        timeline = {
            "window": "1h",
            "from": NOW - 3600,
            "to": NOW,
            "events": [],
            "correlations": [],
            "coverage": [
                {
                    "source": "bgp",
                    "status": "missing",
                    "samples": 0,
                    "events": 0,
                    "detail": "x" * 160,
                }
                for _ in range(20)
            ],
            "truncated": False,
        }
        output = timeline_prompt_context(timeline, max_chars=1000)
        prefix, serialized = output.split("\n", 1)
        self.assertIn("UNTRUSTED", prefix)
        parsed = json.loads(serialized)
        self.assertTrue(parsed["truncated"])
        self.assertLessEqual(len(output), 1000)

    def test_per_source_candidates_are_bounded_before_public_cap(self):
        # Of two switches: what three have at the same time is one event in a full timeline
        history = {f"leaf{number % 2:02}:swp{number}": [{
            "timestamp": NOW - 2000 + number + index,
            "sample_status": "analyzed",
            "signal": "quiet" if index % 2 == 0 else "loss",
            "loss_delta": index % 2,
        } for index in range(2)] for number in range(1000)}
        self.write_monitor("pfc_ecn_history.json", {"history": history})
        timeline = build_timeline(
            monitor_dir=self.monitor,
            web_root=self.web,
            window="1h",
            now=NOW,
            max_events=500,
        )
        pfc = next(row for row in timeline["coverage"] if row["source"] == "pfc_ecn")
        self.assertEqual(pfc["events"], 1000)
        self.assertTrue(timeline["truncated"])
        self.assertEqual(len(timeline["events"]), 500)

    def test_constructed_history_over_64_mib_streams_with_bounded_heap(self):
        path = self.monitor / "bgp_history.json"
        samples = [
            {"timestamp": NOW - 3700, "down_count": 0, "critical_neighbors": 0},
            {"timestamp": NOW - 10, "down_count": 1, "critical_neighbors": 0},
        ]
        coverage = {
            "expected_devices": 1,
            "current_bgp_devices": 1,
            "unavailable_bgp_devices": [],
        }
        # Construct incrementally: neither the test nor the implementation
        # ever materializes the 65 MiB JSON document as one Python object.
        chunk = b"x" * (1024 * 1024)
        with path.open("wb") as stream:
            stream.write(b'{"bgp_history":{"leaf01":')
            stream.write(json.dumps(samples).encode("utf-8"))
            stream.write(b'},"padding":"')
            for _ in range(65):
                stream.write(chunk)
            stream.write(
                b'","private":"token=stream-secret /private/hidden",'
                b'"collection_coverage":'
            )
            stream.write(json.dumps(coverage).encode("utf-8"))
            stream.write(b"}")
        self.assertGreater(path.stat().st_size, 64 * 1024 * 1024)

        tracemalloc.start()
        try:
            timeline = build_timeline(
                monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
            )
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        bgp = next(row for row in timeline["coverage"] if row["source"] == "bgp")
        events = [event for event in timeline["events"] if event["category"] == "bgp"]
        self.assertEqual(bgp["status"], "ok")
        self.assertEqual(bgp["expected_devices"], 1)
        self.assertEqual(bgp["current_devices"], 1)
        self.assertEqual(len(events), 1)
        self.assertLess(peak, 16 * 1024 * 1024)
        serialized = json.dumps(timeline)
        self.assertNotIn("stream-secret", serialized)
        self.assertNotIn("/private/hidden", serialized)

    def test_malformed_late_series_discards_earlier_streamed_events(self):
        path = self.monitor / "bgp_history.json"
        path.write_text(
            '{"bgp_history":{'
            '"leaf01":[{"timestamp":%s,"down_count":0},'
            '{"timestamp":%s,"down_count":1}],'
            '"token=must-not-leak":[{"timestamp":1},]}}' % (NOW - 20, NOW - 10),
            encoding="utf-8",
        )
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        bgp = next(row for row in timeline["coverage"] if row["source"] == "bgp")
        self.assertEqual(bgp["status"], "invalid")
        self.assertFalse(any(event["category"] == "bgp" for event in timeline["events"]))
        self.assertNotIn("must-not-leak", json.dumps(timeline))

    def test_oversized_series_and_sample_are_partial_not_empty(self):
        optical = {
            "optical_history": {
                "leaf01:swp1": [
                    {
                        "timestamp": NOW - 20,
                        "health": "good",
                        "padding": "x" * 700,
                    },
                    {"timestamp": NOW - 10, "health": "warning"},
                ]
            }
        }
        self.write_monitor("optical_history.json", optical)
        with mock.patch.object(ai_insights, "MAX_SERIES_BYTES", 512):
            timeline = build_timeline(
                monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
            )
        source = next(row for row in timeline["coverage"] if row["source"] == "optical")
        self.assertEqual(source["status"], "partial")
        self.assertTrue(source["truncated"])
        self.assertIn("oversized series", source["detail"])
        self.assertFalse(any(event["category"] == "optical" for event in timeline["events"]))

        self.write_monitor("pfc_ecn_history.json", {
            "history": {
                "leaf01:swp1": [
                    {
                        "timestamp": NOW - 20,
                        "sample_status": "analyzed",
                        "signal": "quiet",
                        "private": "token=oversized-secret " + ("y" * 500),
                    },
                    {
                        "timestamp": NOW - 10,
                        "sample_status": "analyzed",
                        "signal": "pfc",
                    },
                ]
            }
        })
        with mock.patch.object(ai_insights, "MAX_SAMPLE_BYTES", 128):
            timeline = build_timeline(
                monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
            )
        source = next(row for row in timeline["coverage"] if row["source"] == "pfc_ecn")
        self.assertEqual(source["status"], "partial")
        self.assertTrue(source["truncated"])
        self.assertIn("oversized samples", source["detail"])
        self.assertNotIn("oversized-secret", json.dumps(timeline))

    def test_stream_parser_rejects_ambiguous_or_nonfinite_json(self):
        cases = (
            b'{"bgp_history":{},"junk":"\\q"}',
            b'{"bgp_history":{},"junk":1e999}',
            b'{"bgp_history":{},"bgp_history":{}}',
        )
        path = self.monitor / "bgp_history.json"
        for payload in cases:
            with self.subTest(payload=payload):
                path.write_bytes(payload)
                timeline = build_timeline(
                    monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
                )
                bgp = next(
                    row for row in timeline["coverage"] if row["source"] == "bgp"
                )
                self.assertEqual(bgp["status"], "invalid")

        path.write_bytes(b'{"bgp_history":{},"junk":"\xff"}')
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        bgp = next(row for row in timeline["coverage"] if row["source"] == "bgp")
        self.assertEqual(bgp["status"], "invalid")

    def test_pretty_printed_producer_history_is_accepted(self):
        # bgp_analyzer.save_bgp_history writes json.dumps(data, indent=2); the
        # streaming parser must accept inter-token whitespace between tokens.
        data = {
            "bgp_history": {
                "leaf01": [
                    {
                        "timestamp": NOW - 200,
                        "established_count": 8,
                        "down_count": 0,
                        "warning_neighbors": 0,
                        "critical_neighbors": 0,
                    },
                    {
                        "timestamp": NOW - 100,
                        "established_count": 7,
                        "down_count": 1,
                        "warning_neighbors": 0,
                        "critical_neighbors": 1,
                    },
                ]
            },
            "current_bgp_stats": {},
            "collection_coverage": {
                "expected_devices": 1,
                "current_bgp_devices": 1,
                "unavailable_bgp_devices": [],
            },
            "flap_baselines": {},
            "flap_events": {},
            "update_storms": {},
            "last_update": NOW - 100,
        }
        path = self.monitor / "bgp_history.json"
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        events, coverage = ai_insights._extract_bgp(path, NOW - 3600, NOW, 1800)
        self.assertNotEqual(coverage["status"], "invalid")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["severity"], "critical")
        self.assertIn("down 0→1", events[0]["summary"])

        flap_path = self.monitor / "flap_history.json"
        flap_path.write_text(json.dumps({
            "flapping_hist": {"leaf01:swp1": [[NOW - 70, 20, 2, NOW - 370, 300]]}
        }, indent=2), encoding="utf-8")
        events, coverage = ai_insights._extract_flaps(flap_path, NOW - 3600, NOW, 1800)
        self.assertNotEqual(coverage["status"], "invalid")
        self.assertEqual(
            [(event["category"], event["device"], event["subject"]) for event in events],
            [("link", "leaf01", "swp1")],
        )

    def test_whitespace_exemption_keeps_other_control_bytes_invalid(self):
        path = self.monitor / "bgp_history.json"
        # \t/\r\n between tokens are legal JSON whitespace and must parse.
        path.write_bytes(
            b'{\t"bgp_history":\r\n{"leaf01":\t[\r\n'
            b'{"timestamp":%d,"down_count":0},\r\n'
            b'\t{"timestamp":%d,"down_count":1}\r\n]\t}\r\n}'
            % (int(NOW - 200), int(NOW - 100))
        )
        events, coverage = ai_insights._extract_bgp(path, NOW - 3600, NOW, 1800)
        self.assertNotEqual(coverage["status"], "invalid")
        self.assertEqual(len(events), 1)

        # Every other bare control byte, and unescaped control bytes inside
        # strings, must still be rejected.
        for payload in (
            b'{"bgp_history":{"leaf01":[\x01{"timestamp":1}]}}',
            b'{"bgp_history":{"leaf01":[{"note":"a\nb","timestamp":1}]}}',
        ):
            with self.subTest(payload=payload):
                path.write_bytes(payload)
                events, coverage = ai_insights._extract_bgp(
                    path, NOW - 3600, NOW, 1800
                )
                self.assertEqual(coverage["status"], "invalid")
                self.assertEqual(events, [])

    def test_stream_parser_handles_chunk_boundaries_and_detects_mutation(self):
        self.write_monitor("pfc_ecn_history.json", {
            "history": {
                "leafé:swp1": [
                    {"timestamp": NOW - 20, "sample_status": "analyzed", "signal": "quiet"},
                    {"timestamp": NOW - 10, "sample_status": "analyzed", "signal": "pfc"},
                ]
            },
            "ignored": {"braces": "a}b[c\\\"d"},
        })
        with mock.patch.object(ai_insights, "JSON_READ_CHUNK_BYTES", 7):
            timeline = build_timeline(
                monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
            )
        event = next(event for event in timeline["events"] if event["category"] == "pfc_ecn")
        self.assertEqual(event["device"], "leafé")

        self.write_monitor("bgp_history.json", {"bgp_history": {}})
        real_fstat = ai_insights.os.fstat
        calls = 0

        def changing_fstat(fd):
            nonlocal calls
            calls += 1
            result = real_fstat(fd)
            if calls == 2:
                return SimpleNamespace(
                    st_mode=result.st_mode,
                    st_size=result.st_size,
                    st_dev=result.st_dev,
                    st_ino=result.st_ino,
                    st_mtime_ns=result.st_mtime_ns + 1,
                )
            return result

        with mock.patch.object(ai_insights.os, "fstat", side_effect=changing_fstat):
            timeline = build_timeline(
                monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
            )
        bgp = next(row for row in timeline["coverage"] if row["source"] == "bgp")
        self.assertEqual(bgp["status"], "invalid")

    def test_sparse_source_over_absolute_cap_is_rejected_without_reading(self):
        target_samples = 58 * 128 * 288
        self.assertLess(target_samples, ai_insights.MAX_TOTAL_DECODED_SAMPLES)
        self.assertLess(
            target_samples * 1065,
            ai_insights.MAX_HISTORY_SOURCE_BYTES,
        )
        path = self.monitor / "optical_history.json"
        with path.open("wb") as stream:
            stream.truncate(ai_insights.MAX_HISTORY_SOURCE_BYTES + 1)
        timeline = build_timeline(
            monitor_dir=self.monitor, web_root=self.web, window="1h", now=NOW
        )
        optical = next(
            row for row in timeline["coverage"] if row["source"] == "optical"
        )
        self.assertEqual(optical["status"], "invalid")

    def test_configured_published_tree_never_falls_back_to_live_history(self):
        live = self.root / "live-monitor-results"
        live.mkdir()
        (live / "bgp_history.json").write_text(
            json.dumps({"bgp_history": {}}), encoding="utf-8"
        )
        absent_root = self.root / "publication-not-created"
        empty_root = self.root / "empty-publication"
        (empty_root / "monitor-results").mkdir(parents=True)
        for web_root in (absent_root, empty_root):
            with self.subTest(web_root=web_root.name):
                timeline = build_timeline(
                    monitor_dir=live, web_root=web_root, window="1h", now=NOW
                )
                bgp = next(
                    row for row in timeline["coverage"] if row["source"] == "bgp"
                )
                self.assertEqual(bgp["status"], "missing")

    def test_confidence_uses_worst_collection_tool_and_timeline_signal(self):
        metadata = {
            "complete": False,
            "sources": {
                "bgp": {
                    "required": True,
                    "available": True,
                    "current": False,
                    "complete": False,
                }
            },
        }
        timeline = {
            "window": "1h",
            "to": NOW,
            "events": [],
            "correlations": [],
            "coverage": [
                {"source": "bgp", "status": "ok"},
                {"source": "optical", "status": "missing"},
            ],
            "truncated": False,
        }
        result = build_evidence(
            metadata,
            [{"device": "leaf01", "command": "show bgp", "ok": False}],
            timeline,
            now=NOW,
        )
        confidence = result["confidence"]
        self.assertEqual(confidence["level"], "low")
        self.assertIn("collection coverage", confidence["reason"])
        self.assertIn("live check", confidence["reason"])
        self.assertIn("Timeline coverage", confidence["reason"])

        complete_metadata = {
            "complete": True,
            "sources": {
                "bgp": {
                    "required": True,
                    "available": True,
                    "current": True,
                    "complete": True,
                }
            },
        }
        result = build_evidence(
            complete_metadata,
            [{"dispatch": "all", "command": "show bgp"}],
            timeline,
            now=NOW,
        )
        self.assertEqual(result["confidence"]["level"], "low")
        self.assertIn("no success/failure status", result["confidence"]["reason"])
        self.assertIn("Timeline coverage", result["confidence"]["reason"])

    def test_argument_bounds_are_enforced(self):
        with self.assertRaises(ValueError):
            build_timeline(monitor_dir=self.monitor, window="30d", now=NOW)
        with self.assertRaises(ValueError):
            build_timeline(monitor_dir=self.monitor, window="1h", now=NOW, max_events=501)
        with self.assertRaises(ValueError):
            timeline_prompt_context({}, max_chars=100)


if __name__ == "__main__":
    unittest.main()
