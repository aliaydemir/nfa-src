#!/usr/bin/env python3
"""What belongs to the server and not to NFA stays as it is, whatever NFA installs, updates or removes.

An update gave out addresses with a DHCP configuration of last year, because the package was
missing and came back with its service on. The .git of a project that a team shares by its group
went to the web server, and nobody of the team could commit any more. The images and the
password file of another site in the web folder were opened to everybody, and deleted at the end.
"""

from pathlib import Path
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
UNINSTALL = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
ANSIBLE = (ROOT / "html" / "ansible-api.sh").read_text(encoding="utf-8")


def function(name, text=INSTALL):
    start = text.index(f"\n{name}() {{\n") + 1
    return text[start:text.index("\n}\n", start) + 3]


def part(first, last, text=INSTALL):
    """The lines from the one that begins with *first* to the next that begins with *last*."""
    start = text.index("\n" + first) + 1
    return text[start:text.index("\n", text.index("\n" + last, start) + 1) + 1]


class Server(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def run_bash(self, script, cwd=ROOT):
        result = subprocess.run(["bash", "-ec", script], cwd=cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def put(self, name, text="of the site\n", mode=0o644):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)
        return path


class Packages(Server):
    def test_a_dhcp_server_that_comes_with_a_package_stays_off(self):
        def calls(state, *packages):
            return self.run_bash(f"""
                dpkg-query() {{ printf '{state}'; }}
                sudo() {{ echo "$@"; }}
                {function("install_packages")}
                install_packages apt-get {' '.join(packages)}""".replace(">/dev/null 2>&1", "")).splitlines()
        units = "isc-dhcp-server.service isc-dhcp-server6.service"
        # "rc": removed, and its dhcpd.conf is still there; an update installed it again and it served the old pool
        for state in ("", "rc ", "un "):
            self.assertEqual(calls(state, "nginx", "isc-dhcp-server", "git"), [
                f"systemctl mask --runtime {units}", "apt-get install -y nginx isc-dhcp-server git", f"systemctl unmask --runtime {units}", f"systemctl disable {units}"])
        # One that is installed is somebody's: not touched. Nor is it where the package is not wanted
        self.assertEqual(calls("ii ", "isc-dhcp-server"), ["apt-get install -y isc-dhcp-server"])
        self.assertEqual(calls("", "nginx"), ["apt-get install -y nginx"])
        # Every installation of packages goes this way, and what it returns is what apt returned
        self.assertEqual(re.findall(r"(?m)^ *(sudo apt(?:-get)? install .*isc-dhcp-server.*|sudo apt-get install -y \$packages.*)$", INSTALL), [])
        self.assertEqual(self.run_bash(f"""
            dpkg-query() {{ :; }}
            sudo() {{ [[ "$1" != apt ]] || return 7; }}
            {function("install_packages")}
            install_packages apt isc-dhcp-server || echo "ended with $?" """), "ended with 7\n")

    def test_no_compiler_for_a_program_that_nothing_calls(self):
        """python3-pip brings gcc, g++ and make: 123 packages instead of 17, and a libc that restarts the services of the site."""
        self.assertNotIn("python3-pip", INSTALL)
        self.assertNotIn("-m pip", INSTALL)

    def test_after_a_no_nothing_of_nfa_is_there(self):
        first = INSTALL.index("! command -v nginx >/dev/null 2>&1 || nginx_takes_nfa_site || exit 1")
        self.assertLess(first, INSTALL.index('step "Installing required packages..."'))
        self.assertLess(INSTALL.index("ask_about_another_website \"$_apache_sites\""), first)


class Websites(Server):
    def test_the_sites_of_an_apache_are_named(self):
        enabled = self.root / "apache2"
        for name, text in (("sites-enabled/000-default.conf", "as packaged"), ("conf-enabled/security.conf", "x"), ("conf-enabled/nagios4-cgi.conf", "x"), ("sites-enabled/wiki.conf", "x")):
            self.put(f"apache2/{name}", text)
        def said():
            packaged = hashlib.md5(b"as packaged").hexdigest()
            return self.run_bash(f"""
                dpkg-query() {{ printf ' %s %s\\n' "$(readlink -f {enabled}/sites-enabled/000-default.conf)" {packaged}; }}
                {function("apache_sites")}
                apache_sites""".replace("/etc/apache2", str(enabled)))
        self.assertEqual(said(), "Apache with wiki, nagios4-cgi")
        for name in ("conf-enabled/nagios4-cgi.conf", "sites-enabled/wiki.conf"):
            (enabled / name).unlink()
        self.assertEqual(said(), "")
        self.put("apache2/sites-enabled/000-default.conf", "changed by somebody")
        self.assertEqual(said(), "Apache with 000-default")

    def test_files_of_the_site_in_the_web_folder(self):
        """Each update gave all of them to the account of NFA, with 664."""
        web = self.root / "www"
        theirs = {"ubuntu.iso": 0o640, "bios.bin": 0o600, ".htpasswd": 0o600, "shop/tool": 0o755, "index.nginx-debian.html": 0o600}
        for name, mode in theirs.items():
            self.put(f"www/{name}", mode=mode)
        for name in ("index.html", "ai-api.sh", "css/nvidia.css", "configs/leaf-1.txt", "VERSION"):
            self.put(f"www/{name}", "of NFA\n", 0o600)
        (web / "topology.dot").symlink_to("/etc/passwd")
        # As the installer does it, but the owner: that takes root
        block = part("# Only what is from NFA: a file of the site beside it", "unset _web_entry _web_entries")
        given = self.run_bash(f"""
            WEB_ROOT={web} NFA_USER=noc
            sudo() {{ if [[ $1 == chown ]]; then echo "$@"; else "$@"; fi; }}
            {block}""")
        self.assertEqual({name: stat.S_IMODE((web / name).stat().st_mode) for name in theirs}, theirs)
        self.assertEqual([stat.S_IMODE((web / name).stat().st_mode) for name in ("index.html", "ai-api.sh", "css/nvidia.css", "css", "configs/leaf-1.txt", "VERSION")],
                         [0o664, 0o775, 0o664, 0o775, 0o664, 0o664])
        self.assertTrue(given.startswith("chown -R noc:www-data "))
        for name in [*theirs, "shop", "topology.dot"]:
            self.assertNotIn(f"{web}/{name} ", given + " ")

    def test_an_uninstallation_deletes_no_image_of_the_site(self):
        web = self.root / "www"
        self.put("www/ubuntu.iso"), self.put("www/bios.bin")
        self.put("www/provision-uploads/cumulus.bin", "of NFA\n")
        (web / "cumulus.bin").symlink_to("provision-uploads/cumulus.bin")
        (web / "onie-installer").symlink_to("cumulus.bin")
        for name in ("remove_managed_provision_root_artifacts", "verify_managed_provision_root_artifacts_absent"):
            said = self.run_bash(f"""
                WEB_ROOT={web} DRY_RUN=false
                sudo() {{ "$@"; }}
                record_cleanup_failure() {{ echo "FAILURE $*"; }}
                {function(name, UNINSTALL)}
                {name}""".replace("$DRY_RUN &&", "[[ $DRY_RUN == true ]] &&"))
            self.assertNotIn("FAILURE", said)
        self.assertEqual(sorted(path.name for path in web.iterdir()), ["bios.bin", "provision-uploads", "ubuntu.iso"])


class Programs(Server):
    def test_a_program_of_the_site_with_the_name_of_one_of_ours(self):
        bin_there, ours = self.root / "bin", self.root / "checkout/bin"
        self.put("bin/get-conf", "#!/bin/sh\n# of the site\n", 0o755), self.put("bin/pping", "#!/bin/bash\n# an older one of NFA\n", 0o755)
        for name in ("get-conf", "pping", "zzh"):
            self.put(f"checkout/bin/{name}", f"#!/bin/bash\n# {name} of NFA\n")
        install = part("for _bin_file in bin/*; do", "done").replace("/usr/local/bin", str(bin_there))
        for _twice in range(2):
            self.run_bash('sudo() { "$@"; }\n' + install, cwd=ours.parent)
            self.assertEqual({path.name: path.read_text().splitlines()[1] for path in bin_there.iterdir()}, {
                "get-conf": "# get-conf of NFA", "get-conf.before-nfa": "# of the site", "pping": "# pping of NFA", "zzh": "# zzh of NFA"})
        start = UNINSTALL.index('for bin in "${BIN_TOOLS[@]}"; do')
        remove = UNINSTALL[start:UNINSTALL.index("\ndone\n", start) + 6].replace("/usr/local/bin", str(bin_there))
        self.put("bin/nfa-trigger", "#!/bin/sh\n# of the site, put there later\n", 0o755)
        said = self.run_bash(f"""
            BIN_TOOLS=(nfa-trigger zzh pping get-conf)
            sudo() {{ "$@"; }}
            run_required() {{ bash -c 'sudo() {{ "$@"; }}; '"$2"; }}
            verify_absent() {{ [[ ! -e "$2" ]] || echo "FAILURE $2"; }}
            {remove}""")
        self.assertNotIn("FAILURE", said)
        self.assertEqual({path.name: path.read_text().splitlines()[1] for path in bin_there.iterdir()},
                         {"get-conf": "# of the site", "nfa-trigger": "# of the site, put there later"})

    def test_every_program_of_ours_can_be_told_from_one_of_the_site(self):
        for path in (ROOT / "bin").iterdir():
            if path.is_file():
                self.assertRegex(path.read_text(encoding="utf-8", errors="replace"), "NFA|LLDPq", path.name)


class TheGroupDocker(Server):
    def test_what_nfa_gives_it_takes_back(self):
        """www-data stayed in a group that is as good as root, on a server whose NFA was gone."""
        note, groups = self.put("docker-group", ""), self.put("groups", "www-data www-data\nnoc noc sudo docker\n")
        tools = f"""
            sudo() {{ "$@"; }}
            id() {{ sed -n "s/^$2 //p" {groups}; }}
            usermod() {{ sed -i "s/^$3 .*/& $2/" {groups}; }}
            gpasswd() {{ sed -i "/^$2 /s/ $3$//" {groups}; }}
            """
        give = tools + function("give_docker_group").replace("/var/lib/nfa/docker-group", str(note))
        for _twice in range(2):
            self.run_bash(give + "\ngive_docker_group www-data; give_docker_group noc")
        self.assertEqual((note.read_text(), groups.read_text()), ("www-data\n", "www-data www-data docker\nnoc noc sudo docker\n"))
        self.assertEqual(re.findall(r"usermod -aG docker", INSTALL.replace(function("give_docker_group"), "")), [])
        start = UNINSTALL.index('for account in "${DOCKER_GROUP_GIVEN[@]}"; do')
        back = UNINSTALL[start:UNINSTALL.index("\nfi\n", start) + 4]
        read = next(line for line in UNINSTALL.splitlines() if line.startswith("mapfile -t DOCKER_GROUP_GIVEN")).replace("/var/lib/nfa/docker-group", str(note))
        self.assertLess(UNINSTALL.index("mapfile -t DOCKER_GROUP_GIVEN"), UNINSTALL.index('remove_native_nfa_fixed_tree "$NFA_USER" /var/lib/nfa'))
        said = self.run_bash(f"{tools}\nDRY_RUN=false\nrun() {{ eval \"$@\"; }}\n{read}\n{back}".replace("! $DRY_RUN", "! false"))
        self.assertEqual(groups.read_text(), "www-data www-data\nnoc noc sudo docker\n")
        self.assertNotIn("[!]", said)
        # An installation that noted nothing
        note.write_text("")
        groups.write_text("www-data www-data docker\n")
        said = self.run_bash(f"{tools}\nDRY_RUN=false\nrun() {{ eval \"$@\"; }}\n{read}\n{back}".replace("! $DRY_RUN", "! false"))
        self.assertIn("If nothing else here needs it: sudo gpasswd -d www-data docker", said)
        self.assertEqual(groups.read_text(), "www-data www-data docker\n")
        # A program keeps the groups that its account had at its start: the shared fcgiwrap starts behind that
        self.assertLess(UNINSTALL.index('step "Cleaning group memberships..."'), UNINSTALL.index('step "Restoring shared fcgiwrap service..."'))
        self.assertLess(start, UNINSTALL.index('step "Restoring shared fcgiwrap service..."'))


class AStackOfTheSite(Server):
    """Compose knows a stack by the name of its folder: one of the site in a folder "telemetry", with a Prometheus, was
    removed with its metrics by every uninstallation of NFA."""
    DOCKER = """
        docker() {
            case "$*" in
                "ps -a --filter label=com.docker.compose.project=telemetry "*) printf '%s\\n' $THERE ;;
                ps) [[ "$RUNS" == yes ]] ;;
                inspect*) [[ " $THERE " == *" $2 "* ]] ;;
                "compose version") ;;
                *) echo "docker $*" ;;
            esac
        }
        docker-compose() { echo "docker-compose $*"; }
        sudo() { "$@"; }
        step() { :; }; run() { eval "$1"; }; record_cleanup_failure() { echo "INCOMPLETE: $*"; }
        """

    def said(self, script, there="", runs="yes", status=0):
        with mock.patch.dict(os.environ, {"THERE": there, "RUNS": runs}):
            result = subprocess.run(["bash", "-c", self.DOCKER + script], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, status, result.stderr)
        return result.stdout + result.stderr

    def test_the_uninstallation(self):
        (self.root / "telemetry").mkdir()
        (self.root / "telemetry/docker-compose.yaml").touch()
        conf = self.put("nfa.conf", 'TELEMETRY_ENABLED="false"\n')
        start = UNINSTALL.index('step "Removing telemetry stack..."')
        block = f"DRY_RUN=false NFA_INSTALL_DIR={self.root}\n" + UNINSTALL[start:UNINSTALL.index("# ─── Optional source checkout", start)].replace("/etc/nfa.conf", str(conf))
        said = self.said(block.replace(" >/dev/null\"\n", "\"\n"), "site-prometheus nfa-prometheus")
        self.assertEqual(re.findall("(?m)^docker .*", said), ["docker rm -f nfa-prometheus"])
        self.assertIn("has the same name for Docker Compose, telemetry: site-prometheus\n", said)
        for there in ("", "nfa-otel-collector nfa-prometheus nfa-alertmanager"):
            self.assertIn("docker compose down -v\n", self.said(block, there))
        # A Docker of somebody else that is switched off has nothing of NFA to remove, unless its telemetry is on
        self.assertIn("nothing to remove", self.said(block, runs="no"))
        conf.write_text('TELEMETRY_ENABLED="true"\n')
        self.assertIn("compose down -v", self.said(block, runs="no"))

    def test_nothing_else_touches_it(self):
        words = "has the same name for Docker Compose, telemetry"
        self.assertIn(words, self.said(function("no_stack_beside") + "no_stack_beside", "site-prometheus", status=1))
        self.assertEqual(self.said(function("no_stack_beside") + "no_stack_beside", "nfa-prometheus"), "")
        api = (ROOT / "html/fabric-api.sh").read_text(encoding="utf-8")
        refused = self.said(function("no_stack_beside", api) + "no_stack_beside; echo went on", "site-prometheus other.1")
        self.assertEqual(json.loads(refused)["success"], False)
        self.assertIn(f"{words} (site-prometheus other.1). Nothing was done.", refused)
        self.assertEqual(self.said(function("no_stack_beside", api) + "no_stack_beside; echo went on", "nfa-alertmanager"), "went on\n")
        for action in ("start", "stop", "remove"):
            self.assertIn(f"    {action}-telemetry-stack)\n        no_stack_beside\n", api)
        helper = (ROOT / "telemetry/start.sh").read_text(encoding="utf-8").replace('cd "$SCRIPT_DIR"', "cd .")
        for action, status in (("start", 1), ("stop", 1), ("restart", 1), ("status", 0)):
            said = self.said(f"set -- {action}\n" + helper, "site-prometheus", status=status)
            self.assertEqual((words in said, "docker compose" in said), (bool(status), not status), action)
        # Asked before the first container is started or removed
        enable = INSTALL[INSTALL.index("enable_native_telemetry_stack() ("):]
        self.assertLess(enable.index("no_stack_beside || return 1"), enable.index("native_telemetry_compose up -d"))
        self.assertLess(INSTALL.index("no_stack_beside || exit 1"), INSTALL.index("native_telemetry_compose down -v"))


class AnotherKindOfServer(Server):
    def test_without_cron(self):
        """A minimized Ubuntu has none: "Installation completed successfully", and nothing ever ran."""
        tools = self.root / "bin"
        tools.mkdir()
        ask = f'PATH={tools}; systemctl() {{ return "$TIMERS"; }}\n' + function("has_cron") + "has_cron && echo yes || echo no"
        with mock.patch.dict(os.environ, {"TIMERS": "1"}):
            self.assertEqual(self.run_bash(ask), "no\n")
            (tools / "crond").write_text("#!/bin/sh\n")
            (tools / "crond").chmod(0o755)
            self.assertEqual(self.run_bash(ask), "yes\n")
            (tools / "crond").unlink()
            os.environ["TIMERS"] = "0"      # systemd-cron
            self.assertEqual(self.run_bash(ask), "yes\n")
        self.assertRegex(INSTALL, r"install_packages apt nginx .*\\\n.* git \$\(has_cron \|\| echo cron\) \|\| \{")
        self.assertIn('    if ! has_cron; then\n        missing_commands+=" cron"\n        packages+=" cron"\n    fi\n', function("ensure_update_runtime_dependencies"))

    def test_a_home_where_root_is_nobody(self):
        start = INSTALL.index("    # On NFS with root_squash")
        block = INSTALL[start:INSTALL.index("\n    fi\n", start) + 8]
        for allowed in (True, False):
            result = subprocess.run(["bash", "-c", f"sudo() {{ {'true' if allowed else 'false'}; }}\nNFA_INSTALL_DIR=/home/noc/nfa\n{block}echo goes on"], capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stdout), (0, "goes on\n") if allowed else (1, ""))
            self.assertEqual("root cannot write in /home/noc, as in a home on NFS" in result.stderr, not allowed)
        # The shell itself is asked: the program test of Ubuntu 26.04 knows neither root nor access lists
        home = self.root / "home"
        home.mkdir(mode=0o700)
        run = subprocess.run(["bash", "-c", f"test() {{ false; }}; export -f test\nsudo() {{ \"$@\"; }}\nNFA_INSTALL_DIR={home}/nfa\n{block}echo goes on"], capture_output=True, text=True)
        self.assertEqual(run.stdout, "goes on\n", run.stderr)
        self.assertLess(start, INSTALL.index('    step "Installing required packages..."'))

    def test_the_night_sends_no_mail(self):
        nightly = next(line for line in INSTALL.splitlines() if 'echo "0 0 * * * $user cd $q_install' in line)
        self.assertIn(" commit -q -m ", nightly)

    def test_a_dhcp_server_that_goes_on_is_named(self):
        conf = self.put("dhcpd.conf", "# /etc/dhcp/dhcpd.conf - Generated by NFA\n")
        start = UNINSTALL.index('    echo "  --remove-dhcp not set, leaving DHCP service config alone"')
        block = UNINSTALL[start:UNINSTALL.index("\nfi\n", start)].replace("/etc/dhcp/dhcpd.conf", str(conf))
        script = 'sudo() { "$@"; }\nsystemctl() { [[ "$1" == is-active ]]; }\n' + block
        self.assertIn("[!] The DHCP server of NFA goes on", self.run_bash(script))
        conf.write_text("# of the site\n")
        self.assertNotIn("[!]", self.run_bash(script))


