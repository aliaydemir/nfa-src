#!/usr/bin/env python3
"""When a problem began and when it ended, as events of the Timeline.

A report says what is wrong now. Since when stood on no page: only the alerts
kept it, for those who have Slack, and they do not show it. What is open is
kept per switch in one file between two runs.

A part that is not in a sample is neither repaired nor broken: its problem
stays open until the part is seen again. After three complete samples without
it, as in the alerts, there is no such part any more. A problem begins once,
gets critical once and ends once, however often a value crosses its limit.

What a version looks at for the first time began at an unknown time as well: the
file names the kinds of parts that it knows.
"""

import json
import os

import analysis_events

STATE_FILE = "monitor-results/open-problems.json"
SAMPLES_WITHOUT_A_PART = 3
_RANK = {"warning": 1, "critical": 2}
# Kinds that a file does not know which names none: it is of 0.1.85 or before
_LATER_KINDS = {"service"}


def changes(before, found, good, complete, unread=(), calm=1, unknown=()):
    """The open problems of one switch after a sample, and what changed.

    ``before`` and the result are {part: {"severity", "text", "absent"}}, None
    for a switch that is looked at for the first time: what is wrong with it
    began at an unknown time. "severity" is the worst since it began, "now"
    that of this sample. ``found`` is {part: (severity, text)}, ``good``
    the parts the sample shows to be all right, ``complete`` the kinds (the
    first word of a part) of which it lists every part, ``unread`` the parts
    it lists without a reading. A problem ends after ``calm`` good samples in a
    row. The kinds in ``unknown`` were not looked at before. Changes are
    (part, severity or "", text).
    """
    first = before is None
    kept, changed = {}, []
    for part, (severity, text) in found.items():
        told = (before or {}).get(part, {}).get("severity")
        if _RANK[severity] > _RANK.get(told, 0):
            told = severity
            if not first and part.partition(" ")[0] not in unknown:
                changed.append((part, severity, text))
        kept[part] = {"severity": told, "text": text, "now": severity}
    for part, was in (before or {}).items():
        if part in found:
            continue
        if part in good:
            quiet = int(was.get("quiet") or 0) + 1
            if quiet >= calm:
                changed.append((part, "", "is all right again"))
            else:
                kept[part] = {**was, "quiet": quiet, "now": None}
            continue
        absent = int(was.get("absent") or 0) + (part.partition(" ")[0] in complete and part not in unread)
        if absent >= SAMPLES_WITHOUT_A_PART:
            changed.append((part, "", "is no longer reported"))
        else:
            kept[part] = {**was, "absent": absent, "now": None}
    return kept, changed


def _read(path):
    """The hosts of the file and the kinds it knows; None for one that names no kinds."""
    try:
        with open(path, encoding="utf-8") as handle:
            stored = json.load(handle)
        kinds = stored.get("kinds")
        return {host: parts for host, parts in stored["hosts"].items()
                if isinstance(parts, dict) and all(isinstance(was, dict) for was in parts.values())}, None if kinds is None else set(kinds)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, set()


def open_parts(path):
    """{switch: its open problems} of the last run."""
    return _read(path)[0]


def update(samples, expected_hosts, path=STATE_FILE, calm=1, at=None):
    """Take the samples of this run into the file; returns the changes per switch.

    ``samples`` is {switch: (found, good, complete, unread)}. A switch that was
    not looked at keeps what is open, one that left the inventory is forgotten.
    With ``at``, the time of the samples, a part has its first and its last look
    of those in a row: the messages want two of them.
    """
    hosts, kinds = _read(path)
    changed = {}
    seen = {part.partition(" ")[0] for found, good, complete, *_unread in samples.values() for part in (*found, *good, *complete)}
    unknown = _LATER_KINDS if kinds is None else seen - kinds
    for host in {**hosts, **samples}:
        before = hosts.get(host) or {}
        hosts[host], changed[host] = changes(hosts.get(host), *samples.get(host, ({}, (), ())), calm=calm, unknown=unknown)
        for part in samples[host][0] if at is not None and host in samples else ():
            was = before.get(part) or {}
            hosts[host][part]["looks"] = [(was.get("looks") or [at])[0] if was.get("now") else at, at]
    expected = set(expected_hosts or ())
    if expected:
        hosts = {host: parts for host, parts in hosts.items() if host in expected}
    analysis_events._atomic_write(path, json.dumps(
        {"version": 1, "kinds": sorted(seen | (kinds or set())), "hosts": hosts}, separators=(",", ":")) + "\n")
    return {host: found for host, found in changed.items() if found}
