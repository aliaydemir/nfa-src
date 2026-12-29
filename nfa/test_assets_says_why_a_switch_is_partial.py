#!/usr/bin/env python3
"""A switch where sudo asks for a password says so on Assets.

NFA could log in there, so the switch was a success, and every page that needs
root on it was partial or failed. Only Verify in Setup knew the reason.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

NFA = Path(__file__).resolve().parent
sys.path.insert(0, str(NFA))

import assets_api  # noqa: E402

# Runs the function of the collector here, with the commands of one switch.
SSH = r"""#!/bin/bash
host=${*: -2:1}; host=${host#*@}
[ "$host" != 192.0.2.4 ] || exit 255
sudo() {
    case "$host $*" in
        "192.0.2.1 -n dmidecode -s system-serial-number") echo MT1 ;;
        "192.0.2.1 -n dmidecode -s system-product-name") echo SN5600 ;;
        "192.0.2.3 -n true") ;;                     # a virtual switch: sudo works, no serial
        *) echo "sudo: a password is required" >&2; return 1 ;;
    esac
}
HOSTNAME=$host
eval "${*: -1}"
"""


class AssetsSudoTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.web = self.root / "web"
        self.web.mkdir()
        (self.root / "devices.yaml").write_text("devices:\n" + "".join(
            f"  192.0.2.{number}: {{hostname: {name}}}\n" for number, name in enumerate(
                ("leaf-01", "leaf-02", "leaf-03", "leaf-04"), 1)))
        for name, text in (("ssh", SSH), ("ping", "#!/bin/sh\n")):
            (self.root / name).write_text(text)
            (self.root / name).chmod(0o755)

    def collect(self):
        user = subprocess.run(["id", "-gn"], capture_output=True, text=True, check=True).stdout.strip()
        result = subprocess.run(["bash", str(NFA / "assets.sh")], capture_output=True, text=True, timeout=60, env={
            **os.environ, "NFA_CONFIG_HELPER": "/nonexistent", "WEB_ROOT": str(self.web),
            "NFA_MONITOR_LOCK_FILE": str(self.root / "lock"), "ASSETS_WEB_GROUP": user,
            "NFA_DEVICES_FILE": str(self.root / "devices.yaml"), "NFA_ASSETS_FILE": str(self.root / "assets.ini"),
            "ASSETS_SSH_BIN": str(self.root / "ssh"), "ASSETS_PING_BIN": str(self.root / "ping"),
            "ASSETS_SUDO_BIN": "false"})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_reason_reaches_the_page(self):
        self.collect()
        report = (self.root / "assets.ini").read_text().splitlines()[3:]
        self.assertEqual({len(line.split()) for line in report}, {9})     # other programs read this file
        cache = json.loads((self.web / "device-cache.json").read_text())
        self.assertEqual({host for host, entry in cache.items() if entry.get("sudo_password_required")}, {"leaf-02"})
        rows = {row["device_name"]: row for row in assets_api.load_assets_payload(
            self.root / "assets.ini", self.root / "devices.yaml", cache_path=self.web / "device-cache.json")["rows"]}
        self.assertEqual({name: (row["status"], row["sudo_password_required"]) for name, row in rows.items()}, {
            "leaf-01": ("OK", False), "leaf-02": ("OK", True), "leaf-03": ("OK", False), "leaf-04": ("SSH-FAILED", False)})
        self.assertEqual((rows["leaf-01"]["serial_number"], rows["leaf-01"]["model"]), ("MT1", "SN5600"))

    def test_a_cache_that_cannot_be_read_changes_nothing(self):
        self.collect()
        for content in (None, "", "[]", '{"leaf-02": 1}'):
            cache = self.web / "device-cache.json"
            cache.unlink(missing_ok=True)
            if content is not None:
                cache.write_text(content)
            rows = assets_api.load_assets_payload(
                self.root / "assets.ini", self.root / "devices.yaml", cache_path=cache)["rows"]
            self.assertFalse(any(row["sudo_password_required"] for row in rows))


if __name__ == "__main__":
    unittest.main()
