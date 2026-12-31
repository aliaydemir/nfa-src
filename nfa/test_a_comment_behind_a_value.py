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

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "nfa"))
import backup_import  # noqa: E402

README = (ROOT / "README.md").read_text()
SHOWN = README.split("### nfa.conf options", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
LINES = ("SKIP_OPTICAL=true # two broken modules\nMONITOR_MAX_PARALLEL=20\t# don't overload it\nNFA_HOSTNAME=\"Lab #3\"   # hall 2\nNFA_CRON=*/10 * * * *  # as shipped\n"
         "WEB_ROOT='/var/www/html' # \"the\" folder\nPROMETHEUS_URL=http://localhost:9090/#graph\nTELEMETRY_COLLECTOR_VRF= # none\n")
READ = {"SKIP_OPTICAL": "true", "MONITOR_MAX_PARALLEL": "20", "NFA_HOSTNAME": "Lab #3", "NFA_CRON": "*/10 * * * *", "WEB_ROOT": "/var/www/html", "PROMETHEUS_URL": "http://localhost:9090/#graph"}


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


if __name__ == "__main__":
    unittest.main()
