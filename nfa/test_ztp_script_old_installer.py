#!/usr/bin/env python3
"""A new switch comes from the factory with Cumulus Linux 5.7 or older.

"onie-install -t FILE" came with 5.8, by the packages of all releases. The ZTP
script handed the config over with it: the old installer refused the command,
and the switch stayed on its old release without a config.
"""

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The help text in the installer tells the releases apart.
INSTALLER = """#!/bin/sh
: '
-z
        Zero Touch Provisioning: Stage a Cumulus ZTP script
%s
'
echo "$@" >> "$CALLS"
"""
HELP_SINCE_5_8 = "-t\n        startup.yaml: Stage Cumulus NVUE startup.yaml file"
SURROUNDINGS = """
ping_until_reachable() { :; }
reboot() { echo rebooted; }
init_ztp() { echo "not on the old release"; return 1; }
CUMULUS_CURRENT_RELEASE=5.7.0 CUMULUS_TARGET_RELEASE=5.19.0 MY_HOSTNAME=leaf-01
IMAGE_SERVER=http://192.0.2.1/image.bin IMAGE_SERVER_PING_TARGET=192.0.2.1
ZTP_URL=http://192.0.2.1/cumulus-ztp.sh
"""


class OldInstallerTests(unittest.TestCase):
    def install(self, source, *, knows_config, config):
        """The step that installs another release: how the installer was called, what the script said."""
        text = (ROOT / "html" / source).read_text(encoding="utf-8")
        start = text.index('    if [ "$CUMULUS_TARGET_RELEASE" != "$CUMULUS_CURRENT_RELEASE" ]; then')
        step = text[start:text.index("\n    return 0\n}", start)].replace("\\\\\n", "\\\n")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            installer = root / "onie-install"
            installer.write_text(INSTALLER % (HELP_SINCE_5_8 if knows_config else ""), encoding="utf-8")
            installer.chmod(0o755)
            (root / "work").mkdir()
            script = (f"{SURROUNDINGS}WORK_DIR={root}/work CONFIG_FILE={config}\nrun() {{\n"
                      + step.replace("/usr/cumulus/bin/onie-install", str(installer)) + "\n}\nrun\n")
            ran = subprocess.run(["bash", "-c", script], env={"PATH": "/usr/bin:/bin", "CALLS": str(root / "calls")},
                                 capture_output=True, text=True, timeout=20)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
            self.assertIn("rebooted", ran.stdout)
            return (root / "calls").read_text(encoding="utf-8").strip(), ran.stdout

    def test_the_awk_of_the_old_releases_reads_the_serial_mapping(self):
        """mawk 1.3.3 takes "[[:alnum:]]" for five letters and a bracket: it refused every mapping, and with it the switch."""
        for source in ("cumulus-ztp.sh", "provision.html"):
            with self.subTest(source=source):
                text = (ROOT / "html" / source).read_text(encoding="utf-8")
                start = text.index("awk -v wanted=")
                program = text[start:text.index("\n    '\n", start)]
                self.assertIn("function serial_ok(value)", program)
                self.assertNotRegex("".join(line for line in program.splitlines(True) if not line.lstrip().startswith("#")), r"\[:\w+:\]|\{\d+,?\d*\}")

    def test_the_old_installer_gets_the_image_and_the_script_alone(self):
        image = "-fa -i http://192.0.2.1/image.bin -z http://192.0.2.1/cumulus-ztp.sh"
        for source in ("cumulus-ztp.sh", "provision.html"):  # the packaged script and the one the page writes
            with self.subTest(source=source):
                called, said = self.install(source, knows_config=False, config="/tmp/startup.yaml")
                self.assertEqual(called, image)
                self.assertIn("it follows on 5.19.0", said)
                called, _said = self.install(source, knows_config=True, config="/tmp/startup.yaml")
                self.assertEqual(called, image + " -t /tmp/startup.yaml")
                self.assertEqual(self.install(source, knows_config=True, config="")[0], image)


if __name__ == "__main__":
    unittest.main()
