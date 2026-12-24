#!/usr/bin/env python3
"""Add independent BMC observations to the existing atomic fabric snapshot.

The fabric scanner supplies one remote stdout bundle per switch.  A broken
route/ARP command must not discard a successful FDB or link observation, and
an empty successful FDB must remain distinguishable from a failed command.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time

import yaml

try:
    from .bmc_config import BMCValidationError, access_port, port_state, switch_key, validate_document
    from .parse_devices import UniqueKeyLoader
except ImportError:
    from bmc_config import BMCValidationError, access_port, port_state, switch_key, validate_document
    from parse_devices import UniqueKeyLoader


MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}\Z")
PHYSICAL_PORT = re.compile(r"swp\d+(?:s\d+)?\Z")
FDB_FLAGS = frozenset(("self", "master", "static", "permanent", "dynamic",
                       "extern_learn", "offload", "sticky", "router", "local"))


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def closed_sections(raw: str) -> dict[str, list[str]]:
    """Only accept a section whose closing/next marker actually arrived."""
    result = {}
    current = None
    lines = []
    for line in raw.splitlines():
        if re.fullmatch(r"===[A-Z_]+===", line.strip()):
            if current is not None:
                # Duplicated source markers make that source ambiguous.
                result[current] = (lines if current not in result else
                                   ["__NFA_COLLECTION_ERROR__:DUPLICATE"])
            current = line.strip()[3:-3]
            lines = []
        elif current is not None:
            lines.append(line)
    return result


def parse_fdb(lines: list[str] | None) -> list[dict]:
    if lines is None:
        raise ValueError("FDB section is missing or incomplete")
    result = []
    for line in lines:
        parts = line.split()
        if not parts:
            continue
        if line.startswith("__NFA_COLLECTION_ERROR__:"):
            raise ValueError("FDB command failed")
        mac = parts[0].lower()
        if not MAC.fullmatch(mac) or "dev" not in parts:
            raise ValueError("FDB output is malformed")

        def token(key: str) -> str:
            position = parts.index(key) if key in parts else -1
            if position < 0:
                return ""
            if position + 1 >= len(parts):
                raise ValueError("FDB output is truncated")
            return parts[position + 1]

        port = token("dev")
        vlan_text = token("vlan")
        if vlan_text and (not vlan_text.isdigit() or not 1 <= int(vlan_text) <= 4094):
            raise ValueError("FDB VLAN is invalid")
        flags = sorted(FDB_FLAGS.intersection(parts))
        remote = bool(token("dst")) or "extern_learn" in flags
        static = bool({"permanent", "static"}.intersection(flags))
        self_entry = bool({"self", "local", "router"}.intersection(flags))
        unicast = mac != "00:00:00:00:00:00" and not int(mac[:2], 16) & 1
        result.append({
            "mac": mac, "port": port, "vlan": int(vlan_text) if vlan_text else None,
            "flags": flags, "is_remote": remote, "is_static": static,
            "is_local": bool(unicast and not remote and not self_entry and not static
                             and PHYSICAL_PORT.fullmatch(port)),
        })
    return result


def parse_links(lines: list[str] | None, uplinks: set[str]) -> dict:
    if lines is None:
        raise ValueError("Link section is missing or incomplete")
    if any(line.startswith("__NFA_COLLECTION_ERROR__:") for line in lines):
        raise ValueError("Link command failed")
    try:
        value = json.loads("\n".join(lines))
    except ValueError as exc:
        raise ValueError("Link output is malformed") from exc
    if not isinstance(value, list) or not value:
        raise ValueError("Link output has no interfaces")
    ports = {}
    for entry in value:
        if not isinstance(entry, dict) or not isinstance(entry.get("ifname"), str):
            raise ValueError("Link interface is invalid")
        name = entry["ifname"]
        flags = entry.get("flags")
        if not isinstance(flags, list) or not all(isinstance(flag, str) for flag in flags):
            raise ValueError("Link flags are invalid")
        operstate = entry.get("operstate", "UNKNOWN")
        if not isinstance(operstate, str):
            raise ValueError("Link state is invalid")
        linkinfo = entry.get("linkinfo") or {}
        if not isinstance(linkinfo, dict):
            raise ValueError("Link metadata is invalid")
        kind = linkinfo.get("info_kind", "")
        carrier = (True if "LOWER_UP" in flags else False
                   if "NO-CARRIER" in flags or operstate.upper() == "DOWN" else None)
        ports[name] = {
            "operstate": operstate.upper(), "admin_up": "UP" in flags,
            "carrier": carrier, "kind": kind, "master": entry.get("master", ""),
            # NVIDIA Spectrum switch ports advertise the sx_netdev rtnl
            # kind.  It is a physical port driver, not a virtual interface.
            "is_physical": bool(PHYSICAL_PORT.fullmatch(name) and kind in ("", "sx_netdev")),
            "is_uplink": name in uplinks,
            "is_bond_member": linkinfo.get("info_slave_kind") == "bond",
        }
    for port in ports.values():
        if ports.get(port["master"], {}).get("kind") == "bond":
            port["is_bond_member"] = True
    return ports


def observe(raw: str, previous: dict, mappings: list[dict] | None, *,
            checked_at: str | None = None, uplinks: set[str] | None = None,
            uplinks_known: bool = True) -> dict:
    checked_at = checked_at or datetime.now(timezone.utc).isoformat()
    sections = closed_sections(raw)
    result = {
        "schema_version": 1, "checked_at": checked_at,
        "fdb_status": "error", "link_status": "error",
        "fdb_error": None, "link_error": None, "ports": {}, "macs": [],
    }
    for source, marker, parser, destination in (
        ("fdb", "MAC", parse_fdb, "macs"),
        ("link", "BMC_LINK", lambda lines: parse_links(lines, uplinks or set()), "ports"),
    ):
        try:
            result[destination] = parser(sections.get(marker))
            result[source + "_status"] = "ok"
        except (ValueError, TypeError) as exc:
            result[source + "_error"] = str(exc)

    # Keep history only for currently configured expectations.  Never grow a
    # second complete FDB database or stamp an old entry with today's time.
    wanted = {(str(row.get("port", "")), str(row.get("expected_mac", "")).lower(),
               row.get("vlan")) for row in mappings or [] if row.get("enabled", True)}
    previous_history = previous.get("last_seen", {})
    previous_history = previous_history if isinstance(previous_history, dict) else {}
    history = {}
    for key, value in previous_history.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        try:
            port, mac, vlan_text = key.split("|")
            vlan = int(vlan_text) if vlan_text else None
        except ValueError:
            continue
        if mappings is None or (port, mac, vlan) in wanted or (port, mac, None) in wanted:
            history[key] = value
    if not uplinks_known:
        result["uplink_error"] = "Could not verify switch uplinks from LLDP."
    if result["fdb_status"] == "ok" and uplinks_known:
        for entry in result["macs"]:
            identity = (entry["port"], entry["mac"], entry["vlan"])
            port = result["ports"].get(entry["port"])
            if (entry["is_local"] and access_port(port) and port_state(port) == "UP" and
                    (identity in wanted or (identity[0], identity[1], None) in wanted)):
                key = f'{identity[0]}|{identity[1]}|{identity[2] or ""}'
                history[key] = checked_at
    result["last_seen"] = history
    return result


def lldp_max_age() -> int:
    """Seconds an LLDP report stays current: the window of every other report,
    two collection periods and at least 30 minutes."""
    minutes = os.environ.get("MONITOR_DATA_MAX_AGE_MINUTES", "")
    return int(minutes) * 60 if minutes.isdecimal() and int(minutes) else 1800


def switch_uplinks(lldp: Path, switches: set[str]) -> dict[str, set[str]] | None:
    """Include incomplete and disputed switch observations as exclusion evidence."""
    max_age = lldp_max_age()
    try:
        modified = lldp.stat().st_mtime
    except FileNotFoundError:
        # LLDP is optional on installations running the fabric scan alone.
        return {}
    except OSError:
        return None
    if not 0 <= time.time() - modified <= max_age:
        return None
    try:
        payload = json.loads(lldp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("neighbors"), dict):
        return None
    # Older standalone copies lacked a creation timestamp. For newer
    # reports, copying an old file must not refresh its evidence. LLDP
    # records local time, which can occur twice when clocks go back.
    if "created" in payload:
        try:
            wall_time = datetime.strptime(payload["created"], "%Y-%m-%d %H-%M-%S")
            created = min((wall_time.replace(fold=fold).timestamp() for fold in (0, 1)),
                          key=lambda value: abs(value - modified))
        except (ValueError, TypeError, OSError, OverflowError):
            return None
        if not 0 <= time.time() - created <= max_age:
            return None

    # A short advertisement can exclude candidate uplinks but cannot
    # prove a direct host connection. Never join distinct full names.
    switches = {switch_key(name) for name in switches}
    by_short = {}
    for switch in switches:
        by_short.setdefault(switch.split(".")[0], set()).add(switch)

    def candidates(name):
        if not isinstance(name, str):
            return set()
        key = switch_key(name)
        if key in switches:
            return {key}
        if "." not in key:
            return by_short.get(key, set())
        return {key.split(".")[0]} & switches

    uplinks = {}
    for field in ("neighbors", "ambiguous_neighbors", "incomplete_neighbors"):
        devices = payload.get(field, {})
        if not isinstance(devices, dict):
            return None
        for device, ports in devices.items():
            if not isinstance(ports, dict):
                return None
            for port, peers in ports.items():
                peers = peers if isinstance(peers, list) else [peers]
                if not peers or not all(isinstance(peer, dict) for peer in peers):
                    return None
                local = candidates(device)
                for peer in peers:
                    remote = candidates(peer.get("device"))
                    if not local or not remote:
                        continue
                    for switch in local:
                        uplinks.setdefault(switch, set()).add(port)
                    # A one-sided advertisement can also identify the
                    # opposite uplink. Do not assign a short ambiguous name
                    # or a placeholder port to an unrelated switch.
                    other = peer.get("port")
                    if (len(remote) == 1 and isinstance(other, str) and
                            other.strip().casefold() not in ("", "unknown", "-", "n/a")):
                        uplinks.setdefault(next(iter(remote)), set()).add(other.strip())
    return uplinks


def merge_snapshots(inventory: Path, raw_dir: Path, staged_dir: Path,
                    previous_dir: Path, config: Path, lldp: Path) -> None:
    rows = [line.split("\t", 2) for line in inventory.read_text().splitlines() if line]
    known_switches = {switch_key(row[2]) for row in rows}
    try:
        content = yaml.load(config.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
        configured = {}
        for row in validate_document(content)["mappings"]:
            configured.setdefault(switch_key(row["switch"]), []).append(row)
    except (OSError, ValueError, TypeError, BMCValidationError, yaml.YAMLError):
        # A failed read cannot establish that the operator removed any
        # mappings. Freeze last_seen until a valid configuration is available.
        configured = None
    uplinks = switch_uplinks(lldp, known_switches)
    for address, _username, hostname in rows:
        old = read_json(previous_dir / f"{hostname}.json")
        destination = staged_dir / f"{hostname}.json"
        # A first failed scan can have BMC data only. Any other read
        # failure must abort publication before a partial snapshot wins.
        try:
            data = json.loads(destination.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not data:
                raise ValueError(f"Invalid staged fabric data for {hostname}")
        except FileNotFoundError:
            data = {"_collection": {"status": "unavailable", "address": address,
                                     "error": "fabric_collection_unavailable"}}
        try:
            raw = (raw_dir / f"{hostname}.txt").read_text(encoding="utf-8", errors="replace")
        except OSError:
            raw = ""
        try:
            checked_at = (raw_dir / f"{hostname}.checked-at").read_text().strip()
            datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
        except (OSError, ValueError):
            checked_at = None
        previous = old.get("bmc", {})
        old_collection = old.get("_collection")
        if (isinstance(old_collection, dict) and old_collection.get("address")
                and old_collection["address"] != address):
            previous = {}
        data["bmc"] = observe(raw, previous if isinstance(previous, dict) else {},
                              configured.get(switch_key(hostname), []) if configured is not None else None,
                              checked_at=checked_at, uplinks=(uplinks or {}).get(switch_key(hostname)),
                              uplinks_known=uplinks is not None)
        destination.write_text(json.dumps(data), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "raw_dir", "staged_dir", "previous_dir", "config", "lldp"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    merge_snapshots(**vars(args))


if __name__ == "__main__":
    main()
