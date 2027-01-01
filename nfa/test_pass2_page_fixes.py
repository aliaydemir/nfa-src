#!/usr/bin/env python3
"""Second review pass over Commands, Setup, Provision and the dashboard."""

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FABRIC_API = (ROOT / "html/fabric-api.sh").read_text(encoding="utf-8")
PROVISION_API = (ROOT / "html/provision-api.sh").read_text(encoding="utf-8")
BASH = shutil.which("bash")


def load_backup_import():
    spec = importlib.util.spec_from_file_location(
        "pass2_backup_import", ROOT / "nfa" / "backup_import.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def provision_function(name, namespace):
    """One top-level function of the Provision API's embedded Python."""
    start = PROVISION_API.index("\ndef %s(" % name) + 1
    end = PROVISION_API.index("\n\n\ndef ", start)
    exec(PROVISION_API[start:end], namespace)
    return namespace[name]


class CommandAllowListTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        start = FABRIC_API.index("ALLOWED_PATTERNS = [")
        end = FABRIC_API.index("\n]", start) + 2
        cls.patterns = ast.literal_eval(FABRIC_API[start:end].split("=", 1)[1].strip())

    def test_the_command_box_cannot_take_interfaces_down(self):
        # "sudo /usr/sbin/ifdown -a" went to every selected switch unasked.
        for command in ("sudo /usr/sbin/ifdown -a", "ifdown eth0", "ifup -a --force",
                        "sudo ifup swp1", "/sbin/ifdown swp1"):
            with self.subTest(command=command):
                self.assertFalse(
                    [pattern for pattern in self.patterns if re.match(pattern, command)])
        self.assertFalse([pattern for pattern in self.patterns
                          if "ifdown" in pattern or "ifup" in pattern])

    def test_the_migration_bounce_keeps_its_own_bounded_script(self):
        bounce = (ROOT / "nfa/migration_bounce.py").read_text(encoding="utf-8")
        self.assertIn("ifdown", bounce)
        self.assertIn("migration_bounce.py", (ROOT / "html/ansible-api.sh").read_text(encoding="utf-8"))


class CommandFilterTests(unittest.TestCase):
    """What the Commands box refuses although it only reads, and the reverse."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "nfa"))
        from test_fabric_fix_ai_policy_layers import runner_verdicts
        cls.verdicts = staticmethod(runner_verdicts)

    def test_read_only_filters_and_shows_are_not_refused(self):
        commands = [
            "nv show interface | awk '{print $1}'",
            "nv show interface | grep 'up$'",
            "nv show interface | grep 10.0.0.0/24",
            "nv show interface | sed -n '$p'",
            "nv show interface | sed -n '5,$p'",
            "nv show system reboot history",
            "sudo nv show system reboot reason",
        ]
        refused = {command: error for command, error
                   in self.verdicts(commands, "").items() if error is not None}
        self.assertEqual(refused, {})

    def test_a_refused_command_hears_the_right_reason(self):
        """tail -f: "may only read approved diagnostic paths", for /var/log/syslog. grep -c: "cannot read files"."""
        follow = ["tail -f /var/log/syslog", "sudo tail -n 20 -f /var/log/syslog", "tail -20f /var/log/syslog", "tail -F /var/log/frr/frr.log"]
        self.assertEqual({command for command, error in self.verdicts(follow, "").items() if "use the Live Log Tail" not in (error or "")}, set())
        allowed = ["nv show interface | grep -c up", "nv show interface | grep -ci up", "nv show interface | grep --count up", "tail -n 20 /var/log/syslog"]
        self.assertEqual(set(self.verdicts(allowed, "").values()), {None})
        self.assertIn("only grep, head, tail", self.verdicts(["nv show interface | tee x"], "")["nv show interface | tee x"])

    def test_what_the_shell_would_expand_or_run_stays_refused(self):
        commands = [
            # A dollar sign the device's shell expands.
            'nv show interface | awk "{print $1}"',
            "nv show interface $HOME",
            "nv show interface | grep $(id)",
            'nv show interface | grep "$HOME"',
            # Files, through any door.
            "nv show interface | awk '{print $1}' /etc/shadow",
            "nv show interface | awk 'BEGIN{ARGV[1]=\"/etc/passwd\";ARGC=2}1'",
            "nv show interface | awk '{print ENVIRON[\"HOME\"]}'",
            "nv show interface | awk '{print $1 > \"/tmp/x\"}'",
            "nv show interface | awk '{system(\"id\")}'",
            # gawk: a function called by name, the symbol table, a program file.
            "nv show interface | awk 'BEGIN{f=\"system\"} END{@f(\"id\")}'",
            "nv show interface | awk 'BEGIN{SYMTAB[\"AR\" \"GV\"][1]=\"/etc/hostname\"} {print}'",
            "nv show interface | awk -f/etc/passwd",
            "nv show interface | awk '{print PROCINFO[\"pid\"]}'",
            "nv show interface | grep root /etc/passwd",
            "nv show interface | grep -f /etc/passwd",
            "nv show interface | grep -r x",
            "nv show interface | grep -e x /etc/passwd",
            "nv show interface | grep ../etc",
            # The word reboot anywhere else.
            "nv show system reboot; reboot",
            "nv show system | reboot",
            "nv action reboot system",
            "sudo reboot",
        ]
        allowed = [command for command, error
                   in self.verdicts(commands, "").items() if error is None]
        self.assertEqual(allowed, [])


RUNNER_DRIVER = r"""
import json, os, subprocess, sys, time
request = json.load(sys.stdin)
if request["jump"]:
    # After subprocess is imported: its own clock stays real, the runner's
    # "import time" sees a deadline that has passed.
    ticks = iter([0.0] + [100000.0] * 50)
    time.monotonic = lambda: next(ticks)
os.environ["POST_DATA"] = json.dumps({"device": "leaf-01", "command": request["command"]})
try:
    exec(compile(request["block"], "run-device-command", "exec"),
         {"__name__": "run_device_command", "exit": sys.exit})
except SystemExit:
    pass
"""


@unittest.skipUnless(BASH, "needs bash")
class CommandDeadlineTests(unittest.TestCase):
    """The deadline of a command is kept by timeout(1) as the collector."""

    @classmethod
    def setUpClass(cls):
        arm = FABRIC_API.index("    run-device-command)")
        start = FABRIC_API.index("python3 << 'PYTHON_END'\n", arm) + len("python3 << 'PYTHON_END'\n")
        cls.block = FABRIC_API[start:FABRIC_API.index("\nPYTHON_END", start)]

    def run_command(self, command, exit_code, jump, said="line one\\r\\n"):
        with tempfile.TemporaryDirectory() as tmp:
            home, fake = Path(tmp) / "home", Path(tmp) / "bin"
            (home / "nfa").mkdir(parents=True)
            fake.mkdir()
            (Path(tmp) / "locks").mkdir()
            (home / "nfa.conf").write_text(
                "NFA_DIR=%s\nNFA_USER=collector\nANSIBLE_DIR=%s\n" % (home / "nfa", home / "none"))
            (home / "nfa" / "devices.yaml").write_text("devices:\n  192.0.2.1: leaf-01\n")
            (fake / "sudo").write_text("#!%s\nshift 2\nexec \"$@\"\n" % BASH)
            ending = "kill -9 $$" if exit_code == "kill" else "exit %d" % exit_code
            (fake / "timeout").write_text(
                "#!%s\nprintf '%%s\\n' \"$@\" > \"%s/argv\"\nprintf '%s'\n%s\n"
                % (BASH, tmp, said, ending))
            for name in ("sudo", "timeout"):
                (fake / name).chmod(0o755)
            env = dict(os.environ, HOME=str(home), FABRIC_LOCK_DIR=str(Path(tmp) / "locks"),
                       PATH="%s%s%s" % (fake, os.pathsep, os.environ.get("PATH", "")))
            env.pop("SCRIPT_FILENAME", None)
            result = subprocess.run(
                [sys.executable, "-c", RUNNER_DRIVER],
                input=json.dumps({"block": self.block, "command": command, "jump": jump}),
                env=env, capture_output=True, text=True, timeout=60, check=True)
            argv = (Path(tmp) / "argv").read_text().splitlines()
        return json.loads(result.stdout.strip().splitlines()[-1]), argv

    def test_the_collector_side_timeout_wraps_ssh(self):
        answer, argv = self.run_command("nv show interface", 0, jump=False)
        self.assertEqual(argv[:5], ["-k", "5", "30", "ssh", "-tt"])
        self.assertEqual(argv[-2:], ["cumulus@192.0.2.1", "nv show interface"])
        self.assertTrue(answer["success"])
        self.assertEqual(answer["output"], "line one\n")

    def test_a_command_ended_at_the_deadline_is_a_timeout_with_its_output(self):
        answer, _ = self.run_command("sudo dmesg -H", 124, jump=True)
        self.assertEqual(answer, {"success": False, "error": "Command timed out (30s)",
                                  "timed_out": True, "output": "line one\n"})

    def test_a_command_that_needed_kill_is_a_timeout_too(self):
        # timeout -k signals its own process group: the caller sees -9.
        answer, _ = self.run_command("sudo dmesg -H", "kill", jump=True)
        self.assertTrue(answer.get("timed_out"), answer)
        self.assertEqual(answer["error"], "Command timed out (30s)")

    def test_a_remote_exit_124_before_the_deadline_is_just_an_exit_code(self):
        answer, _ = self.run_command("nv show interface", 124, jump=False)
        self.assertNotIn("timed_out", answer)
        self.assertEqual(answer["exit_code"], 124)


    def test_a_grep_that_finds_nothing_is_an_answer(self):
        """"Failed: 5", all red, where no switch had the line."""
        nothing = "(no line matches)\n"
        for command, said, success, output in (
                ("sudo journalctl -n 200 | grep 'link down'", "", True, nothing), ("sudo journalctl -n 200 | grep -E 'link down|link up'", "", True, nothing),
                ("nv show interface | grep -v up | grep -i x", "", True, nothing), ("nv show interface | grep -c up", "0\\r\\n", True, "0\n"),
                ("sudo journalctl -n 200 | grep 'link down'", "sudo: a password is required\\n", False, "sudo: a password is required\n"),
                ("nv show interface swp99", "", False, ""), ("nv show interface | grep up | sort", "", False, "")):
            with self.subTest(command, said=said):
                answer, _ = self.run_command(command, 1, jump=False, said=said)
                self.assertEqual((answer["success"], answer["output"]), (success, output))

    def test_the_server_takes_every_command_that_the_page_sends_by_itself(self):
        """The page wanted to say why no cl-support was made, and the server did not let it read the log."""
        page = (ROOT / "html/device.html").read_text(encoding="utf-8")
        commands = {command for command in re.findall(r"(?:command: |runOnDevice\([\w.]+, )'([^']+)'", page)}
        self.assertLessEqual({"cat /tmp/clsupport.log", "nv show vrf", "ip link show", "nvt"}, commands)
        for command in sorted(commands):
            with self.subTest(command):
                answer, _ = self.run_command(command, 0, jump=False)
                self.assertEqual((answer["success"], answer.get("error")), (True, None))

    def test_one_odd_byte_does_not_cost_the_whole_answer(self):
        """The LLDP text of a neighbor, a log: "'utf-8' codec can't decode byte 0xaa in position 341", and nothing else."""
        answer, _ = self.run_command("sudo lldpctl", 0, jump=False, said="hall 1\\nrack \\252 7\\n")
        self.assertEqual((answer["success"], answer["output"]), (True, "hall 1\nrack \ufffd 7\n"))


class CollectorKeyReplacementTests(unittest.TestCase):
    def refusal(self, data, state):
        return provision_function("key_replacement_refusal", {})(data, state)

    def test_an_existing_key_is_not_replaced_without_saying_so(self):
        self.assertIn("already exists", self.refusal({}, "present"))
        self.assertIn("already exists", self.refusal({"replace": "yes"}, "present"))
        self.assertIn("already exists", self.refusal(None, "present"))

    def test_a_key_that_could_not_be_checked_is_treated_like_a_key(self):
        self.assertIn("Could not check", self.refusal({}, "unknown"))

    def test_a_confirmed_replacement_and_a_first_key_go_through(self):
        self.assertIsNone(self.refusal({"replace": True}, "present"))
        self.assertIsNone(self.refusal({"replace": True}, "unknown"))
        self.assertIsNone(self.refusal({}, "absent"))

    def test_generate_and_import_both_ask_before_touching_the_key(self):
        for action in ("action_generate_ssh_key", "action_import_ssh_key"):
            with self.subTest(action=action):
                start = PROVISION_API.index("\ndef %s(" % action)
                body = PROVISION_API[start:PROVISION_API.index("\ndef ", start + 5)]
                self.assertIn("refuse_unconfirmed_key_replacement(data)", body)
                self.assertLess(body.index("refuse_unconfirmed_key_replacement(data)"),
                                body.index("_install_collector_key_pair("))

    @unittest.skipUnless(BASH, "needs bash")
    def test_key_state_sees_a_key_the_reader_cannot_use(self):
        def as_collector(command, timeout=15):
            if command[0] == "/usr/bin/bash":
                command = [BASH] + list(command[1:])
            return subprocess.run(command, capture_output=True, text=True,
                                  timeout=timeout, check=True)

        namespace = {"os": os, "NFA_USER": "", "_as_collector": as_collector}
        state = provision_function("collector_key_state", namespace)
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home}):
            self.assertEqual(state(), "absent")
            (Path(home) / ".ssh").mkdir()
            self.assertEqual(state(), "absent")
            # Garbage instead of a key: get_ssh_key_info() returns nothing for it.
            (Path(home) / ".ssh" / "id_rsa").write_text("not a key\n")
            self.assertEqual(state(), "present")

    def test_key_state_is_unknown_when_the_check_itself_fails(self):
        def failing(command, timeout=15):
            raise RuntimeError("sudo: a password is required")

        namespace = {"os": os, "NFA_USER": "", "_as_collector": failing}
        self.assertEqual(provision_function("collector_key_state", namespace)(), "unknown")

        garbled = lambda command, timeout=15: types.SimpleNamespace(stdout="maybe\n")
        namespace = {"os": os, "NFA_USER": "", "_as_collector": garbled}
        self.assertEqual(provision_function("collector_key_state", namespace)(), "unknown")

    def test_the_provision_page_warns_and_confirms_too(self):
        page = (ROOT / "html/provision.html").read_text(encoding="utf-8")
        self.assertIn("apiCall('generate-ssh-key', { replace: sshKeyMayExist })", page)
        self.assertIn("apiCall('import-ssh-key', { private_key: key, replace: sshKeyMayExist })", page)
        self.assertIn("showConfirmModal('Import SSH Key'", page)
        self.assertIn("This REPLACES the current collector key", page)
        # The page's first load goes through the same reading of the answer.
        self.assertIn("if (data.ssh_key) showSSHKeyState(data.ssh_key);", page)
        self.assertIn('"key_state": "present" if pub_key else collector_key_state()}', PROVISION_API)
        self.assertLess(page.index("let sshKeyMayExist = true;"),
                        page.index("function showSSHKeyState(data) {"))


class RestoredAiEndpointTests(unittest.TestCase):
    """A backup carries the AI endpoints and never the keys."""

    LOCAL = ("NFA_HOSTNAME=lab\n"
             "AI_PROVIDER=openai\n"
             "AI_API_URL=https://api.openai.com/v1\n"
             "AI_API_KEY='sk-local-secret'\n")

    @classmethod
    def setUpClass(cls):
        cls.module = load_backup_import()

    def cleared(self, original, values):
        return self.module._keys_outside_restored_endpoints(original, values)

    def test_the_local_key_does_not_follow_a_restored_endpoint(self):
        values = {"AI_API_URL": "'https://llm.other.example/v1'"}
        self.assertEqual(self.cleared(self.LOCAL, values), {"AI_API_KEY": "''"})
        rendered = self.module._render_conf(self.LOCAL, values)
        self.assertIn("AI_API_KEY=''", rendered)
        self.assertNotIn("sk-local-secret", rendered)
        self.assertIn("NFA_HOSTNAME=lab", rendered)

    def test_a_restored_provider_change_clears_the_key(self):
        self.assertEqual(self.cleared(self.LOCAL, {"AI_PROVIDER": "claude"}),
                         {"AI_API_KEY": "''"})

    def test_the_same_endpoint_keeps_the_key(self):
        for values in ({"AI_API_URL": "https://api.openai.com/v1/"},
                       {"AI_PROVIDER": "openai", "AI_MODEL": "gpt-x"},
                       # An empty URL means the built-in default.
                       {"AI_API_URL": "''"},
                       {"NFA_CRON": "'*/10 * * * *'"}):
            with self.subTest(values=values):
                self.assertEqual(self.cleared(self.LOCAL, values), {})
                self.assertIn("AI_API_KEY='sk-local-secret'",
                              self.module._render_conf(self.LOCAL, values))

    def test_the_default_endpoint_follows_the_provider(self):
        local = "AI_PROVIDER=nvidia\nAI_API_KEY=nv-local\n"
        self.assertEqual(
            self.cleared(local, {"AI_API_URL": "https://inference-api.nvidia.com"}), {})
        self.assertEqual(
            self.cleared(local, {"AI_API_URL": "https://api.openai.com/v1"}),
            {"AI_API_KEY": "''"})

    def test_a_search_key_stays_with_its_own_endpoint(self):
        own = self.LOCAL + "AI_SEARCH_URL=https://search.example/v1\nAI_SEARCH_KEY=sr-local\n"
        moved_main = {"AI_API_URL": "https://llm.other.example/v1"}
        self.assertEqual(self.cleared(own, moved_main), {"AI_API_KEY": "''"})
        self.assertEqual(
            self.cleared(own, {"AI_SEARCH_URL": "https://search.other.example/v1"}),
            {"AI_SEARCH_KEY": "''"})

    def test_a_search_key_on_the_main_endpoint_moves_with_it(self):
        shared = self.LOCAL + "AI_SEARCH_KEY=sr-local\n"
        self.assertEqual(self.cleared(shared, {"AI_API_URL": "https://llm.other.example/v1"}),
                         {"AI_API_KEY": "''", "AI_SEARCH_KEY": "''"})

    def test_nothing_is_written_when_there_is_no_key(self):
        local = "AI_PROVIDER=ollama\nOLLAMA_URL=http://localhost:11434\n"
        self.assertEqual(self.cleared(local, {"AI_PROVIDER": "openai"}), {})
        self.assertNotIn("AI_API_KEY", self.module._render_conf(local, {"AI_PROVIDER": "openai"}))

    def test_an_endpoint_saved_empty_can_be_restored(self):
        # The AI settings page saves an empty URL for "use the default"; the
        # export of that installation was rejected by its own restore.
        validate = self.module._validate_portable_preference
        for key in ("AI_API_URL", "OLLAMA_URL", "AI_PROXY_URL", "AI_SEARCH_URL"):
            with self.subTest(key=key):
                self.assertEqual(validate(key, "''", lambda value: True), "''")
        with self.assertRaises(self.module.BackupImportError):
            validate("PROMETHEUS_URL", "''", lambda value: True)
        with self.assertRaises(self.module.BackupImportError):
            validate("AI_API_URL", "'ftp://example/v1'", lambda value: True)

    def test_the_setup_page_says_when_a_key_was_cleared(self):
        self.assertIn('"cleared_keys": cleared_keys,',
                      (ROOT / "nfa/backup_import.py").read_text(encoding="utf-8"))
        page = (ROOT / "html/setup.html").read_text(encoding="utf-8")
        self.assertIn("(d.cleared_keys||[]).length", page)


class FreshnessCeilingTests(unittest.TestCase):
    """bin/nfa-config: the ceiling every reader of a report uses."""

    def render(self, conf):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nfa.conf"
            path.write_text(conf, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(ROOT / "bin/nfa-config"), "--config", str(path)],
                capture_output=True, text=True, check=True, timeout=30)
        return dict(line.split("=", 1) for line in result.stdout.splitlines())

    def test_a_slow_schedule_gets_two_periods(self):
        # Every 30 minutes with a 30-minute ceiling: the dashboard went to
        # N/A while the next report was still being collected.
        for cron, minutes in (("*/30 * * * *", "60"), ("*/20 * * * *", "40"),
                              ("0 * * * *", "120"), ("15 */2 * * *", "240"),
                              ("0,30 * * * *", "60"), ("5,35 * * * *", "60"),
                              # Uneven: the longest wait is 40 minutes.
                              ("0,20 * * * *", "80")):
            with self.subTest(cron=cron):
                values = self.render('NFA_DIR=/x\nNFA_CRON="%s"\n' % cron)
                self.assertEqual(values["MONITOR_DATA_MAX_AGE_MINUTES"], minutes)

    def test_the_usual_schedules_keep_the_30_minute_default(self):
        for cron in ("*/5 * * * *", "*/10 * * * *", "*/15 * * * *",
                     "0,15,30,45 * * * *", "0-30/10 * * * *", "0 3 * * 1"):
            with self.subTest(cron=cron):
                values = self.render('NFA_DIR=/x\nNFA_CRON="%s"\n' % cron)
                self.assertNotIn("MONITOR_DATA_MAX_AGE_MINUTES", values)
        self.assertNotIn("MONITOR_DATA_MAX_AGE_MINUTES", self.render("NFA_DIR=/x\n"))

    def test_the_operator_value_wins(self):
        values = self.render(
            'NFA_CRON="*/30 * * * *"\nMONITOR_DATA_MAX_AGE_MINUTES=45\n')
        self.assertEqual(values["MONITOR_DATA_MAX_AGE_MINUTES"], "45")

    def test_the_dashboard_manifest_reads_the_same_value(self):
        monitor = (ROOT / "nfa/monitor.sh").read_text(encoding="utf-8")
        self.assertIn('"${MONITOR_DATA_MAX_AGE_MINUTES:-30}" \\', monitor)


class AssetsInventorySaveTests(unittest.TestCase):
    """nfa/assets_api.py: an inventory saved after the Assets report."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "nfa"))
        import assets_api
        cls.api = assets_api

    def payload(self, devices_yaml, saved=240):
        created = time.time() - 300
        with tempfile.TemporaryDirectory() as tmp:
            assets, devices = Path(tmp) / "assets.ini", Path(tmp) / "devices.yaml"
            assets.write_text(
                "Created on %s\n\n"
                "DEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME STATUS LAST-SEEN\n"
                "leaf-01 10.0.0.1 aa:bb:cc:dd:ee:01 MT1 MSN3700 5.9.2 1_day OK 2026-11-01_01:29\n"
                "leaf-02 10.0.0.2 aa:bb:cc:dd:ee:02 MT2 MSN3700 5.9.2 1_day OK 2026-11-01_01:29\n"
                % time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(created)),
                encoding="utf-8")
            os.utime(assets, (created, created))
            devices.write_text(devices_yaml, encoding="utf-8")
            # Saved four minutes after the report was written.
            os.utime(devices, (created + saved, created + saved))
            return self.api.load_assets_payload(assets, devices)

    def test_a_save_that_changed_nothing_keeps_the_page(self):
        payload = self.payload('devices:\n  10.0.0.1: "leaf-01"\n'
                               '  10.0.0.2: "leaf-02"\n')
        self.assertEqual(payload["total"], 2)

    def test_a_new_role_is_shown_on_the_old_report(self):
        payload = self.payload('devices:\n  10.0.0.1: "leaf-01 @leaf"\n'
                               '  10.0.0.2: "leaf-02"\n')
        self.assertEqual({row["device_name"]: row["role"] for row in payload["rows"]}["leaf-01"],
                         "leaf")

    def told(self, devices_yaml):
        return {row["device_name"]: (row["ip_address"], row["status"], row["model"])
                for row in self.payload(devices_yaml)["rows"]}

    def test_a_moved_device_waits_for_the_next_collection_and_the_others_do_not(self):
        self.assertEqual(self.told('devices:\n  10.0.0.9: "leaf-01"\n  10.0.0.2: "leaf-02"\n'),
                         {"leaf-01": ("10.0.0.9", "NO-INFO", "No-Info"), "leaf-02": ("10.0.0.2", "OK", "MSN3700")})

    def test_one_switch_more_does_not_empty_the_page(self):
        self.assertEqual(self.told('devices:\n  10.0.0.1: "leaf-01"\n  10.0.0.2: "leaf-02"\n  10.0.0.3: "leaf-03 @leaf"\n'),
                         {"leaf-01": ("10.0.0.1", "OK", "MSN3700"), "leaf-02": ("10.0.0.2", "OK", "MSN3700"),
                          "leaf-03": ("10.0.0.3", "NO-INFO", "No-Info")})
        self.assertEqual(self.told('devices:\n  10.0.0.2: "leaf-02"\n'), {"leaf-02": ("10.0.0.2", "OK", "MSN3700")})
        with self.assertRaisesRegex(self.api.AssetReportError, "other devices"):
            self.payload('devices:\n  10.0.0.3: "leaf-03"\n')

    def test_a_dns_name_is_not_another_address(self):
        """The report has the address behind it, so every save emptied the page."""
        payload = self.payload('devices:\n  leaf-01.example.com: "leaf-01"\n'
                               '  10.0.0.2: "leaf-02"\n')
        self.assertEqual(payload["total"], 2)

    def test_a_list_saved_under_a_clock_that_was_ahead_is_not_newer(self):
        payload = self.payload('devices:\n  10.0.0.9: "leaf-01"\n'
                               '  10.0.0.2: "leaf-02"\n', saved=3 * 3600)
        self.assertEqual(payload["total"], 2)

    def test_every_time_comes_with_its_instant(self):
        # The text is this host's wall clock without a zone. One offset for
        # the whole page put a summer Last Seen an hour off in a winter report.
        import calendar
        original = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        try:
            created = time.time() - 300
            with tempfile.TemporaryDirectory() as tmp:
                assets, devices = Path(tmp) / "assets.ini", Path(tmp) / "devices.yaml"
                assets.write_text(
                    "Created on %s\n\n"
                    "DEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME STATUS LAST-SEEN\n"
                    "leaf-01 10.0.0.1 aa:bb:cc:dd:ee:01 MT1 MSN3700 5.9.2 1_day OK 2026-07-01_08:00:00\n"
                    "leaf-02 10.0.0.2 aa:bb:cc:dd:ee:02 MT2 MSN3700 5.9.2 1_day OK 2026-01-15_08:00\n"
                    "leaf-03 10.0.0.3 aa:bb:cc:dd:ee:03 MT3 MSN3700 5.9.2 - NO-INFO Never\n"
                    % time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(created)),
                    encoding="utf-8")
                os.utime(assets, (created, created))
                devices.write_text('devices:\n  10.0.0.1: "leaf-01"\n  10.0.0.2: "leaf-02"\n'
                                   '  10.0.0.3: "leaf-03"\n', encoding="utf-8")
                os.utime(devices, (created - 60, created - 60))
                payload = self.api.load_assets_payload(assets, devices)
        finally:
            if original is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = original
            time.tzset()
        rows = {row["device_name"]: row for row in payload["rows"]}
        # 08:00 EDT (summer) is 12:00 UTC; 08:00 EST (winter) is 13:00 UTC.
        self.assertEqual(rows["leaf-01"]["last_seen_epoch"],
                         calendar.timegm((2026, 7, 1, 12, 0, 0)))
        self.assertEqual(rows["leaf-02"]["last_seen_epoch"],
                         calendar.timegm((2026, 1, 15, 13, 0, 0)))
        self.assertIsNone(rows["leaf-03"]["last_seen_epoch"])
        self.assertEqual(rows["leaf-01"]["last_seen"], "2026-07-01 08:00:00")
        self.assertAlmostEqual(payload["created_epoch"], created, delta=1.5)


