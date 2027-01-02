#!/usr/bin/env python3
"""A switch whose temperature, memory, load or disk stands at its limit is told once.

Such a value passes its limit both ways all day. One switch was a new summary
every half hour in the default mode, 30 critical messages a day when it stood
at a critical temperature, and 49 messages in the immediate mode.
"""

import contextlib
import io
import json
import os
import random
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import generate_hardware_html as hardware  # noqa: E402
from test_alert_delivery_rules import HOST, AlertSite  # noqa: E402
from test_hardware_fan_status import HEALTHY_FANS, fan_section  # noqa: E402
from test_hardware_power_status import section  # noqa: E402

def sample(cpu=50, asic=60, memory=40, load=0.2, disk=30):
    """A switch with four cores, in the form of the collector."""
    return section("PSU1 psu ok\nPSU2 psu ok\nAsic-Temp-Sensor temperature ok") + fan_section(HEALTHY_FANS) + (
        f"HW_MGMT_THERMAL:\nHW_MGMT_ASIC: {asic}\nHW_MGMT_CPU: {cpu}\n"
        f"MEM_KB:1000000 {1000000 - round(memory * 10000)}\n"
        f"CPU_INFO:\n0.10 {load * 4:.2f} 0.10 1/200 1234\nCPU_CORES: 4\n"
        f"UPTIME_SECONDS:900000\nDISK_USE: / 30\nDISK_USE: /var {disk:.0f}\nCLOCK: yes chronyd 900000\n")


# The value, its warning and its critical limit
VALUES = {"cpu": (90, 95), "asic": (95, 105), "memory": (90, 95), "disk": (90, 95), "load": (1.0, 1.5)}


def margin(name, limit):
    """How far inside a limit a grade ends."""
    return limit / 10 if name == "load" else 3


def collect(folder, now, text):
    """One collection of the switch and its Hardware page, as in every scan: the alerts read both."""
    (folder / "monitor-results" / "hardware-data").mkdir(parents=True, exist_ok=True)
    (folder / "assets.ini").write_text(
        time.strftime("Created on %Y-%m-%d %H-%M-%S\n", time.localtime(now)) +
        "DEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME STATUS LAST-SEEN\n"
        f"{HOST} 192.0.2.1 aa S1 M1 R1 2d OK now\n")
    raw = folder / "monitor-results" / "hardware-data" / f"{HOST}_hardware.txt"
    raw.write_text(text)
    for path in (folder / "assets.ini", raw):
        os.utime(path, (now, now))
    before = os.getcwd()
    os.chdir(folder)
    try:
        with contextlib.redirect_stdout(io.StringIO()), mock.patch("time.time", lambda: now):
            hardware.generate_hardware_html()
    finally:
        os.chdir(before)


class GradeTests(unittest.TestCase):
    KEYS = {"cpu": "cpu_temp_c", "asic": "asic_temp_c", "memory": "memory_percent", "load": "load_per_core"}

    def test_a_grade_is_kept_only_near_the_limit_that_gave_it(self):
        chance, rank = random.Random(3), {None: 0, "EXCELLENT": 0, "GOOD": 0, "WARNING": 1, "CRITICAL": 2}
        for name, key in self.KEYS.items():
            warning, critical = VALUES[name]
            near = {"WARNING": warning - margin(name, warning), "CRITICAL": critical - margin(name, critical)}
            told = None
            for _scan in range(4000):
                value = chance.uniform(warning * 0.8, critical * 1.1)
                plain, grade = hardware.grade_high_is_bad(value, key), hardware.grade_high_is_bad(value, key, told)
                # Never better than the value says, never worse than it was, and held as long as it is near and no longer
                wanted = max((plain, *(was for was, limit in near.items() if rank[told] >= rank[was] and value >= limit)),
                             key=rank.get)
                self.assertEqual(rank[grade], rank[wanted], (name, value, told, grade))
                if not rank[grade]:
                    self.assertEqual(grade, plain)
                told = grade

    def test_a_limit_that_an_administrator_moved_far_from_the_other(self):
        """A tenth of the critical limit was the whole way from the warning to zero: a warning for ever."""
        with mock.patch.dict(hardware.HARDWARE_THRESHOLDS, load_per_core=(0.7, 1.0, 10.0)):
            grades, told = [], None
            for load in (1.05, 0.95, 0.89, 0.0):
                told = hardware.grade_high_is_bad(load, "load_per_core", told)
                grades.append(told)
        self.assertEqual(grades, ["WARNING", "WARNING", "GOOD", "EXCELLENT"])

    def test_the_efficiency_of_a_supply(self):
        grades, told = [], None
        for value in (85, 79.5, 80.5, 82.9, 79, 83.1, 80, 29, 31, 32.9, 33.1, 79, 81, 84):
            told = hardware.grade_low_is_bad(value, "psu_efficiency_percent", told)
            grades.append(told)
        self.assertEqual(grades, ["GOOD", "WARNING", "WARNING", "WARNING", "WARNING", "GOOD", "GOOD",
                                  "CRITICAL", "CRITICAL", "CRITICAL", "WARNING", "WARNING", "WARNING", "GOOD"])

    def test_a_reading_that_is_missing(self):
        for told in (None, "WARNING", "CRITICAL"):
            self.assertIsNone(hardware.grade_high_is_bad(None, "cpu_temp_c", told))
            self.assertIsNone(hardware.grade_low_is_bad(None, "psu_efficiency_percent", told))


class PageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.now = time.time() - 40 * 600

    def scan(self, text, again=False):
        """(status of the switch, its dots) after one more collection."""
        self.now += 0 if again else 600
        collect(self.folder, self.now, text)
        page = (self.folder / "monitor-results/hardware-analysis.html").read_text()
        row = re.search(rf'<tr class="hw-row" data-device-key="{HOST}" data-status="(\w+)".*?</tr>', page, re.S)
        return row[1], re.findall(r'status-dot \w+" title="([^"]*)"', row[0])

    def last(self):
        return json.loads((self.folder / "monitor-results/hardware_history.json").read_text())["hardware_history"][HOST][-1]

    def test_every_value_at_both_limits(self):
        for name, (warning, critical) in VALUES.items():
            step = 0.05 if name == "load" else 1
            low, high = margin(name, warning), margin(name, critical)
            with self.subTest(name):
                self.assertIn(self.scan(sample())[0], ("excellent", "good"))
                self.assertNotIn("grades", self.last())
                shown = [self.scan(sample(**{name: value}))[0] for value in (
                    warning, warning - step, warning - low, critical, critical - high, critical - high - step,
                    warning - low, warning - low - step)]
                self.assertEqual(shown[:7], ["warning"] * 3 + ["critical"] * 2 + ["warning"] * 2, shown)
                self.assertIn(shown[7], ("excellent", "good"))
                self.assertNotIn("grades", self.last())

    def test_a_critical_value_that_falls_near_the_warning_limit(self):
        """96, 89 and 90 degrees were Critical, Good and Warning: one message more for the same way down."""
        self.assertEqual([self.scan(sample(cpu=value))[0] for value in (96, 89, 90, 88, 86)],
                         ["critical", "warning", "warning", "warning", "good"])

    def test_the_page_says_why_a_value_inside_its_limit_has_a_dot(self):
        self.scan(sample())
        self.assertEqual(self.scan(sample(cpu=90))[1], ["Warning"])
        self.assertEqual(self.scan(sample(cpu=89))[1], ["Warning, still near its limit"])
        self.assertEqual(self.scan(sample(cpu=89, disk=90))[1], ["Warning, still near its limit", "Warning"])
        self.assertEqual(self.scan(sample(cpu=60, disk=88))[1], ["Warning, still near its limit"])
        self.scan(sample(load=1.0))
        self.assertRegex(self.scan(sample(load=0.92))[1][0], r"0\.92/core, still near its limit$")
        self.assertEqual(self.scan(sample())[1], [])

    def test_the_critical_limit_that_setup_asks_for_counts(self):
        """It asks for this one alone: 85 was refused beside the warning of 90 that NFA comes with, and in the file both were dropped."""
        from hardware_environment import metric_thresholds
        for chosen, limits in (({}, (60, 90, 95)), ({"cpu_temp_critical": 85, "cpu_temp_warning": 90}, (60, 80, 85)),
                               ({"cpu_temp_critical": 85, "cpu_temp_warning": 75}, (60, 75, 85)), ({"cpu_temp_critical": 100}, (60, 90, 100)),
                               ({"cpu_temp_critical": 62, "cpu_temp_warning": 90}, (56, 57, 62)), ({"cpu_temp_critical": 3, "cpu_temp_warning": 90}, (60, 90, 95))):
            self.assertEqual(metric_thresholds(chosen, "cpu_temp"), limits, chosen)

    def test_one_value_does_not_hold_the_grade_that_another_gave(self):
        self.scan(sample(asic=106, cpu=93))
        self.assertEqual(self.last()["grades"], {"asic_temp_c": "CRITICAL", "cpu_temp_c": "WARNING"})
        self.assertEqual(self.scan(sample(asic=60, cpu=93))[0], "warning")

    def test_a_second_analysis_of_the_same_collection(self):
        self.scan(sample(memory=90))
        self.assertEqual(self.scan(sample(memory=89))[0], "warning")
        self.assertEqual(self.scan(sample(memory=89), again=True)[0], "warning")
        self.assertIn(self.scan(sample(memory=70))[0], ("excellent", "good"))
        self.assertIn(self.scan(sample(memory=89), again=True)[0], ("excellent", "good"))

    def test_a_limit_that_the_administrator_raised_ends_the_grade_of_the_old_one(self):
        """92 degrees and a limit of 94 instead of 90: near the new limit, and a warning for ever."""
        for told, now in (((92, "warning"), (92, "good")), ((96, "critical"), (96, "warning"))):
            self.scan(sample())
            self.assertEqual(self.scan(sample(cpu=told[0]))[0], told[1])
            with mock.patch.dict(hardware.HARDWARE_THRESHOLDS, cpu_temp_c=(65, 94, 98)):
                # Of the other values nothing is forgotten
                self.assertEqual(self.scan(sample(cpu=now[0], memory=91))[0], "warning")
                self.assertEqual(self.last()["grades"].get("cpu_temp_c", "good").lower(), now[1])
                self.assertEqual(self.scan(sample(cpu=now[0], memory=89))[1][-1], "Warning, still near its limit")
                # and the new limit holds its own
                self.assertEqual(self.scan(sample(cpu=95))[0], "warning")
                self.assertEqual(self.scan(sample(cpu=92))[1], ["Warning, still near its limit"])

    def test_a_damaged_history(self):
        for damaged in ({}, [], [3], [{"grades": 3}], [{"grades": {"cpu_temp_c": 7, "disk /var": ["x"]}}], None):
            results = self.folder / "monitor-results"
            results.mkdir(exist_ok=True)
            (results / "hardware_history.json").write_text(json.dumps({"hardware_history": {HOST: damaged}}))
            self.assertIn(self.scan(sample(cpu=74, disk=89))[0], ("excellent", "good"))


