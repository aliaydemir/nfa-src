"""Shared analyzer state and event identity helpers."""

import hashlib
import json
import os


def latest_event_id(events, now, window=86400):
    """Keep the newest 24h batch stable for retry as earlier events expire."""
    recent = [event for event in events if now - int(event.get("ts") or 0) <= window]
    if not recent:
        return ""
    # Config events are appended in observation order. A wall clock
    # adjustment cannot make an earlier delivery the newest one.
    sequence = max(int(event.get("sequence") or 0) for event in recent)
    if sequence:
        recent = [event for event in recent if event.get("sequence") == sequence]
    latest = max(int(event.get("ts") or 0) for event in recent)
    batch = sorted(json.dumps(_as_recorded(event), sort_keys=True) for event in recent
                   if int(event.get("ts") or 0) == latest)
    return hashlib.sha256("\n".join(batch).encode()).hexdigest()


def _as_recorded(event):
    """The event as the alerts know it: past_events() may have moved it since."""
    if "dated" not in event:
        return event
    event = dict(event)
    event["ts"] = event.pop("dated")
    return event


def past_time(ts, now, written):
    """The time of an event from the future, moved back by as much as the clock was ahead.

    It was recorded while the clock of this server was ahead. Left as it is,
    it would count as one of the last hour until that time comes. *written* is
    when the same clock saved the event last, which was shortly before *now*.
    """
    if ts <= now:
        return ts
    ahead = written - now if isinstance(written, (int, float)) else 0
    return min(now, ts - max(0, ahead))


def past_events(events, now, written):
    for event in events:
        if isinstance(event.get("ts"), (int, float)) and event["ts"] > now:
            event.setdefault("dated", event["ts"])
            event["ts"] = int(past_time(event["ts"], now, written))
    return events


def read_input(path, *, optional=False, with_stat=False):
    """Retry a failed read once before aborting the analyzer transaction.

    An optional file missing on first access is a fresh start. Losing a
    previously observed file during a retry never proves an empty history.
    Return metadata from the same open file when requested so a concurrent
    replacement cannot attach a different capture time to these contents.
    """
    for attempt in range(2):
        try:
            with open(path, encoding="utf-8") as handle:
                content = handle.read()
                if with_stat:
                    return content, os.fstat(handle.fileno())
                return content
        except FileNotFoundError:
            if attempt or not optional:
                raise
            return None
        except OSError:
            if attempt:
                raise


def load_state(path, field, container=list):
    """Only a missing file is a first run. Preserve unreadable state."""
    content = read_input(path, optional=True)
    if content is None:
        return {"version": 1, field: container()}
    data = json.loads(content)
    entries = data.get(field) if isinstance(data, dict) else None
    if not isinstance(entries, container) or not all(
            isinstance(entry, dict)
            for entry in (entries.values() if isinstance(entries, dict) else entries)):
        raise ValueError(f"Invalid {field} in analyzer state {path}")
    return data
