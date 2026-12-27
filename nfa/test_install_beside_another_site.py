#!/usr/bin/env python3
"""A first installation on a host that is not empty.

Whether NFA can run there was found out at the end. nginx refused the site of
NFA beside one that is the default server of port 80, after everything was
installed: the next run then counted as an update, and the site stayed
switched on, so nginx did not start again after that. The nginx of nginx.org
ended the installation halfway. A program on port 80 was not noticed at all.
"""

import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")


def function(name):
    start = INSTALL.index(f"\n{name}() {{\n") + 1
    return INSTALL[start:INSTALL.index("\n}\n", start) + 3]


class InstallBesideAnotherSiteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.nginx = Path(temporary.name) / "nginx"
        self.available, self.enabled = self.nginx / "sites-available", self.nginx / "sites-enabled"
        for folder in (self.available, self.enabled):
            folder.mkdir(parents=True)

    def run_with_nginx(self, block, accepted=True, page="as packaged", package="nginx-common", default=True):
        """nginx of this test refuses the site of NFA unless "accepted"."""
        for path in [*self.enabled.iterdir(), *self.available.iterdir()] if self.enabled.exists() else []:
            path.unlink()
        if default:
            (self.available / "default").write_text(page)
            (self.enabled / "default").symlink_to("../sites-available/default")
        packaged = hashlib.md5(b"as packaged").hexdigest()
        script = f"""
            sudo() {{ "$@"; }}
            nginx() {{
                [[ {int(accepted)} == 1 || ! -L {self.enabled}/nfa ]] && {{ echo "test is successful" >&2; return 0; }}
                echo "a duplicate default server" >&2; return 1
            }}
            dpkg-query() {{
                [[ "$*" == *" {package}" ]] || {{ echo "no packages found" >&2; return 1; }}
                printf ' %s %s\\n' {self.nginx}/nginx.conf 0 {self.available}/default {packaged}
            }}
            {function("packaged_nginx_default")}
            {function("nginx_takes_nfa_site")}
            {block}""".replace("/etc/nginx", str(self.nginx))
        result = subprocess.run(["bash", "-ec", script], cwd=ROOT, capture_output=True, text=True, timeout=10)
        sites = {path.name: os.readlink(path) for path in self.enabled.iterdir()} if self.enabled.exists() else {}
        return result, sites

    def test_nginx_is_asked_before_nfa_is_installed_and_everything_is_as_before(self):
        for accepted in (True, False):
            for default in (True, False):
                with self.subTest(accepted=accepted, default=default):
                    result, sites = self.run_with_nginx("nginx_takes_nfa_site", accepted=accepted, default=default)
                    self.assertEqual(sites, {"default": "../sites-available/default"} if default else {})
                    self.assertEqual(result.returncode, 0 if accepted else 1, result.stderr)
                    if accepted:
                        self.assertEqual(result.stdout + result.stderr, "")
                    else:
                        self.assertIn("a duplicate default server\n", result.stderr)
                        self.assertIn("take default_server out of", result.stderr)

    def test_a_site_nfa_has_already_is_not_tried(self):
        # A clean installation over an old one: nginx runs with that site.
        result, sites = self.run_with_nginx(
            "ln -s ../sites-available/nfa /etc/nginx/sites-enabled/nfa; nginx_takes_nfa_site", accepted=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(sites), ["default", "nfa"])

    def test_an_nginx_without_sites_enabled_is_named(self):
        self.enabled.rmdir()
        result, _ = self.run_with_nginx("nginx_takes_nfa_site", default=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not the one of Ubuntu", result.stderr)

    def test_only_the_page_nginx_comes_with_is_switched_off(self):
        start = INSTALL.index("sudo ln -sf /etc/nginx/sites-available/nfa")
        block = INSTALL[start:INSTALL.index("sudo systemctl restart fcgiwrap", start)]
        for page, package, left in (
            ("as packaged", "nginx-common", ["nfa"]),
            ("server { server_name intranet.example; }", "nginx-common", ["default", "nfa"]),
            ("server { server_name intranet.example; }", "none", ["default", "nfa"]),
        ):
            with self.subTest(page=page, package=package):
                result, sites = self.run_with_nginx(block, page=page, package=package)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(sorted(sites), left)

    def port_80(self, programs, services=(), then="port_80_can_be_had"):
        lines = "".join(f'LISTEN 0 5 0.0.0.0:80 0.0.0.0:* users:(("{program}",pid=7,fd=6),("{program}",pid=8,fd=6))\n'
                        for program in programs)
        script = f"""
            sudo() {{ "$@"; }}
            ss() {{ [[ "$*" == *":80"* ]] && printf '%s' '{lines}'; }}
            systemctl() {{ [[ " {' '.join(services)} " == *" ${{@: -1}} "* ]]; }}
            {function("programs_on_port_80")}
            {function("port_80_can_be_had")}
            {then}"""
        return subprocess.run(["bash", "-ec", script], capture_output=True, text=True, timeout=10)

    def test_another_program_on_port_80_is_named(self):
        for programs, services, named in (
            ([], (), None),
            (["nginx"], ("nginx",), None),
            (["apache2"], ("nginx", "apache2"), None),
            (["nginx"], (), "nginx"),       # one in a container
            (["apache2"], ("nginx",), "apache2"),
            (["haproxy"], ("nginx",), "haproxy"),
            (["docker-proxy", "docker-proxy"], (), "docker-proxy"),
            (["nginx", "haproxy", "caddy"], ("nginx",), "caddy, haproxy"),
        ):
            with self.subTest(programs=programs, services=services):
                result = self.port_80(programs, services)
                self.assertEqual(result.returncode, 1 if named else 0, result.stderr)
                if named:
                    self.assertIn(f"Port 80 is in use by: {named}\n", result.stderr)
                else:
                    self.assertEqual(result.stderr, "")

    def test_an_apache_on_another_port_is_left_alone(self):
        start = INSTALL.index("    if programs_on_port_80 | grep -qx apache2; then")
        block = INSTALL[start:INSTALL.index("\n    fi\n", start) + 8]
        stops = 'AUTO_YES=true; systemctl() { echo "systemctl $*"; }\n' + block
        self.assertIn("systemctl stop apache2", self.port_80(["apache2"], then=stops).stdout)
        result = self.port_80(["nginx"], ("apache2", "nginx"), then=stops)
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_all_this_is_asked_before_anything_changes(self):
        clean = INSTALL.index('read -p "  Clean install? [y/N]: "')
        first = INSTALL.index('if [[ "$INSTALL_MODE" == "fresh" ]]; then', clean)
        order = [
            (clean, "port_80_can_be_had || exit 1"),
            (clean, "quiesce_recovery_units_for_fresh_install || exit 1"),
            (clean, "sudo rm -f /etc/nfa.conf"),
            (first, "port_80_can_be_had || exit 1"),
            (first, "sudo systemctl stop apache2"),
            (first, "sudo apt install -y nginx"),
            (first, "nginx_takes_nfa_site || exit 1"),
            (first, "MONACO_DIR="),
            (first, "sudo cp -r etc/* /etc/"),
        ]
        places = [INSTALL.index(text, start) for start, text in order]
        self.assertEqual(places, sorted(places))


if __name__ == "__main__":
    unittest.main()
