#!/usr/bin/env python3
"""A full disk and a clock that nobody sets are on the Hardware page.

A switch writes one line to its log when its disk passes 90 % and one at 95 %,
and none while it stays full: after three hours no page knew. A time service
that had stopped was shown nowhere.
"""

from __future__ import annotations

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
from hardware_environment import parse_upkeep  # noqa: E402

HOUR = 3600


def sample(root=39, var=19, synced="yes", service=f"ntpd {9 * HOUR}", uptime=10 * HOUR):
    """The part of a raw hardware file that this is read from."""
    return (f"DISK_USE: / {root}\nDISK_USE: /var {var}\nCLOCK: {synced} {service}\n"
            f"===SYS_WATCHDOG_START===\nUPTIME_SECONDS:{uptime}.25\n===SYS_WATCHDOG_END===\n")


class CollectorTests(unittest.TestCase):
    """The lines of monitor.sh, run beside commands that answer like a switch."""

    def collect(self, **commands):
        script = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
        lines = script[script.index("        # The file systems a switch writes to"):
                       script.index("        # System watchdog sub-section")]
        self.assertNotIn("'", lines)            # the whole script stands inside single quotes
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "fstab").write_text(commands.pop("fstab", ""))
            lines = lines.replace("/etc/fstab", f"{folder}/fstab")
            for name, answer in {"findmnt": "", **commands}.items():
                command = Path(folder) / name
                command.write_text("#!/bin/sh\n" + (f"cat <<{'END' if answer.startswith('$(') else chr(39) + 'END' + chr(39)}\n{answer}\nEND\n" if answer else "exit 1\n"))
                command.chmod(0o755)
            return subprocess.run(
                ["bash", "-c", '_nfa_run_bounded() { timeout 20 "$@"; }\n' + lines], text=True, check=True,
                capture_output=True, env={**os.environ, "PATH": folder + ":" + os.environ["PATH"]}).stdout

    DF = ("Filesystem 1024-blocks Used Available Capacity Mounted on\n"
          "/dev/sda4 8154588 7746859 0 100% /\n/dev/sda6 3714240 644364 2860724 19% /var")
    INODES = ("Filesystem Inodes IUsed IFree IUse% Mounted on\n"
              "/dev/sda4 0 0 0 - /\n/dev/sda6 237568 228000 9568 96% /var")
    BOTH = f'$([ "$1" = -Pi ] && echo "{INODES}" || echo "{DF}")'        # df is asked twice

    def test_what_a_switch_answers(self):
        # btrfs says "-" for its number of files
        self.assertEqual(self.collect(df=self.BOTH, timedatectl="yes", ps="systemd 99\nntpd 43211\nps 0"),
                         "DISK_USE: / 100\nDISK_USE: /var 19\nDISK_FILES: /var 96\nCLOCK: yes ntpd 43211\n")
        mounts = "/ rw,relatime\n/mnt/cl-etc ro,relatime,errors=remount-ro\n/boot/efi ro,relatime\n/var rw,errors=remount-ro\n/var rw"
        self.assertIn("DISK_MOUNT: / rw\nDISK_MOUNT: /mnt/cl-etc ro\nDISK_MOUNT: /var rw\nCLOCK", self.collect(
            df=self.DF, findmnt=mounts, timedatectl="yes", ps="ntpd 9", fstab="# device mount\nUUID=1 /boot/efi vfat ro,umask=0077 0 1\nUUID=2 /var ext4 defaults,errors=remount-ro 0 2\n"))

    def test_var_on_the_root_disk_is_one_disk(self):
        both = self.DF.replace("/dev/sda6 3714240 644364 2860724 19% /var", "/dev/sda4 8154588 7746859 0 100% /")
        self.assertIn("DISK_USE: / 100\nDISK_FILES: / 100\nCLOCK: no none\n", self.collect(df=both, timedatectl="no", ps="systemd 99"))

    def test_the_memory_that_the_services_start_in(self):
        df = self.DF + "\ntmpfs 1624932 1478688 146244 91% /run"
        self.assertIn("DISK_USE: /var 19\nDISK_USE: /run 91\n", self.collect(df=df, timedatectl="yes", ps="ntpd 9"))
        script = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"df -P[ki] / /var /run 2>", script)), 2)

    def test_how_far_the_clock_is_from_the_one_of_the_server(self):
        script = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")
        lines = re.search(r"        _clock_ahead=.*\n        _clock_ahead=.*\n", script)[0]
        for offset, shell in ((190, "bash"), (-7200, "sh"), (0, "sh")):
            # The local shell ends the single quotes of the script for the time of the server
            command = lines.replace("$(($(date +%s)", f"$(($(date +%s) + {offset}")
            said = subprocess.run(["bash", "-c", f"{shell} -c '{command}echo \"$_clock_ahead\"'"], capture_output=True, text=True, check=True).stdout
            self.assertAlmostEqual(int(said), offset, delta=5)
        self.assertEqual(self.collect(df="", timedatectl="no", ps="systemd 99"), "CLOCK: no none\n")
        with mock.patch.dict(os.environ, {"_clock_ahead": "190"}):
            self.assertEqual(self.collect(df="", timedatectl="no", ps="systemd 99"), "CLOCK: no none\nCLOCK_AHEAD: 190\n")

    def test_a_command_that_fails_says_nothing_about_the_switch(self):
        self.assertEqual(self.collect(df="", timedatectl="", ps=""), "CLOCK: unknown unknown\n")


