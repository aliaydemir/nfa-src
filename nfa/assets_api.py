#!/usr/bin/env python3
"""Validated, structured reader for the Assets web API."""

from __future__ import annotations

from datetime import datetime
import json
import math
import os
from pathlib import Path
import time
from typing import Any

try:
    from .addressing import address_family
    from .collection_freshness import (
        asset_timestamp_tolerance_seconds,
        parse_created_timestamp,
    )
    from .lldp_report import still_heard
    from .parse_devices import get_all_devices, load_devices_yaml
except ImportError:  # Installed scripts are also imported directly from NFA_DIR.
    from addressing import address_family
    from collection_freshness import (
        asset_timestamp_tolerance_seconds,
        parse_created_timestamp,
    )
    from lldp_report import still_heard
    from parse_devices import get_all_devices, load_devices_yaml


ASSET_HEADER = (
    "DEVICE-NAME",
    "IP",
    "ETH0-MAC",
    "SERIAL",
    "MODEL",
    "RELEASE",
    "UPTIME",
    "STATUS",
    "LAST-SEEN",
)
ASSET_STATUSES = {"OK", "UNREACHABLE", "SSH-FAILED", "NO-INFO"}
CREATED_FORMAT = "%Y-%m-%d %H-%M-%S"
LAST_SEEN_FORMATS = ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d")
INVENTORY_MTIME_TOLERANCE_SECONDS = 2.0


class AssetReportError(ValueError):
    """Raised when an Assets snapshot must not be presented as current."""


def _inventory_by_hostname(devices_path: Path) -> dict[str, dict[str, str]]:
    try:
        config = load_devices_yaml(str(devices_path))
        records = get_all_devices(config)
    except SystemExit as error:
        raise AssetReportError("inventory is invalid") from error

    inventory: dict[str, dict[str, str]] = {}
    for address, username, hostname, role in records:
        if hostname in inventory:
            raise AssetReportError(f"inventory contains duplicate hostname: {hostname}")
        inventory[hostname] = {
            "address": address,
            "username": username,
            "role": role or "N/A",
        }
    if not inventory:
        raise AssetReportError("inventory is empty")
    return inventory


def _collector_epoch(wall_clock: datetime, report_epoch: float) -> int | None:
    """Epoch of a time written on this host's clock; None if it cannot be told.

    An hour comes twice when summer time ends: a device was not seen after the report.
    """
    try:
        first, second = (int(wall_clock.replace(fold=fold).timestamp()) for fold in (0, 1))
    except (OSError, OverflowError, ValueError):
        return None
    return second if second <= report_epoch + 60 else first


def _asking_for_a_sudo_password(cache_path: str | os.PathLike[str] | None) -> set[str]:
    """Switches where NFA can log in, but sudo asks for a password (assets.sh)."""
    try:
        cache = json.loads(Path(cache_path).read_text(encoding="utf-8")) if cache_path else {}
        return {host for host, entry in cache.items() if entry.get("sudo_password_required") is True}
    except (OSError, ValueError, AttributeError):
        return set()


def _factory_passwords(sidecar: Path) -> dict[str, str]:
    """{switch: where it still has the password that it was shipped with}, by the last LLDP check."""
    try:
        found = json.loads(sidecar.read_text(encoding="utf-8")).get("factory_passwords") or {}
        return {str(host).lower(): place for host, place in found.items() if place in ("account", "nvue")}
    except (OSError, ValueError, AttributeError):
        return {}


