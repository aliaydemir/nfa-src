#!/usr/bin/env python3
"""A switch that runs with one power supply on purpose was critical for good, by the fan of the empty bay.

No release of Cumulus Linux says that a bay is empty on purpose, and a supply that was pulled or that
died looks the same. NFA remembers where it has seen one.
"""

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import backup_import  # noqa: E402
import generate_hardware_html as hardware  # noqa: E402
import supply_bays  # noqa: E402
import test_a_fault_that_comes_and_goes as faults  # noqa: E402
import test_alert_delivery_rules as rules  # noqa: E402
import tracking_config  # noqa: E402
import yaml  # noqa: E402
from hardware_environment import parse_platform_environment  # noqa: E402
from hardware_fans import evaluate_fan_health  # noqa: E402
from test_hardware_fan_status import fan_section  # noqa: E402
from test_hardware_power_status import SENSORS, section  # noqa: E402

DAY = 86400


def sample(second="absent", led="amber", table=True):
    """An SN3700 as 5.9 and later print it; ``second``: its second supply. ``table``: whether the release lists supplies."""
    fan = "ok 9000 22000 2200 F2B" if second == "ok" else "absent N/A N/A N/A N/A"
    supplies = f"PSU1 psu ok\nPSU2 psu {second}\n" if table else ""
    rows = f"FAN1/1 fan ok\n{supplies}PSU1/FAN fan ok\nPSU2/FAN fan {'ok' if second == 'ok' else 'absent'}\nSYSTEM led {'green' if second == 'ok' else led}"
    return section(rows) + fan_section(f"FAN1/1 ok 9000 22000 2200 F2B\nPSU1/FAN ok 9000 22000 2200 F2B\nPSU2/FAN {fan}") + re.sub(r"(?m)^(PSU|Chassis).*\n", "", SENSORS)


class MemoryTests(unittest.TestCase):
    def empty(self, *scans, updated=False, marked=None, hosts=("leaf1",)):
        """The empty bays of leaf1 after these samples, a day apart."""
        known = None
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "tracking.yaml")
            if marked is not None:
                path.write_text(yaml.safe_dump({"switches": {"LEAF1": {"state": "commissioning", "empty_bays": "PSU2=" + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(marked * DAY))}}}))
            for number, content in enumerate(scans, 1):
                known = json.loads(json.dumps(supply_bays.follow(known, {"leaf1": (number * DAY, content)} if content else {}, hosts, updated)))
            return supply_bays.EmptyBays(known, path).of("leaf1")

    def test_a_bay_that_never_had_a_supply(self):
        for table in (True, False):
            self.assertEqual(self.empty(*[sample(table=table)] * 3), {"PSU2"})
        self.assertEqual(self.empty(sample("ok")), set())
        self.assertEqual(self.empty("nothing was read", None, sample()), {"PSU2"})

    def test_a_supply_that_is_gone(self):
        for gone in (sample(), sample("bad")):
            self.assertEqual(self.empty(sample("ok"), gone, gone), set())
        # One without mains is in its bay, and so it was there
        self.assertEqual(self.empty(sample("bad"), sample()), set())
        self.assertEqual(self.empty(sample(), sample("ok"), sample()), set())

    def test_a_scan_without_the_list_of_the_switches_forgets_nothing(self):
        """assets.ini could not be read: the bays were forgotten, and a dead supply was one that never was there."""
        known = None
        for number, (content, expected) in enumerate(((sample("ok"), ["leaf1"]), (sample(), ()), (None, ()), (sample(), ["leaf1"])), 1):
            known = supply_bays.follow(known, {"leaf1": (number * DAY, content)} if content else {}, expected, False)
            self.assertEqual(known["leaf1"]["bays"]["PSU2"], DAY)
        self.assertEqual(supply_bays.follow({"leaf1": known["leaf1"]}, {}, ["leaf2"], False).keys(), {"leaf2"})       # one that is not in it any more is forgotten

    def test_a_server_that_was_updated_does_not_know(self):
        self.assertEqual(self.empty(sample(), sample(), updated=True), set())
        self.assertEqual(self.empty(None, sample(), updated=True), set())       # it was silent at the first scan
        for day in (1, 9):
            self.assertEqual(self.empty(sample(), sample(), updated=True, marked=day), {"PSU2"})

    def test_a_mark_ends_with_the_next_supply(self):
        self.assertEqual(self.empty(sample(), sample("ok"), sample(), updated=True, marked=1), set())
        self.assertEqual(self.empty(sample(), sample("ok"), sample(), sample(), updated=True, marked=3), {"PSU2"})
        self.assertEqual(self.empty(sample("ok"), sample("ok"), marked=1), set())

    def test_a_switch_that_is_new_on_an_old_server(self):
        known = supply_bays.follow(None, {"leaf1": (1, sample())}, ["leaf1"], True)
        known = supply_bays.follow(known, {"leaf1": (2, sample()), "leaf2": (2, sample())}, ["leaf1", "leaf2"], True)
        bays = supply_bays.EmptyBays(known, "/none")
        self.assertEqual((bays.of("leaf1"), bays.of("leaf2"), bays.of("leaf3")), (set(), {"PSU2"}, set()))
        self.assertEqual(set(supply_bays.follow(known, {}, ["leaf2"], True)), {"leaf2"})
        for damaged in ([], {"leaf1": 7}, {"leaf1": {"bays": {"PSU2": "x"}}}):
            self.assertEqual(set(supply_bays.follow(damaged, {}, ["leaf1"], True)), {"leaf1"})


