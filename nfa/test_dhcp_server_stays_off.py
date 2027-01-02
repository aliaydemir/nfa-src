#!/usr/bin/env python3
"""A new installation does not hand out addresses by itself.

The package isc-dhcp-server enables its service, and the installer writes a
configuration with a pool of the host's own network. The server was off after
the installation and answered every DHCP request there from the next boot on.
"""

from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")


class DhcpServerStaysOffTests(unittest.TestCase):
    def after_the_configuration(self, enabled=True, active=False, interface="", status=0, disable=0,
                                mode="update", interface6=""):
        start = INSTALL.index("# Its package starts the DHCP server with every boot.")
        block = INSTALL[start:INSTALL.index("# ZTP script with serial-based", start)]
        with tempfile.NamedTemporaryFile("w") as defaults:
            defaults.write(f'# INTERFACESv4="eth9"\nINTERFACESv4="{interface}"\nINTERFACESv6="{interface6}"\n')
            defaults.flush()
            script = f"""
                sudo() {{ "$@"; }}
                systemctl() {{ case "$1" in
                    is-enabled) return {0 if enabled else 1} ;;
                    is-active) return {0 if active else 3} ;;
                    *) echo "RAN $*" >&2; return {disable} ;;
                esac; }}
                _dhcp_status={status}
                INSTALL_MODE={mode}
                {block}"""
            # What it runs goes to a file of its own: the block hides the output.
            script = script.replace('echo "RAN $*" >&2', f'echo "$*" >> {defaults.name}.ran')
            script = script.replace("/etc/default/isc-dhcp-server", defaults.name)
            shown = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=10)
            ran = Path(defaults.name + ".ran")
            commands = ran.read_text().split("\n")[:-1] if ran.exists() else []
            ran.unlink(missing_ok=True)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        return commands, shown

    def test_a_server_nobody_set_up_does_not_start_with_the_host(self):
        for status in (0, 10):   # the configuration is new, or it is the one of NFA from before
            commands, shown = self.after_the_configuration(status=status)
            self.assertEqual(commands, ["disable isc-dhcp-server", "reset-failed isc-dhcp-server"])
            self.assertIn("off until it is started in Provision", shown.stdout)

    def test_a_server_someone_uses_stays_as_it_is(self):
        for name, state in {
            "running": dict(active=True),
            "set up in Provision, stopped now": dict(interface="eth0"),
            "a configuration that is not NFA's": dict(status=11),
            "off already": dict(enabled=False),
        }.items():
            with self.subTest(name):
                commands, shown = self.after_the_configuration(**state)
                self.assertEqual((commands, shown.stdout), ([], ""))

    def test_the_dhcpv6_server_of_the_package_is_no_failed_unit(self):
        off = ["disable isc-dhcp-server6", "reset-failed isc-dhcp-server6"]
        self.assertEqual(self.after_the_configuration(mode="fresh")[0],
                         ["disable isc-dhcp-server", "reset-failed isc-dhcp-server"] + off)
        self.assertEqual(self.after_the_configuration(mode="fresh", enabled=False)[0], off)
        for name, state in {
            "somebody uses it": dict(interface6="eth0"),
            "running": dict(active=True),
            "a configuration that is not NFA's": dict(status=11),
        }.items():
            with self.subTest(name):
                commands = self.after_the_configuration(mode="fresh", enabled=False, **state)[0]
                self.assertEqual(commands, [])

    def test_an_update_names_a_server_that_runs_and_nobody_set_up(self):
        """Until 0.1.80 it began by itself; whether somebody uses it is not known."""
        start = INSTALL.index("# Until 0.1.80 the service began with the first restart")
        block = INSTALL[start:INSTALL.index("# The files already committed.", start)]
        for mode, status, active, interface, named in (
                ("update", 10, True, "", True),
                ("update", 10, True, "eth0", False),        # set up in Provision
                ("update", 10, False, "", False),
                ("update", 11, True, "", None),             # not a configuration of NFA
                ("update", 11, False, "", False),
                ("fresh", 10, True, "", False)):
            with self.subTest(mode=mode, status=status, active=active, interface=interface), \
                    tempfile.NamedTemporaryFile("w") as defaults:
                defaults.write(f'INTERFACESv4="{interface}"\n')
                defaults.flush()
                script = f"""
                    sudo() {{ "$@"; }}
                    systemctl() {{ echo "$*" >> {defaults.name}.ran; return {0 if active else 3}; }}
                    INSTALL_MODE={mode}; _dhcp_status={status}
                    {block.replace("/etc/default/isc-dhcp-server", defaults.name)}"""
                shown = subprocess.run(["bash", "-euc", script], capture_output=True, text=True, timeout=10)
                ran = Path(defaults.name + ".ran")
                asked = set(ran.read_text().split("\n")[:-1]) if ran.exists() else set()
                ran.unlink(missing_ok=True)
                self.assertEqual((shown.returncode, shown.stderr), (0, ""))
                if named is None:
                    # Up to 0.1.88 the package of a new installation started it with what lay there
                    self.assertIn("with a dhcpd.conf that is not from NFA", shown.stdout)
                    self.assertIn("If nobody wants it: sudo systemctl disable --now isc-dhcp-server", shown.stdout)
                    continue
                self.assertEqual("Provision -> DHCP Server -> Stop" in shown.stdout, named)
                self.assertEqual(len(shown.stdout.strip().split("\n")), 1, "one line")
                self.assertLessEqual(asked, {"is-active --quiet isc-dhcp-server"}, "it touches nothing")

    def test_it_says_when_it_could_not(self):
        commands, shown = self.after_the_configuration(disable=1)
        self.assertEqual(commands, ["disable isc-dhcp-server"])
        self.assertIn("will start with the next boot", shown.stderr)


if __name__ == "__main__":
    unittest.main()
