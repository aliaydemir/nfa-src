#!/usr/bin/env python3
"""A first installation on a host that is not empty.

Whether NFA can run there was found out at the end. nginx refused the site of
NFA beside one that is the default server of port 80, after everything was
installed: the next run then counted as an update, and the site stayed
switched on, so nginx did not start again after that. The nginx of nginx.org
ended the installation halfway. A program on port 80 was not noticed at all,
and the files of another website in /var/www/html were overwritten.
"""

import hashlib
import os
from pathlib import Path
import shutil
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

    def run_with_nginx(self, block, accepted=True, page="as packaged", package="nginx-common", default=True,
                       reads=True, other="", answer=None):
        """nginx of this test refuses the site of NFA unless "accepted", and shows its configuration for -T.
        "other" is what it has beside NFA; "answer" is what a person types (None: -y)."""
        for path in [*self.enabled.iterdir(), *self.available.iterdir()] if self.enabled.exists() else []:
            path.unlink()
        if default:
            (self.available / "default").write_text(page)
            (self.enabled / "default").symlink_to("../sites-available/default")
        (self.nginx / "other.conf").write_text(other)
        packaged = hashlib.md5(b"as packaged").hexdigest()
        script = f"""
            AUTO_YES={'true' if answer is None else 'false'}
            sudo() {{ "$@"; }}
            nginx() {{
                [[ {int(accepted)} == 1 || ! -L {self.enabled}/nfa ]] || {{ echo "a duplicate default server" >&2; return 1; }}
                echo "test is successful" >&2
                [[ "$1" == -T ]] || return 0
                cat {self.nginx}/other.conf
                [[ {int(reads)} == 0 ]] || cat {self.enabled}/* 2>/dev/null
            }}
            dpkg-query() {{
                [[ "$*" == *" {package}" ]] || {{ echo "no packages found" >&2; return 1; }}
                printf ' %s %s\\n' {self.nginx}/nginx.conf 0 {self.available}/default {packaged}
            }}
            {function("packaged_nginx_default")}
            {function("ask_about_another_website")}
            {function("nginx_takes_nfa_site")}
            {block}""".replace("/etc/nginx", str(self.nginx))
        result = subprocess.run(["bash", "-ec", script], cwd=ROOT, input=answer, capture_output=True, text=True, timeout=10)
        sites = {path.name: os.readlink(path) for path in self.enabled.iterdir()} if self.enabled.exists() else {}
        return result, sites

    def test_an_update_keeps_a_changed_site_and_names_it(self):
        """The guide lets an operator close the exports there: every update opened them again without a word."""
        site, shipped = self.available / "nfa", (ROOT / "etc/nginx/sites-available/nfa").read_text()
        note, copy = self.nginx / "nginx-site.sha256", self.available / "nfa.before-update"
        for before, noted, kept in (
                (shipped, False, False), (shipped + "# TLS\n", False, True), (shipped + "# TLS\n", True, True),
                ("an older version", True, False), ("an older version", False, True), (None, False, False)):
            with self.subTest(before=(before or "none")[-20:], noted=noted):
                for path in (site, note, copy):
                    path.unlink(missing_ok=True)
                left = before.replace("# TLS\n", "") if before else ""
                if noted:
                    note.write_text(f"{hashlib.sha256(left.encode()).hexdigest()}  {site}\n")
                if before is not None:
                    site.write_text(before)
                script = f"""sudo() {{ "$@"; }}
                    {function("keep_changed_nginx_site")}
                    _changed_nginx_site=""
                    keep_changed_nginx_site
                    echo "named: $_changed_nginx_site" """.replace("/etc/nginx", str(self.nginx)).replace(
                        "/var/lib/nfa", str(self.nginx)).replace(f"cmp -s etc/nginx", "cmp -s etc/nginx")
                result = subprocess.run(["bash", "-ec", script], cwd=ROOT, capture_output=True, text=True, timeout=10)
                self.assertEqual((result.returncode, result.stdout), (0, f"named: {copy if kept else ''}\n"), result.stderr)
                self.assertEqual(copy.read_text() if copy.exists() else None, before if kept else None)
        # What is noted is the file as it is after the last change of the installer
        self.assertLess(INSTALL.rindex("sed -i '/listen \\[::]/d' /etc/nginx/sites-available/nfa"),
                        INSTALL.index("sha256sum /etc/nginx/sites-available/nfa | sudo tee /var/lib/nfa/nginx-site.sha256.new"))
        self.assertLess(INSTALL.index('|| keep_changed_nginx_site'), INSTALL.index("sudo cp -r etc/* /etc/"))

    def test_the_site_of_an_older_version_is_not_a_changed_one(self):
        """Versions before 0.1.85 left no note: every first update from them would name a file that nobody changed."""
        site, copy = self.available / "nfa", self.available / "nfa.before-update"
        source = self.nginx / "source"
        (source / "etc/nginx/sites-available").mkdir(parents=True)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=/dev/null"]
        subprocess.run([*git, "init", "-q"], cwd=source, check=True)
        for text in ("server {} # old\n", "server {} # new\n"):
            (source / "etc/nginx/sites-available/nfa").write_text(text)
            subprocess.run([*git, "add", "."], cwd=source, check=True)
            subprocess.run([*git, "commit", "-q", "-m", "x"], cwd=source, check=True)
        script = f"""sudo() {{ "$@"; }}
            {function("keep_changed_nginx_site")}
            keep_changed_nginx_site""".replace("/etc/nginx", str(self.nginx)).replace("/var/lib/nfa", str(self.nginx))
        for with_git in (True, False):      # an archive has no history: rather one message too many
            for text, kept in (("server {} # old\n", not with_git), ("server {} # old, changed\n", True)):
                with self.subTest(text, with_git=with_git):
                    site.write_text(text)
                    copy.unlink(missing_ok=True)
                    subprocess.run(["bash", "-ec", script], cwd=source, check=True, timeout=10)
                    self.assertEqual(copy.exists(), kept)
            shutil.rmtree(source / ".git", ignore_errors=True)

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
                        self.assertIn("Take default_server out of", result.stderr)

    def test_a_site_nfa_has_already_is_not_tried(self):
        # A clean installation over an old one: nginx runs with that site.
        result, sites = self.run_with_nginx(
            "ln -s ../sites-available/nfa /etc/nginx/sites-enabled/nfa; nginx_takes_nfa_site", accepted=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(sites), ["default", "nfa"])

    def test_other_sites_of_nginx_are_a_reason_to_ask(self):
        # NFA is the default server of port 80: they lose what is not for their name.
        other = "    server {\n        listen 80;\n        server_name _;\n    }\n#server {\nserver { listen 443 ssl; }\n"
        for answer, goes_on in (("y\n", True), ("\n", False), (None, True)):
            with self.subTest(answer=answer):
                result, sites = self.run_with_nginx("nginx_takes_nfa_site", other=other, answer=answer)
                self.assertEqual(result.returncode, 0 if goes_on else 1, result.stderr)
                self.assertIn("another website: 2 other server block(s) of nginx.", result.stdout)
                self.assertEqual("NFA was not installed" in result.stdout, not goes_on)
                self.assertEqual(sites, {"default": "../sites-available/default"})
                self.assertEqual((self.available / "nfa").exists(), goes_on)

    def test_an_nginx_that_does_not_read_sites_enabled_is_named(self):
        # The package of nginx.org over the one of Ubuntu leaves the folder there.
        result, sites = self.run_with_nginx("nginx_takes_nfa_site", reads=False)
        self.assertEqual((result.returncode, sites), (1, {"default": "../sites-available/default"}))
        self.assertIn("is not the one of Ubuntu", result.stderr)
        for path in self.enabled.iterdir():
            path.unlink()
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
        stops = f'AUTO_YES=true\napache_sites() {{ :; }}\n{block}\necho "stop: ${{_stop_apache:-no}}"'
        self.assertIn("stop: true\n", self.port_80(["apache2"], then=stops).stdout)
        result = self.port_80(["nginx"], ("apache2", "nginx"), then=stops)
        self.assertEqual((result.returncode, result.stdout), (0, "stop: no\n"), result.stderr)

    def test_apache_keeps_running_where_nfa_cannot_be_installed(self):
        start = INSTALL.index("    nginx_takes_nfa_site || exit 1\n")
        block = INSTALL[start:INSTALL.index("    if ! sudo systemctl enable --now fcgiwrap", start)]
        for stop, taken, starts, code, calls in (
            ("true", 0, 0, 0, ["stop apache2", "disable apache2", "enable --now nginx"]),
            ("true", 1, 0, 1, []),
            ("true", 0, 1, 1, ["stop apache2", "disable apache2", "enable --now nginx", "enable --now apache2"]),
            ("", 0, 1, 1, ["enable --now nginx"]),
        ):
            with self.subTest(stop=stop, taken=taken, starts=starts):
                script = f"""
                    _stop_apache={stop}; nginx_takes_nfa_site() {{ return {taken}; }}; sudo() {{ "$@"; }}
                    systemctl() {{ [[ "$1" == list-jobs ]] || echo "called $*"; [[ "$*" != *nginx ]] || return {starts}; }}
                    {block}"""
                result = subprocess.run(["bash", "-ec", script], capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual([line[7:] for line in result.stdout.splitlines() if line.startswith("called ")], calls)

    def web_root(self, folder, *, config=False, given=""):
        """The web folder a run of the installer takes where /var/www/html is "folder"."""
        start = INSTALL.index("website_in() {")
        block = INSTALL[start:INSTALL.index('if [[ "$ADMIN_UPDATE" == false ]]; then', start)]
        config_file = self.nginx / "nfa.conf"
        config_file.unlink(missing_ok=True)
        if config:
            config_file.touch()
        block = block.replace("/var/www/html", str(folder)).replace("/usr/share/apache2", str(self.nginx / "apache2"))
        script = f'NFA_CONFIG_FILE={config_file}; WEB_ROOT={given}\n{block}\necho "$WEB_ROOT|$_OTHER_WEBSITE"'
        result = subprocess.run(["bash", "-ec", script], capture_output=True, text=True, timeout=10)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        chosen, other = result.stdout.strip().split("|")
        self.assertEqual(other, str(folder) if chosen == "/var/www/nfa" else "")
        return chosen

    def test_another_website_keeps_its_folder(self):
        web, packaged = self.nginx / "html", self.nginx / "apache2/default-site"
        own = str(web)
        self.assertEqual(self.web_root(web), own)       # no web server yet
        web.mkdir()
        packaged.mkdir(parents=True)
        (packaged / "index.html").write_text("Apache2 Ubuntu Default Page: It works")
        for name in ("index.html", "index.nginx-debian.html"):
            (web / name).write_text("Apache2 Ubuntu Default Page: It works")
        (web / "monaco").mkdir()        # the first thing NFA puts there
        self.assertEqual(self.web_root(web), own)

        (web / "index.html").write_text("Apache2 Ubuntu Default Page: under construction, back on Monday")
        self.assertEqual(self.web_root(web), "/var/www/nfa")
        self.assertEqual(self.web_root(web, config=True), own)      # an NFA that is there already
        self.assertEqual(self.web_root(web, given="/srv/www"), "/srv/www")
        (web / "auth-api.sh").touch()
        self.assertEqual(self.web_root(web), own)

    def test_one_file_of_another_website_is_enough(self):
        for number, name in enumerate(("config.php", ".htaccess", "VERSION", "css", "a name with spaces")):
            with self.subTest(name=name):
                web = self.nginx / f"html{number}"
                web.mkdir()
                (web / name).write_text("theirs")
                self.assertEqual(self.web_root(web), "/var/www/nfa")

    @unittest.skipIf(os.geteuid() == 0, "root can read every folder")
    def test_a_folder_that_cannot_be_read_is_another_website_s(self):
        web = self.nginx / "html"
        web.mkdir(mode=0o300)
        self.assertEqual(self.web_root(web), "/var/www/nfa")

    def ask(self, other, answer=None):
        start = INSTALL.index('    if [[ -n "$_OTHER_WEBSITE" ]]; then')
        block = function("ask_about_another_website") + INSTALL[start:INSTALL.index("\n    fi\n", start) + 8]
        script = f"_OTHER_WEBSITE={other}; WEB_ROOT=/var/www/nfa; AUTO_YES={'true' if answer is None else 'false'}\n{block * 2}\necho went on"
        return subprocess.run(["bash", "-ec", script], input=answer, capture_output=True, text=True, timeout=10)

    def test_a_person_is_asked_whether_nfa_belongs_there(self):
        for answer, goes_on in (("y\n", True), ("\n", False), ("n\n", False), ("", False), (None, True)):
            with self.subTest(answer=answer):
                result = self.ask("/var/www/html", answer)
                self.assertEqual(result.stdout.count("another website: /var/www/html (its files stay"), 1)     # asked once
                self.assertIn("administrator rights", result.stdout)
                self.assertEqual((result.returncode, "went on" in result.stdout), (0 if goes_on else 1, goes_on))
                self.assertEqual("NFA was not installed" in result.stdout, not goes_on)
        self.assertEqual(self.ask("", None).stdout, "went on\n")

    def test_all_this_is_asked_before_anything_changes(self):
        clean = INSTALL.index('read -p "  Clean install? [y/N]: "')
        first = INSTALL.index('if [[ "$INSTALL_MODE" == "fresh" ]]; then', clean)
        order = [
            (clean, "port_80_can_be_had || exit 1"),
            (clean, "quiesce_recovery_units_for_fresh_install || exit 1"),
            (clean, "sudo rm -f /etc/nfa.conf"),
            (first, "port_80_can_be_had || exit 1"),
            (first, 'if [[ -n "$_OTHER_WEBSITE" ]]; then'),
            (first, "_stop_apache=true"),
            (first, "! command -v nginx >/dev/null 2>&1 || nginx_takes_nfa_site || exit 1"),
            (first, "install_packages apt nginx"),
            (first, "\n    nginx_takes_nfa_site || exit 1"),
            (first, "sudo systemctl stop apache2"),
            (first, "MONACO_DIR="),
            (first, "sudo cp -r etc/* /etc/"),
        ]
        places = [INSTALL.index(text, start) for start, text in order]
        self.assertEqual(places, sorted(places))


if __name__ == "__main__":
    unittest.main()
