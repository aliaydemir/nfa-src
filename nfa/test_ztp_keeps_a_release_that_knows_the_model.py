#!/usr/bin/env python3
"""ZTP has one target release for all switches. A new model that comes with a later one is not taken down to
a release that does not know it: it would start without its ports, and the installer does not object.

What a model needs is NVIDIA's list "Minimum Cumulus Linux Release for Each Switch Model"; the SN4600C is missing
there and has its release from "What's New in Cumulus Linux 5.1". Another model that is not in it keeps its release as well.
"""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = (Path(__file__).resolve().parents[1] / "html/cumulus-ztp.sh").read_text(encoding="utf-8")
FUNCTIONS = SCRIPT[SCRIPT.index("function switch_model(){"):SCRIPT.index("function init_ztp(){")]
NOT_IN_IT = "is not in NVIDIA's list of minimum releases: it keeps {} and is not taken down to {}"


class ModelTests(unittest.TestCase):
    def run_it(self, script, platform="", product="", **variables):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, answer in (("platform-detect", platform), ("dmidecode", product)):
                (root / name).write_text(f"#!/bin/sh\n[ -n '{answer}' ] || exit 1\nprintf '%s\\n' '{answer}'\n")
                (root / name).chmod(0o755)
            (root / "onie-install").write_text('#!/bin/sh\necho "INSTALLS $*"\n')
            (root / "onie-install").chmod(0o755)
            ran = subprocess.run(["bash", "-c", f"{FUNCTIONS}\n{script}".replace("/usr/cumulus/bin/onie-install", str(root / "onie-install"))],
                                 env={"PATH": f"{root}:/usr/bin:/bin", **variables}, capture_output=True, text=True, timeout=20)
        self.assertEqual(ran.stderr, "")
        return ran.stdout.strip()

    def why(self, platform, runs, target, product=""):
        return self.run_it("why_it_keeps_its_release", platform, product, CUMULUS_CURRENT_RELEASE=runs, CUMULUS_TARGET_RELEASE=target)

    def test_the_name_of_the_model(self):
        for platform, product, model in (
                ("nvidia,sn5610", "", "SN5610"), ("nvidia,sn2201_m", "", "SN2201-M"), ("nvidia,sn6600_ld", "", "SN6600-LD"), ("mlnx,msn3700c", "", "SN3700C"),
                ("mlnx,x86_MSN2100", "", "SN2100"), ("mlnx,simx_sn5640", "", "SN5640"), ("mlnx,x86", "MSN2410-CB2F", "SN2410"), ("mlnx,x86", "", ""), ("cumulus,vx", "Standard PC", ""), ("", "", "")):
            self.assertEqual(self.run_it("switch_model", platform, product), model, (platform, product))

    def test_a_model_that_needs_a_later_release(self):
        self.assertEqual(self.why("nvidia,sn5610", "5.14.0", "5.9.3"), "SN5610 needs 5.13.1 or later: it keeps 5.14.0 and is not taken down to 5.9.3")
        self.assertEqual(self.why("nvidia,sn2201_m", "5.14.0", "5.9.3"), "SN2201-M needs 5.11.0 or later: it keeps 5.14.0 and is not taken down to 5.9.3")
        self.assertEqual(self.why("nvidia,sn6600_ld", "5.19.0", "5.17.0"), "SN6600-LD needs 5.18.2 or later: it keeps 5.19.0 and is not taken down to 5.17.0")

    def test_a_model_that_is_not_in_the_list(self):
        self.assertEqual(self.why("nvidia,sn5640", "5.10.0", "5.9.3"), "SN5640 " + NOT_IN_IT.format("5.10.0", "5.9.3"))
        self.assertEqual(self.why("nvidia,sn5600d", "5.14.0", "5.9.3"), "SN5600D " + NOT_IN_IT.format("5.14.0", "5.9.3"))      # it is, without a release
        self.assertEqual(self.why("", "5.14.0", "5.9.3"), "The model of this switch " + NOT_IN_IT.format("5.14.0", "5.9.3"))

    def test_a_model_that_the_older_release_knows(self):
        for platform in ("nvidia,sn5600", "nvidia,sn5400", "nvidia,sn2201", "mlnx,msn3700", "mlnx,msn4600", "mlnx,msn4600c", "mlnx,x86_MSN2700"):
            self.assertEqual(self.why(platform, "5.14.0", "5.9.3"), "", platform)
        self.assertEqual(self.why("mlnx,x86", "5.14.0", "5.9.3", "MSN2700-CS2F"), "")
        self.assertEqual(self.why("nvidia,sn5610", "5.14.0", "5.13.1"), "")

    def test_a_later_release_is_for_every_model(self):
        for platform in ("nvidia,sn5610", "nvidia,sn5640", ""):
            self.assertEqual([self.why(platform, "5.9.3", target) for target in ("5.10.0", "5.14.0", "5.9.3")], ["", "", ""], platform)

    def step(self, platform, **variables):
        start = SCRIPT.index("    STAYS=$(why_it_keeps_its_release)")
        step = SCRIPT[start:SCRIPT.index("\n    return 0\n}", start)]
        with tempfile.TemporaryDirectory() as folder:
            return self.run_it('reboot() { echo REBOOTS; }\ninit_ztp() { echo "SETS IT UP with $CONFIG_FILE"; return 7; }\n'
                               f"run() {{\n{step}\n}}\nrun; echo \"ended with $?\"", platform, WORK_DIR=folder + "/work", CONFIG_FILE="/work/startup.yaml", IMAGE_SERVER="http://192.0.2.1/image.bin",
                               ZTP_URL="http://192.0.2.1/cumulus-ztp.sh", MY_HOSTNAME="leaf-01", CUMULUS_CURRENT_RELEASE="5.14.0", CUMULUS_TARGET_RELEASE="5.9.3", **variables).splitlines()

    def test_it_gets_its_configuration_all_the_same(self):
        self.assertEqual(self.step("nvidia,sn5640"), ["SN5640 " + NOT_IN_IT.format("5.14.0", "5.9.3"), "SETS IT UP with /work/startup.yaml", "ended with 7"])
        said = self.step("nvidia,sn5600")
        self.assertEqual(said[0], "Version mismatch: 5.14.0 -> 5.9.3")
        self.assertIn("REBOOTS", said)
        self.assertEqual(len([line for line in said if line.startswith("INSTALLS -fa -i http://192.0.2.1/image.bin")]), 1)

    def test_every_model_of_the_list_has_a_release(self):
        listed = re.findall(r"^ +(SN[\w|-]+)\) echo (\d+\.\d+\.\d+) ;;$", FUNCTIONS, re.M)
        models = [model for names, _release in listed for model in names.split("|")]
        self.assertEqual((len(models), len(set(models))), (17, 17))


if __name__ == "__main__":
    unittest.main()
