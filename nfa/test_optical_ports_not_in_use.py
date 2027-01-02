#!/usr/bin/env python3
"""A port with a module and no link is no fault when somebody has shut it or nobody was ever at the other end.

Both were "Down", a warning that never ended, and in the summary of every
morning. A module that had moved to another port stood as "unplugged" at the
old one for good.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import check_alerts  # noqa: E402
import process_optical_data as optical  # noqa: E402

SHUT, NEVER = "Interface admin: down\n", "Link since boot: never\n"
DAY = 86400


def module(serial, temperature=31.5):
    return f"""        Identifier                                : 0x11 (QSFP28)
        Transceiver type                          : 100G Base-SR4
        Vendor name                               : ACME
        Vendor PN                                 : QSFP-100G-SR4
        Vendor SN                                 : {serial}
        Module temperature                        : {temperature:.2f} degrees C
        Module voltage                            : 3.2800 V
        Receiver signal average optical power (Channel 1) : 0.6982 mW / -1.56 dBm
        Transmit avg optical power (Channel 1)    : 0.7521 mW / -1.24 dBm
        Laser bias current (Channel 1)            : 7.500 mA
"""


EMPTY = "No transceiver data\n"
LOUD = ("notifications: {enabled: true, slack: {enabled: true, webhook: 'https://hooks.example.invalid/services/T0/B0/X'}}\n"
        "frequency: {min_interval_minutes: 0, send_recovery: true}\n")


def unlit(serial, **more):
    """A module whose other end is still to come"""
    return module(serial, **more).replace("0.6982 mW / -1.56 dBm", "0.0000 mW / -inf dBm")


class Fabric(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "optical-data").mkdir()
        self.now = time.time() - 30 * DAY

    def scan(self, after=600, **switches):
        """{leaf1: {swp1: "up" + what ethtool says}}; returns {switch:port: state} of the report."""
        self.now += after
        for name, ports in switches.items():
            sample = self.root / "optical-data" / f"{name}_optical.txt"
            sample.write_text("".join(f"--- Interface: {port}\nInterface state: {state}\n{text}" for port, (state, text) in ports.items()))
            os.utime(sample, (self.now, self.now))
        statuses = ({name: "OK" for name in switches}, self.now, True)
        with mock.patch("time.time", lambda: self.now), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(optical, "read_asset_snapshot", return_value=statuses), \
                mock.patch.object(optical, "asset_snapshot_is_valid", return_value=True), \
                mock.patch.object(optical, "is_current_collection", return_value=True), \
                mock.patch.dict("os.environ", {"OPTICAL_PARSE_MAX_PARALLEL": "1"}):
            self.assertTrue(optical.process_optical_data_files(str(self.root / "optical-data")))
        self.summary = json.loads((self.root / "summary/optical-summary.json").read_text())
        rows = json.loads((self.root / "export/optical.json").read_text())["rows"]
        self.assertEqual(sum(self.summary[key] for key in ("excellent", "good", "warning", "critical", "down", "unplugged", "unused", "unknown")),
                         self.summary["total_ports"])
        self.rows = {f"{row['device']}:{row['interface']}": row for row in rows}
        return {name: row["health"] for name, row in self.rows.items()}

    def told(self, name):
        """The state of a switch for the messages."""
        checker = check_alerts.NFAAlerts.__new__(check_alerts.NFAAlerts)
        checker.monitor_results, checker.had_error = self.root, False
        return checker.get_device_optical_status(name)


class PortsWithoutALink(Fabric):
    def test_shut_or_never_connected(self):
        states = self.scan(leaf1={"swp1": ("up", module("A1")), "swp2": ("down", SHUT + module("A2")), "swp3": ("down", NEVER + unlit("A3")),
                                  "swp4": ("down", module("A4"))})
        self.assertEqual(states, {"leaf1:swp1": "excellent", "leaf1:swp2": "unused", "leaf1:swp3": "unused", "leaf1:swp4": "down"})
        self.assertEqual((self.summary["unused"], self.summary["down"]), (2, 1))
        self.assertEqual([self.rows[f"leaf1:swp{port}"]["anomalies"] for port in (2, 3)],
                         ["INFO: " + optical.SHUT_NOTE, "INFO: " + optical.NEVER_LINKED_NOTE])
        page = (self.root / "optical-analysis.html").read_text()
        self.assertIn('id="unused-ports">2<', page)
        self.assertEqual(len(re.findall(r'data-health="unused"', page)), 2)
        self.assertEqual(self.told("leaf1"), "down")
        self.scan(leaf1={"swp1": ("up", module("A1")), "swp2": ("down", SHUT + module("A2")), "swp3": ("down", NEVER + unlit("A3"))})
        self.assertEqual(self.told("leaf1"), "good")

    def test_a_link_that_was_there_once_is_a_fault_without_it(self):
        up, cut, started_again = ("up", module("A1")), ("down", module("A1")), ("down", NEVER + unlit("A1"))
        self.scan(leaf1={"swp1": up})
        self.assertEqual(self.scan(leaf1={"swp1": cut}), {"leaf1:swp1": "down"})
        # The switch starts again, and its counters with it
        self.assertEqual(self.scan(leaf1={"swp1": started_again}), {"leaf1:swp1": "down"})
        # The 100 readings of the history are all of the time since
        for _ in range(3):
            shard = self.root / "optical-history/leaf1.json"
            saved = json.loads(shard.read_text())
            saved["history"]["leaf1:swp1"] = [dict(saved["history"]["leaf1:swp1"][-1]) for _ in range(100)]
            shard.write_text(json.dumps(saved))
            self.assertEqual(self.scan(leaf1={"swp1": started_again}), {"leaf1:swp1": "down"})
        self.assertEqual(self.told("leaf1"), "down")
        # Whoever has taken the other end away for good shuts the port
        self.assertEqual(self.scan(leaf1={"swp1": ("down", SHUT + NEVER + unlit("A1"))}), {"leaf1:swp1": "unused"})
        self.assertEqual(self.told("leaf1"), "good")

    def test_light_without_a_link(self):
        """The cable is plugged at both ends, and FEC or speed do not agree: that is no port that waits."""
        self.assertEqual(self.scan(leaf1={"swp1": ("down", NEVER + module("A1")), "swp2": ("down", NEVER + unlit("A2")), "swp3": ("down", SHUT + module("A3"))}),
                         {"leaf1:swp1": "down", "leaf1:swp2": "unused", "leaf1:swp3": "unused"})

    def test_a_recovery_names_what_is_not_in_use(self):
        """After an update one that had died before is among them: "Processed Optical analysis is healthy"."""
        (self.root / "notifications.yaml").write_text(LOUD)
        said = []
        for second in (module("A2"), unlit("A2")):
            self.scan(leaf1={"swp1": ("up", module("A1")), "swp2": ("down", NEVER + second), "swp3": ("down", SHUT + module("A3"))})
            checker = check_alerts.NFAAlerts(self.root)
            checker.monitor_results = self.root
            checker.send_notification = lambda title, message, *_args, **_more: said.append((title, message)) or True
            with contextlib.redirect_stdout(io.StringIO()):
                checker._notify_processed_health("leaf1", "optical_health", "Optical", checker.get_device_optical_status("leaf1"), checker._optical_port_health["leaf1"])
        self.assertEqual([title for title, _message in said], ["Optical Warning", "Optical Recovered"])
        self.assertEqual(said[1][1], "Processed Optical analysis reports no warning or critical condition; a module and no link, not in use: swp2, swp3")

    def test_a_server_that_comes_later(self):
        waits, up, cut = ("down", NEVER + unlit("A1")), ("up", module("A1")), ("down", module("A1"))
        self.assertEqual([self.scan(leaf1={"swp1": state})["leaf1:swp1"] for state in (waits, waits, up, cut)],
                         ["unused", "unused", "excellent", "down"])

    def test_the_fault_of_a_module_in_a_port_without_a_link_stays(self):
        self.assertEqual(self.scan(leaf1={"swp1": ("down", NEVER + unlit("A1", temperature=90))}), {"leaf1:swp1": "down"})

    def test_a_collector_of_an_earlier_version_says_neither(self):
        self.assertEqual(self.scan(leaf1={"swp1": ("down", module("A1"))}), {"leaf1:swp1": "down"})


class ModulesThatMoved(Fabric):
    def test_the_old_port_is_not_unplugged(self):
        here = {"swp1": ("up", module("A1")), "swp2": ("up", module("A2"))}
        self.scan(leaf1=here, leaf2={"swp9": ("down", EMPTY)})
        gone = {**here, "swp1": ("down", EMPTY)}
        # In somebody's hand
        self.assertEqual(self.scan(leaf1=gone, leaf2={"swp9": ("down", EMPTY)})["leaf1:swp1"], "unplugged")
        self.assertEqual(self.told("leaf1"), "unplugged")
        for _ in range(2):
            self.assertEqual(self.scan(leaf1=gone, leaf2={"swp9": ("up", module("A1"))}), {"leaf1:swp2": "excellent", "leaf2:swp9": "excellent"})
            self.assertEqual((self.told("leaf1"), self.summary["collection_status"]), ("excellent", "complete"))
        # It does not come back when the module goes on to a third place, and another module that is pulled there is told
        self.assertNotIn("leaf1:swp1", self.scan(leaf1=gone, leaf2={"swp9": ("down", EMPTY)}))
        self.scan(leaf1={**here, "swp1": ("up", module("B1"))}, leaf2={"swp9": ("down", EMPTY)})
        self.assertEqual(self.scan(leaf1=gone, leaf2={"swp9": ("down", EMPTY)})["leaf1:swp1"], "unplugged")

    def test_the_other_end_of_an_optical_cable_is_no_proof(self):
        """Both ends of an active optical cable print one number: whoever pulls one of them has cut the link."""
        end, pulled = ("up", module("C1")), ("down", EMPTY)
        self.scan(leaf1={"swp1": end}, spine1={"swp9": end})
        for _ in range(3):
            states = self.scan(leaf1={"swp1": pulled}, spine1={"swp9": ("down", module("C1"))})
            self.assertEqual(states, {"leaf1:swp1": "unplugged", "spine1:swp9": "down"})
        # It was put into the next port by mistake or on purpose
        states = self.scan(leaf1={"swp1": pulled, "swp2": end}, spine1={"swp9": end})
        self.assertEqual(states, {"leaf1:swp2": "excellent", "spine1:swp9": "excellent"})

    def test_what_was_there_before_this_was_noted(self):
        end, pulled = ("up", module("C1")), ("down", EMPTY)
        self.scan(leaf1={"swp1": end}, spine1={"swp9": end})
        for shard in (self.root / "optical-history").glob("*.json"):        # as an earlier version leaves it
            shard.write_text(json.dumps({key: value for key, value in json.loads(shard.read_text()).items() if key != "port_memory"}))
        self.scan(leaf1={"swp1": end})
        self.assertEqual(self.scan(leaf1={"swp1": pulled}, spine1={"swp9": end})["leaf1:swp1"], "unplugged")

    def test_a_module_in_a_port_without_a_link_is_found(self):
        self.scan(leaf1={"swp1": ("up", module("A1"))}, leaf2={"swp9": ("down", EMPTY)})
        states = self.scan(leaf1={"swp1": ("down", EMPTY)}, leaf2={"swp9": ("down", module("A1"))})
        self.assertEqual(states, {"leaf2:swp9": "down"})

    def test_a_number_that_many_modules_print_is_no_proof(self):
        self.scan(leaf1={f"swp{port}": ("up", module("0000")) for port in range(1, 5)})
        gone = {"swp1": ("down", EMPTY), **{f"swp{port}": ("up", module("0000")) for port in range(2, 5)}}
        self.assertEqual(self.scan(leaf1=gone)["leaf1:swp1"], "unplugged")
        self.assertEqual(self.scan(leaf1={**gone, "swp5": ("up", module("0000"))})["leaf1:swp1"], "unplugged")

    def test_the_sub_ports_of_one_cage_are_one_module(self):
        split = {f"swp1s{lane}": ("up", module("A1")) for lane in range(2)}
        self.scan(leaf1=split)
        # One of them reads empty for a moment: the other one has the same module, which did not move
        states = self.scan(leaf1={**split, "swp1s0": ("down", EMPTY)})
        self.assertEqual(states["leaf1:swp1s0"], "unplugged")

    def test_one_without_a_number_is_a_module_too(self):
        """It was put back, and pulled a second time a week after the first: nobody told of it."""
        there, gone = {"swp1": ("up", module("")), "swp2": ("up", module("A2"))}, {"swp1": ("down", EMPTY), "swp2": ("up", module("A2"))}
        for after in (600, 8 * DAY):
            self.scan(after=after, leaf1=there)
            self.assertEqual(self.scan(leaf1=gone).get("leaf1:swp1"), "unplugged", after)

    def test_it_is_told_for_a_week(self):
        self.scan(leaf1={"swp1": ("up", module("A1")), "swp2": ("up", module("A2"))})
        gone = {"swp1": ("down", EMPTY), "swp2": ("up", module("A2"))}
        self.assertEqual(self.scan(leaf1=gone)["leaf1:swp1"], "unplugged")
        self.assertEqual(self.scan(after=6 * DAY, leaf1=gone)["leaf1:swp1"], "unplugged")
        for _ in range(3):
            self.assertEqual(self.scan(after=2 * DAY, leaf1=gone), {"leaf1:swp2": "excellent"})
            self.assertEqual((self.summary["unknown"], self.summary["collection_status"], self.told("leaf1")), (0, "complete", "excellent"))
        # It is no issue any more. That it has recovered would not be true. Of another one that is pulled and put back it is
        (self.root / "notifications.yaml").write_text(LOUD)
        said, clock = [], time.time()
        for hour, (state, ports) in enumerate((("unplugged", {"swp1": "unplugged", "swp2": "excellent"}), ("excellent", {"swp2": "excellent"}),
                                               *[("unplugged", {"swp2": "unplugged"})] * 2, ("excellent", {"swp2": "excellent"}))):
            with mock.patch("time.time", lambda: clock + 3 * 3600 * hour), contextlib.redirect_stdout(io.StringIO()):
                checker = check_alerts.NFAAlerts(self.root)
                checker.monitor_results = self.root
                checker.send_notification = lambda title, *_args, **_more: said.append((hour, title)) or True
                checker.get_device_optical_status("leaf1")
                checker._notify_processed_health("leaf1", "optical_health", "Optical", state, ports)
        self.assertEqual(said, [(0, "Optical Warning"), (3, "Optical Warning"), (4, "Optical Recovered")])      # a second one within a day is told when it stays
        # The state of a version that kept no names of them
        checker._alert_marker_file("leaf1", "optical_health", "known").unlink()
        checker.set_alert_state("leaf1", "optical_health", "UNPLUGGED")
        with contextlib.redirect_stdout(io.StringIO()):
            checker._notify_processed_health("leaf1", "optical_health", "Optical", "excellent", {"swp2": "excellent"})
        self.assertEqual((len(said), checker.get_alert_state("leaf1", "optical_health")), (3, "OK"))


class WhatTheCollectorSays(unittest.TestCase):
    def test_the_two_lines(self):
        source = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
        start = source.index('                    if [ "$state" != up ]; then\n                        IFS= read -r _optical_flags')
        block = source[start:source.index("                    fi\n", start) + len("                    fi\n")]
        with tempfile.TemporaryDirectory() as folder:
            for state, flags, ups, said in (("down", "0x1002", "3", SHUT), ("down", "0x1003", "0", NEVER), ("down", "0x1002", "0", SHUT + NEVER),
                                            ("down", "0x1003", "4", ""), ("up", "0x11043", "1", ""), ("down", None, None, "")):
                port = Path(folder) / f"{state}{flags}{ups}"
                port.mkdir()
                for name, value in (("flags", flags), ("carrier_up_count", ups)):
                    if value is not None:
                        (port / name).write_text(value + "\n")
                for shell in ("sh", "bash"):
                    result = subprocess.run([shell, "-c", f"_nfa_net_class_root={folder}; interface={port.name}; state={state}\n{block}"],
                                            capture_output=True, text=True)
                    self.assertEqual((result.stdout, result.stderr), (said, ""), (state, flags, ups, shell))


if __name__ == "__main__":
    unittest.main()