class VerdictTests(unittest.TestCase):
    def test_on_the_page_and_in_a_message(self):
        for table in (True, False):
            content = sample(table=table)
            power, fans = parse_platform_environment(content), evaluate_fan_health(content)
            self.assertEqual((fans["grade"], fans["summary"]), ("CRITICAL", "PSU2/FAN: absent"))
            self.assertIs(supply_bays.loud(fans), fans)
            power, fans = parse_platform_environment(content, {"PSU2"}), evaluate_fan_health(content, empty_bays={"PSU2"})
            self.assertEqual((fans["grade"], fans["summary"], fans["complete"]), ("WARNING", "PSU2/FAN: absent, an empty bay", True))
            self.assertEqual((power["grade"], power["summary"]), ("WARNING", "SYSTEM LED: amber (PSU2 absent)"))
            self.assertEqual(supply_bays.loud(fans)["grade"], "EXCELLENT")
            self.assertEqual((supply_bays.loud(power)["grade"], supply_bays.loud(power)["issues"]), ("EXCELLENT" if table else None, []))

    def test_another_fault_stays_loud(self):
        content = sample().replace("PSU1 psu ok", "PSU1 psu bad")
        power = supply_bays.loud(parse_platform_environment(content, {"PSU2"}))
        self.assertEqual((power["grade"], power["summary"]), ("CRITICAL", "PSU1: bad; SYSTEM LED: amber (PSU2 absent)"))
        content = sample().replace("FAN1/1 fan ok", "FAN1/1 fan bad").replace("FAN1/1 ok 9000", "FAN1/1 bad 0")
        fans = supply_bays.loud(evaluate_fan_health(content, empty_bays={"PSU2"}))
        self.assertEqual((fans["grade"], fans["summary"]), ("CRITICAL", "FAN1/1: bad"))
        # Amber, and every bay has its supply
        self.assertNotIn("quiet", parse_platform_environment(sample("ok").replace("led green", "led amber"), {"PSU2"})["issues"][0])
        self.assertEqual(parse_platform_environment(sample(led="red"), {"PSU2"})["grade"], "CRITICAL")


class MarkTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.devices, self.tracking = self.root / "devices.yaml", self.root / "tracking.yaml"
        self.devices.write_text("devices:\n  192.0.2.1: leaf1 @leaf\n  192.0.2.2: leaf2 @leaf\n")

    def ask(self, **request):
        answer = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(request))), contextlib.redirect_stdout(answer):
            tracking_config.main(["save-json", "--devices", str(self.devices), "--tracking", str(self.tracking), "--changed-by", "admin"])
        return json.loads(answer.getvalue())

    def marks(self):
        return {host: sorted(bays) for host, bays in tracking_config.empty_bays(self.tracking).items()}

    def test_a_mark_comes_and_goes_and_the_rest_of_the_file_stays(self):
        revision = tracking_config.get_tracking_payload(self.devices, self.tracking)["revision"]
        self.assertTrue(self.ask(revision=revision, handed_over_switches=["leaf1"], note="rack 4")["success"])
        before = yaml.safe_load(self.tracking.read_text())["switches"]["leaf1"]
        self.assertEqual(self.ask(hostname="leaf1", bay="PSU2", empty=True), {"success": True, "message": "PSU2 of leaf1 is marked as empty from the next scan on"})
        self.assertTrue(self.ask(hostname="leaf2", bay="PSU1", empty=True)["success"])
        self.assertEqual(self.marks(), {"leaf1": ["PSU2"], "leaf2": ["PSU1"]})
        entry = yaml.safe_load(self.tracking.read_text())["switches"]["leaf1"]
        self.assertEqual({key: value for key, value in entry.items() if key != "empty_bays"}, before)
        # Handed back, and then over again: the bay is as empty as before
        payload = tracking_config.get_tracking_payload(self.devices, self.tracking)
        self.assertEqual(payload["handed_over_switches"], ["leaf1"])
        self.assertTrue(self.ask(revision=payload["revision"], handed_over_switches=["leaf2"])["success"])
        self.assertEqual(self.marks(), {"leaf1": ["PSU2"], "leaf2": ["PSU1"]})
        backup_import.validate_tracking_config(yaml.safe_load(self.tracking.read_text()))
        self.assertEqual(tracking_config._parse_tracking(tracking_config.rename_switches(self.tracking, {"leaf1": "leaf9"}).encode())["switches"]["leaf9"]["empty_bays"][:5], "PSU2=")
        self.assertIn("expected to have a supply", self.ask(hostname="leaf1", bay="PSU2", empty=False)["message"])
        self.assertEqual(self.marks(), {"leaf2": ["PSU1"]})

    def test_what_is_no_bay_or_no_switch(self):
        for wrong in ({"hostname": "leaf7"}, {"hostname": ["leaf1"]}, {"bay": "PSU2; x"}, {"bay": 2}, {"bay": "FAN1"}, {"empty": "yes"}, {"empty": None}):
            answer = self.ask(**{"hostname": "leaf1", "bay": "PSU2", "empty": True, **wrong})
            self.assertEqual((answer["success"], answer["error_code"]), (False, "tracking_validation"), wrong)
        self.assertFalse(self.tracking.exists())

    def test_a_file_that_cannot_be_read_marks_nothing(self):
        for content in ("switches: [", "switches: {leaf1: {state: no}}", "switches: {leaf1: {state: commissioning, empty_bays: PSU2}}", "switches: {leaf1: {state: commissioning, empty_bays: 'PSU2=2027-13-41T00:00:00Z'}}"):
            self.tracking.write_text(content)
            self.assertFalse(any(tracking_config.empty_bays(self.tracking).values()), content)


class PageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        Path("monitor-results/hardware-data").mkdir(parents=True)
        self.at = time.time() - 3600

    def scan(self, **switches):
        self.at += 600
        for name, content in switches.items():
            path = Path(f"monitor-results/hardware-data/{name}_hardware.txt")
            path.write_text(content)
            os.utime(path, (self.at, self.at))
        with mock.patch.object(hardware, "read_asset_snapshot", return_value=({name: "OK" for name in switches}, 0, True)), mock.patch.object(hardware, "read_collection_outcomes", return_value=None), \
                mock.patch.object(hardware, "is_current_collection", return_value=True), contextlib.redirect_stdout(io.StringIO()):
            hardware.generate_hardware_html()
        page = Path("monitor-results/hardware-analysis.html").read_text()
        self.details = json.loads(re.search(r"window\.HW_DETAILS = (.*?);</script>", page)[1])
        self.summary = json.loads(Path("monitor-results/summary/hardware-summary.json").read_text())
        return {name: row["health"] for name, row in self.details.items()}

    def test_a_new_server(self):
        for _ in range(2):
            self.assertEqual(self.scan(leaf1=sample(), leaf2=sample("ok")), {"leaf1": "WARNING", "leaf2": "EXCELLENT"})
            self.assertEqual((self.summary["warning"], self.summary["quiet_warnings"], self.summary["critical"]), (1, 1, 0))
        self.assertEqual(self.details["leaf1"]["bays"], [{"name": "PSU2", "empty": True, "marked": False}])
        self.assertEqual(self.details["leaf2"]["bays"], [])
        # The supply of leaf2 is pulled, or dies
        self.assertEqual(self.scan(leaf1=sample(), leaf2=sample()), {"leaf1": "WARNING", "leaf2": "CRITICAL"})
        self.assertEqual(self.details["leaf2"]["bays"], [{"name": "PSU2", "empty": False, "marked": False}])

    def test_a_server_that_was_updated(self):
        Path("monitor-results/hardware_history.json").write_text(json.dumps({"hardware_history": {"leaf1": [{"device": "leaf1", "timestamp": "2027-01-01T00:00:00+00:00", "overall_grade": "CRITICAL"}]}}))
        self.assertEqual(self.scan(leaf1=sample()), {"leaf1": "CRITICAL"})
        self.assertEqual(self.summary["quiet_warnings"], 0)
        Path("devices.yaml").write_text("devices:\n  192.0.2.1: leaf1 @leaf\n")
        tracking_config.mark_bay("devices.yaml", "tracking.yaml", hostname="leaf1", bay="PSU2", empty=True)
        self.assertEqual(self.scan(leaf1=sample()), {"leaf1": "WARNING"})
        self.assertEqual((self.details["leaf1"]["bays"], self.summary["quiet_warnings"]), ([{"name": "PSU2", "empty": True, "marked": True}], 1))

    def test_another_warning_beside_it_is_counted(self):
        self.scan(leaf1=sample().replace("HW_MGMT_CPU: 40.0", "HW_MGMT_CPU: 92.0"))
        self.assertEqual((self.summary["warning"], self.summary["quiet_warnings"]), (1, 0))


class MessageTests(rules.AlertSite):
    """In the mode that tells everything at once, and in the lines of the summary."""

    def said(self, content, bays):
        folder = self.root / "monitor-results"
        (folder / "hardware-data").mkdir(exist_ok=True)
        (folder / "hardware-data/leaf-01_hardware.txt").write_text(content)
        (folder / supply_bays.FILE).write_text(json.dumps({"leaf-01": {"new": True, "bays": bays}}))
        checker, before = self.alerts(), len(self.sent)
        checker.send_notification = lambda title, message, severity, device, alert_type="": (self.sent.append((severity, title, message)) or True)
        for kind in ("fan_speed", "power_supply"):
            for marker in (self.root / "alert-states").glob(f"leaf-01_{kind}.timestamp"):
                marker.write_text(str(time.time() - 3600))
        checker.check_hardware_alerts("leaf-01")
        self.assertFalse(checker.had_error)
        return [(severity, message) for severity, title, message in self.sent[before:]]

    def test_an_empty_bay_is_none_of_a_message(self):
        self.assertEqual(self.said(sample(), {"PSU1": 5, "PSU2": supply_bays.NEVER}), [])

    def test_a_supply_that_is_gone_is(self):
        told = self.said(sample(), {"PSU1": 5, "PSU2": 5})
        self.assertIn(("CRITICAL", "PSU2/FAN: absent"), told)
        # Somebody marks it: the fault is over
        self.assertIn("RECOVERED", [severity for severity, _message in self.said(sample(), {"PSU1": 5, "PSU2": supply_bays.NEVER})])


class SummaryTests(faults.Site):
    def test_it_is_no_line_of_the_summary(self):
        def lines(minute, warnings, quiet):
            return [line for _minute, _severity, text in self.scan(minute, {"hardware": {"quiet_warnings": quiet}}, stats={"hardware": {"warnings": warnings}}) for line in text if "Hardware" in line]
        self.scan(0)
        self.assertEqual(lines(10, 1, 1), [])
        self.assertEqual(lines(50, 2, 1), ["[WARNING] Hardware: 1 devices with warnings"])


if __name__ == "__main__":
    unittest.main()
