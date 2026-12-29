#!/usr/bin/env python3
"""When a problem began and when it ended, as events of the Timeline.

A report says what is wrong now. Since when stood on no page: only the alerts
kept it, for those who have Slack, and they do not show it. What is open is
kept per switch in one file between two runs.

A part that is not in a sample is neither repaired nor broken: its problem
stays open until the part is seen again. After three complete samples without
it, as in the alerts, there is no such part any more. A problem begins once,
gets critical once and ends once, however often a value crosses its limit.
"""

import json
import os

import analysis_events

STATE_FILE = "monitor-results/open-problems.json"
SAMPLES_WITHOUT_A_PART = 3
_RANK = {"warning": 1, "critical": 2}


def changes(before, found, good, complete, unread=()):
    """The open problems of one switch after a sample, and what changed.

    ``before`` and the result are {part: {"severity", "text", "absent"}}, None
    for a switch that is looked at for the first time: what is wrong with it
    began at an unknown time. "severity" is the worst since it began, "now"
    that of this sample. ``found`` is {part: (severity, text)}, ``good``
    the parts the sample shows to be all right, ``complete`` the kinds (the
    first word of a part) of which it lists every part, ``unread`` the parts
    it lists without a reading. Changes are (part, severity or "", text).
    """
    first = before is None
    kept, changed = {}, []
    for part, (severity, text) in found.items():
        told = (before or {}).get(part, {}).get("severity")
        if _RANK[severity] > _RANK.get(told, 0):
            told = severity
            if not first:
                changed.append((part, severity, text))
        kept[part] = {"severity": told, "text": text, "now": severity}
    for part, was in (before or {}).items():
        if part in found:
            continue
        if part in good:
            changed.append((part, "", "is all right again"))
            continue
        absent = int(was.get("absent") or 0) + (part.partition(" ")[0] in complete and part not in unread)
        if absent >= SAMPLES_WITHOUT_A_PART:
            changed.append((part, "", "is no longer reported"))
        else:
            kept[part] = {**was, "absent": absent, "now": None}
    return kept, changed


def _read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            hosts = json.load(handle)["hosts"]
        return {host: parts for host, parts in hosts.items()
                if isinstance(parts, dict) and all(isinstance(was, dict) for was in parts.values())}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def update(samples, expected_hosts, path=STATE_FILE):
    """Take the samples of this run into the file; returns the changes per switch.

    ``samples`` is {switch: (found, good, complete, unread)}. A switch that was
    not looked at keeps what is open, one that left the inventory is forgotten.
    """
    hosts = _read(path)
    changed = {}
    for host in {**hosts, **samples}:
        hosts[host], changed[host] = changes(hosts.get(host), *samples.get(host, ({}, (), ())))
    expected = set(expected_hosts or ())
    if expected:
        hosts = {host: parts for host, parts in hosts.items() if host in expected}
    analysis_events._atomic_write(path, json.dumps({"version": 1, "hosts": hosts}, separators=(",", ":")) + "\n")
    return {host: found for host, found in changed.items() if found}
