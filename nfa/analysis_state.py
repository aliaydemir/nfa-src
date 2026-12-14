"""Readers for analyzer state that the current run will overwrite."""

import json


def load_state(path, field, container=list):
    """Only a missing file is a first run. Preserve unreadable state.

    Retry a transient read failure once. On persistent I/O or malformed
    data fail the analysis before publication so monitor can roll back.
    """
    for attempt in range(2):
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            break
        except FileNotFoundError:
            if attempt:
                raise
            return {"version": 1, field: container()}
        except OSError:
            if attempt:
                raise
    entries = data.get(field) if isinstance(data, dict) else None
    if not isinstance(entries, container) or not all(
            isinstance(entry, dict)
            for entry in (entries.values() if isinstance(entries, dict) else entries)):
        raise ValueError(f"Invalid {field} in analyzer state {path}")
    return data
