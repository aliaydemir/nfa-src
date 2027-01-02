#!/usr/bin/env python3
"""MLAG pair health, read from clagd and the bonding driver of each switch.

The collector sends two things inside the EVPN-MH section of a device: the
JSON of clagctl and the bonding files of the kernel, one per bond, with the
carrier changes of the bond in front. This module pairs the two switches of
an MLAG, grades the pair and renders the MLAG view of the EVPN-MH report
(the same artifact, opened with ?view=mlag).

- Pair: peer alive, backup link, roles, system MAC, peerlink.
- Bonds of the pair: dual or single connected, conflicts, proto-down, LACP
  state of the members and the LACP rate of both ends (fast or slow).
- How often a bond went down against how often its member links failed:
  a bond that is lost while its links stay up is lost to LACP timeouts.
  Both are counters since boot.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

BOND_MARKER = "@@BOND "
_BOND_MARKER_RE = re.compile(r"^@@BOND (\S+)(?: (\d*))?$")

# LACP port state bits (IEEE 802.1AX)
_SHORT_TIMEOUT = 0x02
_SYNCHRONIZED = 0x08 | 0x10 | 0x20  # in sync, collecting, distributing

# What clagd writes for the id of a peer it does not see
_NO_PEER = "00:00:00:00:00:00"


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _int(value: Any) -> Optional[int]:
    try:
        return int(str(value).split()[0])
    except (TypeError, ValueError, IndexError):
        return None


def parse_clag(lines: Sequence[str], *, require_response: bool = False) -> Optional[Dict[str, Any]]:
    """A disabled daemon is valid. An unreadable response marked OK is not."""
    text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
    except ValueError:
        if require_response:
            raise ValueError("empty or malformed clagctl JSON") from None
        return None
    if not _mapping(_mapping(data).get("status")):
        disabled = str(_mapping(data).get("errorMsg", "")).strip().lower() in (
            "clagd is not running", "unable to communicate with clagd. is it running?"
        )
        if require_response and not disabled:
            raise ValueError("invalid clagctl status")
        return None
    interfaces = data.get("clagIntfs")
    return {
        "status": dict(data["status"]),
        "interfaces_complete": isinstance(interfaces, dict) and all(
            isinstance(item, dict) and str(item.get("status")).lower() in {"dual", "single"}
            for item in _mapping(interfaces).values()),
        "interfaces": {
            str(name): dict(item) for name, item in _mapping(interfaces).items()
            if isinstance(item, dict)
        },
        "conflicts": data.get("globalConflicts"),
    }


def parse_bonds(lines: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """The bonding files of a device: {bond: state}."""
    bonds: Dict[str, Dict[str, Any]] = {}
    bond: Optional[Dict[str, Any]] = None
    member: Optional[Dict[str, Any]] = None
    pdu = ""
    for raw in lines:
        match = _BOND_MARKER_RE.match(raw.strip())
        if match:
            bond = bonds.setdefault(match.group(1), {
                "name": match.group(1), "carrier_changes": _int(match.group(2)), "mode": "",
                "mii": "", "lacp_rate": "", "partner_mac": "", "members": [],
            })
            member, pdu = None, ""
            continue
        if bond is None or ":" not in raw:
            continue
        key, _, value = raw.strip().partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "slave interface":
            member = {"name": value, "mii": "", "speed": "", "link_failures": None,
                      "actor_churned": None, "partner_churned": None,
                      "actor_state": None, "partner_state": None}
            bond["members"].append(member)
            pdu = ""
        elif key == "details actor lacp pdu":
            pdu = "actor"
        elif key == "details partner lacp pdu":
            pdu = "partner"
        elif member is None:
            if key == "bonding mode":
                bond["mode"] = "802.3ad" if "802.3ad" in value else value
            elif key == "mii status":
                bond["mii"] = value
            elif key == "lacp rate":
                bond["lacp_rate"] = value
            elif key == "partner mac address":
                bond["partner_mac"] = value
        elif key == "mii status":
            member["mii"] = value
        elif key == "speed":
            member["speed"] = value
        elif key == "link failure count":
            member["link_failures"] = _int(value)
        elif key == "actor churned count":
            member["actor_churned"] = _int(value)
        elif key == "partner churned count":
            member["partner_churned"] = _int(value)
        elif key == "port state" and pdu:
            member[pdu + "_state"] = _int(value)
    for item in bonds.values():
        _grade_bond(item)
    return bonds


def _grade_bond(bond: Dict[str, Any]) -> None:
    """LACP state and rate of a bond, and what its counters say."""
    members = bond["members"]
    lacp = bond["mode"] == "802.3ad"
    up = [item for item in members if item["mii"].lower() == "up"]
    for item in members:
        actor, partner = item["actor_state"], item["partner_state"]
        item["synced"] = (
            None if actor is None or partner is None
            else actor & _SYNCHRONIZED == _SYNCHRONIZED and partner & _SYNCHRONIZED == _SYNCHRONIZED
        )
        # What the far end asked for: its LACP rate
        item["partner_rate"] = (
            "" if partner is None or not lacp
            else "fast" if partner & _SHORT_TIMEOUT else "slow"
        )
    # A collector can print the @@BOND header even when reading the
    # bonding file failed. No body is not evidence of a down peerlink.
    if bond["mii"].lower() == "down":
        state = "Down"
    elif bond["mii"].lower() != "up" or not bond["mode"]:
        state = "Unavailable"
    elif not members:
        state = "No members"
    elif not lacp:
        state = "Static" if len(up) == len(members) else "Degraded"
    elif len(up) < len(members) or any(item["synced"] is False for item in members):
        state = "Degraded"
    elif all(item["synced"] for item in members):
        state = "Synced"
    else:
        state = "Up"  # the port states were not readable
    bond["lacp"] = state
    rates = sorted({item["partner_rate"] for item in members if item["partner_rate"]})
    bond["partner_rate"] = "/".join(rates)
    bond["members_up"] = len(up)
    # Each time a bond goes down and comes back its carrier changes twice.
    # Every member is down when that happens for a physical reason, so the
    # member that failed least bounds how often the links explain it.
    changes = bond["carrier_changes"]
    failures = [item["link_failures"] for item in members if item["link_failures"] is not None]
    bond["downs"] = None if changes is None else changes // 2
    bond["link_failures"] = sum(failures) if failures else None
    bond["downs_with_links_up"] = (
        None if changes is None or len(failures) != len(members) or not members
        else max(0, changes // 2 - min(failures))
    )


def parse_device(clag_lines: Sequence[str], bond_lines: Sequence[str], *,
                 require_response: bool = False) -> Dict[str, Any]:
    device = {"clag": None, "bonds": parse_bonds(bond_lines)}
    try:
        device["clag"] = parse_clag(clag_lines, require_response=require_response)
    except ValueError as exc:
        device["error"] = str(exc)
    if device["clag"]:
        clag = device["clag"]
        gaps = []
        if not clag["interfaces_complete"]:
            gaps.append("incomplete clagIntfs or unknown interface status")
        # clagctl also lists the VXLAN interfaces, with the MLAG id 0. They
        # are no bonds, so the kernel has no bonding file for them.
        expected = {name for name, item in clag["interfaces"].items()
                    if str(item.get("clagId", "")).strip() != "0"}
        peerlink = str(clag["status"].get("peerIf") or "").split(".")[0]
        if peerlink:
            expected.add(peerlink)
        unavailable = sorted(name for name in expected
                             if device["bonds"].get(name, {}).get("lacp") in (None, "Unavailable"))
        if unavailable:
            gaps.append("bond data unavailable for " + ", ".join(unavailable))
        if gaps:
            device["error"] = "; ".join(gaps)
    return device


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "on", "1"}
    return bool(value)


# While one switch of a pair is upgraded before the other, their versions differ. The system MAC is compared here.
_NO_CONFLICT = {"clag-pkg-version", "clag-protocol-version", "system-mac"}


def _pair_conflicts(device: Mapping[str, Any]) -> Dict[str, str]:
    """{name: text} of what clagd (5.1 and later) finds different in the configuration of the two switches."""
    found = _mapping(device.get("clag")).get("conflicts")
    return {str(item.get("name")): str(item["description"]) + (
                f" ({item['local']} here, {item['peer']} there)" if item.get("local") not in (None, "", "-") and item.get("peer") not in (None, "", "-") else "")
            for item in (found if isinstance(found, list) else ())
            if isinstance(item, Mapping) and item.get("description") and item.get("name") not in _NO_CONFLICT}


def _side(hostname: str, device: Mapping[str, Any]) -> Dict[str, Any]:
    status = _mapping(_mapping(device.get("clag")).get("status"))
    peer_if = str(status.get("peerIf") or "")
    peerlink = peer_if.split(".")[0]
    backup_ip = str(status.get("backupIp") or "")
    peer_id = str(status.get("peerId") or "").lower()
    return {
        "hostname": hostname,
        "collection_error": device.get("error"),
        "role": str(status.get("ourRole") or ""),
        "priority": status.get("ourPriority", ""),
        "id": str(status.get("ourId") or "").lower(),
        "peer_id": "" if peer_id == _NO_PEER else peer_id,
        "peer_alive": _truthy(status.get("peerAlive")),
        "backup_ip": backup_ip,
        "backup_vrf": str(status.get("backupVrf") or ""),
        "backup_active": _truthy(status.get("backupActive")),
        "backup_reason": str(status.get("backupReason") or ""),
        "sys_mac": str(status.get("sysMac") or "").lower(),
        "anycast_ip": str(status.get("vxlanAnycast") or ""),
        "peer_interface": peer_if,
        "conflicts": _pair_conflicts(device),
        "peerlink": _mapping(device.get("bonds")).get(peerlink) or {"name": peerlink},
    }


def _interface_side(name: str, device: Mapping[str, Any]) -> Dict[str, Any]:
    item = _mapping(_mapping(_mapping(device.get("clag")).get("interfaces")).get(name))
    conflicts = item.get("conflicts", item.get("clagConflicts", ""))
    if isinstance(conflicts, (list, tuple)):
        conflicts = ", ".join(str(value) for value in conflicts)
    proto_down = item.get("protoDownReason", item.get("protoDown", ""))
    if isinstance(proto_down, (list, tuple)):
        proto_down = ", ".join(str(value) for value in proto_down)
    return {
        "present": bool(item),
        "name": name,
        "clag_id": item.get("clagId", ""),
        "operstate": str(item.get("operstate") or ""),
        "status": str(item.get("status") or ""),
        "peer_if": str(item.get("peerIf") or ""),
        "conflicts": "" if str(conflicts).strip() in ("", "-", "None", "False") else str(conflicts),
        "proto_down": "" if str(proto_down).strip() in ("", "-", "None", "False") else str(proto_down),
        "bond": _mapping(device.get("bonds")).get(name) or {},
    }


def _rate(side: Mapping[str, Any]) -> str:
    return str(_mapping(side.get("bond")).get("lacp_rate") or "")


# clagd holds its bonds down for three minutes after a start, or as long as `init-delay` says
STARTING = {"init", "init-delay", "csu-in-progress"}


def _grade_interface(name: str, first: Mapping[str, Any], second: Optional[Mapping[str, Any]], linked: bool = False) -> Tuple[str, List[str]]:
    reasons: List[str] = []
    severity = "healthy"

    def raise_to(level: str, reason: str) -> None:
        nonlocal severity
        reasons.append(reason)
        if level == "critical" or severity == "healthy":
            severity = level

    sides = [side for side in (first, second) if side is not None]
    for side in sides:
        if side["conflicts"]:
            # clagd names it and keeps the bond up. One that it holds down has a reason of its own.
            raise_to("warning", f"conflict: {side['conflicts']}")
        if side["proto_down"]:
            reasons_for_it = {reason.strip().lower() for reason in side["proto_down"].split(",")}
            raise_to("warning" if reasons_for_it <= STARTING else "critical", f"proto-down: {side['proto_down']}")
    present = [side for side in sides if side["present"]]
    if any(side["status"].lower() not in ("single", "dual") for side in present):
        raise_to("warning", "MLAG interface status unavailable")
    if second is not None and len(present) == 1:
        raise_to("warning", "configured on one switch of the pair only")
    bonds = [side["bond"] for side in present if side["bond"]]
    if len(bonds) == len(sides) and all(bond.get("lacp") in ("Down", "No members") for bond in bonds):
        if not linked and all((bond.get("carrier_changes") or 0) <= 1 and not bond.get("members_up") for bond in bonds):
            # Prepared for a server that is not there yet: no link since the switch has made the bond, and none of its cables has one
            reasons.append("down on both switches" if second is not None else "down, and never up so far")
            return "inactive" if severity == "healthy" else severity, reasons
        if second is not None:
            # Its server is gone, or came back without LACP. LLDP tells only of a server of the plan, and not of its LACP
            raise_to("warning", "down on both switches")
            return severity, reasons
    # "unknown" is the state of a VXLAN interface that works: its driver sets none
    if any(side["operstate"].lower() not in ("", "up", "unknown") for side in present):
        raise_to("warning", "down on a switch of the pair")
    elif any(side["status"].lower() == "single" for side in present):
        raise_to("warning", "single connected")
    for side in present:
        state = side["bond"].get("lacp")
        if state in ("Down", "No members"):
            detail = f" (clagd reports {side['operstate']})" if side["operstate"] else ""
            raise_to("warning", f"kernel bond {side['name']} reports {state}{detail}")
    if any(bond.get("lacp") == "Degraded" for bond in bonds):
        raise_to("warning", "LACP not fully synchronized")
    modes = {bond["mode"] == "802.3ad" for bond in bonds if bond.get("mode")}
    if len(modes) > 1:
        raise_to("warning", "bond mode mismatch (802.3ad and static)")
    rates = {_rate(side) for side in present if _rate(side)}
    if len(rates) > 1:
        raise_to("warning", "LACP rate differs between the two switches")
    return severity, reasons


def _paired_interfaces(first: Mapping[str, Any],
                       second: Optional[Mapping[str, Any]]) -> List[Tuple[str, str]]:
    """(name on the first switch, name on the second) of every MLAG interface.

    clagd pairs two bonds by their MLAG id, whatever they are called: the id
    decides, then the name. '' stands for the switch that has no such bond.
    """
    def interfaces(device: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
        return _mapping(_mapping(_mapping(device).get("clag")).get("interfaces"))

    def mlag_id(item: Any) -> str:
        value = str(_mapping(item).get("clagId", "")).strip()
        return "" if value in ("", "0", "None") else value

    left, right = interfaces(first), interfaces(second)
    by_id: Dict[str, List[str]] = {}
    for name in right:
        by_id.setdefault(mlag_id(right[name]), []).append(name)
    pairs: List[Tuple[str, str]] = []
    taken = set()
    for name in left:
        same_id = [other for other in by_id.get(mlag_id(left[name]), [])
                   if other not in taken] if mlag_id(left[name]) else []
        # One bond of that id on the other switch, else the bond of that name
        if len(same_id) == 1:
            partner = same_id[0]
        elif name in right and name not in taken and not (
                mlag_id(left[name]) and mlag_id(right[name])
                and mlag_id(left[name]) != mlag_id(right[name])):
            partner = name
        else:
            partner = ""
        if partner:
            taken.add(partner)
        pairs.append((name, partner))
    pairs.extend(("", name) for name in right if name not in taken)
    return sorted(pairs, key=lambda pair: (pair[0] or pair[1]).lower())


def correlate(devices: Mapping[str, Mapping[str, Any]], unread: bool = False,
              management: Optional[Mapping[str, str]] = None, alone: Any = frozenset(),
              linked: Mapping[str, Sequence[str]] = {}) -> List[Dict[str, Any]]:
    """One row per MLAG pair. ``unread``: a switch of the inventory is missing here.

    ``alone``: the switches that have never seen their peer. The second switch of the pair is still to come, and
    until then nothing that follows from it is an outage. ``linked``: {switch: its bonds that were up within a week}.

    ``management``: {address: switch} of the inventory. Who the peer is stands in no answer of
    a switch that has lost it, but its backup link leads to the management address of the peer.
    """
    sides = {
        hostname: _side(hostname, device) for hostname, device in devices.items()
        if _mapping(device.get("clag")).get("status")
    }
    by_id: Dict[str, List[str]] = {}
    for hostname, side in sides.items():
        if side["id"]:
            by_id.setdefault(side["id"], []).append(hostname)
    rows: List[Dict[str, Any]] = []
    seen = set()
    def pair_order(name):
        # Match reciprocal IDs before a stale reference can claim a peer
        # from a real pair, regardless of hostname ordering.
        side = sides[name]
        candidates = by_id.get(side["peer_id"], [])
        reciprocal = any(side["id"] and sides[other]["peer_id"] == side["id"]
                         for other in candidates if other != name)
        return not reciprocal, not candidates, name.lower()

    for hostname in sorted(sides, key=pair_order):
        if hostname in seen:
            continue
        first = sides[hostname]
        partners = [name for name in by_id.get(first["peer_id"], []) if name != hostname and name not in seen]
        if not partners and first["sys_mac"]:
            # A switch that lost its peer may not name it any more: the two
            # switches of a pair still share the system MAC
            partners = [
                name for name, side in sides.items()
                if name != hostname and name not in seen and side["sys_mac"] == first["sys_mac"]
                and side["peer_id"] in ("", first["id"])
                and (not first["peer_id"] or not side["id"] or first["peer_id"] == side["id"])
            ]
        partner = partners[0] if len(partners) == 1 else None
        second = sides[partner] if partner else None
        # The primary first, as clagctl lists it
        if second is not None and second["role"] == "primary" and first["role"] != "primary":
            first, second = second, first
        seen.update(side["hostname"] for side in (first, second) if side)
        reasons: List[str] = []
        severity, cause = "healthy", ""

        def raise_to(level: str, reason: str) -> None:
            nonlocal severity, cause
            reasons.append(reason)
            if severity != level and (level == "critical" or severity == "healthy"):
                severity, cause = level, reason

        both = [side for side in (first, second) if side]
        peer = "" if second else _mapping(management).get(first["backup_ip"], "")
        lost = "its peer alive"
        if peer and peer != first["hostname"]:
            lost = f"its peer {peer} alive" + (": clagd does not answer there" if peer in devices
                                              and not _mapping(devices[peer].get("clag")).get("status") else "")
        for side in both:
            if side["collection_error"]:
                raise_to("warning", f"{side['hostname']}: {side['collection_error']}")
            if not side["peer_alive"] and side["hostname"] in alone:
                raise_to("warning", f"{side['hostname']} has never seen its peer" + (f" {peer}" if peer and peer != first["hostname"] else ""))
            elif not side["peer_alive"]:
                raise_to("critical", f"{side['hostname']} does not see {lost}")
        if second is None:
            if first["peer_alive"] and not unread:
                raise_to("warning", "the peer switch is not in the collection")
        else:
            for side, peer in ((first, second), (second, first)):
                if side["peer_id"] and peer["id"] and side["peer_id"] != peer["id"]:
                    raise_to("critical", f"{side['hostname']} peer ID {side['peer_id']} "
                             f"does not match {peer['hostname']} ID {peer['id']}")
            if first["role"] and first["role"] == second["role"]:
                raise_to("warning" if {first["hostname"], second["hostname"]} <= set(alone) else "critical", f"both switches are {first['role']}")
            if first["sys_mac"] and second["sys_mac"] and first["sys_mac"] != second["sys_mac"]:
                raise_to("critical", "the system MAC differs between the two switches")
        told = set()        # both switches name the same one
        for side in both:
            for name, text in side["conflicts"].items():
                if name not in told:
                    told.add(name)
                    raise_to("warning", f"clagd on {side['hostname']}: {text}")
            if side["backup_ip"] and not side["backup_active"]:
                raise_to("warning", f"backup link of {side['hostname']} is inactive"
                         + (f" ({side['backup_reason']})" if side["backup_reason"] else ""))
            elif not side["backup_ip"]:
                raise_to("warning", f"{side['hostname']} has no backup link")
            peerlink = side["peerlink"]
            if peerlink.get("lacp") in ("Down", "No members"):
                raise_to("warning" if side["hostname"] in alone else "critical", f"peerlink of {side['hostname']} is down")
            elif peerlink.get("lacp") == "Degraded":
                raise_to("warning", f"peerlink of {side['hostname']} is degraded")
        peer_rates = {str(side["peerlink"].get("lacp_rate") or "") for side in both} - {""}
        if len(peer_rates) > 1:
            raise_to("warning", "LACP rate of the peerlink differs between the two switches")

        interfaces = []
        for left_name, right_name in _paired_interfaces(
                devices[first["hostname"]], devices[second["hostname"]] if second else None):
            # '' is no interface of a switch: that side is not configured
            left = _interface_side(left_name, devices[first["hostname"]])
            right = _interface_side(right_name, devices[second["hostname"]]) if second else None
            # The two bonds of one MLAG interface may be named differently
            name = (f"{left_name} / {right_name}"
                    if left_name and right_name and left_name != right_name
                    else left_name or right_name)
            level, why = _grade_interface(name, left, right, left_name in linked.get(first["hostname"], ())
                                          or second is not None and right_name in linked.get(second["hostname"], ()))
            interfaces.append({"name": name, "severity": level, "reasons": why,
                               "sides": [left, right] if right else [left]})
            if level not in ("healthy", "inactive"):
                raise_to(level, f"{name}: {'; '.join(why)}")
        if second is None and unread:
            reasons.append("the peer switch was not read in this scan")
            if severity == "healthy":
                severity = "partial_data"
        dual = sum(
            1 for item in interfaces
            if len(item["sides"]) == 2
            and all(side["present"] and side["status"].lower() == "dual"
                    for side in item["sides"])
        )
        rows.append({
            "key": first["hostname"] + "|" + (second["hostname"] if second else ""),
            "peer": peer if peer != first["hostname"] else "",
            "sides": both,
            "interfaces": interfaces,
            "dual": dual,
            "severity": severity,
            "reasons": reasons,
            "cause": cause,
        })
    order = {"critical": 0, "warning": 1, "partial_data": 2, "healthy": 3}
    rows.sort(key=lambda row: (order[row["severity"]], row["key"].lower()))
    return rows


def summary_counts(rows: Sequence[Mapping[str, Any]]) -> Dict[str, int]:
    interfaces = [item for row in rows for item in row["interfaces"]]
    return {
        "pairs": len(rows),
        "healthy": sum(row["severity"] == "healthy" for row in rows),
        "warning": sum(row["severity"] == "warning" for row in rows),
        "critical": sum(row["severity"] == "critical" for row in rows),
        "interfaces": len(interfaces),
        "single": sum(
            item["severity"] != "inactive" and any(side["status"].lower() == "single" for side in item["sides"])
            for item in interfaces
        ),
    }


def open_pairs(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The pairs that are not healthy, each with the first reason of its grade."""
    return [
        {"switches": sorted(side["hostname"] for side in row["sides"]),
         "severity": row["severity"], "cause": row["cause"]}
        for row in rows if row["severity"] in ("critical", "warning")
    ]