class ConsoleLoginUserTests(unittest.TestCase):
    """nfa/console-pty.py: which account the console logs in with."""

    def targets(self, inventory, devices):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "ansible" / "inventory").mkdir(parents=True)
            (folder / "ansible" / "inventory" / "inventory.ini").write_text(inventory)
            (folder / "devices.yaml").write_text(devices)
            conf = folder / "nfa.conf"
            conf.write_text("NFA_DIR=%s\nNFA_USER=nfa\nANSIBLE_DIR=%s\n" % (folder, folder / "ansible"))
            with mock.patch.dict(os.environ, NFA_CONF=str(conf), NFA_SESSIONS_DIR=str(folder)):
                spec = importlib.util.spec_from_file_location(
                    "pass2_console_pty", ROOT / "nfa" / "console-pty.py")
                module = importlib.util.module_from_spec(spec)
                with mock.patch.dict(sys.modules, {spec.name: module}):
                    spec.loader.exec_module(module)
                    return {name: (module.resolve_target(name)[1] or [None])[-1]
                            for name in ("leaf1", "leaf2", "leaf3", "leaf4")}

    def test_an_inventory_row_without_a_user_takes_the_devices_yaml_user(self):
        targets = self.targets(
            "[leaf]\n"
            "leaf1 ansible_host=192.0.2.11\n"
            "leaf2 ansible_host=192.0.2.12 ansible_user=ops\n"
            "leaf3 ansible_host=192.0.2.13\n",
            "defaults:\n  username: netadmin\n"
            "devices:\n"
            "  192.0.2.1:\n    hostname: leaf1\n    username: admin\n"
            "  192.0.2.2:\n    hostname: leaf2\n    username: admin\n"
            "  192.0.2.4: leaf4\n")
        # The collector's account for the host, at the inventory's address.
        self.assertEqual(targets["leaf1"], "admin@192.0.2.11")
        # An explicit ansible_user still wins.
        self.assertEqual(targets["leaf2"], "ops@192.0.2.12")
        # Not in devices.yaml at all: its default account, not a fixed "cumulus".
        self.assertEqual(targets["leaf3"], "netadmin@192.0.2.13")
        self.assertEqual(targets["leaf4"], "netadmin@192.0.2.4")


