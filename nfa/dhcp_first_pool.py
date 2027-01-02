#!/usr/bin/env python3
"""The network of the first DHCP pool, as dhcpd.conf has it: dhcp_first_pool.py SERVER_IP.

An installation knows the address of its server. Mask and router are those that the server uses on
that interface itself: with the first 24 bits and .1 for every network, a /26 had a pool full of
addresses that belong to others. Ends with an error where the address is none of this server.
"""

import ipaddress
import json
import subprocess
import sys

ROOM = 40       # addresses for switches that nobody has entered yet


def dynamic_range(network, taken):
    """(first, last) for new switches near the end of the network, without the *taken* addresses, or None."""
    last = int(network.broadcast_address) - 6
    first = max(last + 1 - min(ROOM, network.num_addresses // 2), int(network.network_address) + 2)
    runs, run = [], []
    for address in range(first, last + 1):
        if address in map(int, taken):
            run = []
            continue
        if not run:
            runs.append(run)
        run.append(address)
    longest = max(runs, key=len, default=[])
    return (ipaddress.IPv4Address(longest[0]), ipaddress.IPv4Address(longest[-1])) if longest else None


def first_pool(server, addresses, routes):
    """The lines up to the router; *addresses* and *routes* as "ip -j" prints them."""
    server = ipaddress.IPv4Address(server)
    interface, prefix = next((link["ifname"], own["prefixlen"]) for link in addresses
                             for own in link.get("addr_info", ()) if own.get("local") == str(server))
    network = ipaddress.ip_interface(f"{server}/{prefix}").network
    routers = [ipaddress.IPv4Address(route["gateway"]) for route in sorted(routes, key=lambda route: route.get("metric", 0))
               if route.get("dst") == "default" and route.get("dev") == interface and route.get("gateway")]
    router = next((router for router in routers if router in network), None)
    # In a large network the pool stays in the neighborhood of the server
    near = ipaddress.ip_interface(f"{server}/{max(prefix, 24)}").network
    own = [ipaddress.IPv4Address(own["local"]) for link in addresses for own in link.get("addr_info", ()) if own.get("local")]
    found = dynamic_range(near, [server, *own, *([router] if router else [])])
    lines = [f"subnet {network.network_address} netmask {network.netmask} {{",
             f"  range {found[0]} {found[1]};" if found else "  # range not configured"]
    return lines + ([f"  option routers {router};"] if router else [])


def _ip(*command):
    return json.loads(subprocess.run(["ip", "-j", "-4", *command], capture_output=True, text=True, check=True, timeout=10).stdout or "[]")


if __name__ == "__main__":
    try:
        print("\n".join(first_pool(sys.argv[1], _ip("address", "show"), _ip("route", "show", "default"))))
    except (IndexError, KeyError, OSError, StopIteration, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"No network of this server for the first DHCP pool: {exc!r}")
