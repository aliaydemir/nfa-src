#!/usr/bin/env python3
"""The Timeline has the start and the end of a problem, not only the reports its presence.

A switch that fell silent, a failed fan or supply, a temperature over its
limit and a port that began to give errors left no trace there. "Since when?"
had no answer on any page.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import generate_hardware_html as hardware  # noqa: E402
import open_problems  # noqa: E402
from test_audit_beralert_alerts import AlertSiteTestCase, HOST  # noqa: E402
from test_hardware_fan_status import HEALTHY_FANS, REPORTED_FANS, fan_section  # noqa: E402
from test_hardware_power_status import section  # noqa: E402

GOOD = section("PSU1 psu ok\nPSU2 psu ok\nAsic-Temp-Sensor temperature ok") + fan_section(HEALTHY_FANS) + (
    "CPU ACPI temp: +50.0°C\nAsic-Temp-Sensor 60\n")


class ChangesTests(unittest.TestCase):
    def run_all(self, *samples, before=None):
        told = []
        for sample in samples:
            before, changed = open_problems.changes(before, *sample)
            told.append([(part, severity) for part, severity, _text in changed])
        return told, before

    def test_what_is_wrong_at_the_first_look_began_before_it(self):
        bad = ({"fan 1": ("critical", "x")}, set(), {"fan"})
        self.assertEqual(self.run_all(bad, bad), ([[], []], {"fan 1": {"severity": "critical", "text": "x", "now": "critical"}}))
        self.assertEqual(self.run_all(bad, ({}, {"fan 1"}, {"fan"}))[0], [[], [("fan 1", "")]])

    def test_a_kind_that_this_version_looks_at_for_the_first_time(self):
        """nvued stopped weeks ago; the first scan after the update said that it had stopped now."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "open-problems.json"
            path.write_text(json.dumps({"version": 1, "hosts": {"leaf-01": {"fan 1": {"severity": "critical", "text": "x", "now": "critical"}}, "leaf-02": {}}}))
            stopped = {"service nvued": ("warning", "nvued is not running")}
            sample = lambda found: {"leaf-01": (found, {"fan 1"}, {"fan", "service"}), "leaf-02": ({}, {"service nvued"}, {"fan", "service"})}
            self.assertEqual(open_problems.update(sample(stopped), ["leaf-01", "leaf-02"], path), {"leaf-01": [("fan 1", "", "is all right again")]})
            self.assertEqual(json.loads(path.read_text())["kinds"], ["fan", "service"])
            other = {**sample(stopped), "leaf-02": (stopped, set(), {"fan", "service"})}
            self.assertEqual(open_problems.update(other, ["leaf-01", "leaf-02"], path), {"leaf-02": [("service nvued", "warning", "nvued is not running")]})
            # Another kind of the next version
            other["leaf-01"][0]["ntp 1"] = ("warning", "x")
            self.assertEqual(open_problems.update(other, ["leaf-01", "leaf-02"], path), {})

    def test_each_part_begins_worsens_and_ends_once(self):
        warm, hot = ({"temperature CPU": (level, "x")} for level in ("warning", "critical"))
        told, left = self.run_all((warm, set(), set()), (warm, set(), set()), (hot, set(), set()), (hot, set(), set()),
                                  (warm, set(), set()), (hot, set(), set()), ({}, {"temperature CPU"}, set()), before={})
        self.assertEqual([[severity for _part, severity in changed] for changed in told],
                         [["warning"], [], ["critical"], [], [], [], [""]])
        self.assertEqual(left, {})

    def test_a_part_that_is_not_seen_is_waited_for(self):
        bad, nothing = ({"fan 1": ("critical", "x")}, set(), {"fan"}), ({}, set(), {"fan"})
        partial = ({}, set(), {"psu"})
        self.assertEqual(self.run_all(bad, partial, partial, partial, partial, nothing, nothing, nothing, before={})[0],
                         [[("fan 1", "critical")], [], [], [], [], [], [], [("fan 1", "")]])
        # Seen again in between, it was never gone
        self.assertEqual(self.run_all(bad, nothing, nothing, bad, nothing, nothing, before={})[0][1:], [[]] * 5)
        # The switch lists it and cannot read it
        self.assertEqual(self.run_all(bad, *[(*nothing, {"fan 1"})] * 9, before={})[0][1:], [[]] * 9)


class HardwareEventTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temporary.name)
        Path("monitor-results/hardware-data").mkdir(parents=True)
        self.told = 0

    def scan(self, raw, status="OK"):
        """One run over leaf-01 as given and a healthy leaf-02; returns the new events."""
        Path("assets.ini").write_text(time.strftime("Created on %Y-%m-%d %H-%M-%S\n") + (
            "DEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME STATUS LAST-SEEN\n"
            f"leaf-01 192.0.2.1 aa S1 M1 R1 2d {status} now\nleaf-02 192.0.2.2 ab S2 M1 R1 2d OK now\n"))
        for host, text in (("leaf-01", raw), ("leaf-02", GOOD)):
            path = Path(f"monitor-results/hardware-data/{host}_hardware.txt")
            path.unlink(missing_ok=True)
            if text:
                path.write_text(text)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            hardware.generate_hardware_html()
        self.assertNotIn("events not published", output.getvalue())
        events = json.loads(Path("monitor-results/events/system.json").read_text())["events"]
        # Two runs of this test are within one second: the kind and the part tell them apart
        Path("monitor-results/events/system.json").unlink()
        return sorted((event["device"], event["object"], event["kind"], event["severity"], event["detail"]) for event in events)

    def test_parts_and_the_switch_itself(self):
        self.assertEqual(self.scan(GOOD), [])
        broken = (GOOD.replace(HEALTHY_FANS, REPORTED_FANS).replace("PSU2 psu ok", "PSU2 psu bad")
                  .replace("CPU ACPI temp: +50.0", "CPU ACPI temp: +97.0"))
        self.assertEqual(self.scan(broken), [
            ("leaf-01", "CPU", "hardware-problem", "critical", "CPU temperature 97 °C"),
            ("leaf-01", "FAN3/1", "hardware-problem", "critical", "FAN3/1: absent"),
            ("leaf-01", "PSU2", "hardware-problem", "critical", "PSU2: bad")])
        self.assertEqual(self.scan(broken), [])
        self.assertEqual(self.scan("", "UNREACHABLE"), [
            ("leaf-01", "system", "device-silent", "critical", "leaf-01 does not answer: ping and SSH failed")])
        self.assertEqual(self.scan("", "SSH-FAILED"), [])
        self.assertEqual(self.scan(broken.replace("PSU2 psu bad", "PSU2 psu ok")), [
            ("leaf-01", "PSU2", "hardware-recovered", "info", "PSU2 is all right again"),
            ("leaf-01", "system", "device-answers", "info", "leaf-01 answers again")])
        self.assertEqual([event[1:3] for event in self.scan(GOOD)],
                         [("CPU", "hardware-recovered"), ("FAN3/1", "hardware-recovered")])

    def test_a_sensor_without_a_reading_and_a_temperature_at_its_limit(self):
        self.scan(GOOD)
        sensor = "Asic-Temp-Sensor temperature "
        self.assertEqual([event[1:4] for event in self.scan(GOOD.replace(sensor + "ok", sensor + "critical"))],
                         [("Asic-Temp-Sensor", "hardware-problem", "critical")])
        for _scan in range(4):
            self.assertEqual(self.scan(GOOD.replace(sensor + "ok", sensor + "bad")), [])
        self.assertEqual([event[1:3] for event in self.scan(GOOD)], [("Asic-Temp-Sensor", "hardware-recovered")])
        _excellent, limit, _critical = hardware.HARDWARE_THRESHOLDS["cpu_temp_c"]
        told = [[event[1:4] for event in self.scan(GOOD.replace("CPU ACPI temp: +50.0", f"CPU ACPI temp: +{limit + over}"))]
                for over in (0.5, -0.5, 0.5, -2.5, 0.5, -3.5)]
        self.assertEqual(told, [[("CPU", "hardware-problem", "warning")], [], [], [], [], [("CPU", "hardware-recovered", "info")]])

    def test_a_disk_at_its_limit(self):
        def disk(used):
            return GOOD + f"DISK_USE: / {used}\nCLOCK: yes ntpd 99999\n"
        self.scan(disk(60))
        told = [[event[1:3] for event in self.scan(disk(used))] for used in (90, 89, 90, 88, 89, 87, 96, 94, 86)]
        self.assertEqual(told, [[("/", "hardware-problem")], [], [], [], [], [], [("/", "hardware-problem")], [], [("/", "hardware-recovered")]])

    def test_what_is_open_and_what_the_newest_sample_shows(self):
        def disk(used):
            return GOOD + f"DISK_USE: / {used}\nCLOCK: yes ntpd 99999\n"
        def now():
            parts = json.loads(Path("monitor-results/open-problems.json").read_text())["hosts"]["leaf-01"]
            return {part: (was["severity"], was["now"]) for part, was in parts.items()}
        shown = []
        for sample in ((disk(97),), (disk(91),), (disk(88),), ("", "UNREACHABLE")):
            self.scan(*sample)
            shown.append(now())
        self.assertEqual(shown, [{"disk /": ("critical", "critical")}, {"disk /": ("critical", "warning")}, {"disk /": ("critical", "warning")},
                                 {"disk /": ("critical", None), "switch": ("critical", "critical")}])
        # A switch the asset scan does not name was not looked at
        open_problems.update({}, ["leaf-01"])
        self.assertEqual(now(), {"disk /": ("critical", None), "switch": ("critical", None)})

    def test_an_update_of_nfa_tells_no_old_problem_as_new(self):
        self.assertEqual(self.scan(GOOD.replace("PSU2 psu ok", "PSU2 psu bad")), [])
        for damaged in ("", "[]", '{"hosts": {"leaf-01": 3}}'):
            Path("monitor-results/open-problems.json").write_text(damaged)
            self.assertEqual(self.scan(GOOD.replace("PSU2 psu ok", "PSU2 psu bad")), [])
        self.assertEqual([event[1:3] for event in self.scan(GOOD)], [("PSU2", "hardware-recovered")])


