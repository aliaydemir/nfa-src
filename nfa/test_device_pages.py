#!/usr/bin/env python3
"""Device pages: commands that hung or failed, log cards that showed the
wrong priority, configs served from the browser cache, and a column that did
not sort. Each was reproduced on a Cumulus Linux 5.18 switch or read from the
deployed files."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEVICE = (ROOT / "html" / "device.html").read_text(encoding="utf-8")
FABRIC_API = (ROOT / "html" / "fabric-api.sh").read_text(encoding="utf-8")
NGINX = (ROOT / "etc" / "nginx" / "sites-available" / "nfa").read_text(encoding="utf-8")
DRIFT = (ROOT / "nfa" / "process_config_drift_data.py").read_text(encoding="utf-8")
CONFIGS = (ROOT / "html" / "dev-conf.html").read_text(encoding="utf-8")


class DeviceCommandTests(unittest.TestCase):
    def prepared(self, command):
        """The command as run-device-command sends it to the switch."""
        start = FABRIC_API.index("    if re.match(r'(?:sudo\\s+)?(?:journalctl|systemctl)\\b', command)")
        end = FABRIC_API.index("    execution_command = command\n", start)
        namespace = {"re": re, "command": command}
        exec("if True:\n" + FABRIC_API[start:end], namespace)
        return namespace["command"]

    def test_a_pager_cannot_wait_for_a_key_under_the_pseudo_terminal(self):
        self.assertEqual(self.prepared("sudo journalctl -n 50"), "sudo journalctl --no-pager -n 50")
        self.assertEqual(self.prepared("journalctl -u frr -n 20"), "journalctl --no-pager -u frr -n 20")
        self.assertEqual(self.prepared("sudo systemctl status frr"), "sudo systemctl --no-pager status frr")
        for command in ("sudo journalctl -n 50 --no-pager", "nv show interface", "sudo vtysh -c 'show bgp summary'"):
            with self.subTest(command=command):
                self.assertEqual(self.prepared(command), command)

    def test_the_page_buttons_ask_for_commands_that_exist(self):
        self.assertIn("runCommand('sudo journalctl -n 50 --no-pager')", DEVICE)
        # NVUE has no BGP neighbor command without a VRF.
        self.assertNotIn("cmd = 'nv show router bgp neighbor'", DEVICE)
        builder = DEVICE[DEVICE.index("function runVrfCommand(prefix, suffix)"):]
        builder = builder[:builder.index("runCommand(cmd);")]
        self.assertEqual(builder.count("cmd = `${prefix} default ${suffix}`;"), 2)

    def test_each_log_card_asks_for_its_own_priority(self):
        block = DEVICE[DEVICE.index("const priorityMap = {"):]
        block = block[:block.index("};")]
        self.assertEqual(
            dict(re.findall(r"'(\w+)': '([\d.]+)'", block)),
            {"critical": "0..2", "error": "3..3", "warning": "4..4", "info": "5..6"})


class ConfigPagesTests(unittest.TestCase):
    def test_collected_configs_are_never_served_from_a_cache(self):
        block = NGINX[NGINX.index("location ^~ /configs/ {"):]
        block = block[:block.index("location ~ \\.(?:sh|pyc?)$")]
        self.assertIn('add_header Cache-Control "no-store, no-cache, must-revalidate, max-age=0";', block)
        self.assertEqual(len(re.findall(r"fetch\(`/configs/\$\{\w+\}`, \{ cache: 'no-store' \}\)", CONFIGS)), 2)
        self.assertNotRegex(CONFIGS, r"fetch\(`/configs/\$\{\w+\}`\)")

    def test_only_columns_that_hold_numbers_or_times_sort_as_numbers(self):
        numeric = re.compile(re.search(r"var num = /([^/]+)/i\.test", DRIFT).group(1), re.IGNORECASE)
        headers = re.findall(r"<th[^>]*>([^<]{1,30})</th>", DRIFT)
        self.assertIn("First Change", headers)
        by_kind = {name: bool(numeric.search(name)) for name in headers}
        self.assertFalse(by_kind["First Change"])
        self.assertFalse(by_kind["Device"])
        for name in ("Last Change", "Changes 7d", "Changes 30d", "Config Lines", "Last Collected", "Detected"):
            with self.subTest(column=name):
                self.assertTrue(by_kind[name])

    def test_the_hint_names_the_button_that_exists(self):
        self.assertNotIn("Refresh Configs", DRIFT)
        self.assertIn("Collect Configs", DRIFT)
        self.assertIn(">Collect Configs<", CONFIGS)



class BondListTests(unittest.TestCase):
    """The bond list of the device page comes from "nv show interface bonds"."""

    OUTPUT = (
        "Interface  Admin Status  Oper Status  Mode  Mlag ID  Lacp-rate\n"
        "---------  ------------  -----------  ----  -------  ---------\n"
        "bond_fw01  up            up           lacp  1        fast\n"
        "peerlink   up            up           lacp           fast\n"
        "po1        down          down         lacp           fast\n"
        "Error: something went wrong\n"
    )

    def test_a_bond_is_listed_whatever_it_is_called(self):
        import subprocess
        page = (ROOT / "html/device.html").read_text(encoding="utf-8")
        pattern = re.search(r"const match = line\.match\((/\^\(\[A-Za-z\].*?/)\);", page).group(1)
        script = (
            "const out = %s; const bonds = [];"
            "out.split('\\n').forEach(line => { const match = line.match(%s);"
            " if (match) bonds.push(match[1]); }); console.log(bonds.join(','));"
        ) % (json.dumps(self.OUTPUT), pattern)
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "bond_fw01,peerlink,po1")

if __name__ == "__main__":
    unittest.main()
