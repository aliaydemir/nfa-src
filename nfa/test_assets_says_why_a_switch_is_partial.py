#!/usr/bin/env python3
"""A switch where sudo asks for a password says so on Assets.

NFA could log in there, so the switch was a success, and every page that needs
root on it was partial or failed. Only Verify in Setup knew the reason.
"""

import json
import os
import shutil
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
echo "$host" >> "${0%/*}/asked"
[ "$host" != 192.0.2.4 ] || exit 255
[ "$host" != "$LOST" ] || [ "$(grep -cx "$host" "${0%/*}/asked")" -gt 1 ] || exit 255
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

    def collect(self, ping="#!/bin/sh\n", **environment):
        (self.root / "ping").write_text(ping)
        user = subprocess.run(["id", "-gn"], capture_output=True, text=True, check=True).stdout.strip()
        result = subprocess.run(["bash", str(NFA / "assets.sh")], capture_output=True, text=True, timeout=60, env={
            **os.environ, "NFA_CONFIG_HELPER": "/nonexistent", "WEB_ROOT": str(self.web),
            "NFA_MONITOR_LOCK_FILE": str(self.root / "lock"), "ASSETS_WEB_GROUP": user,
            "NFA_DEVICES_FILE": str(self.root / "devices.yaml"), "NFA_ASSETS_FILE": str(self.root / "assets.ini"),
            "ASSETS_SSH_BIN": str(self.root / "ssh"), "ASSETS_PING_BIN": str(self.root / "ping"),
            "ASSETS_SUDO_BIN": "false", **environment})
        self.assertEqual(result.returncode, 0, result.stderr)

    def statuses(self):
        return {line.split()[0]: line.split()[7] for line in (self.root / "assets.ini").read_text().splitlines()[3:]}

    def test_one_lost_connection_is_not_a_switch_that_is_gone(self):
        """Every report of that scan was without the switch, and "Device Unreachable" went out."""
        self.collect(LOST="192.0.2.3")
        self.assertEqual(self.statuses(), {"leaf-01": "OK", "leaf-02": "OK", "leaf-03": "OK", "leaf-04": "SSH-FAILED"})
        asked = (self.root / "asked").read_text().split()
        self.assertEqual([asked.count(f"192.0.2.{number}") for number in (1, 2, 3, 4)], [1, 1, 2, 2])
        # One that does not even answer ping is off: it does not hold up the scan.
        (self.root / "asked").unlink()
        self.collect(ping='#!/bin/sh\nfor a; do :; done; [ "$a" != 192.0.2.4 ]\n')
        self.assertEqual(self.statuses()["leaf-04"], "NO-INFO")
        self.assertEqual((self.root / "asked").read_text().split().count("192.0.2.4"), 1)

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

    def test_a_switch_that_its_neighbors_still_see_runs(self):
        """Only its management link had failed, and the page sent people to look for its power."""
        self.collect()
        folder = self.root / "lldp-results"
        folder.mkdir()
        sidecar = folder / "lldp_neighbors.json"
        seen = lambda: [row["device_name"] for row in assets_api.load_assets_payload(
            self.root / "assets.ini", self.root / "devices.yaml")["rows"] if row["neighbors_see_it"]]
        self.assertEqual(seen(), [])
        report = {"neighbors": {"leaf-01": {"swp1": {"device": "LEAF-04", "port": "swp1"}, "swp2": {"device": "leaf-03", "port": "swp1"}}},
                  "ports": {"leaf-01": {"swp1": {"oper": "UP"}, "swp2": {"oper": "UP"}}}}
        sidecar.write_text(json.dumps(report))
        self.assertEqual(seen(), ["leaf-04"])
        # Heard before the switch stopped to answer, and a port that has gone down since: nothing is known
        os.utime(sidecar, (1, 1))
        self.assertEqual(seen(), [])
        report["ports"]["leaf-01"]["swp1"]["oper"] = "DOWN"
        sidecar.write_text(json.dumps(report))
        self.assertEqual(seen(), [])
        sidecar.write_text("[]")
        self.assertEqual(seen(), [])

    def test_a_switch_with_the_password_that_it_was_shipped_with(self):
        self.collect()
        folder = self.root / "lldp-results"
        folder.mkdir()
        sidecar = folder / "lldp_neighbors.json"
        said = lambda: {row["device_name"]: row["factory_password"] for row in assets_api.load_assets_payload(
            self.root / "assets.ini", self.root / "devices.yaml")["rows"] if row["factory_password"]}
        self.assertEqual(said(), {})
        # leaf-04 does not answer: what was so before is not known to be so now
        sidecar.write_text(json.dumps({"factory_passwords": {"LEAF-01": "account", "leaf-02": "nvue", "leaf-03": "<b>", "leaf-04": "account"}}))
        self.assertEqual(said(), {"leaf-01": "account", "leaf-02": "nvue"})
        for content in ("", "[]", '{"factory_passwords": []}', '{"factory_passwords": {"leaf-01": ["account"]}}'):
            sidecar.write_text(content)
            self.assertEqual(said(), {}, content)
        # The page of an operator does not say which switches these are
        sidecar.write_text(json.dumps({"factory_passwords": {"leaf-01": "account"}}))
        web = self.root / "cgi"
        web.mkdir()
        shutil.copy(NFA.parent / "html/assets-api.sh", web)
        (web / "auth-guard.sh").write_text("require_auth() { export NFA_AUTH_ROLE=$ROLE; }\n")
        for role, found in (("admin", {"leaf-01": "account"}), ("operator", {}), ("", {})):
            ran = subprocess.run(["bash", web / "assets-api.sh"], capture_output=True, text=True, timeout=30,
                                 env={"PATH": os.environ["PATH"], "ROLE": role, "REQUEST_METHOD": "GET", "NFA_DIR": str(self.root), "NFA_CONFIG_HELPER": "/nonexistent", "PYTHONPATH": str(NFA)})
            rows = json.loads(ran.stdout.partition("\n\n")[2])["rows"]
            self.assertEqual(({row["device_name"]: row["factory_password"] for row in rows if row["factory_password"]}, len(rows)), (found, 4), role)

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