def _h(value: Any) -> str:
    return html.escape(str(value), quote=True)


def found(count: int) -> str:
    """Class of a card's number: a count of problems has the colour of its card."""
    return " found" if count else ""


def _rate_text(bond: Mapping[str, Any]) -> str:
    """fast or slow of this end, with what the far end asked for when it differs."""
    own, far = str(bond.get("lacp_rate") or ""), str(bond.get("partner_rate") or "")
    if not own:
        return "—"
    return own if not far or far == own else f"{own} (partner {far})"


def _row_html(index: int, row: Mapping[str, Any]) -> str:
    first = row["sides"][0]
    second = row["sides"][1] if len(row["sides"]) > 1 else {}
    peerlink = first["peerlink"]

    def device(side: Mapping[str, Any]) -> str:
        if not side:
            return "—"
        role = f" ({side['role']})" if side.get("role") else ""
        return _h(side["hostname"]) + _h(role)

    alive = all(side["peer_alive"] for side in row["sides"])
    backup = all(side["backup_active"] for side in row["sides"])
    rates = sorted({_rate_text(side["peerlink"]) for side in row["sides"]} - {"—"})
    status = row["severity"]
    return (
        f'<tr class="mlag-row status-{_h(status)}" data-mlag="{index}" data-status="{_h(status)}" '
        f'data-devices="{_h("|".join(side["hostname"] for side in row["sides"]))}" onclick="toggleMlag(this)">'
        f'<td class="cell-device">{device(first)}</td>'
        f'<td class="cell-peer">{device(second or {"hostname": row["peer"]} if row.get("peer") else second)}</td>'
        f'<td class="{"good" if alive else "bad"}">{"yes" if alive else "no"}</td>'
        f'<td class="{"good" if backup else "warn"}">{_h(first["backup_ip"] or "—")}'
        f'{"" if backup else " (inactive)"}</td>'
        f'<td><code>{_h(first["sys_mac"] or "—")}</code></td>'
        f'<td><code>{_h(peerlink.get("name") or "—")}</code> {_h(peerlink.get("lacp") or "")}</td>'
        f'<td>{_h(" / ".join(rates) or "—")}</td>'
        f'<td>{row["dual"]} / {len(row["interfaces"])}</td>'
        f'<td><span class="status-badge badge-{_h(status)}">{_h(status.replace("_", " ").upper())}</span></td>'
        "</tr>"
    )


