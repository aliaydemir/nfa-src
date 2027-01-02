#!/usr/bin/env python3
"""Which bays for a power supply are empty on purpose.

No release of Cumulus Linux says it. A supply that was pulled, or that died, looks like one that
never was there, so the fan of an empty bay was critical for good. NFA remembers each bay that had a
supply. One that never had any is a warning of the Hardware page, and no message goes out. One whose
supply is gone is critical as before.

A server that was updated has no memory of the time before: an empty bay stays critical there until
an admin marks it on the Hardware page (tracking.yaml).
"""

import json
import re
from pathlib import Path

if __package__:
    from .hardware_environment import ABSENT_STATES, parse_platform_environment
    from .hardware_fans import evaluate_fan_health
    from .tracking_config import empty_bays
else:
    from hardware_environment import ABSENT_STATES, parse_platform_environment
    from hardware_fans import evaluate_fan_health
    from tracking_config import empty_bays

FILE = "supply-bays.json"
NEVER, NOT_KNOWN = 0, -1


def bays_of(content):
    """{"PSU2": whether a supply is in the bay}. One without mains is in it.

    Cumulus Linux 5.0 to 5.5 list no supplies: there the fans of a supply tell of it.
    """
    bays = {row["name"].upper(): row["state"] not in ABSENT_STATES for row in parse_platform_environment(content)["psus"]}
    fans = {}
    for fan in evaluate_fan_health(content)["fans"]:
        bay = re.match(r"PSU\d+", fan["name"], re.I)
        if bay and fan["source"] == "NVUE":
            fans[bay[0].upper()] = fans.get(bay[0].upper(), False) or fan["state"] not in ABSENT_STATES
    return {**fans, **bays}


def without_a_supply(power, fans):
    """The names of the bays without a supply, by what parse_platform_environment and evaluate_fan_health made of a sample."""
    listed = {row["name"].upper(): row["state"] in ABSENT_STATES for row in power["psus"]}
    for fan in fans["fans"]:
        bay = re.match(r"PSU\d+", fan["name"], re.I)
        if bay and fan["state"] in ABSENT_STATES:
            listed.setdefault(bay[0].upper(), True)
    return sorted(bay for bay, absent in listed.items() if absent)


def follow(before, samples, expected, updated):
    """{switch: {"new": whether NFA knows it from its first day, "bays": {bay: when a supply was last in it}}}.

    ``before``: what this returned for the scan before, None when there is none. ``samples``: {switch: (time, raw
    text)}. ``updated``: this server watched switches before it kept this.
    """
    first = not isinstance(before, dict)
    known = {}
    for host in expected or {*(before or {}), *samples}:       # a scan without the list of the switches forgets nothing
        entry = None if first else before.get(host)
        entry = entry if isinstance(entry, dict) and isinstance(entry.get("bays"), dict) else {"new": not (first and updated), "bays": {}}
        bays = {bay: seen for bay, seen in entry["bays"].items() if isinstance(seen, (int, float))}
        if host in samples:
            at, content = samples[host]
            for bay, filled in bays_of(content).items():
                bays[bay] = int(at) if filled else bays.get(bay, NEVER if entry.get("new") else NOT_KNOWN)
        known[host] = {"new": bool(entry.get("new")), "bays": bays}
    return known


def read(results):
    try:
        known = json.loads((Path(results) / FILE).read_text(encoding="utf-8"))
        return known if isinstance(known, dict) else None
    except (OSError, ValueError):
        return None


class EmptyBays:
    """The bays of each switch that had no supply since somebody has known or marked them as empty."""

    def __init__(self, known, tracking_path):
        self.known, self.marks = known or {}, empty_bays(tracking_path)

    def of(self, host):
        bays, marks = (self.known.get(host) or {}).get("bays") or {}, self.marks.get(str(host).casefold(), {})
        return {bay for bay, seen in bays.items() if seen == NEVER or marks.get(bay, NOT_KNOWN) > max(seen, NEVER)}

    def marked(self, host):
        return self.of(host) & set(self.marks.get(str(host).casefold(), {}))


def loud(evidence):
    """``evidence`` of the supplies or of the fans without what an empty bay brings, for the messages."""
    issues = [issue for issue in evidence["issues"] if not issue.get("quiet")]
    if len(issues) == len(evidence["issues"]):
        return evidence
    grade = max((issue["severity"] for issue in issues), key=("WARNING", "CRITICAL").index) if issues else "EXCELLENT" if evidence["complete"] else None
    return {**evidence, "issues": issues, "grade": grade, "summary": "; ".join(issue["message"] for issue in issues) or "All that is there is well"}
