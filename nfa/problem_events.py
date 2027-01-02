#!/usr/bin/env python3
"""Faults that a page shows and the Timeline did not: when each began and when it ended.

A broken MLAG pair, a cable in the wrong port, a link that went down, a port that the switch
itself has shut, the ends of a link that differ, a port without a VLAN of its configuration, a maintenance mode,
a switch that does otherwise than its configuration says,
optics at their limits, packets that a port discards, an address that two machines have, a loop
and a critical segment of EVPN Multihoming. Each stood on its own page as it is
now; since when, no page could say. This runs when the analyses of a scan are done and
reads what they have written. What is open is kept by open_problems, one file for each kind.
"""

import json
import os
import re
import sys
from pathlib import Path

import analysis_events
import lldp_report
import open_problems
from not_as_configured import CHECKS as OWN_CHECKS
from collection_freshness import read_asset_snapshot


def _load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        return document if isinstance(document, dict) else {}
    except (OSError, ValueError):
        return {}


def _by_switch(rows, kind, judge):
    """The samples of open_problems from rows with a device and a port; ``judge`` gives
    (severity, text) for a fault, True for a good port and None for one without a reading."""
    samples = {}
    for device, port, row in rows:
        found, good, _complete, unread = samples.setdefault(device, ({}, set(), {kind}, set()))
        verdict, part = judge(port, row), f"{kind} {port}"
        if verdict is True:
            good.add(part)
        elif verdict:
            found[part] = verdict
        else:
            unread.add(part)
    return samples


def mlag_pairs(results, _lldp):
    summary = _load(results / "summary/evpn-mh-summary.json")
    samples = {}
    for host in summary.get("mlag_read") or ():
        pair = next((pair for pair in summary.get("mlag_open") or () if host in pair["switches"]), None)
        samples[host] = ({"mlag pair": (pair["severity"], f"{' / '.join(pair['switches'])}: {pair['cause']}")} if pair else {},
                         {"mlag pair"}, set(), set())
    return samples, summary.get("generated_at")


def cables(_results, lldp):
    try:
        report = lldp_report.load_lldp_report(lldp / "lldp_results.ini")
    except (OSError, ValueError):
        return {}, None

    def judge(port, row):
        if row.status == "Pass":
            return True
        if row.status != "Fail" or row.port_status == "DOWN" or row.ambiguity:
            return None     # no neighbor heard, a link that is down, or two of them
        place = lambda device, port: "nothing" if device in ("", "None", "N/A") else f"{device} {port}"
        return "warning", f"{port} goes to {place(row.actual_device, row.actual_port)}, the design says {place(row.expected_device, row.expected_port)}"

    return _by_switch(((row.local_device, row.local_port, row) for row in report.rows), "cable", judge), report.created_at.timestamp()


# A server that is silent is told for this long: the image that installed it can have spoken, and its own system does not
SPOKEN_SECONDS = 7 * 86400


