#!/usr/bin/env python3
"""Setup > Run: the time between two fabric scans, and the warning for a
container that has no volumes.

The interval is one setting, FABRIC_SCAN_MIN_INTERVAL_SECONDS: the page
offers it, the backend stores it with the schedules, the installer carries it
across an update, a backup carries it to another host, and the scan obeys it.
"""

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
SETUP_API = (ROOT / "html" / "setup-api.sh").read_text(encoding="utf-8")
SETUP_PAGE = (ROOT / "html" / "setup.html").read_text(encoding="utf-8")
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
NFA_CONFIG = (ROOT / "bin" / "nfa-config").read_text(encoding="utf-8")
DOCKER_DOC = (ROOT / "DOCKER.md").read_text(encoding="utf-8")
FABRIC_SCAN = SCRIPT_DIR / "fabric-scan.sh"
KEY = "FABRIC_SCAN_MIN_INTERVAL_SECONDS"

sys.path.insert(0, str(SCRIPT_DIR))
import backup_import  # noqa: E402


class IntervalSettingTests(unittest.TestCase):
    def offered(self):
        start = SETUP_PAGE.index('<select id="sched-fabric-scan"')
        markup = SETUP_PAGE[start:SETUP_PAGE.index("</select>", start)]
        return [int(value) for value in re.findall(r'<option value="(\d+)"', markup)]

    def test_page_and_backend_offer_the_same_intervals(self):
        accepted = re.search(r"(?m)^FABRIC_SCAN_INTERVALS = \(([0-9, ]+)\)$", SETUP_API).group(1)
        self.assertEqual(self.offered(), [int(value) for value in accepted.split(",")])
        self.assertEqual(self.offered()[0], 300)  # the default of fabric-scan.sh

    def test_it_is_saved_with_the_schedules_and_read_back(self):
        self.assertIn("        schedule_conf['%s'] = fabric_scan_seconds\n" % KEY, SETUP_API)
        self.assertIn("write_conf(dict(in_cron, **chosen, **schedule_conf))\n", SETUP_API)
        self.assertIn("int(read_conf().get('%s', 300))" % KEY, SETUP_API)

    def test_every_reader_of_the_config_file_knows_the_setting(self):
        self.assertIn('    "%s",\n' % KEY, NFA_CONFIG)
        self.assertIn("            %s|\\\n" % KEY, INSTALL)
        self.assertIn("'%s'," % KEY, SETUP_API)  # travels in a backup bundle
        for seconds in self.offered():
            self.assertEqual(
                backup_import._validate_portable_preference(KEY, str(seconds), None), str(seconds))

    def test_installer_carries_it_across_an_update(self):
        start = INSTALL.index("\nrender_runtime_tuning_config() {\n") + 1
        function = INSTALL[start:INSTALL.index("\n}\n", start) + 3]
        arguments = " ".join(["'*/10 * * * *'", "'0 */12 * * *'"] + ["false"] * 2 + ["100"] * 6)

        def rendered(**env):
            result = subprocess.run(
                ["bash", "-c", function + "\nrender_runtime_tuning_config " + arguments],
                env={**{k: v for k, v in os.environ.items() if k != KEY}, **env},
                capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout

        self.assertIn("\n%s=900\n" % KEY, rendered(**{KEY: "900"}))
        self.assertIn("\n%s=300\n" % KEY, rendered())
        self.assertIn("\n%s=300\n" % KEY, rendered(**{KEY: "soon"}))


class ScanObeysTheIntervalTests(unittest.TestCase):
    def run_scan(self, interval, age, list_age=None):
        root = Path(tempfile.mkdtemp(prefix="nfa-scan-interval."))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / "nfa").mkdir()
        helper = root / "nfa-config"
        helper.write_text("#!/usr/bin/env bash\necho \"NFA_DIR='%s'\"\necho \"%s='%s'\"\n"
                          % (root / "nfa", KEY, interval), encoding="utf-8")
        helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
        last = root / "last-success"
        last.write_text("%d\n" % (time.time() - age), encoding="utf-8")
        devices = root / "devices.yaml"
        if list_age is not None:
            devices.write_text("devices: {}\n", encoding="utf-8")
            os.utime(devices, (time.time() - list_age,) * 2)
        self.lock = root / "pipeline.lock"
        env = {key: value for key, value in os.environ.items()
               if key not in ("NFA_FABRIC_SCAN_FORCE", "NFA_MONITOR_LOCK_HELD", "NFA_CRON", KEY)}
        env.update(NFA_CONFIG_HELPER=str(helper), NFA_MONITOR_LOCK_FILE=str(self.lock),
                   FABRIC_SCAN_LOCK_FILE=str(root / "scan.lock"),
                   FABRIC_SCAN_LAST_SUCCESS_FILE=str(last),
                   FABRIC_SCAN_DEVICES_FILE=str(devices), TMPDIR=str(root))
        return subprocess.run(["bash", str(FABRIC_SCAN)], env=env, capture_output=True, text=True,
                              timeout=60)

    @unittest.skipUnless(shutil.which("flock"), "fabric-scan.sh needs flock")
    def test_a_scan_younger_than_the_interval_is_not_repeated(self):
        result = self.run_scan(interval=1800, age=1000)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.lock.exists())
        self.run_scan(interval=900, age=1000)
        self.assertTrue(self.lock.exists())  # went on to its locks

    @unittest.skipUnless(shutil.which("flock"), "fabric-scan.sh needs flock")
    def test_a_device_list_saved_after_the_scan_is_scanned_at_once(self):
        for list_age, scans in ((2000, False), (500, True), (-500, False)):
            # The last one was saved while the clock of the server was ahead.
            with self.subTest(list_age=list_age):
                self.run_scan(interval=1800, age=1000, list_age=list_age)
                self.assertEqual(self.lock.exists(), scans)


