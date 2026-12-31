#!/usr/bin/env python3
"""The clock of the NFA server was ahead and has been set back.

A server without NTP, or a virtual machine whose host hands out its local time
as UTC, runs hours ahead until somebody corrects it. Everything NFA wrote until
then is dated in the future. After the correction every scheduled run was
skipped as a duplicate, a device list saved before it made each analysis fail,
and the BGP and Routes reports were empty, all until that time had come.
"""

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import analysis_events  # noqa: E402
import collection_freshness  # noqa: E402
import generate_hardware_html  # noqa: E402
import process_bgp_data  # noqa: E402
import process_config_drift_data  # noqa: E402
import process_routes_data  # noqa: E402
from analysis_state import latest_event_id, past_events  # noqa: E402
from bgp_analyzer import BGPAnalyzer  # noqa: E402
from link_flap_analyzer import LinkFlapAnalyzer  # noqa: E402
from predictive_engine.features import NFASnapshotLoader  # noqa: E402

AHEAD = 3 * 3600
BGP_SUMMARY = """=== BGP NEIGHBOR STATUS ===
IPv4 Unicast Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
swp1            4      65002     100     100        0    0    0 01:02:03            5        5 leaf01

Total number of neighbors 1
"""


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


class InATemporaryFolder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = int(time.time())


class ScheduledRunTests(InATemporaryFolder):
    def run_scheduled(self, published):
        """bin/nfa as cron starts it, with a stand-in for every stage."""
        nfa, web, ran = self.root / "nfa", self.root / "www", self.root / "ran"
        (nfa / "monitor-results").mkdir(parents=True, exist_ok=True)
        web.mkdir(exist_ok=True)
        ran.write_text("", encoding="utf-8")

        def stub(path, body):
            path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IXUSR)

        stub(self.root / "nfa-config", f"echo 'NFA_DIR={nfa}'\necho 'WEB_ROOT={web}'\n"
             f"echo 'NFA_USER={os.environ.get('USER', 'nobody')}'\n")
        for stage in ("assets.sh", "check-lldp.sh", "monitor.sh", "fabric-scan.sh"):
            stub(nfa / stage, f'echo "{stage}" >> "{ran}"\n')
        (nfa / "check_alerts.py").write_text("", encoding="utf-8")
        manifest = nfa / "monitor-results" / ".nfa-current.json"
        manifest.write_text("{}", encoding="utf-8")
        os.utime(manifest, (published, published))
        completed = subprocess.run(
            ["bash", str(ROOT / "bin" / "nfa")], cwd=nfa, capture_output=True, text=True, timeout=60,
            env=dict(os.environ, NFA_CONFIG_HELPER=str(self.root / "nfa-config"),
                     NFA_MONITOR_LOCK_FILE=str(self.root / "lock"), NFA_MONITOR_LOCK_WAIT_SECONDS="5",
                     NFA_AI_ANALYZER=str(self.root / "missing-analyzer")))
        return completed, ran.read_text(encoding="utf-8").split()

    def test_a_result_from_the_future_does_not_stop_the_schedule(self):
        completed, ran = self.run_scheduled(time.time() + AHEAD)
        self.assertNotIn("skipping duplicate", completed.stderr)
        self.assertIn("monitor.sh", ran)

    def test_a_run_that_ended_while_this_one_waited_is_still_not_repeated(self):
        source = (ROOT / "bin" / "nfa").read_text(encoding="utf-8")
        rule = re.search(r"\(\( (CURRENT_MANIFEST_MTIME >= .*?) \)\); then", source, re.S).group(1)
        for published, skipped in ((1000, True), (1009, True), (1010, True), (999, False), (1011, False)):
            with self.subTest(published=published):
                answer = subprocess.run(
                    ["bash", "-c", "date() { echo 1010; }; LOCK_REQUESTED_AT=1000; "
                     f"CURRENT_MANIFEST_MTIME={published}; (( {rule} ))"], timeout=10)
                self.assertEqual(answer.returncode == 0, skipped)


