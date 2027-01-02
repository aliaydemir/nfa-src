"""Whether a port of a switch has ever had a link: a cable that nobody has plugged yet is no fault, and neither is what waits for it.

The kernel counts each change of a carrier since the switch started. It starts with "down", so a port that never had a
link has one change or none, and one that has lost its link has two or more.
"""

import json
from pathlib import Path


def _load(path):
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
        return document if isinstance(document, dict) else {}
    except (OSError, ValueError):
        return {}


def carrier_changes(results, host):
    """{port: changes of its carrier since the switch started}, as the collection of this scan read them."""
    counts = {}
    try:
        lines = (Path(results) / "flap-data" / f"{host}_carrier_transitions.txt").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return counts
    for line in lines:
        port, colon, count = line.strip().partition(":")
        if colon and count.isdecimal():
            counts[port] = int(count)
    return counts


def never_linked(results, host, states=None):
    """The ports of *host* without a link that have had none since it started. *states*: {port: "UP"/"DOWN"} of this
    scan where the caller has them; else those of the last fabric scan count."""
    table = ((_load(Path(results) / "fabric-tables" / f"{host}.json").get("bmc") or {}).get("ports") or {})
    states = {**{port: str(row.get("operstate") or "") for port, row in table.items() if isinstance(row, dict)}, **(states or {})}
    # A bond whose cables have a link and that never came up: LACP does not agree with the other end, and that is there
    plugged = {row.get("master") for row in table.values() if isinstance(row, dict) and row.get("carrier")}
    return {port for port, changes in carrier_changes(results, host).items()
            if changes <= 1 and port not in plugged and states.get(port, "").upper() in ("DOWN", "LOWERLAYERDOWN")}


def addresses(results, host):
    """[(address, interface, VRF)] of *host* in the last fabric scan."""
    return [(row.get("ip"), row.get("interface"), row.get("vrf")) for row in
            _load(Path(results) / "fabric-tables" / f"{host}.json").get("addresses") or () if isinstance(row, dict)]
