#!/usr/bin/env python3
"""The web pages start nothing as the NFA account that sudo does not allow them.

"Run Fabric Scan" on the Search page went through `sudo -u nfa nohup env ...`.
The rule of the installer names neither, so the button failed on every native
installation. The container did not show it, its web server is root, and the
tests had a sudo that allowed everything.
"""

from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from test_dhcp_multi_pool import shell_function

ROOT = Path(__file__).resolve().parents[1]
RULE = re.compile(r'"www-data ALL=\((?:\$NFA_USER|nfa)\) NOPASSWD: ([^"]+)"')


def allowed(source):
    return RULE.search((ROOT / source).read_text(encoding="utf-8")).group(1).split(", ")


class SudoRuleTests(unittest.TestCase):
    def test_the_image_and_the_installer_allow_the_same(self):
        self.assertEqual(allowed("install.sh"), allowed("docker/Dockerfile"))
        self.assertIn("/usr/bin/bash", allowed("install.sh"))

    def test_every_command_of_the_pages_is_allowed(self):
        names = {command.rsplit("/", 1)[1] for command in allowed("install.sh")}
        found = 0
        for path in sorted((ROOT / "html").glob("*.sh")):
            text = path.read_text(encoding="utf-8")
            started = re.findall(r'sudo(?: -n| -H)* -u "\$NFA_USER"(?: -n| -H)* +([^\s\\]+)', text)
            started += re.findall(r"""'-u',\s*(?:nfa_user|NFA_USER|os\.environ\.get\('NFA_USER', 'nfa'\)),\s*'([^']+)'""", text)
            for command in started:
                found += 1
                with self.subTest(page=path.name, command=command):
                    self.assertIn(command if command.startswith("/") else "/usr/bin/" + command,
                                  allowed("install.sh"), sorted(names))
        self.assertGreater(found, 40)

    def test_the_scan_button_starts_a_scan_that_is_not_put_off(self):
        api = (ROOT / "html/search-api.sh").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory(prefix="nfa scan.") as folder:
            root = Path(folder)
            (root / "fabric-scan.sh").write_text('#!/bin/bash\necho "$0 $NFA_FABRIC_SCAN_FORCE" > "$(dirname "$0")/started"\n')
            function = shell_function(api, "run_fabric_scan").replace("/tmp/fabric-scan.log", str(root / "log").replace(" ", "\\ "))
            result = subprocess.run(["bash", "-c", """
                sudo() {
                    [[ "$1 $2 $3" == "-n -u nfa-service" ]] || return 1
                    shift 3
                    case ", $ALLOWED, " in *", $1, "*) "$@" ;; *) return 1 ;; esac
                }
                pgrep() { return 1; }
                """ + function + "\nrun_fabric_scan"], capture_output=True, text=True, timeout=20,
                env={"PATH": "/usr/bin:/bin", "NFA_USER": "nfa-service", "NFA_DIR": folder,
                     "ALLOWED": ", ".join(allowed("install.sh"))})
            self.assertIn('"started": true', result.stdout, result.stderr)
            self.assertEqual((root / "started").read_text(), "%s/fabric-scan.sh 1\n" % folder)


if __name__ == "__main__":
    unittest.main()
