#!/usr/bin/env python3
"""Checks that the DHCP log no longer grows without bound.

/var/log/nfa/dhcpd.log reached 34 MB in five days on a native install: rsyslog
appends dhcpd's messages to it and nothing rotated it. In a container dhcpd -d
is redirected into the same file, and the image has neither rsyslog nor
logrotate.

Native: the installer block that writes the rsyslog route now also writes
/etc/logrotate.d/nfa, and uninstall.sh removes it. The block restarts rsyslog
only when the route is new or changed, or rsyslog is not running: every update
used to restart it, which closed the syslog connection of every device that
forwards to the host, and each of them logged that as an error. The block and
the removal loop are cut out of the two scripts and run with a stand-in sudo
that keeps every path inside a temporary directory; chown and stat are
stand-ins as well, so the owners "syslog" and "root" need not exist here.

Container: docker-entrypoint.sh renders /usr/local/libexec/nfa-dhcp-log-trim
and adds a daily root line for it to /etc/cron.d/nfa. The helper is rendered
by the entrypoint's own function and run against files of the real sizes.

logrotate itself and cron inside a container are not run by these tests.
"""

from __future__ import annotations

import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import backup_import


ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
UNINSTALL = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
ENTRYPOINT = (ROOT / "docker" / "docker-entrypoint.sh").read_text(encoding="utf-8")
BASH = shutil.which("bash")

LOG = "/var/log/nfa/dhcpd.log"
RULE = "/etc/logrotate.d/nfa"
ROUTE = "/etc/rsyslog.d/10-nfa-dhcp.conf"
MIB = 1024 * 1024


# ─── native: the installer block ──────────────────────────────────────────

def installer_block() -> str:
    """The rsyslog/logrotate block, with its two directory tests redirected."""
    start = INSTALL.index("if [ -d /etc/rsyslog.d ]; then\n")
    block = INSTALL[start:INSTALL.index("\nfi\n", start) + len("\nfi\n")]
    for directory in ("/etc/rsyslog.d", "/etc/logrotate.d"):
        test = f"[ -d {directory} ]"
        if block.count(test) != 1:
            raise AssertionError(f"expected exactly one {test} in the block")
        block = block.replace(test, f'[ -d "$FAKE_ROOT{directory}" ]')
    # Everything else that names a system path has to go through sudo (the
    # stand-in below) or be text: a here-document or an echo.
    here_document = None
    for line in block.splitlines():
        if here_document:
            if line == here_document:
                here_document = None
            continue
        if "<<" in line:
            here_document = line.rsplit("<<", 1)[1].strip("'")
        stripped = line.strip()
        if ("/etc/" in stripped or "/var/" in stripped) and not stripped.startswith(
            ("sudo ", "echo ", "#", "_dhcp_log_owner=$(sudo ",
             "_dhcp_route_before=$(sudo ", "_dhcp_route_after=$(sudo ")
        ) and "$FAKE_ROOT" not in stripped:
            raise AssertionError(f"the block touches a system path directly: {line}")
    return block


# Paths under /etc and /var are moved below $FAKE_ROOT. Nobody is root here,
# so chown only notes the owner it was asked for beside the file, and fails
# for an account named in $MISSING_ACCOUNTS; stat -c %U reads that note.
# systemctl is-active answers from $RSYSLOG_STATE.
SUDO_STAND_IN = r"""
sudo() {
    printf '%s\n' "$*" >> "$SUDO_LOG"
    local command="$1" argument owner
    local -a arguments=()
    shift
    for argument in "$@"; do
        case "$argument" in
            /etc/*|/var/*) arguments+=("$FAKE_ROOT$argument") ;;
            *) arguments+=("$argument") ;;
        esac
    done
    case "$command" in
        touch|tee|chmod|cat) "$command" "${arguments[@]}" ;;
        chown)
            owner="${arguments[0]%%:*}"
            case " $MISSING_ACCOUNTS " in
                *" $owner "*) echo "chown: invalid user: $owner" >&2; return 1 ;;
            esac
            [ -e "${arguments[1]}" ] || return 1
            printf '%s\n' "$owner" > "${arguments[1]}.owner"
            ;;
        stat)
            [ "${arguments[0]} ${arguments[1]} ${arguments[2]}" = "-c %U --" ] || return 2
            cat "${arguments[3]}.owner"
            ;;
        systemctl) [ "${arguments[0]}" != is-active ] || [ "$RSYSLOG_STATE" = active ] ;;
        service) return 0 ;;
        *) echo "unexpected sudo: $command" >&2; return 97 ;;
    esac
}
"""


