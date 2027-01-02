#!/usr/bin/env python3
"""Docker for the telemetry stack: what is installed, and what stays as it is.

Both copies of the step - `./install.sh --enable-telemetry` and the question a
fresh install asks - wrote {"storage-driver": "vfs"} where there was no
daemon.json. That is also the default state of a Docker that somebody else
installed and is using: switching its driver restarts every container and
shows none of the existing images and containers until the file is removed.
And vfs keeps every layer as a whole copy, 4.6 GB for three images instead of
0.8: it is for a host without an overlay file system only.

Without a way to get.docker.com a new installation ended in this step, with
cron already running and the last steps missing.

A new Docker takes 172.17.0.0/16 and its neighbors. Switches or people there,
behind a router, were not reached any more once somebody had answered "y".

The function is cut out of install.sh and run with stand-in curl, docker and
sudo; /etc/docker is redirected into a temporary directory, so nothing here
needs Docker or root.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
UNINSTALL = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
BASH = shutil.which("bash")

VFS_MARKER = '{"storage-driver": "vfs"}'
OPERATOR_CONFIG = '{"data-root": "/srv/docker"}\n'

def _functions() -> str:
    start = INSTALL.index("\ngive_docker_group() {\n") + 1
    return INSTALL[start:INSTALL.index("\ntelemetry_ports_free", start) + 1]


# `sudo` is a shell function so the block can run unprivileged: every call is
# recorded, and only the harmless ones act (inside the temporary directory).
SUDO_SHIM = """
sudo() {
    printf '%s\\n' "$*" >> "$SUDO_LOG"
    case "$1" in
        mktemp) echo "$OVERLAY_HERE" ;;
        mkdir|tee|sh) [[ "$*" == *"$OVERLAY_HERE"* ]] || "$@" ;;
        mount) [[ "$OVERLAY" == yes ]] ;;
    esac
}
"""

# "Downloads" a Docker installer that only leaves a trace when it is run.
FAKE_CURL = """#!/bin/sh
out=""
[ "$INTERNET" = yes ] || { echo "curl: (28) Connection timed out" >&2; exit 28; }
while [ $# -gt 0 ]; do
    [ "$1" = "-o" ] && out="$2"
    shift
done
if [ "$PACKAGES" = no ]; then
    printf '%s\\n' 'mkdir -p "$SOURCES"; echo x > "$SOURCES/docker.list"; exit 1' > "$out"
else
    printf '%s\\n' 'echo installed >> "$INSTALLER_LOG"' > "$out"
fi
"""

FAKE_DOCKER = """#!/bin/sh
echo "Docker version 27.0.0, build stand-in"
"""

# The server has a route of its own to 172.18.0.0/16
FAKE_IP = """#!/bin/sh
echo "default via 192.0.2.1 dev eth0"
case "$*" in *172.18.*) echo "172.18.0.0/16 via 192.0.2.9 dev eth0" ;; esac
"""

FAKE_WHOAMI = """#!/bin/sh
echo nfa-test-user
"""


class FakeHost:
    """A PATH holding nothing but the stand-ins and the few real tools used."""

    def __init__(self, docker_present: bool):
        self._tmp = tempfile.TemporaryDirectory(prefix="nfa-docker-storage-")
        self.root = Path(self._tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.docker_etc = self.root / "etc-docker"
        self.daemon_json = self.docker_etc / "daemon.json"
        self.sudo_log = self.root / "sudo.log"
        self.installer_log = self.root / "installer.log"
        self._add("curl", FAKE_CURL)
        self._add("whoami", FAKE_WHOAMI)
        self._add("ip", FAKE_IP)
        if docker_present:
            self._add("docker", FAKE_DOCKER)
        for tool in ("sh", "rm", "mkdir", "tee", "mktemp", "uname", "tr", "grep", "id", "sed", "sort", "head", "ls"):
            (self.bin / tool).symlink_to(shutil.which(tool))

    def _add(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    def close(self) -> None:
        self._tmp.cleanup()

    def run(self, **overrides: str) -> subprocess.CompletedProcess:
        block = _functions().replace("/etc/docker", str(self.docker_etc)).replace("/usr/local/bin/", f"{self.root}/").replace("/var/lib/nfa/", f"{self.root}/state-").replace("/etc/apt", str(self.root / "apt"))
        # Nothing may be left that points at the machine running the test.
        for real_path in ("/etc/", "/usr/", "/var/lib/nfa"):
            if real_path in block:
                raise AssertionError(f"block still names {real_path}")
        env = dict(os.environ)
        env.update(PATH=str(self.bin), TMPDIR=str(self.root), SUDO_LOG=str(self.sudo_log), INSTALLER_LOG=str(self.installer_log),
                   NFA_USER="nfa-test-user", OVERLAY="no", OVERLAY_HERE="/nowhere/nfa-overlay", INTERNET="yes", PACKAGES="yes",
                   SOURCES=str(self.root / "apt/sources.list.d"), NFA_INSTALL_DIR=str(self.root), SSH_CONNECTION="192.0.2.7 50000 192.0.2.2 22")
        env.update(overrides)
        # install.sh runs under `set -e`.
        return subprocess.run([BASH, "-c", SUDO_SHIM + "set -e\n" + block + "docker_for_telemetry || { echo went on; exit 3; }\necho done"],
                              capture_output=True, text=True, timeout=30, env=env)

    def sudo_calls(self) -> list[str]:
        if not self.sudo_log.exists():
            return []
        return self.sudo_log.read_text(encoding="utf-8").splitlines()


class DockerStorageDriverTests(unittest.TestCase):
    def host(self, docker_present: bool) -> FakeHost:
        host = FakeHost(docker_present)
        self.addCleanup(host.close)
        return host

    def assert_docker_untouched(self, host: FakeHost) -> None:
        calls = host.sudo_calls()
        self.assertEqual(
            [call for call in calls if call.endswith("restart docker")],
            [],
            "the Docker service was restarted",
        )
        self.assertEqual(
            [call for call in calls if call.startswith(("mkdir", "tee")) and "nfa-overlay" not in call and "docker-group" not in call],
            [],
            "something was written below /etc/docker",
        )

    def test_install_sh_stays_valid_shell(self):
        subprocess.run([BASH, "-n", str(ROOT / "install.sh")], check=True)

    def test_both_places_take_the_one_function(self):
        self.assertEqual(INSTALL.count("get.docker.com -o"), 1)
        self.assertEqual(INSTALL.count("sudo tee /etc/docker/"), 1)
        self.assertIn("        docker_for_telemetry || exit 1\n", INSTALL)
        self.assertIn("        if ! docker_for_telemetry || ! enable_native_telemetry_stack; then\n            TELEMETRY_ENABLED=false\n", INSTALL)

    def test_without_the_internet_the_installation_goes_on(self):
        host = self.host(docker_present=False)
        result = host.run(INTERNET="no")
        self.assertEqual((result.returncode, result.stdout.splitlines()[-1]), (3, "went on"))
        self.assertIn("[!] Docker could not be installed from get.docker.com", result.stderr)
        self.assertEqual(host.sudo_calls(), [])
        self.assertEqual(sorted(path.name for path in host.root.iterdir()), ["bin"])

    def test_the_source_of_packages_goes_when_there_are_none(self):
        host = self.host(docker_present=False)
        self.assertEqual(host.run(PACKAGES="no").returncode, 3)
        here = f"rm -f {host.root}/apt/sources.list.d/docker.list"
        self.assertIn(here, host.sudo_calls())
        # One that somebody has written there stays (the stand-in of sudo removes nothing)
        host.sudo_log.unlink()
        host.run(PACKAGES="no")
        self.assertNotIn(here, host.sudo_calls())

    def test_what_docker_would_hide(self):
        host = self.host(docker_present=False)
        (host.root / "devices.yaml").write_text("devices:\n  172.17.4.11: leaf-01 @leaf\n  172.18.9.1: leaf-02 @leaf\n  10.172.17.4: leaf-03 @leaf\n  # 172.19.0.9: gone\n")
        result = host.run(SSH_CONNECTION="172.17.200.5 50000 192.0.2.2 22")
        self.assertEqual(result.returncode, 3)
        self.assertIn("Docker was not installed. It takes 172.17.0.0/16 and the networks behind it for itself, and this server would\n      not reach 172.17.200.5 172.17.4.11 any more.", result.stderr)
        self.assertFalse(host.installer_log.exists())
        # With networks of their own choice it is installed, and the file stays
        host.docker_etc.mkdir()
        host.daemon_json.write_text(OPERATOR_CONFIG)
        self.assertEqual(host.run(SSH_CONNECTION="172.17.200.5 50000 192.0.2.2 22").returncode, 0)
        self.assertEqual((host.installer_log.read_text(), host.daemon_json.read_text()), ("installed\n", OPERATOR_CONFIG))

    def test_a_node_of_kubernetes_keeps_its_containerd(self):
        host = self.host(docker_present=False)
        host._add("containerd", "#!/bin/sh\n")
        result = host.run()
        self.assertEqual((result.returncode, host.installer_log.exists()), (3, False))
        self.assertIn("the packages of Docker would\n      replace it", result.stderr)

    def test_vfs_is_for_a_host_without_overlay(self):
        for overlay in ("no", "yes"):
            with self.subTest(overlay=overlay):
                host = self.host(docker_present=False)
                result = host.run(OVERLAY=overlay)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(host.installer_log.read_text(encoding="utf-8"), "installed\n")
                self.assertIn("usermod -aG docker nfa-test-user", host.sudo_calls())
                self.assertNotIn("already installed", result.stdout)
                if overlay == "no":
                    self.assertEqual(host.daemon_json.read_text(encoding="utf-8"), VFS_MARKER + "\n")
                    self.assertEqual(host.sudo_calls().count("systemctl restart docker"), 1)
                else:
                    self.assertIn("umount /nowhere/nfa-overlay/merged", host.sudo_calls())
                    self.assertFalse(host.docker_etc.exists())
                    self.assertNotIn("systemctl restart docker", host.sudo_calls())
                self.assertIn("rm -rf -- /nowhere/nfa-overlay", host.sudo_calls())

    def test_an_existing_docker_keeps_its_storage_driver_and_keeps_running(self):
        for overlay in ("no", "yes"):
            with self.subTest(overlay=overlay):
                host = self.host(docker_present=True)
                result = host.run(OVERLAY=overlay)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Docker found: Docker version", result.stdout)
                self.assertFalse(host.installer_log.exists())
                self.assertFalse(host.docker_etc.exists(), "daemon.json was created anyway")
                self.assert_docker_untouched(host)
                # It runs with the driver that it has: there is nothing to say
                self.assertNotIn("[!]", result.stdout + result.stderr)

    def test_an_existing_daemon_json_is_never_rewritten(self):
        for docker_present in (True, False):
            with self.subTest(docker_present=docker_present):
                host = self.host(docker_present)
                host.docker_etc.mkdir()
                host.daemon_json.write_text(OPERATOR_CONFIG, encoding="utf-8")
                result = host.run()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(host.daemon_json.read_text(encoding="utf-8"), OPERATOR_CONFIG)
                self.assert_docker_untouched(host)
                self.assertNotIn("[!] Docker was already", result.stdout)

    # ---------- uninstall.sh --remove-docker still recognises the file ----------
    def test_the_written_file_is_the_one_uninstall_removes(self):
        self.assertEqual(
            INSTALL.count(
                f"echo '{VFS_MARKER}' | sudo tee /etc/docker/daemon.json > /dev/null"
            ),
            1,
        )
        self.assertEqual(
            UNINSTALL.count(
                f"""[[ "$(cat /etc/docker/daemon.json 2>/dev/null)" == '{VFS_MARKER}' ]]"""
            ),
            1,
            "uninstall.sh no longer matches the file install.sh writes",
        )


class ComposeFailureTests(unittest.TestCase):
    def test_start_script_propagates_compose_failure(self):
        runner = """
            docker() { if [[ $2 == version ]]; then return 0; fi; return 37; }
            export -f docker
            bash telemetry/start.sh start
        """
        result = subprocess.run([BASH, "-c", runner], cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(result.returncode, 37)
        self.assertNotIn("Services started", result.stdout)

    def test_a_port_that_is_taken_leaves_no_half_of_a_stack(self):
        """The Prometheus of the site has 9090: the collector and the Alertmanager of NFA were started before that, and stayed."""
        start = INSTALL.index("telemetry_ports_free()")
        helpers = INSTALL[start:INSTALL.index("render_ai_config()", start)]
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "telemetry").symlink_to(ROOT / "telemetry")

            def enable(taken="", up=0, running=""):
                result = subprocess.run([BASH, "-c", """
                    NFA_INSTALL_DIR="$1"
                    sudo() { [[ "$*" != *":$TAKEN" ]] || echo 'LISTEN 0 4096 *:9090 *:* users:(("prometheus",pid=7,fd=3))'; }
                    native_telemetry_compose() { case "$1" in ps) echo "$RUNNING" ;; up) echo up >&2; return "$UP" ;; *) echo "$*" >&2 ;; esac; }
                    acquire_update_config_lock() { echo enabled >&2; return 1; }
                    no_stack_beside() { return 0; }
                """ + helpers.replace("> /dev/null 2>&1", "") + "\nenable_native_telemetry_stack", "test", folder],
                    env={**os.environ, "TAKEN": taken, "UP": str(up), "RUNNING": running}, capture_output=True, text=True)
                return result.stderr.splitlines()
            self.assertEqual(enable(), ["up", "enabled"])
            self.assertEqual(enable(taken="9090"), ["  [!] The telemetry stack of NFA needs ports that are taken on this server: 9090 (prometheus)"])
            self.assertEqual(enable(up=1), ["up", "down"])
            # One that runs has these ports itself, and stays as it is when a new start fails
            self.assertEqual(enable(taken="9090", running="4f5e"), ["up", "enabled"])
            self.assertEqual(enable(up=1, running="4f5e"), ["up"])

    def test_failed_enable_and_disable_leave_config_alone(self):
        start = INSTALL.index("native_telemetry_compose()")
        helpers = INSTALL[start:INSTALL.index("render_ai_config()", start)]
        start = INSTALL.index('        echo "Disabling Streaming Telemetry..."')
        disable = INSTALL[start:INSTALL.index('        echo "Telemetry support disabled"', start)]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "nfa.conf"
            contents = "TELEMETRY_ENABLED=true\nTELEMETRY_COLLECTOR_IP=192.0.2.8\n"
            config.write_text(contents)
            (root / "telemetry").mkdir()
            (root / "telemetry/docker-compose.yaml").touch()
            for action in ("enable_native_telemetry_stack", disable):
                with self.subTest(action=action[:35]):
                    script = """
                        NFA_INSTALL_DIR="$1"
                        docker() { return 37; }
                        docker-compose() { return 37; }
                        sudo() { return 37; }
                        acquire_update_config_lock() { echo touched > "$1.lock"; return 1; }
                    """ + helpers + "\n" + action
                    script = script.replace("/etc/nfa.conf", str(config))
                    result = subprocess.run([BASH, "-c", script, "test", folder], cwd=root,
                                            capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse((root / ".lock").exists())
                    self.assertEqual(config.read_text(), contents)


if __name__ == "__main__":
    unittest.main()
