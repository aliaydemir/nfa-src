#!/usr/bin/env python3
"""Fabric Deploy runs as events of the Timeline.

The deploy playbook of the Ansible project writes
backups/<run>/<host>-result.json for every switch it reaches, whether it
was started from the Fabric Deploy page or from a shell. A result that
changed the configuration of a switch becomes a "config-deploy" event of
the system domain, one that did not end as applied a "config-deploy-failed"
event. The Timeline marks what a switch reported shortly after its deploy,
so a burst of BGP flaps right after a change is read as its consequence.

A run that changed nothing on a switch is no event for it: nothing happened
there.
"""

import json
import os
import re
import sys
import time
from datetime import datetime, timezone

# Run directories older than this are not read again: their events are in
# the sidecar since the collection that followed the run.
RECENT_SECONDS = 3 * 86400
MAX_RUNS = 20
MAX_RESULTS_PER_RUN = 5000
_UNSET = ("", "none")


def ansible_dir(environ=None, conf_path="/etc/nfa.conf"):
    """The Ansible project of this installation, or None."""
    environ = os.environ if environ is None else environ
    value = str(environ.get("ANSIBLE_DIR") or "").strip()
    if value.lower() in _UNSET:
        value = ""
        try:
            with open(conf_path, "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if line.startswith("ANSIBLE_DIR="):
                        value = re.split(r"\s#", line.split("=", 1)[1])[0].strip().strip('"').strip("'")
        except OSError:
            return None
    return value if value.lower() not in _UNSET else None


def _finished(result):
    try:
        stamp = datetime.strptime(str(result.get("finished_utc")), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return int(stamp.replace(tzinfo=timezone.utc).timestamp())


def collect(root, now=None):
    """The deploy events of the recent runs under root/backups. Never raises."""
    events = []
    unreadable = []
    try:
        now = time.time() if now is None else now
        backups = os.path.join(str(root), "backups")
        runs = []
        with os.scandir(backups) as entries:
            for entry in entries:
                try:
                    if entry.is_dir() and entry.stat().st_mtime >= now - RECENT_SECONDS:
                        runs.append((entry.stat().st_mtime, entry.name, entry.path))
                except OSError:
                    continue
        for _mtime, run, path in sorted(runs, reverse=True)[:MAX_RUNS]:
            try:
                names = sorted(name for name in os.listdir(path) if name.endswith("-result.json"))
            except OSError:
                unreadable.append(run)
                continue
            for name in names[:MAX_RESULTS_PER_RUN]:
                try:
                    with open(os.path.join(path, name), "r", encoding="utf-8") as handle:
                        result = json.load(handle)
                except OSError:
                    if run not in unreadable:
                        unreadable.append(run)
                    continue
                except ValueError:
                    continue
                if not isinstance(result, dict) or result.get("playbook") != "deploy":
                    continue
                host = str(result.get("host") or "").strip()
                finished = _finished(result)
                if not host or finished is None or name != host + "-result.json":
                    continue
                status = str(result.get("status") or "").strip()
                message = " ".join(str(result.get("msg") or "").split())
                if status == "applied" and not result.get("nvue_rolled_back"):
                    if not result.get("changed"):
                        continue  # already in sync: nothing happened on this switch
                    events.append({
                        "ts": finished, "severity": "info", "device": host, "object": run,
                        "kind": "config-deploy",
                        "detail": "Fabric Deploy %s: %s" % (run, message or "config applied"),
                    })
                else:
                    events.append({
                        "ts": finished, "severity": "warning", "device": host, "object": run,
                        "kind": "config-deploy-failed",
                        "detail": "Fabric Deploy %s: %s%s" % (
                            run, "rolled back" if result.get("nvue_rolled_back") else (status or "no status"),
                            " (%s)" % message if message else ""),
                    })
    except Exception:
        return events
    if unreadable:
        print("⚠️  Warning: deploy results not readable by this account, missing on the Timeline: "
              "%s in %s" % (", ".join(unreadable), backups), file=sys.stderr)
    return events


def recent_events(now=None):
    """The deploy events of the configured Ansible project, [] without one."""
    root = ansible_dir()
    return collect(root, now=now) if root else []