class NativeHost:
    def __init__(self, testcase: unittest.TestCase, *, rsyslog=True,
                 logrotate=True, log_directory=True):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-dhcp-log-")
        testcase.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.sudo_log = self.root / "sudo.log"
        if rsyslog:
            self.path("/etc/rsyslog.d").mkdir(parents=True)
        if logrotate:
            self.path("/etc/logrotate.d").mkdir(parents=True)
        if log_directory:
            self.path("/var/log/nfa").mkdir(parents=True)

    def path(self, system_path: str) -> Path:
        return self.root / system_path.lstrip("/")

    def install(self, missing_accounts: str = "",
                rsyslog_state: str = "active") -> subprocess.CompletedProcess:
        env = dict(os.environ, FAKE_ROOT=str(self.root), SUDO_LOG=str(self.sudo_log),
                   MISSING_ACCOUNTS=missing_accounts, RSYSLOG_STATE=rsyslog_state)
        # install.sh runs under `set -e`.
        return subprocess.run(
            [BASH, "-c", SUDO_STAND_IN + "set -e\n" + installer_block()],
            cwd=self.root, env=env, text=True, capture_output=True, timeout=30,
        )

    def sudo_calls(self) -> list[str]:
        return self.sudo_log.read_text(encoding="utf-8").splitlines()


def parse_rule(text: str):
    """(log files, directives, postrotate lines) of one logrotate rule."""
    lines = [line.strip() for line in text.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    if not lines[0].endswith("{") or lines[-1] != "}":
        raise AssertionError("not a single logrotate rule:\n" + text)
    body = lines[1:-1]
    start, end = body.index("postrotate"), body.index("endscript")
    return lines[0][:-1].split(), body[:start] + body[end + 1:], body[start + 1:end]


class InstallerLogrotateRuleTests(unittest.TestCase):
    def test_the_rule_is_written_for_the_owner_the_log_was_given(self):
        for missing, owner in (("", "syslog"), ("syslog", "root")):
            with self.subTest(owner=owner):
                host = NativeHost(self)
                result = host.install(missing_accounts=missing)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    host.path(LOG + ".owner").read_text(encoding="utf-8").strip(), owner)
                files, directives, postrotate = parse_rule(
                    host.path(RULE).read_text(encoding="utf-8"))
                self.assertEqual(files, [LOG])
                self.assertEqual(directives, [
                    "weekly",
                    "maxsize 50M",
                    "rotate 4",
                    "missingok",
                    "notifempty",
                    "compress",
                    "delaycompress",
                    f"create 0640 {owner} www-data",
                ])
                self.assertEqual(postrotate, [
                    "systemctl kill -s HUP rsyslog.service >/dev/null 2>&1 || true",
                ])

    def test_the_rule_file_is_root_owned_and_644(self):
        host = NativeHost(self)
        result = host.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(host.path(RULE).stat().st_mode), 0o644)
        self.assertIn(f"chown root:root {RULE}", host.sudo_calls())
        self.assertIn(f"chmod 644 {RULE}", host.sudo_calls())

    def test_one_status_line_names_the_rule(self):
        host = NativeHost(self)
        result = host.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            [line for line in result.stdout.splitlines() if line.startswith("  DHCP log")],
            [
                f"  DHCP logs → {LOG} (rsyslog)",
                f"  DHCP log rotation → {RULE} (weekly or above 50M, 4 kept)",
            ],
        )

    def test_a_host_without_logrotate_gets_the_route_only(self):
        host = NativeHost(self, logrotate=False)
        result = host.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(host.path(ROUTE).is_file())
        self.assertFalse(host.path("/etc/logrotate.d").exists())
        self.assertNotIn("rotation", result.stdout)

    def test_a_host_without_rsyslog_gets_neither(self):
        host = NativeHost(self, rsyslog=False)
        result = host.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(host.path("/etc/logrotate.d").iterdir()), [])
        self.assertFalse(host.sudo_log.exists())

    def test_no_rule_is_written_when_the_owner_cannot_be_read(self):
        # Without the log directory the installer's touch and chown both fail
        # (it tolerates that), and stat has nothing to report.
        host = NativeHost(self, log_directory=False)
        result = host.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(host.path(RULE).exists())
        self.assertIn("[!] DHCP log rotation not configured", result.stderr)
        self.assertNotIn("DHCP log rotation →", result.stdout)

    def test_an_update_run_reaches_the_block(self):
        # The block sits in a COMMON section: no install-mode test encloses it.
        start = INSTALL.index("# COMMON: Console service")
        end = INSTALL.index("# COMMON: Cron jobs", start)
        section = INSTALL[start:end]
        self.assertIn("sudo tee /etc/logrotate.d/nfa", section)
        self.assertNotIn("INSTALL_MODE", section)


