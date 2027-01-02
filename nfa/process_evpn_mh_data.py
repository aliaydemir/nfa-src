#!/usr/bin/env python3
"""Build the static EVPN Multi-Homing analysis report.

The collector owns switch access and emits one marker-delimited snapshot per
device.  This module is deliberately read-only: it correlates effective ESIs,
the BGP EAD view, applied bond configuration and Linux LACP state, then writes
one atomic HTML report under ``monitor-results``.
"""

from __future__ import annotations

import html
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from collection_freshness import (
    asset_snapshot_is_authoritative,
    asset_snapshot_is_valid,
    is_current_collection,
    read_asset_snapshot,
)
import export_artifacts
import mlag_analysis
from report_time import local_time
from process_fabric_check_data import expand_interface_spec, get_configs_dir

try:
    from device_names import canonical
except Exception:
    def canonical(_n):
        return _n


SECTION_HEADERS = {
    "=== EVPN MH GLOBAL JSON ===": "global",
    "=== EVPN MH ESI JSON ===": "esi",
    "=== EVPN MH BGP ESI JSON ===": "bgp_esi",
    "=== EVPN MH ES EVI TEXT ===": "es_evi",
    "=== EVPN MH BGP ES EVI TEXT ===": "bgp_es_evi",
    "=== EVPN MH INTERFACES APPLIED JSON ===": "interfaces",
    "=== EVPN MH LINK DETAIL JSON ===": "links",
    "=== EVPN MH BYPASS STATE ===": "bypass",
    # MLAG travels in the same section: clagd and the bonds of the kernel
    "=== MLAG CLAG JSON ===": "mlag_clag",
    "=== MLAG BONDS ===": "mlag_bonds",
}
COLLECTION_ERROR = "__NFA_COLLECTION_ERROR__:"
COVERAGE_RE = re.compile(
    r"^__NFA_EVPN_MH_COVERAGE__:([A-Z_]+):([A-Z_]+)$"
)
LOCAL_COUNT_RE = re.compile(r"^__NFA_EVPN_MH_LOCAL_ESI__:([0-9]+)$")
COLLECTION_UTC_RE = re.compile(r"^__NFA_EVPN_MH_COLLECTION_UTC__:(\S+)$")
EVI_RE = re.compile(
    r"^\s*(?P<vni>[0-9]+)\s+"
    r"(?P<esi>[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){9})\s+"
    r"(?P<flags>\S+)(?:\s+(?P<vteps>.*))?$"
)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _json_section(lines: Sequence[str]) -> Any:
    payload = "\n".join(
        line for line in lines
        if not line.startswith("__NFA_") and line.strip()
    ).strip()
    if not payload:
        return {}
    return json.loads(payload)


def parse_snapshot(content: str) -> Dict[str, Any]:
    """Parse one collector snapshot without converting failures into zeros."""
    bodies: Dict[str, List[str]] = {name: [] for name in SECTION_HEADERS.values()}
    coverage: Dict[str, str] = {}
    errors: List[str] = []
    current: Optional[str] = None
    local_count = 0
    collection_utc = ""

    for raw_line in content.splitlines():
        line = raw_line.rstrip("\r")
        if line in SECTION_HEADERS:
            current = SECTION_HEADERS[line]
            continue
        match = COVERAGE_RE.match(line)
        if match:
            coverage[match.group(1)] = match.group(2)
            continue
        match = LOCAL_COUNT_RE.match(line)
        if match:
            local_count = int(match.group(1))
            continue
        match = COLLECTION_UTC_RE.match(line)
        if match:
            collection_utc = match.group(1)
            continue
        if line.startswith(COLLECTION_ERROR):
            errors.append(line[len(COLLECTION_ERROR):])
            continue
        if line.startswith("__NFA_"):
            continue
        if current is not None:
            bodies[current].append(line)

    parsed: Dict[str, Any] = {
        "coverage": coverage,
        "errors": errors,
        "local_count": local_count,
        "collection_utc": collection_utc,
    }
    for name in ("global", "esi", "bgp_esi", "interfaces", "links"):
        try:
            parsed[name] = _json_section(bodies[name])
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            parsed[name] = {} if name != "links" else []
            parsed["errors"].append(f"{name.upper()}_JSON:{exc}")
    # An explicit empty object is a valid zero. An empty file or a lost
    # ESI body cannot contradict a positive local segment count. The
    # collector counts matching lines, so a compact JSON line may hold
    # more than one local record.
    mlag_only = ("MLAG" in coverage and "ESI" not in coverage and not local_count
                 and "=== EVPN MH" not in content)
    if coverage.get("ESI") == "ERROR" and "EVPN_MH_ESI" not in errors:
        errors.append("EVPN_MH_ESI")
    if not mlag_only and not any(line.strip() for line in bodies["esi"]):
        errors.append("ESI_JSON:missing ESI data")
    elif not isinstance(parsed["esi"], Mapping) or local_count > sum(
        bool(_mapping(value).get("local-interface")) for value in parsed["esi"].values()
    ):
        errors.append("ESI_JSON:incomplete local ESI data")
    parsed["es_evi"] = _parse_evi_lines(bodies["es_evi"])
    parsed["bgp_es_evi"] = _parse_evi_lines(bodies["bgp_es_evi"])
    parsed["bypass"] = _parse_bypass_lines(bodies["bypass"])
    parsed["mlag"] = mlag_analysis.parse_device(
        bodies["mlag_clag"], bodies["mlag_bonds"], require_response=coverage.get("MLAG") == "OK"
    )
    return parsed


def _parse_evi_lines(lines: Iterable[str]) -> Dict[str, List[Dict[str, Any]]]:
    result: Dict[str, List[Dict[str, Any]]] = {}
    for line in lines:
        match = EVI_RE.match(line)
        if not match:
            continue
        esi = match.group("esi").lower()
        result.setdefault(esi, []).append({
            "vni": int(match.group("vni")),
            "flags": match.group("flags"),
            "vteps": (match.group("vteps") or "").strip(),
        })
    return result


def _parse_bypass_lines(lines: Iterable[str]) -> Dict[Tuple[str, str], int]:
    result: Dict[Tuple[str, str], int] = {}
    for line in lines:
        if line.startswith("__NFA_"):
            continue
        fields = line.split("|")
        if len(fields) != 3:
            continue
        bond, member, value = (field.strip() for field in fields)
        if not bond or not member:
            continue
        try:
            result[(bond, member)] = int(value)
        except ValueError:
            continue
    return result


def _reported_flag(item: Mapping[str, Any], name: str) -> Optional[bool]:
    value = _mapping(item.get("flags")).get(name)
    if value in ("on", "yes", True):
        return True
    if value in ("off", "no", False):
        return False
    return None


def _flag(item: Mapping[str, Any], name: str) -> bool:
    return _reported_flag(item, name) is True


def _link_map(value: Any) -> Dict[str, Mapping[str, Any]]:
    if not isinstance(value, list):
        return {}
    return {
        str(item.get("ifname")): item
        for item in value
        if isinstance(item, Mapping) and item.get("ifname")
    }


def _bridge_vlans(interface: Mapping[str, Any]) -> List[str]:
    values: Set[str] = set()
    domains = _mapping(_mapping(interface.get("bridge")).get("domain"))
    for domain in domains.values():
        config = _mapping(domain)
        access = config.get("access")
        if access is not None and str(access):
            values.add(str(access))
        vlans = config.get("vlan")
        if isinstance(vlans, Mapping):
            values.update(str(value) for value in vlans)
        elif isinstance(vlans, list):
            values.update(str(value) for value in vlans)
    return sorted(values, key=lambda value: (not value.isdigit(), int(value) if value.isdigit() else value))


_NV_INTERFACE_RE = re.compile(r"^nv set interface (\S+) (.+)$")
_NV_SEGMENT_DEFAULT_RE = re.compile(
    r"^nv set evpn multihoming segment (mac-address|df-preference) (\S+)$")


def config_interfaces(config_text: str) -> Dict[str, Dict[str, Any]]:
    """Per-interface segment, bond and bridge settings from a collected
    ``nv config show -o commands`` export, in the shape of the NVUE tree.

    Cumulus Linux 5.18 leaves the bond and EVPN subtrees out of the list view
    of ``nv show interface --applied``, so the page had no ES MAC, local ID,
    bypass setting or VLANs to show.
    """
    interfaces: Dict[str, Dict[str, Any]] = {}

    def setting(port: str, *path: str) -> Dict[str, Any]:
        node = interfaces.setdefault(port, {})
        for key in path:
            node = node.setdefault(key, {})
        return node

    # Fabric-wide defaults: "nv set evpn multihoming segment mac-address ..."
    defaults: Dict[str, str] = {}
    for line in config_text.splitlines():
        line = line.strip()
        fabric_wide = _NV_SEGMENT_DEFAULT_RE.match(line)
        if fabric_wide:
            defaults[fabric_wide.group(1)] = fabric_wide.group(2)
            continue
        match = _NV_INTERFACE_RE.match(line)
        if not match:
            continue
        spec, rest = match.groups()
        words = rest.split()
        for port in expand_interface_spec(spec):
            if words[:3] == ["evpn", "multihoming", "segment"] and len(words) == 5:
                setting(port, "evpn", "multihoming", "segment")[words[3]] = words[4]
            elif words[:2] == ["bond", "member"] and len(words) == 3:
                for member in expand_interface_spec(words[2]):
                    setting(port, "bond", "member")[member] = {}
            elif words[0] == "bond" and len(words) == 3:
                setting(port, "bond")[words[1]] = words[2]
            elif words[:2] == ["bridge", "domain"] and len(words) == 5 \
                    and words[3] in ("access", "vlan"):
                domain = setting(port, "bridge", "domain", words[2])
                if words[3] == "access":
                    domain["access"] = words[4]
                else:
                    for vlan in words[4].split(","):
                        domain.setdefault("vlan", {})[vlan] = {}
    for settings in interfaces.values():
        segment = _mapping(_mapping(settings.get("evpn")).get("multihoming")).get("segment")
        if isinstance(segment, dict):
            for key, value in defaults.items():
                segment.setdefault(key, value)
    return interfaces


