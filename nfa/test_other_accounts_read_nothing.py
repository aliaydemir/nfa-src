#!/usr/bin/env python3
"""Every account of the server could read the switch configurations and raw logs below the web root.

The web server hands them out after a login only, and ~/nfa is closed to other accounts;
the copies in /var/www/html were open to everyone with a shell on the server.
"""
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLOSED = {"configs", "hstr", "monitor-results", "generated_config_folder"}


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


class ClosedFolders(unittest.TestCase):
    def test_the_installer_closes_them_after_it_has_opened_the_web_root(self):
        text = read("install.sh")
        opened = text.index('sudo find "${_web_entries[@]}" -type d -exec chmod 775 {} +\n')
        closing = re.search(r'sudo chmod 770 ((?:"\$WEB_ROOT/[a-z_-]+"(?: \\\n\s+| )?)+)', text[opened:])
        self.assertEqual(set(re.findall(r'WEB_ROOT/([a-z_-]+)"', closing[1])), CLOSED)
        self.assertNotRegex(text[opened + closing.end():], r'chmod[^\n]*\b7?75\b[^\n]*WEB_ROOT/(?:%s)' % "|".join(CLOSED))

    def test_a_new_generation_of_reports_is_closed_too(self):
        # Each scan puts a new folder in the place of monitor-results
        function = re.search(r"(?m)^normalize_web_stage_permissions\(\) \{\n.*?^\}\n", read("nfa/monitor.sh"), re.S)[0]
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder) / "stage"
            (stage / "export").mkdir(parents=True, mode=0o700)
            (stage / "export/bgp.json").write_text("{}")
            subprocess.run(["bash", "-c", 'chown() { :; }; run() { "$@"; }; NFA_PRIV=(run)\n' + function + 'normalize_web_stage_permissions "$1"', "-", str(stage)], check=True)
            modes = [stat.S_IMODE(os.stat(path).st_mode) for path in (stage, stage / "export", stage / "export/bgp.json")]
        self.assertEqual(modes, [0o770, 0o775, 0o664])

    def test_who_makes_one_of_them_makes_it_closed(self):
        self.assertIn('-g www-data -m 770 "$WEB_ROOT/hstr"', read("nfa/check-lldp.sh"))
        self.assertIn('root_run chmod 770 "$WEB_CONFIG_DIR"\n', read("nfa/get-configs.sh"))
        start = read("docker/docker-entrypoint.sh")
        self.assertIn("chmod 770 /var/www/html/hstr /var/www/html/configs /var/www/html/monitor-results\n", start)
        folder = start.rindex("chmod 770 /var/www/html/generated_config_folder\n")
        self.assertNotRegex(start[folder:], r"chmod 775[^\n]*(?:%s)" % "|".join(CLOSED))
        self.assertIn("os.chmod(download_dir, 0o770)", read("html/fabric-api.sh"))


if __name__ == "__main__":
    unittest.main()