class InstallerRsyslogRestartTests(unittest.TestCase):
    RESTARTS = ("systemctl restart rsyslog", "service rsyslog restart")

    def setUp(self):
        self.host = NativeHost(self)

    def restarts_of_an_install(self, **arguments) -> list[str]:
        if self.host.sudo_log.exists():
            self.host.sudo_log.unlink()
        result = self.host.install(**arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [call for call in self.host.sudo_calls() if call in self.RESTARTS]

    def route(self) -> str:
        return self.host.path(ROUTE).read_text(encoding="utf-8")

    def test_a_first_install_restarts_rsyslog_once(self):
        self.assertEqual(self.restarts_of_an_install(), ["systemctl restart rsyslog"])
        self.assertIn('if $programname == \'dhcpd\' then {', self.route())

    def test_an_update_that_leaves_the_route_as_it_is_does_not_restart_rsyslog(self):
        self.restarts_of_an_install()
        route = self.route()
        self.assertEqual(self.restarts_of_an_install(), [])
        self.assertEqual(self.route(), route)
        self.assertIn("systemctl is-active --quiet rsyslog", self.host.sudo_calls())

    def test_a_route_that_differs_is_written_again_and_rsyslog_restarted(self):
        self.restarts_of_an_install()
        route = self.route()
        self.host.path(ROUTE).write_text(
            route.replace("dhcpd.log", "another.log"), encoding="utf-8")
        self.assertEqual(self.restarts_of_an_install(), ["systemctl restart rsyslog"])
        self.assertEqual(self.route(), route)

    def test_a_route_that_was_removed_is_written_again_and_rsyslog_restarted(self):
        self.restarts_of_an_install()
        route = self.route()
        self.host.path(ROUTE).unlink()
        self.assertEqual(self.restarts_of_an_install(), ["systemctl restart rsyslog"])
        self.assertEqual(self.route(), route)

    def test_rsyslog_that_is_not_running_is_started_though_the_route_is_the_same(self):
        self.restarts_of_an_install()
        self.assertEqual(self.restarts_of_an_install(rsyslog_state="inactive"),
                         ["systemctl restart rsyslog"])


class PostrotateTests(unittest.TestCase):
    """logrotate hands the postrotate lines to sh; here they are run the same way."""

    def setUp(self):
        host = NativeHost(self)
        result = host.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.script = "\n".join(parse_rule(host.path(RULE).read_text(encoding="utf-8"))[2])
        self.bin = host.root / "bin"
        self.bin.mkdir()
        self.calls = host.root / "systemctl.calls"

    def add_systemctl(self, exit_status: int) -> None:
        program = self.bin / "systemctl"
        program.write_text(
            f'#!/bin/sh\necho "$*" >> "{self.calls}"\nexit {exit_status}\n', encoding="utf-8")
        program.chmod(0o755)

    def run_script(self) -> subprocess.CompletedProcess:
        return subprocess.run(["/bin/sh", "-c", self.script], env={"PATH": str(self.bin)},
                              text=True, capture_output=True, timeout=30)

    def test_rsyslog_is_told_to_reopen_its_file(self):
        self.add_systemctl(0)
        result = self.run_script()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual(self.calls.read_text(encoding="utf-8"), "kill -s HUP rsyslog.service\n")

    def test_a_missing_rsyslog_does_not_fail_the_rotation(self):
        self.add_systemctl(1)
        result = self.run_script()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_a_missing_systemctl_does_not_fail_the_rotation(self):
        result = self.run_script()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


# ─── native: uninstall and update rollback ────────────────────────────────

def uninstall_removal_script(fake_root: Path) -> str:
    """run/run_required/verify_absent and the config-file removal, as shipped."""
    if any(character.isspace() for character in str(fake_root)):
        raise unittest.SkipTest("the temporary directory has whitespace in its path")
    start = UNINSTALL.index("run() {\n")
    helpers = UNINSTALL[start:UNINSTALL.index("remove_native_nfa_state() {", start)]
    start = UNINSTALL.index("for f in \\\n    /etc/nfa.conf.lock ")
    loop = UNINSTALL[start:UNINSTALL.index("\ndone\n", start) + len("\ndone\n")]
    start = UNINSTALL.index('verify_absent "NFA auth/lock/staging" \\\n')
    verify = UNINSTALL[start:UNINSTALL.index("|| true\n", start) + len("|| true\n")]
    removal = (loop + verify).replace("/etc/", f"{fake_root}/etc/")
    return helpers + removal + 'echo "INCOMPLETE=$UNINSTALL_INCOMPLETE"\n'


class UninstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nfa-dhcp-log-uninstall-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.rule = self.root / RULE.lstrip("/")
        self.route = self.root / ROUTE.lstrip("/")
        # Another package's rule in the same directory has to stay.
        self.neighbour = self.rule.with_name("rsyslog")
        for path in (self.rule, self.route, self.neighbour):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture\n", encoding="utf-8")

    def uninstall(self, *, dry_run=False, rm_fails=False) -> subprocess.CompletedProcess:
        prelude = f"DRY_RUN={'true' if dry_run else 'false'}\n"
        if rm_fails:
            prelude += "sudo() { return 1; }\n"
        else:
            prelude += 'sudo() { [ "$1" = rm ] || return 97; "$@"; }\n'
        return subprocess.run(
            [BASH, "-c", prelude + uninstall_removal_script(self.root)],
            cwd=self.root, text=True, capture_output=True, timeout=30,
        )

    def test_the_rule_is_removed_with_the_rsyslog_route(self):
        result = self.uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.rule.exists())
        self.assertFalse(self.route.exists())
        self.assertTrue(self.neighbour.is_file())
        self.assertIn(f"  removed {self.rule}\n", result.stdout)
        self.assertIn("INCOMPLETE=false\n", result.stdout)

    def test_a_dry_run_names_the_rule_and_keeps_it(self):
        result = self.uninstall(dry_run=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.rule.is_file())
        self.assertIn(f"DRY-RUN  sudo rm -f '{self.rule}'\n", result.stdout)

    def test_a_rule_that_stays_is_reported(self):
        self.route.unlink()
        result = self.uninstall(rm_fails=True)
        self.assertTrue(self.rule.is_file())
        self.assertIn(f"[!] Config/auth file could not be removed: {self.rule}\n",
                      result.stderr)
        self.assertIn(f"[!] NFA auth/lock/staging remains: {self.rule}\n", result.stderr)
        self.assertIn("INCOMPLETE=true\n", result.stdout)


