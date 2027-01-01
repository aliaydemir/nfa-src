"""A new container has no devices and no report yet. That is no error, and its answer says what to do."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import assets_api

ROOT = Path(__file__).resolve().parents[1]
NONE = "No devices yet. Add them under Assets → Edit Devices."


class NewInstallationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.nfa = Path(tmp.name)
        for name in ("parse_devices.py", "addressing.py"):
            shutil.copy(ROOT / "nfa" / name, self.nfa)

    def devices(self, text, page):
        """What html/PAGE answers for a list of devices with this text."""
        (self.nfa / "devices.yaml").write_text(text)
        source = (ROOT / "html" / page).read_text(encoding="utf-8")
        functions = "".join(re.search(rf"(?ms)^{name}\(\) \{{\n.*?^\}}\n", source).group(0)
                            for name in ("inventory_json", "list_devices") if f"\n{name}() {{\n" in source)
        answer = subprocess.run(["bash", "-c", functions + "list_devices"], capture_output=True, text=True, timeout=30,
                                env={"PATH": os.environ["PATH"], "HOME": str(self.nfa), "NFA_DIR": str(self.nfa), "ANSIBLE_DIR": ""})
        return json.loads(answer.stdout)

    def test_no_device_is_no_broken_list(self):
        for page in ("fabric-api.sh", "search-api.sh"):
            for text in ("devices: {}\n", "defaults:\n  username: cumulus\ndevices:\n", "", "# none yet\n"):
                with self.subTest(page=page, text=text):
                    self.assertEqual(self.devices(text, page), {"success": False, "no_devices": True, "error": NONE})
            broken = self.devices("devices: [1\n", page)
            self.assertFalse(broken["success"])
            self.assertNotIn("no_devices", broken)
            self.assertTrue(self.devices("devices:\n  192.0.2.1: leaf-01 @leaf\n", page)["success"])

    def test_the_first_report_of_assets(self):
        (self.nfa / "devices.yaml").write_text("devices: {}\n")
        with self.assertRaisesRegex(assets_api.AssetReportError, "^No scan yet. Once there are devices under Edit Devices, the report appears after the first scan "):
            assets_api.load_assets_payload(self.nfa / "assets.ini", self.nfa / "devices.yaml")
        (self.nfa / "assets.ini").mkdir()       # there, and cannot be read
        with self.assertRaisesRegex(assets_api.AssetReportError, "^Assets report is unavailable: "):
            assets_api.load_assets_payload(self.nfa / "assets.ini", self.nfa / "devices.yaml")


if __name__ == "__main__":
    unittest.main()