class SmallPageFixTests(unittest.TestCase):
    def test_inventory_summary_counts_are_escaped(self):
        page = (ROOT / "html/inventory.html").read_text(encoding="utf-8")
        body = page[page.index("function summaryChips(kind, sum) {"):
                    page.index("function renderVersions(kind, versions) {")]
        self.assertIn("const n = value => escHtml(value || 0);", body)
        # Every count goes through n(); none is concatenated as it came.
        self.assertNotRegex(body, r"\+ \(?sum\.")

    def test_provision_bulk_import_takes_an_upper_case_mac(self):
        page = (ROOT / "html/provision.html").read_text(encoding="utf-8")
        self.assertIn("const isMAC = v => /^([0-9a-fx]{2}:){5}[0-9a-fx]{2}$/i.test(v);", page)

    def test_a_scanned_unidentified_device_is_not_called_not_scanned(self):
        page = (ROOT / "html/provision.html").read_text(encoding="utf-8")
        self.assertIn("else if (disc) statOther++;", page)
        self.assertIn("if (statOther) parts.push(`Other: ${statOther}`);", page)

    def test_the_rebuild_dialog_counts_what_the_server_writes(self):
        page = (ROOT / "html/provision.html").read_text(encoding="utf-8")
        self.assertIn("const written = allBindings.filter(b => b.hostname && b.ip);", page)
        self.assertNotIn("entries without role (skipped)", page)
        # Exercise the shared renderer used by Rebuild, including its
        # caller-supplied planned state. An unassigned role is still written.
        import yaml
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                sys, "path", [str(ROOT / "nfa"), *sys.path]):
            render = provision_function("render_inventory_devices_yaml",
                                        {"NFA_DIR": directory, "os": os, "json": json, "time": time})
            content, active, planned = render([
                {"hostname": "leaf-a", "ip": "192.0.2.1", "role": ""},
                {"hostname": "leaf-b", "ip": "192.0.2.2", "inv_status": "planned"},
                {"hostname": "", "ip": "192.0.2.3"},
            ], plan_missing_mac=False)
        self.assertEqual((active, planned), (1, 1))
        self.assertIn("# ungrouped", content)
        self.assertEqual(yaml.safe_load(content)["devices"], {"192.0.2.1": "leaf-a"})
        self.assertRegex(content, r"(?m)^#\s+192\.0\.2\.2: leaf-b$")

    def test_a_scan_interval_that_is_not_a_preset_survives_a_save(self):
        page = (ROOT / "html/provision.html").read_text(encoding="utf-8")
        self.assertIn("!Array.from(intervalSelect.options).some(option => option.value === interval)) {", page)
        self.assertIn("intervalSelect.appendChild(custom);", page)

    def test_serial_auto_fill_loads_the_inventory_like_the_tab_does(self):
        page = (ROOT / "html/provision.html").read_text(encoding="utf-8")
        body = page[page.index("async function autoFillFromInventory() {"):]
        body = body[:body.index("// ---- Generated Configs ----")]
        self.assertIn("if (!inventoryLoaded && !(await loadBindings())) {", body)
        self.assertNotIn("apiCall('list-bindings')", body)

    def test_a_failed_command_is_not_printed_twice(self):
        page = (ROOT / "html/commands.html").read_text(encoding="utf-8")
        self.assertIn("if (body && body.includes(err.trim())) return body;", page)

    def test_the_console_keeps_retrying_while_its_service_restarts(self):
        page = (ROOT / "html/console.html").read_text(encoding="utf-8")
        # Two calls (no answer, a non-JSON answer) and the definition.
        self.assertEqual(page.count("retryOrShowReconnect(sess, "), 3)
        self.assertIn("if ((sess.reconnectAttempts || 0) > 0) scheduleReconnect(sess, detail);", page)
        # A manual Reconnect starts from zero, so it cannot loop on its own.
        self.assertIn("sess.reconnectAttempts = 0;\n                if (sess.reconnectTimer)", page)


