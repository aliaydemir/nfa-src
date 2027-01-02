#!/usr/bin/env python3
"""The first DHCP pool of an installation has the mask and the router of its server.

It was the first 24 bits of the address, with .1 as the router, on every network. A server with
10.0.0.80/26 offered 10.0.0.210 once somebody pressed Start, and the scan that runs by itself tried
240 addresses of other networks. DNS server and domain were guesses as well, .1 and example.com.
"""

import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

NFA = Path(__file__).resolve().parent
sys.path[:0] = [str(NFA), str(NFA.parent)]

import dhcp_first_pool  # noqa: E402
from nfa import test_dhcp_multi_pool as multi  # noqa: E402


def links(address, interface="eth0", *more):
    """As "ip -j address show" has them, behind the loopback."""
    return [{"ifname": "lo", "addr_info": [{"local": "127.0.0.1", "prefixlen": 8}]},
            *({"ifname": name, "addr_info": [{"family": "inet", "local": own.partition("/")[0], "prefixlen": int(own.partition("/")[2])}]}
              for name, own in ((interface, address), *more))]


def way(router, interface="eth0", **more):
    return {"dst": "default", "gateway": router, "dev": interface, "flags": [], **more}


class FirstPoolTests(unittest.TestCase):
    def pool(self, address, routes, *more):
        """(network, first address, last address, router)"""
        text = "\n".join(dhcp_first_pool.first_pool(address.partition("/")[0], links(address, "eth0", *more), routes))
        network, mask = re.match(r"subnet (\S+) netmask (\S+) \{\n", text).groups()
        addresses = re.search(r"\n  range (\S+) (\S+);", text)
        router = re.search(r"\n  option routers (\S+);", text)
        return str(ipaddress.ip_network(f"{network}/{mask}")), *(addresses.groups() if addresses else (None, None)), router and router.group(1)

    def test_the_network_of_the_server(self):
        for address, router, pool in (
                ("192.168.100.200/24", "192.168.100.1", ("192.168.100.0/24", "192.168.100.210", "192.168.100.249", "192.168.100.1")),
                ("192.168.100.200/24", "192.168.100.254", ("192.168.100.0/24", "192.168.100.210", "192.168.100.249", "192.168.100.254")),
                ("10.20.29.17/22", "10.20.31.254", ("10.20.28.0/22", "10.20.29.210", "10.20.29.249", "10.20.31.254")),
                ("10.1.7.9/16", "10.1.0.1", ("10.1.0.0/16", "10.1.7.210", "10.1.7.249", "10.1.0.1")),
                ("172.16.5.140/25", "172.16.5.254", ("172.16.5.128/25", "172.16.5.210", "172.16.5.249", "172.16.5.254")),
                ("10.0.0.80/26", "10.0.0.65", ("10.0.0.64/26", "10.0.0.90", "10.0.0.121", "10.0.0.65")),
                ("10.0.0.5/28", "10.0.0.1", ("10.0.0.0/28", "10.0.0.6", "10.0.0.9", "10.0.0.1")),
                ("10.0.0.2/30", "10.0.0.1", ("10.0.0.0/30", None, None, "10.0.0.1"))):
            with self.subTest(address):
                self.assertEqual(self.pool(address, [way(router)]), pool)

    def test_what_it_may_give_away(self):
        for bits in range(20, 31):
            for host in (1, 2, 3, 40, 77, 211, 230, 249, 254):
                network = ipaddress.ip_network(f"10.3.4.0/{bits}", strict=False)
                server = network.network_address + host
                if server not in network or server >= network.broadcast_address:
                    continue
                for router in (network.network_address + 1, network.broadcast_address - 1):
                    found, first, last, _router = self.pool(f"{server}/{bits}", [way(str(router))])
                    self.assertEqual(found, str(network))
                    if first is None:
                        self.assertGreater(bits, 27)
                        continue
                    first, last = map(ipaddress.ip_address, (first, last))
                    self.assertTrue(network.network_address < first <= last < network.broadcast_address, (server, first, last))
                    self.assertFalse(first <= server <= last or first <= router <= last, (server, router, first, last))
                    self.assertLess(int(last) - int(first), 40)

    def test_another_address_of_the_server_is_not_given_away(self):
        """The page refused to save the pool that the installation had written."""
        for more, pool in ((("eth0", "10.0.0.240/24"), ("10.0.0.210", "10.0.0.239")), (("eth0", "10.0.0.215/32"), ("10.0.0.216", "10.0.0.249")),
                           (("eth1", "10.9.9.240/24"), ("10.0.0.210", "10.0.0.249"))):
            self.assertEqual(self.pool("10.0.0.80/24", [way("10.0.0.1")], more)[1:3], pool, more)

    def test_the_router_of_this_interface(self):
        """A server has its way out over another network, or none at all."""
        for routes in ([], [way("203.0.113.1", "eth1")], [way("198.51.100.1")]):
            self.assertEqual(self.pool("192.0.2.20/24", routes, ("eth1", "203.0.113.9/24"))[3], None)
        self.assertEqual(self.pool("192.0.2.20/24", [way("192.0.2.254", metric=200), way("192.0.2.1", metric=100)])[3], "192.0.2.1")
        with self.assertRaises(StopIteration):      # an address of somebody else, as behind NAT
            self.pool("192.0.2.20/24", [])
            dhcp_first_pool.first_pool("198.51.100.7", links("192.0.2.20/24"), [])


