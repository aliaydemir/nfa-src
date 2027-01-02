"""What the lines of a switch's log say together and none of them says alone."""

import re

# What a server that restarts makes its switch write: one line for each link of its bond, and one for the last of them
LOST_BY_A_BOND = re.compile(r"\blink status definitely down\b|\brunning without any active interface\b", re.I)


def at_once(down, lines_at_least=8, seconds=1800):
    """*down*, [(when, line)] of one switch, in two parts: the times when servers went together, each a list of its own,
    and the other lines. Eight lines within half an hour, and of three servers: one that reboots writes a line for each
    of its cables and tenants, and the report has room for twenty."""
    def server(line):
        peer = re.search(r"neighbor ([^\s(]+)(?:\((?!Unknown\))([^)]+)\))?", line)
        if peer:        # its name: it can have an address for each tenant, or a session on each cable. Else its port
            return peer[2] or (peer[1] if re.match(r"[\d.]+$|.*:", peer[1]) else peer[1].partition(".")[0])
        bond = re.match(r"kernel: (?!swp\d)([^\s:]+): ", line)
        return bond[1] if bond else re.search(r"\bswp\w+", line)[0]
    times = []
    for at, line in sorted(down, key=lambda row: row[0]):
        if not times or at - times[-1][0][0] > seconds:
            times.append([])
        times[-1].append((at, line))
    together = [lines for lines in times if len(lines) >= lines_at_least and len({server(line) for _at, line in lines}) >= 3]
    return together, [row for lines in times if lines not in together for row in lines]
