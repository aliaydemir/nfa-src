#!/usr/bin/env python3
"""A switch that calls itself "Not OK" was green in NFA when the reason was one that no page knew.

`nv show system health` names them: the service that turns the fans up as the switch gets hot, the
one that reads the sensors, a voltage, an ASIC that started again because it was too hot. What NFA
judges itself is no second row, and on a virtual switch half of these services do not run at all.
"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import generate_hardware_html as hardware  # noqa: E402
import test_alert_delivery_rules as rules  # noqa: E402
from hardware_environment import END, SOURCE, START, follow_own_verdicts, judge_own_verdict, own_verdict  # noqa: E402
from test_a_service_that_does_not_run import STOPPED, sample  # noqa: E402

ROWS = {"FAN1/1": "fan", "CPU-Core-Sensor-0": "temperature", "PSU1": "psu", "PMIC-1-ASIC-VCORE-(out1)": "voltage", "PSU-1-12V-RAIL-OUT": "voltage"}
# The example of NVIDIA's manual for 5.14, a virtual switch
DOCUMENTED = {"ASIC": "Not OK", "forwarding": "active (running) since Thu 2025-04-17 10:56:57 UTC; 58min ago", "hw-management": "inactive",
              "hw-management-sync": "inactive", "hw-management-tc": "inactive", "mft": "inactive", "rasdaemon": "inactive", "process": "Not OK"}


def health(reasons=None, status=None, virtual="none", **services):
    """What a scan reads of a switch: its table of parts, its services and its own verdict."""
    table = "".join(f"{name:<28} {kind:<14} ok\n" for name, kind in ROWS.items())
    answer = json.dumps({"issues": {name: {"issue": state} for name, state in (reasons or {}).items()}, "status": status or ("Not OK" if reasons else "OK"), "status-led": "green"}, indent=2)
    return (f"PLATFORM_VIRT: {virtual}\n{START}\n{SOURCE}OK\nName  Type  State\n----  ----  -----\n{table}{END}\n===SYSTEM_HEALTH_START===\n{answer}\n===SYSTEM_HEALTH_END===\n" + sample(**services))


class ReasonTests(unittest.TestCase):
    def test_what_nfa_does_not_judge_itself(self):
        for reasons, found in (
                ({}, {}),
                ({"hw-management-tc": "inactive", "process": "Not OK"}, {"hw-management-tc": "hw-management-tc is inactive"}),
                ({"rasdaemon": "failed", "smond": "activating"}, {"rasdaemon": "rasdaemon is failed", "smond": "smond is activating"}),
                # Each of these has a row of its own in NFA
                (dict.fromkeys(("routing", "nvue", "lldpd", "rsyslog", "disk", "var-log", "memory", "cpu", "transceiver", "FAN1/1", "PSU1", "CPU-Core-Sensor-0"), "bad"), {}),
                # A voltage: healthy switches of at least seven models have one that is "failed"
                (dict.fromkeys(("PMIC-1-ASIC-VCORE-(out1)", "PSU-1-12V-RAIL-OUT", "PMIC-12-COMEX-VCORE-OUT1", "VIN", "VOUT1", "DPS460-I2C-10-58-VIN"), "failed"), {}),
                # Parts that the table of this scan does not have, by their name
                ({"FAN9/2": "absent", "PSU2/FAN": "bad", "Ambient-Port-Side-Temp": "high", "leakage3": "leak"}, {}),
                ({"ASIC": "Not OK[(Thermal Reset)]"}, {"ASIC": "ASIC: Thermal Reset"}),
                ({"ASIC": "Not OK"}, {"ASIC": "ASIC: Not OK"}),
                ({"a-service-of-5.21": "inactive"}, {"a-service-of-5.21": "a-service-of-5.21 is inactive"}),
                # NVUE prints the state of switchd for the SDK below it
                ({"forwarding": "active (running) since Tue 2026-09-29 14:36:55 UTC; 1 day 21h ago"}, {"forwarding": "sx_sdk is not running"}),
                ({"forwarding": "failed"}, {"forwarding": "sx_sdk is failed"})):
            with self.subTest(**reasons):
                self.assertEqual(own_verdict(health(reasons)), found)

    def test_what_healthy_switches_say(self):
        """The control of the fans where liquid cools the switch, and why it started the last time, months ago."""
        hot = {"ASIC": "Not OK[(Thermal Reset)]"}
        self.assertEqual([len(own_verdict(re.sub(r"UPTIME_SECONDS:\d+", f"UPTIME_SECONDS:{seconds}", health(hot)))) for seconds in (600, 86000, 87000, 9000000)], [1, 1, 0, 0])
        # 5.10 to 5.12: the light is green, and issues stand beside it
        self.assertEqual([len(own_verdict(health({"smond": "failed"}, status=status))) for status in ("OK", "not OK")], [0, 1])
        cooled = health({"hw-management-tc": "inactive", "smond": "failed"})
        self.assertEqual(sorted(own_verdict(cooled)), ["hw-management-tc", "smond"])
        self.assertEqual(sorted(own_verdict(re.sub(r"(?m)^FAN1/1 .*\n", "", cooled))), ["smond"])

    def test_switchd_that_does_not_run_is_told_once(self):
        self.assertEqual(own_verdict(health({"forwarding": "inactive (dead) since Tue"}, switchd=STOPPED)), {})

    def test_a_virtual_switch(self):
        """The laboratories of 5.13 to 5.17: six reasons on each switch, none of them a fault."""
        self.assertEqual(own_verdict(health(DOCUMENTED, virtual="kvm")), {})
        self.assertEqual(sorted(own_verdict(health(DOCUMENTED))), ["ASIC", "forwarding", "hw-management", "hw-management-sync", "hw-management-tc", "mft", "rasdaemon"])

    def test_no_answer_is_no_verdict(self):
        for text in ("", health(status="N/A"), health().replace("===SYSTEM_HEALTH_END===", ""), "===SYSTEM_HEALTH_START===\nError: nvued\n===SYSTEM_HEALTH_END===\n",
                     "===SYSTEM_HEALTH_START===\n===SYSTEM_HEALTH_END===\n", "===SYSTEM_HEALTH_START===\n[]\n===SYSTEM_HEALTH_END===\n"):
            self.assertIsNone(own_verdict(text))
        self.assertEqual(own_verdict(health(status="not OK")), {})      # 5.10 to 5.12 write it so

    def test_the_question_to_the_switch(self):
        """From 5.10 on, and not when nvued has just given no answer: each more would be one more wait."""
        script = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
        start = script.index('        case "$_nfa_release" in')
        part = script[start:script.index("        esac\n", start) + len("        esac\n")]
        self.assertNotIn("'", part)
        for release, environment, asked in (("5.19.0", 0, 1), ("5.10.0", 0, 1), ("5.10.0.0001", 0, 1), ("5.20.0", 0, 1), ("6.0.0", 0, 1), ("5.9.4", 0, 0), ("5.0.0", 0, 0), ("5.1.0", 0, 0), ("", 0, 0),
                                            ("5.19.0", 124, 0), ("5.19.0", 1, 0)):
            said = subprocess.run(["bash", "-c", f'_nfa_run_bounded() {{ echo "$*"; }}; _nfa_release={release}; _environment_status={environment}\n{part}'], capture_output=True, text=True)
            self.assertEqual((said.stdout, said.stderr), ("===SYSTEM_HEALTH_START===\nnv show system health -o json\n===SYSTEM_HEALTH_END===\n" * asked, ""), release)


class TwoScansTests(unittest.TestCase):
    TC = {"hw-management-tc": "inactive"}

    def scans(self, *looks):
        """looks: (minute, reasons or None for a switch that was not read). Returns what counts after each."""
        kept, told = {}, []
        for minute, reasons in looks:
            samples = {} if reasons is None else {"leaf-01": (minute * 60, health(reasons))}
            kept = follow_own_verdicts(samples, kept, ["leaf-01"])
            told.append(None if reasons is None else judge_own_verdict(health(reasons), kept.get("leaf-01"))["summary"])
        return told

    def test_a_reason_counts_when_a_second_scan_sees_it(self):
        well, bad = "The switch calls itself healthy", "The switch says: hw-management-tc is inactive"
        self.assertEqual(self.scans((0, {}), (10, self.TC), (20, self.TC), (30, self.TC), (40, {})), [well, well, bad, bad, well])
        self.assertEqual(self.scans((10, self.TC), (20, {}), (30, self.TC), (40, {})), [well] * 4)
        self.assertEqual(self.scans((10, self.TC), (11, self.TC), (20, self.TC)), [well, well, bad])        # two looks at one moment
        # Not read in between: it begins anew, and what was told stays
        self.assertEqual(self.scans((10, self.TC), (20, None), (30, self.TC), (40, self.TC), (50, None), (60, self.TC)), [well, None, well, bad, None, bad])
        self.assertEqual(self.scans((10, self.TC), (20, {**self.TC, "smond": "failed"}), (30, {**self.TC, "smond": "failed"})),
                         [well, bad, "The switch says: hw-management-tc is inactive; smond is failed"])

    def test_a_switch_that_left_the_inventory_is_forgotten(self):
        kept = follow_own_verdicts({"old": (600, health(self.TC))}, follow_own_verdicts({"old": (0, health(self.TC))}, {}, ["old"]), ["old"])
        self.assertEqual(sorted(follow_own_verdicts({}, kept, ["old"])), ["old"])
        self.assertEqual(follow_own_verdicts({}, kept, ["leaf-01"]), {})


class PageTests(unittest.TestCase):
    def test_health_row_details_and_timeline(self):
        from test_hardware_power_status import SENSORS
        self.addCleanup(os.chdir, os.getcwd())
        base = SENSORS[SENSORS.index("\n") + 1:] if SENSORS.startswith("PLATFORM_VIRT") else SENSORS.replace("PLATFORM_VIRT: none\n", "")
        with tempfile.TemporaryDirectory() as folder:
            os.chdir(folder)
            raw = Path("monitor-results/hardware-data")
            raw.mkdir(parents=True)
            hosts, pages, clock = ["leaf-tc", "leaf-ok"], [], int(time.time()) - 7200
            with mock.patch.object(hardware, "read_asset_snapshot", return_value=({host: "OK" for host in hosts}, 0, True)), \
                    mock.patch.object(hardware, "read_collection_outcomes", return_value=None), \
                    mock.patch.object(hardware, "is_current_collection", return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()):
                for reasons in ({}, TwoScansTests.TC, TwoScansTests.TC, {}):
                    clock += 600
                    for name in hosts:
                        path = raw / f"{name}_hardware.txt"
                        path.write_text(base + health(reasons if name == "leaf-tc" else {}))
                        os.utime(path, (clock, clock))
                    hardware.generate_hardware_html()
                    pages.append(Path("monitor-results/hardware-analysis.html").read_text())
            events = json.loads(Path("monitor-results/events/system.json").read_text())["events"]
            export = json.loads(Path("monitor-results/export/hardware.json").read_text())["rows"]
        details = [json.loads(re.search(r"window\.HW_DETAILS = (.*?);</script>", page)[1]) for page in pages]
        self.assertEqual([row["leaf-tc"]["services"] for row in details], ["All services run", "All services run", "The switch says: hw-management-tc is inactive", "All services run"])
        self.assertEqual([page.count('<div class="stopped-service warning">The switch says: hw-management-tc is inactive</div></td>') for page in pages], [0, 0, 1, 0])
        self.assertEqual([row["leaf-tc"]["health"] == "WARNING" for row in details][1:3] + [details[2]["leaf-ok"]["health"] == "WARNING"], [False, True, False])
        self.assertEqual([(event["device"], event["kind"], event["object"], event["severity"], event["detail"]) for event in sorted(events, key=lambda event: event["ts"])],
                         [("leaf-tc", "hardware-problem", "hw-management-tc", "warning", "The switch says: hw-management-tc is inactive"),
                          ("leaf-tc", "hardware-recovered", "hw-management-tc", "info", "hw-management-tc is all right again")])
        self.assertEqual({row["services"] for row in export}, {"All services run"})


class AlertTests(rules.AlertSite):
    def scan(self, minute, **reasons):
        folder = self.root / "monitor-results" / "hardware-data"
        folder.mkdir(exist_ok=True)
        text = health({name.replace("_", "-"): state for name, state in reasons.items()})
        (folder / "leaf-01_hardware.txt").write_text(text)
        state = self.root / "monitor-results/own-verdicts.json"
        state.write_text(json.dumps(follow_own_verdicts({"leaf-01": (minute * 60, text)}, json.loads(state.read_text()) if state.exists() else {})))
        checker = self.alerts()
        checker.send_notification = lambda title, message, severity, device, alert_type="": (self.sent.append((severity, title, message)) or True)
        before = len(self.sent)
        checker.check_system_alerts("leaf-01")
        self.assertFalse(checker.had_error)
        self.assertEqual(checker._stopped_services(["leaf-01"]), {("WARNING", f"The switch says: {name.replace('_', '-')} is {state}"): ["leaf-01"]
                                                                 for name, state in reasons.items()} if self.counts else {})
        for marker in (self.root / "alert-states").glob("leaf-01_own_verdict.timestamp"):
            marker.write_text(str(time.time() - 3600))
        return self.sent[before:]

    def test_told_once_by_name_and_when_it_is_over(self):
        self.counts = False
        self.assertEqual([self.scan(0), self.scan(10, smond="failed")], [[], []])
        self.counts = True
        self.assertEqual(self.scan(20, smond="failed"), [("WARNING", "Switch Health Warning", "The switch says: smond is failed")])
        self.assertEqual(self.scan(30, smond="failed"), [])
        self.assertEqual(self.scan(40), [("RECOVERED", "Switch Health Recovered", "The switch calls itself healthy")])


if __name__ == "__main__":
    unittest.main()