class DeviceListTests(InATemporaryFolder):
    def statuses(self, *, collected, saved):
        (self.root / "devices.yaml").write_text(
            "devices:\n  192.0.2.1: leaf-01\n", encoding="utf-8")
        assets = self.root / "assets.ini"
        created = datetime.fromtimestamp(collected).strftime("%Y-%m-%d %H-%M-%S")
        assets.write_text(
            f"Created on {created}\n\nDEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME STATUS LAST-SEEN\n"
            "leaf-01 192.0.2.1 02:00:00:00:00:01 X SN5600 5.13 1day OK Never\n", encoding="utf-8")
        os.utime(assets, (collected, collected))
        os.utime(self.root / "devices.yaml", (saved, saved))
        with mock.patch.dict(os.environ, {"NFA_ASSETS_FILE": str(assets)}):
            os.environ.pop("NFA_DEVICES_FILE", None)
            return dict(collection_freshness.read_asset_snapshot()[0])

    def test_a_list_saved_in_the_future_does_not_stop_the_analysis(self):
        self.assertEqual(self.statuses(collected=self.now, saved=self.now + AHEAD), {"leaf-01": "OK"})

    def test_a_list_saved_after_the_collection_still_does(self):
        self.assertEqual(self.statuses(collected=self.now - 600, saved=self.now - 300), {})
        self.assertEqual(self.statuses(collected=self.now - 600, saved=self.now - 900), {"leaf-01": "OK"})


class ReportTests(InATemporaryFolder):
    def bgp(self, at, captured=None):
        raw = self.root / "monitor-results" / "bgp-data" / "leaf-01_bgp.txt"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(BGP_SUMMARY + f"# {at}\n", encoding="utf-8")
        os.utime(raw, (captured or at, captured or at))
        with mock.patch("time.time", return_value=float(at)):
            analyzer = process_bgp_data.process_bgp_data_files(str(raw.parent))
        return analyzer.current_bgp_stats["leaf-01"]

    def test_bgp_is_measured_again_at_once(self):
        self.assertEqual(self.bgp(self.now + AHEAD)["data_status"], "current")
        self.assertEqual(self.bgp(self.now)["data_status"], "current")
        # An older file than the last one is still refused.
        self.assertEqual(self.bgp(self.now + 60, captured=self.now - 60)["collection_error"],
                         "collection_out_of_order")

    def routes(self, at, count=1):
        tables = self.root / "monitor-results" / "fabric-tables"
        tables.mkdir(parents=True, exist_ok=True)
        (tables / "leaf-01.json").write_text(json.dumps({
            "arp": [], "routes": {"default": [{"prefix": f"10.0.{n}.0/24", "protocol": "bgp"} for n in range(count)]},
            "_collection": {"status": "current", "error": None, "last_success": iso(at)}}), encoding="utf-8")
        (tables / "summary.json").write_text(json.dumps({"timestamp": iso(at)}), encoding="utf-8")
        analyzer = process_routes_data.RoutesAnalyzer(str(self.root / "monitor-results"), now=at)
        analyzer.managed_devices = ["leaf-01"]
        analyzer.analyze()
        analyzer.save_state()
        analyzer.export_html(str(self.root / "monitor-results/routes-analysis.html"))
        summary = json.loads((self.root / "monitor-results/summary/routes-summary.json").read_text(encoding="utf-8"))
        return analyzer.collection_status(), analyzer.new_events, summary["latest_event_id"]

    def test_routes_are_measured_again_at_once(self):
        """Every five minutes a sample was dated within the next five minutes: they were old for three hours."""
        for minute in range(-200, 0, 5):
            self.assertEqual(self.routes(self.now + AHEAD + minute * 60)[0], "current")
        for minute in range(0, 200, 5):
            with self.subTest(minute=minute):
                self.assertEqual(self.routes(self.now + minute * 60)[0], "current")

    def test_a_loss_of_routes_is_not_reported_again(self):
        ahead = self.now + AHEAD
        self.assertEqual(self.routes(ahead - 1800, 100)[1:], (0, ""))
        found, known = self.routes(ahead - 1200, 50)[1:]
        self.assertEqual((found, bool(known)), (1, True))
        self.assertEqual(self.routes(ahead - 600, 50)[1:], (0, known))
        # Neither as a new event nor, dated otherwise, as a new one for the alerts.
        self.assertEqual(self.routes(self.now + 1, 50)[1:], (0, known))
        self.assertEqual(self.routes(self.now + 600, 50)[1:], (0, known))
        shown = json.loads((self.root / "monitor-results/events/routes.json").read_text(encoding="utf-8"))["events"]
        self.assertEqual(len(shown), 1, "listed at two times on the Timeline")
        self.assertLessEqual(shown[0]["ts"], self.now)