class ProvisionBindingMacTests(unittest.TestCase):
    def test_a_binding_without_a_mac_is_unknown_not_a_mismatch(self):
        # '-' was compared with the discovered MAC: the Mismatch card grew
        # with every MAC-less row and Re-deploy was blocked for them.
        self.assertIn("if known_mac in ('', '-'):", PROVISION_API)
        self.assertIn("if alive and disc_mac and known_mac:\n"
                      "                mac_status = 'match' if disc_mac == known_mac else 'mismatch'",
                      PROVISION_API)
        self.assertNotIn("mac_status = 'match' if disc_mac == binding_mac", PROVISION_API)


class DashboardAdminShortcutTests(unittest.TestCase):
    def test_the_card_style_does_not_show_an_admin_shortcut_to_an_operator(self):
        # .summary-card sets display too and stands further down, so with one
        # class each the operator saw Setup and Provision and got a 403.
        page = (ROOT / "html/start.html").read_text(encoding="utf-8")
        style = re.sub(r"(?s)/\*.*?\*/", "", page[page.index("<style>") + 7:page.index("</style>")])

        def shown(body, card):
            winner = ((-1, -1), 0, "block")
            for order, (selectors, rules) in enumerate(re.findall(r"([^{}]+)\{([^{}]*)\}", style)):
                display = re.search(r"(?:^|[;\s])display:\s*([a-z-]+)", rules)
                for selector in selectors.split(","):
                    parts = selector.split()
                    if not display or not parts or re.search(r"[:#>\[@]", selector):
                        continue
                    classes = parts[-1].split(".")
                    if classes[0] or not set(classes[1:]) <= card:
                        continue
                    above = [part.split(".") for part in parts[:-1]]
                    if any(part[0] != "body" or not set(part[1:]) <= body for part in above):
                        continue
                    weight = (selector.count("."), sum(1 for part in above if part[0]))
                    winner = max(winner, (weight, order, display.group(1)))
            return winner[2]

        self.assertEqual(shown(set(), {"summary-card"}), "block")
        self.assertEqual(shown(set(), {"summary-card", "admin-only-tool"}), "none")
        self.assertEqual(shown({"nfa-admin"}, {"summary-card", "admin-only-tool"}), "block")


class DashboardSkippedAnalysisTests(unittest.TestCase):
    def test_a_disabled_pfc_analysis_is_not_printed_as_undefined(self):
        page = (ROOT / "html/start.html").read_text(encoding="utf-8")
        self.assertIn("const pfcOff = pfcData.unavailable || pfcData.skipped;", page)
        self.assertEqual(page.count("'Analysis disabled in Setup'"), 2)
        block = page[page.index("const pfcOff ="):page.index("const pfcOff =") + 3000]
        self.assertNotRegex(block, r"[^.\w]!pfcData\.unavailable &&")


if __name__ == "__main__":
    unittest.main()