def lost_links(results, lldp, inventory=()):
    """A link of the design that was up and is down in two scans. A port that never was up is none of them:
    nobody has plugged its cable yet. Nor is one that its switch holds down, which has an event of its own."""
    try:
        report = lldp_report.load_lldp_report(lldp / "lldp_results.ini")
    except (OSError, ValueError):
        return {}, None
    at, path = report.created_at.timestamp(), results / "open-link-down-since.json"
    before, first = _load(path), {}
    never, mute = {}, {}
    # A server that has spoken LLDP and is silent at a port with a link hangs, or something else is plugged there
    spoke, heard = _load(results / "plan-links.json").get("spoke") or {}, {}
    switches = {str(name).casefold().partition(".")[0] for name in inventory}
    # Under no name: the first look of all. NFA has not seen a link up that was down before it
    since = {"": {"first": (before.get("") or {}).get("first") or at}}
    ports = _load(lldp / "lldp_neighbors.json").get("ports") or {}
    lit = set()

    def has_an_end(device, port):
        """Whether the optics call the port Down: it had a link once, or gets enough light for one. Somebody is at the other end."""
        if not lit:     # read once, and only where a cable of the plan is missing. None: it was read, and no port is down
            lit.update({None}, ((name, interface) for name, interface, row in _export(results, "optical")[0] if str(row.get("health")).lower() == "down"))
        return (device, port) in lit

    cages = {}

    def has_a_cable(device, port):
        """Whether a module is in the cage of a port that nobody has shut. Of a copper cable no light tells."""
        if device not in cages:
            try:
                text = (results / "optical-data" / f"{device}_optical.txt").read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            cages[device] = {block.split(None, 1)[0]: "No transceiver data" not in block and re.search("copper", block, re.I) for block in text.split("--- Interface:")[1:] if block.strip()}
        return bool(cages[device].get(port)) and not ((ports.get(device) or {}).get(port) or {}).get("admin_down")

    def judge(port, row):
        device = row.local_device
        was = (before.get(device) or {}).get(port)        # 0 for a link that was up, else when it was first seen down
        entry = (ports.get(device) or {}).get(port) or {}
        silent = row.actual_device in ("", "None", "N/A", "Unknown")       # the firmware of a network card speaks without a name, whatever its server does
        last = (spoke.get(device) or {}).get(port) if silent else at
        if last and at - last < SPOKEN_SECONDS:
            heard.setdefault(device, {})[port] = last
        if row.port_status == "UP":
            since.setdefault(device, {})[port] = 0
            if port not in heard.get(device, {}) and row.status == "No-Info" and silent and row.expected_device.casefold().partition(".")[0] not in switches:
                mute.setdefault(device, []).append(port)
            return True
        if was is None:
            if row.port_status == "DOWN" and entry.get("never_up") and not entry.get("shut_by") and not has_an_end(device, port) and not (
                    has_a_cable(device, port) and has_a_cable(row.expected_device, row.expected_port)):
                never.setdefault(device, []).append(port)
            return None
        down = row.port_status == "DOWN" and not entry.get("shut_by")
        since.setdefault(device, {})[port] = was or (at if down else 0)
        if not down or not was:
            return None
        first[device.casefold(), port] = was
        return "warning", f"{port} is down, the design has {row.expected_device} {row.expected_port} there" + (
            ": administratively down on the switch" if entry.get("admin_down") else "")

    samples = _by_switch(((row.local_device, row.local_port, row) for row in report.rows
                          if row.expected_device not in ("", "None", "N/A")), "link", judge)
    analysis_events._atomic_write(path, json.dumps(since, separators=(",", ":")) + "\n")
    # For the start page and the messages: the cables of the plan that nobody has ever plugged, and the servers of it that
    # are there and do not speak LLDP. No fault of today; the pages of the cabling show them as before
    analysis_events._atomic_write(results / "plan-links.json", json.dumps(
        {"created": at, "never_connected": never, "without_lldp": mute, "spoke": heard}, separators=(",", ":")) + "\n")
    return samples, at, first


# These hold ports back after a start of the switch (startup-delay, init-delay): 180 seconds as a rule
STARTING, STARTING_SECONDS = ("FRR", "MLAG", "link tracking"), 300


def shut_ports(results, lldp):
    report = _load(lldp / "lldp_neighbors.json")
    try:
        at = os.path.getmtime(lldp / "lldp_neighbors.json")
    except OSError:
        return {}, None
    path = results / "open-port-shut-starting.json"
    before, held = _load(path), {}

    def judge(port, row):
        device, port = port
        if row.get("shut_by") in STARTING:
            first = held.setdefault(device, {})[port] = (before.get(device) or {}).get(port, at)
            if at - first < STARTING_SECONDS:
                return None
        return ("critical", f"{port} was shut by the switch: {row['shut_by']}") if row.get("shut_by") else True

    samples, known = {}, open_problems.open_parts(results / "open-port-shut.json")
    for device, ports in (report.get("ports") or {}).items():
        sample = _by_switch(((device, port, row) for port, row in ports.items()), "port",
                            lambda port, row, device=device: judge((device, port), row))
        # A switch that nobody has looked at before, and a port of it that is held: it may have been for weeks. The next scan is its first
        samples.update({name: parts for name, parts in sample.items() if name in known or not parts[3]})
    analysis_events._atomic_write(path, json.dumps(held, separators=(",", ":")) + "\n")
    return samples, at


def _export(results, name):
    report = _load(results / f"export/{name}.json")
    return [(row.get("device"), row.get("interface"), row) for row in report.get("rows") or ()], report.get("generated_at")