class FullDiskTests(unittest.TestCase):
    """A switch that cannot write any more is read all the same."""

    SCRIPT = (SCRIPT_DIR / "monitor.sh").read_text(encoding="utf-8")

    def folder(self, free):
        lines = self.SCRIPT[self.SCRIPT.index("        _nfa_tmp=/tmp\n"):self.SCRIPT.index("        _nfa_cleanup_snapshots() {")]
        stub = f"df() {{ printf '%s\\n' 'Filesystem 1024-blocks Used Available Capacity Mounted on' '/dev/vda4 8154588 8000000 {free} 99% /'; }}\n"
        made = subprocess.run(["bash", "-c", stub + lines + 'echo "$_nfa_snapshot_dir"; rmdir "$_nfa_snapshot_dir"'],
                              text=True, check=True, capture_output=True).stdout.strip()
        return os.path.dirname(made)

    @unittest.skipUnless(os.access("/dev/shm", os.W_OK), "no /dev/shm here")
    def test_the_collection_works_in_memory_when_the_disk_is_full(self):
        self.assertEqual([self.folder(free) for free in (5000000, 65536, 65535, 0, "")],
                         ["/tmp", "/tmp", "/dev/shm", "/dev/shm", "/tmp"])

    def test_nothing_else_of_the_collection_is_written_on_the_disk(self):
        remote = self.SCRIPT[self.SCRIPT.index("        _nfa_tmp=/tmp\n"):self.SCRIPT.index("===HARDWARE_DATA_END===")]
        self.assertEqual({call for call in re.findall(r"mktemp (?:-d )?(\S+)", remote)
                          if not call.startswith(('"$_nfa_snapshot_dir/', '"$_nfa_tmp/'))}, set())


