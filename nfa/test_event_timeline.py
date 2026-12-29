#!/usr/bin/env python3
"""Tests for the Timeline event sidecars (analysis_events) and their
analyzer emitters, plus the timeline.html page wiring."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "nfa"))

import analysis_events


def _event(ts, device="Leaf1", kind="link-flap", severity="warning",
           obj="swp1", detail="d"):
    return {"ts": ts, "severity": severity, "device": device,
            "object": obj, "kind": kind, "detail": detail}


class PublishEventsTests(unittest.TestCase):
    NOW = 1_800_000_000

    def _read(self, tmp, domain="flap"):
        path = Path(tmp) / "events" / ("%s.json" % domain)
        return json.loads(path.read_text())

    def test_merge_dedup_and_sort(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(analysis_events.publish_events(
                tmp, "flap", [_event(self.NOW - 100), _event(self.NOW - 50)],
                now=self.NOW))
            # Re-submitting the same events (overlapping log windows) must
            # not duplicate them; a new event merges in sorted order.
            self.assertTrue(analysis_events.publish_events(
                tmp, "flap",
                [_event(self.NOW - 100), _event(self.NOW - 75)],
                now=self.NOW))
            payload = self._read(tmp)
            self.assertEqual(payload["domain"], "flap")
            self.assertEqual([e["ts"] for e in payload["events"]],
                             [self.NOW - 100, self.NOW - 75, self.NOW - 50])

    def test_cap_retention_and_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = [_event(self.NOW - i, detail="e%d" % i)
                      for i in range(10)]
            events.append(_event(self.NOW - analysis_events.RETENTION_SEC
                                 - 10, detail="ancient"))
            events.append(_event(self.NOW + 200000, detail="future"))
            events.append({"ts": "bogus"})
            events.append(_event(self.NOW, device="", detail="no-device"))
            self.assertTrue(analysis_events.publish_events(
                tmp, "flap", events, cap=5, now=self.NOW))
            payload = self._read(tmp)
            self.assertEqual(len(payload["events"]), 5)
            details = {e["detail"] for e in payload["events"]}
            self.assertNotIn("ancient", details)
            self.assertNotIn("future", details)
            severities = {e["severity"] for e in payload["events"]}
            self.assertLessEqual(severities,
                                 {"critical", "warning", "info"})

    def test_cap_records_how_far_the_dropped_events_reach(self):
        with tempfile.TemporaryDirectory() as tmp:
            analysis_events.publish_events(
                tmp, "log", [_event(self.NOW - i) for i in range(10)],
                cap=4, now=self.NOW)
            payload = self._read(tmp, "log")
            self.assertEqual([e["ts"] for e in payload["events"]],
                             [self.NOW - 3, self.NOW - 2, self.NOW - 1, self.NOW])
            self.assertEqual(payload["dropped_through"], self.NOW - 4)
            # A quiet run drops nothing new but the gap is still there.
            analysis_events.publish_events(tmp, "log", [], cap=4, now=self.NOW + 60)
            self.assertEqual(self._read(tmp, "log")["dropped_through"], self.NOW - 4)

    def test_nothing_dropped_is_reported_as_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            analysis_events.publish_events(
                tmp, "flap", [_event(self.NOW - 5), _event(self.NOW)], now=self.NOW)
            self.assertEqual(self._read(tmp)["dropped_through"], 0)

    def test_since_when_events_were_written_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events" / "bgp.json"
            since = lambda: json.loads(path.read_text())["since"]
            analysis_events.publish_events(tmp, "bgp", [], now=self.NOW)
            self.assertEqual(since(), self.NOW)
            analysis_events.publish_events(tmp, "bgp", [_event(self.NOW + 500)], now=self.NOW + 600)
            self.assertEqual(since(), self.NOW)
            # A file of an earlier version began no later than its oldest event
            for events, expected in (([_event(self.NOW - 9000), _event(self.NOW - 5000)], self.NOW - 9000), ([], self.NOW), ([{"ts": "x"}], self.NOW)):
                path.write_text(json.dumps({"updated_at": self.NOW - 60, "events": events}))
                analysis_events.publish_events(tmp, "bgp", [], now=self.NOW)
                self.assertEqual(since(), expected)

    def test_dropped_mark_ages_out_with_the_retention_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            analysis_events.publish_events(
                tmp, "log", [_event(self.NOW - i) for i in range(10)],
                cap=4, now=self.NOW)
            later = self.NOW + analysis_events.RETENTION_SEC + 3600
            analysis_events.publish_events(tmp, "log", [_event(later)], cap=4, now=later)
            self.assertEqual(self._read(tmp, "log")["dropped_through"], 0)

    def test_full_file_from_before_the_mark_is_known_to_be_cut(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events" / "flap.json"
            path.parent.mkdir()
            path.write_text(json.dumps({
                "version": 1, "domain": "flap", "updated_at": self.NOW,
                "events": [_event(self.NOW - 40 + i) for i in range(4)],
            }))
            analysis_events.publish_events(tmp, "flap", [], cap=4, now=self.NOW)
            self.assertEqual(self._read(tmp)["dropped_through"], self.NOW - 41)

    def test_default_cap_keeps_two_thousand_events_per_domain(self):
        # 500 events were minutes of logs on a busy fabric.
        self.assertEqual(analysis_events.EVENTS_CAP, 2000)
        with tempfile.TemporaryDirectory() as tmp:
            analysis_events.publish_events(
                tmp, "log", [_event(self.NOW - i) for i in range(2100)], now=self.NOW)
            payload = self._read(tmp, "log")
            self.assertEqual(len(payload["events"]), 2000)
            self.assertEqual(payload["dropped_through"], self.NOW - 2000)

    def test_an_outage_of_every_switch_leaves_the_other_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            analysis_events.publish_events(tmp, "system", [_event(self.NOW - 9000, kind="device-reboot")], now=self.NOW)
            for outage in range(4):
                for kind in ("device-silent", "device-answers"):
                    analysis_events.publish_events(tmp, "system", [
                        _event(self.NOW - 8000 + 600 * outage, device=f"leaf-{n}", kind=kind) for n in range(600)], now=self.NOW)
            events = self._read(tmp, "system")["events"]
            self.assertEqual([sum(event["kind"] == kind for event in events)
                              for kind in ("device-reboot", "device-silent", "device-answers")], [1, 2000, 2000])
            self.assertEqual([event["ts"] for event in events], sorted(event["ts"] for event in events))
            self.assertEqual(self._read(tmp, "system")["dropped_through"], self.NOW - 8000)

    def test_never_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "blocker"
            blocker.write_text("not a directory")
            # events/ cannot be created under a regular file.
            self.assertFalse(analysis_events.publish_events(
                str(blocker), "flap", [_event(self.NOW)], now=self.NOW))


class EmitterWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.flap_analyzer = (ROOT / "nfa/link_flap_analyzer.py").read_text(
            encoding="utf-8")
        cls.flap_process = (ROOT / "nfa/process_flap_data.py").read_text(
            encoding="utf-8")
        cls.bgp = (ROOT / "nfa/bgp_analyzer.py").read_text(encoding="utf-8")
        cls.log = (ROOT / "nfa/process_log_data.py").read_text(
            encoding="utf-8")
        cls.routes = (ROOT / "nfa/process_routes_data.py").read_text(
            encoding="utf-8")
        cls.drift = (ROOT / "nfa/process_config_drift_data.py").read_text(
            encoding="utf-8")

    def test_flap_emitter(self):
        self.assertIn("self.cycle_events = []", self.flap_analyzer)
        self.assertIn('"kind": "link-flap"', self.flap_analyzer)
        self.assertIn(
            'analysis_events.publish_events(\n        result_dir, "flap",'
            " flap_analyzer.cycle_events)", self.flap_process)

    def test_bgp_emitter(self):
        self.assertIn("self.cycle_events = []", self.bgp)
        self.assertIn('"kind": "bgp-neighbors-down"', self.bgp)
        self.assertIn('"kind": "bgp-neighbors-recovered"', self.bgp)
        self.assertIn('analysis_events.publish_events(\n            '
                      'self.data_dir, "bgp", self.cycle_events)', self.bgp)

    def test_log_emitter_only_iso_stamped(self):
        self.assertIn("parse_timestamp_to_datetime", self.log)
        self.assertIn('analysis_events.publish_events(self.data_dir, "log"',
                      self.log)

    def test_routes_and_drift_emitters_pass_analyzer_now(self):
        self.assertIn('analysis_events.publish_events(self.result_dir, '
                      '"routes"', self.routes)
        self.assertIn("], now=self.now)", self.routes)
        self.assertIn('analysis_events.publish_events(self.result_dir, '
                      '"config-drift"', self.drift)
        self.assertIn("], now=self.now)", self.drift)


class TimelinePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = (ROOT / "html/timeline.html").read_text(encoding="utf-8")
        cls.index = (ROOT / "html/index.html").read_text(encoding="utf-8")

    def test_menu_item_under_dashboard(self):
        fabric = self.index.index('href="start.html"')
        timeline = self.index.index('href="timeline.html"')
        search = self.index.index('href="search.html"')
        self.assertLess(fabric, timeline)
        self.assertLess(timeline, search)

    def test_fetches_every_event_domain(self):
        for domain in ("routes", "config-drift", "flap", "bgp", "log"):
            self.assertIn("domain: '%s'" % domain, self.page)
        self.assertIn("/monitor-results/events/", self.page)
        self.assertIn('id="tlt"', self.page)
        self.assertIn("data-filterable", self.page)
        self.assertIn("table-filter.js?v=", self.page)
        self.assertIn('id="activitySvg"', self.page)

    def test_page_says_when_a_domain_does_not_cover_the_range(self):
        self.assertIn("payload.dropped_through", self.page)
        self.assertIn('id="retentionBanner"', self.page)
        self.assertIn("renderRetentionBanner();", self.page)

    def test_every_published_bgp_and_hardware_kind_has_a_label(self):
        for kind in ("bgp-session-flap", "bgp-update-storm", "device-reboot"):
            self.assertIn("'%s':" % kind, self.page)

    def test_sparkline_helpers_embedded(self):
        routes_src = (ROOT / "nfa/process_routes_data.py").read_text(
            encoding="utf-8")
        pfc_src = (ROOT / "nfa/process_pfc_ecn_data.py").read_text(
            encoding="utf-8")
        self.assertIn("function rtSpark(values, width, height)", routes_src)
        self.assertIn("rtHistoryShard(device)", routes_src)
        self.assertIn("function pfcSpark(values, width, height) {{", pfc_src)
        self.assertIn("pfcSpark(ecnSeries)", pfc_src)


if __name__ == "__main__":
    unittest.main()