class LinkErrorEventTests(AlertSiteTestCase):
    def scan(self, *counters, raw=None, symbols=0):
        if raw is not None:
            (self.results / "ber-data").mkdir(exist_ok=True)
            (self.results / f"ber-data/{HOST}_l1_show.txt").write_text(
                f"Port:  swp1\n  phy_symbol_errors : {symbols}\n  raw_ber_magnitude : -7\n  raw_ber_coef : {raw}\n"
                "  effective_ber_magnitude : -15\n  effective_ber_coef : 0\n")
        self.collect_ber({"swp1": counters})
        path = self.results / "events/ber.json"
        events = json.loads(path.read_text())["events"]
        path.unlink()
        return [(event["object"], event["kind"], event["severity"], event["detail"]) for event in events]

    def test_a_port_begins_to_give_errors_and_stops(self):
        million = 1_000_000
        self.assertEqual(self.scan(0, 0, 0, 0), [])
        self.assertEqual(self.scan(million, 0, 0, 0), [])
        self.assertEqual(self.scan(2 * million, 0, 50, 0),
                         [("swp1", "link-errors", "warning", "1 in 20,001 received frames with errors")])
        self.assertEqual(self.scan(2 * million + 100, 0, 50, 0), [])      # too little traffic to tell
        self.assertEqual(self.scan(3 * million, 0, 5050, 0),
                         [("swp1", "link-errors", "critical", "1 in 201 received frames with errors")])
        self.assertEqual(self.scan(4 * million, 0, 5100, 0), [])          # less, but still
        self.assertEqual(self.scan(4 * million, 0, 5100, 0), [])          # the link is down
        self.assertEqual(self.scan(5 * million, 0, 5100, 0),
                         [("swp1", "link-errors-ended", "info", "No new errors in a complete sample")])

    def kinds(self, *samples):
        """The kinds and severities that each scan put on the Timeline."""
        return [[event[1:3] for event in self.scan(*counters, **link)] for counters, link in samples]

    def test_a_port_at_the_limit_begins_once_and_ends_when_it_is_clean(self):
        million, errors, samples = 1_000_000, 0, []
        for scan, new in enumerate((0, 0, 11, 9, 12, 3, 150, 40, 160, 9, 0)):
            errors += new
            samples.append(((scan * million, 0, errors, 0), {}))
        self.assertEqual(self.kinds(*samples), [
            [], [], [("link-errors", "warning")], [], [], [], [("link-errors", "critical")], [], [], [],
            [("link-errors-ended", "info")]])

    def test_the_bit_error_rate_at_its_limit_and_the_odd_symbol_error(self):
        # The warning limit of the raw rate is 1e-6: 10 of the unit used here
        rates = (2, 2, 11, 9, 11, 8, 12, 4, 3)
        self.assertEqual(self.kinds(*(((scan * 5000, 0, 0, 0), {"raw": raw}) for scan, raw in enumerate(rates))),
                         [[], [], [("link-errors", "warning")], [], [], [], [], [("link-errors-ended", "info")], []])
        self.assertEqual(self.kinds(*(((scan * 5000, 0, 0, 0), {"raw": 3, "symbols": symbols})
                                      for scan, symbols in enumerate((0, 1, 1, 4, 4), start=9))), [[]] * 5)

    def test_steady_symbol_errors_do_not_begin_with_an_update(self):
        link = lambda scan: ((scan * 5000, 0, 0, 0), {"raw": 2, "symbols": 2000 * scan})
        self.assertEqual(self.kinds(link(0), link(1), link(2)), [[], [], []])
        path = self.results / f"ber-history/{HOST}.json"
        shard = json.loads(path.read_text())
        self.assertEqual([entry.pop("problem", None) for entry in shard["history"][f"{HOST}:swp1"]], [None, "critical", "critical"])
        path.write_text(json.dumps(shard))
        self.assertEqual(self.kinds(link(3)), [[]])

    def test_what_an_older_version_showed_in_a_small_sample_does_not_begin_with_the_update(self):
        bad = {"raw": 500}
        self.assertEqual(self.kinds(((0, 0, 0, 0), {"raw": 2}), ((5000, 0, 0, 0), {"raw": 2}), ((5100, 0, 0, 0), bad)),
                         [[], [], [("link-errors", "critical")]])
        path = self.results / f"ber-history/{HOST}.json"
        shard = json.loads(path.read_text())
        last = shard["history"][f"{HOST}:swp1"][-1]
        self.assertEqual((last["sample_status"], last.pop("problem"), last.pop("kept_grade")[0]), ("insufficient_traffic", "critical", "critical"))
        path.write_text(json.dumps(shard))
        self.assertEqual(self.kinds(((5200, 0, 0, 0), bad)), [[]])

    def test_what_was_wrong_before_it_was_measured_is_not_new(self):
        million = 1_000_000
        # The first complete sample of a port, and a worse one after it
        self.assertEqual(self.kinds(((0, 0, 0, 0), {}), ((400, 0, 4, 0), {"raw": 2}), ((million, 0, 60, 0), {"raw": 2}),
                                    ((2 * million, 0, 2000, 0), {"raw": 2})), [[], [], [], [("link-errors", "critical")]])
        # Up to 0.1.83 the history had the errors of a sample without their share
        path = self.results / f"ber-history/{HOST}.json"
        shard = json.loads(path.read_text())
        for entry in shard["history"][f"{HOST}:swp1"]:
            for key in ("problem", "frame_error_share", "frame_error_side"):
                entry.pop(key, None)
            entry["grade"] = "good"
        path.write_text(json.dumps(shard))
        self.assertEqual(self.kinds(((3 * million, 0, 4000, 0), {"raw": 2}), ((4 * million, 0, 6000, 0), {"raw": 2}),
                                    ((5 * million, 0, 6000, 0), {"raw": 2})), [[], [], [("link-errors-ended", "info")]])


if __name__ == "__main__":
    unittest.main()