class AlertTests(AlertSite):
    def setUp(self):
        super().setUp()
        self.now = 1.8e9

    def scan(self, *samples, bypass=False, change=str):
        """The messages of these collections, ten minutes apart."""
        self.sent.clear()
        for values in samples:
            self.now += 600
            collect(self.root, self.now, change(sample(**values)))
            with mock.patch("time.time", lambda: self.now), contextlib.redirect_stdout(io.StringIO()):
                checker = self.alerts()
                if bypass:
                    checker.config["alert_strategy"] = {"always_immediate": ["cpu_temp_critical", "asic_temp_critical"]}
                    checker.check_always_immediate_alerts([HOST])
                else:
                    checker.check_hardware_alerts(HOST)
                    checker.check_system_alerts(HOST)
            self.assertFalse(checker.had_error)
        return [severity for severity, _title, _device in self.sent]

    def test_a_day_at_a_limit(self):
        chance = random.Random(1)
        for name, (warning, critical) in VALUES.items():
            for limit, expected in ((warning, ["WARNING"]), (critical, ["WARNING", "CRITICAL"])):
                with self.subTest(name, limit=limit):
                    step = margin(name, limit) / 3
                    self.scan(*[{}] * 5)
                    told = self.scan({name: limit - step}, *(
                        {name: limit + chance.choice((-1, 0, 0, 1)) * step} for _scan in range(24)))
                    self.assertEqual(told, expected)
                    # From there it ends once, four scans later at the latest
                    self.assertEqual(self.scan(*[{name: warning - margin(name, warning) - step}] * 5), ["RECOVERED"])

    def test_the_message_that_is_sent_at_once_in_the_default_mode(self):
        chance = random.Random(2)
        for name in ("cpu", "asic"):
            critical = VALUES[name][1]
            self.scan(*[{}] * 5, bypass=True)
            told = self.scan(*({name: critical + chance.choice((-1, 0, 1))} for _scan in range(24)), bypass=True)
            self.assertEqual(told, ["CRITICAL"])
            self.assertEqual(self.scan(*[{}] * 5, bypass=True), ["RECOVERED"])

    def test_a_value_that_came_back_while_the_recovery_waited(self):
        """The recovery waits for half an hour. A value just inside its limit is no new alert then."""
        for name, inside in (("cpu", 73), ("memory", 78), ("disk", 88), ("load", 0.92)):
            with self.subTest(name):
                self.scan(*[{}] * 8)        # the value before this one came back, so its end takes an hour
                self.assertEqual(self.scan({name: VALUES[name][0]}, {}, {name: inside}), ["WARNING"])
                self.assertEqual(self.scan({name: inside}, {name: inside}), ["RECOVERED"])
                # and the limit itself is one
                self.assertEqual(self.scan(*[{name: VALUES[name][0]}] * 4), ["WARNING"])

    def test_a_value_that_comes_and_goes(self):
        """What a job of every twenty minutes does to the CPU: 72 messages a day, in the default mode as well."""
        for name, (warning, critical) in VALUES.items():
            for bypass in (False, True) if name in ("cpu", "asic") else (False,):
                with self.subTest(name, bypass=bypass):
                    self.scan(*[{}] * 8, bypass=bypass)
                    high = {name: critical + margin(name, critical)}
                    self.assertEqual(self.scan(*[high, {}] * 12, bypass=bypass), ["CRITICAL"])
                    self.assertEqual(self.scan(*[{}] * 6, bypass=bypass), ["RECOVERED"])
                    # A warning for some hours, and critical again: that is news
                    self.now += 6 * 3600
                    between = [{name: warning}] * 12
                    self.assertEqual(self.scan(high, *between, high, bypass=bypass), ["CRITICAL", "CRITICAL"] if bypass else ["CRITICAL", "WARNING", "CRITICAL"])
                    self.scan(*[{}] * 8, bypass=bypass)

    def test_a_warning_that_comes_and_goes_after_the_critical_one(self):
        """In the default mode only "critical" goes out at once. Its end waited for as long as the CPU got warm now and then."""
        for name in ("cpu", "asic"):
            warning, critical = VALUES[name]
            self.scan(*[{}] * 8, bypass=True)
            for critical_ones in ([{name: critical}], [{name: critical}, {}] * 6):
                self.assertEqual(self.scan(*critical_ones, bypass=True), ["CRITICAL"])
                self.assertEqual(self.scan(*[{name: warning}, {}] * 6, bypass=True), ["RECOVERED"])
                self.now += 7 * 3600

    def test_two_disks_have_a_grade_each(self):
        """/ is critical and is emptied, /var beside it was a warning and is no more than that."""
        def root(used):
            return lambda text: text.replace("DISK_USE: / 30", f"DISK_USE: / {used}")
        self.scan(*[{}] * 5)
        self.assertEqual(self.scan({"disk": 93}, change=root(96)), ["CRITICAL"])
        self.assertEqual(self.scan(*[{"disk": 93}] * 5, change=root(40)), ["WARNING"])
        # At its own limit beside a critical one it is no news either
        self.assertEqual(self.scan({"disk": 90}, change=root(96)), ["CRITICAL"])
        self.assertEqual(self.scan(*({"disk": 90 - n % 2} for n in range(12)), change=root(96)), [])

    def test_a_full_disk_beside_a_clock_that_fails(self):
        """The disk of an open alert is still named when something else changes it."""
        self.scan({}, {"disk": 90})
        self.now += 7200
        collect(self.root, self.now, sample(disk=88).replace("CLOCK: yes chronyd", "CLOCK: yes none"))
        messages = []
        with mock.patch("time.time", lambda: self.now), contextlib.redirect_stdout(io.StringIO()):
            checker = self.alerts()
            checker.send_notification = lambda title, message, *rest: messages.append(message) or True
            checker.check_system_alerts(HOST)
        self.assertEqual(messages, ["disk /var is 88% full; no time service sets the clock"])

    def test_a_message_says_why_it_names_a_value_inside_its_limit(self):
        """The message waits for half an hour. 88 degrees were "High" then, with a threshold of 90."""
        messages, alerts = [], self.alerts

        def recording():
            checker = alerts()
            send = checker.send_notification
            checker.send_notification = lambda title, message, *rest: messages.append(message) or send(title, message, *rest)
            return checker
        self.alerts = recording
        for name, over, at, inside, limit in (
                ("cpu", 96, 91, 88, r"88\.0°C \({}threshold: 90°C\)$"), ("memory", 96, 91, 87, r"87\.0% \({}threshold: 90%\)$"),
                ("load", 1.6, 1.2, 0.92, r"; {}warning threshold: 1/core$")):
            for value, near in ((inside, "still near the "), (at, "")):
                with self.subTest(name, value=value):
                    self.scan(*[{}] * 8)
                    self.assertEqual(self.scan({name: over}), ["CRITICAL"])
                    messages.clear()
                    self.assertEqual(self.scan({name: at}, *[{name: value}] * 4), ["WARNING"])
                    self.assertRegex(messages[0], limit.format(near).replace("88", f"{value:g}").replace("87", f"{value:g}"))

    def test_without_a_page_every_value_counts_by_its_limits(self):
        self.scan({}, {"cpu": 90})
        for damaged in (None, "", "[]", '{"hardware_history": 3}'):
            history = self.root / "monitor-results" / "hardware_history.json"
            history.unlink(missing_ok=True) if damaged is None else history.write_text(damaged)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self.alerts()._page_grades(HOST), {})


if __name__ == "__main__":
    unittest.main()