class VerdictTests(unittest.TestCase):
    def verdict(self, **changes):
        found = parse_upkeep(sample(**changes))
        return found["grade"], found["summary"]

    def test_the_disk_has_the_limits_of_the_switch(self):
        self.assertEqual(self.verdict(root=89), ("EXCELLENT", "Disk and clock OK"))
        self.assertEqual(self.verdict(root=90), ("WARNING", "disk / is 90% full"))
        self.assertEqual(self.verdict(var=94), ("WARNING", "disk /var is 94% full"))
        self.assertEqual(self.verdict(root=100, var=91),
                         ("CRITICAL", "disk / is 100% full; disk /var is 91% full"))

    def test_a_disk_that_takes_no_file_any_more(self):
        """226,000 empty files in /var: no log, no configuration saved, and "disk 39%, Excellent"."""
        files = lambda used, told=None: [(issue["name"], issue["severity"], issue["message"]) for issue in
                                         parse_upkeep(sample() + f"DISK_FILES: / 3\nDISK_FILES: /var {used}\n", told)["issues"]]
        self.assertEqual(files(89), [])
        self.assertEqual(files(92), [("/var files", "WARNING", "disk /var has hardly any room for more files (92% of its inodes used)")])
        self.assertEqual(files(100), [("/var files", "CRITICAL", "disk /var has no room for more files (100% of its inodes used)")])
        self.assertEqual([row[1] for row in files(94, {"/var files": "CRITICAL"})], ["CRITICAL"])        # held near its limit, as the space
        found = parse_upkeep(sample() + "DISK_MOUNT: / rw\nDISK_MOUNT: /mnt/cl-etc ro\n")
        self.assertEqual((found["grade"], found["summary"]), ("CRITICAL", "disk /mnt/cl-etc is read-only"))
        # Each is a thing of its own, so that its end is told too
        self.assertEqual([disk["name"] for disk in found["disks"]], ["/", "/var", "/ mount", "/mnt/cl-etc mount"])

    def test_what_somebody_mounted_to_read_it(self):
        """The other system partition, which `nv show system image` of 5.14 to 5.18 mounts so, and a memory stick."""
        found = parse_upkeep(sample() + "DISK_MOUNT: / rw\nDISK_MOUNT: /mnt ro\nDISK_MOUNT: /mnt/cl-system-2 ro\nDISK_MOUNT: /mnt/usb ro\nDISK_MOUNT: /media/usb ro\n")
        self.assertEqual((found["grade"], found["issues"], [disk["name"] for disk in found["disks"]]), ("EXCELLENT", [], ["/", "/var", "/ mount"]))

    def test_the_clock(self):
        minute = 60
        for changes, message in (
                ({"service": "none"}, "no time service sets the clock"),
                ({"service": "none", "synced": "no"}, "no time service sets the clock"),
                ({"service": "none", "synced": "no", "uptime": 20 * minute}, None),       # still starting
                ({"synced": "no"}, "the clock is not synchronized"),
                ({"synced": "no", "service": f"ntpd {20 * minute}"}, None),               # asks its servers
                ({"synced": "no", "service": f"phc2sys {9 * HOUR}"}, None),               # PTP does not tell the kernel
                ({"synced": "unknown", "service": "unknown"}, None)):
            with self.subTest(**changes):
                found = parse_upkeep(sample(**changes))
                self.assertEqual([issue["message"] for issue in found["issues"]], [message] if message else [])
                self.assertEqual(found["grade"], "WARNING" if message else "EXCELLENT")
                if not message:
                    self.assertEqual((found["summary"], found["clocks"]), ("Disk OK", []))

    def test_how_far_the_clock_is_off(self):
        for ahead, off in ((59, None), (-59, None), (60, "1 minute ahead"), (-190, "3 minutes behind"), (7199, "119 minutes ahead"), (7200, "2 hours ahead"),
                           (-86400, "24 hours behind"), (3 * 86400, "3 days ahead"), (-1_800_000_000, "20833 days behind")):
            lines = f"CLOCK_AHEAD: {ahead}\n"
            [stopped] = parse_upkeep(sample(service="none") + lines)["issues"]
            [running] = parse_upkeep(sample(synced="no") + lines)["issues"]
            self.assertEqual((stopped["message"], running["message"]),
                             ("no time service sets the clock" + (f", which is {off}" if off else ""), "the clock is not synchronized" + (f" and {off}" if off else "")))
            self.assertEqual((stopped["what"], stopped["off"]), ("no time service sets the clock", off))
            self.assertEqual(parse_upkeep(sample() + lines)["issues"], [])       # one that is synchronized is right, whatever this server has

    def test_a_memory_disk_that_is_full(self):
        self.assertEqual([issue["message"] for issue in parse_upkeep(sample() + "DISK_USE: /run 91\n")["issues"]], ["disk /run (in memory) is 91% full"])

    def test_a_sample_of_an_older_collector_says_nothing(self):
        found = parse_upkeep("MEMORY_INFO:\nCPU_CORES: 4\n")
        self.assertEqual((found["grade"], found["complete"], found["issues"]), (None, False, []))