class AFileThatTheOperatorChanged(Server):
    def test_the_compose_file_of_the_telemetry(self):
        """Its ports were closed as the manual says, and open again after the next update."""
        installed, state = self.root / "nfa/telemetry/docker-compose.yaml", self.root / "state"
        checkout = self.root / "checkout"
        for name in ("nfa/telemetry", "state", "checkout/telemetry"):
            (self.root / name).mkdir(parents=True)
        # The one of 0.1.82 to 0.1.89, without the addresses in front of the ports and the limit of the size
        ours = re.sub(r"(?m)^ *# (?:Nothing here asks|switches need this|What is reached first).*\n|^.*retention\.size.*\n", "",
                      (ROOT / "telemetry/docker-compose.yaml").read_text()).replace("127.0.0.1:", "")
        self.assertTrue(hashlib.sha256(ours.encode()).hexdigest().startswith("55814fa3b91368b8"))
        (checkout / "telemetry/docker-compose.yaml").write_text("the next version\n")
        note = part('if [[ -n "$_preserved_dir" && -f "$_preserved_dir/telemetry-compose.yaml" ]]; then', "fi") + next(
            line for line in INSTALL.splitlines() if line.startswith("(cd telemetry && sha256sum docker-compose.yaml)"))
        through = part("for _note in nginx-site own-files; do", "done")

        def update(there, ends_well=True):
            preserved = self.root / "preserved"
            if preserved.exists():
                for path in preserved.iterdir():
                    path.unlink()
            preserved.mkdir(exist_ok=True)
            installed.write_text(there)
            said = self.run_bash(f"""
                sudo() {{ "$@"; }}
                NFA_INSTALL_DIR={self.root}/nfa _preserved_dir={preserved}
                {function("changed_by_operator").replace("/var/lib/nfa", str(state))}
                if changed_by_operator "{installed}"; then cp -a "{installed}" "{preserved}/telemetry-compose.yaml"; fi
                cp telemetry/docker-compose.yaml "{installed}"
                {(note + chr(10) + through * ends_well).replace("/var/lib/nfa", str(state))}""", cwd=checkout)
            return installed.read_text(), "you changed it, and it stays" in said, (installed.parent / "docker-compose.yaml.new").exists()
        # Nothing was noted before 0.1.90: the one of NFA is replaced, another one stays. Offline too, where there is no git
        self.assertEqual(update(ours), ("the next version\n", False, False))
        (state / "own-files.sha256").unlink()
        self.assertEqual(update("127.0.0.1:9090\n"), ("127.0.0.1:9090\n", True, True))
        # With the note: still changed at the next update, and not when it is the one of NFA
        self.assertEqual(update("127.0.0.1:9090\n"), ("127.0.0.1:9090\n", True, True))
        (installed.parent / "docker-compose.yaml.new").unlink()
        self.assertEqual(update("the next version\n"), ("the next version\n", False, False))
        # An update that was taken back leaves the file of before, which nobody has changed
        (checkout / "telemetry/docker-compose.yaml").write_text("a version that fails\n")
        update("the next version\n", ends_well=False)
        self.assertEqual(update("the next version\n"), ("a version that fails\n", False, False))
        # Behind the commit of the update, for both notes
        self.assertLess(INSTALL.index("if ! nfa_install_exit_handler 0 return; then"), INSTALL.index(through))
        self.assertEqual(re.findall(r"tee /var/lib/nfa/(?:own-files|nginx-site)\.sha256(?!\.new)", INSTALL), [])