class ContainerStorageWarningTests(unittest.TestCase):
    def test_backend_names_what_has_no_volume(self):
        start = SETUP_API.index("\nif action == 'env':\n")
        block = SETUP_API[start:SETUP_API.index("sys.exit(0)", start)]
        for label, path in (("settings", "os.path.join(nfa_dir, 'config')"),
                            ("system settings", "os.path.join(nfa_dir, 'system-config')"),
                            ("SSH keys", "os.path.join(home, '.ssh')"),
                            ("results", "os.path.join(nfa_dir, 'monitor-results')")):
            self.assertIn("('%s', %s)" % (label, path), block)
        self.assertIn("'volatile': volatile", block)

    def test_a_volume_on_the_file_system_of_the_containers_root_is_one_too(self):
        # As with Docker's storage driver vfs: the device is the same, only the mount table knows it
        start = SETUP_API.index("    volatile = []\n")
        block = textwrap.dedent(SETUP_API[start:SETUP_API.index("    answer = {'success'", start)])
        for mounted, lost in (({"/x/nfa/config", "/x/nfa/system-config"}, ["SSH keys", "results"]),
                              # The key and nfa.conf of the host, each mounted as a file
                              ({"~nobody-here/.ssh/id_ed25519", "/etc/nfa.conf", "/x/nfa/monitor-results"}, ["settings"])):
            with self.subTest(mounted=mounted):
                scope = {"os": os, "docker": True, "nfa_user": "nobody-here", "nfa_dir": "/x/nfa",
                         "inplace_update_is_mounted": lambda path: path in mounted}
                exec(block, scope)
                self.assertEqual(scope["volatile"], lost)
        self.assertIn("state['volume'] = inplace_update_is_mounted(directory)", SETUP_API)

    def test_those_paths_are_the_volumes_of_the_persistent_deployment(self):
        for mount in ("/home/nfa/nfa/config", "/home/nfa/nfa/system-config", "/home/nfa/.ssh",
                      "/home/nfa/nfa/monitor-results"):
            self.assertRegex(DOCKER_DOC, r"(?m)^  -v [a-z-]+:%s \\$" % re.escape(mount))
        # The note links to that section of the guide.
        self.assertIn("\n## Persistent deployment\n", DOCKER_DOC)
        self.assertIn("DOCKER.md#persistent-deployment'", SETUP_PAGE)


if __name__ == "__main__":
    unittest.main()