def _member_runtime(link: Mapping[str, Any]) -> Mapping[str, Any]:
    linkinfo = _mapping(link.get("linkinfo"))
    return _mapping(linkinfo.get("info_slave_data"))


def _bond_runtime(link: Mapping[str, Any]) -> Mapping[str, Any]:
    return _mapping(_mapping(link.get("linkinfo")).get("info_data"))


def _lacp_state(
    members: Sequence[str],
    links: Mapping[str, Mapping[str, Any]],
    bypass: Mapping[Tuple[str, str], int],
    bond: str,
    bond_up: bool,
    mode: str,
) -> Tuple[str, bool, List[Dict[str, Any]]]:
    details: List[Dict[str, Any]] = []
    active_bypass = False
    static = str(mode).lower() in {"static", "balance-xor", "xor"}

    def flags(value):
        if isinstance(value, list) and all(isinstance(flag, str) for flag in value):
            return value
        return None

    for member in members:
        runtime = _member_runtime(links.get(member, {}))
        actor = flags(runtime.get("ad_actor_oper_port_state_str"))
        partner = flags(runtime.get("ad_partner_oper_port_state_str"))
        member_bypass = bypass.get((bond, member), 0) == 1
        active_bypass = active_bypass or member_bypass
        required = {"in_sync", "collecting", "distributing"}
        mii = str(runtime.get("mii_status") or "").strip().upper()
        missing_flags = not static and not member_bypass and (actor is None or partner is None)
        synced = (mii == "UP" and required.issubset(actor or ())
                  and required.issubset(partner or ()))
        details.append({
            "name": member,
            "state": str(runtime.get("state", "")),
            "mii": mii,
            "actor": actor or [],
            "partner": partner or [],
            "missing_flags": missing_flags,
            "bypass": member_bypass,
            "synced": synced,
            # What the far end asked for: fast when it set the short timeout
            "partner_rate": (
                "" if not partner
                else "fast" if any("short_timeout" in flag for flag in partner) else "slow"
            ),
            "speed": runtime.get("speed", ""),
        })
    if active_bypass and not static:
        return "Bypass", True, details
    if not bond_up:
        return "Down", False, details
    if not members:
        return "No members", False, details
    # A failed read on one member must not hide a measured fault on another.
    if any(item["mii"] == "DOWN" or
           (not static and item["mii"] == "UP" and
            not item["missing_flags"] and not item["synced"]) for item in details):
        return "Degraded", False, details
    if any(item["mii"] != "UP" or item["missing_flags"] for item in details):
        return "Unknown", False, details
    return ("Static" if static else "Synced"), False, details


def build_attachment(
    hostname: str,
    esi: str,
    operational: Mapping[str, Any],
    snapshot: Mapping[str, Any],
) -> Dict[str, Any]:
    bond = str(operational.get("local-interface", ""))
    interfaces = _mapping(snapshot.get("interfaces"))
    if isinstance(interfaces.get("interface"), Mapping):
        interfaces = _mapping(interfaces.get("interface"))
    interface = _mapping(interfaces.get(bond))
    # What the device did not report for this bond comes from its collected
    # configuration.
    configured = _mapping(_mapping(snapshot.get("config_interfaces")).get(bond))
    segment = _mapping(
        _mapping(_mapping(interface.get("evpn")).get("multihoming")).get("segment")
    ) or _mapping(
        _mapping(_mapping(configured.get("evpn")).get("multihoming")).get("segment")
    )
    bond_config = _mapping(interface.get("bond")) or _mapping(configured.get("bond"))
    links = _link_map(snapshot.get("links"))
    bond_link = _mapping(links.get(bond))
    members_value = bond_config.get("member")
    members = (
        sorted(str(member) for member in members_value)
        if isinstance(members_value, Mapping) else []
    )
    if not members:
        members = sorted(
            name for name, link in links.items()
            if str(link.get("master", "")) == bond
            and _mapping(link.get("linkinfo")).get("info_slave_kind") == "bond"
        )
    runtime = _bond_runtime(bond_link)
    bond_mode = str(bond_config.get("mode") or runtime.get("mode") or "")
    # fast or slow: the kernel says what the bond runs with; the bonding
    # file of the MLAG block has it too, for every bond of the device
    lacp_rate = str(
        runtime.get("ad_lacp_rate")
        or _mapping(_mapping(_mapping(snapshot.get("mlag")).get("bonds")).get(bond)).get("lacp_rate")
        or ""
    ).lower()
    ad_info = _mapping(runtime.get("ad_info"))
    # The kernel bond can have carrier while the EVPN segment is inactive.
    kernel_state = str(bond_link.get("operstate", "")).upper()
    oper = _reported_flag(operational, "oper-up")
    bond_up = kernel_state == "UP" if oper is None else oper
    ready_bgp = _reported_flag(operational, "ready-for-bgp")
    warnings = []
    if oper is False and kernel_state == "UP":
        warnings.append("EVPN oper-up off while kernel bond is UP")
    elif oper is True and kernel_state == "DOWN":
        warnings.append("EVPN oper-up on while kernel bond is DOWN")
    if ready_bgp is False:
        warnings.append("ready-for-bgp off")
    lacp, bypass_active, member_details = _lacp_state(
        members, links, _mapping(snapshot.get("bypass")), bond, bond_up, bond_mode
    )
    # The ES record and VNI memberships come from separate commands. A
    # failed one leaves only its own data unknown, even on the same peer.
    errors = [str(error) for error in snapshot.get("errors") or []]
    esi_partial = any(error == "EVPN_MH_BGP_ESI" or error.startswith("BGP_ESI_JSON:")
                      for error in errors)
    evi_partial = "EVPN_MH_BGP_ES_EVI" in errors
    bgp_item = {} if esi_partial else _mapping(_mapping(snapshot.get("bgp_esi")).get(esi))
    evi_rows = [] if evi_partial else _mapping(snapshot.get("bgp_es_evi")).get(esi, [])
    vnis = sorted({
        int(row["vni"]) for row in evi_rows
        if isinstance(row, Mapping) and isinstance(row.get("vni"), int)
    })

    # Remote-only ES-EVI entries do not claim local bridge membership: bgpd has one for a VLAN
    # that the other switch has on its bond, and this one on other ports alone.
    def local_vnis(rows):
        return {row["vni"] for row in rows if isinstance(row, Mapping)
                and isinstance(row.get("vni"), int) and "L" in str(row.get("flags", ""))}

    own_vnis = local_vnis(evi_rows) if any("R" in str(row.get("flags", "")) for row in evi_rows if isinstance(row, Mapping)) else set(vnis)
    incomplete = []
    for member in member_details:
        if member["mii"] == "DOWN":
            warnings.append(f'{member["name"]} physical link down')
        elif member["mii"] != "UP":
            incomplete.append(f'{member["name"]} physical state unavailable')
        elif member["missing_flags"]:
            incomplete.append(f'{member["name"]} LACP flags unavailable')
    df = _flag(operational, "designated-forward")
    non_df = _flag(operational, "non-designated-forward")
    if bond_up and _flag(operational, "remote") and not bypass_active:
        if df and non_df:
            warnings.append("conflicting DF and non-DF flags")
        elif not (df or non_df):
            incomplete.append("missing DF role")

    def number(source, field):
        if field not in source:
            return None
        value = str(source[field]).strip()
        if value.isdecimal() and len(value) <= 20:
            return int(value)
        incomplete.append(f"invalid {field}")
        return None

    preference = number(segment if "df-preference" in segment else operational, "df-preference")
    vni_count = number(operational, "vni-count")
    mac_count = number(operational, "mac-count")
    if not evi_partial and vni_count is not None and vni_count != len(own_vnis):
        incomplete.append(f"reported {vni_count} VNIs but observed {len(own_vnis)} EVI memberships")
        evi_partial = True
    # Compare independently observed local sets only when both are present.
    if (not evi_partial and "EVPN_MH_ES_EVI" not in errors
            and _mapping(snapshot.get("coverage")).get("ES_EVI") != "ERROR"):
        local = local_vnis(_mapping(snapshot.get("es_evi")).get(esi, []))
        advertised = local_vnis(evi_rows)
        if local and advertised and local != advertised:
            warnings.append(f"local ES-EVI VNI membership mismatch: {sorted(local)} "
                            f"vs BGP {sorted(advertised)}")
    inconsistent = (
        (number(bgp_item, "inconsistent-vni-count") or 0) > 0
        or any("I" in str(row.get("flags", "")) for row in evi_rows)
    )
    return {
        "hostname": hostname,
        "bond": bond,
        "description": str(
            interface.get("description") or bond_link.get("ifalias") or ""
        ),
        "esi": esi,
        "df_preference": preference,
        "df": df,
        "non_df": non_df,
        "oper_up": bond_up,
        "ready_bgp": ready_bgp,
        "remote": _flag(operational, "remote"),
        "remote_vteps": sorted(str(value) for value in _mapping(
            operational.get("remote-vtep")
        )),
        "mac_count": mac_count,
        "vni_count": vni_count,
        "vnis": vnis,
        # Not for the page
        "_own_vnis": own_vnis,
        "_marked_vnis": {row["vni"] for row in evi_rows if isinstance(row, Mapping) and "I" in str(row.get("flags", ""))},
        "vlans": _bridge_vlans(interface) or _bridge_vlans(configured),
        "segment_mac": str(segment.get("mac-address", "")),
        "local_id": segment.get("local-id", segment.get("identifier", "")),
        "segment_state": str(segment.get("state", "")),
        "members": members,
        "member_details": member_details,
        "lacp": lacp,
        "lacp_rate": lacp_rate,
        "partner_rate": "/".join(sorted({
            item["partner_rate"] for item in member_details if item["partner_rate"]
        })),
        "bypass_configured": str(bond_config.get("lacp-bypass", "")).lower()
            in {"on", "enabled", "true"},
        "bypass_active": bypass_active,
        "actor_key": ad_info.get("actor_key", ""),
        "partner_key": ad_info.get("partner_key", ""),
        "partner_mac": str(ad_info.get("partner_mac", "")),
        "aggregator": ad_info.get("aggregator", ""),
        "num_ports": ad_info.get("num_ports", ""),
        "inconsistent": inconsistent,
        "bgp_present": bool(bgp_item),
        "bgp_partial": esi_partial or evi_partial,
        "bgp_esi_partial": esi_partial,
        "bgp_evi_partial": evi_partial,
        "originator_ip": str(bgp_item.get("originator-ip", "")),
        "rd": str(bgp_item.get("rd", "")),
        "collection_partial": bool(snapshot.get("errors") or incomplete),
        "incomplete": incomplete,
        "warnings": warnings,
    }