class AProjectOfATeam(Server):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT)  # /tmp of a container may know no ACL
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def opened(self, mode, acl=True, www_data="33"):
        """The git folder of a project with this mode after the installer, as an earlier version had left it: open to its group, and
        by a default ACL so is what comes. Returns the rights of its parts."""
        project = self.root / f"project-{mode:o}-{acl}-{www_data}"
        git = project / ".git"
        (git / "objects").mkdir(parents=True)
        for name in ("config", "objects/one"):
            (git / name).write_text("x")
        for path in (git, git / "objects"):
            path.chmod(0o2775)
            subprocess.run(["setfacl", "-d", "-m", "g::rwX", str(path)], check=True)
        for path in (git / "config", git / "objects/one"):
            path.chmod(0o664)
        (git / "config").chmod(0o600)       # closed by its owner: a token is in it
        (git / "objects/2a").mkdir()        # the page has made it, and the bit that hands on the group is gone
        (git / "objects/2a").chmod(0o775)
        project.chmod(mode)
        said = self.run_bash(f"""
            NFA_USER={os.getuid()}
            sudo() {{ printf '%s\n' "$*" >> {self.root}/calls; if [[ "$1" != chown ]]; then "$@"; fi; }}
            id() {{ if [[ "$1" == -u ]]; then echo {os.getuid()}; else echo {www_data}; fi; }}
            {"setfacl() { return 1; }" if not acl else ""}
            {function("open_project_git")}
            open_project_git {project}""")
        rights = {name: subprocess.run(["getfacl", "-cpn", str(git / name)], capture_output=True, text=True, check=True).stdout.split() for name in ("objects/one", "objects", "config")}
        self.assertTrue(all(path.stat().st_mode & stat.S_ISGID for path in (git, git / "objects", git / "objects/2a")))
        return said, rights, (self.root / "calls").read_text().replace(str(project), "PROJECT")

    def test_the_team_and_the_pages_both_work_in_git(self):
        me = os.getuid()
        said, rights, calls = self.opened(0o2775)
        self.assertEqual(said, "")
        for entry in ("group::rw-", "user:33:rw-"):
            self.assertIn(entry, rights["objects/one"])
        for entry in ("group::rwx", "user:33:rwx", "default:group::rwx", "default:user:33:rwx", f"default:user:{me}:rwx"):
            self.assertIn(entry, rights["objects"])
        # Only what an earlier version, sudo or the pages have left there changes its owner
        owner = self.root.stat()
        self.assertIn(f"find PROJECT/.git ( -user root -o -user www-data -o -group www-data ) -exec chown -h {owner.st_uid}:{owner.st_gid} {{}} +\n", calls)
        self.assertIn(f"find PROJECT/.git ! -gid {owner.st_gid} -exec chgrp -h {owner.st_gid} {{}} +\n", calls)
        self.assertNotIn("chown -hR", calls)

    def test_the_group_of_a_whole_company_does_not_read_it(self):
        """An account of a directory has the group "domain users". With the group of the project in .git each of them read the token in its config."""
        owner = self.root.stat().st_uid
        said, _rights, calls = self.opened(0o755)
        self.assertEqual(said, "")
        self.assertIn(f"chown -hR {owner}:www-data -- PROJECT/.git\n", calls)
        self.assertNotRegex(calls, r"chgrp|chown -h \d|setfacl -R -m g|u:www-data")

    def test_a_file_system_without_acl(self):
        # www-data is in the group of the project: open-project.sh opens it to the group
        said, _rights, calls = self.opened(0o2775, acl=False, www_data=str(os.getgid()))
        self.assertEqual((said, "chown -hR" in calls), ("", False))
        # Shared with a team: it stays theirs, and somebody says so
        (self.root / "calls").unlink()
        said, _rights, calls = self.opened(0o2775, acl=False)
        self.assertIn("shares the project: the pages cannot use git in it", said)
        self.assertNotIn("chown -hR", calls)
        # Nobody else works there: as before
        (self.root / "calls").unlink()
        said, _rights, calls = self.opened(0o755, acl=False)
        self.assertEqual(said, "")
        self.assertIn(f"chown -hR {self.root.stat().st_uid}:www-data -- PROJECT/.git\n", calls)

    def test_nothing_else_gives_it_to_the_web_server(self):
        text = (INSTALL + ANSIBLE).replace(function("open_project_git"), "")
        self.assertEqual(re.findall(r'(?m)^.*(?:chown|chmod|chgrp) -R .*ANSIBLE_DIR/\.git.*$', text), [])
        # Behind open-project.sh, which takes the setgid bit from its folders in a shell that is not in their group yet, and before git writes the config anew
        self.assertLess(text.index('open-project.sh" "$ANSIBLE_DIR" www-data || true\n'), text.index('    open_project_git "$ANSIBLE_DIR"\n'))
        self.assertLess(text.index('    open_project_git "$ANSIBLE_DIR"\n'), text.index('git -C "$ANSIBLE_DIR" config core.sharedRepository group'))

    def test_the_page_gives_away_only_what_it_wrote(self):
        """It did chown -R OWNER:www-data after every commit: the next one of a colleague ended with "Permission denied"."""
        git = self.root / "ansible/.git"
        mine, theirs = self.put("ansible/.git/index", mode=0o600), self.put("ansible/.git/HEAD", mode=0o444)
        (git / "refs").mkdir()
        git.chmod(0o2775)
        (git / "refs").chmod(0o775)
        me = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
        said = self.run_bash(f"""
            ANSIBLE_DIR={self.root}/ansible
            sudo() {{ printf '%s\n' "$*"; }}
            xargs() {{ printf 'for xargs %s: %s\n' "$*" "$(tr '\\0' ' ')"; }}
            {function("fix_git_permissions", ANSIBLE)}
            fix_git_permissions""".replace("2>/dev/null || true", "|| true"))
        self.assertIn(f"-n chown -hR --from={me} {git.stat().st_uid} {git}\n", said)
        self.assertNotIn("www-data", said)
        self.assertEqual([stat.S_IMODE(path.stat().st_mode) for path in (mine, theirs)], [0o660, 0o464])
        self.assertIn(f"for xargs -0r sudo -n chmod g+s: {git}/refs \n", said)