class EventsAndSamplesTests(InATemporaryFolder):
    """What happened two hours before the clock was set back happened two hours ago."""

    HAPPENED = AHEAD - 7200

    def test_events_of_routes_and_configurations(self):
        for module, name, path in (
                (process_routes_data, "RoutesAnalyzer", process_routes_data.EVENTS_FILE),
                (process_config_drift_data, "ConfigDriftAnalyzer", process_config_drift_data.HISTORY_FILE)):
            with self.subTest(analyzer=name):
                for written, happened in ((self.now + AHEAD, self.now - 7200), (None, self.now), (self.now, self.now)):
                    (self.root / path).write_text(json.dumps({"last_update": written, "events": [
                        {"ts": self.now - 50, "host": "a"},
                        {"ts": self.now + self.HAPPENED, "host": "b"}]}), encoding="utf-8")
                    analyzer = getattr(module, name)(str(self.root), now=self.now)
                    self.assertEqual([event["ts"] for event in analyzer.events], [self.now - 50, happened])

    def test_a_known_event_stays_known(self):
        """The alert step sends a message for an event whose name it has not seen."""
        for ts, sequence in ((self.now + self.HAPPENED, 0), (self.now + self.HAPPENED, 7), (self.now - 50, 0)):
            with self.subTest(ts=ts - self.now, sequence=sequence):
                event = {"ts": ts, "host": "leaf-01", "sequence": sequence}
                known = latest_event_id([event], ts + 60)
                past_events([event], self.now, self.now + AHEAD)
                self.assertEqual(known, latest_event_id([event], self.now))
                past_events([event], self.now - 600, self.now)      # set back once more
                self.assertEqual(known, latest_event_id([event], self.now))

    def test_the_timeline_lists_an_event_once(self):
        event = {"ts": self.now + self.HAPPENED, "device": "leaf-01", "kind": "config-changed"}
        self.assertTrue(analysis_events.publish_events(self.root, "config-drift", [event], now=self.now + AHEAD))
        past_events([event], self.now, self.now + AHEAD)
        self.assertTrue(analysis_events.publish_events(self.root, "config-drift", [event], now=self.now))
        shown = json.loads((self.root / "events/config-drift.json").read_text(encoding="utf-8"))["events"]
        self.assertEqual([found["ts"] for found in shown], [self.now - 7200])

    def test_reports_that_publish_all_their_events_again_say_when(self):
        """Both files have to be moved by the same time."""
        for module, domain in ((process_routes_data, "routes"), (process_config_drift_data, "config-drift")):
            with self.subTest(domain=domain):
                source = Path(module.__file__).read_text(encoding="utf-8")
                call = source[source.index(f'publish_events(self.result_dir, "{domain}", ['):]
                self.assertIn("], now=self.now)", call[:1500])

    def test_flaps_of_a_port(self):
        ahead = self.now + self.HAPPENED
        (self.root / "flap_history.json").write_text(json.dumps({
            "last_update": self.now + AHEAD + 0.5, "flapping_hist": {"leaf-01:swp1": [
                [self.now - 600, 10, 1, self.now - 1200, 600], [ahead, 20, 5, ahead - 600, 600]]}}), encoding="utf-8")
        with mock.patch("time.time", return_value=float(self.now)):
            history = list(LinkFlapAnalyzer(str(self.root)).flapping_hist["leaf-01:swp1"])
        self.assertEqual(history[0], [self.now - 600, 10, 1, self.now - 1200, 600])
        self.assertEqual(history[1], [self.now - 7200.5, 20, 5, self.now - 7800.5, 600])

    def test_flaps_of_a_bgp_session(self):
        (self.root / "bgp_history.json").write_text(json.dumps({
            "last_update": self.now + AHEAD + 0.5, "flap_events": {"leaf-01": [
                {"ts": self.now + self.HAPPENED, "vrf": "default", "neighbor": "swp1", "count": 5}]},
        }), encoding="utf-8")
        with mock.patch("time.time", return_value=float(self.now)):
            analyzer = BGPAnalyzer(str(self.root))
            self.assertEqual(analyzer.neighbor_flap_stats("leaf-01", "default", "swp1", window_seconds=3600)[0], 0)
            self.assertEqual(analyzer.neighbor_flap_stats("leaf-01", "default", "swp1")[0], 5)

    def test_restarts_of_a_switch(self):
        state = self.root / "watchdog.json"
        state.write_text(json.dumps({"last_update": self.now + AHEAD, "hosts": {"leaf-01": {
            "wall_ts": self.now + AHEAD, "uptime_seconds": 100,
            "events": [{"ts": self.now + self.HAPPENED, "kind": "reboot", "uptime_seconds": 100}]}}}), encoding="utf-8")
        hosts, events = generate_hardware_html.update_system_watchdog(
            {"leaf-01": ({"uptime_seconds": 700.0, "services": None}, self.now)}, ["leaf-01"],
            state_path=str(state), now=self.now)
        self.assertEqual(events, [])
        self.assertEqual(hosts["leaf-01"]["events"][0]["ts"], self.now - 7200)

    def test_restarts_of_a_switch_that_did_not_answer_at_that_moment(self):
        """The others were collected already with the right clock."""
        state = self.root / "watchdog.json"
        state.write_text(json.dumps({"last_update": self.now - 600, "hosts": {"leaf-01": {
            "sample_ts": self.now + AHEAD, "wall_ts": self.now + AHEAD, "uptime_seconds": 7300,
            "events": [{"ts": self.now + self.HAPPENED, "kind": "reboot", "uptime_seconds": 100}]}}}), encoding="utf-8")
        hosts, events = generate_hardware_html.update_system_watchdog(
            {"leaf-01": ({"uptime_seconds": 8500.0, "services": None}, self.now)}, ["leaf-01"],
            state_path=str(state), now=self.now)
        self.assertEqual(events, [])
        self.assertEqual(hosts["leaf-01"]["events"][0]["ts"], self.now - 7200)

    def test_the_prediction_reads_no_sample_from_the_future(self):
        """The newest sample of a port says what is recent."""
        samples = {"leaf-01:swp1": [{"timestamp": self.now + offset} for offset in (-600, AHEAD, 200, 0)]}
        for path, field in (("ber-history/leaf-01.json", "history"), ("optical-history/leaf-01.json", "history"),
                            ("hardware_history.json", "hardware_history"), ("bgp_history.json", "bgp_history")):
            path = self.root / path
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps({field: samples if field == "history" else {
                "leaf-01": samples["leaf-01:swp1"]}}), encoding="utf-8")
        snapshot = NFASnapshotLoader().load(self.root, now=self.now)
        for name, series in (("ports", snapshot.physical), ("switches", snapshot.hardware_control)):
            with self.subTest(series=name):
                (found,) = series.values()
                self.assertEqual([sample.timestamp for sample in found], [self.now - 600, self.now])

    def test_the_prediction_does_not_take_a_report_from_the_future_for_the_present(self):
        (self.root / "summary").mkdir()
        (self.root / "summary/predictive-summary.json").write_text(json.dumps(
            {"generated_at": self.now + AHEAD}), encoding="utf-8")
        self.assertLessEqual(NFASnapshotLoader()._infer_snapshot_now(self.root), time.time())