def correlate_snapshots(
    snapshots: Mapping[str, Mapping[str, Any]], unread: bool = False
) -> List[Dict[str, Any]]:
    """One row per segment. ``unread``: a switch of the inventory is missing here."""
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    conflicts: Dict[str, List[str]] = {}
    for hostname, source in snapshots.items():
        # JSON object keys retain the collector's hex casing. Normalize
        # once per device so matching an ES never requires a linear lookup
        # per attachment. A second spelling is not a second PE.
        snapshot = dict(source)
        for section in ("esi", "bgp_esi", "bgp_es_evi", "es_evi"):
            canonical: Dict[str, Any] = {}
            for key, value in _mapping(source.get(section)).items():
                esi = str(key).lower()
                if esi in canonical and canonical[esi] != value:
                    conflicts.setdefault(esi, []).append(f"{hostname} {section}")
                    # Keep a local attachment visible if a remote-only
                    # entry for this segment came first.
                    if section != "esi" or _mapping(canonical[esi]).get("local-interface"):
                        continue
                canonical[esi] = value
            snapshot[section] = canonical
        for esi, operational_value in snapshot["esi"].items():
            operational = _mapping(operational_value)
            if not operational.get("local-interface"):
                continue
            grouped.setdefault(esi, []).append(
                build_attachment(hostname, esi, operational, snapshot)
            )

    rows: List[Dict[str, Any]] = []
    for esi, attachments in sorted(grouped.items()):
        attachments.sort(key=lambda item: item["hostname"].lower())
        # The other PE of a segment that still has one is the switch that
        # was not read, not a missing PE.
        unread_peer = unread and len(attachments) == 1 and attachments[0]["remote"]
        orphan = len(attachments) == 1 and not unread_peer
        # An Ethernet Segment may be attached to more than two switches
        # (the two-switch limit applies to Spectrum A1 only), so its size is
        # no fault; exactly one of its active PEs must be the DF.
        many_pes = len(attachments) > 2
        bypass_active = any(item["bypass_active"] for item in attachments)
        inconsistent = any(item["inconsistent"] for item in attachments)
        all_oper = all(item["oper_up"] for item in attachments)
        all_remote = len(attachments) >= 2 and all(
            item["remote"] for item in attachments
        )
        # Two operational remote PEs claiming DF suffice to prove a conflict.
        # An unrelated inactive attachment cannot undo that evidence, and
        # its own stale DF flag must not contribute to the count.
        active = [item for item in attachments if item["oper_up"]]
        df_count = sum(
            1 for item in active
            if item["remote"] and item["df"] and not item["non_df"] and not item["bypass_active"]
        )
        dual_df_conflict = df_count >= 2
        # A stale DF flag on a down bond cannot satisfy the election.
        # Require positive non-DF evidence for each active member.
        no_df_conflict = (
            len(active) >= 2 and df_count == 0 and not bypass_active
            and all(item["remote"] and item["non_df"] and not item["df"] for item in active)
        )
        lacp_degraded = any(
            item["lacp"] not in {"Synced", "Bypass", "Static", "Unknown"} for item in attachments
            if item["oper_up"]
        )
        # Only missing views are unknown. A third PE cannot invalidate a
        # disagreement already observed on two successfully collected PEs.
        members = {item["hostname"]: item["_own_vnis"] for item in attachments if not item["bgp_evi_partial"]}
        uneven = set().union(*members.values()) - set.intersection(*members.values()) if members else set()
        vni_mismatch = bool(uneven)
        lacks = {name: sorted(uneven - vnis) for name, vnis in sorted(members.items()) if uneven - vnis}
        # A VLAN that one of them does not have yet: bgpd logs it, and the servers that are there go on.
        # Where all have the same VNIs, BGP has lost the routes of one.
        inconsistent = inconsistent and not vni_mismatch
        bgp_missing = any(not item["bgp_present"] for item in attachments
                          if not item["bgp_esi_partial"])
        suppressed_bgp_checks = any(item["bgp_partial"] for item in attachments)
        warnings = [f"{item['hostname']} {reason}" for item in attachments
                    for reason in item["warnings"]]
        incomplete = [f"{item['hostname']} {reason}" for item in attachments
                      for reason in item["incomplete"]]

        faults = [text for found, text in (
            (inconsistent, "BGP reports inconsistent VNI state"),
            (dual_df_conflict, "both active remote PEs are DF" if len(attachments) == 2
             else f"{df_count} active PEs are DF"),
            (no_df_conflict, "no active PE is DF"),
        ) if found]
        if faults:
            status = "critical"
        elif bypass_active:
            status = "bypass"
        elif not all_oper:
            status = "inactive"
        elif (not (all_remote or unread_peer) or lacp_degraded or vni_mismatch or bgp_missing
              or esi in conflicts or warnings):
            status = "warning"
        elif suppressed_bgp_checks or incomplete or unread_peer:
            # Informational, not a warning: the coverage banner already
            # discloses the partial collection.
            status = "partial_data"
        else:
            status = "healthy"

        reasons = warnings + incomplete
        if esi in conflicts:
            reasons.append("conflicting ESI records on " + ", ".join(sorted(set(conflicts[esi]))))
        reasons += faults
        if bypass_active:
            reasons.append("LACP bypass active")
        if not all_oper:
            reasons.append("one or more local bonds inactive")
        if orphan:
            reasons.append("peer PE not found")
        if unread_peer:
            reasons.append("peer PE not read in this scan")
        if len(attachments) >= 2 and not all_remote and not bypass_active:
            reasons.append("remote ES peer not operational")
        if lacp_degraded:
            reasons.append("LACP not fully synchronized")
        if vni_mismatch:
            reasons.append("VNI membership mismatch: " + _lacking(lacks))
        if bgp_missing:
            reasons.append("BGP ES record missing")
        if suppressed_bgp_checks:
            reasons.append(
                "partial BGP collection on a peer (only unavailable views skipped)"
            )
        if not reasons:
            reasons.append("operational and synchronized")
        if many_pes:
            # The table has two device columns; name the whole group here.
            reasons.append("segment on %d PEs: %s" % (
                len(attachments),
                ", ".join(item["hostname"] for item in attachments),
            ))

        rows.append({
            "esi": esi,
            "attachments": attachments,
            "status": status,
            "faults": faults,
            "reason": "; ".join(reasons),
            "orphan": orphan,
            "inconsistent": inconsistent,
            "lacks": lacks,
            "bypass_active": bypass_active,
            "vnis": sorted({vni for item in attachments for vni in item["vnis"]}),
        })
    return rows


def _lacking(lacks: Mapping[str, Sequence[int]]) -> str:
    return ", ".join(f"{name} lacks {', '.join(map(str, vnis[:3]))}" + (f" (+{len(vnis) - 3} more)" if len(vnis) > 3 else "")
                     for name, vnis in lacks.items())


# A VLAN goes to one switch of a pair tonight and to the other tomorrow
UNEVEN_SECONDS = 26 * 3600


def judge_forgotten_vlans(rows: Sequence[Dict[str, Any]], read: Any, results: Path, now: int) -> None:
    """Make a segment critical whose switches have not had the same VNIs for more than a day: what the servers
    send by way of the one that lacks a VLAN is lost, and nobody is about to add it any more.

    ``open-segment-lacks.json`` has {switch: {VNI that it lacks: since when}}. *read*: the switches that answered.
    """
    path = results / "open-segment-lacks.json"
    try:
        known, told = _mapping(json.loads(path.read_text(encoding="utf-8"))), ()
    except (OSError, ValueError):
        known, told = {}, ()
        try:    # Up to 0.1.88 such a segment was critical at once. It is not over because NFA was updated
            told = {row["esi"] for row in json.loads((results / "summary" / "evpn-mh-summary.json").read_text(encoding="utf-8")).get("es_open") or ()
                    if "inconsistent VNI" in row["cause"]}
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            pass
    lacking: Dict[str, Dict[str, int]] = {}
    for row in rows:
        for host, vnis in row["lacks"].items():
            for vni in map(str, vnis):
                since = 0 if row["esi"] in told else _mapping(known.get(host)).get(vni, now)
                lacking.setdefault(host, {})[vni] = min(since, lacking.get(host, {}).get(vni, since))
    # The peer that lacks it was not read in this scan, and the mark of bgpd stands there alone
    absent = {vni for host, vnis in known.items() if host not in read for vni in _mapping(vnis)}
    for row in rows:
        marked = {str(vni) for item in row["attachments"] for vni in item["_marked_vnis"]}
        if len(row["attachments"]) == 1 and row["inconsistent"] and marked and marked <= absent:
            row["reason"] = "; ".join(part for part in row["reason"].split("; ") if part not in row["faults"])
            row["status"], row["faults"], row["inconsistent"] = "partial_data", [], False
        late = {host: [vni for vni in vnis if now - lacking[host][str(vni)] >= UNEVEN_SECONDS] for host, vnis in row["lacks"].items()}
        late = {host: vnis for host, vnis in late.items() if vnis}
        # With the server off, or a port that waits for one, nothing is lost. When it comes up it is late at once
        if late and row["status"] != "inactive":
            row["faults"] = row["faults"] + [_lacking(late) + " for more than a day"]
            row["status"], row["inconsistent"] = "critical", True
            row["reason"] = "; ".join(row["faults"][-1:] + [part for part in row["reason"].split("; ")
                                                            if late != row["lacks"] or not part.startswith("VNI membership mismatch: ")])
    # A switch that does not answer, or whose peer does not, still lacks what it lacked
    unsure = {item["hostname"] for row in rows if row["status"] == "partial_data" for item in row["attachments"]}
    for host, vnis in known.items():
        if host not in read or host in unsure:
            lacking[host] = {**_mapping(vnis), **lacking.get(host, {})}
    if rows or path.exists():
        _atomic_write(path, json.dumps(lacking, sort_keys=True) + "\n")


