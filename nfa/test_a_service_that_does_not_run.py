#!/usr/bin/env python3
"""A service that has stopped is named.

FRR was stopped on a leaf: BGP was "not reporting" and Routes said "all BGP routes lost".
With nvued stopped, twenty ports of PFC/ECN were red. Why stood on no page, though every
scan asked systemd how often these services had been started again.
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
from hardware_environment import parse_services  # noqa: E402

RUNS = {name: ("active", "enabled", "yes") for name in ("frr", "switchd", "nvued", "clagd", "lldpd", "neighmgrd", "rsyslog")}
STOPPED = ("inactive", "enabled", "yes")


def sample(peers=0, uptime="36000.25", hang=(), **services):
    """The part of a raw hardware file; a switch without MLAG has clagd switched off."""
    services = {**RUNS, "clagd": ("inactive", "disabled", "no"), **services}
    return (f"===SYS_WATCHDOG_START===\nUPTIME_SECONDS:{uptime}\nCLAGD_PEERS: {peers}\nSERVICE_RESTARTS:\n" + "\n".join(
        f"NRestarts=0\nExecMainStatus={(ended or ['0'])[0]}\nId={name}.service\nActiveState={state}\nUnitFileState={start}\nConditionResult={condition}\n"
        for name, (state, start, condition, *ended) in services.items()) + "".join(f"NO_ANSWER: {name}\n" for name in hang) + "===SYS_WATCHDOG_END===\n")


class VerdictTests(unittest.TestCase):
    def test_what_should_run_and_does_not(self):
        for services, grade, summary in (
                ({}, "EXCELLENT", "All services run"),
                ({"frr": STOPPED}, "CRITICAL", "frr is not running"),
                ({"lldpd": ("failed", "enabled", "yes")}, "WARNING", "lldpd is not running (failed)"),
                ({"nvued": STOPPED, "switchd": STOPPED}, "CRITICAL", "switchd is not running; nvued is not running"),
                # 5.0 to 5.7 have clagd on; without MLAG it ends with 5. MLAG taken away: it was stopped
                ({"clagd": (*STOPPED, "5")}, "EXCELLENT", "All services run"),
                ({"clagd": STOPPED}, "EXCELLENT", "All services run"),
                ({"clagd": STOPPED, "peers": 1}, "WARNING", "clagd is not running"),
                ({"clagd": (*STOPPED, "5"), "peers": 1}, "EXCELLENT", "All services run"),        # "clagd-enable no"
                # 5.8 and 5.9 start it without switching it on
                ({"clagd": ("active", "disabled", "yes"), "peers": 1}, "EXCELLENT", "All services run"),
                ({"clagd": ("failed", "disabled", "yes"), "peers": 1}, "WARNING", "clagd is not running (failed)"),
                # update-ports.service failed at the boot, so nobody started switchd
                ({"switchd": ("inactive", "enabled", "no")}, "CRITICAL", "switchd has not started since the boot"),
                ({"switchd": ("inactive", "enabled", "no"), "uptime": "95.10"}, "EXCELLENT", "All services run"),
                ({"nvued": ("inactive", "disabled", "yes")}, "EXCELLENT", "All services run"),   # switched off
                # New devices behind the switch get no address, and every port and session is well
                ({"dhcrelay@RED": STOPPED, "dhcrelay6@RED": ("active", "enabled", "yes")}, "WARNING", "dhcrelay@RED is not running"),
                ({"rsyslog": STOPPED, "neighmgrd": ("failed", "enabled", "yes")}, "WARNING", "neighmgrd is not running (failed); rsyslog is not running"),
                # It hangs, and systemd calls it active. One that does not run cannot answer
                ({"hang": ["lldpd"]}, "WARNING", "lldpd does not answer"),
                ({"hang": ["nvued", "lldpd"], "nvued": STOPPED}, "WARNING", "nvued is not running; lldpd does not answer"),
                ({"frr": ("activating", "enabled", "yes")}, "EXCELLENT", "All services run")):   # it is being started
            with self.subTest(**services):
                found = parse_services(sample(**services))
                self.assertEqual((found["grade"], found["summary"], found["complete"]), (grade, summary, True))

    def test_a_sample_that_does_not_tell_says_nothing(self):
        older = re.sub(r"(ActiveState|UnitFileState|ConditionResult|ExecMainStatus)=.*\n", "", sample(frr=STOPPED))
        for text in (older, "===SYS_WATCHDOG_START===\n__NFA_SYS_WATCHDOG_ERROR__:SERVICES\n===SYS_WATCHDOG_END===\n", ""):
            found = parse_services(text)
            self.assertEqual((found["grade"], found["complete"], found["issues"]), (None, False, []))

    def test_the_question_to_the_switch(self):
        script = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
        line = re.search(r"systemctl show (.*?) -p (\S+) 2>/dev/null\)", script)
        self.assertEqual((set(line[1].split()), line[2]), ({*RUNS, "$_relays"}, "Id,NRestarts,ActiveState,UnitFileState,ConditionResult,ExecMainStatus"))

    def test_a_daemon_that_hangs_is_asked_once_and_not_for_long(self):
        script = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
        part = script[script.index('        # A daemon that hangs is "active" for systemd.'):script.index('        echo "===SYS_WATCHDOG_END==="')]
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "sudo").write_text('#!/bin/sh\nshift\nexec "$@"\n')
            for lldpd, environment, fans, said in (("exit 0", 0, 0, ""), ("exit 1", 124, 0, ""), ("exec sleep 30", 124, 137, "NO_ANSWER: nvued\nNO_ANSWER: lldpd\n")):
                (Path(folder) / "lldpcli").write_text(f"#!/bin/sh\n{lldpd}\n")
                for name in ("sudo", "lldpcli"):
                    (Path(folder) / name).chmod(0o755)
                text = f"_environment_status={environment}; _fan_status={fans}\n" + part.replace("timeout -k 2 5", "timeout -k 2 1")
                answer = subprocess.run(["sh", "-c", text], capture_output=True, text=True, env={**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"})
                self.assertEqual((answer.stdout, answer.stderr), (said, ""))

    def test_the_peers_of_a_switch(self):
        script = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
        line = re.search(r'^ *(echo "CLAGD_PEERS: .*)$', script, re.M)[1]
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "interfaces.d").mkdir()
            for text, count in (("auto lo\niface lo inet loopback\n", 0), ("auto peerlink.4094\niface peerlink.4094\n    clagd-peer-ip linklocal\n", 1),
                                ("iface peerlink.4094\n    # clagd-peer-ip linklocal\n", 0)):
                (Path(folder) / "interfaces").write_text(text)
                said = subprocess.run(["sh", "-c", line.replace("/etc/network", folder)], capture_output=True, text=True)
                self.assertEqual((said.stdout, said.stderr), (f"CLAGD_PEERS: {count}\n", ""))

    def test_restarts_are_counted_as_before(self):
        self.assertEqual(hardware.parse_sys_watchdog(sample())["services"], {name + ".service": 0 for name in RUNS})


class PageTests(unittest.TestCase):
    def test_health_row_details_and_timeline(self):
        from test_hardware_power_status import SENSORS
        self.addCleanup(os.chdir, os.getcwd())
        virtual = SENSORS.replace("PLATFORM_VIRT: none", "PLATFORM_VIRT: kvm")
        with tempfile.TemporaryDirectory() as folder:
            os.chdir(folder)
            raw = Path("monitor-results/hardware-data")
            raw.mkdir(parents=True)
            hosts = ["leaf-frr", "leaf-nvue", "leaf-ok"]
            with mock.patch.object(hardware, "read_asset_snapshot", return_value=({host: "OK" for host in hosts}, 0, True)), \
                    mock.patch.object(hardware, "read_collection_outcomes", return_value=None), \
                    mock.patch.object(hardware, "is_current_collection", return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()):
                pages = []
                for changed in ({}, {"leaf-frr": sample(frr=STOPPED), "leaf-nvue": sample(nvued=STOPPED)}, {}):
                    for name in hosts:
                        (raw / f"{name}_hardware.txt").write_text(virtual + changed.get(name, sample()))
                    hardware.generate_hardware_html()
                    pages.append(Path("monitor-results/hardware-analysis.html").read_text())
            events = json.loads(Path("monitor-results/events/system.json").read_text())["events"]
        page = pages[1]
        details = json.loads(re.search(r"window\.HW_DETAILS = (.*?);</script>", page)[1])
        self.assertEqual([(details[name]["health"], details[name]["services"]) for name in hosts[:2]],
                         [("CRITICAL", "frr is not running"), ("WARNING", "nvued is not running")])
        self.assertIn('CRITICAL</span><div class="stopped-service critical">frr is not running</div></td>', page)
        self.assertIn('WARNING</span><div class="stopped-service warning">nvued is not running</div></td>', page)
        self.assertNotIn('<div class="stopped-service', pages[0] + pages[2])
        self.assertCountEqual([(event["device"], event["kind"], event["object"], event["severity"]) for event in events],
                              [(name, kind, service, severity) for name, service, first in (("leaf-frr", "frr", "critical"), ("leaf-nvue", "nvued", "warning"))
                               for kind, severity in (("hardware-problem", first), ("hardware-recovered", "info"))])


class AlertTests(rules.AlertSite):
    recovery = True

    def scan(self, **services):
        folder = self.root / "monitor-results" / "hardware-data"
        folder.mkdir(exist_ok=True)
        (folder / "leaf-01_hardware.txt").write_text(sample(**services))
        checker = self.alerts()
        checker.config.setdefault("frequency", {})["send_recovery"] = self.recovery
        checker.send_notification = lambda title, message, severity, device, alert_type="": (self.sent.append((severity, title, message)) or True)
        before = len(self.sent)
        checker.check_system_alerts("leaf-01")
        self.assertFalse(checker.had_error)
        for marker in (self.root / "alert-states").glob("leaf-01_services.timestamp"):
            marker.write_text(str(time.time() - 3600))
        return self.sent[before:]

    def test_told_once_by_name_and_again_when_it_runs(self):
        self.assertEqual(self.scan(), [])
        self.assertEqual(self.scan(nvued=STOPPED), [("WARNING", "Switch Service Warning", "nvued is not running")])
        self.assertEqual(self.scan(nvued=STOPPED), [])
        self.assertEqual(self.scan(nvued=STOPPED, frr=STOPPED), [("CRITICAL", "Switch Service Critical", "frr is not running; nvued is not running")])
        self.assertEqual(self.scan(), [("RECOVERED", "Switch Services Recovered", "All services run")])

    def test_one_that_comes_and_goes_without_messages_about_the_end(self):
        """send_recovery off: the end was noted without a word, and each return sent the message again, 72 a day."""
        self.recovery = False
        self.assertEqual([len(self.scan(**({} if scan % 2 else {"frr": STOPPED}))) for scan in range(8)], [1] + [0] * 7)
        # Another one is news, and so is the same one when it was well for an hour
        self.assertEqual(self.scan(frr=STOPPED, nvued=STOPPED), [("CRITICAL", "Switch Service Critical", "frr is not running; nvued is not running")])
        self.assertEqual(self.scan(), [])
        self.pass_time("leaf-01", "services", 71)
        self.assertEqual(self.scan(frr=STOPPED), [("CRITICAL", "Switch Service Critical", "frr is not running")])


if __name__ == "__main__":
    unittest.main()
