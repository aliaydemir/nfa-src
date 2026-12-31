"""A comment behind a value of /etc/nfa.conf is no part of it.

The manual writes "TELEMETRY_ENABLED=true   # feature enabled", and a shell reads it so. NFA read the
comment with the value: optics were collected with SKIP_OPTICAL=true, twenty workers were a hundred,
and Telemetry said that it was not configured.
"""

import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "nfa"))
import backup_import  # noqa: E402
import deploy_events  # noqa: E402
import uninstall_web  # noqa: E402

README = (ROOT / "README.md").read_text()
SHOWN = README.split("### nfa.conf options", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
LINES = ("SKIP_OPTICAL=true # two broken modules\nMONITOR_MAX_PARALLEL=20\t# don't overload it\nNFA_HOSTNAME=\"Lab #3\"   # hall 2\nNFA_CRON=*/10 * * * *  # as shipped\n"
         "WEB_ROOT='/var/www/html' # \"the\" folder\nPROMETHEUS_URL=http://localhost:9090/#graph\nTELEMETRY_COLLECTOR_VRF= # none\n")
LINES += "PFC_ECN_PRIORITY=4 # queue 4, ticket #4711\nAI_PROXY_URL= # none\n"
READ = {"PFC_ECN_PRIORITY": "4", "AI_PROXY_URL": "", "SKIP_OPTICAL": "true", "MONITOR_MAX_PARALLEL": "20", "NFA_HOSTNAME": "Lab #3", "NFA_CRON": "*/10 * * * *", "WEB_ROOT": "/var/www/html", "PROMETHEUS_URL": "http://localhost:9090/#graph"}


class CommentBehindAValueTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.conf = Path(temporary.name) / "nfa.conf"

    def shared(self, text):
        self.conf.write_text(text)
        answer = subprocess.run([sys.executable, str(ROOT / "bin/nfa-config"), "--config", str(self.conf)], capture_output=True, text=True, timeout=30)
        self.assertEqual(answer.returncode, 0, answer.stderr)
        return dict(shlex.split(line)[0].split("=", 1) for line in answer.stdout.splitlines())

    def test_the_shell_programs(self):
        found = self.shared(LINES)
        self.assertEqual({key: found.get(key) for key in READ}, READ)
        self.assertEqual({key: value for key, value in self.shared(SHOWN).items() if key.startswith(("TELEMETRY_E", "TELEMETRY_C", "PROM"))}, {
            "TELEMETRY_ENABLED": "true", "PROMETHEUS_URL": "http://localhost:9090", "TELEMETRY_COLLECTOR_IP": "192.168.1.100", "TELEMETRY_COLLECTOR_PORT": "4317", "TELEMETRY_COLLECTOR_VRF": "mgmt"})

    def test_every_reader_of_the_fabric_pages(self):
        source = (ROOT / "html/fabric-api.sh").read_text()
        readers = re.findall(r"^def read_nfa_conf\(\):\n(?:    .*\n|\n)+", source, re.M)
        self.assertEqual(len(readers), source.count("def read_nfa_conf():"))
        self.conf.write_text(SHOWN + "ANSIBLE_DIR=\"/home/noc/my ansible\" # the shared one\n")
        for number, reader in enumerate(readers):
            with self.subTest(number):
                names = {"os": os}
                exec(reader.replace("'/etc/nfa.conf'", repr(str(self.conf))), names)
                found = names["read_nfa_conf"]()
                self.assertEqual([found.get(key) for key in ("TELEMETRY_ENABLED", "PROMETHEUS_URL", "TELEMETRY_COLLECTOR_PORT", "ANSIBLE_DIR")], ["true", "http://localhost:9090", "4317", "/home/noc/my ansible"])

    def test_setup_provision_and_a_backup(self):
        self.conf.write_text(LINES + "SCAN_INTERVAL=30 # minutes\n")
        setup = (ROOT / "html/setup-api.sh").read_text()
        read = setup[setup.index("def read_conf():"):setup.index("def install_text_as_root(")]
        names = {"re": re, "ensure_configuration_lock": lambda: None}
        exec(read.replace("'/etc/nfa.conf'", repr(str(self.conf))), names)
        found = names["read_conf"]()
        self.assertEqual({key: found.get(key) for key in READ}, READ)
        provision = (ROOT / "html/provision-api.sh").read_text()
        at = provision.index("def read_nfa_conf_values(")
        names = {"re": re, "NFA_CONF_FILE": str(self.conf), "discovery_settings_revision": lambda content: content}
        exec(provision[at:provision.index("\n\n\n", at)], names)
        self.assertEqual(names["read_nfa_conf_values"](), {"SCAN_INTERVAL": "30"})
        lines = backup_import.export_preferences(LINES.splitlines(), ("SKIP_OPTICAL", "MONITOR_MAX_PARALLEL", "NFA_HOSTNAME"), lambda _value: True, [])
        self.assertEqual(dict(shlex.split(line)[0].split("=", 1) for line in lines), {key: READ[key] for key in ("SKIP_OPTICAL", "MONITOR_MAX_PARALLEL", "NFA_HOSTNAME")})


    def test_a_line_with_export_is_replaced_not_doubled(self):
        """"One line that says off among several": Setup said that the exports are on, and they stayed closed."""
        self.conf.write_text("export PUBLIC_EXPORTS=false # ticket 4711\n# export PUBLIC_EXPORTS=no\nWEB_ROOT=/var/www/html\n")
        setup = (ROOT / "html/setup-api.sh").read_text()
        names = {"re": re, "ensure_configuration_lock": lambda: None, "config_owner": "", "install_text_as_root": lambda text, *_rest: self.conf.write_text(text) and True}
        exec(setup[setup.index("def write_conf(pairs):"):setup.index("# Shared error for the None")].replace("'/etc/nfa.conf'", repr(str(self.conf))), names)
        self.assertTrue(names["write_conf"]({"PUBLIC_EXPORTS": "true"}))
        self.assertEqual(self.conf.read_text(), '# export PUBLIC_EXPORTS=no\nWEB_ROOT=/var/www/html\nPUBLIC_EXPORTS="true"\n')
        # And a backup that is restored
        self.assertEqual(backup_import._render_conf("export PUBLIC_EXPORTS=false # ticket 4711\nWEB_ROOT=/var/www/html\n", {"PUBLIC_EXPORTS": "true"}),
                         "WEB_ROOT=/var/www/html\nPUBLIC_EXPORTS=true\n")

    def test_programs_that_read_one_value_themselves(self):
        """Config Drift, Fabric Check and the maps looked below "/var/www/html # ...", and get-conf ended with "Invalid NFA_USER"."""
        web, project = Path(self.conf.parent) / "web", Path(self.conf.parent) / "my ansible"
        (web / "configs").mkdir(parents=True)
        project.mkdir()
        self.conf.write_text(f"WEB_ROOT={web} # the \"large\" disk\nANSIBLE_DIR=\"{project}\"\t# two words, ticket #4711\nNFA_USER=noc   # service account\nGET_CONFIGS_MAX_PARALLEL=5 # slow line\nNFA_HOSTNAME=lab-3 # hall 2\nNFA_DIR=/home/noc/nfa # his\n")
        self.assertEqual(deploy_events.ansible_dir({}, str(self.conf)), str(project))

        def cut(path, name, end="\n\n\n"):
            source = (ROOT / path).read_text()
            at = source.index(name)
            return source[at:source.index(end, at)].replace("/etc/nfa.conf", str(self.conf))
        for path, name, call, found in (
                ("nfa/generate_topology.py", "def get_web_root():", "get_web_root", str(web)), ("nfa/generate_topology_full.py", "def get_web_root():", "get_web_root", str(web)),
                ("nfa/lldp-validate.py", "def web_topology_directory():", "web_topology_directory", str(web / "topology")),
                ("nfa/process_config_drift_data.py", "def get_configs_dir():", "get_configs_dir", str(web / "configs")),
                ("nfa/process_fabric_check_data.py", "def get_configs_dir():", "get_configs_dir", str(web / "configs"))):
            names = {"re": re, "os": os}
            source = cut(path, name) if "generate_topology" not in path else cut(path, name, "\n\ndef ")
            with self.subTest(path), mock.patch.dict(os.environ):
                for variable in ("WEB_ROOT", "NFA_CONFIG_DRIFT_CONFIGS_DIR", "NFA_FABRIC_CHECK_CONFIGS_DIR"):
                    os.environ.pop(variable, None)
                exec(source, names)
                self.assertEqual(names[call](), found)
        console = {"re": re, "NFA_CONF": str(self.conf), "_CONF_CACHE": None}
        exec(cut("nfa/console-pty.py", "def _conf():"), console)
        self.assertEqual([console["_conf"]()[key] for key in ("NFA_USER", "ANSIBLE_DIR")], ["noc", str(project)])
        # Five actions of the Fabric pages: Enable Telemetry ended with "Telemetry stack not installed"
        fabric = (ROOT / "html/fabric-api.sh").read_text()
        reads = re.findall(r"^( *)for line in \w+:\n +if line\.startswith\('NFA_DIR='\):\n +(nfa_dir = .*)\n +break\n", fabric, re.M)
        self.assertEqual(len(reads), fabric.count("line.startswith('NFA_DIR=')"))
        for _indent, read in reads:
            for value in ("/home/noc/nfa # his", '"/home/noc/nfa"\t# ticket #4711', "/home/noc/nfa", "'/home/noc/nfa'"):
                names = {"line": f"NFA_DIR={value}\n"}
                exec(read, names)
                self.assertEqual(names["nfa_dir"], "/home/noc/nfa")
        # The three shell programs
        shell = lambda text: subprocess.run(["bash", "-c", text], capture_output=True, text=True, timeout=30).stdout.strip()
        source = (ROOT / "nfa/get-configs.sh").read_text()
        name = re.search(r"^(\w+)\(\) \{", source, re.M)[1]
        load = source[source.index(name + "() {"):source.index("\n}\n") + 3]
        self.assertEqual(shell(f"{load}\n{name} '{self.conf}' && echo \"$NFA_USER|$WEB_ROOT|$GET_CONFIGS_MAX_PARALLEL\""), f"noc|{web}|5")
        # The two that remove NFA: "Refusing unsafe NFA_DIR path", and a source folder that is not there
        load = cut("uninstall.sh", "load_nfa_uninstall_config() {", "\n}\n") + "\n}\n"
        self.assertEqual(shell(f"{load}\nload_nfa_uninstall_config '{self.conf}' && echo \"$NFA_DIR|$NFA_USER|$ANSIBLE_DIR\""), f"/home/noc/nfa|noc|{project}")
        for value in ("/home/noc/nfa-src # his", '"/home/noc/nfa-src"\t# ticket #4711', "/home/noc/nfa-src"):
            with mock.patch.object(uninstall_web, "CONFIG_FILE", str(self.conf)):
                self.conf.write_text(self.conf.read_text().partition("NFA_SRC=")[0] + f"NFA_SRC={value}\n")
                self.assertEqual(uninstall_web.read_runtime_source_path(), "/home/noc/nfa-src")
        title = cut("html/auth-api.sh", "get_nfa_hostname() {", "\n}\n") + "\n}\n"
        self.assertEqual(shell(f"NFA_CONFIG_FILE='{self.conf}'\n{title}get_nfa_hostname"), "lab-3")


if __name__ == "__main__":
    unittest.main()