def never_paired(devices: Mapping[str, Any], results: Path) -> set:
    """The switches whose clagd has never seen its peer: the other switch of the pair is still to come.

    ``open-mlag-seen.json`` has {switch: true for one that saw its peer once, false for one that NFA knows from its first
    scan on and that never did, null for one that was there before NFA looked}. Where the peerlink has a link, or had one
    since the switch started, the second switch is there, and the two do not find each other: that is a broken pair. Of
    one that was there before its ports have to say so, for the bond can be made anew. What one switch of a pair knows,
    the other one knows as well: it can be read later for the first time, and alone.
    """
    path = results / "open-mlag-seen.json"
    try:
        known = _mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        known = None
    try:
        ports = _mapping(json.loads((results.parent / "lldp-results" / "lldp_neighbors.json").read_text(encoding="utf-8")).get("ports"))
    except (OSError, ValueError, AttributeError):
        ports = {}
    seen, alone = dict(known or {}), set()
    answers = {host: _mapping(_mapping(_mapping(device).get("clag")).get("status")) for host, device in devices.items()}
    told: Dict[Any, Dict[str, Any]] = {}
    for host, status in answers.items():
        if status:
            told.setdefault(status.get("sysMac"), {})[host] = True if str(status.get("peerAlive")).lower() == "true" else None if known is None else known.get(host, False)
    for host, status in answers.items():
        if not status:
            continue
        pair = told[status.get("sysMac")]
        # Some sites give every pair the same system MAC: then nobody knows whose the other one is
        pair = list(pair.values()) if len(pair) <= 2 else [pair[host]]
        before = True if True in pair else None if None in pair else False
        seen[host] = before
        if before:
            continue
        peerlink = _mapping(_mapping(_mapping(devices[host]).get("bonds")).get(str(status.get("peerIf") or "").partition(".")[0]))
        members = [member.get("name") for member in peerlink.get("members") or ()]
        unlinked = peerlink.get("lacp") in ("Down", "No members") and (peerlink.get("carrier_changes") or 0) <= 1
        if before is False and unlinked or members and all(_mapping(_mapping(ports.get(host)).get(name)).get("never_up") for name in members):
            alone.add(host)
    if seen != (known or {}):
        _atomic_write(path, json.dumps(seen, sort_keys=True) + "\n")
    return alone


def linked_bonds(devices: Mapping[str, Any], results: Path, now: Optional[float] = None) -> Dict[str, List[str]]:
    """{switch: its bonds that were up in a scan of the last week}. The kernel counts from zero when a switch starts again: after a
    power cut, or an upgrade of both switches, a server that did not come back looked like one that is still to come."""
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    path = results / "open-mlag-bonds.json"
    try:
        known = _mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        known = {}
    seen = {}
    for host in {*known, *devices}:
        bonds = _mapping(_mapping(devices.get(host)).get("bonds"))
        up = {name: int(now) for name, bond in bonds.items() if bond.get("lacp") not in ("Down", "No members", "Unavailable")}
        # One that is no longer configured is forgotten, and a switch that was not read forgets nothing
        before = {name: at for name, at in _mapping(known.get(host)).items() if isinstance(at, int) and now - at < 7 * 86400 and (name in bonds or not bonds)}
        if up or before:
            seen[host] = {**before, **up}
    if seen != known:
        _atomic_write(path, json.dumps(seen, sort_keys=True, separators=(",", ":")) + "\n")
    return {host: sorted(names) for host, names in seen.items()}


def _h(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _display_values(attachments: Sequence[Mapping[str, Any]]) -> Tuple[Mapping[str, Any], Mapping[str, Any]]:
    empty: Mapping[str, Any] = {
        "hostname": "Not discovered", "bond": "—", "description": "",
        "df": False, "non_df": False, "df_preference": 0, "lacp": "—",
        "oper_up": False, "partner_mac": "", "partner_key": "",
        "actor_key": "", "members": [], "member_details": [],
        "bypass_active": False, "segment_mac": "", "local_id": "",
    }
    first = attachments[0] if attachments else empty
    second = attachments[1] if len(attachments) > 1 else empty
    return first, second


def _df_text(item: Mapping[str, Any]) -> str:
    preference = item.get("df_preference")
    suffix = f" {preference}" if preference is not None else ""
    if item.get("df") and item.get("non_df"):
        return "DF conflict"
    if item.get("df"):
        return "DF" + suffix
    if item.get("non_df"):
        return "non-DF" + suffix
    return "—"


def _lacp_text(item: Mapping[str, Any]) -> str:
    """The LACP state of a bond with its rate: Synced (slow)."""
    state = str(item.get("lacp") or "—")
    rate = str(item.get("lacp_rate") or "")
    return f"{state} ({rate})" if rate else state


def _row_html(row: Mapping[str, Any]) -> str:
    first, second = _display_values(row["attachments"])
    endpoint = first.get("description") or second.get("description") or "—"
    vni_text = ", ".join(str(value) for value in row["vnis"]) or "—"
    devices = " ".join(
        str(item["hostname"]) for item in row["attachments"]
    )
    attrs = {
        "device-a": first.get("hostname", ""),
        "device-b": second.get("hostname", ""),
        "bond-a": first.get("bond", ""),
        "bond-b": second.get("bond", ""),
        "df-a": _df_text(first),
        "df-b": _df_text(second),
        "lacp-a": first.get("lacp", ""),
        "lacp-b": second.get("lacp", ""),
    }
    data_attrs = " ".join(
        f'data-{key}="{_h(value)}"' for key, value in attrs.items()
    )
    status = str(row["status"])
    return f"""
<tr class="mh-row status-{_h(status)}" data-devices="{_h(devices)}"
    data-esi="{_h(row['esi'])}" data-status="{_h(status)}"
    data-reason="{_h(row.get('reason', ''))}"
    data-bypass-active="{'1' if row['bypass_active'] else '0'}"
    data-inconsistent="{'1' if row['inconsistent'] else '0'}"
    data-orphan="{'1' if row['orphan'] else '0'}" {data_attrs}
    onclick="toggleDetails(this)">
  <td class="cell-device" data-p2p-namespace="devices" data-p2p-key="{_h(first.get('hostname', ''))}">{_h(first.get('hostname', '—'))}</td>
  <td class="cell-peer" data-p2p-namespace="devices" data-p2p-key="{_h(second.get('hostname', ''))}">{_h(second.get('hostname', '—'))}</td>
  <td><code class="cell-local-bond" data-p2p-namespace="interfaces" data-p2p-key="{_h(first.get('bond', ''))}">{_h(first.get('bond', '—'))}</code></td>
  <td><code class="cell-peer-bond" data-p2p-namespace="interfaces" data-p2p-key="{_h(second.get('bond', ''))}">{_h(second.get('bond', '—'))}</code></td>
  <td class="cell-esi"><code>{_h(row['esi'])}</code></td>
  <td title="{_h(endpoint)}">{_h(endpoint)}</td>
  <td class="cell-df">{_h(_df_text(first))} / {_h(_df_text(second))}</td>
  <td class="cell-lacp">{_h(_lacp_text(first))} / {_h(_lacp_text(second))}</td>
  <td>{_h(vni_text)}</td>
  <td><span class="status-badge badge-{_h(status)}">{_h(status.replace('_', ' ').upper())}</span></td>
</tr>"""


def _export_device(hostname: Any) -> str:
    """Canonicalize real hostnames only; keep placeholder cells as-is."""
    name = str(hostname or "")
    if name in ("", "Not discovered", "—"):
        return name
    return canonical(name)


def _export_row(row: Mapping[str, Any]) -> Dict[str, Any]:
    """Flatten one correlated ES row with _row_html's first/second convention."""
    first, second = _display_values(row["attachments"])
    return {
        "esi": row["esi"],
        "status": row["status"],
        "reason": row.get("reason", ""),
        "device_a": _export_device(first.get("hostname", "")),
        "bond_a": first.get("bond", ""),
        "df_a": _df_text(first),
        "lacp_a": first.get("lacp", ""),
        "device_b": _export_device(second.get("hostname", "")),
        "bond_b": second.get("bond", ""),
        "df_b": _df_text(second),
        "lacp_b": second.get("lacp", ""),
        "vnis": " ".join(str(value) for value in row["vnis"]),
        "orphan": bool(row["orphan"]),
        "inconsistent": bool(row["inconsistent"]),
        "bypass_active": bool(row["bypass_active"]),
    }


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o664)
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except BaseException:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


def summary_counts(rows: Sequence[Mapping[str, Any]]) -> Dict[str, int]:
    """Headline ES counts shared by the HTML report and the summary JSON."""
    return {
        "total": len(rows),
        "healthy": sum(row["status"] == "healthy" for row in rows),
        "inactive": sum(row["status"] == "inactive" for row in rows),
        "bypass": sum(bool(row["bypass_active"]) for row in rows),
        "bypass_status": sum(row["status"] == "bypass" for row in rows),
        "critical": sum(row["status"] == "critical" for row in rows),
        "warning": sum(row["status"] == "warning" for row in rows),
        "partial": sum(row["status"] == "partial_data" for row in rows),
        "inconsistent": sum(bool(row["inconsistent"]) for row in rows),
        "orphan": sum(bool(row["orphan"]) for row in rows),
    }