class PageTests(unittest.TestCase):
    def test_health_table_details_export_and_timeline(self):
        from test_hardware_power_status import SENSORS
        self.addCleanup(os.chdir, os.getcwd())
        with tempfile.TemporaryDirectory() as folder:
            os.chdir(folder)
            raw = Path("monitor-results/hardware-data")
            raw.mkdir(parents=True)
            virtual = SENSORS.replace("PLATFORM_VIRT: none", "PLATFORM_VIRT: kvm")
            hosts = ["leaf-clock", "leaf-full", "leaf-ok", "leaf-old"]
            with mock.patch.object(hardware, "read_asset_snapshot",
                                   return_value=({host: "OK" for host in hosts}, 0, True)), \
                    mock.patch.object(hardware, "read_collection_outcomes", return_value=None), \
                    mock.patch.object(hardware, "is_current_collection", return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()):
                broken = sample() + "DISK_FILES: /var 97\nDISK_MOUNT: /mnt/cl-etc ro\n"
                for changed in ({"leaf-ok": broken}, {"leaf-full": sample(var=96), "leaf-clock": sample(service="none")}):
                    for name in hosts:
                        text = changed.get(name, "" if name == "leaf-old" else sample())
                        (raw / f"{name}_hardware.txt").write_text(virtual + text)
                    hardware.generate_hardware_html()
                    if "leaf-ok" in changed:
                        first = Path("monitor-results/hardware-analysis.html").read_text()
                        # The column says 39% of it, and under the verdict stands why it is red
                        self.assertIn('<div class="stopped-service critical">disk /var has hardly any room for more files (97% of its inodes used)</div>'
                                      '<div class="stopped-service critical">disk /mnt/cl-etc is read-only</div>', first)
                        self.assertIn('>39%<span class="status-dot critical"', first)
            page = Path("monitor-results/hardware-analysis.html").read_text()
            self.assertNotIn("is read-only</div>", page)
            rows = {row["device"]: row for row in
                    json.loads(Path("monitor-results/export/hardware.json").read_text())["rows"]}
            events = json.loads(Path("monitor-results/events/system.json").read_text())["events"]
        details = json.loads(re.search(r"window\.HW_DETAILS = (.*?);</script>", page)[1])
        self.assertEqual({name: row["health"] for name, row in rows.items()} | {"leaf-ok": 0, "leaf-old": 0},
                         {"leaf-full": "CRITICAL", "leaf-clock": "WARNING", "leaf-ok": 0, "leaf-old": 0})
        self.assertEqual(rows["leaf-ok"]["health"], rows["leaf-old"]["health"])
        self.assertEqual([(rows[name]["disk_pct"], rows[name]["clock"]) for name in hosts],
                         [(39, "no time service sets the clock"), (96, "synchronized"), (39, "synchronized"), (None, None)])
        self.assertEqual(details["leaf-full"]["disks"], "/ 39%, /var 96%")
        self.assertIn('<td title="/ 39%, /var 96%">96%<span class="status-dot critical"', page)
        self.assertIn('leaf-clock<span class="status-dot warning" title="no time service sets the clock">', page)
        self.assertIn("<td>Disk Usage (/, /var and /run, which is memory), space and number of files</td><td>&lt; 90%</td>", page)
        self.assertEqual({(event["device"], event["object"], event["severity"], event["detail"])
                          for event in events if event["kind"] == "hardware-problem"},
                         {("leaf-full", "/var", "critical", "disk /var is 96% full"),
                          ("leaf-clock", "clock", "warning", "no time service sets the clock")})
        # The head, a row and the CSV have the same columns
        head = re.findall(r'<th class="sortable" data-column="(\d+)"', page)
        self.assertEqual(head, [str(number) for number in range(11)])
        row = re.search(r'<tr class="hw-row".*?</tr>', page, re.S)[0]
        self.assertEqual(len(re.findall(r"<td", row)), 11)
        titles = re.search(r"const headers = \[(.*?)\];", page, re.S)[1].split(",\n")
        cells = re.findall(r"^\s+cells\[(\d+)\]", page, re.M)
        self.assertEqual((len(titles), titles[-1].strip().strip("'"), cells), (12, "Reported", head))       # the last one is why, from the details of the row