def optics(results, _lldp):
    def judge(port, row):
        health = str(row.get("health")).lower()
        if health in ("excellent", "good"):
            return True
        return (health, f"{port}: {row.get('anomalies') or 'at its limits'}") if health in ("warning", "critical") else None

    rows, at = _export(results, "optical")
    return _by_switch(rows, "optic", judge), at


def discards(results, _lldp):
    def judge(port, row):
        lost, least = row.get("loss_delta"), ""
        if lost is None and row.get("loss_minimum"):      # a counter that began again with a reboot, or one of the two that was not read
            lost, least = row["loss_minimum"], "at least "
        if not isinstance(lost, int):
            return None
        # The report has a loss in a lossless class alone
        return ("critical", f"{port} discarded {least}{lost:,} packet{'s'[:lost != 1]}") if lost > 0 and row.get("signal") == "loss" else True

    rows, at = _export(results, "pfc-ecn")
    return _by_switch(rows, "discards", judge), at


def _fabric_check(checks, state, tell):
    """Fabric Check keeps a check open until it was read again: what it does not list any more is over."""
    def read(results, lldp):
        summary = _load(results / "summary/fabric-check-summary.json")
        waits = {(kind, *end) for kind, ends in summary.get("open_checks") or () for end in ends}
        once = {("vlan-missing", host, port) for host, port, _since in summary.get("vlans_seen") or ()}      # the next scan says it
        once |= {("maintenance-mode", host, unit) for host, unit, _since in summary.get("maintenance_seen") or ()}
        waits |= once
        wiring = _load(lldp / "lldp_neighbors.json"); ports, neighbors = wiring.get("ports") or {}, wiring.get("neighbors") or {}
        samples = {device: ({}, set(), set(checks), set()) for device in ports}
        def compared(kind, device, port):
            # A link that is down, or whose other end was not read, was not repaired
            if kind == "maintenance-mode":
                return device in (wiring.get("maintenance") or {})
            if kind == "vlan-missing":      # a bond has no state in "ports"
                return port in (((wiring.get("bridge_vlans") or {}).get(device) or {}).get("checked") or ())
            other = str(((neighbors.get(device) or {}).get(port) or {}).get("device"))
            return str((ports[device].get(port) or {}).get("oper")).upper() != "DOWN" and other in samples
        for row in _load(results / "export/fabric-check.json").get("rows") or ():
            a, b = ([row.get(f"{name}_{end}") for name in ("device", "port", "value")] for end in "ab")
            for (device, port, value), other in ((a, b), (b, a)):
                if row.get("check") in checks and device in samples:
                    samples[device][0][f"{row['check']} {port}"] = (row["severity"], tell(row, port, value, *other))
        known, names = open_problems.open_parts(results / state), {device.casefold(): device for device in samples}
        for kind, host, port in waits:
            # The first look at a switch: a VLAN counts at the second one, and of a link one end was not read. Both can be weeks old
            if kind in checks and host in names and names[host] not in known:
                if (kind, host, port) in once:      # it is on no page yet, and may be there again: the next scan is the first look
                    samples.pop(names[host], None)
                elif names[host] in samples:
                    samples[names[host]][0].setdefault(f"{kind} {port}", ("critical", f"{port}: from before the first look"))
        for device, open_parts in known.items():
            for part in open_parts if device in samples else ():
                found, good, _complete, unread = samples[device]
                if part not in found:
                    kind, _, port = part.partition(" ")
                    vlans = (wiring.get("bridge_vlans") or {}).get(device)
                    if kind == "vlan-missing" and "ports" in (vlans or ()) and port not in vlans["ports"]:
                        continue        # it is no port of the bridge any more
                    (good if (kind, device.casefold(), port) not in waits and compared(kind, device, port) else unread).add(part)
        return samples, summary.get("generated_at")
    return read


def _shared(kinds, found, read, state):
    """The samples of faults that several switches have together. ``found``: (switch, part, severity, text) of each. One that
    is not among them any more is over when all of its switches were read; their names stand in its text."""
    samples, known = {host: ({}, set(), set(kinds), set()) for host in read}, open_problems.open_parts(state)
    for host, part, severity, text in found:
        samples.setdefault(host, ({}, set(), set(kinds), set()))[0][part] = (severity, text)
    for host, parts in known.items():
        for part, was in parts.items() if host in samples else ():
            if part not in samples[host][0]:
                words = set(re.split(r"[\s,()]+", was.get("text") or ""))
                samples[host][1 if (words & {*known, *samples}) <= set(read) else 3].add(part)
    return samples


