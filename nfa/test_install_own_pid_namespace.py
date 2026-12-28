#!/usr/bin/env python3
"""Checks that the native installer stops only processes of its own PID namespace.

A host ran a native NFA and, beside it, an NFA container whose service user
had the uid of the native install user. An update of the native install
stopped running work with

    pkill -f "$NFA_INSTALL_DIR/monitor.sh"
    pkill -f "/usr/local/bin/nfa-trigger"

/usr/local/bin/nfa-trigger is the same path inside the container, pkill on the
host sees the container's processes, and with the same uid it may signal them:
the container lost its trigger daemon until its cron started a new one.

install.sh now asks own_namespace_pgrep, which keeps a match only when its
/proc/<pid>/ns/pid link equals the installer's own, and own_namespace_pkill,
which signals what that prints. Both are sourced from install.sh and run
against a proc tree made of plain symlinks (NFA_PROC_ROOT) and a pgrep
stand-in, so nothing here needs Linux or a second namespace.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALL_PATH = ROOT / "install.sh"
INSTALL = INSTALL_PATH.read_text(encoding="utf-8")
BASH = shutil.which("bash")

HOST_NAMESPACE = "pid:[4026531836]"
CONTAINER_NAMESPACE = "pid:[4026532617]"
TRIGGER = "/usr/local/bin/nfa-trigger"

# The pgrep stand-in answers by pattern and records how it was asked. For the
# trigger it also names this shell, the way a pattern can match the installer.
PRELUDE = r"""
export NFA_INSTALL_LIB_ONLY=true
source "$INSTALL_SH"
pgrep() {
    local pid
    printf '%s\n' "$*" >> "$PGREP_LOG"
    case "${!#}" in
        */monitor.sh) for pid in $MONITOR_PIDS; do echo "$pid"; done ;;
        *) for pid in $TRIGGER_PIDS "$$"; do echo "$pid"; done ;;
    esac
}
namespace_link() {
    mkdir -p "$PROC_FIXTURE/$1/ns" && ln -s "$2" "$PROC_FIXTURE/$1/ns/pid"
}
echo "SELF=$$"
"""


class Fixture:
    def __init__(self, testcase: unittest.TestCase):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-own-namespace-")
        testcase.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.proc = self.root / "proc"
        self.proc.mkdir()
        self.pgrep_log = self.root / "pgrep.log"

    def link(self, pid: int, namespace: str) -> None:
        directory = self.proc / str(pid) / "ns"
        directory.mkdir(parents=True)
        (directory / "pid").symlink_to(namespace)

    def run(self, body: str, *, trigger="", monitor="",
            proc_root: bool = True) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env.pop("NFA_PROC_ROOT", None)
        env.update(
            INSTALL_SH=str(INSTALL_PATH),
            PROC_FIXTURE=str(self.proc),
            PGREP_LOG=str(self.pgrep_log),
            TRIGGER_PIDS=trigger,
            MONITOR_PIDS=monitor,
        )
        if proc_root:
            env["NFA_PROC_ROOT"] = str(self.proc)
        return subprocess.run(
            [BASH, "-c", PRELUDE + body], cwd=self.root, env=env,
            text=True, capture_output=True, timeout=60,
        )


def values(result: subprocess.CompletedProcess, key: str) -> list[str]:
    prefix = key + "="
    return [line[len(prefix):] for line in result.stdout.splitlines()
            if line.startswith(prefix)]


LIST_TRIGGER = f"""
status=0
printed=$(own_namespace_pgrep {TRIGGER}) || status=$?
for pid in $printed; do echo "PID=$pid"; done
echo "STATUS=$status"
"""


class OwnNamespacePgrepTests(unittest.TestCase):
    def setUp(self):
        self.fixture = Fixture(self)
        # 4101 runs beside the installer, 4102 in a container. 4103 has no
        # entry at all, and the link of 4104 cannot be read as a link.
        self.fixture.link(4101, HOST_NAMESPACE)
        self.fixture.link(4102, CONTAINER_NAMESPACE)
        unreadable = self.fixture.proc / "4104" / "ns"
        unreadable.mkdir(parents=True)
        (unreadable / "pid").write_text(HOST_NAMESPACE, encoding="utf-8")

    def test_only_the_match_in_the_installers_namespace_is_printed(self):
        result = self.fixture.run(
            f'namespace_link "$$" "{HOST_NAMESPACE}"\n' + LIST_TRIGGER,
            trigger="4101 4102 4103 4104",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(values(result, "PID"), ["4101"])
        self.assertEqual(values(result, "STATUS"), ["0"])
        self.assertEqual(
            self.fixture.pgrep_log.read_text(encoding="utf-8").splitlines(),
            [f"-f -- {TRIGGER}"],
        )

    def test_matches_in_other_namespaces_alone_are_no_match(self):
        result = self.fixture.run(
            f'namespace_link "$$" "{HOST_NAMESPACE}"\n' + LIST_TRIGGER,
            trigger="4102 4103 4104",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(values(result, "PID"), [])
        self.assertEqual(values(result, "STATUS"), ["1"])

    def test_without_a_link_of_its_own_every_match_is_printed(self):
        result = self.fixture.run(LIST_TRIGGER, trigger="4101 4102 4103 4104")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(values(result, "PID"), ["4101", "4102", "4103", "4104"])
        self.assertEqual(values(result, "STATUS"), ["0"])

    def test_the_installer_itself_is_never_printed(self):
        for own_link in (True, False):
            with self.subTest(own_link=own_link):
                fixture = Fixture(self)
                body = LIST_TRIGGER
                if own_link:
                    body = f'namespace_link "$$" "{HOST_NAMESPACE}"\n' + body
                result = fixture.run(body)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(values(result, "SELF")), 1)
                self.assertEqual(values(result, "PID"), [])
                self.assertEqual(values(result, "STATUS"), ["1"])

    def test_the_proc_root_defaults_to_the_real_one(self):
        self.assertIn('proc_root="${NFA_PROC_ROOT:-/proc}"', INSTALL)
        # A child of this shell shares its namespace on Linux; elsewhere there
        # is no /proc and every match counts. It is printed either way.
        result = self.fixture.run(
            f"""
            sleep 30 &
            child=$!
            pgrep() {{ echo "$child"; }}
            status=0
            printed=$(own_namespace_pgrep {TRIGGER}) || status=$?
            kill "$child"
            echo "CHILD=$child"
            for pid in $printed; do echo "PID=$pid"; done
            echo "STATUS=$status"
            """,
            proc_root=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(values(result, "PID"), values(result, "CHILD"))
        self.assertEqual(values(result, "STATUS"), ["0"])


class OwnNamespacePkillTests(unittest.TestCase):
    def test_only_the_process_in_the_installers_namespace_is_terminated(self):
        fixture = Fixture(self)
        result = fixture.run(
            f"""
            sleep 30 & own=$!
            sleep 30 & container=$!
            sleep 30 & unreadable=$!
            namespace_link "$$" "{HOST_NAMESPACE}"
            namespace_link "$own" "{HOST_NAMESPACE}"
            namespace_link "$container" "{CONTAINER_NAMESPACE}"
            TRIGGER_PIDS="$own $container $unreadable"
            own_namespace_pkill {TRIGGER}
            echo "RETURNED=$?"
            status=0
            wait "$own" || status=$?
            echo "OWN_EXIT=$status"
            for name in container unreadable; do
                if kill -0 "${{!name}}" 2>/dev/null; then
                    echo "ALIVE=$name"
                fi
            done
            kill "$container" "$unreadable"
            echo "INSTALLER=alive"
            """
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(values(result, "RETURNED"), ["0"])
        # 128 + SIGTERM: what pkill sent by default.
        self.assertEqual(values(result, "OWN_EXIT"), ["143"])
        self.assertEqual(values(result, "ALIVE"), ["container", "unreadable"])
        self.assertEqual(values(result, "INSTALLER"), ["alive"])


class InstallerCallSiteTests(unittest.TestCase):
    def test_native_update_preserves_fallback_markers_and_retry_counts(self):
        fixture = Fixture(self)
        old, new = fixture.root / "old", fixture.root / "new"
        old.mkdir()
        new.mkdir()
        for kind in ("monitor", "configs", "transceiver"):
            (old / f".last_{kind}_trigger_check").write_text("1234.5\n")
            if kind != "transceiver":
                (old / f".last_{kind}_trigger_check.retry").write_text("1234.6 2\n")
        result = fixture.run("NFA_TEST_NO_SUDO=true; restore_update_trigger_marks old new")
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in old.iterdir():
            self.assertEqual((new / path.name).read_text(), path.read_text())

    def test_inventory_and_setup_drained_on_host_only(self):
        fixture = Fixture(self)
        fixture.link(4101, HOST_NAMESPACE)
        fixture.link(4102, CONTAINER_NAMESPACE)
        result = fixture.run(f'namespace_link "$$" "{HOST_NAMESPACE}"\n' + r"""
            INSTALL_MODE=update
            WEB_ROOT=/var/www/html
            NFA_UPDATE_LOCK_TIMEOUT=60
            systemctl() { return 1; }
            ps() {
                if [[ "$2" == "$PID" ]]; then echo "/bin/bash $WEB_ROOT/$WRITER"; else echo 1; fi
            }
            pgrep() { if [[ "${!#}" == "$WEB_ROOT/$WRITER" ]]; then echo "$PID"; fi; }
            sleep() { echo "WAIT=$PID/$WRITER"; PID=""; }
            for WRITER in setup-api.sh inventory-api.sh; do
                for PID in 4101 4102; do quiesce_update_web; done
            done
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(values(result, "WAIT"), ["4101/setup-api.sh", "4101/inventory-api.sh"])

    def test_an_approved_inventory_change_cancels_the_swap_before_it_can_be_lost(self):
        fixture = Fixture(self)
        result = fixture.run(r"""
            NFA_TEST_NO_SUDO=true
            NFA_INSTALL_DIR=live
            _preserved_dir=kept
            mkdir live kept
            echo 'devices: {}' > live/devices.yaml
            cp live/devices.yaml kept/
            verify_update_inventory
            echo 'devices: {192.0.2.1: leaf01}' > live/devices.yaml
            if verify_update_inventory; then exit 2; fi
            grep -q leaf01 live/devices.yaml
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("devices.yaml changed", result.stderr)
        start = INSTALL.index("    quiesce_update_web || exit 1")
        preserve = INSTALL.index('sudo cp -a "$NFA_INSTALL_DIR/devices.yaml"', start)
        check = INSTALL.index("    verify_update_inventory || exit 1", preserve)
        swap = INSTALL.index("    prepare_update_rollback || {", check)
        self.assertGreater(INSTALL.rindex("acquire_update_config_lock", start, check),
                           INSTALL.rindex("release_update_config_lock", start, check))
        self.assertNotIn("release_update_config_lock", INSTALL[check:swap])
        copy = INSTALL.index('sudo cp -r nfa/* "$NFA_INSTALL_DIR/"', swap)
        restore = INSTALL.index('sudo cp --preserve=timestamps "$_preserved_dir/devices.yaml"', copy)
        self.assertGreater(INSTALL.rindex("acquire_update_config_lock", swap, copy),
                           INSTALL.rindex("release_update_config_lock", swap, copy))
        self.assertNotIn("release_update_config_lock", INSTALL[copy:restore])

    def update_stop_block(self) -> str:
        start = INSTALL.index("    _UPDATE_PROCESSES_STOPPED=false\n")
        closing = '        echo "  Processes stopped"\n    fi\n'
        return INSTALL[start:INSTALL.index(closing, start) + len(closing)]

    def run_update_stop(self, *, trigger: str, monitor: str):
        fixture = Fixture(self)
        fixture.link(4101, HOST_NAMESPACE)
        fixture.link(4102, CONTAINER_NAMESPACE)
        fixture.link(4201, HOST_NAMESPACE)
        fixture.link(4202, CONTAINER_NAMESPACE)
        return fixture.run(
            f"""
            namespace_link "$$" "{HOST_NAMESPACE}"
            NFA_INSTALL_DIR=/opt/nfa-fixture
            sleep() {{ :; }}
            kill() {{ echo "KILLED=$*"; }}
            """ + self.update_stop_block() + """
            echo "STOPPED=$_UPDATE_PROCESSES_STOPPED"
            """,
            trigger=trigger, monitor=monitor,
        )

    def test_no_unscoped_kill_by_program_name_is_left(self):
        self.assertIsNone(re.search(r"^\s*(sudo\s+)?pkill\b", INSTALL, re.M))
        self.assertNotIn('pgrep -f "/usr/local/bin/nfa-trigger"', INSTALL)
        self.assertNotIn('pgrep -f "$NFA_INSTALL_DIR/monitor.sh"', INSTALL)

    def test_the_fresh_install_quiesce_uses_the_helper(self):
        start = INSTALL.index("quiesce_recovery_units_for_fresh_install() {")
        body = INSTALL[start:INSTALL.index("\n}\n", start)]
        self.assertIn('    own_namespace_pkill "$NFA_INSTALL_DIR/monitor.sh"\n', body)
        self.assertIn('    own_namespace_pkill "/usr/local/bin/nfa-trigger"\n', body)

    def test_a_daemon_that_cron_started_meanwhile_does_not_outlive_the_update(self):
        # cron starts nfa-trigger every minute. One that came back while the
        # files were replaced kept the lock and the old program until a reboot.
        copied = INSTALL.index('    sudo cp "$_bin_file" /usr/local/bin/\n')
        end = INSTALL.index("if [[ ! -x /usr/local/bin/nfa-config ]]; then", copied)
        start = INSTALL.index('if [[ "$INSTALL_MODE" == "update" ]]; then', copied)
        self.assertLess(start, end)
        for mode, killed in (("update", ["4101"]), ("fresh", [])):
            with self.subTest(mode=mode):
                fixture = Fixture(self)
                fixture.link(4101, HOST_NAMESPACE)
                fixture.link(4102, CONTAINER_NAMESPACE)
                result = fixture.run(
                    f"""
                    namespace_link "$$" "{HOST_NAMESPACE}"
                    INSTALL_MODE={mode}
                    kill() {{ echo "KILLED=$*"; }}
                    """ + INSTALL[start:end],
                    trigger="4101 4102", monitor="",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(values(result, "KILLED"), killed)

    def test_a_rolled_back_update_starts_the_daemon_of_the_release_it_kept(self):
        start = INSTALL.index("nfa_install_exit_handler() {")
        body = INSTALL[start:INSTALL.index("\n}\n", start)]
        stop = body.index('own_namespace_pkill "/usr/local/bin/nfa-trigger"')
        self.assertLess(body.index("rollback_failed_update"), stop)
        self.assertLess(stop, body.index("nohup /usr/local/bin/nfa-trigger"))

    def test_an_update_leaves_a_containers_processes_alone(self):
        result = self.run_update_stop(trigger="4102", monitor="4202")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Stopping NFA processes...", result.stdout)
        self.assertEqual(values(result, "KILLED"), [])
        self.assertEqual(values(result, "STOPPED"), ["false"])

    def test_an_update_stops_its_own_processes_beside_a_container(self):
        for trigger, monitor, killed in (
            ("4101 4102", "4202", ["4101"]),
            ("4102", "4201 4202", ["4201"]),
            ("4101 4102", "4201 4202", ["4201", "4101"]),
        ):
            with self.subTest(trigger=trigger, monitor=monitor):
                result = self.run_update_stop(trigger=trigger, monitor=monitor)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("  Stopping NFA processes...\n", result.stdout)
                self.assertIn("  Processes stopped\n", result.stdout)
                self.assertEqual(values(result, "KILLED"), killed)
                self.assertEqual(values(result, "STOPPED"), ["true"])


if __name__ == "__main__":
    unittest.main()
