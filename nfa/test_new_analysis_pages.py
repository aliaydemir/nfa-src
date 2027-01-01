#!/usr/bin/env python3
"""Tests for the config-drift / routes / fabric-check analyzers and their
pipeline, trigger, menu, dashboard and nginx wiring."""

from datetime import datetime, timezone
import errno
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "nfa"))

import export_artifacts
import process_config_drift_data as config_drift
import process_fabric_check_data as fabric_check
import process_routes_data as routes


def failed_write(module, target):
    write = module._atomic_write

    def replace(path, text):
        if str(path).endswith(target):
            raise OSError(errno.ENOSPC, target)
        return write(path, text)

    return patch.object(module, "_atomic_write", replace)


def fail_reads(suffix, times):
    remaining = times

    def try_open(path, mode="r", *args, **kwargs):
        nonlocal remaining
        if remaining and "r" in mode and str(path).endswith(suffix):
            remaining -= 1
            raise OSError(errno.EIO, "simulated read failure")
        return open(path, mode, *args, **kwargs)

    return patch("analysis_state.open", try_open, create=True)


def _load_lldp_validate():
    spec = importlib.util.spec_from_file_location(
        "lldp_validate_under_test", ROOT / "nfa/lldp-validate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ExportSchemaTests(unittest.TestCase):
    def test_new_domains_registered(self):
        for domain in ("config-drift", "routes", "fabric-check"):
            self.assertIn(domain, export_artifacts.EXPORT_SCHEMAS)
        self.assertEqual(
            export_artifacts.EXPORT_SCHEMAS["fabric-check"][0], "check")
        self.assertIn("routes_delta", export_artifacts.EXPORT_SCHEMAS["routes"])
        self.assertIn(
            "lines_added", export_artifacts.EXPORT_SCHEMAS["config-drift"])


class ConfigDriftAnalyzerTests(unittest.TestCase):
    def test_interrupted_checkpoint_reuses_the_original_diff(self):
        for target in ("config_drift_history.json", "config_drift_state.json"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as tmp:
                config = Path(tmp) / "configs/Leaf1.txt"
                config.parent.mkdir()
                config.write_text("nv set interface swp1 link mtu 9216\n")
                self._run(tmp, 1000)
                config.write_text("nv set interface swp1 link mtu 1500\n")
                with failed_write(config_drift, target), self.assertRaises(OSError):
                    self._run(tmp, 1010)
                result = self._run(tmp, 1020)
                self.assertEqual([(e["added"], e["removed"]) for e in result.events], [(1, 1)])
                self.assertIn("9216", str(result.events[0]["diff"]))

    def test_unavailable_baseline_and_clock_correction(self):
        with tempfile.TemporaryDirectory() as tmp:
            configs = Path(tmp) / "configs"
            configs.mkdir()
            for host in ("Leaf1", "Leaf2"):
                (configs / (host + ".txt")).write_text("before\n")
            first = self._run(tmp, 1000)
            Path(first._baseline_path("Leaf1")).unlink()
            (configs / "Leaf1.txt").write_text("after\n")
            first_change = self._run(tmp, 2000)
            self.assertIsNone(first_change.events[0]["added"])
            self.assertIn("unavailable", first_change.events[0]["summary"])
            summary = Path(tmp) / "monitor-results/summary/config-drift-summary.json"
            def batch():
                return json.loads(summary.read_text())["latest_event_id"]
            original = batch()
            (configs / "Leaf2.txt").write_text("after\n")
            self._run(tmp, 1400)
            corrected = batch()
            self.assertNotEqual(original, corrected)
            self._run(tmp, 3000)
            self.assertEqual(batch(), corrected)

    def test_read_errors_preserve_drift_history_and_baselines(self):
        for name in ("config_drift_state.json", "config_drift_history.json"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                config = Path(tmp) / "configs/Leaf1.txt"
                config.parent.mkdir()
                for n, mtu in enumerate((9216, 1500)):
                    config.write_text(f"nv set interface swp1 link mtu {mtu}\n")
                    self._run(tmp, 1000 + n)
                config.write_text("nv set interface swp1 link mtu 9000\n")
                with fail_reads(name, 2), self.assertRaises(OSError):
                    self._run(tmp, 1002)
                with fail_reads(name, 1):
                    result = self._run(tmp, 1003)
                self.assertEqual((len(result.events), result.new_events), (2, 1))

    def test_a_changed_value_is_told_before_and_after(self):
        """"- ar.rep = 0": the line that went, and not a word of what it is now."""
        mtu, peer = "nv set interface swp1 link mtu ", "nv set vrf default router bgp neighbor 192.0.2.1 "
        for before, after, told, public in (
            ([mtu + "9216"], [mtu + "9000"], mtu + "9216 \u2192 9000", None),
            (["ar.rep = 0"], ["ar.rep = 100"], "ar.rep = 0 \u2192 100", "[a line of a snippet or a message]"),
            (["rate=0"], ["rate=1"], "rate=0 \u2192 1", "[a line of a snippet or a message]"),
            # Not the line that happens to come first, but the same one
            ([mtu + "9216"], ["nv set interface swp1 link fec rs", mtu + "9000"], mtu + "9216 \u2192 9000", None),
            # What only came or went, and two lines that have nothing in common
            ([mtu + "9216", "x"], ["x"], "- " + mtu + "9216", None),
            (["x"], [mtu + "9216", "x"], "+ " + mtu + "9216", None),
            ([mtu + "9216"], ["nv set interface swp2 link state down"], "- " + mtu + "9216", None),
            ([peer + "password 'Example-1'"], [peer + "password 'Example-2'"], peer + "password [hidden] (changed)", peer + "password [hidden]"),
            # A change elsewhere is another one
            ([mtu + "9216", *"abcdefgh"], [*"abcdefgh", mtu + "9000"], "- " + mtu + "9216", None),
        ):
            with self.subTest(told=told):
                summary = config_drift._first_change_summary(config_drift._diff_stats(before, after)[2])
                self.assertEqual((summary, config_drift._public(summary)), (told, public or told))
        long = config_drift._first_change_summary(["-" + "a " * 100 + "1", "+" + "a " * 100 + "2"])
        self.assertTrue(len(long) == 160 and long.endswith("1 \u2192 2"))
        for text in (config_drift.CHANGED, config_drift.NO_BASELINE, ""):
            self.assertEqual(config_drift._public(text), text)

    def test_the_export_shows_no_secret(self):
        """It can be read without a login, and the first changed line stood in it as it is in the configuration."""
        snmp, bgp = "nv set system snmp-server ", "nv set vrf default router bgp neighbor 192.0.2.1 "
        for line, shown in (
            (snmp + "readonly-community Example-1 access any", snmp + "readonly-community [hidden]"),
            (snmp + "readonly-community-v6 Example-1 access any", snmp + "readonly-community-v6 [hidden]"),
            (snmp + "trap-destination 192.0.2.9 community-password Example-1 version 2c", snmp + "trap-destination 192.0.2.9 community-password [hidden]"),
            (snmp + "username ops auth-sha Example-1 encrypt-aes Example-2", snmp + "username ops auth-sha [hidden]"),
            (snmp + "username ops auth-md5 Example-1", snmp + "username ops auth-md5 [hidden]"),
            (bgp + "password 'Example 1'", bgp + "password [hidden]"),
            ("nv set system aaa user ops hashed-password '$6$Example'", "nv set system aaa user ops hashed-password [hidden]"),
            ("nv set system aaa radius server 192.0.2.3 secret Example-1", "nv set system aaa radius server 192.0.2.3 secret [hidden]"),
            ("nv set system dot1x radius server 192.0.2.3 shared-secret Example-1", "nv set system dot1x radius server 192.0.2.3 shared-secret [hidden]"),
            ("nv set interface swp1 router ospf authentication md5-key Example-1", "nv set interface swp1 router ospf authentication md5-key [hidden]"),
            ("nv set system ntp key 5 value Example-1", "nv set system ntp key 5 value [hidden]"),
            (bgp + "description http://ops:Example-1@192.0.2.5/x", bgp + "description http://[hidden]@192.0.2.5/x"),
            (bgp + "description http://192.0.2.5/x?token=Example-1", bgp + "description http://192.0.2.5/x?[hidden]"),
            # Longer than the summary: it is cut, and the password stands at the end
            (bgp + "description " + "x" * 60 + " http://ops:Example-1" + "x" * 30 + "@192.0.2.5", bgp + "description " + "x" * 60 + " http://[hidden]@192.0.2.5"),
            # A snippet is the file of another program, and each of its lines stands alone in the configuration
            ("nv set system config snippet snmpd content 'rocommunity Example-1", "nv set system config snippet snmpd [hidden]"),
            *((line, "[a line of a snippet or a message]") for line in (
                "rocommunity Example-1 default", "createUser ops SHA Example-1 AES Example-2", "trap2sink 192.0.2.9 Example-1", "secret=Example-1",
                " ip ospf message-digest-key 1 md5 Example-1", "# Example-1", "nvram Example-1")),
            # And what is none
            ("nv set system security password-hardening state enabled",) * 2,
            ("nv set router policy community-list CL rule 10 community 65000:100",) * 2,
            (bgp + "address-family ipv4-unicast community-advertise large on",) * 2,
            ("nv set interface swp1 router ospf authentication message-digest-key 1",) * 2,
        ):
            with self.subTest(line), tempfile.TemporaryDirectory() as tmp:
                config = Path(tmp) / "configs/Leaf1.txt"
                config.parent.mkdir()
                config.write_text("nv set system\n")
                self._run(tmp, 1000)
                config.write_text("nv set system\n" + line + "\n")
                result = self._run(tmp, 1010)
                self.assertEqual([row["summary"] for row in result.export_rows()], ["+ " + shown])
                self.assertIn(line.split()[0], result.events[0]["summary"])        # for those who can read the configuration
                export = Path(tmp) / "monitor-results/export"
                for name in ("config-drift.json", "config-drift.csv"):
                    self.assertEqual("Example" in (export / name).read_text(), False)
                # An event that an older version has kept, which cut it first
                result.events[0]["summary"] = ("+ " + line)[:160]
                kept = result.export_rows()[0]["summary"]
                self.assertEqual("Example" in kept, False)
                self.assertEqual(len(line) > 150 or kept == "+ " + shown, True, kept)

    def test_the_header_names_the_newest_collection(self):
        # "0 changed (24h)" with every scan says nothing about what was changed
        # after the configurations were collected.
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "monitor-results/config-drift-analysis.html"
            self._run(tmp, 2_000_000_000)
            header = r'Last Updated: <nfa-time at="2000000000">[^<]*</nfa-time>'
            self.assertRegex(page.read_text(), header + "</div>")
            configs = Path(tmp) / "configs"
            configs.mkdir()
            for host, collected in (("Leaf1", 1_990_000_000), ("Leaf2", 1_999_970_000)):
                (configs / (host + ".txt")).write_text("nv set system\n")
                os.utime(configs / (host + ".txt"), (collected, collected))
            self._run(tmp, 2_000_000_000)
            self.assertRegex(page.read_text(), header + r' &middot; configs: <nfa-time at="1999970000">')

    def test_nothing_has_changed_only_where_something_was_collected(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "monitor-results/config-drift-analysis.html"
            self._run(tmp, 1000)
            self.assertIn("no configuration has been collected yet.</td>", page.read_text())
            (Path(tmp) / "configs").mkdir()
            (Path(tmp) / "configs/Leaf1.txt").write_text("nv set system\n")
            self._run(tmp, 1010)
            self.assertIn("no configuration has changed since the baseline was established.</td>", page.read_text())

    def _analyzer(self, tmp, now):
        analyzer = config_drift.ConfigDriftAnalyzer(
            os.path.join(tmp, "monitor-results"),
            configs_dir=os.path.join(tmp, "configs"), now=now)
        analyzer.managed_devices = ["Leaf1", "Leaf2"]
        return analyzer

    def _run(self, tmp, now):
        analyzer = self._analyzer(tmp, now)
        analyzer.analyze()
        analyzer.export_html(
            os.path.join(tmp, "monitor-results",
                         "config-drift-analysis.html"))
        analyzer.save_state()
        return analyzer

    def test_baseline_then_drift_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            configs = Path(tmp) / "configs"
            configs.mkdir()
            (configs / "Leaf1.txt").write_text(
                "nv set interface swp1 link mtu 9216\n")
            (configs / "Leaf2.txt").write_text(
                "nv set system hostname Leaf2\n")

            first = self._run(tmp, now=1_000_000_000)
            counts = first.summary_counts()
            self.assertEqual(counts["baselines_created"], 2)
            self.assertEqual(counts["new_events"], 0)
            self.assertEqual(first.collection_status(), "current")

            (configs / "Leaf1.txt").write_text(
                "nv set interface swp1 link mtu 9000\n")
            second = self._run(tmp, now=1_000_000_600)
            counts = second.summary_counts()
            self.assertEqual(counts["new_events"], 1)
            self.assertEqual(counts["changed_24h"], 1)

            history = json.loads(
                (Path(tmp) / "monitor-results" /
                 "config_drift_history.json").read_text())
            event = history["events"][0]
            self.assertEqual(event["host"], "Leaf1")
            self.assertEqual(event["type"], "modified")
            self.assertEqual((event["added"], event["removed"]), (1, 1))
            sidecar = json.loads(
                (Path(tmp) / "monitor-results" / "events" /
                 "config-drift.json").read_text())
            self.assertEqual(sidecar["events"][0]["kind"], "config-modified")

            page = (Path(tmp) / "monitor-results" /
                    "config-drift-analysis.html").read_text()
            self.assertIn('data-analysis-summary="config-drift"', page)
            self.assertIn("table-filter.js?v=", page)
            self.assertIn("analysis-guard.js?v=", page)
            export = json.loads(
                (Path(tmp) / "monitor-results" / "export" /
                 "config-drift.json").read_text())
            self.assertEqual(export["domain"], "config-drift")
            self.assertEqual(export["row_count"], 1)

    def test_the_timeline_says_between_which_collections_it_changed(self):
        """Collected twice a day, a change of 02:00 stood at 12:03, after the fault that it had caused."""
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "configs/Leaf1.txt"
            config.parent.mkdir()
            for text, at in (("a\n", 1_000_000_000), ("a\n", 1_000_043_200), ("b\n", 1_000_086_400)):
                config.write_text(text)
                os.utime(config, (at, at))
                self._run(tmp, now=at + 60)
            (event,) = json.loads((Path(tmp) / "monitor-results/events/config-drift.json").read_text())["events"]
            first, second = (time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) for at in (1_000_043_200, 1_000_086_400))
            self.assertTrue(event["detail"].startswith("+1/\u22121 lines"), event["detail"])
            self.assertTrue(event["detail"].endswith(f" (changed between the collections of {first} and {second}, server time)"), event["detail"])

    def test_a_configuration_that_is_no_longer_collected(self):
        """NVUE of one switch had been dead for twenty days, and its configuration was "current"."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "configs").mkdir()
            for host, at in (("Leaf1", 1_000_000_000 - 20 * 86400), ("Leaf2", 1_000_000_000)):
                (Path(tmp) / f"configs/{host}.txt").write_text("nv set system hostname X\n")
                os.utime(Path(tmp) / f"configs/{host}.txt", (at, at))
            self._run(tmp, now=1_000_000_600)
            page = (Path(tmp) / "monitor-results/config-drift-analysis.html").read_text()
            badges = dict(re.findall(r"<td>(Leaf\d)</td><td><span class='badge[^>]*>([^<]*)<", page))
            self.assertEqual(badges, {"Leaf1": "not read", "Leaf2": "current"})
            self.assertNotIn("No configuration has been collected since", page)
            # Nobody collects any more: all of them were "current", and "0 changed" for nine days
            self._run(tmp, now=1_000_000_600 + 9 * 86400)
            self.assertIn("No configuration has been collected since", (Path(tmp) / "monitor-results/config-drift-analysis.html").read_text())

    def test_missing_configs_dir_still_produces_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            analyzer = self._run(tmp, now=1_000_000_000)
            self.assertEqual(analyzer.collection_status(), "unavailable")
            result_dir = Path(tmp) / "monitor-results"
            for relative in ("config-drift-analysis.html",
                             "config_drift_history.json",
                             "summary/config-drift-summary.json",
                             "export/config-drift.json",
                             "export/config-drift.csv"):
                self.assertTrue((result_dir / relative).is_file(), relative)
            self.assertTrue((result_dir / "config-drift-data").is_dir())

    def test_unreachable_device_creates_no_false_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            configs = Path(tmp) / "configs"
            configs.mkdir()
            (configs / "Leaf1.txt").write_text("nv set system hostname X\n")
            self._run(tmp, now=1_000_000_000)
            # Same content on the next run: no event.
            second = self._run(tmp, now=1_000_000_600)
            self.assertEqual(second.summary_counts()["new_events"], 0)


class CardFilterTests(unittest.TestCase):
    def test_a_card_shows_the_rows_of_all_devices(self):
        """The search box went on naming ns-leaf-02, above the events of every device."""
        for name in ("process_config_drift_data.py", "process_routes_data.py", "process_fabric_check_data.py", "duplicate_analyzer.py"):
            with self.subTest(name):
                self.assertRegex((ROOT / "nfa" / name).read_text(), r"function cardFilter\(kind, card\)\{\n  showAll(Rows|Dup)\(\);")


class RoutesAnalyzerTests(unittest.TestCase):
    def test_route_correction_replaces_the_point_and_event_without_replaying_a_drop(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._snapshot(tmp, "Leaf1", 100, epoch=1000)
            self._run(tmp, 1000)
            self._snapshot(tmp, "Leaf1", 100, epoch=1200)
            self._run(tmp, 1200)
            self._snapshot(tmp, "Leaf1", 15, epoch=1200)
            corrected = self._run(tmp, 1201)
            self.assertEqual(corrected.rows[0]["delta"], -85)
            self.assertEqual(corrected.new_events, 1)
            shard = Path(tmp) / "monitor-results/routes-history/Leaf1.json"
            self.assertEqual([p["vrfs"]["default"]["total"]
                              for p in json.loads(shard.read_text())["history"]], [100, 15])
            self._snapshot(tmp, "Leaf1", 17, epoch=1200)
            again = self._run(tmp, 1202)
            self.assertEqual([(e["ts"], e["prev"], e["current"]) for e in again.events],
                             [(1201, 100, 17)])
            self.assertEqual(again.new_events, 0)
            self._snapshot(tmp, "Leaf1", 100, epoch=1100)
            previous = shard.read_bytes()
            stale = self._run(tmp, 1250)
            self.assertEqual(stale.device_status["Leaf1"], "stale")
            self.assertEqual(stale.rows[0]["severity"], "warning")
            self.assertEqual(shard.read_bytes(), previous)
            self._snapshot(tmp, "Leaf1", 100, epoch=1200)
            self.assertFalse(self._run(tmp, 1260).events)

    def test_route_drop_survives_failed_publication(self):
        for name in ("routes_events.json", "routes-analysis.html", "routes-history/Leaf1.json"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                self._snapshot(tmp, "Leaf1", 100, epoch=1000)
                self._run(tmp, 1000)
                self._snapshot(tmp, "Leaf1", 12, epoch=1100)
                with failed_write(routes, name), self.assertRaises(OSError):
                    self._run(tmp, 1100)
                result = self._run(tmp, 1200)
                self.assertEqual([(e["prev"], e["current"]) for e in result.events], [(100, 12)])

    def test_address_change_and_malformed_snapshot_cannot_report_vrf_loss(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._snapshot(tmp, "Leaf1", 100, epoch=1000)
            path = Path(tmp) / "monitor-results/fabric-tables/Leaf1.json"
            def save(address, entries):
                data = json.loads(path.read_text())
                data["_collection"]["address"] = address
                data["routes"] = entries
                path.write_text(json.dumps(data))
            save("192.0.2.1", json.loads(path.read_text())["routes"])
            self._run(tmp, 1000)
            for entries in (None, {"default": None}, {"default": [None]}):
                self._snapshot(tmp, "Leaf1", 12, epoch=1100)
                save("192.0.2.1", entries)
                analyzer = self._run(tmp, 1100)
                self.assertEqual(analyzer.device_status["Leaf1"], "stale")
                self.assertFalse(analyzer.events)
            self._snapshot(tmp, "Leaf1", 12, epoch=1200)
            save("192.0.2.2", json.loads(path.read_text())["routes"])
            self.assertFalse(self._run(tmp, 1200).events)

    def test_history_of_a_release_without_addresses_is_kept(self):
        # 0.1.54 recorded no address. The first scan after the upgrade threw
        # its history away, and a loss of routes in between was not seen.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "monitor-results/fabric-tables/Leaf1.json"
            shard = Path(tmp) / "monitor-results/routes-history/Leaf1.json"

            def scan(count, epoch, address):
                self._snapshot(tmp, "Leaf1", count, epoch=epoch)
                data = json.loads(path.read_text())
                data["_collection"]["address"] = address
                path.write_text(json.dumps(data))
                return self._run(tmp, epoch)

            for epoch in (1000, 1300):
                scan(100, epoch, None)
            history = json.loads(shard.read_text())
            for sample in history["history"]:
                sample.pop("address")
            shard.write_text(json.dumps(history))

            after = scan(12, 1600, "192.0.2.1")
            self.assertEqual([(e["kind"], e["prev"], e["current"]) for e in after.events],
                             [("route-drop", 100, 12)])
            self.assertEqual([p["timestamp"] for p in json.loads(shard.read_text())["history"]],
                             [1000, 1300, 1600])
            # The report of the same scan, built again, still shows the drop.
            again = self._run(tmp, 1601)
            self.assertEqual((again.rows[0]["delta"], again.rows[0]["severity"]), (-88, "critical"))
            # From here on the address is known, and a move starts over.
            moved = scan(3, 1900, "192.0.2.9")
            self.assertEqual(len(moved.events), 1)
            self.assertEqual([p["timestamp"] for p in json.loads(shard.read_text())["history"]], [1900])

    def test_read_errors_preserve_drops_and_vrf_losses(self):
        for name in ("routes-history/Leaf1.json", "routes_events.json"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                self._snapshot(tmp, "Leaf1", 100, ("default", "red"), epoch=1000)
                self._run(tmp, 1000)
                self._snapshot(tmp, "Leaf1", 40, epoch=1600)
                if name == "routes_events.json":
                    self._run(tmp, 1600)
                with fail_reads(name, 2), self.assertRaises(OSError):
                    self._run(tmp, 1601)
                with fail_reads(name, 1):
                    result = self._run(tmp, 1602)
                self.assertEqual(sorted(e["kind"] for e in result.events),
                                 ["route-drop", "vrf-disappeared"])

    def _snapshot(self, tmp, host, count, vrfs=("default",), status="current",
                  epoch=2_000_000_000):
        tables = Path(tmp) / "monitor-results" / "fabric-tables"
        tables.mkdir(parents=True, exist_ok=True)
        payload = {
            "arp": [{"ip": "10.0.0.1", "mac": "aa", "interface": "vlan1",
                     "vrf": vrfs[0], "state": "REACHABLE"}],
            "routes": {
                vrf: [
                    {"prefix": "10.%d.0.0/24" % i, "nexthop": "10.0.0.1",
                     "interface": "swp1", "protocol": "bgp", "metric": "20"}
                    for i in range(count)
                ] for vrf in vrfs
            },
            "_collection": {"status": status, "error": None,
                            "last_success": datetime.fromtimestamp(
                                epoch, tz=timezone.utc).isoformat()},
        }
        (tables / ("%s.json" % host)).write_text(json.dumps(payload))
        self._summary(tmp, epoch)

    def _summary(self, tmp, epoch):
        tables = Path(tmp) / "monitor-results" / "fabric-tables"
        tables.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        (tables / "summary.json").write_text(json.dumps({"timestamp": stamp}))

    def _run(self, tmp, now):
        analyzer = routes.RoutesAnalyzer(
            os.path.join(tmp, "monitor-results"), now=now)
        analyzer.managed_devices = ["Leaf1"]
        analyzer.analyze()
        analyzer.export_html(
            os.path.join(tmp, "monitor-results", "routes-analysis.html"))
        analyzer.save_state()
        return analyzer

    def test_mismatched_scan_does_not_change_route_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._snapshot(tmp, "Leaf1", 100, epoch=1000)
            self._run(tmp, 1000)
            valid = {"hostname": "Leaf1", "status": "current", "arp_count": 1}
            mismatches = ([], [dict(valid, status="stale")], [dict(valid, last_success="older")],
                          [dict(valid, arp_count=2)], [valid, valid])
            for i, devices in enumerate(mismatches):
                epoch = 1100 + i * 100
                self._snapshot(tmp, "Leaf1", 85, epoch=epoch)
                path = Path(tmp) / "monitor-results" / "fabric-tables" / "summary.json"
                path.write_text(json.dumps(dict(json.loads(path.read_text()), devices=devices)))
                skipped = self._run(tmp, epoch)
                self.assertEqual(skipped.device_status["Leaf1"], "stale")
                self.assertEqual(skipped.events, [])
            self._snapshot(tmp, "Leaf1", 72, epoch=1600)
            dropped = self._run(tmp, 1600)
            self.assertEqual([(e["prev"], e["current"]) for e in dropped.events], [(100, 72)])

    def test_drop_and_vrf_loss_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._snapshot(tmp, "Leaf1", 100, vrfs=("default", "tenant-a"))
            first = self._run(tmp, now=2_000_000_000)
            self.assertEqual(first.summary_counts()["route_drops_24h"], 0)
            self.assertEqual(first.summary_counts()["total_routes"], 200)

            self._snapshot(tmp, "Leaf1", 40, vrfs=("default",), epoch=2_000_000_600)
            second = self._run(tmp, now=2_000_000_600)
            counts = second.summary_counts()
            self.assertEqual(counts["route_drops_24h"], 1)
            self.assertEqual(counts["vrfs_disappeared_24h"], 1)

            shard = json.loads(
                (Path(tmp) / "monitor-results" / "routes-history" /
                 "Leaf1.json").read_text())
            self.assertEqual(len(shard["history"]), 2)
            sidecar = json.loads(
                (Path(tmp) / "monitor-results" / "events" /
                 "routes.json").read_text())
            self.assertEqual({event["kind"] for event in sidecar["events"]},
                             {"route-drop", "vrf-disappeared"})
            page = (Path(tmp) / "monitor-results" /
                    "routes-analysis.html").read_text()
            self.assertIn('data-analysis-summary="routes"', page)
            self.assertIn("VRF disappeared", page)
            # Row-expand detail panel: real device/VRF rows carry fetch
            # attributes and the client machinery is embedded.
            self.assertIn("data-device='Leaf1' data-vrf='default'", page)
            self.assertIn("toggleRouteDetails", page)
            self.assertIn("var RT_TABLES_DIR = 'fabric-tables';", page)
            self.assertIn("tr.detail-row td", page)
            # Sorting must drop open detail panels before re-appending rows.
            self.assertIn("removeDetailRows();\n  var rows", page)

    def test_lost_bgp_routes_explain_critical_event_even_if_total_rises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "monitor-results"
            self._snapshot(tmp, "Leaf1", 12, epoch=1000)
            self._run(tmp, 1000)
            self._snapshot(tmp, "Leaf1", 15, epoch=1300)
            table = root / "fabric-tables/Leaf1.json"
            snapshot = json.loads(table.read_text())
            for entry in snapshot["routes"]["default"]:
                entry["protocol"] = "static"
            table.write_text(json.dumps(snapshot))
            for now in (1300, 1400):
                result = self._run(tmp, now)
                event, = result.events
                self.assertEqual((event["prev"], event["current"]), (12, 15))
                self.assertEqual((event["prev_bgp"], event["current_bgp"]), (12, 0))
                timeline, = json.loads((root / "events/routes.json").read_text())["events"]
                self.assertEqual(timeline["detail"], "BGP routes 12 → 0 (total 12 → 15)")
                self.assertIn("BGP routes lost (12 → 0)", (root / "routes-analysis.html").read_text())

    def test_reanalysis_keeps_drop_and_disappeared_vrf_without_new_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._snapshot(tmp, "Leaf1", 100, vrfs=("default", "red"), epoch=1000)
            self._run(tmp, 1000)
            self._snapshot(tmp, "Leaf1", 23, epoch=1300)
            original = self._run(tmp, 1300)
            history = Path(tmp) / "monitor-results/routes-history/Leaf1.json"
            saved = history.read_bytes()
            self.assertEqual([(r["vrf"], r["routes_delta"]) for r in original.export_rows()],
                             [("default", -77), ("red", -100)])
            self.assertEqual(original.new_events, 2)
            replay = self._run(tmp, 1400)
            self.assertEqual(replay.export_rows(), original.export_rows())
            self.assertEqual(replay.events, original.events)
            self.assertEqual(replay.new_events, 0)
            self.assertEqual(history.read_bytes(), saved)

    def test_last_updated_is_the_time_of_the_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "monitor-results" / "routes-analysis.html"
            self._snapshot(tmp, "Leaf1", 100, epoch=2_000_000_000)
            self._run(tmp, now=2_000_000_280)
            self.assertIn('Last Updated: <nfa-time at="2000000000">', page.read_text())
            # Without a scan there is only the time of the page.
            (page.parent / "fabric-tables" / "summary.json").unlink()
            self._run(tmp, now=2_000_000_300)
            self.assertIn('Last Updated: <nfa-time at="2000000300">', page.read_text())

    def test_stale_scan_does_not_rerecord_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = 2_000_000_000
            self._snapshot(tmp, "Leaf1", 100)
            self._summary(tmp, base)
            first = self._run(tmp, now=base)
            self.assertEqual(first.summary_counts()["events_recorded"], 0)

            # fabric-scan dies; the frozen tables now show a drop, but the
            # scan is stale: repeated analyzer runs must not record events
            # (each would otherwise re-record the same drop with a fresh ts).
            self._snapshot(tmp, "Leaf1", 10)
            for offset in (5400, 6000, 6600):
                stale = self._run(tmp, now=base + offset)
                self.assertEqual(stale.collection_status(), "stale")
                counts = stale.summary_counts()
                self.assertEqual(counts["new_events"], 0)
                self.assertEqual(counts["route_drops_24h"], 0)
                self.assertEqual(counts["events_recorded"], 0)

            # Scan recovers: the drop is detected exactly once.
            self._snapshot(tmp, "Leaf1", 10, epoch=base + 7200)
            fresh = self._run(tmp, now=base + 7200)
            counts = fresh.summary_counts()
            self.assertEqual(counts["new_events"], 1)
            self.assertEqual(counts["route_drops_24h"], 1)
            self.assertEqual(counts["events_recorded"], 1)

    def test_failed_host_and_repeated_sample_do_not_advance_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = 2_000_000_000
            self._snapshot(tmp, "Leaf1", 100)
            self._run(tmp, now=base)
            path = Path(tmp) / "monitor-results/routes-history/Leaf1.json"
            original = path.read_bytes()
            # A new fabric-wide scan can still contain old data for one host.
            self._snapshot(tmp, "Leaf1", 10, status="stale")
            self._summary(tmp, base + 600)
            stale = self._run(tmp, now=base + 600)
            self.assertEqual(stale.new_events, 0)
            self.assertIsNone(stale.rows[0]["delta"])
            self.assertEqual(path.read_bytes(), original)
            # A second analysis of the exact same successful collection is
            # also not a new measurement.
            self._snapshot(tmp, "Leaf1", 100)
            self._run(tmp, now=base + 601)
            self.assertEqual(path.read_bytes(), original)
            self._snapshot(tmp, "Leaf1", 10, epoch=base + 1200)
            recovered = self._run(tmp, now=base + 1200)
            self.assertEqual(recovered.new_events, 1)
            repeated = self._run(tmp, now=base + 1201)
            self.assertEqual(repeated.new_events, 0)
            self.assertEqual(len(json.loads(path.read_text())["history"]), 2)

    def test_invalid_device_timestamp_is_not_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._snapshot(tmp, "Leaf1", 100)
            table = Path(tmp) / "monitor-results/fabric-tables/Leaf1.json"
            payload = json.loads(table.read_text())
            for stamp in (None, "invalid", "2099-01-01T00:00:00Z"):
                payload["_collection"]["last_success"] = stamp
                table.write_text(json.dumps(payload))
                result = self._run(tmp, now=2_000_000_000)
                self.assertEqual(result.device_status["Leaf1"], "stale")
                self.assertFalse((Path(tmp) / "monitor-results/routes-history/Leaf1.json").exists())

    def test_subsecond_collector_timestamp_is_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._snapshot(tmp, "Leaf1", 100, epoch=2_000_000_000.75)
            result = self._run(tmp, now=2_000_000_000.9)
            self.assertEqual(result.device_status["Leaf1"], "current")
            history = Path(tmp) / "monitor-results/routes-history/Leaf1.json"
            self.assertEqual(json.loads(history.read_text())["history"][0]["timestamp"], 2_000_000_000.75)

    def test_missing_scan_still_produces_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            analyzer = self._run(tmp, now=2_000_000_000)
            self.assertEqual(analyzer.collection_status(), "unavailable")
            result_dir = Path(tmp) / "monitor-results"
            self.assertTrue((result_dir / "routes-history").is_dir())
            for relative in ("routes-analysis.html", "routes_events.json",
                             "summary/routes-summary.json",
                             "export/routes.json", "export/routes.csv"):
                self.assertTrue((result_dir / relative).is_file(), relative)


class FabricCheckAnalyzerTests(unittest.TestCase):
    SIDECAR = {
        "version": 1, "created": "2026-07-31 09-12-33",
        "neighbors": {
            "Leaf1": {"swp49": {"device": "Spine1", "port": "swp1"},
                      "swp50": {"device": "Spine2", "port": "swp1"}},
            "Spine1": {"swp1": {"device": "Leaf1", "port": "swp49"}},
            "Spine2": {"swp1": {"device": "Leaf1", "port": "swp50"}},
        },
        "ports": {
            "Leaf1": {"swp49": {"oper": "UP", "speed": 400000, "mtu": 9216},
                      "swp50": {"oper": "UP", "speed": 400000, "mtu": 9216}},
            "Spine1": {"swp1": {"oper": "UP", "speed": 400000, "mtu": 1500}},
            "Spine2": {"swp1": {"oper": "UP", "speed": 100000, "mtu": 9216}},
        },
    }

    NOW = 3_000_000_000

    def _run(self, tmp, sidecar_payload, config_lines="", sidecar_age=60, managed=None):
        sidecar_path = Path(tmp) / "lldp_neighbors.json"
        sidecar_path.write_text(json.dumps(sidecar_payload))
        os.utime(sidecar_path, (self.NOW - sidecar_age,) * 2)
        configs = Path(tmp) / "configs"
        configs.mkdir(exist_ok=True)
        if config_lines:
            (configs / "Leaf1.txt").write_text(config_lines)
            os.utime(configs / "Leaf1.txt", (self.NOW - 7200,) * 2)
        analyzer = fabric_check.FabricCheckAnalyzer(
            os.path.join(tmp, "monitor-results"),
            sidecar_path=str(sidecar_path), configs_dir=str(configs),
            now=self.NOW)
        analyzer.managed_devices = managed if managed is not None else ["Leaf1", "Spine1", "Spine2"]
        analyzer.analyze()
        analyzer.export_html(
            os.path.join(tmp, "monitor-results",
                         "fabric-check-analysis.html"))
        return analyzer

    def test_only_same_cable_and_metric_can_close_a_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            ports = {d: {p: {"mtu": 9216, "speed": 100000}
                         for p in ("swp1", "swp2")} for d in ["a", "b"]}
            data = {"ports": ports, "neighbors": {
                d: {p: {"device": peer, "port": p} for p in ports[d]}
                for d, peer in [("a", "b"), ("b", "a")]}}
            run = lambda: self._run(tmp, data, managed=["a", "b"])
            ports["a"]["swp1"]["mtu"] = 1500
            self.assertEqual(run().summary_counts()["mtu_mismatches"], 1)
            # Exercise the upgrade from the previous summary format.
            summary = Path(tmp) / "monitor-results/summary/fabric-check-summary.json"
            previous = json.loads(summary.read_text())
            del previous["open_checks"]
            summary.write_text(json.dumps(previous))
            del ports["b"]["swp1"]["mtu"]
            missing = run()
            self.assertEqual((missing.links_mtu_compared, missing.links_speed_compared), (1, 2))
            self.assertEqual(missing.collection_status(), "partial")
            page = (Path(tmp) / "monitor-results/fabric-check-analysis.html").read_text()
            self.assertIn("Recovery is unconfirmed", page)
            self.assertNotIn("No link consistency issues found", page)
            # A different verified fault is still reported during a gap.
            ports["a"]["swp2"]["speed"] = 40000
            self.assertEqual(run().summary_counts()["speed_mismatches"], 1)
            ports["a"]["swp2"]["speed"] = 100000
            for d in data["neighbors"]:
                del data["neighbors"][d]["swp1"]
            self.assertEqual(run().collection_status(), "partial")
            ports["b"]["swp1"]["mtu"] = 1500
            data["neighbors"]["b"]["swp1"] = {"device": "a", "port": "swp1"}
            self.assertEqual(run().collection_status(), "current")
            self.assertEqual(json.loads(summary.read_text())["open_checks"], [])

    def test_a_network_of_one_switch_has_nothing_to_compare(self):
        """It said in green that MTU and speed agree on every checked link, beside "0 links checked"."""
        with tempfile.TemporaryDirectory() as tmp:
            data = {**self.SIDECAR, "neighbors": {"Leaf1": {"swp1": {"device": "server1", "port": "eno1"}}},
                    "ports": {"Leaf1": {"swp1": {"mtu": 9216, "speed": 100000}}}}
            result = self._run(tmp, data, managed=["Leaf1"])
            self.assertEqual((result.collection_status(), result.links_checked), ("current", 0))
            page = (Path(tmp) / "monitor-results" / "fabric-check-analysis.html").read_text()
            self.assertIn("No cable between two switches: there is nothing to compare.", page)
            self.assertNotIn("No link consistency issues found", page)

    def test_same_timestamp_does_not_make_a_previous_sidecar_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = dict(self.SIDECAR)
            report = Path(tmp) / "lldp_results.ini"
            report.write_text("Created on " + data["created"] +
                              "\n# NFA LLDP scan: " + "a" * 32 + "\n\n")
            for scan in (None, "b" * 32):
                if scan:
                    data["scan_id"] = scan
                analyzer = self._run(tmp, data)
                self.assertEqual(analyzer.collection_status(), "unavailable")
                self.assertEqual(analyzer.links_checked, 0)
                page = (Path(tmp) / "monitor-results" / "fabric-check-analysis.html").read_text()
                self.assertIn("does not match the latest Wiring report", page)
                self.assertNotIn("No link consistency issues found", page)
            data["scan_id"] = "a" * 32
            result = self._run(tmp, data)
            self.assertEqual(result.collection_status(), "current")
            self.assertEqual(result.summary_counts()["mtu_mismatches"], 1)
            report.unlink()
            self.assertEqual(self._run(tmp, data).collection_status(), "unavailable")

    def test_retirement_requires_inventory_change_or_readable_nvue_export(self):
        data = {"ports": {"Leaf1": {"p": {"mtu": 9216}},
                          "Leaf2": {"p": {"mtu": 1500}}},
                "neighbors": {"Leaf1": {"p": {"device": "Leaf2", "port": "p"}}}}
        with tempfile.TemporaryDirectory() as tmp:
            initial = self._run(tmp, data, managed=["Leaf1", "Leaf2"])
            self.assertEqual(len(initial.findings), 1)
            data["ports"].pop("Leaf2")
            data["neighbors"].clear()
            gap = self._run(tmp, data, managed=["Leaf1", "Leaf2"])
            self.assertEqual(gap.collection_status(), "partial")
            retired = self._run(tmp, data, managed=["Leaf1"])
            self.assertEqual(retired.collection_status(), "current")
            self.assertTrue(retired.scope_changed)
            cfg = "nv set interface p link mtu 1500\n"
            self.assertEqual(len(self._run(tmp, data, cfg, managed=["Leaf1"]).findings), 1)
            for content in (" ", "nv set interface p link mtu\n", "failed\n"):
                gap = self._run(tmp, data, content, managed=["Leaf1"])
                self.assertEqual(gap.collection_status(), "partial")
            retired = self._run(tmp, data, "nv set interface p link state up\n",
                                managed=["Leaf1"])
            self.assertEqual(retired.collection_status(), "current")
            self.assertTrue(retired.scope_changed)

    def test_legacy_short_references_match_only_unique_managed_port_owners(self):
        data = json.loads(json.dumps(self.SIDECAR))
        for key in ("ports", "neighbors"):
            data[key] = {name + ".east": ports for name, ports in data[key].items()}
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, data, managed=list(data["ports"]))
            self.assertEqual((result.links_checked, result.links_mtu_compared), (2, 2))
            self.assertEqual(result.summary_counts()["mtu_mismatches"], 1)

    def test_new_mtu_mismatch_does_not_inherit_removed_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = json.loads(json.dumps(self.SIDECAR))
            data["ports"]["Spine2"]["swp1"]["speed"] = 400000
            data["ports"]["Spine1"]["swp1"]["mtu"] = 9216
            self._run(tmp, data, "nv set interface swp50 link mtu 1500\n")
            data["ports"]["Spine1"]["swp1"]["mtu"] = 1500
            mixed = self._run(tmp, data, "nv set interface swp50 link state up\n")
            self.assertEqual(mixed.summary_counts()["mtu_mismatches"], 1)
            self.assertFalse(mixed.scope_changed)
            data["ports"]["Spine1"]["swp1"]["mtu"] = 9216
            repaired = self._run(tmp, data)
            self.assertFalse(repaired.scope_changed)
            self.assertFalse(repaired.unverified)

    def test_recabled_ports_need_both_wiring_confirmations(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = json.loads(json.dumps(self.SIDECAR))
            data["ports"]["Spine2"]["swp1"]["speed"] = 400000
            self._run(tmp, data)
            data["ports"]["Spine1"]["swp1"]["mtu"] = 9216
            lines = ["Created on " + data["created"], "# NFA LLDP scan: " + "a" * 32]
            data["scan_id"] = "a" * 32
            for port, spine in (("swp49", "Spine2"), ("swp50", "Spine1")):
                data["neighbors"]["Leaf1"][port]["device"] = spine
                data["neighbors"][spine]["swp1"]["port"] = port
            for host, neighbors in data["neighbors"].items():
                lines += [f"===== {host} =====",
                          "Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status"]
                for port, target in neighbors.items():
                    peer = target["device"] + " " + target["port"]
                    lines.append(f"{port} Pass {peer} {peer} UP")
            report = Path(tmp) / "lldp_results.ini"
            report.write_text("\n".join(lines[:-1]) + "\n")
            self.assertEqual(self._run(tmp, data).collection_status(), "partial")
            report.write_text("\n".join(lines) + "\n")
            retired = self._run(tmp, data)
            self.assertEqual(retired.collection_status(), "current")
            self.assertFalse(retired.unverified)
            self.assertTrue(retired.scope_changed)

    def test_reciprocal_pair_wins_and_disputed_or_ambiguous_ports_are_skipped(self):
        ports = {n: {"p": {"mtu": 1500 if n == "a" else 9216}} for n in "abc"}
        for peers, blocked, count, conflicts in [
            ({"a": "b", "b": "c", "c": "b"}, {}, 1, 1),
            ({"a": "b", "c": "b"}, {}, 0, 2),
            ({"a": "b"}, {"b": {"p": []}}, 0, 1),
            ({"a": "b"}, {}, 1, 0),
        ]:
            with tempfile.TemporaryDirectory() as tmp, self.subTest(peers=peers, blocked=blocked):
                data = {"ports": ports, "ambiguous_neighbors": blocked, "neighbors": {
                    n: {"p": {"device": r, "port": "p"}} for n, r in peers.items()}}
                result = self._run(tmp, data, managed=list(ports))
                self.assertEqual((result.links_checked, result.links_conflicting), (count, conflicts))
                self.assertEqual(result.summary_counts()["mtu_mismatches"], int(not conflicts))
                self.assertEqual(result.collection_status(), "partial" if conflicts else "current")

    def test_foreign_qualified_advertisement_does_not_alias_a_short_collector(self):
        data = {"ports": {"a": {"p": {"mtu": 1500}}, "b": {"p": {"mtu": 9216}}},
                "neighbors": {"a": {"p": {"device": "b.west.example", "port": "p"}},
                              "b": {"p": {"device": "a", "port": "p"}}}}
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, data, managed=["a", "b"])
            self.assertEqual(result.links_checked, 0)
            self.assertEqual(result.collection_status(), "partial")
            data["ambiguous_neighbors"] = {"a": {"p": []}, "b": {"p": []}}
            data["neighbors"] = {}
            result = self._run(tmp, data, managed=["a", "b"])
            self.assertEqual(result.ports_ambiguous, 2)
            self.assertEqual(result.collection_status(), "partial")

    def test_ambiguous_claim_still_disputes_a_silent_target(self):
        ports = {name: {"p": {"mtu": 1500 if name == "a" else 9216}} for name in "abc"}
        data = {"ports": ports, "neighbors": {"a": {"p": {"device": "b", "port": "p"}}},
                "ambiguous_neighbors": {"c": {"p": [
                    {"device": "b", "port": "p"}, {"device": "aux", "port": "p"}]}}}
        with tempfile.TemporaryDirectory() as tmp:
            disputed = self._run(tmp, data, managed=list(ports))
            self.assertEqual((disputed.links_conflicting, disputed.ports_ambiguous), (1, 1))
            # A server and its BMC at one port: no link between two switches is left out
            for more, count in (({"c": {"p": [{"device": "gpu-01", "port": "eth1"}, {"device": "gpu-01-bmc", "port": "eth0"}]}}, 0),
                                ({"c": {"p": [{"device": "gpu-01", "port": "eth1"}, {"device": "B", "port": "q"}]}}, 1)):
                self.assertEqual(self._run(tmp, {**data, "ambiguous_neighbors": more}, managed=list(ports)).ports_ambiguous, count)
            self.assertEqual(disputed.links_mtu_compared, 0)
            self.assertFalse(disputed.findings)
            data["neighbors"]["b"] = {"p": {"device": "a", "port": "p"}}
            reciprocal = self._run(tmp, data, managed=list(ports))
            self.assertEqual(reciprocal.links_mtu_compared, 1)
            self.assertEqual(reciprocal.summary_counts()["mtu_mismatches"], 1)

    def test_one_way_link_requires_silence_and_no_carrier_loss(self):
        ports = {"a": {"p": {"mtu": 1500}}, "b": {"p": {"mtu": 9216}}}
        data = {"ports": ports, "neighbors": {"a": {"p": {"device": "b", "port": "p"}}}}
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self._run(tmp, data, managed=list(ports)).links_mtu_compared, 1)
            for condition in ("incomplete", "a", "b"):
                with self.subTest(condition=condition):
                    attempt = json.loads(json.dumps(data))
                    if condition == "incomplete":
                        attempt["incomplete_neighbors"] = {"b": {"p": {"device": "c", "port": "Unknown"}}}
                    else:
                        attempt["ports"][condition]["p"]["oper"] = "DOWN"
                    result = self._run(tmp, attempt, managed=list(ports))
                    self.assertEqual(result.collection_status(), "partial")
                    self.assertEqual(result.links_mtu_compared, 0)
                    self.assertFalse(result.findings)

    def test_removed_device_does_not_contribute_a_comparison_in_either_direction(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, self.SIDECAR, managed=["Leaf1"])
            self.assertEqual(result.devices_covered, {"Leaf1"})
            self.assertEqual(result.links_checked, 0)
            self.assertFalse(result.findings)

    def test_removed_short_name_cannot_be_reassigned_to_another_collected_device(self):
        data = {"ports": {name: {"p": {"mtu": mtu}} for name, mtu in
                          [("a", 1500), ("b", 1500), ("b.east", 9216)]},
                "neighbors": {"a": {"p": {"device": "b", "port": "p"}},
                              "b": {"p": {"device": "a", "port": "p"}}}}
        with tempfile.TemporaryDirectory() as tmp:
            initial = self._run(tmp, data, managed=list(data["ports"]))
            self.assertEqual(initial.links_mtu_compared, 1)
            self.assertFalse(initial.findings)
            result = self._run(tmp, data, managed=["a", "b.east"])
            self.assertEqual(result.links_mtu_compared, 0)
            self.assertEqual(result.collection_status(), "partial")
            self.assertFalse(result.findings)

    def test_a_planned_change_of_the_mtu(self):
        """The configurations are collected twice a day: until then each port had another MTU than configured."""
        running = {port: attrs["mtu"] for port, attrs in self.SIDECAR["ports"]["Leaf1"].items() if "mtu" in attrs}
        for filed, config, count in ((running, 1400, 0), ({}, 1400, 0), ({"swp49": 1400, "swp50": running["swp50"]}, running["swp50"], 1), (None, 1400, 2)):
            with tempfile.TemporaryDirectory() as tmp, self.subTest(filed=filed, config=config):
                found = self._run(tmp, {**self.SIDECAR, **({"file_mtus": {"Leaf1": filed}} if filed is not None else {})},
                                  config_lines=f"nv set interface swp49-50 link mtu {config}\n")
                self.assertEqual(found.summary_counts()["config_mtu_mismatches"], count)
                self.assertEqual([row["value_b"] for row in found.findings if row["check"] == "config-mtu-mismatch"], ["1400"] * count)

    def test_an_mtu_that_nvue_does_not_write_down(self):
        """`link mtu 9216` is no line in the file of the switch, for that is the default: 1500 that somebody typed was told to nobody."""
        lines = "nv set interface swp49,eth0 link mtu 9216\nnv set interface swp50 link mtu 1500\n"
        for running, expected in (({"swp49": 1500, "swp50": 9216, "eth0": 9216}, [("swp49", "9216")]),
                                  # The line of swp50 was taken away since the configuration was collected
                                  ({"swp49": 9216, "swp50": 1500, "eth0": 1500}, [("eth0", "9216"), ("swp50", "9216")])):
            with tempfile.TemporaryDirectory() as tmp, self.subTest(running):
                found = self._run(tmp, {**self.SIDECAR, "ports": {**self.SIDECAR["ports"], "Leaf1": {port: {"mtu": mtu} for port, mtu in running.items()}}, "file_mtus": {"Leaf1": {}}},
                                  config_lines=lines)
                self.assertEqual(sorted((row["port_a"], row["value_b"]) for row in found.findings if row["check"] == "config-mtu-mismatch"), expected)
                self.assertEqual(found.ports_config_compared, 3)
        # eth0 without its line is what the policy of the switch says, 1500
        with tempfile.TemporaryDirectory() as tmp:
            found = self._run(tmp, {**self.SIDECAR, "ports": {**self.SIDECAR["ports"], "Leaf1": {"eth0": {"mtu": 1500}}}, "file_mtus": {"Leaf1": {}}},
                              config_lines="nv set interface eth0 link mtu 1400\n")
            self.assertEqual((found.ports_config_compared, found.summary_counts()["config_mtu_mismatches"]), (0, 0))

    def test_detects_all_three_check_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            analyzer = self._run(
                tmp, self.SIDECAR,
                config_lines="nv set interface swp49-50 link mtu 9000\n")
            counts = analyzer.summary_counts()
            self.assertEqual(counts["mtu_mismatches"], 1)
            self.assertEqual(counts["speed_mismatches"], 1)
            self.assertEqual(counts["config_mtu_mismatches"], 2)
            self.assertEqual(counts["links_checked"], 2)
            self.assertEqual(analyzer.collection_status(), "current")
            checks = [finding["check"] for finding in analyzer.findings]
            self.assertEqual(checks.count("mtu-mismatch"), 1)
            page = (Path(tmp) / "monitor-results" /
                    "fabric-check-analysis.html").read_text()
            self.assertIn('data-analysis-summary="fabric-check"', page)

    def test_page_dates_its_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._run(tmp, self.SIDECAR,
                      config_lines="nv set interface swp49-50 link mtu 9000\n")
            page = (Path(tmp) / "monitor-results" /
                    "fabric-check-analysis.html").read_text()
            created = time.mktime((2026, 7, 31, 9, 12, 33, 0, 0, -1))
            self.assertIn('wiring data: <nfa-time at="%d">2026-07-31 09:12:33</nfa-time>' % created, page)
            self.assertIn('configs: <nfa-time at="%d">%s</nfa-time>' % (self.NOW - 7200, time.strftime(
                "%Y-%m-%d %H:%M:%S", time.localtime(self.NOW - 7200))), page)
            self.assertNotIn("has not published since", page)

    def test_old_wiring_data_is_not_presented_as_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            analyzer = self._run(tmp, self.SIDECAR, sidecar_age=3 * 3600 + 5)
            self.assertEqual(analyzer.collection_status(), "partial")
            page = (Path(tmp) / "monitor-results" /
                    "fabric-check-analysis.html").read_text()
            self.assertIn("has not published since", page)
            self.assertIn("(3 hours ago)", page)
            # Every device is still in the data: no missing-device banner.
            self.assertNotIn("Partial coverage", page)

    def test_invalid_wiring_age_cannot_open_findings_or_compare_config(self):
        for age in (-10801, 10801):
            with tempfile.TemporaryDirectory() as tmp:
                analyzer = self._run(tmp, self.SIDECAR, sidecar_age=age,
                                     config_lines="nv set interface swp49 link mtu 1500\n")
                summary = json.loads((Path(tmp) / "monitor-results/summary/fabric-check-summary.json").read_text())
                self.assertTrue(analyzer.wiring_data_stale())
                self.assertFalse(summary["wiring_current"])
                self.assertEqual(summary["wiring_sample_at"], self.NOW - age)
                self.assertEqual(summary["config_mtu_mismatches"], 0)
                self.assertEqual(summary["open_checks"], [])

    def test_nvue_compacted_interface_lists_are_expanded(self):
        expand = fabric_check.expand_interface_spec
        self.assertEqual(expand("swp1-3,33-34"),
                         ["swp1", "swp2", "swp3", "swp33", "swp34"])
        self.assertEqual(expand("swp41-42s0"), ["swp41s0", "swp42s0"])
        self.assertEqual(expand("swp1-2s0-1"),
                         ["swp1s0", "swp1s1", "swp2s0", "swp2s1"])
        self.assertEqual(expand("swp1-2,swp50,peerlink"),
                         ["swp1", "swp2", "swp50", "peerlink"])
        self.assertEqual(expand("uplink-1,swp9-3"), ["uplink-1", "swp9-3"])
        self.assertEqual(expand("bond01-03"), ["bond01", "bond02", "bond03"])
        # A range inside a name is part of the name.
        self.assertEqual(expand("bond-r10-12-srv3,bond_h1-2a"),
                         ["bond-r10-12-srv3", "bond_h1-2a"])
        self.assertEqual(expand("swp1s0-1,2s0-1"),
                         ["swp1s0", "swp1s1", "swp2s0", "swp2s1"])
        self.assertEqual(expand("bond_cpu01,bond_cpu02"), ["bond_cpu01", "bond_cpu02"])
        self.assertEqual(
            fabric_check.parse_configured_mtus(
                "nv set interface swp5-6,25,31-32 link mtu 9000\n"),
            {"swp5": 9000, "swp6": 9000, "swp25": 9000,
             "swp31": 9000, "swp32": 9000})

    def test_legacy_sidecar_reports_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy = {"version": 1, "created": "x",
                      "neighbors": self.SIDECAR["neighbors"]}
            analyzer = self._run(tmp, legacy)
            self.assertEqual(analyzer.sidecar_state, "legacy")
            self.assertEqual(analyzer.collection_status(), "unavailable")
            page = (Path(tmp) / "monitor-results" /
                    "fabric-check-analysis.html").read_text()
            self.assertIn("predates port-attribute", page)

    def test_interface_range_expansion(self):
        self.assertEqual(fabric_check.expand_interface_spec("swp1-3"),
                         ["swp1", "swp2", "swp3"])
        self.assertEqual(fabric_check.expand_interface_spec("swp1s0-1,swp5"),
                         ["swp1s0", "swp1s1", "swp5"])
        self.assertEqual(fabric_check.expand_interface_spec("swp10"),
                         ["swp10"])
        self.assertEqual(
            fabric_check.parse_configured_mtus(
                "nv set interface swp1,swp3 link mtu 9216\n"
                "nv set system hostname X\n"),
            {"swp1": 9216, "swp3": 9216})


class LldpSidecarEnrichmentTests(unittest.TestCase):
    RAW = """=========================================Leaf1=========================================

Interface:    swp1, via: LLDP
  Chassis:
    SysName:      Spine1
  Port:
    PortID:       ifname swp5

===PORT_STATUS_START===
swp1 UP
swp2 DOWN
===PORT_STATUS_END===

===PORT_SPEED_START===
swp1 400000
===PORT_SPEED_END===

===PORT_MTU_START===
swp1 9216
swp2 9216
===PORT_MTU_END===
"""

    def test_parse_and_sidecar_ports_map(self):
        module = _load_lldp_validate()
        with tempfile.TemporaryDirectory() as tmp:
            raw_path = Path(tmp) / "Leaf1_lldp_result.ini"
            raw_path.write_text(self.RAW)
            neighbors, port_status, port_attrs = module.parse_lldp_output(
                str(raw_path), ("Leaf1", "Spine1"))
            self.assertEqual(port_status,
                             {"swp1": "UP", "swp2": "DOWN"})
            self.assertEqual(port_attrs["swp1"],
                             {"speed": 400000, "mtu": 9216})
            self.assertEqual(port_attrs["swp2"], {"mtu": 9216})

            resolver = module.DeviceNameResolver(("Leaf1", "Spine1"))
            destination = Path(tmp) / "lldp_neighbors.json"
            module.write_neighbors_sidecar(
                str(destination), {"Leaf1": neighbors}, resolver,
                "2026-07-31 00-00-00",
                {"Leaf1": port_status}, {"Leaf1": port_attrs})
            payload = json.loads(destination.read_text())
            self.assertEqual(payload["version"], 1)
            self.assertEqual(payload["neighbors"]["Leaf1"]["swp1"],
                             {"device": "Spine1", "port": "swp5"})
            self.assertEqual(payload["ports"]["Leaf1"]["swp1"],
                             {"oper": "UP", "speed": 400000, "mtu": 9216})
            self.assertEqual(payload["ports"]["Leaf1"]["swp2"],
                             {"oper": "DOWN", "mtu": 9216})

    def test_check_lldp_emits_port_mtu_section(self):
        source = (ROOT / "nfa/check-lldp.sh").read_text(encoding="utf-8")
        self.assertIn("===PORT_MTU_START===", source)
        self.assertIn("===PORT_MTU_END===", source)
        self.assertIn('mtu=\\$(cat \\"\\$port/mtu\\"', source)


class WiringContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.monitor = (ROOT / "nfa/monitor.sh").read_text(encoding="utf-8")
        cls.trigger = (ROOT / "html/trigger-monitor.sh").read_text(
            encoding="utf-8")
        cls.daemon = (ROOT / "bin/nfa-trigger").read_text(encoding="utf-8")
        cls.index = (ROOT / "html/index.html").read_text(encoding="utf-8")
        cls.guard = (ROOT / "html/css/analysis-guard.js").read_text(
            encoding="utf-8")
        cls.start = (ROOT / "html/start.html").read_text(encoding="utf-8")
        cls.nginx = (ROOT / "etc/nginx/sites-available/nfa").read_text(
            encoding="utf-8")

    def test_fabric_check_run_analysis_collects_lldp_first(self):
        start = self.daemon.index('if [[ "$requested_scope" == "fabric-check" ]]; then')
        block = self.daemon[start:self.daemon.index(
            './monitor.sh --only "$requested_scope"', start)]
        self.assertIn('wait_until_not_running "./check-lldp.sh"', block)
        self.assertIn("run_logged_collector check-lldp.sh", block)
        # A failed refresh must not fail the analysis.
        self.assertNotIn("return", block)

    def test_guard_flags_a_report_when_the_pipeline_has_stopped(self):
        # Without a "collecting" or "stale" marker an old report looked
        # current for as long as the pipeline stayed down.
        self.assertIn("function pipelineOverdueSeconds(state)", self.guard)
        self.assertIn("manifest.max_age_seconds", self.guard)
        self.assertIn("status = 'outdated';", self.guard)
        self.assertIn("this report is not current", self.guard)
        self.assertIn("manifestResponse.headers.get('Date')", self.guard)

    def test_monitor_scope_and_invocations(self):
        self.assertIn(
            "all|bgp|evpn-mh|duplicate|flap|optical|ber|pfc-ecn|hardware|logs"
            "|config-drift|routes|fabric-check)", self.monitor)
        for scope, key, script in (
                ("config-drift", "SKIP_CONFIG_DRIFT",
                 "process_config_drift_data.py"),
                ("routes", "SKIP_ROUTES", "process_routes_data.py"),
                ("fabric-check", "SKIP_FABRIC_CHECK",
                 "process_fabric_check_data.py")):
            self.assertIn(
                'if scope_selected %s && [[ "$%s" != "true" ]]; then\n'
                "    start_analysis %s python3 %s"
                % (scope, key, scope, script), self.monitor)

    def test_monitor_validate_and_overlays(self):
        for token in ("config-drift-analysis.html", "routes-analysis.html",
                      "fabric-check-analysis.html", "routes-history/",
                      "config-drift-data/", "routes_events.json",
                      "config_drift_history.json"):
            self.assertIn(token, self.monitor)
        # Scoped web overlays exist for each new scope.
        for scope in ("config-drift)", "routes)", "fabric-check)"):
            self.assertIn(scope, self.monitor)

    def test_scope_round_trip_codes(self):
        self.assertIn("config-drift) SCOPE_CODE=10", self.trigger)
        self.assertIn("routes) SCOPE_CODE=11", self.trigger)
        self.assertIn("fabric-check) SCOPE_CODE=12", self.trigger)
        self.assertIn("10) MONITOR_REQUEST_SCOPE=config-drift", self.daemon)
        self.assertIn("11) MONITOR_REQUEST_SCOPE=routes", self.daemon)
        self.assertIn("12) MONITOR_REQUEST_SCOPE=fabric-check", self.daemon)
        self.assertIn("config-drift|routes|fabric-check) return 0", self.daemon)

    def test_menu_order(self):
        # Config-Drift lives in DEVICES right under Configs; Fabric-Check
        # lives in WIRING right under Problems; Routes heads ANALYSIS.
        configs = self.index.index('href="dev-conf.html"')
        config_drift = self.index.index(
            "/monitor-results/config-drift-analysis.html")
        console = self.index.index('href="console.html"')
        problems = self.index.index('href="lldp-problem.html"')
        fabric = self.index.index(
            "/monitor-results/fabric-check-analysis.html")
        archive = self.index.index('href="archive.html"')
        routes_item = self.index.index("/monitor-results/routes-analysis.html")
        bgp = self.index.index("/monitor-results/bgp-analysis.html")
        self.assertLess(configs, config_drift)
        self.assertLess(config_drift, console)
        self.assertLess(problems, fabric)
        self.assertLess(fabric, archive)
        self.assertLess(routes_item, bgp)

    def test_analysis_guard_registration(self):
        self.assertIn("'config-drift': true", self.guard)
        self.assertIn("routes: true", self.guard)
        self.assertIn("'fabric-check': true", self.guard)
        self.assertIn(
            "'config-drift-analysis.html': { scope: 'config-drift'",
            self.guard)
        self.assertIn("'routes-analysis.html': { scope: 'routes'", self.guard)
        self.assertIn(
            "'fabric-check-analysis.html': { scope: 'fabric-check'",
            self.guard)

    def test_start_dashboard_wiring(self):
        for token in (
                "'config-drift': 'config-drift'",
                "'routes': 'routes'",
                "'fabric-check': 'fabric-check'",
                "fetchRawDataSummary('config-drift', pipelineState)",
                "fetchRawDataSummary('routes', pipelineState)",
                "fetchRawDataSummary('fabric-check', pipelineState)",
                'id="cd-changed-24h"', 'id="routes-anomalies"',
                'id="fc-mtu-mismatch"'):
            self.assertIn(token, self.start)
        # The new analyzers must NOT gate manifest validity: pre-upgrade
        # manifests stay accepted.
        self.assertNotIn("'config-drift'\n        ];", self.start)

    def test_nginx_export_domains(self):
        self.assertEqual(self.nginx.count(
            "bgp|evpn-mh|duplicate|flap|optical|ber|pfc-ecn|hardware|log"
            "|config-drift|routes|fabric-check"), 2)


if __name__ == "__main__":
    unittest.main()
