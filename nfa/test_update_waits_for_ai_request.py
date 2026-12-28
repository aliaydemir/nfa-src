#!/usr/bin/env python3
"""A native update waits for a running AI analysis while the web UI is up.

The installer stops nginx and then waits until every web request has ended.
An AI analysis is one of them: it starts by itself every hour and takes
minutes, and an update that met one kept all pages down until the provider had
answered. The installer now waits for it before it stops anything. The drain
after the stop stays as it was, for whatever starts in between.

While the web UI is up, an administrator can start a deploy and save settings
or a ZTP script. The installer had read the settings at its start and published
those: a Cable Check that had just been switched off was on again. It reads
them again, and copies the files, when the web UI has stopped.
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
WAITING = "  Waiting for a running AI analysis or answer to finish..."
WAITING_FOR_DEPLOY = "  Waiting for a running deploy, diff, generate or device upgrade to finish..."
PAUSED = ["systemctl stop nginx", "  Web requests paused for update"]

# pgrep answers from one line of the file "looks" at each look for ai-api.sh,
# the last line for good. A sleep lets the clock of the installer go on.
PRELUDE = r"""
export NFA_INSTALL_LIB_ONLY=true
source "$INSTALL_SH"
NFA_TEST_NO_SUDO=true
INSTALL_MODE=update
ADMIN_UPDATE=false
nginx() { :; }
systemctl() { [[ "$1" == is-active ]] || echo "systemctl $*"; }
ps() { [[ "$4" == args= ]] && echo "bash $WEB_ROOT/ai-api.sh" || echo 1; }
pgrep() {
    local pids rest
    [[ "${!#}" == "$WEB_ROOT/ai-api.sh" && -s looks ]] || return 1
    { IFS= read -r pids; rest=$(cat); } < looks
    [[ -z "$rest" ]] || printf '%s\n' "$rest" > looks
    [[ "$pids" != none ]] && printf '%s\n' $pids
}
sleep() { echo "sleep $1"; SECONDS=$((SECONDS + $1)); }
"""


class InstallerCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-ai-request-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "html").mkdir()

    def run_install(self, body, *looks, stderr="", **env):
        (self.root / "looks").write_text("".join(look + "\n" for look in looks))
        result = subprocess.run(
            ["bash", "-c", PRELUDE + body], cwd=self.root, text=True, capture_output=True, timeout=30,
            env=dict(os.environ, INSTALL_SH=str(ROOT / "install.sh"), WEB_ROOT=str(self.root / "html"),
                     NFA_INSTALL_DIR=str(self.root / "nfa"), NFA_PROC_ROOT=str(self.root / "proc"), **env))
        self.assertEqual(result.stderr, stderr)
        return result.stdout.splitlines()

    def stop_block(self):
        """What the update does from its first wait until the web requests are drained."""
        start = INSTALL.index("    # Wait while the web UI is still up")
        end = "    quiesce_update_web || exit 1\n"
        return "set -e\n" + INSTALL[start:INSTALL.index(end, start) + len(end)]


class UpdateWaitsForAiRequestTests(InstallerCase):
    def test_nginx_is_stopped_when_the_analysis_has_ended(self):
        self.assertEqual(self.run_install(self.stop_block(), "4101", "4101", "none"),
                         [WAITING, "sleep 2", "sleep 2", *PAUSED])

    def test_an_analysis_that_starts_after_the_wait_is_still_drained(self):
        self.assertEqual(self.run_install(self.stop_block(), "none", "4101", "none"), [*PAUSED, "sleep 1"])

    def test_requests_that_start_during_the_wait_do_not_prolong_it(self):
        lines = self.run_install("wait_for_ai_requests", "4101 4102", "4102 4103", "4103 4104")
        self.assertEqual(lines, [WAITING, "sleep 2", "sleep 2"])

    def test_nothing_running_is_no_wait(self):
        self.assertEqual(self.run_install("wait_for_ai_requests", "none"), [])

    def test_one_that_does_not_end_is_left_to_the_drain(self):
        # 6, not 5: a real second that passes meanwhile must not cost a round.
        lines = self.run_install("wait_for_ai_requests; echo STATUS=$?", "4101", NFA_UPDATE_LOCK_TIMEOUT="6")
        self.assertEqual(lines, [WAITING, "sleep 2", "sleep 2", "sleep 2", "STATUS=0"])

    def test_a_deploy_started_during_the_wait_is_waited_for_with_the_web_ui_up(self):
        (self.root / "html/.locks").mkdir()
        (self.root / "html/.locks/fabric-api.lock").touch()
        # The deploy begins in the first sleep and ends in the second one.
        lines = self.run_install("""
            flock() { [[ ! -e deploy ]] || return 75; }
            sleep() { echo "sleep $1"; if [[ -e deploy ]]; then rm deploy; else touch deploy; fi; }
            """ + self.stop_block(), "4101", "none")
        self.assertEqual(lines, [WAITING, "sleep 2", WAITING_FOR_DEPLOY, "sleep 2", *PAUSED])

    def test_the_launcher_of_the_installer_is_not_waited_for(self):
        lines = self.run_install("""
            ps() {
                case "$4 $2" in
                    args=*) echo "bash -c $WEB_ROOT/ai-api.sh; ./install.sh -y" ;;
                    "ppid= $PPID") echo 4101 ;;
                    *) echo 1 ;;
                esac
            }
            running_web_requests ai-api.sh || echo none""", "4101 4102", "4101")
        self.assertEqual(lines, ["4102"])

    def test_only_requests_of_this_installation_are_waited_for(self):
        # 4102 is one of a container on the same host. www-data's processes,
        # such as 4103, are not readable for the install account: they count.
        lines = self.run_install("""
            for entry in $$:host 4101:host 4102:container; do
                mkdir -p "$NFA_PROC_ROOT/${entry%:*}/ns"
                ln -s "pid:[${entry#*:}]" "$NFA_PROC_ROOT/${entry%:*}/ns/pid"
            done
            running_web_requests ai-api.sh""", "4101 4102 4103")
        self.assertEqual(lines, ["4101", "4103"])


class SettingsSavedDuringTheWaitTests(InstallerCase):
    LOAD = 'NFA_CONFIG_FILE=$PWD/nfa.conf\nload_nfa_config "$NFA_CONFIG_FILE"\nWEB_ROOT=/srv/web\n'
    SHOW = """
        echo "status $status"
        for key in NFA_USER WEB_ROOT CABLE_CHECK NFA_CRON AI_MODEL AI_SEARCH_MODEL SKIP_L1; do
            echo "$key=${!key-(not set)} ${NFA_CONFIG_LOADED_KEYS[$key]:-}"
        done"""

    def reload(self, after, stderr=""):
        (self.root / "nfa.conf").write_text(
            'NFA_USER=nfa\nWEB_ROOT=/srv/web/\nCABLE_CHECK=true\nNFA_CRON="*/10 * * * *"\n'
            "AI_MODEL=old-model\nAI_SEARCH_MODEL=old-search\n")
        change = "rm nfa.conf\n" if after is None else "cp nfa.conf.saved nfa.conf\n"
        (self.root / "nfa.conf.saved").write_text(after or "")
        return self.run_install(self.LOAD + change + "status=0; reload_update_config || status=$?" + self.SHOW, stderr=stderr)

    def test_the_settings_of_the_file_replace_the_ones_read_at_the_start(self):
        lines = self.reload('NFA_USER=somebody\nWEB_ROOT=/elsewhere\nCABLE_CHECK=false\nNFA_CRON="*/30 * * * *"\n'
                            "AI_MODEL=new-model\nSKIP_L1=true\n")
        self.assertEqual(lines, [
            "status 0",
            # Where the installation is was checked at the start.
            "NFA_USER=nfa 1", "WEB_ROOT=/srv/web 1",
            "CABLE_CHECK=false 1", "NFA_CRON=*/30 * * * * 1", "AI_MODEL=new-model 1",
            "AI_SEARCH_MODEL=(not set) ", "SKIP_L1=true 1"])

    def test_a_file_that_cannot_be_used_stops_the_update(self):
        for after in (None, "", 'NFA_USER=nfa\nNFA_CRON="every now and then"\n'):
            with self.subTest(after=after):
                message = (f"[!] The settings could not be read again: {self.root}/nfa.conf; "
                           "update was not started\n")
                lines = self.reload(after, stderr=message)
                # What the exit handler needs is still there.
                self.assertEqual(lines[:3], ["status 1", "NFA_USER=nfa " + ("1" if after else ""), "WEB_ROOT=/srv/web "])

    def test_an_installation_without_a_configuration_has_nothing_to_read_again(self):
        self.assertEqual(self.run_install(
            "NFA_CONFIG_FILE=$PWD/none; load_nfa_config \"$NFA_CONFIG_FILE\"; CABLE_CHECK=true; reload_update_config; echo $? $CABLE_CHECK"),
            ["0 true"])

    def test_a_lock_that_nobody_releases_does_not_keep_the_web_ui_down(self):
        (self.root / "nfa.conf").write_text("NFA_USER=nfa\n")
        with open(self.root / "nfa.conf.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for limit, waited in (("1", "1"), ("none", "600"), ("0", "600"), ("", "600")):
                with self.subTest(limit=limit):
                    lines = self.run_install("""
                        flock() { echo "flock $*"; [[ "$3" == 600 ]] || command flock "$@"; }
                        status=0; load_nfa_config $PWD/nfa.conf || status=$?; echo "status $status" """, NFA_UPDATE_LOCK_TIMEOUT=limit)
                    self.assertRegex(lines[0], rf"^flock -s -w {waited} \d+$")
                    self.assertEqual(lines[-1], "status 1" if limit == "1" else "status 0")

    def test_every_setting_that_nfa_reads_is_read_by_an_update(self):
        known = runpy.run_path(str(ROOT / "bin/nfa-config"))["ALLOWED_KEYS"]
        (self.root / "nfa.conf").write_text("".join(f"{key}=1\n" for key in sorted(known)))
        lines = self.run_install('load_nfa_config $PWD/nfa.conf; printf "%s\\n" "${!NFA_CONFIG_LOADED_KEYS[@]}"')
        self.assertEqual(sorted(lines), sorted(known))

    def test_an_update_keeps_the_report_window(self):
        self.assertIn('    _SAVE_MONITOR_DATA_MAX_AGE_MINUTES="${MONITOR_DATA_MAX_AGE_MINUTES:-}"\n', INSTALL)
        write = INSTALL[INSTALL.index("    # Preserve the report window."):INSTALL.index("    # Preserve the Cable Check switch")]
        for saved, written in (("90", ["MONITOR_DATA_MAX_AGE_MINUTES=90"]), ("45.5", ["MONITOR_DATA_MAX_AGE_MINUTES=45.5"]),
                               ("", []), ("$(id)", []), ("90\nPATH=/tmp", [])):
            with self.subTest(saved=saved):
                self.assertEqual(self.run_install("_nfa_conf_render=$PWD/new; : > new\n" + write + "cat new",
                                                  _SAVE_MONITOR_DATA_MAX_AGE_MINUTES=saved), written)

    def test_what_the_web_ui_writes_is_taken_when_it_has_stopped(self):
        stop = INSTALL.index("    quiesce_update_web || exit 1\n")
        again = INSTALL.index('    [[ "$ADMIN_UPDATE" == true ]] || reload_update_config || exit 1\n', stop)
        self.assertLess(again, INSTALL.index("acquire_update_config_lock || exit 1", stop))
        swap = INSTALL.index("    prepare_update_rollback || {", again)
        self.assertLess(again, INSTALL.index('_SAVE_CABLE_CHECK="${CABLE_CHECK:-}"', swap))
        for copy in ('sudo cp -a "$WEB_ROOT/cumulus-ztp.sh" "$_preserved_dir/"',
                     'sudo cp -a "$NFA_INSTALL_DIR/telemetry/config"',
                     'sudo cp -a "$NFA_INSTALL_DIR/.git" "$_preserved_dir/dot-git"',
                     'sudo cp -a "$NFA_INSTALL_DIR/.gitignore" "$_preserved_dir/dot-gitignore"',
                     'sudo cp -a "$NFA_INSTALL_DIR/devices.yaml" "$_preserved_dir/"'):
            with self.subTest(copy=copy):
                self.assertEqual(INSTALL.count(copy), 1)
                self.assertTrue(again < INSTALL.index(copy) < swap)


class RefusedUpdateTests(InstallerCase):
    def leave(self, runtime_restored):
        copies = self.root / "copies"
        copies.mkdir(exist_ok=True)
        (copies / "cumulus-ztp.sh").write_text("password and key of the site")
        self.run_install(f"""
            restore_preserved_runtime_data() {{ return {0 if runtime_restored else 1}; }}
            restore_update_web() {{ :; }}
            clear_update_recovery_marker() {{ :; }}
            _preserved_dir=$PWD/copies
            nfa_install_exit_handler 1 return""", stderr="" if runtime_restored else
            "[!] Web service remains stopped because update recovery is incomplete\n")
        return copies.exists()

    def test_the_copied_settings_do_not_stay_in_tmp(self):
        self.assertFalse(self.leave(runtime_restored=True))

    def test_they_stay_when_the_installation_could_not_be_put_back(self):
        self.assertTrue(self.leave(runtime_restored=False))


if __name__ == "__main__":
    unittest.main()