class AHardenedServer(Server):
    def test_what_others_have_to_read_is_open_whatever_the_umask(self):
        self.assertLess(INSTALL.index("\numask 022\n"), INSTALL.index('step "'))
        # A checkout that was made with 027 has files with 640, and cp takes the mode with it
        there = self.root / "etc"
        for path in (ROOT / "etc").rglob("*"):
            if path.is_file():
                self.put(f"etc/{path.relative_to(ROOT / 'etc')}", "x", 0o640)
        line = next(line for line in INSTALL.splitlines() if line.startswith("(cd etc && find . -type f"))
        self.run_bash('sudo() { "$@"; }\n' + line.replace("sudo xargs", "xargs").replace("cd /etc", f"cd {there}"))
        self.assertEqual({stat.S_IMODE(path.stat().st_mode) for path in there.rglob("*") if path.is_file()}, {0o644})
        install = self.root / "nfa"
        for name, mode in (("monitor.sh", 0o700), ("predictive_engine/schemas.py", 0o600), ("of-the-user.yaml", 0o600)):
            self.put(f"nfa/{name}", "x", mode)
        os.chmod(install / "predictive_engine", 0o700)
        line = next(line for line in INSTALL.splitlines() if line.startswith("(cd nfa && find . -mindepth 1"))
        self.assertIn(line + '\nsudo chmod -R g+rX "$NFA_INSTALL_DIR/telemetry"\n', INSTALL)    # that one comes from a folder of its own
        self.run_bash(f'NFA_INSTALL_DIR={install}\n' + line.replace("sudo xargs", "xargs"))
        self.assertEqual([stat.S_IMODE((install / name).stat().st_mode) for name in ("monitor.sh", "predictive_engine", "predictive_engine/schemas.py", "of-the-user.yaml")],
                         [0o750, 0o750, 0o640, 0o600])


if __name__ == "__main__":
    unittest.main()