def addresses(results, _lldp):
    """An IP address that two machines answer for, and a MAC address at a server port of two switches."""
    summary = _load(results / "summary/duplicate-summary.json")
    found = [(switch, f"address {name}", "critical", "two machines have it" + (f": {', '.join(at['ports'])}" if at["ports"] else ""))
             for name, at in (summary.get("active_ip_places") or {}).items() for switch in at["switches"]]
    for item in summary.get("open_macs") or ():
        text = (item["macs"][0] + (f" (+{item['count'] - 1} more)" if item["count"] > 1 else "") + f" in {', '.join(item['vlans'])} is at "
                + " and at ".join(" ".join(place) for place in item["places"]))
        found += [(switch, f"mac {port}", "critical", text) for switch, port in item["places"]]
    read = summary.get("fdb_read")
    return (_shared(("address", "mac"), found, read, results / "open-address-twice.json"), summary.get("generated_at")) if read is not None else ({}, None)


def loops(results, _lldp):
    summary = _load(results / "summary/duplicate-summary.json")
    return _shared(("loop",), [(switch, "loop loop", "critical", f"{loop['macs']} MACs of {', '.join(loop['vlans'][:3])} move between {', '.join(loop['switches'])}")
                    for loop in summary.get("open_loops") or () for switch in loop["switches"]],
                   summary.get("loops_read") or (), results / "open-loop-seen.json"), summary.get("generated_at")


def segments(results, _lldp):
    summary = _load(results / "summary/evpn-mh-summary.json")
    samples = _shared(("segment",), [(switch, f"segment {row['bond']}", "critical", f"{row['bond']}: {row['cause']} ({', '.join(row['switches'])}, {row['esi']})")
                       for row in summary.get("es_open") or () for switch in row["switches"]],
                      summary.get("es_read") or (), results / "open-segment-critical.json")
    for host, parts in open_problems.open_parts(results / "open-segment-critical.json").items():
        for part, was in parts.items() if host in samples else ():
            if part in samples[host][1] and any(esi in was["text"] for esi in summary.get("es_unread") or ()):
                samples[host][1].discard(part)
                samples[host][3].add(part)
    return samples, summary.get("generated_at")


def disagreements(results, _lldp):
    """What one switch has configured otherwise than the others, or two have that one alone may have."""
    summary = _load(results / "summary/fabric-check-summary.json")
    found = [(device, f"config {name}", "critical", detail) for device, name, detail in summary.get("disagreements") or ()]
    return (_shared(("config",), found, summary["configs_read"], results / "open-config-disagrees.json"), summary.get("generated_at")) if "configs_read" in summary else ({}, None)


def not_as_configured(results, _lldp):
    """What a switch does otherwise than its own configuration says."""
    summary = _load(results / "summary/fabric-check-summary.json")
    if "own_read" not in summary:
        return {}, None
    samples, known = {device: ({}, set(), {"own"}, set()) for device in summary["own_read"]}, open_problems.open_parts(results / "open-not-as-configured.json")
    for check, device, name, severity, text in summary["own_faults"]:
        if device in samples:
            samples[device][0][f"own {name}"] = (severity, f"{OWN_CHECKS[check][0]}: {text}")
    for device in list(samples):
        samples[device][1].update(known.get(device, {}).keys() - samples[device][0].keys())
        # Seen once it is on no page yet. In the first look at a switch it may have been there for weeks: the next scan is the first one then
        if device not in known and any(host == device.casefold() for _check, host, _name, _since in summary["own_seen"]):
            del samples[device]
    return samples, summary.get("generated_at"), {tuple(ends[0]): since or summary["generated_at"] for check, ends, since in summary["open_since"] if check in OWN_CHECKS}


LINK = {"mtu-mismatch": "MTU", "speed-mismatch": "speed", "fec-mismatch": "FEC", "autoneg-mismatch": "auto-negotiation"}
links = _fabric_check(LINK, "open-link-differs.json", lambda row, port, value, device, other, theirs:
                      f"{port} has {LINK[row['check']]} {value}, {device} {other} has {theirs}")