def render_report(
    rows: Sequence[Mapping[str, Any]],
    *,
    coverage_status: str,
    coverage_failures: Mapping[str, str],
    generated_at: datetime,
    mlag_rows: Sequence[Mapping[str, Any]] = (),
) -> str:
    counts = summary_counts(rows)
    device_names = sorted({
        str(item["hostname"]) for row in rows for item in row["attachments"]
    }, key=str.lower)
    details = {
        str(row["esi"]): [{key: value for key, value in item.items() if not key.startswith("_")} for item in row["attachments"]]
        for row in rows
    }
    details_json = json.dumps(details, separators=(",", ":"), ensure_ascii=True).replace("<", "\\u003c")
    options = "".join(
        f'<option value="{_h(device)}">{_h(device)}</option>'
        for device in device_names
    )
    table_rows = "\n".join(_row_html(row) for row in rows)
    if not table_rows:
        if coverage_failures:
            empty_text = (
                "No Ethernet Segments were correlated, but this collection is "
                "partial (see the banner above) — the fabric may not be fully "
                "covered rather than free of multihoming issues."
            )
        else:
            empty_text = (
                "No local EVPN multihoming Ethernet Segments were found in the "
                "current collection."
            )
        table_rows = (
            f'<tr class="empty-row"><td colspan="10">{_h(empty_text)}</td></tr>'
        )
    coverage_message = ""
    if coverage_failures:
        failures = [f"{host}: {reason}" for host, reason in sorted(coverage_failures.items())]
        coverage_message = (
            '<div class="coverage-banner">Partial collection: '
            + _h("; ".join(failures[:6]) + (" (+%d more)" % (len(failures) - 6) if len(failures) > 6 else ""))
            + "</div>"
        )
    updated = local_time(generated_at.timestamp())
    partial = "true" if coverage_status != "current" else "false"
    # The MLAG page is this report opened with ?view=mlag: one artifact,
    # one collection, two views
    mlag_view = mlag_analysis.render_view(
        mlag_rows, updated=updated, coverage_message=coverage_message)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <script src="/css/theme.js"></script>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>EVPN Multi-Homing Analysis</title>