class UpdateRollbackTests(unittest.TestCase):
    """A failed update puts back, or takes away again, what the block wrote."""

    def test_the_rule_is_snapshotted_and_restored_with_the_route(self):
        for function, call in (
            ("prepare_update_rollback() {", "snapshot_update_file"),
            ("rollback_failed_update() {", "restore_update_file"),
        ):
            with self.subTest(function=function):
                start = INSTALL.index(function)
                body = INSTALL[start:INSTALL.index("\n}\n", start)]
                self.assertEqual(body.count(f"{call} {ROUTE} rsyslog-dhcp"), 1)
                self.assertEqual(body.count(f"{call} {RULE} logrotate-nfa"), 1)

    def recovery_helper(self) -> dict:
        helper = INSTALL.split("cat > \"$helper_tmp\" <<'PYTHON'\n", 1)[1]
        namespace = {"__name__": "test_update_recovery"}
        exec(compile(helper.split("\nPYTHON\n", 1)[0], "nfa-update-recovery.py", "exec"),
             namespace)
        self.restored = []
        namespace["restore_one"] = lambda snapshot, target, label: self.restored.append(
            (str(target), label))
        namespace["restore_tree"] = lambda snapshot, target, label: None
        return namespace

    def test_boot_recovery_restores_the_rule_only_from_a_snapshot_that_has_it(self):
        for authority, expected in ((".present", True), (".missing", True), (None, False)):
            with self.subTest(authority=authority), \
                    tempfile.TemporaryDirectory(prefix="nfa-rollback-") as folder:
                snapshot = Path(folder)
                (snapshot / "system").mkdir()
                if authority:
                    (snapshot / "system" / f"logrotate-nfa{authority}").touch()
                helper = self.recovery_helper()
                helper["restore_snapshot"](snapshot, Path("/var/www/html"))
                self.assertEqual((RULE, "logrotate-nfa") in self.restored, expected)
                self.assertIn((ROUTE, "rsyslog-dhcp"), self.restored)


# ─── container: the daily cap ─────────────────────────────────────────────