class WaitingStepsTests(InATemporaryFolder):
    def test_the_discovery_of_the_schedule_is_due(self):
        source = (ROOT / "html" / "provision-api.sh").read_text(encoding="utf-8")
        function = re.search(r"^def run_discovery_schedule\(\):\n.*?(?=^def )", source, re.S | re.M).group(0)
        for last, due in ((self.now + AHEAD, True), (self.now - 60, False), (self.now - 600, True)):
            with self.subTest(last=last - self.now):
                cache, started = self.root / "cache.json", []
                cache.write_text(json.dumps({"timestamp": last}), encoding="utf-8")
                api = {"time": time, "json": json, "DISCOVERY_CACHE_FILE": str(cache),
                       "read_nfa_conf_key": lambda key, default="": "300",
                       "list_discovery_jobs": lambda unfinished_only: [],
                       "discovery_range_available": lambda: True,
                       "start_discovery_job": lambda *args: started.append(args)}
                exec(function, api)
                api["run_discovery_schedule"]()
                self.assertEqual(bool(started), due)

    def test_the_reading_of_the_transceivers_is_not_held_back(self):
        source = (SCRIPT_DIR / "collect-transceiver-fw.sh").read_text(encoding="utf-8")
        gate = re.search(r'^if \[ "\$TRANSCEIVER_FW_MIN_INTERVAL" -gt 0 \].*?^fi$', source, re.S | re.M).group(0)
        for last, blocked in ((self.now + AHEAD, False), (self.now - 60, True), (self.now, True), (self.now - 600, False)):
            with self.subTest(last=last - self.now):
                answer = subprocess.run(
                    ["bash", "-c", f"TRANSCEIVER_FW_MIN_INTERVAL=300; now={self.now}; last_run={last}\n{gate}"],
                    capture_output=True, text=True, timeout=10)
                self.assertEqual(answer.returncode, int(blocked), answer.stderr)


if __name__ == "__main__":
    unittest.main()
