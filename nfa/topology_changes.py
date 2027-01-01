#!/usr/bin/env python3
"""
topology_changes.py - What changed on the map since the earlier scans
====================================================================

DESCRIPTION:
    Both topology generators call record() with the graph they are about to
    write. It compares that graph with the one the map shows now and adds

        generatedEpoch   when this graph was made (seconds, UTC)
        changes          {since, previous, events, dropped}

    to it. The list travels inside topology.js, so the drawing and its
    history can never be two different scans.

    An event is a cable that changed its state between two scans,

        {at, a, aPort, b, bPort, from, to}     ok, missing, nolldp, unexpected
                                               or "" (not on the map)

    or a device that did,

        {at, device, from, to}                 up, unreachable or ""

    `n` counts the changes an event stands for when more than one was folded
    into it. `since` is the time from which the list is complete, `previous`
    the time of the graph this one was compared with.
"""

import json
import os
import re
import time

KEEP_SECONDS = 7 * 86400
MAX_EVENTS = 2000

CABLE_STATES = ("ok", "nolldp", "unexpected", "missing")
DEVICE_STATES = ("up", "unreachable")
# What stays when one scan alone changes more than the list can hold.
_PRIORITY = {"missing": 1, "unexpected": 2, "nolldp": 4}


def cable_state(link):
    """The state the map draws a link in (buildModel in v2-layout.js)."""
    evidence = link.get("is_missing")
    if evidence == "fail":
        return "unexpected"
    ports = (link.get("srcPortStatus"), link.get("tgtPortStatus"))
    if any(str(status).strip().upper() == "DOWN" for status in ports):
        return "missing"
    return {"yes": "missing", "no_lldp": "nolldp"}.get(evidence, "ok")


def _natural(text):
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.casefold())
            for part in re.split(r"(\d+)", str(text)) if part]


def _cables(graph):
    """{identity: (state, ((device, port), (device, port)))}, worst state first."""
    found = {}
    for link in graph.get("links") or []:
        ends = tuple(sorted(
            ((str(link["srcDevice"]), str(link["srcIfName"])),
             (str(link["tgtDevice"]), str(link["tgtIfName"]))),
            key=lambda end: (_natural(end[0]), _natural(end[1]))))
        identity = tuple(sorted((device.casefold(), port) for device, port in ends))
        state = cable_state(link)
        known = found.get(identity)
        if known is None or CABLE_STATES.index(state) > CABLE_STATES.index(known[0]):
            found[identity] = (state, ends)
    return found


def _devices(graph):
    return {str(node["name"]).casefold():
            ("unreachable" if node.get("unreachable") is True else "up", str(node["name"]))
            for node in graph.get("nodes") or []}


def compare(before, after, at):
    """The events that lead from one graph to the next."""
    events = []
    old, new = _devices(before), _devices(after)
    for key in sorted(old.keys() | new.keys(), key=_natural):
        was, now = old.get(key), new.get(key)
        if (was and was[0]) != (now and now[0]):
            events.append({"at": at, "device": (now or was)[1],
                           "from": was[0] if was else "", "to": now[0] if now else ""})
    old, new = _cables(before), _cables(after)
    changed = [key for key in old.keys() | new.keys()
               if (old.get(key) or ("",))[0] != (new.get(key) or ("",))[0]]
    for key in sorted(changed, key=lambda key: [_natural(part) for end in key for part in end]):
        was, now = old.get(key), new.get(key)
        (a, a_port), (b, b_port) = (now or was)[1]
        events.append({"at": at, "a": a, "aPort": a_port, "b": b, "bPort": b_port,
                       "from": was[0] if was else "", "to": now[0] if now else ""})
    return events


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _identity(event):
    if "device" in event:
        return (event["device"].casefold(),)
    return tuple(sorted(((event["a"].casefold(), event["aPort"]),
                         (event["b"].casefold(), event["bPort"]))))


def _valid(event, oldest, now):
    if not isinstance(event, dict):
        return False
    at = _number(event.get("at"))
    if at is None or not oldest < at <= now:
        return False
    names, states = ((("device",), DEVICE_STATES) if "device" in event
                     else (("a", "aPort", "b", "bPort"), CABLE_STATES))
    return (all(isinstance(event.get(name), str) and event[name] for name in names)
            and all(event.get(side) == "" or event.get(side) in states for side in ("from", "to"))
            and (event.get("n") is None or _number(event["n"]) is not None))


def _fold(events, now):
    """One event an hour for what is a day old, one a day beyond that.

    A port that flaps at every scan would otherwise push every other change
    out of the list.
    """
    kept, open_events = [], {}
    for event in sorted(events, key=lambda event: event["at"]):
        width = 3600 if now - event["at"] < 86400 else 86400
        slot = (_identity(event), width, int(event["at"] // width))
        first = open_events.get(slot)
        if first is None:
            first = open_events[slot] = dict(event)
            kept.append(first)
            continue
        first.update(at=event["at"], to=event["to"], n=first.get("n", 1) + event.get("n", 1))
    return kept


def read_graph(path):
    """(graph, time of the file) of an earlier run, or (None, 0)."""
    try:
        with open(path, encoding="utf-8") as handle:
            source = handle.read()
            modified = os.fstat(handle.fileno()).st_mtime
        graph = json.loads(source[source.index("{"):source.rindex("}") + 1])
    except (OSError, ValueError):
        return None, 0
    return (graph, modified) if isinstance(graph, dict) and graph.get("nodes") else (None, 0)


def history(before, modified, after, now):
    """The `changes` of `after`, the graph that replaces `before`."""
    if not before:
        # Nothing to compare with: the list starts here.
        return {"since": now, "previous": 0, "events": []}
    previous = _number(before.get("generatedEpoch")) or int(modified)
    previous = min(previous, now)
    earlier = before.get("changes") if isinstance(before.get("changes"), dict) else {}
    oldest = now - KEEP_SECONDS
    events = [event for event in earlier.get("events") or [] if _valid(event, oldest, now)]
    since = _number(earlier.get("since"))
    since = max(oldest, previous if since is None else min(since, now))

    fresh = compare(before, after, now)
    if "notOnMap" not in before:
        # Made by a version that drew no endpoint of the plan: they were there, and are no news
        new = {str(node["name"]).casefold() for node in after.get("nodes") or [] if node.get("managed") is False} - _devices(before).keys()
        fresh = [event for event in fresh if not (event["from"] == "" and new.intersection(
            str(event.get(end)).casefold() for end in ("device", "a", "b")))]
    fresh.sort(key=lambda event: 0 if "device" in event else _PRIORITY.get(event["to"], 3))
    dropped = max(0, len(fresh) - MAX_EVENTS)
    fresh = fresh[:MAX_EVENTS]
    older = sorted(_fold(events, now), key=lambda event: -event["at"])
    room = MAX_EVENTS - len(fresh)
    if dropped:
        since = now
    elif len(older) > room:
        since = max(since, older[room]["at"])
    changes = {"since": int(since), "previous": int(previous), "events": fresh + older[:room]}
    if dropped:
        changes["dropped"] = dropped
    return changes


def record(graph, published, now=None):
    """Date the graph and add what changed since the published one.

    The history is an addition to the map: whatever is wrong with the earlier
    file, the new graph is written.
    """
    now = int(time.time() if now is None else now)
    graph["generatedEpoch"] = now
    try:
        before, modified = read_graph(published)
        graph["changes"] = history(before, modified, graph, now)
    except Exception as exc:
        print(f"[WARN] Could not compare the map with the previous one: {exc}")
        graph["changes"] = {"since": now, "previous": 0, "events": []}