TRIM_HELPER = "/usr/local/libexec/nfa-dhcp-log-trim"
MAX_BYTES = 20 * MIB
KEEP_BYTES = 5 * MIB


def fixed_lines(total_bytes: int) -> bytes:
    """Numbered 64-byte lines: any multiple of 64 bytes ends on a line."""
    count, remainder = divmod(total_bytes, 64)
    if remainder:
        raise AssertionError("not a whole number of 64-byte lines")
    content = b"".join(b"dhcpd: DHCPACK on 192.0.2.10 via test0 seq=%020d\n" % number
                       for number in range(count))
    if len(content) != total_bytes:
        raise AssertionError("the fixture line is not 64 bytes long")
    return content


def varied_lines(at_least_bytes: int) -> bytes:
    """Numbered lines of differing lengths."""
    lines, size, number = [], 0, 0
    while size < at_least_bytes:
        line = b"dhcpd: DHCPDISCOVER from 02:00:00:00:00:01 via test0 seq=%d%s\n" % (
            number, b"." * (number % 7))
        lines.append(line)
        size += len(line)
        number += 1
    return b"".join(lines)


class ContainerTrimTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="nfa-dhcp-log-trim-")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.helper = Path(cls.temporary.name) / "nfa-dhcp-log-trim"
        start = ENTRYPOINT.index("_render_dhcp_log_trim() {\n")
        function = ENTRYPOINT[start:ENTRYPOINT.index("\n}\n", start) + len("\n}\n")]
        subprocess.run(
            [BASH, "-c", function + '_render_dhcp_log_trim "$1"\n', "render", str(cls.helper)],
            check=True, timeout=30,
        )

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="nfa-dhcp-log-")
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / "dhcpd.log"

    def trim(self, path: Path | None = None) -> subprocess.CompletedProcess:
        # The helper's own interpreter line names the container's python3.
        return subprocess.run([sys.executable, str(self.helper), str(path or self.log)],
                              text=True, capture_output=True, timeout=60)

    def test_the_helper_is_rendered_executable_for_the_containers_python(self):
        self.assertEqual(stat.S_IMODE(self.helper.stat().st_mode), 0o755)
        text = self.helper.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/usr/bin/python3\n"))
        self.assertIn(f"MAX_BYTES = {MAX_BYTES // MIB} * 1024 * 1024\n", text)
        self.assertIn(f"KEEP_BYTES = {KEEP_BYTES // MIB} * 1024 * 1024\n", text)

    def test_a_log_over_the_limit_keeps_its_last_whole_lines_in_place(self):
        original = varied_lines(21 * MIB)
        self.log.write_bytes(original)
        inode = self.log.stat().st_ino
        result = self.trim()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        kept = self.log.read_bytes()
        self.assertEqual(self.log.stat().st_ino, inode)
        self.assertLessEqual(len(kept), KEEP_BYTES)
        self.assertGreater(len(kept), KEEP_BYTES - 128)
        self.assertTrue(original.endswith(kept))
        # The byte in front of what was kept ends a line; nothing is cut open.
        self.assertEqual(original[len(original) - len(kept) - 1:len(original) - len(kept)],
                         b"\n")
        self.assertTrue(kept.startswith(b"dhcpd: DHCPDISCOVER from "))
        self.assertTrue(kept.endswith(b"\n"))

    def test_a_cut_that_falls_on_a_line_boundary_keeps_the_full_amount(self):
        original = fixed_lines(21 * MIB)
        self.log.write_bytes(original)
        self.assertEqual(self.trim().returncode, 0)
        self.assertEqual(self.log.read_bytes(), original[-KEEP_BYTES:])

    def test_a_log_that_is_not_there_keeps_no_other_one_long(self):
        original = fixed_lines(21 * MIB)
        self.log.write_bytes(original)
        result = subprocess.run([sys.executable, str(self.helper), str(self.log) + ".none", str(self.log)], text=True, capture_output=True, timeout=60)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(self.log.read_bytes(), original[-KEEP_BYTES:])

    def test_a_writer_that_appends_goes_on_at_the_new_end(self):
        self.log.write_bytes(fixed_lines(21 * MIB))
        inode = self.log.stat().st_ino
        # Opened before the trim, as dhcpd's output is: `>>` and open(..., 'a').
        with open(self.log, "ab", buffering=0) as writer:
            self.assertEqual(self.trim().returncode, 0)
            kept = self.log.read_bytes()
            writer.write(b"dhcpd: DHCPREQUEST after the trim\n")
        after = self.log.read_bytes()
        self.assertEqual(self.log.stat().st_ino, inode)
        self.assertEqual(after, kept + b"dhcpd: DHCPREQUEST after the trim\n")
        self.assertNotIn(b"\0", after)

    def test_a_log_at_or_under_the_limit_is_untouched(self):
        for name, content in (
            ("small", b"dhcpd: DHCPACK on 192.0.2.10 via test0\n" * 20),
            ("exactly at the limit", fixed_lines(MAX_BYTES)),
        ):
            with self.subTest(name=name):
                self.log.write_bytes(content)
                before = self.log.stat()
                result = self.trim()
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (0, "", ""))
                after = self.log.stat()
                self.assertEqual((after.st_ino, after.st_size, after.st_mtime_ns),
                                 (before.st_ino, before.st_size, before.st_mtime_ns))
                self.assertEqual(self.log.read_bytes(), content)

    def test_a_missing_log_is_not_an_error(self):
        result = self.trim()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertFalse(self.log.exists())

    def test_a_tail_without_any_line_end_is_dropped(self):
        self.log.write_bytes(b"x" * (21 * MIB))
        self.assertEqual(self.trim().returncode, 0)
        self.assertEqual(self.log.stat().st_size, 0)

    def test_a_symbolic_link_is_not_followed(self):
        target = self.log.with_name("elsewhere")
        target.write_bytes(fixed_lines(21 * MIB))
        self.log.symlink_to(target)
        result = self.trim()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.stat().st_size, 21 * MIB)


