#!/usr/bin/env python3
"""The telemetry stack collects something, and an update does not stand in its way.

OpenTelemetry Collector 0.166.0 (November 2026) does not start with an option
that the configuration of NFA had. The stack takes the newest image, so every
telemetry that was switched on after that showed an empty page. An update kept
that file as one of the user's. It could also fail: the collector was started
again and again, and Docker made folders in the place of its files.
"""

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
CONFIG = (ROOT / "telemetry/config/otel-config.yaml").read_text(encoding="utf-8")


def between(start, end):
    return INSTALL[INSTALL.index(start):INSTALL.index(end, INSTALL.index(start))]


def shipped_up_to_0_1_86():
    start = CONFIG.index("    # It repeats the last value of a switch")
    return CONFIG[:start] + CONFIG[CONFIG.index("  \n  # Debug logging"):]


def shipped_up_to_0_1_81():
    old = shipped_up_to_0_1_86()
    start = old.index("  # Give every metric the attributes")
    old = old[:start] + old[old.index("exporters:\n"):]
    old = old.replace("      source: otel-collector\n",
                      "      source: otel-collector\n    resource_to_telemetry_conversion:\n      enabled: true\n")
    return old.replace("[memory_limiter, batch, resource, transform]", "[memory_limiter, batch, resource]")


class CollectorStartsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.installed, self.preserved = self.root / "nfa", self.root / "preserved"
        (self.preserved / "telemetry-config").mkdir(parents=True)
        self.installed.mkdir()

    def copy(self, own=None, mode="update", before=""):
        """The telemetry part of the installer; "own" is the file the user had."""
        if own is not None:
            (self.preserved / "telemetry-config/otel-config.yaml").write_text(own)
        block = between('echo "  - Copying telemetry stack to $NFA_INSTALL_DIR/telemetry"', "# Restore git history (update mode)")
        script = f"""
            sudo() {{ "$@"; }}
            chown() {{ :; }}
            INSTALL_MODE={mode}; NFA_USER=noc; NFA_INSTALL_DIR={self.installed}; NFA_SRC_DIR=/the/source
            _preserved_dir={self.preserved if mode == "update" else ""}
            {before}
            {block}"""
        result = subprocess.run(["bash", "-ec", script], cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return (self.installed / "telemetry/config/otel-config.yaml").read_text(), result.stderr

    def test_the_configuration_has_nothing_the_collector_refuses(self):
        config = yaml.safe_load(CONFIG)
        self.assertNotIn("resource_to_telemetry_conversion", config["exporters"]["prometheus"])
        # Since 0.160.0 only: an older image would not start with it.
        self.assertNotIn("resource_constant_labels", config["exporters"]["prometheus"])
        # What gives the metrics the label net_host_name, by which the page knows the switches.
        self.assertIn('merge_maps(attributes, resource.attributes, "upsert")',
                      config["processors"]["transform"]["metric_statements"][0]["statements"])
        pipeline = config["service"]["pipelines"]["metrics"]["processors"]
        self.assertGreater(pipeline.index("transform"), pipeline.index("resource"))

    def test_a_release_brings_the_images_it_was_tried_with(self):
        services = yaml.safe_load((ROOT / "telemetry/docker-compose.yaml").read_text(encoding="utf-8"))["services"]
        self.assertEqual(sorted(services), ["alertmanager", "otel-collector", "prometheus"])
        for name, service in services.items():
            self.assertRegex(service["image"], r"^[a-z/-]+:v?\d+\.\d+\.\d+$", name)

    def test_only_the_port_of_the_switches_is_open(self):
        # Prometheus with its admin API answered everybody who reached the server, past ufw
        compose = yaml.safe_load((ROOT / "telemetry/docker-compose.yaml").read_text(encoding="utf-8"))["services"]
        published = {port for service in compose.values() for port in service["ports"]}
        self.assertEqual({port for port in published if not port.startswith("127.0.0.1:")}, {"4317:4317"})
        guide = (ROOT / "README.md").read_text(encoding="utf-8")
        table = guide[guide.index("### ports reference\n"):guide.index("### pre-configured alerts\n")]
        self.assertEqual(set(re.findall(r"(?m)^\|[^|]*\| (\d+) \|", table)), {port.split(":")[-1] for port in published})
        size = next(word for word in compose["prometheus"]["command"] if "retention.size" in word)
        self.assertIn(f"up to {size.split('=')[1].replace('GB', ' GB')} where that is reached first", table)

    def test_an_update_names_an_address_that_answers_no_more(self):
        install = (ROOT / "install.sh").read_text(encoding="utf-8")
        start = install.index("        _host=${_SAVE_PROMETHEUS_URL#*://}")
        block = install[start:install.index("        cd - > /dev/null\n", start)]
        with tempfile.TemporaryDirectory() as folder:
            # What the name service says: the server's own name, on Ubuntu too, and another server
            (Path(folder) / "getent").write_text('#!/bin/bash\ncase "$2" in nfa-server) echo "192.0.2.10 STREAM $2";; nfa-ubuntu) echo "127.0.1.1 STREAM $2";; localhost) printf "::1 STREAM $2\\n127.0.0.1 STREAM $2\\n";;\n'
                                                 '[0-9]*) echo "$2 STREAM $2";; prometheus.example) echo "198.51.100.7 STREAM $2";; *) exit 2;; esac\n')
            (Path(folder) / "getent").chmod(0o755)
            addresses = "2: eth0    inet 192.0.2.10/24 brd 192.0.2.255 scope global eth0\n2: eth0    inet6 2001:db8::10/64 scope global\n1: lo    inet6 ::1/128 scope host"

            def said(url, compose):
                (Path(folder) / "docker-compose.yaml").write_text(compose, encoding="utf-8")
                result = subprocess.run(["bash", "-c", f"set -Eeuo pipefail\nip() {{ echo '{addresses}'; }}\nNFA_INSTALL_DIR=/home/noc/nfa\n_SAVE_PROMETHEUS_URL='{url}'\n{block}echo end"],
                                        cwd=folder, capture_output=True, text=True, env={**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"})
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                return result.stdout
            shipped = (ROOT / "telemetry/docker-compose.yaml").read_text(encoding="utf-8")
            for host, address in (("192.0.2.10", "192.0.2.10"), ("nfa-server", "192.0.2.10"), ("nfa-ubuntu", "127.0.1.1"), ("[2001:db8::10]", "[2001:db8::10]")):
                self.assertIn(f"write that there, or {address}: in front of the port", said(f"http://{host}:9090", shipped))
            # The name that NFA writes itself, another server, and a file of the operator with the port open
            for url, compose in (("http://localhost:9090", shipped), ("http://192.0.2.77:9090", shipped), ("http://prometheus.example/", shipped), ("http://nobody:9090", shipped),
                                 ("http://192.0.2.10:9090", '- "9090:9090"\n'), ("", shipped)):
                self.assertEqual(said(url, compose), "end\n")

    def test_the_guide_names_the_alerts_there_are(self):
        # Five of the seven it named were in no rule.
        guide = (ROOT / "README.md").read_text(encoding="utf-8")
        listed = guide[guide.index("### pre-configured alerts\n"):guide.index("### safe disable behavior\n")]
        rules = yaml.safe_load((ROOT / "telemetry/config/alert_rules.yaml").read_text(encoding="utf-8"))
        self.assertEqual(re.findall(r"(?m)^- \*\*(\w+)\*\*", listed),
                         [rule["alert"] for group in rules["groups"] for rule in group["rules"]])

    def test_an_update_replaces_the_file_nobody_changed(self):
        old = shipped_up_to_0_1_81()
        self.assertEqual(hashlib.md5(old.encode()).hexdigest(), "042c01714aa813fe06e900c95bb8e041")
        self.assertEqual(self.copy(old), (CONFIG, ""))
        self.assertEqual(hashlib.md5(shipped_up_to_0_1_86().encode()).hexdigest(), "46f53f76491002539f587a35d623b2f0")
        self.assertEqual(self.copy(shipped_up_to_0_1_86()), (CONFIG, ""))

    def test_an_update_brings_the_new_alerts_unless_somebody_changed_them(self):
        shipped = (ROOT / "telemetry/config/alert_rules.yaml").read_text(encoding="utf-8")
        rates = {"HighPacketDrops": ("if_in_discards", "if_out_discards", "ether_stats_drop_events"),
                 "HighCrcOrFcsErrors": ("ether_stats_crc_align_errors", "dot3_stats_fcs_errors")}
        old = re.sub(r"\. Cumulus Linux 5\.12 has only.*\n.*of its own\.|\. 5\.10 and 5\.11 have only the second counter\."
                     r"|\.\n      # Releases before 5\.13 have no if_out_octets\.", "", shipped)
        old = old.replace('{__name__=~"cumulus_nvswitch_interface_(if_out_octets|oper_state|performance_marked_packets)"}',
                          "cumulus_nvswitch_interface_if_out_octets")
        old = old.replace("interface series of any switch", "cumulus_nvswitch_interface_if_out_octets series")
        for name, counters in rates.items():
            total = " + ".join(f"rate(cumulus_nvswitch_interface_{counter}[5m])" for counter in counters)
            old = re.sub(rf"(- alert: {name}\n +expr: )>-\n(?: .*\n)*? +\) >", lambda found: found[1] + total + " >", old)
        self.assertEqual(hashlib.md5(old.encode()).hexdigest(), "33efc7e3019ecc6c60f8b047817250c0")
        own, installed = self.preserved / "telemetry-config/alert_rules.yaml", self.installed / "telemetry/config/alert_rules.yaml"
        for text, expected in ((old, shipped), (old.replace("> 100", "> 500"), old.replace("> 100", "> 500"))):
            own.write_text(text)
            self.copy()
            self.assertEqual(installed.read_text(), expected)

    def test_a_silent_switch_is_no_switch_without_traffic(self):
        # Three intervals of NFA's own setting (30 s); five minutes, the default, drew zeros and then a burst
        self.assertEqual(yaml.safe_load(CONFIG)["exporters"]["prometheus"]["metric_expiration"], "90s")

    def test_an_update_keeps_a_file_somebody_changed_and_says_what_is_wrong(self):
        own = shipped_up_to_0_1_81().replace("limit_mib: 2048", "limit_mib: 4096")
        text, said = self.copy(own)
        self.assertEqual(text, own)
        self.assertIn("resource_to_telemetry_conversion", said)
        self.assertIn("/the/source/telemetry/config/otel-config.yaml", said)
        for own in (CONFIG.replace("limit_mib: 2048", "limit_mib: 4096"),
                    CONFIG + "# without resource_to_telemetry_conversion: since 0.166.0\n"):
            self.assertEqual(self.copy(own), (own, ""))

    def test_folders_that_docker_made_are_not_in_the_way(self):
        for mode in ("update", "fresh"):        # a clean installation does not stop the stack
            with self.subTest(mode=mode):
                (self.installed / "telemetry/config/otel-config.yaml").mkdir(parents=True)
                self.assertEqual(self.copy(mode=mode), (CONFIG, ""))
                self.assertTrue((self.installed / "telemetry/start.sh").is_file())
                self.assertFalse((self.installed / "telemetry/telemetry").exists())
            shutil.rmtree(self.installed / "telemetry")

    def test_a_folder_that_docker_makes_while_the_files_are_copied(self):
        # The second one is mounted by a container the user has added.
        (self.preserved / "telemetry-config/rules-of-mine.yaml").write_text("groups: []\n")
        config = self.installed / "telemetry/config"
        docker = f"""
            cp() {{
                case "$1" in -rT) name=otel-config.yaml ;; *) name=rules-of-mine.yaml ;; esac
                [ -e {self.root}/$name ] || mkdir -p {self.root}/$name {config}/$name
                command cp "$@"
            }}"""
        text, said = self.copy(shipped_up_to_0_1_81(), before=docker)
        self.assertEqual((text, (config / "rules-of-mine.yaml").read_text()), (CONFIG, "groups: []\n"))
        self.assertEqual(said.count("cannot overwrite directory"), 2)

    def test_a_copy_that_cannot_succeed_ends_the_update(self):
        with self.assertRaisesRegex(AssertionError, "No space left"):
            self.copy(before='cp() { echo "No space left on device" >&2; return 1; }')

    def test_a_first_installation_over_an_old_folder_keeps_files_of_the_user(self):
        (self.installed / "telemetry").mkdir()
        (self.installed / "telemetry/docker-compose.override.yaml").write_text("services: {}\n")
        self.assertEqual(self.copy(mode="fresh"), (CONFIG, ""))
        self.assertTrue((self.installed / "telemetry/docker-compose.override.yaml").exists())

    def test_containers_are_made_anew_only_for_new_files(self):
        old, new = self.root / "rollback/install/telemetry", self.installed / "telemetry"
        choose = between("    _telemetry_up=(up -d)\n", '\n    step "Update summary"')
        for changed, wanted in (("", "up -d"), ("README.md", "up -d"), ("config/otel-config.yaml", "up -d --force-recreate")):
            with self.subTest(changed=changed):
                for folder in (old, new):
                    (folder / "config").mkdir(parents=True, exist_ok=True)
                    for name in ("README.md", "config/otel-config.yaml"):
                        (folder / name).write_text("new" if folder == new and name == changed else "old")
                script = (f'root_run() {{ "$@"; }}\nUPDATE_ROLLBACK_DIR={self.root}/rollback; NFA_INSTALL_DIR={self.installed}\n'
                          f'{choose}\necho "${{_telemetry_up[*]}}"')
                result = subprocess.run(["bash", "-ec", script], capture_output=True, text=True, timeout=10)
                self.assertEqual((result.stdout.strip(), result.stderr), (wanted, ""))
        restart = between('echo "  Restarting telemetry stack', "        cd - > /dev/null")
        self.assertEqual(restart.count('compose "${_telemetry_up[@]}"'), 4)


if __name__ == "__main__":
    unittest.main()
