#!/usr/bin/env python3
"""Best-effort per-domain event sidecars for the Timeline page.

Analyzers publish compact, uniform event records into
monitor-results/events/<domain>.json so the Timeline page can merge every
domain client-side without touching the multi-megabyte history monoliths.

Contract (mirrors the lldp_neighbors.json sidecar): these files are
best-effort display enrichment, deliberately OUTSIDE the analyzer rollback
transaction — publish_events never raises, and a failed monitor run may leave
events from a generation that never published. Files are capped so a
fabric-wide fetch stays trivially small; "dropped_through" is the time of the
newest event the cap has discarded (0 when nothing was discarded).

Event shape:
    {"ts": <epoch int>, "severity": "critical|warning|info",
     "device": str, "object": str, "kind": str, "detail": str}
"""

import json
import logging
import os
import tempfile
import time

from analysis_state import past_events

EVENTS_SUBDIR = "events"
# Events of one kind: a network that is cut off for a minute has two for every
# switch, and they must not push out the reboots and deploys of a month.
EVENTS_CAP = 2000
# The cap before it was raised; a file from then that is full has been cut.
LEGACY_EVENTS_CAP = 500
RETENTION_SEC = 30 * 86400
DETAIL_MAX_LEN = 300

_SEVERITIES = ("critical", "warning", "info")


def _atomic_write(path, content):
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=directory
    )
    try:
        # Web-served output: nginx must always retain read access.
        try:
            mode = os.stat(path).st_mode & 0o7777
        except FileNotFoundError:
            mode = 0o664
        os.fchmod(fd, mode | 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _normalize(event, now):
    if not isinstance(event, dict):
        return None
    try:
        ts = int(event.get("ts") or 0)
    except (TypeError, ValueError):
        return None
    if ts <= 0 or ts > now + 86400:
        return None
    severity = str(event.get("severity") or "info").lower()
    if severity not in _SEVERITIES:
        severity = "info"
    device = str(event.get("device") or "").strip()
    kind = str(event.get("kind") or "").strip()
    if not device or not kind:
        return None
    return {
        "ts": ts,
        "severity": severity,
        "device": device,
        "object": str(event.get("object") or "").strip(),
        "kind": kind,
        "detail": str(event.get("detail") or "").strip()[:DETAIL_MAX_LEN],
    }


def publish_events(result_dir, domain, new_events, cap=EVENTS_CAP, now=None):
    """Merge *new_events* into events/<domain>.json. Never raises.

    Re-reported events (log windows overlap between collection cycles)
    collapse on the full identity key, so callers can simply re-submit
    everything they currently see.
    """
    try:
        now = int(now if now is not None else time.time())
        path = os.path.join(os.path.abspath(result_dir), EVENTS_SUBDIR,
                            "%s.json" % domain)
        merged = {}
        dropped_through = 0
        since = now
        try:
            with open(path, encoding="utf-8") as handle:
                payload = json.load(handle)
            existing = payload.get("events") if isinstance(payload, dict) else None
            if isinstance(payload, dict):
                # From when on events were written; a file without it has its oldest
                since = min([now, *(stamp for stamp in (
                    [payload["since"]] if "since" in payload else
                    [event.get("ts") for event in existing or () if isinstance(event, dict)])
                    if isinstance(stamp, int) and stamp > 0)])
            if isinstance(payload, dict) and "dropped_through" in payload:
                try:
                    dropped_through = int(payload.get("dropped_through") or 0)
                except (TypeError, ValueError):
                    dropped_through = 0
            elif isinstance(existing, list) and len(existing) >= min(
                    max(1, int(cap)), LEGACY_EVENTS_CAP):
                # A full file written before the mark existed has already
                # lost its older events; they ended before its oldest one.
                stamps = [event.get("ts") for event in existing
                          if isinstance(event, dict)
                          and isinstance(event.get("ts"), int)]
                if stamps:
                    dropped_through = min(stamps) - 1
        except OSError:
            existing = None
        except ValueError as e:
            # Keep the unreadable sidecar as evidence instead of silently
            # rebuilding history from the current run alone.
            existing = None
            try:
                os.replace(path, path + ".bad")
                print("Warning: unreadable events sidecar %s (%s); "
                      "renamed to %s.json.bad" % (path, e, domain))
            except OSError:
                pass
        if isinstance(existing, list):
            # As the report that publishes them moves its own: an event that is
            # published again must not be listed at two times.
            existing = past_events([event for event in existing if isinstance(event, dict)],
                                   now, payload.get("updated_at"))
        for event in (existing or []):
            normalized = _normalize(event, now)
            if normalized:
                key = (normalized["ts"], normalized["device"],
                       normalized["object"], normalized["kind"])
                merged[key] = normalized
        for event in (new_events or []):
            normalized = _normalize(event, now)
            if normalized:
                key = (normalized["ts"], normalized["device"],
                       normalized["object"], normalized["kind"])
                merged[key] = normalized
        cutoff = now - RETENTION_SEC
        retained = sorted(
            (event for event in merged.values() if event["ts"] >= cutoff),
            key=lambda item: item["ts"],
        )
        limit = max(1, int(cap))
        events, seen = [], {}
        # The cap keeps the newest events only. Remember how far the dropped
        # part reaches so the Timeline can say that a busy domain does not
        # cover the whole range instead of showing a quiet past.
        for event in reversed(retained):
            seen[event["kind"]] = seen.get(event["kind"], 0) + 1
            if seen[event["kind"]] <= limit:
                events.append(event)
            else:
                dropped_through = max(dropped_through, event["ts"])
        events.reverse()
        if dropped_through < cutoff:
            dropped_through = 0
        _atomic_write(path, json.dumps({
            "version": 1,
            "domain": domain,
            "updated_at": now,
            "since": since,
            "dropped_through": dropped_through,
            "events": events,
        }, separators=(",", ":")) + "\n")
        return True
    except Exception as e:
        logging.debug("publish_events failed: %s", e)
        return False
