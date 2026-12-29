#!/usr/bin/env python3
"""The address that NFA gives for its own server.

Provision > Upgrade proposed the first one for the images, also where the
switches are behind the second network card: the installer had put it into
dhcpd.conf. The installer names it as the web interface, too, and on a virtual
lab the first address is 169.254.0.2, which nobody else can open.
"""

import ast
import ipaddress
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "html/provision-api.sh").read_text(encoding="utf-8")
OFFICE, OOB = "198.51.100.5", "192.0.2.5"


class ServerAddressTests(unittest.TestCase):
    def propose(self, devices, own=(OFFICE, OOB), configured=OFFICE, routes=None, **env):
        start = SOURCE.index("def get_server_ip(")
        function = ast.parse(SOURCE[start:SOURCE.index("\ndef is_valid_server_ref(", start)])
        routes = {"192.0.2.": OOB, "203.0.113.": OFFICE} if routes is None else routes

        def run(command, **_options):
            if command[0] == "hostname":
                return mock.Mock(stdout=" ".join(own) + " \n")
            if "addr" in command:
                return mock.Mock(stdout="".join(f"{n}: eth{n}    inet {address}/24 brd {address} scope global eth{n}\\  valid_lft forever\n"
                                                for n, address in enumerate(own)))
            source = next((address for net, address in routes.items() if command[-1].startswith(net)), None)
            return mock.Mock(stdout=f"{command[-1]} dev eth1 src {source} uid 33\n    cache\n" if source else "")
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "dhcpd.conf"
            conf.write_text(f'  option cumulus-provision-url "http://{configured}/cumulus-ztp.sh";\n' if configured else "")
            scope = dict(os=os, re=re, ipaddress=ipaddress, _server_ip_cache=None, get_dhcp_hosts_path=lambda: tmp + "/none",
                         subprocess=mock.Mock(run=run, SubprocessError=subprocess.SubprocessError))
            exec(compile(function, "provision-api.sh", "exec"), scope)
            with mock.patch.dict(os.environ, {"DHCP_CONF_FILE": str(conf), "PROVISION_SERVER_IP": "", **env}):
                return scope["get_server_ip"](devices)

    def test_it_is_the_one_on_the_side_of_the_switches(self):
        self.assertEqual(self.propose(["192.0.2.11", "192.0.2.12"]), OOB)
        self.assertEqual(self.propose(["192.0.2.11"], configured=""), OOB)
        self.assertEqual(self.propose(["203.0.113.7"]), OFFICE)
        # One switch without a route, or an IPv6 one, does not decide it.
        self.assertEqual(self.propose(["2001:db8::1", "192.0.2.12"]), OOB)

    def test_a_virtual_address_that_this_server_holds_stays(self):
        # It is ours at the moment, in the network of the switches or on the other side.
        for chosen, wanted in (("192.0.2.100", "192.0.2.100"), ("198.51.100.100", OOB)):
            self.assertEqual(self.propose(["192.0.2.11"], own=(OFFICE, OOB, chosen), configured=chosen), wanted)

    def test_an_address_that_is_not_ours_was_set_by_somebody(self):
        for chosen in ("nfa.example.net", "203.0.113.80"):
            self.assertEqual(self.propose(["192.0.2.11"], configured=chosen), chosen)
        self.assertEqual(self.propose(["192.0.2.11"], PROVISION_SERVER_IP=OFFICE), OFFICE)

    def test_without_a_route_it_stays_as_it_was(self):
        self.assertEqual(self.propose(["192.0.2.11"], routes={}), OFFICE)
        self.assertEqual(self.propose([]), OFFICE)
        self.assertEqual(self.propose([], configured=""), OFFICE)
        self.assertEqual(self.propose(["192.0.2.11"], own=(), configured=""), "127.0.0.1")
        # A bridge of the container's host answers with an address of its own.
        self.assertEqual(self.propose(["192.0.2.11"], routes={"192.0.2.": "172.17.0.1"}), OFFICE)


class InstallerAddressTests(unittest.TestCase):
    def test_a_link_local_address_is_the_last_choice(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        start = installer.index("first_usable_ipv4() {")
        function = installer[start:installer.index("\n}\n", start) + 3]
        shown = installer[installer.index("_web_address=$("):]
        shown = shown[:shown.index("\n", shown.index("Web interface: http")) + 1]
        self.assertNotIn("hostname -I", installer.replace(function, "").replace(shown, ""))
        for addresses, wanted in (("169.254.0.2 192.0.2.5 172.17.0.1 ", "192.0.2.5"), ("192.0.2.5 169.254.0.2", "192.0.2.5"),
                                  ("2001:db8::5 198.51.100.7", "198.51.100.7"), ("169.254.0.2 169.254.0.3", "169.254.0.2"),
                                  ("2001:db8::5", ""), ("", "")):
            with self.subTest(addresses=addresses):
                answer = subprocess.run(["bash", "-ec", 'set -o pipefail; hostname() { echo "$ADDRESSES"; }\n' + function
                                         + 'echo "$(first_usable_ipv4)"\n' + shown],
                                        env=dict(os.environ, ADDRESSES=addresses), capture_output=True, text=True, timeout=20)
                self.assertEqual((answer.returncode, answer.stdout.split("\n")[0], answer.stderr), (0, wanted, ""))
                self.assertIn(f"Web interface: http://{wanted or ('[2001:db8::5]' if ':' in addresses else 'localhost')}\n", answer.stdout)


if __name__ == "__main__":
    unittest.main()