lost_vlans = _fabric_check(("vlan-missing",), "open-vlan-missing.json", lambda row, port, *_: f"{port}: {row['detail']}")
maintenance = _fabric_check(("maintenance-mode",), "open-maintenance-mode.json", lambda row, *_: row["detail"])


# domain of the Timeline, who reads it, (kind of event when it begins, when it ends), what is said of a part that is well again
KINDS = (("mlag", mlag_pairs, ("mlag-broken", "mlag-recovered"), "the MLAG pair"),
         ("cables", cables, ("cable-wrong", "cable-right"), "{port}"),
         ("cables", shut_ports, ("port-shut", "port-open"), "{port}"),
         ("cables", lost_links, ("link-down", "link-up"), "{port}"),
         ("fabric-check", links, ("link-differs", "link-matches"), "the {what} of {port}"),
         ("fabric-check", lost_vlans, ("vlan-missing", "vlan-back"), "{port}"),
         ("fabric-check", maintenance, ("maintenance-mode", "maintenance-over"), "the maintenance mode"),
         ("fabric-check", disagreements, ("config-disagrees", "config-agrees"), "{port}"),
         ("fabric-check", not_as_configured, ("not-as-configured", "as-configured"), "{port}:"),
         ("optical", optics, ("optics-degraded", "optics-recovered"), "{port}"),
         ("pfc-ecn", discards, ("discards", "discards-ended"), "{port}: no more discards, it"),
         ("duplicate", addresses, ("address-twice", "address-once"), "{port}"),
         ("duplicate", loops, ("loop-seen", "loop-over"), "the loop"),
         ("evpn-mh", segments, ("segment-critical", "segment-recovered"), "the segment of {port}"))
# A port that drops a packet now and then discards all the time
CALM = {"discards": 3, "address-twice": 3, "loop-seen": 3}
OVER = {"link-down": "is up again", "not-as-configured": "the switch is as configured again", "maintenance-mode": "is over", "loop-seen": "is over"}
TOGETHER = 5


def _events(device, began, ended, name, at, changed, first=None):
    """One event for each part, and one for all of a switch when they are more than five. *first*: when a port was seen so, if earlier."""
    events, texts = [], {}
    together = {}
    for part, severity, text in changed:
        if not severity and began in OVER:
            text = text.replace("is all right again", OVER[began])
        kind, _, port = part.partition(" ")
        together.setdefault((bool(severity), port), []).append((severity, text if severity else f"{name.format(port=port, what=LINK.get(kind))} {text}"))
    for (_begins, port), rows in together.items():
        texts.setdefault(min(severity for severity, _text in rows), []).append((port, "; ".join(text for _severity, text in rows)))
    for severity, parts in texts.items():
        seen = {port: first.get((device.casefold(), port), at) if severity and first else at for port, _text in parts}
        if len(parts) > TOGETHER:
            parts = [(f"{len(parts)} {'addresses' if began == 'address-twice' else 'ports'}", "; ".join(text for _port, text in parts[:3]) + f" (+{len(parts) - 3} more)")]
            seen = {parts[0][0]: min(seen.values())}
        events += [{"ts": int(seen[port]), "severity": severity or "info", "device": device, "object": port,
                    "kind": began if severity else ended, "detail": text} for port, text in parts]
    return events


def run(results, lldp, expected):
    results, lldp = Path(results), Path(lldp)
    for domain, read, (began, ended), name in KINDS:
        samples, at, *first = read(results, lldp, expected) if read is lost_links else read(results, lldp)
        if at is None:
            continue    # there is no such report
        # A VLAN is told at the second look, and was missing at the first: the time that Fabric Check gives for it
        first = first[0] if first else {tuple(end): since for kind, ends, since in _load(results / "summary/fabric-check-summary.json").get("open_since") or ()
                                        if kind == began and since for end in ends}
        events = []
        for device, changed in open_problems.update(samples, expected, results / f"open-{began}.json", CALM.get(began, 1), at=int(at)).items():
            events += _events(device, began, ended, name, at, changed, first)
        analysis_events.publish_events(results, domain, events)


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    statuses, _mtime, _available = read_asset_snapshot(os.environ.get("NFA_ASSETS_FILE") or str(here / "assets.ini"))
    run(here / "monitor-results", here / "lldp-results", statuses)
    sys.exit(0)