def _positive_number(value: float | int, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise AssetReportError(f"invalid {name}") from error
    if not math.isfinite(result) or result < 0:
        raise AssetReportError(f"invalid {name}")
    return result


def load_assets_payload(
    assets_path: str | os.PathLike[str],
    devices_path: str | os.PathLike[str],
    *,
    max_age_seconds: float = 1800,
    timestamp_tolerance_seconds: float | None = None,
    now: float | None = None,
    cache_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Return a validated API payload or fail closed with ``AssetReportError``."""

    asset_file = Path(assets_path)
    inventory_file = Path(devices_path)
    max_age = _positive_number(max_age_seconds, "maximum Assets age")
    if timestamp_tolerance_seconds is None:
        # Same operator knob every assets.ini reader honors (default 120).
        tolerance = asset_timestamp_tolerance_seconds()
    else:
        tolerance = _positive_number(
            timestamp_tolerance_seconds, "Assets timestamp tolerance"
        )
    current_time = time.time() if now is None else float(now)

    try:
        metadata = asset_file.stat()
        lines = asset_file.read_text(encoding="utf-8", errors="strict").splitlines()
    except FileNotFoundError as error:
        raise AssetReportError("No scan yet. Once there are devices under Edit Devices, the report appears after the first scan (every 10 minutes by default).") from error
    except (OSError, UnicodeError) as error:
        raise AssetReportError(f"Assets report is unavailable: {error}") from error

    nonempty = [line.strip() for line in lines if line.strip()]
    if len(nonempty) < 3 or not nonempty[0].startswith("Created on "):
        raise AssetReportError("Assets report header is missing or invalid")
    if tuple(nonempty[1].split()) != ASSET_HEADER:
        raise AssetReportError("Assets report column header is invalid")

    created_text = nonempty[0].removeprefix("Created on ")
    try:
        created = datetime.strptime(created_text, CREATED_FORMAT)
    except ValueError as error:
        raise AssetReportError("Assets report creation time is invalid") from error
    # Fold-aware shared parser: the naive Created time is ambiguous during
    # the DST fall-back hour (see collection_freshness.parse_created_timestamp).
    created_epoch = parse_created_timestamp(
        created_text, metadata.st_mtime, tolerance
    )
    if created_epoch is None:
        raise AssetReportError("Assets report timestamp does not match its publication time")
    if created_epoch > current_time + tolerance:
        raise AssetReportError("Assets report is from the future")
    age_seconds = current_time - created_epoch
    if age_seconds > max_age:
        raise AssetReportError(
            f"Assets report is stale ({int(age_seconds)} seconds old)"
        )

    inventory = _inventory_by_hostname(inventory_file)
    try:
        inventory_mtime = inventory_file.stat().st_mtime
    except OSError as error:
        raise AssetReportError(f"inventory is unavailable: {error}") from error
    # Decided after the rows are read: a save that changed nothing the report
    # describes must not empty the page until the next collection. Neither must
    # one dated in the future, saved while the clock of this server was ahead.
    inventory_newer = (
        created_epoch + INVENTORY_MTIME_TOLERANCE_SECONDS
        < inventory_mtime <= current_time + tolerance
    )

    asking = _asking_for_a_sudo_password(cache_path)
    sidecar = inventory_file.parent / "lldp-results" / "lldp_neighbors.json"
    heard, passwords = still_heard(sidecar, metadata.st_mtime), _factory_passwords(sidecar)
    seen: set[str] = set()
    rows: list[dict[str, str]] = []
    for line in nonempty[2:]:
        parts = line.split()
        if len(parts) < len(ASSET_HEADER):
            raise AssetReportError(f"invalid Assets row: {line}")
        device_name = parts[0]
        if device_name in seen:
            raise AssetReportError(f"duplicate Assets row: {device_name}")
        seen.add(device_name)

        status = parts[7].upper()
        if status not in ASSET_STATUSES:
            raise AssetReportError(
                f"unknown status {parts[7]!r} in Assets row for {device_name}"
            )
        last_seen_parts = parts[8:]
        if len(last_seen_parts) > 2:
            raise AssetReportError(
                f"invalid last seen value in Assets row for {device_name}"
            )
        last_seen = " ".join(last_seen_parts).replace("_", " ")
        last_seen_epoch = None
        if last_seen != "Never":
            parsed_last_seen = None
            for last_seen_format in LAST_SEEN_FORMATS:
                try:
                    parsed_last_seen = datetime.strptime(last_seen, last_seen_format)
                except ValueError:
                    continue
                break
            if parsed_last_seen is None:
                raise AssetReportError(
                    f"invalid last seen value in Assets row for {device_name}"
                )
            if last_seen_format != "%Y-%m-%d":  # a date alone names no instant
                last_seen_epoch = _collector_epoch(parsed_last_seen, created_epoch)
        rows.append(
            {
                "device_name": device_name,
                "ip_address": parts[1],
                "mac_address": parts[2],
                "serial_number": parts[3],
                "role": inventory.get(device_name, {}).get("role", "N/A"),
                "model": parts[4],
                "release": parts[5],
                "uptime": parts[6],
                "status": status,
                "last_seen": last_seen,
                # The instant of last_seen, which is this host's wall clock
                # without a zone: a page in another zone, or on the other
                # side of a DST change, cannot work it out from the text.
                "last_seen_epoch": last_seen_epoch,
                "sudo_password_required": status == "OK" and device_name in asking,
                "factory_password": passwords.get(device_name.lower(), "") if status == "OK" else "",
                "neighbors_see_it": status != "OK" and device_name.lower() in heard,
            }
        )

    if seen.isdisjoint(inventory):
        raise AssetReportError("Assets report is of other devices than the inventory")
    # The list was changed after the last collection. One switch more, or one at
    # another address, emptied the whole page until the next one: it is a row
    # without information, and what has left the list is left out. The report
    # has the address behind a DNS name, so a name tells nothing.
    waiting = set(inventory) - seen
    if inventory_newer:
        waiting |= {
            row["device_name"]
            for row in rows
            if row["device_name"] in inventory
            and address_family(inventory[row["device_name"]]["address"])
            and inventory[row["device_name"]]["address"] != row["ip_address"]
        }
    rows = [row for row in rows if row["device_name"] in inventory and row["device_name"] not in waiting]
    rows += [
        {
            "device_name": name,
            "ip_address": inventory[name]["address"],
            **dict.fromkeys(("mac_address", "serial_number"), "No-Info"),
            "role": inventory[name]["role"],
            **dict.fromkeys(("model", "release", "uptime"), "No-Info"),
            "status": "NO-INFO",
            "last_seen": "Never",
            "last_seen_epoch": None,
            "sudo_password_required": False,
            "factory_password": "",
            "neighbors_see_it": False,
        }
        for name in sorted(waiting)
    ]

    return {
        "success": True,
        "created_at": created.strftime("%Y-%m-%dT%H:%M:%S"),
        "created_epoch": int(created_epoch),
        "age_seconds": max(0, int(age_seconds)),
        "total": len(rows),
        "rows": rows,
    }


def _cron_interval_minutes(schedule: str) -> float:
    """Interval of an every-N-minutes cron preset; 0 when unrecognized."""

    fields = schedule.split()
    if len(fields) == 5 and fields[1:] == ["*", "*", "*", "*"]:
        minute = fields[0]
        if minute.startswith("*/") and minute[2:].isdigit():
            return float(minute[2:])
    return 0.0


def configured_max_age_seconds() -> float:
    """Read the shared freshness policy used by monitoring consumers."""

    raw = os.environ.get("MONITOR_DATA_MAX_AGE_MINUTES")
    if raw is None:
        # No explicit policy: follow the collection cadence (two missed runs)
        # so slower presets such as */30 are not flagged stale by a fixed
        # 30-minute ceiling. 30 minutes stays the floor.
        interval = _cron_interval_minutes(os.environ.get("NFA_CRON", ""))
        return max(interval * 2.0, 30.0) * 60.0
    try:
        minutes = float(raw)
        if not math.isfinite(minutes):
            raise ValueError("non-finite maximum age")
    except ValueError:
        minutes = 30.0
    return max(minutes, 0.0) * 60.0
