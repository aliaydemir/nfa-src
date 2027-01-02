#!/usr/bin/env python3
"""When the hourly analysis keeps its last text and when it asks the model.

A text is kept for up to six hours while nothing changes. Only device status,
running configurations and the event timeline were compared, and the timeline
knows nothing of hardware, cables, Fabric Check, duplicate addresses, EVPN
Multihoming, routes and logs: with a failed power supply or an MTU mismatch
the report was dated anew every hour and went on saying that all is well.
"""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from test_ai_api_contract import load_symbols

LINK = "swp1       %-10s spine-01                     swp1             %-28s swp1         UP\n"


class ReportReuseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.state, self.web = root / "ai", root / "web"
        self.results = root / "nfa" / "monitor-results"
        (self.results / "summary").mkdir(parents=True)
        self.state.mkdir()
        self.web.mkdir()
        (root / "monitor.lock").touch()
        environment = mock.patch.dict(os.environ, {
            "NFA_MONITOR_LOCK_FILE": str(root / "monitor.lock"), "NFA_AUTH_USER": "nfa-ai-cron"})
        environment.start()
        self.addCleanup(environment.stop)
        self.now, self.asked, self.reply = time.time(), [], {}
        complete = {"complete": True, "report_persistable": True}
        self.ns = load_symbols(
            "action_analyze", "_commit_analysis_state", "_save_json_state", "_load_json_file",
            "_mr_path", "_health_snapshot", "_diff_snapshots", "_timeline_news",
            "_PROBLEM_COUNTS", "_problem_counts", "_bgp_storms", "_current_bgp_stats", "_load_json_cached", "_JSON_MEMO",
            "ANALYSIS_STALE_AFTER_SECONDS", "ANALYSIS_REUSE_MAX_AGE_SECONDS",
            "ANALYSIS_REUSE_MAX_TEXT_AGE_SECONDS")

        def llm(messages, **_kwargs):
            self.asked.append("\n".join(message["content"] for message in messages))
            return {"ok": True, "text": "text %d" % len(self.asked), "provider": "test",
                    "model": "test", "fallback_used": False}

        def capture(payload):
            self.reply = payload
            raise SystemExit

        self.ns.update({
            "os": os, "tempfile": tempfile, "hashlib": __import__("hashlib"),
            "NFA_DIR": str(root / "nfa"), "WEB_ROOT": str(self.web),
            "AI_STATE_DIR": str(self.state), "ANALYSIS_FILE": str(self.state / "analysis.json"),
            "AI_PROVIDER": "test", "AI_MODEL": "test", "AI_FALLBACK_MODEL": "",
            "build_fabric_summary": lambda: (
                "observations", {"192.0.2.1": {"hostname": "leaf-01"}},
                {"leaf-01": {"status": "ok"}}, complete),
            "build_device_list": lambda *_: "leaf-01",
            "neutralize_untrusted_tool_tags": lambda text: text,
            "neutralize_untrusted_observation_text": lambda text: text,
            "_build_timeline": lambda *_, **__: {"events": []},
            "_collection_for_evidence": lambda *_: complete,
            "_new_context_state": lambda: {}, "_JOB_CONTEXT": None,
            "_running_config_hashes": lambda: {}, "_config_drift_devices": lambda _: [],
            "build_recent_changes_context": lambda _: "", "_timeline_context": lambda _: "",
            "_FINDINGS_CONTRACT_PROMPT": "", "_tracked_findings_block": lambda: "",
            "_reduce_untrusted_context_if_needed": lambda text, *_, **__: text,
            "call_llm_sync": llm, "_parse_findings_json": lambda text: ([], text),
            "_apply_suppressions": lambda findings, _: findings, "_suppressions_in_force": lambda: 0,
            "_build_evidence": lambda *_, **__: {"records": [], "confidence": {}},
            "_covered_devices_for_findings": lambda *_: {"leaf-01"},
            "_classified_findings_or_fallback": lambda *_, **__: ([], {}),
            "_generation_still_current": lambda *_: True, "_ensure_state_dir": lambda: None,
            "_job_cancelled": lambda: False, "redact_secrets": lambda text: text,
            "_redact_report": lambda report: report,
            "result_json": capture, "error_json": lambda message: self.fail(message),
        })
        self.write(hardware={"critical": 0, "warning": 0}, duplicate={
            "confirmed_ip_active": 0, "confirmed_mac_total": 0},
            routes={"route_drops_open": 0, "vrfs_disappeared_open": 0},
            **{"fabric-check": {"findings_total": 0},
               "evpn-mh": {"critical_es": 0, "warning_es": 0, "mlag_critical": 0, "mlag_warning": 0}})
        self.logs(0)
        self.cables("Pass")

    def write(self, **domains):
        for domain, fields in domains.items():
            (self.results / "summary" / (domain + "-summary.json")).write_text(json.dumps(fields))

    def logs(self, critical):
        (self.results / "log_summary.json").write_text(json.dumps(
            {"totals": {"critical": critical, "error": 5, "warning": 9}}))

    def cables(self, *states):
        (self.web / "lldp_results.ini").write_text("Created on 2026-01-01 00-00-00\n" + "".join(
            LINK % (state, "None" if state == "No-Info" else "spine-01") for state in states))

    def hour(self):
        """The changes the model is told an hour later, or None: it was not asked."""
        self.now += 3600
        asked = len(self.asked)
        with mock.patch.object(self.ns["time"], "time", lambda: self.now):
            with self.assertRaises(SystemExit):
                self.ns["action_analyze"]()
        self.assertTrue(self.reply["persisted"])
        self.assertEqual(self.reply.get("reused", False), len(self.asked) == asked)
        if len(self.asked) == asked:
            return None
        told = self.asked[asked]
        for change in self.reply["changes"]:
            self.assertIn("  - " + change, told)
        return self.reply["changes"]

    def test_a_quiet_fabric_costs_one_request_in_six_hours(self):
        self.assertEqual([self.hour() for _ in range(8)],
                         [[], None, None, None, None, None, [], None])

    def test_every_problem_that_makes_no_event_is_a_change_when_it_comes_and_when_it_goes(self):
        quiet = {"hardware": {"critical": 0, "warning": 0}, "fabric-check": {"findings_total": 0},
                 "duplicate": {"confirmed_ip_active": 0, "confirmed_mac_total": 0},
                 "evpn-mh": {"critical_es": 0, "warning_es": 0, "mlag_critical": 0, "mlag_warning": 0},
                 "routes": {"route_drops_open": 0, "vrfs_disappeared_open": 0}}
        self.hour()
        for domain, field, name, before, after in (
                ("hardware", "critical", "Hardware, critical devices", 0, 1),
                ("hardware", "warning", "Hardware, devices with a warning", "none", "some"),
                ("fabric-check", "findings_total", "Fabric Check, findings", 0, 1),
                ("duplicate", "confirmed_ip_active", "Duplicate IP addresses", 0, 1),
                ("duplicate", "confirmed_mac_total", "Duplicate MAC addresses", 0, 1),
                ("evpn-mh", "critical_es", "EVPN Multihoming, critical segments", 0, 1),
                ("evpn-mh", "warning_es", "EVPN Multihoming, segments with a warning", "none", "some"),
                ("evpn-mh", "mlag_critical", "MLAG, broken pairs", 0, 1),
                ("evpn-mh", "mlag_warning", "MLAG, pairs with a warning", "none", "some"),
                ("routes", "route_drops_open", "Route losses that are not over", 0, 1),
                ("routes", "vrfs_disappeared_open", "Disappeared VRFs that are not back", 0, 1)):
            with self.subTest(domain=domain, field=field):
                self.write(**{domain: dict(quiet[domain], **{field: 1})})
                self.assertEqual(self.hour(), ["%s: %s -> %s" % (name, before, after)])
                self.assertIsNone(self.hour())
                self.write(**{domain: quiet[domain]})
                self.assertEqual(self.hour(), ["%s: %s -> %s" % (name, after, before)])

    def test_a_storm_that_comes_back_every_two_hours_is_paid_for_once(self):
        def storms(*hours):
            (self.results / "bgp_history.json").write_text(json.dumps({"current_bgp_stats": {"leaf-01": {"neighbors": []}}, "update_storms": {
                "leaf-01": [{"ts": begin + 3600 * hour - 60, "vrf": "default", "neighbor": "swp1", "above_quiet": 60, "severity": "warning"} for hour in hours]}}))
        begin = self.now
        storms()
        self.hour()
        seen = []
        for hour in range(2, 15):
            storms(*range(2, hour + 1, 2))
            seen.append(self.hour())
        # The quiet fabric above asks every six hours as well
        self.assertEqual(seen, [["BGP update storms: none -> some"], None, None, None, None, None, [], None, None, None, None, None, []])

    def test_a_shut_port_of_a_switch_that_one_scan_did_not_read_is_still_shut(self):
        def shut(*ports):
            (self.results / "open-port-shut.json").write_text(json.dumps({"hosts": {"leaf-01": dict(ports), "leaf-02": {}}}))
        port = {"severity": "critical", "text": "swp5 was shut by the switch: BPDU guard"}
        shut()
        self.hour()
        shut(("port swp5", {**port, "now": "critical"}))
        self.assertEqual(self.hour(), ["Ports that their switch has shut: 0 -> 1"])
        shut(("port swp5", {**port, "now": None, "absent": 0}))
        self.assertIsNone(self.hour())
        shut()
        self.assertEqual(self.hour(), ["Ports that their switch has shut: 1 -> 0"])

    def test_an_event_is_a_change_when_it_happens_not_when_it_is_a_day_old(self):
        events, times = [], {}
        self.ns["_build_timeline"] = lambda *_, **__: {
            "to": self.now, "coverage": [{"source": "bgp", "status": "partial"}], "events": [
                {"id": name, "ts": times.get(name, self.now), "source": "bgp", "earlier": name in times} for name in events]}
        self.hour()
        events += ["swp1 down", "swp2 down"]
        self.assertEqual(self.hour(), [])
        self.assertIsNone(self.hour())
        events.remove("swp1 down")
        self.assertIsNone(self.hour())
        events[:] = ["swp1 down again"]
        self.assertEqual(self.hour(), [])
        # The same drop, told by the Timeline page when the BGP history begins after it
        times["session 192.0.2.1 dropped"] = self.now - 8 * 3600
        events.append("session 192.0.2.1 dropped")
        self.assertIsNone(self.hour())
        # The history could not be read for three hours: what happened then is news
        status = ["invalid"]
        self.ns["_build_timeline"] = lambda *_, **__: {
            "to": self.now, "coverage": [{"source": "bgp", "status": status[0]}], "events": [
                {"id": name, "ts": self.now - 9000, "source": "bgp"} for name in events]}
        events[:] = []
        self.hour()
        status[0] = "ok"
        events.append("session 192.0.2.7 dropped")
        self.assertEqual(self.hour(), [])
        self.assertIsNone(self.hour())

    def test_what_the_last_timeline_had_no_room_for_is_no_news(self):
        events, coverage, cut = [], [{"source": "bgp", "status": "ok"}], [False]
        self.ns["_build_timeline"] = lambda *_, **__: {"to": self.now, "coverage": list(coverage), "truncated": cut[0], "events": list(events)}
        def event(name, hours, source="bgp", summary=""):
            events.append({"id": name, "ts": self.now + 3600 - 3600 * hours, "source": source, "device": "leaf-01", "subject": "x", "summary": summary})
        self.hour()
        event("written down late", 2)
        self.assertEqual(self.hour(), [])
        # The choice of what has room changes from hour to hour
        cut[0] = True
        self.assertIsNone(self.hour())
        event("had no room an hour ago", 5)
        self.assertIsNone(self.hour())
        event("new", 0)
        self.assertEqual(self.hour(), [])
        # A source that the version before the update did not read
        coverage.append({"source": "cables", "status": "ok"})
        event("swp1 goes to srv-02", 9, "cables")
        self.assertIsNone(self.hour())
        # The same line of a switch every hour
        coverage.append({"source": "log_critical", "status": "ok"})
        event("line 1", 0, "log_critical", "fan 3 failed at 10:00")
        self.assertEqual(self.hour(), [])
        event("line 2", 0, "log_critical", "fan 3 failed at 11:00")
        self.assertIsNone(self.hour())
        event("line 3", 0, "log_critical", "fan failed in PSU 2")
        self.assertEqual(self.hour(), [])

    def test_a_wrong_cable_and_a_critical_log_line_are_changes(self):
        self.cables("Pass", "Pass", "Pass")
        self.hour()
        self.cables("Pass", "Fail", "Pass")
        self.assertEqual(self.hour(), ["Cable Check, failed links: 0 -> 1"])
        self.cables("Fail", "Fail", "No-Info")
        self.assertEqual(self.hour(), ["Cable Check, failed links: 1 -> 2",
                                       "Cable Check, links without a neighbor: none -> some"])
        self.assertIsNone(self.hour())
        self.logs(3)
        self.assertEqual(self.hour(), ["Critical log messages: none -> some"])

    def test_what_comes_and_goes_all_day_on_a_large_fabric_is_no_change(self):
        self.write(hardware={"critical": 2, "warning": 7}, **{"evpn-mh": {"critical_es": 0, "warning_es": 4}})
        self.logs(120)
        self.cables("Pass", "No-Info")
        self.hour()
        self.write(hardware={"critical": 2, "warning": 9}, **{"evpn-mh": {"critical_es": 0, "warning_es": 3}})
        self.logs(133)
        self.cables("No-Info", "No-Info")
        self.assertIsNone(self.hour())
        self.write(hardware={"critical": 3, "warning": 9})
        self.assertEqual(self.hour(), ["Hardware, critical devices: 2 -> 3"])

    def test_the_first_run_after_an_update_has_nothing_to_compare_with(self):
        self.hour()
        snapshot = self.state / "analysis-snapshot.json"
        older = json.loads(snapshot.read_text())
        del older["problems"]
        snapshot.write_text(json.dumps(older))
        self.write(hardware={"critical": 1, "warning": 0})
        self.assertIsNone(self.hour())
        self.write(hardware={"critical": 0, "warning": 0})
        self.assertEqual(self.hour(), ["Hardware, critical devices: 1 -> 0"])

    def test_a_count_that_is_missing_once_is_compared_when_it_is_back(self):
        self.hour()
        (self.results / "summary" / "hardware-summary.json").unlink()
        (self.results / "summary" / "routes-summary.json").write_text("[]")
        (self.results / "log_summary.json").write_text('{"totals": null}')
        (self.web / "lldp_results.ini").unlink()
        self.assertIsNone(self.hour())
        self.write(hardware={"critical": 1, "warning": 0}, routes={"route_drops_open": 0})
        self.logs(0)
        self.cables("Pass")
        self.assertEqual(self.hour(), ["Hardware, critical devices: 0 -> 1"])


if __name__ == "__main__":
    unittest.main()