<link rel="shortcut icon" href="/png/favicon.ico">
<link rel="stylesheet" type="text/css" href="/css/table-filter.css?v=20270101-tf-5">
<style>
* {{ box-sizing:border-box; }}
body {{ margin:0; padding:14px; background:#1e1e1e; color:#d4d4d4; font-family:'Segoe UI',Tahoma,sans-serif; font-size:13px; }}
.page-header {{ display:flex; justify-content:space-between; align-items:flex-start; gap:20px; padding-bottom:12px; border-bottom:1px solid #333; }}
.page-title {{ color:#76b900; font-size:22px; font-weight:700; }}
.last-updated {{ color:#888; font-size:11px; margin-top:3px; }}
.action-buttons {{ display:flex; align-items:center; gap:8px; flex-wrap:wrap; justify-content:flex-end; }}
.device-search-container {{ position:relative; }}
select {{ width:210px; padding:7px 28px 7px 10px; background:#333; border:1px solid #4a4a4a; color:#ddd; border-radius:3px; }}
.btn {{ display:inline-flex; align-items:center; gap:6px; border:0; border-radius:3px; padding:7px 12px; color:white; cursor:pointer; font-size:12px; }}
.btn-secondary {{ background:#149fc7; }} .btn-secondary:hover {{ background:#19b6e2; }}
.btn-primary {{ background:#76b900; }} .btn-primary:hover {{ background:#89d000; }}
.summary-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr)); gap:10px; margin:14px 0; }}
.summary-card {{ --sev:#76b900; background:#292929; border:1px solid #383838; border-left:3px solid var(--sev); padding:12px; cursor:pointer; min-height:74px; }}
.summary-card.sev-warning {{ --sev:#ffc107; }} .summary-card.sev-critical,.summary-card.sev-inconsistent {{ --sev:#f44336; }}
.summary-card.sev-bypass {{ --sev:#ff9800; }} .summary-card.sev-inactive {{ --sev:#999; }} .summary-card.sev-orphan {{ --sev:#ba68c8; }}
.summary-card.active {{ background:#333; box-shadow:inset 0 0 0 1px rgba(118,185,0,.35); }}
.metric {{ font-size:24px; font-weight:700; color:#76b900; }} .metric.found {{ color:var(--sev); }} .metric-label {{ color:#999; font-size:10px; text-transform:uppercase; margin-top:5px; }}
.dashboard-section {{ background:#292929; border:1px solid #383838; border-radius:8px; margin:12px 0 20px; overflow:hidden; }}
.section-header {{ padding:12px 16px; background:#333; color:#76b900; font-weight:600; font-size:14px; display:flex; align-items:center; gap:8px; }}
.table-wrap {{ overflow:auto; }}
table {{ border-collapse:collapse; width:100%; min-width:1320px; table-layout:auto; font-size:13px; }}
th,td {{ border:1px solid #404040; padding:10px 12px; text-align:left; }}
th {{ background:#333; color:#76b900; font-weight:600; font-size:12px; white-space:nowrap; }}
.sortable {{ cursor:pointer; user-select:none; padding-right:20px; }}
.sortable:hover {{ background:#3c3c3c; }}
.sortable:focus-visible {{ outline:2px solid #76b900; outline-offset:-2px; }}
.sort-arrow {{ font-size:10px; color:#666; margin-left:5px; opacity:.5; }}
.sort-arrow::before {{ content:'▲▼'; }}
.sortable.asc .sort-arrow::before {{ content:'▲'; color:#76b900; opacity:1; }}
.sortable.desc .sort-arrow::before {{ content:'▼'; color:#76b900; opacity:1; }}
.sortable.asc .sort-arrow,.sortable.desc .sort-arrow {{ opacity:1; }}
td {{ color:#ccc; white-space:nowrap; max-width:220px; overflow:hidden; text-overflow:ellipsis; }}
tr.mlag-row {{ cursor:pointer; border-left:3px solid #76b900; }} tr.mlag-row:hover {{ background:#2d2d2d; }}
.mlag-interfaces {{ margin-top:14px; }} #mlag-table {{ min-width:1100px; }}
#view-mlag .member-table th {{ white-space:normal; vertical-align:bottom; }}
tbody tr {{ background:#252526; }} tr.mh-row {{ cursor:pointer; border-left:3px solid #76b900; }} tr.mh-row:hover {{ background:#2d2d2d; }}
tr.status-bypass {{ border-left-color:#ff9800; }} tr.status-warning {{ border-left-color:#ffc107; }}
tr.status-inactive {{ border-left-color:#777; }} tr.status-critical {{ border-left-color:#f44336; }}
.cell-esi {{ max-width:none; }} .cell-device,.cell-peer {{ font-weight:600; color:#a5d64d; }} code {{ color:#6fc7df; }}
.status-badge {{ padding:3px 7px; border-radius:2px; font-size:9px; font-weight:700; border:1px solid currentColor; }}
.badge-healthy {{ color:#76b900; }} .badge-bypass {{ color:#ff9800; }} .badge-warning {{ color:#ffc107; }}
.badge-inactive {{ color:#999; }} .badge-critical {{ color:#f44336; }}
.detail-row td {{ padding:0; white-space:normal; max-width:none; }}
.detail-panel {{ padding:14px 20px 18px; background:#202020; border:1px solid #ff9800; box-sizing:border-box; }}
.detail-title {{ color:#ffb300; font-weight:700; margin-bottom:12px; }}
.compare-grid {{ display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:18px; }}
.peer-card {{ background:#292929; border:1px solid #444; border-radius:4px; padding:12px; }}
.peer-title {{ color:#76b900; font-size:15px; font-weight:700; border-bottom:1px solid #444; padding-bottom:7px; margin-bottom:7px; }}
.kv {{ display:grid; grid-template-columns:145px 1fr; gap:8px; padding:4px 0; border-bottom:1px solid #333; }}
.kv span:first-child {{ color:#999; }} .good {{ color:#76b900; }} .warn {{ color:#ff9800; }} .bad {{ color:#f44336; }}
.member-table {{ width:100%; min-width:0; border-collapse:collapse; margin-top:10px; font-size:11px; table-layout:fixed; }}
.member-table th,.member-table td {{ border:1px solid #3a3a3a; padding:3px 7px; text-align:left; word-break:break-word; overflow-wrap:anywhere; }}
.member-table th {{ background:#2f2f2f; color:#9ccc3f; font-weight:600; }}
.member-table code {{ color:#6fc7df; }}
.member-table .status-badge {{ display:inline-block; padding:1px 6px; line-height:1.2; vertical-align:middle; }}
.detail-note {{ margin-top:12px; padding:10px 12px; background:#362b10; border:1px solid #8b6700; color:#ffc107; }}
.coverage-banner {{ margin:12px 0; padding:9px 12px; background:#35270f; color:#ffb74d; border:1px solid #6d511d; }}
.empty-row td {{ text-align:center; color:#888; padding:30px; }}
.threshold-modal {{ display:none; position:fixed; inset:0; background:rgba(0,0,0,.72); z-index:1000; align-items:center; justify-content:center; }}
.threshold-modal.show {{ display:flex; }} .modal-card {{ width:min(720px,90vw); background:#292929; border:1px solid #555; box-shadow:0 12px 45px #000; }}
.modal-head {{ display:flex; justify-content:space-between; padding:14px 16px; color:#76b900; font-weight:700; border-bottom:1px solid #444; }}
.modal-body {{ padding:16px; line-height:1.55; }} .modal-body li {{ margin:7px 0; }} .close {{ cursor:pointer; color:#aaa; font-size:20px; }}
@media (max-width:1100px) {{ .summary-grid {{ grid-template-columns:repeat(3,1fr); }} .page-header {{ flex-direction:column; }} }}
</style>
</head>
<body data-coverage-status="{_h(coverage_status)}">
<div hidden data-analysis-summary="evpn-mh" data-coverage-status="{_h(coverage_status)}"
     data-coverage-partial="{partial}" data-total-es="{counts['total']}"
     data-healthy-es="{counts['healthy']}" data-inactive-es="{counts['inactive']}"
     data-bypass-es="{counts['bypass']}" data-bypass-issue-es="{counts['bypass_status']}"
     data-critical-es="{counts['critical']}"
     data-warning-es="{counts['warning']}" data-inconsistent-es="{counts['inconsistent']}"
     data-orphan-es="{counts['orphan']}" data-partial-es="{counts['partial']}" data-metric-key="total_es"
     data-metric-value="{counts['total']}"></div>
<div id="view-evpn-mh">
<div class="page-header">
  <div><div class="page-title">EVPN Multi-Homing Analysis</div><div class="last-updated">Last Updated: {updated}</div></div>
  <div class="action-buttons">
    <div class="device-search-container"><select id="deviceSearch" onchange="onDeviceChange()"><option value="">Search Device...</option>{options}</select></div>
    <button id="thresholds-btn" class="btn btn-secondary" onclick="openThresholdsModal()">⚙ Thresholds</button>
    <button id="run-analysis" class="btn btn-secondary" onclick="runAnalysis()">↻ Run Analysis</button>
    <button id="download-csv" class="btn btn-primary" onclick="downloadCSV()">⇩ Download CSV</button>
  </div>
</div>
{coverage_message}
<div class="summary-grid">
  <div class="summary-card" onclick="setStatus('')"><div class="metric" id="total-es">{counts['total']}</div><div class="metric-label" id="total-es-label">Local Ethernet Segments{f" ({counts['partial']} partial data)" if counts['partial'] else ""}</div></div>
  <div class="summary-card sev-healthy" onclick="setStatus('healthy')"><div class="metric" id="healthy-es">{counts['healthy']}</div><div class="metric-label">Healthy</div></div>
  <div class="summary-card sev-warning" onclick="setStatus('warning')"><div class="metric{mlag_analysis.found(counts['warning'])}" id="warning-es">{counts['warning']}</div><div class="metric-label">Warning</div></div>
  <div class="summary-card sev-critical" onclick="setStatus('critical')"><div class="metric{mlag_analysis.found(counts['critical'])}" id="critical-es">{counts['critical']}</div><div class="metric-label">Critical</div></div>
  <div class="summary-card sev-bypass" onclick="setFlag('bypassActive')"><div class="metric{mlag_analysis.found(counts['bypass'])}" id="bypass-es">{counts['bypass']}</div><div class="metric-label">LACP Bypass Active</div></div>
  <div class="summary-card sev-inactive" onclick="setStatus('inactive')"><div class="metric{mlag_analysis.found(counts['inactive'])}" id="inactive-es">{counts['inactive']}</div><div class="metric-label">Inactive / Down</div></div>
  <div class="summary-card sev-inconsistent" onclick="setFlag('inconsistent')"><div class="metric{mlag_analysis.found(counts['inconsistent'])}" id="inconsistent-es">{counts['inconsistent']}</div><div class="metric-label">BGP Inconsistent</div></div>
  <div class="summary-card sev-orphan" onclick="setFlag('orphan')"><div class="metric{mlag_analysis.found(counts['orphan'])}" id="orphan-es">{counts['orphan']}</div><div class="metric-label">Orphan ESI</div></div>
</div>
<div class="dashboard-section">
  <div class="section-header">
    <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M4,1H20A1,1 0 0,1 21,2V6A1,1 0 0,1 20,7H4A1,1 0 0,1 3,6V2A1,1 0 0,1 4,1M4,9H20A1,1 0 0,1 21,10V14A1,1 0 0,1 20,15H4A1,1 0 0,1 3,14V10A1,1 0 0,1 4,9M4,17H20A1,1 0 0,1 21,18V22A1,1 0 0,1 20,23H4A1,1 0 0,1 3,22V18A1,1 0 0,1 4,17Z"/></svg>
    Device &amp; Peer Health (<span id="table-es">{counts['total']}</span> total)
  </div>
  <div class="table-wrap">
  <table id="evpn-mh-table">
    <thead><tr>
      <th class="sortable" aria-sort="none" onclick="sortTable(0,this)">Device<span class="sort-arrow"></span></th>
      <th class="sortable" aria-sort="none" onclick="sortTable(1,this)">Peer Device<span class="sort-arrow"></span></th>
      <th class="sortable" aria-sort="none" onclick="sortTable(2,this)">Local Bond<span class="sort-arrow"></span></th>
      <th class="sortable" aria-sort="none" onclick="sortTable(3,this)">Peer Bond<span class="sort-arrow"></span></th>
      <th class="sortable" aria-sort="none" onclick="sortTable(4,this)">ESI<span class="sort-arrow"></span></th>
      <th class="sortable" aria-sort="none" onclick="sortTable(5,this)">Endpoint<span class="sort-arrow"></span></th>
      <th class="sortable" aria-sort="none" onclick="sortTable(6,this)">DF Local / Peer<span class="sort-arrow"></span></th>
      <th class="sortable" aria-sort="none" onclick="sortTable(7,this)">LACP Local / Peer<span class="sort-arrow"></span></th>
      <th class="sortable" aria-sort="none" onclick="sortTable(8,this)">VNI<span class="sort-arrow"></span></th>
      <th class="sortable" aria-sort="none" onclick="sortTable(9,this)">Status<span class="sort-arrow"></span></th>
    </tr></thead>
    <tbody id="evpn-mh-body">{table_rows}</tbody>
  </table>
  </div>
</div>
<div id="thresholdModal" class="threshold-modal" role="dialog" aria-modal="true">
 <div class="modal-card"><div class="modal-head"><span>EVPN-MH Health Rules</span><span class="close" onclick="closeThresholdsModal()">×</span></div>
 <div class="modal-body"><ul>
   <li><b>Healthy:</b> two local PEs, bonds operational, LACP synchronized, remote ES present and one DF.</li>
   <li><b>Bypass:</b> LACP bypass is actively forwarding. Dual DF is expected because Type-1/Type-4 and DF filtering are withdrawn.</li>
   <li><b>Inactive:</b> one or more local ES bonds are down or not operational.</li>
   <li><b>Warning:</b> orphan ESI, missing remote ES, unsynchronized LACP, missing BGP ES state, or a VNI that one of the switches lacks.</li>
   <li><b>Critical:</b> BGP inconsistent VNI though all switches have the same ones, a VNI that one of them has lacked for more than a day, or dual/no DF while every remote PE is active and bypass is not active.</li>
 </ul></div></div>
</div>
</div>
<div id="view-mlag" hidden>{mlag_view}</div>
<script>
if(new URLSearchParams(location.search).get('view')==='mlag'){{
  document.getElementById('view-evpn-mh').hidden=true;
  document.getElementById('view-mlag').hidden=false;
  document.title='MLAG Analysis';
}}
const MH_DETAILS={details_json};
const SEV_RANK={{critical:5,warning:4,bypass:3,inactive:2,healthy:1}};
let statusFilter='';
let flagFilter='';
let sortState={{column:-1,ascending:true}};
function esc(v){{return String(v??'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));}}
function memberTable(item){{
  const list=item.member_details||[];
  if(!list.length)return '';
  const rows=list.map(m=>{{
    const up=String(m.mii||'').toUpperCase()==='UP';
    return `<tr>
      <td><code>${{esc(m.name||'—')}}</code></td>
      <td class="${{up?'good':'bad'}}">${{esc(m.mii||'—')}}</td>
      <td class="${{m.synced?'good':'bad'}}">${{m.synced?'in-sync':'unsynced'}}</td>
      <td class="${{m.bypass?'warn':''}}">${{m.bypass?'yes':'no'}}</td></tr>`;
  }}).join('');
  return `<table class="member-table"><thead><tr><th>Member</th><th>MII</th><th>Actor/Partner Sync</th><th>Bypass</th></tr></thead><tbody>${{rows}}</tbody></table>`;
}}
function side(item,role){{
  item=item||{{}};
  const members=(item.members||[]).join(', ')||'—';
  const state=item.bypass_active?'Bypass active':(item.lacp||'—');
  return `<div class="peer-card"><div class="peer-title">${{role}} · ${{esc(item.hostname||'Not discovered')}}</div>
    <div class="kv"><span>Bond</span><code>${{esc(item.bond||'—')}}</code></div>
    <div class="kv"><span>Endpoint</span><span>${{esc(item.description||'—')}}</span></div>
    <div class="kv"><span>DF Preference</span><span>${{esc(item.df_preference??'—')}}</span></div>
    <div class="kv"><span>DF State</span><span class="${{item.df?'warn':''}}">${{item.df?'Designated':(item.non_df?'non-DF':'—')}}</span></div>
    <div class="kv"><span>Members</span><span>${{esc(members)}}</span></div>
    <div class="kv"><span>LACP</span><span class="${{item.lacp==='Synced'?'good':'warn'}}">${{esc(state)}}</span></div>
    <div class="kv"><span>LACP Rate</span><span>${{esc(item.lacp_rate||'—')}}${{item.partner_rate&&item.partner_rate!==item.lacp_rate?' (partner '+esc(item.partner_rate)+')':''}}</span></div>
    <div class="kv"><span>Actor / Partner Key</span><span>${{esc(item.actor_key||'—')}} / ${{esc(item.partner_key||'—')}}</span></div>
    <div class="kv"><span>Partner MAC</span><code>${{esc(item.partner_mac||'—')}}</code></div>
    <div class="kv"><span>ES MAC / Local ID</span><span>${{esc(item.segment_mac||'—')}} / ${{esc(item.local_id??'—')}}</span></div>
    ${{memberTable(item)}}</div>`;
}}
function selectedSides(row){{
  const list=MH_DETAILS[row.dataset.esi]||[];
  const selected=document.getElementById('deviceSearch').value;
  const scoped=window.nfaEvpnDevices;
  const first=list.find(peer=>peer.hostname===selected)
      ||list.find(peer=>scoped?.has(peer.hostname.toLowerCase().replace(/[.]$/, '')))||list[0]||{{}};
  const rest=list.filter(peer=>peer!==first);
  return [first,...(rest.length?rest:[{{}}])];
}}
function setCell(cell,value,namespace){{
  if(!cell)return; cell.textContent=value||'—';
  // The previous orientation may have been aliased as a single peer.
  for(const key of ['p2pApplied','p2pOrigAuto','p2pCsvAuto','csvValue','p2pNamespace','p2pKey','p2pOrig']) delete cell.dataset[key];
  if(namespace){{cell.dataset.p2pNamespace=namespace;cell.dataset.p2pKey=value||'';cell.dataset.p2pOrig=value||'';}}
}}
function orientRow(row){{
  const sides=selectedSides(row), a=sides[0], peers=sides.slice(1);
  const others=key=>peers.map(peer=>peer[key]||'—').join(', ');
  const single=peers.length===1;
  setCell(row.querySelector('.cell-device'),a.hostname,'devices');
  setCell(row.querySelector('.cell-peer'),others('hostname'),single?'devices':'');
  setCell(row.querySelector('.cell-local-bond'),a.bond,'interfaces');
  setCell(row.querySelector('.cell-peer-bond'),others('bond'),single?'interfaces':'');
  const df=item=>item.df&&item.non_df?'DF conflict':item.df||item.non_df
    ?(item.df?'DF':'non-DF')+(item.df_preference==null?'':' '+item.df_preference):'—';
  setCell(row.querySelector('.cell-df'),sides.map(df).join(' / '));
  const lacp=item=>(item.lacp||'—')+(item.lacp_rate?' ('+item.lacp_rate+')':'');
  setCell(row.querySelector('.cell-lacp'),sides.map(lacp).join(' / '));
}}
function visibleByLifecycle(row){{return !row.classList.contains('nfa-lifecycle-hidden');}}
function filterRows(){{
  const device=document.getElementById('deviceSearch').value;
  let visible=0;
  document.querySelectorAll('tr.detail-row').forEach(r=>r.remove());
  document.querySelectorAll('tr.mh-row').forEach(row=>{{
    orientRow(row);
    const devices=(row.dataset.devices||'').split(/\\s+/);
    const flagOk=!flagFilter||row.dataset[flagFilter]==='1';
    const show=(!device||devices.includes(device))&&(!statusFilter||row.dataset.status===statusFilter)&&flagOk;
    row.style.display=show?'':'none';
    if(show&&visibleByLifecycle(row))visible++;
  }});
  // A card that counts 0 used to leave a blank table with nothing to say
  // which filter was on.
  const stale=document.getElementById('mh-filter-empty');
  if(stale)stale.remove();
  if(!visible&&(statusFilter||flagFilter||device)&&document.querySelector('tr.mh-row')){{
    const empty=document.createElement('tr');
    empty.id='mh-filter-empty';
    empty.innerHTML='<td colspan="10" class="empty">No Ethernet Segment matches this filter. Select &quot;Local Ethernet Segments&quot; to show all.</td>';
    document.getElementById('evpn-mh-body').appendChild(empty);
  }}
  document.querySelectorAll('.summary-card').forEach(card=>{{
    const wanted=card.getAttribute('onclick')||'';
    const active=statusFilter?wanted===`setStatus('${{statusFilter}}')`
      :flagFilter?wanted===`setFlag('${{flagFilter}}')`:wanted==="setStatus('')";
    card.classList.toggle('active',active);
  }});
}}
function syncQuery(){{
  const p=new URLSearchParams(location.search);
  const device=document.getElementById('deviceSearch').value;
  statusFilter?p.set('status',statusFilter):p.delete('status');
  flagFilter?p.set('flag',flagFilter):p.delete('flag');
  device?p.set('device',device):p.delete('device');
  const q=p.toString();
  history.replaceState(null,'',location.pathname+(q?'?'+q:'')+location.hash);
}}
function applyQuery(){{
  const p=new URLSearchParams(location.search);
  statusFilter=p.get('status')||'';
  flagFilter=p.get('flag')||'';
  const device=p.get('device')||'';
  const sel=document.getElementById('deviceSearch');
  if(device&&Array.from(sel.options).some(o=>o.value===device))sel.value=device;
}}
window.nfaScopeEvpn=function(devices){{
  window.nfaEvpnDevices=devices;
  const select=document.getElementById('deviceSearch');
  if(select.value&&!devices.has(select.value.toLowerCase().replace(/[.]$/, ''))){{
    select.value='';
    syncQuery();
    const note=document.createElement('div');
    note.setAttribute('role','status');
    note.textContent='The previous device filter was cleared because it is outside the selected scope.';
    select.parentElement.appendChild(note);
  }}
  filterRows();
}};
function onDeviceChange(){{filterRows();syncQuery();}}
function setStatus(value){{statusFilter=value;flagFilter='';filterRows();syncQuery();}}
function setFlag(name){{statusFilter='';flagFilter=name;filterRows();syncQuery();}}
function sortTable(column,header){{
  document.querySelectorAll('tr.detail-row').forEach(r=>r.remove());
  const body=document.getElementById('evpn-mh-body');
  const rows=Array.from(body.querySelectorAll('tr.mh-row'));
  const ascending=sortState.column===column?!sortState.ascending:true;
  sortState={{column,ascending}};
  rows.sort((a,b)=>{{
    let result;
    if(column===9){{
      result=(SEV_RANK[a.dataset.status]||0)-(SEV_RANK[b.dataset.status]||0);
    }}else{{
      const av=(a.cells[column]?.textContent||'').trim();
      const bv=(b.cells[column]?.textContent||'').trim();
      result=av.localeCompare(bv,undefined,{{numeric:true,sensitivity:'base'}});
    }}
    return ascending?result:-result;
  }});
  rows.forEach(row=>body.appendChild(row));
  document.querySelectorAll('th.sortable').forEach(th=>{{
    th.setAttribute('aria-sort','none');
    th.classList.remove('asc','desc');
  }});
  header.classList.add(ascending?'asc':'desc');
  header.setAttribute('aria-sort',ascending?'ascending':'descending');
}}
function toggleDetails(row){{
  const next=row.nextElementSibling;
  if(next&&next.classList.contains('detail-row')){{next.remove();return;}}
  document.querySelectorAll('tr.detail-row').forEach(r=>r.remove());
  const sides=selectedSides(row), bypass=sides.some(peer=>peer.bypass_active);
  const detail=document.createElement('tr');detail.className='detail-row';
  detail.innerHTML=`<td colspan="10"><div class="detail-panel"><div class="detail-title">${{sides.map(peer=>esc(peer.hostname||'Peer')).join(' ↔ ')}} — ESI ${{esc(row.dataset.esi)}}</div>
    <div class="compare-grid">${{sides.map((peer,index)=>side(peer,index?'PEER':'DEVICE')).join('')}}</div>
    <div class="detail-note">${{bypass?'LACP bypass is active. Type-1/Type-4 advertisements and DF filtering are intentionally withdrawn — dual DF is expected, not a conflict.':esc(row.dataset.reason||row.dataset.status)}}</div></div></td>`;
  row.after(detail);
  sizeDetailPanel();
}}
function sizeDetailPanel(){{
  const panel=document.querySelector('tr.detail-row .detail-panel');
  if(!panel)return;
  const wrap=panel.closest('.table-wrap');
  if(!wrap)return;
  panel.style.width=wrap.clientWidth+'px';
  panel.style.transform='translateX('+wrap.scrollLeft+'px)';
  if(!wrap.dataset.detailSync){{
    wrap.dataset.detailSync='1';
    wrap.addEventListener('scroll',sizeDetailPanel,{{passive:true}});
  }}
}}
window.addEventListener('resize',sizeDetailPanel);
function openThresholdsModal(){{document.getElementById('thresholdModal').classList.add('show');}}
function closeThresholdsModal(){{document.getElementById('thresholdModal').classList.remove('show');}}
document.getElementById('thresholdModal').addEventListener('click',e=>{{if(e.target.id==='thresholdModal')closeThresholdsModal();}});
document.addEventListener('keydown',e=>{{if(e.key==='Escape')closeThresholdsModal();}});
function downloadCSV(){{
  const headers=['Device','Peer Device','Local Bond','Peer Bond','ESI','Endpoint','DF Local / Peer','LACP Local / Peer','VNI','Status'];
  const lines=[headers];
  document.querySelectorAll('tr.mh-row').forEach(row=>{{
    if(row.style.display==='none'||row.classList.contains('tf-hidden')||!visibleByLifecycle(row))return;
    lines.push(Array.from(row.cells).map(cell=>(window.NFAP2P?.canonicalText(cell)||cell.textContent).trim()));
  }});
  const csv=lines.map(line=>line.map(v=>`"${{String(v).replace(/"/g,'""')}}"`).join(',')).join('\\n');
  const a=document.createElement('a');a.href=URL.createObjectURL(nfaCSV(csv));a.download='evpn-mh-analysis.csv';a.click();URL.revokeObjectURL(a.href);
}}
async function runAnalysis(source){{
  const button=source||document.getElementById('run-analysis'),original=button.innerHTML;
  button.disabled=true;button.textContent='Running...';
  try{{
    const response=await fetch('/trigger-monitor?scope=evpn-mh',{{method:'POST'}});
    const data=await response.json();
    if(!response.ok||data.status!=='success')throw new Error(data.message||'Trigger failed');
    if(window.waitForNfaAnalysisCompletion)await window.waitForNfaAnalysisCompletion(null,{{scope:'evpn-mh',pipelineId:data.trigger_id}});
    const p=new URLSearchParams(location.search);p.set('_analysis_refresh',Date.now());
    location.replace(location.pathname+'?'+p.toString());
  }}catch(error){{alert('Analysis did not complete: '+(error.message||error));button.disabled=false;button.innerHTML=original;}}
}}
function recountSeverityCards(){{
  // The homepage lifecycle scoper (lifecycle-scope.js) only refreshes the six
  // canonical cards; keep the Critical/Warning cards in sync using the same
  // lifecycle visibility rule so a scoped view is not left with stale counts.
  const all=Array.from(document.querySelectorAll('#evpn-mh-body tr.mh-row'));
  const scoped=all.some(r=>r.getAttribute('data-lifecycle-scoped-row')==='1');
  const rows=scoped?all.filter(r=>r.getAttribute('data-lifecycle-scoped-row')==='1'&&!r.classList.contains('nfa-lifecycle-hidden')):all;
  const set=(id,n)=>{{const el=document.getElementById(id);if(el)el.textContent=n;}};
  set('critical-es',rows.filter(r=>r.dataset.status==='critical').length);
  set('warning-es',rows.filter(r=>r.dataset.status==='warning').length);
}}
const mhBody=document.getElementById('evpn-mh-body');
if(mhBody&&window.MutationObserver){{
  new MutationObserver(recountSeverityCards).observe(mhBody,{{subtree:true,childList:true,attributes:true,attributeFilter:['class','data-lifecycle-scoped-row']}});
}}
applyQuery();
filterRows();
recountSeverityCards();
</script>
<script src="/css/local-time.js?v=20261226-2"></script>
<script src="/p2p-alias.js"></script>
<script src="/css/table-filter.js?v=20270101-tf-10"></script>
<script src="/css/csv-file.js?v=20261229-1"></script>
<script src="/css/map-link.js?v=20261225-1"></script>
<script src="/css/analysis-guard.js?v=20260710-evpn-mh"></script>
</body></html>"""


def mlag_coverage_failure(snapshot: Mapping[str, Any]) -> str:
    """Why the MLAG view lacks this device, '' when it does not.

    The collector marks ABSENT on a switch without clagctl and OK when
    clagctl answered, also with "clagd is not running": neither is a failure.
    ERROR is clagctl that returned nothing in its time. Without this the
    report came out current, with no pair and no word about that switch.
    """
    if _mapping(snapshot.get("coverage")).get("MLAG") == "ERROR":
        return "MLAG state not collected (clagctl returned nothing)"
    if error := _mapping(snapshot.get("mlag")).get("error"):
        return f"MLAG state unreadable ({error})"
    return ""


def management_addresses(assets: Path) -> Dict[str, str]:
    """{management address: switch} of the last collection."""
    try:
        lines = Path(os.environ.get("NFA_ASSETS_FILE", assets)).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    return {parts[1]: parts[0] for parts in map(str.split, lines) if len(parts) > 8}


def process_evpn_mh_data_files(
    data_dir: str = "monitor-results/evpn-mh-data",
) -> bool:
    data_path = Path(data_dir).resolve()
    result_dir = data_path.parent
    if not data_path.is_dir():
        print(f"EVPN-MH data directory not found: {data_path}", file=sys.stderr)
        return False

    asset_snapshot = read_asset_snapshot(str(result_dir.parent / "assets.ini"))
    statuses, _asset_mtime, assets_available = asset_snapshot
    snapshot_valid = asset_snapshot_is_valid(asset_snapshot)
    authoritative = asset_snapshot_is_authoritative(asset_snapshot)
    if assets_available and not snapshot_valid:
        print("Asset snapshot is invalid or incomplete", file=sys.stderr)
        return False

    if authoritative:
        active_hosts = set(statuses)
        for raw_file in data_path.glob("*_evpn_mh.txt"):
            if raw_file.name.removesuffix("_evpn_mh.txt") not in active_hosts:
                raw_file.unlink(missing_ok=True)

    current_files = [
        path for path in data_path.glob("*_evpn_mh.txt")
        if is_current_collection(
            str(path), path.name.removesuffix("_evpn_mh.txt"), asset_snapshot
        )
    ]
    expected_hosts = (
        {host for host, status in statuses.items() if status == "OK"}
        if snapshot_valid else set()
    )
    collected_hosts = {
        path.name.removesuffix("_evpn_mh.txt") for path in current_files
    }
    coverage_failures: Dict[str, str] = {}
    if snapshot_valid:
        coverage_failures.update({
            host: f"asset status {status}"
            for host, status in statuses.items() if status != "OK"
        })
        for host in expected_hosts - collected_hosts:
            coverage_failures[host] = "current EVPN-MH collection missing"

    snapshots: Dict[str, Dict[str, Any]] = {}
    read_hosts = set()
    configs_path = Path(get_configs_dir())
    for raw_file in sorted(current_files):
        hostname = raw_file.name.removesuffix("_evpn_mh.txt")
        try:
            snapshot = parse_snapshot(
                raw_file.read_text(encoding="utf-8", errors="replace")
            )
        except OSError as exc:
            coverage_failures[hostname] = f"snapshot read failed: {exc}"
            continue
        # A failed ESI query always reports local_count 0, so it must be
        # recorded as a coverage failure regardless of local_count.
        esi_failed = any(
            error == "EVPN_MH_ESI" or error.startswith("ESI_JSON:")
            for error in snapshot["errors"]
        )
        if not esi_failed:
            read_hosts.add(hostname)
        if snapshot["errors"] and (
            esi_failed or snapshot.get("local_count", 0) > 0
        ):
            coverage_failures[hostname] = ", ".join(snapshot["errors"][:3])
        mlag_failure = mlag_coverage_failure(snapshot)
        if mlag_failure:
            coverage_failures[hostname] = ", ".join(
                part for part in (coverage_failures.get(hostname), mlag_failure) if part)
        try:
            snapshot["config_interfaces"] = config_interfaces(
                (configs_path / f"{hostname}.txt").read_text(
                    encoding="utf-8", errors="replace")
            )
        except OSError:
            pass
        snapshots[hostname] = snapshot

    unread = bool(coverage_failures)
    rows = correlate_snapshots(snapshots, unread)
    for row in rows:
        for attachment in row["attachments"]:
            host = attachment["hostname"]
            if attachment["incomplete"] and host not in coverage_failures:
                coverage_failures[host] = attachment["bond"] + " " + ", ".join(attachment["incomplete"])
    judge_forgotten_vlans(rows, read_hosts, result_dir, int(datetime.now(timezone.utc).timestamp()))
    pairs = {hostname: snapshot.get("mlag") or {} for hostname, snapshot in snapshots.items()}
    mlag_rows = mlag_analysis.correlate(
        pairs, unread, management_addresses(result_dir.parent / "assets.ini"), never_paired(pairs, result_dir), linked_bonds(pairs, result_dir))
    coverage_status = "partial" if coverage_failures else "current"
    generated_at = datetime.now(timezone.utc)
    report = render_report(
        rows,
        coverage_status=coverage_status,
        coverage_failures=coverage_failures,
        generated_at=generated_at,
        mlag_rows=mlag_rows,
    )
    counts = summary_counts(rows)
    mlag_counts = mlag_analysis.summary_counts(mlag_rows)
    summary_payload = {
        "domain": "evpn-mh",
        "generated_at": int(generated_at.timestamp()),
        "collection_status": coverage_status,
        "coverage_partial": coverage_status != "current",
        "coverage_expected": len(statuses) if snapshot_valid else 0,
        "coverage_current": len(read_hosts & expected_hosts),
        "total_es": counts["total"],
        "healthy_es": counts["healthy"],
        "inactive_es": counts["inactive"],
        "bypass_es": counts["bypass"],
        "bypass_issue_es": counts["bypass_status"],
        "critical_es": counts["critical"],
        "warning_es": counts["warning"],
        "inconsistent_es": counts["inconsistent"],
        "orphan_es": counts["orphan"],
        "partial_es": counts["partial"],
        "mlag_pairs": mlag_counts["pairs"],
        "mlag_critical": mlag_counts["critical"],
        "mlag_warning": mlag_counts["warning"],
        # For the alerts: a segment is well when all of its switches were read
        "es_open": [{"esi": row["esi"], "bond": row["attachments"][0]["bond"], "cause": "; ".join(row["faults"]),
                     "switches": sorted(item["hostname"] for item in row["attachments"])}
                    for row in rows if row["faults"]],
        "es_unread": [row["esi"] for row in rows if row["status"] == "partial_data"],
        "es_read": sorted(read_hosts),
        # Only a switch that was read can close its pair, and one alone
        # cannot say that all is well while its peer was not read
        "mlag_open": mlag_analysis.open_pairs(mlag_rows),
        "mlag_read": sorted(
            {hostname for hostname, snapshot in snapshots.items()
             if snapshot["coverage"].get("MLAG") and not mlag_coverage_failure(snapshot)}
            - {side["hostname"] for row in mlag_rows if row["severity"] == "partial_data" for side in row["sides"]}),
    }
    try:
        _atomic_write(result_dir / "evpn-mh-analysis.html", report)
        _atomic_write(
            result_dir / "summary" / "evpn-mh-summary.json",
            json.dumps(summary_payload) + "\n",
        )
        export_counts = {
            key: value for key, value in summary_payload.items()
            if key not in ("domain", "generated_at", "collection_status",
                           "es_open", "es_unread", "es_read", "mlag_open", "mlag_read")
        }
        export_artifacts.write_export(
            result_dir,
            "evpn-mh",
            [_export_row(row) for row in rows],
            export_counts,
            coverage_status,
            generated_at=summary_payload["generated_at"],
        )
    except OSError as exc:
        print(f"Could not write EVPN-MH report: {exc}", file=sys.stderr)
        return False
    return True


def main() -> int:
    data_dir = (
        sys.argv[1] if len(sys.argv) > 1
        else str(Path(__file__).resolve().parent / "monitor-results" / "evpn-mh-data")
    )
    return 0 if process_evpn_mh_data_files(data_dir) else 1


if __name__ == "__main__":
    raise SystemExit(main())
