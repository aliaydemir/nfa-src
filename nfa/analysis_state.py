"""Readers for analyzer state that the current run will overwrite."""

import json


def read_input(path, *, optional=False):
    """Retry a failed read once before aborting the analyzer transaction.

    An optional file missing on first access is a fresh start. Losing a
    previously observed file during a retry never proves an empty history.
    """
    for attempt in range(2):
        try:
            with open(path, encoding="utf-8") as handle:
                return handle.read()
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