def render_view(rows: Sequence[Mapping[str, Any]], *, updated: str, coverage_message: str = "") -> str:
    """The MLAG view of the EVPN-MH report: markup and the script that drives it.

    ``updated`` is HTML: the time of the report as report_time.py writes it.
    """
    counts = summary_counts(rows)
    partial = sum(row["severity"] == "partial_data" for row in rows)
    body = "\n".join(_row_html(index, row) for index, row in enumerate(rows))
    if not body:
        body = ('<tr class="empty-row"><td colspan="9">No MLAG pair was found in the current '
                "collection.</td></tr>")
    details = json.dumps(list(rows), separators=(",", ":"), ensure_ascii=True).replace("<", "\\u003c")
    return f"""
<div class="page-header">
  <div><div class="page-title">MLAG Analysis</div><div class="last-updated">Last Updated: {updated}</div></div>
  <div class="action-buttons">
    <button class="btn btn-secondary" onclick="openMlagRules()">⚙ Thresholds</button>
    <button id="mlag-run-analysis" class="btn btn-secondary" onclick="runAnalysis(this)">↻ Run Analysis</button>
    <button class="btn btn-primary" onclick="downloadMlagCSV()">⇩ Download CSV</button>
  </div>
</div>
{coverage_message}
<div class="summary-grid">
  <div class="summary-card" onclick="setMlagStatus('')"><div class="metric" id="mlag-pairs">{counts['pairs']}</div><div class="metric-label" id="mlag-pairs-label">MLAG Pairs{f" ({partial} partial data)" if partial else ""}</div></div>
  <div class="summary-card sev-healthy" onclick="setMlagStatus('healthy')"><div class="metric" id="mlag-healthy">{counts['healthy']}</div><div class="metric-label">Healthy</div></div>
  <div class="summary-card sev-warning" onclick="setMlagStatus('warning')"><div class="metric{found(counts['warning'])}" id="mlag-warning">{counts['warning']}</div><div class="metric-label">Warning</div></div>
  <div class="summary-card sev-critical" onclick="setMlagStatus('critical')"><div class="metric{found(counts['critical'])}" id="mlag-critical">{counts['critical']}</div><div class="metric-label">Critical</div></div>
  <div class="summary-card sev-inactive"><div class="metric" id="mlag-interfaces">{counts['interfaces']}</div><div class="metric-label">MLAG Interfaces</div></div>
  <div class="summary-card sev-bypass"><div class="metric{found(counts['single'])}" id="mlag-single">{counts['single']}</div><div class="metric-label">Single Connected</div></div>
</div>
<div class="dashboard-section">
  <div class="section-header">MLAG Pair Health (<span id="table-pairs">{counts['pairs']}</span> total)</div>
  <div class="table-wrap">
  <table id="mlag-table">
    <thead><tr>
      <th>Device</th><th>Peer Device</th><th>Peer Alive</th><th>Backup</th><th>System MAC</th>
      <th>Peerlink</th><th>Peerlink LACP Rate</th><th>Dual / Interfaces</th><th>Status</th>
    </tr></thead>
    <tbody id="mlag-body">{body}</tbody>
  </table>
  </div>
</div>
<div id="mlagRules" class="threshold-modal" role="dialog" aria-modal="true">
 <div class="modal-card"><div class="modal-head"><span>MLAG Health Rules</span><span class="close" onclick="closeMlagRules()">×</span></div>
 <div class="modal-body"><ul>
   <li><b>Healthy:</b> both switches see the peer alive, the backup link is active, the peerlink is up and every MLAG interface is dual connected, or waits for its server: down on both switches, with no link at its cables, and not up since the switches started nor in a scan of the last week.</li>
   <li><b>Warning:</b> inactive or missing backup link, an MLAG interface that is single connected, or down on one of the two switches or on both after it had a link, a conflict that clagd names (it keeps the bond up), bonds that it holds down after its start (init-delay), LACP not fully synchronized, an LACP rate that differs between the two switches, a peer switch that is not in the inventory, or one that was never seen: it is still to come.</li>
   <li><b>Partial data:</b> the peer switch was not read in this scan, and the other one sees it and has no finding.</li>
   <li><b>Critical:</b> the peer is not alive, both switches hold the same role, the system MAC differs, the peerlink is down, or clagd holds a bond down (proto-down) for another reason than its own start.</li>
   <li><b>LACP rate:</b> fast expects a partner frame every second and gives up after 3 seconds, slow every 30 seconds and gives up after 90. "partner" is what the far end asked for.</li>
   <li><b>Bond downs / link failures:</b> counters since boot. A bond that went down more often than its member links failed was lost to LACP timeouts (or a restart of the far end), not to the links.</li>
 </ul></div></div>
</div>
<script>
const MLAG_ROWS={details};
let mlagStatus='';
function mlagBond(b){{
  if(!b||!b.name)return '<div class="kv"><span>Bond</span><span>—</span></div>';
  const flaps=b.downs==null?'—':b.downs+' / '+(b.link_failures==null?'—':b.link_failures);
  const lost=b.downs_with_links_up>0;
  const members=(b.members||[]).map(m=>`<tr><td><code>${{esc(m.name)}}</code></td>
    <td class="${{String(m.mii).toLowerCase()==='up'?'good':'bad'}}">${{esc(m.mii||'—')}}</td>
    <td class="${{m.synced===false?'bad':(m.synced?'good':'')}}">${{m.synced==null?'—':(m.synced?'in-sync':'unsynced')}}</td>
    <td>${{esc(m.partner_rate||'—')}}</td>
    <td>${{m.link_failures==null?'—':m.link_failures}}</td>
    <td>${{m.actor_churned==null?'—':m.actor_churned}} / ${{m.partner_churned==null?'—':m.partner_churned}}</td></tr>`).join('');
  return `<div class="kv"><span>LACP</span><span class="${{b.lacp==='Synced'||b.lacp==='Static'||b.lacp==='Up'?'good':'warn'}}">${{esc(b.lacp||'—')}}</span></div>
    <div class="kv"><span>LACP Rate</span><span>${{esc(b.lacp_rate||'—')}}${{b.partner_rate&&b.partner_rate!==b.lacp_rate?' (partner '+esc(b.partner_rate)+')':''}}</span></div>
    <div class="kv"><span>Members Up</span><span>${{b.members_up??'—'}} / ${{(b.members||[]).length}}</span></div>
    <div class="kv"><span>Bond Downs / Link Failures</span><span class="${{lost?'warn':''}}">${{flaps}}${{lost?' — '+b.downs_with_links_up+' with the links up':''}}</span></div>
    ${{members?`<table class="member-table"><thead><tr><th>Member</th><th>MII</th><th>Actor/Partner Sync</th><th>Partner Rate</th><th>Link Failures</th><th>Churned A / P</th></tr></thead><tbody>${{members}}</tbody></table>`:''}}`;
}}
function mlagSide(side){{
  return `<div class="peer-card"><div class="peer-title">${{esc((side.role||'').toUpperCase()||'DEVICE')}} · ${{esc(side.hostname)}}</div>
    <div class="kv"><span>Priority</span><span>${{esc(side.priority??'—')}}</span></div>
    <div class="kv"><span>Peer Alive</span><span class="${{side.peer_alive?'good':'bad'}}">${{side.peer_alive?'yes':'no'}}</span></div>
    <div class="kv"><span>Backup</span><span class="${{side.backup_active?'good':'warn'}}">${{esc(side.backup_ip||'—')}}${{side.backup_vrf?' vrf '+esc(side.backup_vrf):''}} ${{side.backup_active?'(active)':'(inactive)'}}</span></div>
    <div class="kv"><span>System MAC</span><code>${{esc(side.sys_mac||'—')}}</code></div>
    <div class="kv"><span>Anycast IP</span><span>${{esc(side.anycast_ip||'—')}}</span></div>
    <div class="kv"><span>Peerlink</span><code>${{esc(side.peer_interface||'—')}}</code></div>
    ${{mlagBond(side.peerlink)}}</div>`;
}}
function mlagInterfaces(row){{
  if(!row.interfaces.length)return '';
  const cell=s=>{{
    if(!s||!s.present)return '<td colspan="4" class="warn">not configured</td>';
    const b=s.bond||{{}};
    const lost=b.downs_with_links_up>0;
    const rate=b.lacp_rate?(b.lacp_rate+(b.partner_rate&&b.partner_rate!==b.lacp_rate?' (partner '+b.partner_rate+')':'')):'—';
    return `<td class="${{s.status==='dual'?'good':'warn'}}">${{esc(s.status||'—')}}${{s.conflicts?' · conflict: '+esc(s.conflicts):''}}${{s.proto_down?' · proto-down: '+esc(s.proto_down):''}}</td>
      <td>${{esc(b.lacp||'—')}}${{b.members?' ('+b.members_up+'/'+b.members.length+')':''}}</td>
      <td>${{esc(rate)}}</td>
      <td class="${{lost?'warn':''}}">${{b.downs==null?'—':b.downs+' / '+(b.link_failures==null?'—':b.link_failures)}}</td>`;
  }};
  const head=row.sides.map(s=>`<th>${{esc(s.hostname)}}</th><th>LACP (members up)</th><th>LACP Rate</th><th>Bond Downs / Link Failures</th>`).join('');
  const lines=row.interfaces.map(i=>`<tr><td><code>${{esc(i.name)}}</code></td><td>${{esc(i.sides[0].clag_id??'')}}</td>${{i.sides.map(cell).join('')}}
    <td><span class="status-badge badge-${{esc(i.severity)}}">${{esc(i.severity==='inactive'?(i.sides.length>1?'DOWN ON BOTH':'DOWN'):i.severity.toUpperCase())}}</span></td></tr>`).join('');
  return `<table class="member-table mlag-interfaces"><thead><tr><th>MLAG Interface</th><th>ID</th>${{head}}<th>Status</th></tr></thead><tbody>${{lines}}</tbody></table>`;
}}
function toggleMlag(tr){{
  const open=tr.nextElementSibling&&tr.nextElementSibling.classList.contains('detail-row');
  document.querySelectorAll('#mlag-body tr.detail-row').forEach(r=>r.remove());
  if(open)return;
  const row=MLAG_ROWS[Number(tr.dataset.mlag)];
  if(!row)return;
  const detail=document.createElement('tr');
  detail.className='detail-row';
  const note=row.reasons.length?`<div class="detail-note">${{row.reasons.map(esc).join('<br>')}}</div>`:'';
  detail.innerHTML=`<td colspan="9"><div class="detail-panel"><div class="detail-title">${{row.sides.map(s=>esc(s.hostname)).join(' ↔ ')}}</div>
    <div class="compare-grid">${{row.sides.map(mlagSide).join('')}}</div>${{mlagInterfaces(row)}}${{note}}</div></td>`;
  tr.after(detail);
}}
function setMlagStatus(value){{
  mlagStatus=value;
  document.querySelectorAll('#mlag-body tr.detail-row').forEach(r=>r.remove());
  document.querySelectorAll('#mlag-body tr.mlag-row').forEach(r=>{{r.style.display=!value||r.dataset.status===value?'':'none';}});
}}
function openMlagRules(){{document.getElementById('mlagRules').classList.add('show');}}
function closeMlagRules(){{document.getElementById('mlagRules').classList.remove('show');}}
document.getElementById('mlagRules').addEventListener('click',e=>{{if(e.target.id==='mlagRules')closeMlagRules();}});
// The pairs the table shows: not hidden by a status card, by a column
// filter or by the lifecycle scope of the page.
function mlagShown(){{
  const rows=Array.from(document.querySelectorAll('#mlag-body tr.mlag-row'));
  return rows.filter(r=>r.style.display!=='none'&&!r.classList.contains('tf-hidden')&&!r.classList.contains('nfa-lifecycle-hidden'))
    .map(r=>MLAG_ROWS[Number(r.dataset.mlag)]).filter(Boolean);
}}
// A lifecycle scope hides the pairs outside it: the cards count what is left.
// A status card is a filter of the table and leaves the cards as they are.
function recountMlagCards(){{
  const all=Array.from(document.querySelectorAll('#mlag-body tr.mlag-row'));
  const scoped=all.some(r=>r.getAttribute('data-lifecycle-scoped-row')==='1');
  const rows=(scoped?all.filter(r=>r.getAttribute('data-lifecycle-scoped-row')==='1'&&!r.classList.contains('nfa-lifecycle-hidden')):all)
    .map(r=>MLAG_ROWS[Number(r.dataset.mlag)]).filter(Boolean);
  const interfaces=rows.flatMap(row=>row.interfaces);
  const set=(id,n)=>{{const el=document.getElementById(id);if(el&&el.textContent!==String(n))el.textContent=n;}};
  set('mlag-pairs',rows.length);
  const partial=rows.filter(row=>row.severity==='partial_data').length;
  set('mlag-pairs-label','MLAG Pairs'+(partial?` (${{partial}} partial data)`:''));
  set('table-pairs',rows.length);
  ['healthy','warning','critical'].forEach(level=>set('mlag-'+level,rows.filter(row=>row.severity===level).length));
  set('mlag-interfaces',interfaces.length);
  set('mlag-single',interfaces.filter(i=>i.severity!=='inactive'&&i.sides.some(s=>String(s.status||'').toLowerCase()==='single')).length);
}}
{{
  const mlagBody=document.getElementById('mlag-body');
  if(mlagBody&&window.MutationObserver){{
    new MutationObserver(recountMlagCards).observe(mlagBody,{{subtree:true,attributes:true,attributeFilter:['class','data-lifecycle-scoped-row']}});
  }}
}}
function downloadMlagCSV(){{
  const lines=[['Device','Role','Peer Device','Peer Alive','Backup','Backup Active','System MAC','MLAG Interface','ID','Connection','LACP','LACP Rate','Partner Rate','Members Up','Members','Bond Downs','Link Failures','Status']];
  mlagShown().forEach(row=>row.sides.forEach((side,n)=>{{
    const other=row.sides[1-n]||{{}};
    const base=[side.hostname,side.role,other.hostname||row.peer||'',side.peer_alive?'yes':'no',side.backup_ip,side.backup_active?'yes':'no',side.sys_mac];
    const line=(name,id,connection,b,status)=>lines.push(base.concat([name,id,connection,b.lacp||'',b.lacp_rate||'',b.partner_rate||'',b.members_up??'',(b.members||[]).length,b.downs??'',b.link_failures??'',status]));
    line(side.peerlink.name||'','','peerlink',side.peerlink,row.severity);
    row.interfaces.forEach(i=>{{const s=i.sides[n];if(s&&s.present)line(s.name||i.name,s.clag_id,s.status,s.bond||{{}},i.severity);}});
  }}));
  const csv=lines.map(line=>line.map(v=>`"${{String(v??'').replace(/"/g,'""')}}"`).join(',')).join('\\n');
  const a=document.createElement('a');a.href=URL.createObjectURL(nfaCSV(csv));a.download='mlag-analysis.csv';a.click();URL.revokeObjectURL(a.href);
}}
</script>
"""