class SummaryTests(rules.AlertSite):
    def test_clocks_that_are_off_by_different_times_are_one_line(self):
        """The number changes with each scan: in the words of the line each scan would have been news."""
        folder = self.root / "monitor-results" / "hardware-data"
        folder.mkdir(exist_ok=True)
        for name, ahead in (("leaf-01", 190), ("leaf-02", -7300), ("leaf-03", 5)):
            (folder / f"{name}_hardware.txt").write_text(sample(service="none") + f"CLOCK_AHEAD: {ahead}\n")
        checker = self.alerts()
        self.assertEqual(checker._stopped_services(["leaf-01", "leaf-02", "leaf-03"]), {("WARNING", "no time service sets the clock"): ["leaf-01", "leaf-02", "leaf-03"]})
        self.assertEqual(checker.clocks_off, {"leaf-01": "3 minutes ahead", "leaf-02": "2 hours behind"})


class AlertTests(rules.AlertSite):
    def scan(self, **changes):
        folder = self.root / "monitor-results" / "hardware-data"
        folder.mkdir(exist_ok=True)
        report = folder / "leaf-01_hardware.txt"
        report.write_text(sample(**changes))
        # Each a collection of its own: a fast machine writes two within one tick of the clock of its files
        self.collected = getattr(self, "collected", time.time() - HOUR) + 1
        os.utime(report, (self.collected, self.collected))
        checker = self.alerts()
        checker.send_notification = lambda title, message, severity, device, alert_type="": (
            self.sent.append((severity, title, message)) or True)
        before = len(self.sent)
        checker.check_system_alerts("leaf-01")
        self.assertFalse(checker.had_error)
        for marker in (self.root / "alert-states").glob("leaf-01_upkeep.timestamp"):
            marker.write_text(str(time.time() - HOUR))
        return self.sent[before:]

    def test_told_once_and_closed_by_a_reading_only(self):
        self.assertEqual(self.scan(), [])
        self.assertEqual(self.scan(root=92), [("WARNING", "Switch Disk or Clock Warning", "disk / is 92% full")])
        self.assertEqual(self.scan(root=93), [])
        self.assertEqual(self.scan(root=97), [("CRITICAL", "Switch Disk or Clock Critical", "disk / is 97% full")])
        self.assertEqual(self.scan(), [("RECOVERED", "Switch Disk and Clock Recovered", "Disk and clock OK")])
        self.assertEqual(self.scan(service="none"),
                         [("WARNING", "Switch Disk or Clock Warning", "no time service sets the clock")])
        for _scan in range(4):
            self.assertEqual(self.scan(synced="unknown", service="unknown"), [])
        self.assertEqual(self.scan(), [("RECOVERED", "Switch Disk and Clock Recovered", "Disk and clock OK")])

    def test_a_disk_is_closed_where_ptp_sets_the_clock(self):
        ptp = {"synced": "no", "service": f"phc2sys {9 * HOUR}"}
        self.scan(**ptp)
        self.assertEqual(self.scan(root=92, **ptp), [("WARNING", "Switch Disk or Clock Warning", "disk / is 92% full")])
        self.assertEqual(self.scan(**ptp), [("RECOVERED", "Switch Disk and Clock Recovered", "Disk OK")])
        # PTP is the time service that was missing
        self.scan(service="none")
        self.assertEqual([self.scan(**ptp) for _scan in range(3)],
                         [[], [], [("RECOVERED", "Switch Disk and Clock Recovered", "Disk OK; no longer reported: clock")]])


if __name__ == "__main__":
    unittest.main()