class TemplateTests(multi.ApiFixture):
    def render(self, address, router, server=None):
        """{"installer": text, "container": text} on a server whose "ip" answers so."""
        answers = {"address": links(address), "route": [way(router)]}
        written = {}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, answer in answers.items():
                (root / name).write_text(json.dumps(answer))
            (root / "ip").write_text(f'#!/bin/bash\n[ "$1 $2" = "-j -4" ] && cat "{folder}/$3"\n')
            (root / "ip").chmod(0o755)
            environment = {**os.environ, "PATH": f"{folder}:{os.environ['PATH']}", "NFA_SRC_DIR": str(multi.ROOT)}
            server = server or address.partition("/")[0]
            entrypoint = multi.shell_function(multi.ENTRYPOINT, "_render_docker_dhcp_config").replace("/home/nfa/nfa/", f"{NFA}/")
            for name, program in (("installer", "export NFA_INSTALL_LIB_ONLY=true NFA_TEST_NO_SUDO=true\n"
                                                f"source '{multi.ROOT / 'install.sh'}'\nPATH='{root}':$PATH\nrender_default_dhcp_config '{root}/conf' {server} '{self.hosts}'"),
                                  ("container", f"{entrypoint}\n_render_docker_dhcp_config '{root}/conf' {server}")):
                ran = subprocess.run(["bash", "-c", "set -e\n" + program], capture_output=True, text=True, env=environment, timeout=60)
                self.assertEqual(ran.returncode, 0, ran.stderr)
                written[name] = (root / "conf").read_text()
        written["container"] = written["container"].replace("/etc/dhcp/dhcpd.hosts", str(self.hosts))
        return written

    def test_both_installations_write_the_network_of_the_server(self):
        for name, conf in self.render("10.0.0.80/26", "10.0.0.65").items():
            with self.subTest(name):
                (pool,), error = self.api["parse_dhcp_pools"](conf)
                self.assertEqual(error, "")
                self.assertEqual([pool[field] for field in ("subnet", "netmask", "range_start", "range_end", "gateway", "dns", "domain")],
                                 ["10.0.0.64", "255.255.255.192", "10.0.0.90", "10.0.0.121", "10.0.0.65", "", ""])
                self.assertEqual(pool["provision_url"], "http://10.0.0.80/cumulus-ztp.sh")

    def test_an_address_of_another_host_says_no_more_than_before(self):
        for name, conf in self.render("10.0.0.80/26", "10.0.0.65", server="203.0.113.7").items():
            with self.subTest(name):
                (pool,), error = self.api["parse_dhcp_pools"](conf)
                self.assertEqual([error, *(pool[field] for field in ("subnet", "netmask", "range_start", "range_end", "gateway"))],
                                 ["", "203.0.113.0", "255.255.255.0", "203.0.113.210", "203.0.113.249", "203.0.113.1"])

    def test_what_stays_empty_is_not_sent(self):
        """A management network without a router could not be saved, and the gateway and example.com went out for the other two."""
        pool = {"name": "Pool-1", "subnet": "10.0.0.64", "netmask": "255.255.255.192", "range_start": "", "range_end": "", "gateway": "", "dns": "", "domain": "",
                "provision_url": "", "lease_time": "172800"}
        normal = self.api["normalize_dhcp_pool"](pool, 0)
        text = self.api["render_dhcp_conf"]([normal], str(self.hosts))
        self.assertEqual(re.findall(r"^  (option \S+)", text[text.index("\nsubnet "):], re.M), [])
        (again,), error = self.api["parse_dhcp_pools"](text)
        self.assertEqual((error, {field: again[field] for field in pool}), ("", pool))
        text = self.api["render_dhcp_conf"]([self.api["normalize_dhcp_pool"]({**pool, "gateway": "10.0.0.65", "dns": "9.9.9.9", "domain": "lab.example"}, 0)], "/x")
        self.assertEqual(re.findall(r"^  option (.*);", text[text.index("\nsubnet "):], re.M), ["routers 10.0.0.65", 'domain-name "lab.example"', "domain-name-servers 9.9.9.9"])
        # A switch in another network than NFA does not reach it without one
        self.api["normalize_dhcp_pool"]({**pool, "provision_url": "http://10.0.0.80/cumulus-ztp.sh"}, 0)
        self.api["normalize_dhcp_pool"]({**pool, "provision_url": "http://10.9.0.80/cumulus-ztp.sh", "gateway": "10.0.0.65"}, 1)
        with self.assertRaisesRegex(ValueError, r"needs a gateway: NFA \(10\.9\.0\.80\) is outside 10\.0\.0\.64/26"):
            self.api["normalize_dhcp_pool"]({**pool, "provision_url": "http://10.9.0.80/cumulus-ztp.sh"}, 1)
        for wrong in ({"gateway": "10.0.0.1"}, {"gateway": "router"}, {"dns": "dns"}, {"domain": 'x"; }'}):
            with self.assertRaises(ValueError):
                self.api["normalize_dhcp_pool"]({**pool, **wrong}, 0)


if __name__ == "__main__":
    unittest.main()
