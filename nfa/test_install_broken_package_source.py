#!/usr/bin/env python3
"""One package source that cannot be read does not stop an installation.

A server that is not new often has an old source of another vendor. "apt
update" ends with an error then and goes on with the others; the installer
stopped, although every package it needs could be had. A new server updates
itself after its first boot and holds the lock of apt: that stopped it too.
"""

from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")


class BrokenPackageSourceTests(unittest.TestCase):
    def install_packages(self, answers, install=0):
        """answers: what "apt-get update" says one after another ("" = all is well)."""
        start = INSTALL.index("update_package_lists() {")
        function = INSTALL[start:INSTALL.index("\n}\n", start) + 3]
        for name in ("install_packages() {", "has_cron() {"):
            start = INSTALL.index(name)
            function += INSTALL[start:INSTALL.index("\n}\n", start) + 3]
        start = INSTALL.index('    update_package_lists\n    install_packages apt nginx')
        step = INSTALL[start:INSTALL.index("    nginx_takes_nfa_site || exit 1", start)]
        cases = "".join(f"{number}) said='{answer}' ;; " for number, answer in enumerate(answers, 1))
        script = f"""
            count=$(mktemp); echo 0 > "$count"
            sleep() {{ echo "slept $1"; }}
            dpkg-query() {{ :; }}
            sudo() {{
                if [[ "$*" == *"apt-get update" ]]; then
                    echo $(( $(< "$count") + 1 )) > "$count"
                    case "$(< "$count")" in {cases} esac
                    [[ -z "$said" ]] || {{ echo "$said" >&2; return 100; }}
                    echo "Reading package lists..."
                else
                    echo "asked for $*"; return {install}
                fi
            }}
            {function}
            {step}
            echo "went on after $(< "$count")" """
        return subprocess.run(["bash", "-ec", script], capture_output=True, text=True, timeout=10)

    def test_there_is_no_refresh_beside_this_one(self):
        self.assertEqual(len(re.findall(r"apt(?:-get)? update", re.sub(r"(?m)^\s*#.*$", "", INSTALL))), 1)
        self.assertEqual(len(re.findall(r"(?m)^ +update_package_lists\b", INSTALL)), 4)

    def test_the_packages_decide(self):
        broken = "E: The repository does not have a Release file."
        result = self.install_packages([broken])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("nginx fcgiwrap", result.stdout)
        self.assertIn("went on after 1", result.stdout)
        self.assertIn(broken, result.stderr)
        self.assertIn("could not read every package source", result.stderr)
        result = self.install_packages([broken], install=100)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Package installation failed", result.stdout)

    def test_it_waits_for_another_apt(self):
        locked = "E: Could not get lock /var/lib/apt/lists/lock. It is held by process 97 (apt-get)"
        result = self.install_packages([locked, locked, ""])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("went on after 3", result.stdout)
        self.assertEqual(result.stdout.count("Waiting for another apt"), 1)
        self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