class ContainerCronLineTests(unittest.TestCase):
    def setUp(self):
        opener = "cat > /etc/cron.d/nfa << CRON\n"
        start = ENTRYPOINT.index(opener) + len(opener)
        self.cron_at = start
        self.cron = ENTRYPOINT[start:ENTRYPOINT.index("\nCRON\n", start) + 1]
        lines = [line for line in self.cron.splitlines() if "nfa-dhcp-log-trim" in line]
        self.assertEqual(len(lines), 1, self.cron)
        self.line = lines[0]
        self.fields = self.line.split()

    def test_it_is_a_daily_root_line_for_the_logs(self):
        minute, hour, *rest = self.fields[:5]
        self.assertTrue(minute.isdigit() and hour.isdigit(), self.line)
        self.assertEqual(rest, ["*", "*", "*"])
        self.assertEqual(self.fields[5], "root")
        # Those of nginx grew as long as the container: the health check alone writes 110 MB a year
        self.assertEqual(self.fields[6:], [TRIM_HELPER, LOG, "/var/log/nginx/access.log", "/var/log/nginx/error.log", ">", "/dev/null", "2>&1"])

    def test_nothing_in_it_is_expanded_by_the_here_document_or_by_cron(self):
        # `<< CRON` is unquoted, and cron ends a command at an unescaped %.
        for character in "%$`\\":
            self.assertNotIn(character, self.line)

    def test_the_schedule_passes_the_validator_the_entrypoint_uses(self):
        validate = runpy.run_path(str(ROOT / "bin" / "nfa-config"))["validate_cron_schedule"]
        self.assertTrue(validate(" ".join(self.fields[:5])))

    def test_the_helper_is_rendered_before_cron_is_told_about_it(self):
        render = ENTRYPOINT.index(f"\n_render_dhcp_log_trim {TRIM_HELPER}\n")
        self.assertLess(ENTRYPOINT.index("# ─── update hook ends ───\n"), render)
        self.assertLess(render, self.cron_at)
        self.assertLess(self.cron_at, ENTRYPOINT.index("service cron start"))

    def test_a_schedule_change_keeps_the_line(self):
        # Setup and a backup import rewrite the nfa and get-conf lines only.
        cron = self.cron.replace("$NFA_CRON", "*/10 * * * *").replace(
            "$GETCONF_CRON", "0 */12 * * *")
        validate = runpy.run_path(str(ROOT / "bin" / "nfa-config"))["validate_cron_schedule"]
        rendered, missing = backup_import._render_cron(
            {"NFA_CRON": "*/5 * * * *", "GETCONF_CRON": "0 0 * * *"}, cron, validate)
        self.assertEqual(missing, [])
        self.assertIn(self.line + "\n", rendered)
        self.assertIn("*/5 * * * * nfa ", rendered)
        self.assertNotIn("*/10 * * * * nfa ", rendered)


if __name__ == "__main__":
    unittest.main()
