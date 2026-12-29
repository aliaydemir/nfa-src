#!/usr/bin/env python3
"""An update that is cut off puts the previous installation back.

Bash hands an EXIT trap the status of the last command when a signal ends the
script, mostly 0. The installer took a lost SSH connection, Ctrl-C or a stopped
unit for a finished update: it deleted the previous installation and left half
of the new one, without the devices, the settings and the reports.

Runs the traps and the exit handler of install.sh in a terminal of their own.
Only what they call is a stand-in that writes down what was asked of it.
"""

from __future__ import annotations

import fcntl
import os
import pty
from pathlib import Path
import signal
import subprocess
import tempfile
import termios
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
START = "    trap 'nfa_install_exit_handler $?' EXIT\n"
TRAPS = START + INSTALL.split(START, 1)[1].split("    if ! write_update_recovery_marker preserving", 1)[0]

SCRIPT = r"""
export NFA_INSTALL_LIB_ONLY=true
source "$INSTALL_SH"
NFA_TEST_NO_SUDO=true
setsid() { return 1; }
rollback_failed_update() {
    echo "rollback begins" >> log
    # What a rollback says must not end it when nobody can read it any more.
    for step in 1 2 3; do echo "step $step"; echo "step $step" >&2; sleep 0.1; done
    echo "rollback is complete" >> log
    UPDATE_ROLLBACK_CORE_RESTORED=true UPDATE_ROLLBACK_RESTORED_VERSION=0.1.0
}
commit_update_rollback() { echo "THE PREVIOUS INSTALLATION IS DELETED" >> log; }
restore_preserved_runtime_data() { echo "reports are back"; }
restore_update_web() { echo "web UI is back" | tee -a log > /dev/null; }
clear_update_recovery_marker() { :; }
UPDATE_ROLLBACK_ACTIVE=true UPDATE_ROLLBACK_DIR=$PWD/previous
[[ -z "${SNAPSHOT_IS_BEING_MADE:-}" ]] || UPDATE_ROLLBACK_ACTIVE=false
""" + TRAPS + r"""
echo "copying"
for i in $(seq 200); do sleep 0.05; [[ "$1" != pipe ]] || echo "file $i"; done
"""
ROLLED_BACK = ["rollback begins", "rollback is complete", "web UI is back"]


def own_signals():
    # A run that was started in the background ignores Ctrl-C, and so would
    # the script: what is ignored at the start of a shell cannot be trapped.
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGPIPE, signal.SIGTERM):
        signal.signal(number, signal.SIG_DFL)


def own_terminal():
    own_signals()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


class UpdateCutOffTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-cut-off-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "tmp").mkdir()
        self.environment = dict(os.environ, INSTALL_SH=str(ROOT / "install.sh"), TMPDIR=str(self.root / "tmp"))

    def finish(self, process):
        try:
            status = process.wait(timeout=20)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
        # Said after the rollback, where the terminal or the pipe is gone.
        said = "".join(path.read_text() for path in (self.root / "tmp").glob("nfa-update-cut-off.*"))
        return status, (self.root / "log").read_text().splitlines(), said

    def in_a_terminal(self, cut):
        master, slave = os.openpty()
        process = subprocess.Popen(
            ["bash", "-c", SCRIPT, "install.sh"], cwd=self.root, env=self.environment, start_new_session=True,
            stdin=slave, stdout=slave, stderr=slave, preexec_fn=own_terminal)
        os.close(slave)
        seen = b""
        while b"copying" not in seen:
            seen += os.read(master, 1024)
        time.sleep(0.1)
        cut(process, master)
        return self.finish(process)

    def test_a_lost_connection(self):
        status, log, said = self.in_a_terminal(lambda process, master: os.close(master))
        self.assertEqual((status, log), (129, ROLLED_BACK))
        self.assertIn("step 3", said)
        self.assertIn("active runtime remains 0.1.0", said)

    def test_a_connection_lost_while_the_snapshot_is_made(self):
        # The previous installation is still in its place: nothing to put back.
        (self.root / "previous").mkdir()
        self.environment["SNAPSHOT_IS_BEING_MADE"] = "1"
        status, log, _said = self.in_a_terminal(lambda process, master: os.close(master))
        self.assertEqual((status, log), (129, ["web UI is back"]))
        self.assertFalse((self.root / "previous").exists())

    def test_a_signal_in_the_trap_of_a_step_that_failed(self):
        # The handler has not begun yet, and an "exit" of the signal would end
        # the EXIT trap: half of the new version, and no web UI.
        begin = "    trap 'nfa_install_exit_handler $?' EXIT\n"
        for number in ("HUP", "TERM"):
            with self.subTest(signal=number):
                (self.root / "log").unlink(missing_ok=True)
                script = SCRIPT.replace(begin, f"    trap 'kill -{number} $$; nfa_install_exit_handler $?' EXIT\n")
                self.assertNotEqual(script, SCRIPT)
                script = script.split('echo "copying"')[0] + "false\n"
                subprocess.run(["bash", "-c", script, "install.sh"], cwd=self.root, env=self.environment,
                               capture_output=True, timeout=20, preexec_fn=own_signals)
                self.assertEqual((self.root / "log").read_text().splitlines(), ROLLED_BACK)

    def test_a_signal_while_nginx_is_being_stopped(self):
        script = r"""
            export NFA_INSTALL_LIB_ONLY=true
            source "$INSTALL_SH"
            NFA_TEST_NO_SUDO=true INSTALL_MODE=update
            setsid() { return 1; }
            nginx() { :; }
            systemctl() {
                [[ "$1" != is-active ]] || return 0
                echo "$*" >> log
                [[ "$1" != stop ]] || { kill -TERM $$; sleep 0.2; }
            }
            """ + TRAPS + "quiesce_update_web"
        result = subprocess.run(["bash", "-c", script, "install.sh"], cwd=self.root, env=self.environment,
                                capture_output=True, text=True, timeout=20, preexec_fn=own_signals)
        self.assertEqual(result.returncode, 143, result.stderr)
        self.assertEqual((self.root / "log").read_text().splitlines(), ["stop nginx", "start nginx"])

    def test_ctrl_c_and_again_during_the_rollback(self):
        def cut(process, master):
            for _ in range(4):
                os.write(master, b"\x03")
                time.sleep(0.12)
        status, log, _said = self.in_a_terminal(cut)
        self.assertEqual((status, log), (130, ROLLED_BACK))

    def test_a_stopped_unit(self):
        status, log, _said = self.in_a_terminal(lambda process, master: os.killpg(process.pid, signal.SIGTERM))
        self.assertEqual((status, log), (143, ROLLED_BACK))

    def test_a_closed_pipe(self):
        # ssh server './install.sh -y' has no terminal: nothing is signalled.
        process = subprocess.Popen(["bash", "-c", SCRIPT, "install.sh", "pipe"], cwd=self.root, env=self.environment,
                                   start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   preexec_fn=own_signals)
        while process.stdout.readline() != b"copying\n":
            self.assertIsNone(process.poll())
        process.stdout.close()
        status, log, said = self.finish(process)
        self.assertEqual((status, log), (141, ROLLED_BACK))
        self.assertIn("step 3", said)

    def test_docker_makes_the_folder_again_during_the_rollback(self):
        # A container of the telemetry stack starts all the time.
        script = r"""
            export NFA_INSTALL_LIB_ONLY=true
            source "$INSTALL_SH"
            NFA_TEST_NO_SUDO=true NFA_INSTALL_DIR=$PWD/nfa UPDATE_ROLLBACK_DIR=$PWD/previous
            mkdir -p previous/install/telemetry/config nfa; echo mine > previous/install/devices.yaml
            touch previous/install/telemetry/config/otel-config.yaml
            for i in $(seq 400); do echo > nfa/$i; done
            while :; do mkdir -p nfa/telemetry/config/otel-config.yaml || true; done 2> /dev/null &
            status=0; put_installation_back || status=$?; kill $!; echo $status
            cd nfa; find . -type f; find . -name 'otel*' -type d"""
        result = subprocess.run(["bash", "-c", script, "install.sh"], cwd=self.root, env=self.environment,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(sorted(result.stdout.split()), ["./devices.yaml", "./telemetry/config/otel-config.yaml", "0"], result.stderr)

    def test_a_signal_while_a_command_writes_nowhere(self):
        # "sudo" is a function of the installer: what it is called with holds for the trap, too.
        script = SCRIPT.split('echo "copying"')[0] + 'quiet() { kill -TERM $$; sleep 0.1; }\nquiet > /dev/null 2>&1\n'
        result = subprocess.run(["bash", "-c", script, "install.sh"], cwd=self.root, env=self.environment,
                                capture_output=True, text=True, timeout=20, preexec_fn=own_signals)
        self.assertEqual((result.returncode, (self.root / "log").read_text().splitlines()), (143, ROLLED_BACK))
        self.assertIn("step 3", result.stdout)
        self.assertIn("active runtime remains 0.1.0", result.stderr)

    def test_the_daemon_does_not_hold_the_output(self):
        # "ssh server ./install.sh -y" ends when nobody has its output open any
        # more. nfa-trigger, started again after the rollback, never ends.
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "nfa-trigger").write_text("#!/bin/bash\ntouch started\nsleep 8\n")
        (tools / "sudo").write_text('#!/bin/bash\n[[ "$1" != -u ]] || { readlink /proc/$$/fd/0 > input; shift 2; }\ntouch asked\nexec "$@"\n')
        for tool in tools.iterdir():
            tool.chmod(0o755)
        installer = self.root / "install.sh"
        installer.write_text(INSTALL.replace("/usr/local/bin/nfa-trigger", str(tools / "nfa-trigger")), encoding="utf-8")
        script = SCRIPT.split('echo "copying"')[0] + r"""
            PATH=$PWD/tools:$PATH       # in front of the folders install.sh puts first
            unset -f setsid
            sudo() { setsid -w sudo "$@"; }
            _UPDATE_PROCESSES_STOPPED=true
            quiet() { kill -TERM $$; sleep 0.1; }
            quiet > /dev/null 2>&1"""
        began = time.monotonic()
        terminal, end = pty.openpty()
        self.addCleanup(os.close, terminal)
        self.addCleanup(os.close, end)
        result = subprocess.run(
            ["bash", "-c", script, "install.sh"], cwd=self.root, capture_output=True, stdin=end, text=True, timeout=20, preexec_fn=own_signals,
            env=dict(self.environment, INSTALL_SH=str(installer)))
        took = time.monotonic() - began
        self.assertIn("active runtime remains 0.1.0", result.stderr)
        self.assertLess(took, 6)
        for _ in range(40):
            if (self.root / "started").exists():
                break
            time.sleep(0.05)
        self.assertTrue((self.root / "started").exists())
        self.assertTrue((self.root / "asked").exists())
        self.assertEqual((self.root / "input").read_text().strip(), "/dev/null")  # nor the terminal it was typed in

    def test_the_only_copy_survives_a_program_that_is_killed_after_its_rename(self):
        script = r"""
            export NFA_INSTALL_LIB_ONLY=true
            source "$INSTALL_SH"
            NFA_INSTALL_DIR=$PWD/home/nfa ADMIN_UPDATE=false
            root_run() {
                local status=0
                "$@" || status=$?
                [[ "$1" != python3 ]] || status=137
                [[ "$1" != python3 || -n "$again" ]] || { mkdir home/nfa; again=1; }    # Docker made it again
                return $status
            }
            snapshot_update_file() { :; }; snapshot_managed_tree() { :; }; write_update_recovery_marker() { :; }
            mkdir -p home/nfa; echo mine > home/nfa/devices.yaml
            status=0; prepare_update_rollback || status=$?
            echo "$status $UPDATE_ROLLBACK_ACTIVE $(cat "$UPDATE_ROLLBACK_DIR/install/devices.yaml")"
            status=0; put_installation_back || status=$?
            echo "$status $(cat home/nfa/devices.yaml)"
            """
        result = subprocess.run(["bash", "-c", script, "install.sh"], cwd=self.root, env=self.environment,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.stdout.splitlines(), ["1 true mine", "0 mine"], result.stderr)

    @unittest.skipUnless(os.path.isdir("/dev/shm") and os.stat("/dev/shm").st_dev != os.stat(tempfile.gettempdir()).st_dev,
                         "needs a second file system")
    def test_an_installation_on_another_file_system(self):
        # Moving is copying and deleting there, and Docker makes a folder in it before the deletion has ended.
        script = r"""
            export NFA_INSTALL_LIB_ONLY=true
            source "$INSTALL_SH"
            NFA_TEST_NO_SUDO=true NFA_INSTALL_DIR=$1/nfa UPDATE_ROLLBACK_DIR=$2
            cp() { command cp "$@" && [ "$DISK" != full ]; }
            rm() { command rm "$@"; mkdir -p "$NFA_INSTALL_DIR/telemetry/config/otel-config.yaml"; return 1; }
            mkdir "$1/nfa" "$2"; echo mine > "$1/nfa/devices.yaml"
            status=0; move_installation_aside || status=$?
            echo $status
            for file in "$2/install/devices.yaml" "$1/nfa/devices.yaml"; do cat "$file" 2> /dev/null || echo none; done"""
        for disk, wanted in (("large", ["0", "mine", "none"]), ("full", ["1", "none", "mine"])):
            with self.subTest(disk=disk), tempfile.TemporaryDirectory(dir="/dev/shm", prefix="nfa-cut-off-") as other:
                result = subprocess.run(["bash", "-c", script, "install.sh", other, str(self.root / disk)], cwd=self.root,
                                        env=dict(self.environment, DISK=disk), capture_output=True, text=True, timeout=20)
                self.assertEqual(result.stdout.split(), wanted, result.stderr)

    def test_a_mounted_folder_is_refused_before_anything_is_touched(self):
        script = r'''
            export NFA_INSTALL_LIB_ONLY=true
            source "$INSTALL_SH"
            mountpoint() { [[ "${*: -1}" == "$MOUNTED" || "${*: -1}" == nfa/alert-states ]]; }
            mkdir -p nfa/{monitor-results,lldp-results} disk; ln -s ../disk nfa/alert-states    # mountpoint follows links
            status=0; refuse_mount_points nfa || status=$?; echo $status'''
        for mounted, refused in (("", 0), ("nfa/monitor-results", 1), ("nfa", 1), ("nfa/kept", 0)):
            with self.subTest(mounted=mounted), tempfile.TemporaryDirectory() as folder:
                result = subprocess.run(["bash", "-c", script, "install.sh"], cwd=folder,
                                        env=dict(self.environment, MOUNTED=mounted), capture_output=True, text=True, timeout=20)
                self.assertEqual(result.stdout, f"{refused}\n", result.stderr)
                target = "/srv/disk/nfa" if mounted == "nfa" else "/srv/disk"     # a link to the mount point is refused again
                self.assertEqual(result.stderr.count(f"rmdir {mounted} && ln -s {target} {mounted}\n"), refused, result.stderr)
        # The units are looked at before anything is stopped.
        self.assertLess(INSTALL.index('|| refuse_mount_points "$NFA_INSTALL_DIR" || exit 1'),
                        INSTALL.index("Preflighting retained-import recovery units"))

    def test_after_the_update_all_is_as_usual_again(self):
        end = INSTALL[INSTALL.index("    if ! nfa_install_exit_handler 0 return; then\n"):]
        end = end[:end.index("\nfi\n")]
        script = SCRIPT.split("echo \"copying\"")[0] + 'sudo() { setsid -w sudo "$@"; }\nkept=$_UPDATE_STDOUT\n' + end + \
            '\ntrap -p; [[ ! -e /proc/$$/fd/$kept ]] || echo "a child that lives on holds the output"; type -t sudo; tail -1 log'
        result = subprocess.run(["bash", "-c", script, "install.sh"], cwd=self.root, env=self.environment,
                                capture_output=True, text=True, timeout=20, preexec_fn=own_signals)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout.splitlines()[-2:], ["file", "THE PREVIOUS INSTALLATION IS DELETED"])
        self.assertNotIn("trap --", result.stdout)
        self.assertNotIn("holds the output", result.stdout)

    def test_sudo_runs_without_a_terminal_where_it_needs_no_password(self):
        # In the moment it sets up a terminal of its own, a lost one can make
        # it wait for ever, and the rollback with it.
        block = TRAPS[TRAPS.index("    if setsid -w sudo -n true"):]
        warned = "  [!] sudo asks for a password here: keep this terminal open until the update has ended.\n" \
                 "      If it is lost, start ./install.sh again: it brings the previous version back first.\n" if os.getuid() else ""
        for allowed, expected in ((0, "setsid -w sudo ls -l"), (1, warned + "sudo ls -l")):
            with self.subTest(allowed=allowed):
                script = (f'setsid() {{ [[ "$*" != "-w sudo -n true" ]] || return {allowed}; echo "setsid $*"; }}\n'
                          'sudo() { echo "sudo $*"; }\n' + block + "sudo ls -l")
                result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=10)
                self.assertEqual(result.stdout, expected + "\n")


if __name__ == "__main__":
    unittest.main()
