#!/usr/bin/env python3
"""Deterministic artifact generators for the NFA Inventory page (offline layer).

This is the AI-free "Tier 1" of the Inventory/Bootstrap feature: given a parsed
P2P cabling design (ai_p2p) and/or a parsed IP-allocation design (ai_ipam), it
produces drafts of the three NFA install files exactly in their on-disk
contract so the drafts round-trip through the existing readers:

  - p2p_to_topology_dot(connections)       -> GraphViz DOT text (topology.dot)
  - ipam_to_devices_yaml(ipam, existing)   -> devices.yaml draft + structured diff
  - ipam_to_topology_config_yaml(ipam,p2p) -> topology_config.yaml draft

Device inventory drafts use the installed round-trip YAML parser to preserve
operational settings. The generators return drafts in memory. The Inventory
API handles preview, confirmation, backup and apply.

CLI (manual testing):
    python3 ai_generate.py topology-dot   <connections.json>
    python3 ai_generate.py devices        <ipam.json> [existing_devices.yaml]
    python3 ai_generate.py topology-config <ipam.json> [connections.json]
    python3 ai_generate.py validate-p2p   <connections.json>
"""

from __future__ import annotations

import io
import ipaddress
import json
import re
import shlex
import string
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ai_p2p  # noqa: E402
import ai_ipam  # noqa: E402


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_SWP_CAGE = re.compile(r"swp(\d+)(s\d+)?")
# Names that LLDP never reports: 33.1 of any device, Ethernet33/1 and 1/49 of a Cumulus switch
_ODD_PORT = re.compile(r"\d+[.:]\d+")
_ODD_SWITCH_PORT = re.compile(r"(?:ethernet|eth|et|port|p|e)\d+(?:[/.:]\d+)+|\d+(?:/\d+){1,2}", re.IGNORECASE)


def _clean(value):
    return ai_p2p._clean_value(value)


def _checked_port(port):
    """Breakout columns in a cabling sheet start at 1, OS lane suffixes at 0."""
    low = ai_p2p._port_text(port)
    if re.fullmatch(r"\d+(?:/\d+){1,2}", low) and any(
            not field.strip('0') for field in low.split('/')[1:]):
        raise ValueError(f'Invalid breakout {port!r}. Group and lane numbers start at 1.')
    return low


def _os_port(port):
    """Normalize a design port to the OS/LLDP interface spelling topology.dot uses.

    NFA's topology.dot and check-lldp compare against the interface names LLDP
    advertises ('swp49', 'swp64s0'), so breakout '64/1' notation (also written
    '64-1') and bare port numbers are converted; anything already in
    swp*/host-interface form (or a non-switch port such as a HCA name) is
    preserved verbatim.
    """
    raw = _clean(port)
    if not raw:
        return ""
    low = _checked_port(raw)
    match = re.match(r"^(\d+)/(\d+)$", low)  # breakout N/M -> swpNs(M-1) (0-based sub-port)
    if match:
        return "swp%ss%d" % (match.group(1), int(match.group(2)) - 1)
    # Three-part port/group/sub notation: unreachable via the normal callers
    # (resolve_port_map covers every named three-part endpoint first) but kept
    # aligned with its singleton fitting: lane = (Y-1)*max(1,Z) + (Z-1).
    match = re.match(r"^(\d+)/(\d+)/(\d+)$", low)
    if match:
        y, z = int(match.group(2)), int(match.group(3))
        return "swp%ss%d" % (match.group(1), (y - 1) * max(1, z) + (z - 1))
    if re.match(r"^\d+$", low):  # bare number -> swpN
        return "swp" + low
    if _SWP_CAGE.fullmatch(low):  # SWP33S0: a switch writes it in small letters
        return low
    return raw


def port_namer(connections, live, resolved):
    """name(device, design port): the port in topology.dot and in Validate, as its switch calls it.

    49/1 is swp49 where the switch has that port unsplit and the design no other lane of it, as
    49/1/1 is (ai_p2p.resolve_port_map), and where another sheet calls it swp49. Beside 50 and 51
    it is a lane, for somebody who writes both means both; the ports for SFP have other numbers
    than those with lanes. No port has more than eight lanes: 1/49 is port 49 of slot 1, as other
    makes count. The ports of such a slot stay as they are written, and unread_ports() names them.
    Of a chassis or a stack, 1/33 and 2/3, every port does.
    """
    reported = ai_p2p._live_port_index(live, resolved.device_key)
    lanes, whole, far = {}, {}, {}

    def plain(dev, port):
        return ai_p2p.resolved_os_port(resolved, dev, port) or _os_port(port)

    for record in ai_p2p._records_of(connections):
        ends = []
        for side in ("source", "dest"):
            dev, port = record.get(side + "_name"), record.get(side + "_port")
            try:
                cage = _SWP_CAGE.fullmatch(plain(dev, port))
            except ValueError:      # said where the row is read
                cage = None
            ends.append((resolved.device_key(dev), int(cage.group(1)) if cage else port, cage,
                         "/" not in ai_p2p._port_text(port)))
        for (key, number, cage, bare), (peer, its, _cage, _bare) in (ends, ends[::-1]):
            if cage:
                lanes.setdefault((key, number), set()).add(int((cage.group(2) or "s0")[1:]))
                far.setdefault((key, number), ({}, {}))[bare and not cage.group(2)][peer, its] = True
                if bare:
                    whole.setdefault(key, set()).update([] if cage.group(2) else [number])
    # A switch that reports swp ports, or has one in the design, is no chassis: 1/9 is a slip there.
    # Nor is one with a port 20: that many slots has none
    slotted = {key for (key, _number), used in lanes.items() if max(used) >= ai_p2p._BREAKOUT_STEPS[-1]}
    slotted |= {key for key, _number in lanes if key in resolved.stacks}
    slotted -= {key for key, number in lanes if number >= 20 or key in whole or reported.get(key)}

    def unsplit(key, number):
        """True when N/1 of the design is the port N itself."""
        written, called = far.get((key, number), ({}, {}))
        if called:
            return written.keys() <= called.keys()      # one cable on two sheets
        ports = whole.get(key, set())
        alike = sum(dev == key and used == {0} and port not in ports for (dev, port), used in lanes.items())
        return reported.get(key, {}).get(number) == -1 and sum(port > number for port in ports) < max(alike, 1)

    def name(dev, port):
        if ai_p2p.is_stack_port(resolved, dev, port):
            return _clean(port)
        os_port = plain(dev, port)
        cage = _SWP_CAGE.fullmatch(os_port)
        if not cage or "/" not in ai_p2p._port_text(port):
            return os_port
        key, number = resolved.device_key(dev), int(cage.group(1))
        used = lanes.get((key, number), {0})
        if key in slotted or max(used) >= ai_p2p._BREAKOUT_STEPS[-1]:
            return _clean(port)
        return "swp%d" % number if used == {0} and unsplit(key, number) else os_port
    return name


def _bad_token(text):
    """True when a device/port cannot appear in topology.dot (empty /
    whitespace / double quote, which would corrupt the quoted DOT tokens)."""
    return not text or bool(_WS_RE.search(text)) or '"' in text


def unnamed_links(endpoints):
    """What to say about links that topology.dot cannot hold; endpoints as p2p_to_topology_dot gives them."""
    names = list(dict.fromkeys('%s "%s"' % (dev, port) for dev, port in endpoints))
    return ("%d link(s) are left out of topology.dot, because a device or a port name in them has a blank or a quotation "
            "mark: %s%s. Correct the plan, or enter the plan's name as the display alias of the real one"
            % (len(endpoints), ", ".join(names[:4]), " and %d more" % (len(names) - 4) if len(names) > 4 else ""))


def unread_ports(used):
    """(count, what to say) of the ports that no switch calls so; used is {device: {port: design name of the device}}."""
    switches = {key for key, ports in used.items() if any(_SWP_CAGE.fullmatch(port) for port in ports)}
    odd = ["%s %s" % (ports[port], port) for key, ports in used.items() for port in ports
           if _ODD_PORT.fullmatch(port) or key in switches and _ODD_SWITCH_PORT.fullmatch(port)]
    return len(odd), ("%d port(s) are written in a way that no switch reports and go to topology.dot as "
                      "they are: %s%s. Write 33, 33/1 or swp33s0."
                      % (len(odd), ", ".join(odd[:4]), " and %d more" % (len(odd) - 4) if len(odd) > 4 else ""))


def _design_live_ports(live_ports, device_aliases=None):
    """Live interface inventory that design labels can look up (see
    ai_p2p.design_live_ports, shared with the other readers of the design)."""
    return ai_p2p.design_live_ports(live_ports, device_aliases)


# ---------------------------------------------------------------------------
# 1. P2P design -> topology.dot
# ---------------------------------------------------------------------------

# Order/labels for the grouped comment sections in the emitted DOT.
_CTYPE_LABELS = (
    ("oob", "OOB / management plane"),
    ("mgmt", "Management"),
    ("ctrl", "Control plane"),
    ("compute", "Compute fabric"),
    ("storage", "Storage fabric"),
    ("vast", "VAST storage"),
    ("converged", "Converged Ethernet"),
    ("tan", "TAN / border"),
    ("inband", "In-band"),
    ("in-rack", "In-rack"),
    ("general", "General"),
)
# Connection planes that are not LLDP-validated network links.
_EXCLUDED_CTYPES = {"power"}
# The management plane a scoped topology can opt back in (include_mgmt).
_MGMT_CTYPES = {"oob", "mgmt", "ctrl"}
# Port names that indicate an OOB/management endpoint — mirrors p2p-parser's
# _is_bmc_or_mgmt_port + eth\d+ rule and ai_p2p's _BMC_PORT_TOKENS.
_MGMT_PORT_RE = re.compile(
    r"mgmt"           # any port containing 'mgmt' (mgmt, mgmt0, bf-3 mgmt…)
    r"|bmc\d*$"       # 'bmc' suffix, optionally numbered (bf-3 bmc, bmc1…)
    r"|^eth\d+$"      # ethN management port (eth0, eth1…)
    r"|^ipmi$|^idrac$|^ilo$",  # IPMI / iDRAC / iLO out-of-band ports
    re.IGNORECASE,
)
# OS spelling of a switch front-panel port — the sw-to-sw fallback heuristic
# keeps a link only when BOTH normalized endpoints look like this (host ends
# are HCA/BMC/mgmt/enP* names and rarely normalize to swpN[sM]).
# Numbers alone are a switch port as well, also where port_namer leaves them as written.
_SWITCH_PORT_RE = re.compile(r"^swp\d+(?:s\d+)?$|^\d+(?:/\d+){1,2}$")
# Storage appliances name their NICs swp-style in some designs (VAST cbox/dbox),
# which fools the port-form heuristic; p2p-parser solves this with device roles.
# This name filter is only the no-IPAM fallback — the IPAM fabric sheet is the
# authoritative switch list when a design is active.
_STORAGE_APPLIANCE_RE = re.compile(
    r"\bvast\b|[-_]vast[-_]|\bcbox\b|\bdbox\b|\bjbo[df]\b|\bfiler\b|\bnas\b|"
    r"storage[-_ ]?(?:node|srv|server|array)",
    re.IGNORECASE,
)
TOPOLOGY_SCOPES = ("full", "sw-to-sw", "eth-only", "ib-only")


def switch_names_from_ipam(ipam):
    """Authoritative switch-name set from the IPAM fabric sheet.

    Hostnames are authoritative. Use a Device label or a short name only
    when it belongs to a single host, counting non-switch records too.
    Empty set when the design has no usable fabric records.
    """
    names, owners = set(), {}
    for record in (ipam.get("fabric") if isinstance(ipam, dict) else []) or []:
        role = record.get("role")
        hostname = _clean(record.get("hostname") or record.get("device")).lower()
        if not hostname:
            continue
        if _map_switch_role(role, hostname) is not None:
            names.add(hostname)
        for name in (hostname, record.get("device")):
            for key in ai_p2p._device_keys(name):
                if key:
                    owners.setdefault(key, set()).add(hostname)
    names.update(key for key, hosts in owners.items() if len(hosts) == 1 and hosts <= names)
    return names


def switch_count_from_ipam(ipam):
    """Number of fabric records that map to a managed-switch role.

    The name set above holds one or two keys per switch (the design label
    and the live hostname are often the same), so it cannot be counted.
    """
    return sum(
        1 for record in (ipam.get("fabric") if isinstance(ipam, dict) else []) or []
        if _map_switch_role(record.get("role"),
                            record.get("hostname") or record.get("device") or "") is not None
    )


def _is_switch_endpoint(dev, os_port, switch_names):
    if switch_names:
        return dev.lower() in switch_names
    return (bool(_SWITCH_PORT_RE.match(os_port))
            and not _NONSWITCH_RE.search(dev)
            and not _STORAGE_APPLIANCE_RE.search(dev))


def _link_in_scope(ctype, ntype, a_dev, a_port, b_dev, b_port, scope,
                   include_mgmt, switch_names):
    """Scope filter mirroring p2p-parser's output modes (--full/--switch-only/
    --eth/--ib-only) plus the include-mgmt modifier. Power never passes."""
    if ctype in _EXCLUDED_CTYPES:
        return False
    if scope == "full":
        return True
    if include_mgmt and ctype in _MGMT_CTYPES:
        return True
    if scope == "eth-only":
        return ntype == "eth"
    if scope == "ib-only":
        return ntype == "ib"
    if scope == "sw-to-sw":
        if not include_mgmt and (_MGMT_PORT_RE.search(a_port)
                                 or _MGMT_PORT_RE.search(b_port)):
            return False
        return (ntype == "eth"
                and _is_switch_endpoint(a_dev, a_port, switch_names)
                and _is_switch_endpoint(b_dev, b_port, switch_names))
    return True


def p2p_to_topology_dot(connections, graph_name="FABRIC", device_aliases=None,
                        port_aliases=None, scope="full", include_mgmt=False,
                        switch_names=None, live_ports=None, left_out=None, unnamed=None, unread=None):
    """Render resolved physical P2P links as a topology.dot GraphViz graph.

    Only resolved links are emitted (ai_p2p already drops tbd/blank/customer
    endpoints). Ports are normalized to OS interface spelling, the power plane is
    excluded, and repeated instances of the same cable are emitted once.
    A physical endpoint connected to different peers within the selected scope
    raises ValueError. The result parses cleanly through both
    ai_correlate.load_expected_links and nfa/topology_edges.parse_topology_file.

    device_aliases / port_aliases translate design labels to the live spelling
    ({lower(designLabel): liveName}, from display-aliases.json reversed) —
    topology.dot must name what LLDP actually reports, and P2P workbooks often
    label devices/ports differently. Absent or empty maps are a no-op.

    scope selects the emitted planes (p2p-parser semantics): 'full' = every
    non-power link, 'sw-to-sw' = ETH links where both endpoints are switches,
    'eth-only' / 'ib-only' = by network type. include_mgmt additionally keeps
    the OOB/MGMT/CTRL plane inside a non-full scope.

    switch_names (from switch_names_from_ipam) is the authoritative switch set
    for sw-to-sw; without it a port-form + name heuristic decides, which can be
    fooled by storage appliances whose NICs are named swp-style.

    live_ports ({live device: interface names}, e.g. the 'ports' section of
    lldp_neighbors.json) lets three-part 'X/Y/Z' ports take their breakout
    width from the switch itself, so a switch mixing 2x/4x/8x splits gets the
    sub-port names that exist and an unsplit X/1/1 stays swpX. Without it the
    device-wide width is used and validate_p2p flags the ports it cannot prove.

    left_out, a dict to fill, counts by design sheet the links that sw-to-sw or
    eth-only drops only because the design counts them as InfiniBand. unnamed,
    a list to fill, gets the endpoints whose names topology.dot cannot hold,
    one for each link that is dropped for it. unread, a list to fill, gets what
    unread_ports() says of the ports in it.
    """
    name = re.sub(r'["\\\x00-\x1f]', "", str(graph_name or "FABRIC")).strip() or "FABRIC"
    device_aliases = device_aliases or {}
    port_aliases = port_aliases or {}
    if scope not in TOPOLOGY_SCOPES:
        raise ValueError("unknown topology scope: %r" % (scope,))

    def live_device(dev):
        return device_aliases.get(dev.lower(), dev)

    def live_port(port):
        return port_aliases.get(port.lower(), port)

    grouped = {}
    used_endpoints = {}
    used_ports = {}
    cage_modes = {}
    seen_edges = set()
    # Group-fitted breakout resolution for three-part 'X/Y/Z' ports (needs the
    # whole design for context); _os_port stays as the per-port fallback.
    live = _design_live_ports(live_ports, device_aliases)
    resolved = ai_p2p.resolve_port_map(connections, live)
    port_name = port_namer(connections, live, resolved)
    if scope == "sw-to-sw" and switch_names:
        # A short-only inventory can describe a unique FQDN in the design.
        # Include names from both sources before granting that alias.
        devices = {_clean(row.get(side + "_name")).lower()
                   for row in ai_p2p._records_of(connections) for side in ("source", "dest")}
        real_names = {dev: live_device(dev).lower() for dev in devices}
        key = ai_p2p._breakout_device_key(
            devices | switch_names | set(real_names.values()), live or ())
        switch_names = switch_names | {
            dev for dev, real in real_names.items()
            if key(dev) in switch_names or real in switch_names or key(real) in switch_names
        }
    for link in ai_p2p.expected_links(connections, device_key=resolved.device_key):
        meta = link.get("meta") or {}
        ctype = str(meta.get("connection_type") or "general").lower()
        ntype = str(meta.get("network_type") or "").lower()
        a_dev, b_dev = _clean(link.get("a_dev")), _clean(link.get("b_dev"))
        # Reject bad input before either the pre-fitted three-part port or
        # the sw-to-sw scope filter can hide it.
        for dev, port in ((a_dev, link.get("a_port")), (b_dev, link.get("b_port"))):
            if not ai_p2p.is_stack_port(resolved, dev, port):
                _checked_port(port)
        a_port = port_name(a_dev, link.get("a_port"))
        b_port = port_name(b_dev, link.get("b_port"))
        # Switch membership includes display labels. Keep port filtering on
        # the original OS names so an alias cannot turn a host NIC into a switch.
        if not _link_in_scope(ctype, ntype, a_dev, a_port.lower(),
                              b_dev, b_port.lower(), scope, include_mgmt,
                              switch_names):
            if left_out is not None and scope != "full" and ntype == "ib" and _link_in_scope(
                    ctype, "eth", a_dev, a_port.lower(), b_dev, b_port.lower(),
                    scope, include_mgmt, switch_names):
                sheet = meta.get("sheet_name") or "JSON"
                left_out[sheet] = left_out.get(sheet, 0) + 1
            continue
        a_dev, b_dev = live_device(a_dev), live_device(b_dev)
        a_port, b_port = live_port(a_port), live_port(b_port)
        if _bad_token(a_dev) or _bad_token(a_port) or _bad_token(b_dev) or _bad_token(b_port):
            if unnamed is not None:
                unnamed.append((a_dev, a_port) if _bad_token(a_dev) or _bad_token(a_port) else (b_dev, b_port))
            continue
        left = (resolved.device_key(a_dev), a_port)
        right = (resolved.device_key(b_dev), b_port)
        if left == right:
            continue  # self-loop
        edge_key = tuple(sorted((left, right)))
        if edge_key in seen_edges:
            continue
        for endpoint, peer in ((left, right), (right, left)):
            if endpoint in used_endpoints:
                raise ValueError("Conflicting connections for %s: %s and %s. "
                                 "Correct the P2P design before generating topology."
                                 % (":".join(endpoint), ":".join(used_endpoints[endpoint]),
                                    ":".join(peer)))
            used_endpoints[endpoint] = peer
            # Only cables surviving the requested scope count. Two child
            # lanes are valid together, but a whole port conflicts with either.
            device, port = endpoint
            match = _SWP_CAGE.fullmatch(port)
            if match:
                cage = (device, int(match.group(1)))
                split = bool(match.group(2))
                if cage_modes.setdefault(cage, split) != split:
                    raise ValueError("%s port swp%d is cabled both whole and as breakout. "
                                     "Correct the P2P design before generating topology." % cage)
        seen_edges.add(edge_key)
        used_ports.setdefault(left[0], {})[a_port] = a_dev
        used_ports.setdefault(right[0], {})[b_port] = b_dev
        grouped.setdefault(ctype, []).append((a_dev, a_port, b_dev, b_port))

    odd, message = unread_ports(used_ports)
    if odd and unread is not None:
        unread.append(message)

    lines = ["graph \"%s\" {" % name]
    ordered = [c for c, _ in _CTYPE_LABELS if c in grouped]
    ordered += sorted(c for c in grouped if c not in {c2 for c2, _ in _CTYPE_LABELS})
    label_map = dict(_CTYPE_LABELS)
    for ctype in ordered:
        edges = grouped[ctype]
        edges.sort(key=lambda e: _natural_key("%s %s %s %s" % e))
        lines.append("")
        lines.append("# %s" % label_map.get(ctype, ctype))
        lines.append("")
        for a_dev, a_port, b_dev, b_port in edges:
            lines.append('"%s":"%s" -- "%s":"%s"' % (a_dev, a_port, b_dev, b_port))
    lines.append("")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _natural_key(text):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(text or ""))]


# ---------------------------------------------------------------------------
# P2P validation (Inventory "validate" report; reuses ai_p2p warnings)
# ---------------------------------------------------------------------------

def _fit_names(fit, width):
    """OS names of a fit's rows that depend on the width (group > 1)."""
    return ["swp%ds%d" % (fit["port"], (y - 1) * width + (z - 1))
            for y, z, _port in fit["rows"] if y > 1]


def _fit_width_text(fit):
    """A fit's sub-ports per group as proven, else the least its rows need."""
    if fit["source"] != "device":
        return "port %d has %d" % (fit["port"], fit["width"])
    return "port %d has at least %d" % (fit["port"], fit["subs"])


def _breakout_width_issues(fits, row_of):
    """Warnings for switches that mix breakout widths and for three-part ports
    whose sub-port names rest on a width their own rows do not show, or on
    live sub-ports that fit another group count as well (see
    ai_p2p.resolve_port_map)."""
    issues = []
    by_device = {}
    for fit in fits:
        by_device.setdefault(fit["device_key"], []).append(fit)
    for dev_fits in by_device.values():
        # Only ports cabled beyond group 1 depend on the width at all.
        wide = sorted((f for f in dev_fits if f["groups"] > 1),
                      key=lambda f: f["port"])
        if not wide:
            continue
        device = wide[0]["device"]
        proven = [f for f in wide if f["source"] != "device"]
        # A port without its own evidence still needs at least the subs its
        # rows use, so one proven narrower port is enough to call it mixed.
        floor = max(f["width"] if f["source"] != "device" else f["subs"]
                    for f in wide)
        if any(f["width"] < floor for f in proven):
            issues.append({
                "severity": "warning", "kind": "breakout-mixed-width",
                "message": "%s mixes breakout widths (sub-ports per group: %s); "
                "a three-part port whose width neither its rows nor the live "
                "switch prove is mapped with the widest value on the switch"
                % (device, ", ".join(_fit_width_text(f) for f in wide)),
                "device": device,
            })
        widest = min(f["port"] for f in dev_fits
                     if f["subs"] == f["device_width"])
        for fit in wide:
            if fit["source"] != "device" or fit["width"] == fit["subs"]:
                continue
            texts = [port for y, _z, port in fit["rows"] if y > 1]
            issue = {
                "severity": "warning", "kind": "breakout-width-ambiguous",
                "message": "%s port %d: %s mapped to %s with %d sub-ports per "
                "group, taken from port %d (the widest three-part port on this "
                "switch), but the port's own rows only use %d, which would "
                "give %s. Sparse cabling and a narrower breakout look the same "
                "in the design - check the breakout of swp%d"
                % (device, fit["port"], ", ".join(texts),
                   ", ".join(_fit_names(fit, fit["width"])), fit["width"],
                   widest, fit["subs"],
                   ", ".join(_fit_names(fit, fit["subs"])), fit["port"]),
                "device": device, "port": "swp%d" % fit["port"],
            }
            rows = [row_of[key] for key in
                    ((fit["device_key"], port) for port in texts) if key in row_of]
            if rows:
                issue["row"] = rows[0]
            issues.append(issue)
        for fit in wide:
            if not fit["other_widths"]:
                continue
            # The live sub-ports fit the groups the rows show, and a design
            # written with more groups (one per leg) just as well.
            texts = [port for y, _z, port in fit["rows"] if y > 1]
            total = fit["width"] * ai_p2p._breakout_step(fit["groups"])
            issue = {
                "severity": "warning", "kind": "breakout-width-ambiguous",
                "message": "%s port %d: %s mapped to %s as %d groups of %d (the "
                "switch has %d sub-ports on swp%d), but the port's rows stop at "
                "group %d, and read as %s they would be %s. The design does not "
                "say which notation it uses - check the sub-port of swp%d each "
                "row means"
                % (device, fit["port"], ", ".join(texts),
                   ", ".join(_fit_names(fit, fit["width"])),
                   total // fit["width"], fit["width"], total, fit["port"],
                   fit["groups"],
                   " or ".join("%d groups of %d" % (total // width, width)
                               for width in fit["other_widths"]),
                   " or ".join(", ".join(_fit_names(fit, width))
                               for width in fit["other_widths"]),
                   fit["port"]),
                "device": device, "port": "swp%d" % fit["port"],
            }
            rows = [row_of[key] for key in
                    ((fit["device_key"], port) for port in texts) if key in row_of]
            if rows:
                issue["row"] = rows[0]
            issues.append(issue)
    return issues


def validate_p2p(connections, live_ports=None, device_aliases=None, port_aliases=None):
    """Deterministic design-quality report for the Inventory validate action.

    Reuses the parser warnings carried on the canonical dict and adds structural
    checks the parser does not perform: reused/duplicate ports, port(OS)/breakout
    mismatches, unresolved (tbd/blank) endpoints, duplicate cable records, and
    three-part ports whose breakout width is mixed on a switch or not proven.

    live_ports / device_aliases / port_aliases are the optional interface inventory and
    display aliases of p2p_to_topology_dot; with them the report judges the
    same sub-port names topology.dot will carry.

    -> {"issues": [{severity, kind, message, ...}], "counts": {...},
        "warnings": [parser warnings]}
    """
    records = ai_p2p._records_of(connections)
    warnings = list(connections.get("warnings", [])) if isinstance(connections, dict) else []
    issues = []

    live = _design_live_ports(live_ports, device_aliases)
    resolved, fits = ai_p2p._fit_breakout_ports(connections, live)
    port_name = port_namer(connections, live, resolved)
    device_key = resolved.device_key
    records = ai_p2p._reconciled_records(records, warnings, device_key=device_key)
    # LLDP may report only part of a switch. Check fitted lanes where we
    # actually have evidence for that cage, and keep discrepancies advisory.
    reported = {}
    for name, ports in (live or {}).items():
        if not isinstance(ports, (dict, list, tuple, set, frozenset)):
            continue
        for port in ports:
            port = str(port).strip().lower()
            match = re.fullmatch(r"(swp\d+)(?:s\d+)?", port)
            if match:
                reported.setdefault((device_key(name), match.group(1)), set()).add(port)
    port_owner = {}       # (device_key, os_port) -> (record ordinal, sheet, row)
    base_usage = {}       # (device_key, base_port) -> {"whole": [...], "split": [...]}
    edge_seen = {}        # frozenset endpoint keys -> first row_number
    unnamed = []          # one endpoint of each link that topology.dot cannot hold
    used_ports = {}       # device_key -> {os_port: design name of the device}
    unresolved = 0

    def _loc(s, r):
        return ("'%s' row %s" % (s, r)) if s else ("row %s" % r)

    def physical_device(dev):
        return device_key((device_aliases or {}).get(dev.lower(), dev))

    # JSON imports may omit spreadsheet coordinates or reuse them. They
    # identify where to look, not whether two entries are the same record.
    for ordinal, record in enumerate(records, 1):
        row = record.get("row_number", "?")
        sheet = record.get("sheet_name", "")
        if record.get("unresolved"):
            unresolved += 1
            continue  # tbd/blank/customer endpoints must not own ports or edges

        endpoints = []
        for side in ("source", "dest"):
            dev = _clean(record.get(side + "_name"))
            raw_port = _clean(record.get(side + "_port"))
            try:
                if not ai_p2p.is_stack_port(resolved, dev, raw_port):
                    _checked_port(raw_port)
            except ValueError as exc:
                issues.append({"severity": "error", "kind": "invalid-breakout",
                               "message": f"{dev} at {_loc(sheet, row)}. {exc}",
                               "device": dev, "port": raw_port, "row": row})
                continue
            os_port = port_name(dev, raw_port)
            endpoints.append((dev, raw_port, (port_aliases or {}).get(os_port.lower(), os_port)))

        if len(endpoints) != 2:
            continue
        (a_dev, a_raw, a_os), (b_dev, b_raw, b_os) = endpoints
        for dev, os_port in ((a_dev, a_os), (b_dev, b_os)):
            used_ports.setdefault(physical_device(dev), {}).setdefault(os_port, dev)
        if a_dev and b_dev and a_raw and b_raw:
            bad = next(((dev, os_port) for dev, os_port in ((a_dev, a_os), (b_dev, b_os))
                        if _bad_token((device_aliases or {}).get(dev.lower(), dev)) or _bad_token(os_port)), None)
            if bad:
                unnamed.append(bad)
            edge_key = frozenset((
                (physical_device(a_dev), a_os),
                (physical_device(b_dev), b_os),
            ))
            if len(edge_key) == 1:
                issues.append({
                    "severity": "error", "kind": "self-loop",
                    "message": "%s:%s cabled to itself (row %s)" % (a_dev, a_raw, row),
                    "row": row,
                })
            elif edge_key in edge_seen:
                issues.append({
                    "severity": "warning", "kind": "duplicate-record",
                    "message": "duplicate cable %s:%s <-> %s:%s (rows %s and %s)"
                    % (a_dev, a_raw, b_dev, b_raw, edge_seen[edge_key], row),
                    "row": row,
                })
                # An exact duplicate pair is one finding: re-registering its
                # ports would double-report it as two duplicate-port errors.
                continue
            else:
                edge_seen[edge_key] = row

        for dev, raw_port, os_port in endpoints:
            if not dev or not raw_port:
                continue
            if ai_p2p._is_placeholder_name(raw_port):
                continue  # 'tbd'/'x'/'-' pseudo-ports are not cabled endpoints
            dev_key = physical_device(dev)
            key = (dev_key, os_port)
            if key in port_owner and port_owner[key][0] != ordinal:
                first, first_sheet, first_row = port_owner[key]
                locations = (_loc(first_sheet, first_row), _loc(sheet, row))
                if locations[0] == locations[1]:
                    locations = (f"record {first}", f"record {ordinal}")
                issues.append({
                    "severity": "error",
                    "kind": "duplicate-port",
                    "message": "%s port %s (%s) used by %s and %s"
                    % (dev, raw_port, os_port, *locations),
                    "device": dev, "port": raw_port, "row": row,
                })
            else:
                port_owner.setdefault(key, (ordinal, sheet, row))
            # port(OS)/breakout mismatch bookkeeping: a whole swpN and any
            # swpNsM child cabled on the same device is a design inconsistency.
            m = _SWP_CAGE.fullmatch(os_port)
            if m:
                if m.group(2) and "/" in ai_p2p._port_text(raw_port):
                    seen = reported.get((dev_key, "swp" + m.group(1)))
                    if seen and os_port not in seen:
                        issues.append({
                            "severity": "warning", "kind": "breakout-lane-unconfirmed",
                            "message": "%s port %s maps to %s, which is absent from the reported ports on this cage (%s)"
                            % (dev, raw_port, os_port, ", ".join(sorted(seen))),
                            "device": dev, "port": os_port, "row": row,
                        })
                usage = base_usage.setdefault(
                    (dev_key, int(m.group(1))), {"whole": [], "split": []})
                usage["split" if m.group(2) else "whole"].append(
                    (dev, os_port, sheet, row))

    for (dev_key, base), usage in base_usage.items():
        if not (usage["whole"] and usage["split"]):
            continue
        whole_locs = ", ".join(_loc(s, r) for _, _, s, r in usage["whole"])
        split_locs = ", ".join(
            "%s (%s)" % (p, _loc(s, r)) for _, p, s, r in usage["split"])
        issues.append({
            "severity": "error", "kind": "breakout-conflict",
            "message": "%s port swp%d cabled both whole (%s) and as breakout %s"
            % (usage["whole"][0][0], base, whole_locs, split_locs),
            "device": usage["whole"][0][0], "port": "swp%d" % base,
            "row": usage["whole"][0][3],
        })

    if unnamed:
        issues.append({"severity": "warning", "kind": "unusable-name", "message": unnamed_links(unnamed) + ".",
                       "count": len(unnamed)})
    odd, message = unread_ports(used_ports)
    if odd:
        issues.append({"severity": "warning", "kind": "port-not-read", "count": odd, "message": message})

    row_of = {}           # (device_key, design port text) -> first row_number
    for record in records:
        for side in ("source", "dest"):
            dev = _clean(record.get(side + "_name"))
            port = _clean(record.get(side + "_port")).lower().replace(" ", "")
            if dev and port and record.get("row_number") is not None:
                row_of.setdefault((device_key(dev), port), record["row_number"])
    issues.extend(_breakout_width_issues(fits, row_of))

    if unresolved:
        issues.append({
            "severity": "info", "kind": "unresolved",
            "message": "%d cable row(s) have a tbd/blank/customer-provided endpoint; "
            "excluded from topology.dot" % unresolved,
            "count": unresolved,
        })

    counts = {
        "total_records": len(records),
        "resolved_links": len(edge_seen),
        "duplicate_ports": sum(1 for i in issues if i["kind"] == "duplicate-port"),
        "duplicate_records": sum(1 for i in issues if i["kind"] == "duplicate-record"),
        "breakout_conflicts": sum(1 for i in issues if i["kind"] == "breakout-conflict"),
        "breakout_width_warnings": sum(
            1 for i in issues
            if i["kind"] in ("breakout-mixed-width", "breakout-width-ambiguous")),
        "unresolved": unresolved,
    }
    order = {"error": 0, "warning": 1, "info": 2}

    def _row_key(value):
        try:
            return (0, int(value))
        except (TypeError, ValueError):
            return (1, 0)  # non-numeric rows (None, '?') sort last

    issues.sort(key=lambda i: (order.get(i["severity"], 3), _row_key(i.get("row"))))
    return {"issues": issues, "counts": counts, "warnings": warnings}


# ---------------------------------------------------------------------------
# 2. IPAM design -> devices.yaml (switch roles only)
# ---------------------------------------------------------------------------

# NFA role vocabulary (see devices.yaml examples). First switch match wins.
_SWITCH_ROLE_RULES = (
    ("spine", re.compile(r"spine|\bsp\d", re.IGNORECASE)),
    ("border", re.compile(r"border|brdr|\bbl\d|\bedge\b|\bbdr\b", re.IGNORECASE)),
    ("core", re.compile(r"\bcore\b|\bcr\d|oob[-_ ]?spine", re.IGNORECASE)),
    ("leaf", re.compile(r"leaf|\blf\d|clef|cleaf|sleaf|mleaf|\btor\b|\bl\d\b", re.IGNORECASE)),
    ("firewall", re.compile(r"firewall|\bfw\b|[-_]fw\b", re.IGNORECASE)),
    ("access", re.compile(r"access|\bsw\d|switch|oob[-_ ]?leaf|\bmgmt\b|\boob\b", re.IGNORECASE)),
)
# Endpoints that are not managed switches; excluded from devices.yaml.
_NONSWITCH_RE = re.compile(
    r"\bdgx\b|\bhgx\b|\bgpu\b|\bpdu\b|\bpsu\b|power|\bbmc\b|\bhost\b|server|"
    r"\bnode\b|compute|\bufm\b|\bcpu\b|\bnic\b",
    re.IGNORECASE,
)


def _switch_role(role, hostname):
    """Role tag for devices.yaml: the design's own Role column wins verbatim.

    _map_switch_role still makes the switch-vs-host decision (None filters the
    record out), but its canonical vocabulary is only the fallback for designs
    without a Role column. Operators key their dashboards and analysis scopes
    to their own role names (tan_leaf, oob_tor, ...) — collapsing those to
    generic 'leaf' would rewrite a working devices.yaml on apply.
    """
    canon = _map_switch_role(role, hostname)
    if canon is None:
        return None
    return _design_role(role) or canon


def _design_role(role):
    """The Role cell as a devices.yaml tag, '' where the design gives none."""
    verbatim = re.sub(r"\s+", "_", str(role or "").strip())
    verbatim = re.sub(r"[^A-Za-z0-9_.-]", "", verbatim)
    # Lowercased so role sorting and devices.yaml diffs stay case-stable
    # (design 'Spine' must equal canon 'spine').
    return verbatim.lower()


# r01-tor1, core01, fw1, AMS01_TOR_01: \b sees no word where a number or an underscore touches it.
# Only at the end of the host name, where no other word says what it is (core01-dns).
_NUMBERED_SWITCH_RE = re.compile(r"(?<![a-z])(tor|core|fw)[-_ ]?\d+[a-z]?$", re.IGNORECASE)
_NUMBERED_SWITCH_ROLES = {"tor": "leaf", "core": "core", "fw": "firewall"}


# "Compute" and "Storage" are names of networks as well, and their leaves are switches.
_HOST_ROLE_RE = re.compile(r"\b(?:dgx|hgx|pdu|psu|bmc|ufm|nic|host|node)s?\b|server", re.IGNORECASE)


def _map_switch_role(role, hostname):
    """Map an IPAM role/hostname onto the NFA role vocabulary, or None.

    None means "not a managed switch" (DGX/PDU/power/host/server): the record is
    filtered out of devices.yaml.
    """
    role_text = str(role or "").strip()
    host_text = str(hostname or "").strip()
    # A switch keyword anywhere wins over a non-switch keyword so that e.g.
    # 'storage-leaf' or 'oob-switch' stays in, while pure hosts are dropped.
    for canon, pattern in _SWITCH_ROLE_RULES:
        if role_text and pattern.search(role_text):
            return canon
    if _HOST_ROLE_RE.search(role_text):
        return None
    for canon, pattern in _SWITCH_ROLE_RULES:
        if pattern.search(host_text):
            return canon
    if role_text or _NONSWITCH_RE.search(host_text):
        return None
    numbered = _NUMBERED_SWITCH_RE.search(host_text.split(".", 1)[0])
    return _NUMBERED_SWITCH_ROLES[numbered.group(1).lower()] if numbered else None


def _host_key(name):
    """Same identity as the collector's hostname uniqueness check."""
    return str(name or "").strip().rstrip(".").casefold()


def device_identity(plan):
    """name -> one key for every spelling that an address plan has of a device.

    One sheet has the short name, the next one the full name or the label of
    the column Device. A short name or a label stands for a device only where
    one device has it, as in switch_names_from_ipam: leaf-01.site-a and
    leaf-01.site-b are two, and a bare leaf-01 beside them is neither.
    """
    records = plan.get("fabric") or []
    hostnames = {_host_key(record.get("hostname")) for record in records}
    names = hostnames | {_host_key(host.get("hostname")) for host in plan.get("hosts") or []}
    names |= {_host_key(link.get(side)) for link in plan.get("l3_links") or [] for side in ("a_host", "b_host")}
    full, labels = {}, {}
    for name in names:
        if "." in name:
            full.setdefault(name.split(".", 1)[0], set()).add(name)

    def named(name):
        name = _host_key(name)
        short = name.split(".", 1)[0]
        return short if len(full.get(short, ())) < 2 else name

    for record in records:
        label = _host_key(record.get("device"))
        if label and label not in hostnames:
            labels.setdefault(label, set()).add(named(record.get("hostname")))

    def identity(name):
        owners = labels.get(_host_key(name), ())
        return next(iter(owners)) if len(owners) == 1 else named(name)
    return identity


def _parse_existing_devices(text):
    """Read the document and index existing operational entries by hostname."""
    from ruamel.yaml import YAML
    from ruamel.yaml.error import YAMLError

    reader = YAML()
    reader.preserve_quotes = True
    try:
        config = reader.load(text or '')
    except YAMLError as exc:
        mark = getattr(exc, 'problem_mark', None)
        where = f' at line {mark.line + 1}, column {mark.column + 1}' if mark else ''
        raise ValueError(f'Correct the invalid YAML in the current devices.yaml{where} before generating a draft') from exc
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError('devices.yaml must contain a mapping')
    if 'devices' not in config:
        # Older Provision releases placed literal address keys beside
        # defaults and site metadata. Move only those rows, with comments.
        from ruamel.yaml.comments import CommentedMap
        migrated = CommentedMap()
        for key in list(config):
            if _is_ip(str(key).strip()):
                migrated[key] = config.pop(key)
                if key in config.ca.items:
                    migrated.ca.items[key] = config.ca.items.pop(key)
        config['devices'] = migrated
    records = config.get('devices')
    if records is None:
        records = {}
    if not isinstance(records, dict):
        raise ValueError('devices.yaml devices must contain a mapping')
    # ruamel keeps comments and quoting for the writer. For identity use
    # the collector's YAML 1.1 semantics (e.g. unquoted 0123 is 83).
    semantic = {}
    if any(isinstance(v, dict) for v in records.values()):
        try:
            import yaml as pyyaml
        except ImportError:
            pass  # limited reader for rack preview without PyYAML
        else:
            try:
                parsed = pyyaml.safe_load(text)
            except pyyaml.YAMLError as exc:
                raise ValueError("The collector could not read the current devices.yaml") from exc
            semantic = parsed.get("devices", parsed)
    devices = []
    for address, value in records.items():
        if isinstance(value, dict):
            entry = semantic.get(address, value)
            hostname, role = entry.get("hostname"), entry.get("role")
            host = "" if hostname is None else str(hostname).strip()
            role = "" if role is None or role is False else str(role).strip().lower()
        elif isinstance(value, str):
            host, role = _split_host_role(value)
        else:
            raise ValueError(f'Invalid devices.yaml entry for {address}')
        # Existing inventories can use SSH aliases or DNS names. Only literal
        # addresses need canonicalization for the diff. This index neither
        # connects to nor resolves management destinations.
        original = str(address).strip()
        address_text = str(ipaddress.ip_address(original)) if _is_ip(original) else original
        devices.append({'ip': address_text, 'key': address,
                        'hostname': host, 'role': role, 'value': value})
    return config, devices


def _is_ip(text):
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def _split_host_role(text):
    match = re.fullmatch(r"(.+?)\s+@([A-Za-z0-9_.-]+)", text.strip())
    if not match:
        return text.strip(), ""
    # Roles are case-insensitive: parse_devices.py lower-cases the tag.
    return match.group(1).strip(), match.group(2).lower()


_ROLE_SORT = {"border": 0, "core": 1, "spine": 2, "leaf": 3, "access": 4, "firewall": 5}


def _host_range(pattern):
    """The hostnames of an Ansible host pattern: leaf[01:04] -> leaf01..leaf04.

    Numbers keep the width they are written with, letters work as well
    ([a:c]), a third number is the step. None for a range that cannot be read.
    """
    found = re.search(r"\[([^\[\]:]*):([^\[\]:]+)(?::([+-]?\d+))?\]", pattern)
    if not found:
        return None if "[" in pattern or "]" in pattern else [pattern]
    first, last, step = found.group(1) or "0", found.group(2), int(found.group(3) or 1)
    if not step:
        return None
    if first.isdigit() and last.isdigit():
        width = len(first) if first.startswith("0") and len(first) > 1 else 0
        # Match Ansible's end + 1 stop even for a descending range.
        numbers = range(int(first), int(last) + 1, step)
        if numbers[4096:]:
            return None
        values = [str(number).zfill(width) for number in numbers]
    elif len(first) == len(last) == 1 and first in string.ascii_letters and last in string.ascii_letters:
        letters = string.ascii_letters
        values = letters[letters.index(first):letters.index(last) + 1:step]
    else:
        return None
    if not values or len(values) > 4096:
        return None
    names = []
    for value in values:
        rest = _host_range(pattern[:found.start()] + value + pattern[found.end():])
        if rest is None or len(names) + len(rest) > 4096:
            return None
        names += rest
    return names


class InventoryRoles(dict):
    """Keep the short-key lookup API without treating aliases as exact names."""

    def __init__(self, listed):
        super().__init__((name, next(iter(groups))) for name, groups in listed.items()
                         if len(groups) == 1)
        self.explicit = set(self)
        shortened = {}
        for name in listed:
            if "." in name:
                shortened.setdefault(name.split(".", 1)[0], []).append(name)
        for short, names in shortened.items():
            if short not in listed and len(names) == 1 and names[0] in self:
                self[short] = self[names[0]]


def ansible_inventory_roles(text):
    """{device key: group} of the hosts of an Ansible INI inventory.

    The role of a device is the group that lists it: ns_leaf for the
    ns-leaf-01 of [ns_leaf]. A group of groups ([all_leaf:children]) and
    [group:vars] list no host. A host that two groups list has no one role
    and is left out, as are the hosts of [all] and [ungrouped], those before
    the first section, and a group whose name is no role (letters, digits,
    '_', '.' and '-').
    """
    listed = {}
    group = None
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line[0] in "#;":
            continue
        header = re.fullmatch(r"\[([^\]:]+)(?::(\w+))?\](?:\s*[#;].*)?", line)
        if header:
            group = None
            if not header.group(2) and header.group(1) not in ("all", "ungrouped") \
                    and re.fullmatch(r"[A-Za-z0-9_.-]+", header.group(1)):
                group = header.group(1)
            continue
        if group is None:
            continue
        # As in the INI inventory plugin, decode the first token before
        # stripping a port. A quote may close immediately before :2222.
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            continue
        if not words:
            continue
        name = re.sub(r":\d+$", "", words[0])
        for host in _host_range(name) or ():
            # Only explicit memberships can make an exact name ambiguous.
            # Short names derived from FQDNs are considered at lookup time.
            key = _host_key(host)
            if key:
                listed.setdefault(key, set()).add(group)
    return InventoryRoles(listed)


def _inventory_group(names, roles, shortened, named):
    """The group of `roles` for the device of these names, or None.

    The name as the inventory lists it decides first. Then the short name
    (leaf-01 of leaf-01.example.com), where it can mean no other device:
    one switch of the design has it (`named`), and it is not short for a
    full name on both sides, in the inventory (`shortened`) and in the
    design: those are two names.
    """
    for name in names:
        if name in getattr(roles, 'explicit', roles):
            return roles[name]
    for name in names:
        short = name.split(".", 1)[0]
        if len(named.get(short, ())) != 1:
            continue
        # leaf-01.east of the inventory is not the leaf-01.west of the design.
        if short in roles and not ("." in name and short in shortened):
            return roles[short]
    return None


def ipam_to_devices_yaml(ipam, existing_yaml=None, roles=None):
    """Draft a devices.yaml from IPAM fabric records + a structured diff.

    Only IPAM switch records are managed. Retain per-switch access settings by
    hostname across IP changes, and top-level settings such as endpoint_hosts.

    The role of a device is, in this order: its group in `roles` (the
    Ansible inventory, see ansible_inventory_roles), the Role of the IPAM
    design, and the role its name tells (_switch_role). A device does not
    take the group of another through a short name both have (see
    _inventory_group). The result says under "roles" how many roles came
    from `roles` and which of them the IPAM design names differently.
    """
    from ruamel.yaml import YAML
    from ruamel.yaml.comments import CommentedMap
    from ruamel.yaml.scalarstring import DoubleQuotedScalarString
    import yaml as pyyaml

    def device_text(value):
        # ruamel defaults to YAML 1.2. The collector reads YAML 1.1 and
        # would interpret a plain "on", "no" or "0037" as a non-string.
        tag = pyyaml.resolver.Resolver().resolve(pyyaml.ScalarNode, value, (True, False))
        return value if tag == 'tag:yaml.org,2002:str' else DoubleQuotedScalarString(value)

    config, existing_devices = _parse_existing_devices(existing_yaml)
    existing_by_name = {}
    for existing in existing_devices:
        key = _host_key(existing['hostname'])
        if key and key in existing_by_name:
            raise ValueError(f'Duplicate devices.yaml hostname {existing["hostname"]}')
        existing_by_name[key] = existing
    existing_comments = getattr(config.get('devices'), 'ca', None)

    entries = []      # {ip, hostname, role}
    skipped = []
    seen_hosts = {}
    from_inventory, renamed = 0, []
    role_sources = {}
    # The switches of the design a name can mean: leaf-01 is the short name
    # of leaf-01.east and of leaf-01.west. The short names the inventory has
    # from full names of its own.
    named = {}
    for record in (ipam.get("fabric") if isinstance(ipam, dict) else []) or []:
        hostname = str(record.get("hostname") or record.get("device") or "").strip()
        if not hostname or _switch_role(record.get("role"), hostname) is None:
            continue
        for name in (hostname, record.get("device")):
            for key in ai_p2p._device_keys(_host_key(name)):
                if key:
                    named.setdefault(key, set()).add(_host_key(hostname))
    shortened = set(name.split(".", 1)[0] for name in roles or () if "." in name)
    for record in (ipam.get("fabric") if isinstance(ipam, dict) else []) or []:
        hostname = str(record.get("hostname") or record.get("device") or "").strip()
        if not hostname:
            continue
        mgmt_ip = str(record.get("mgmt_ip") or "").strip()
        role = _switch_role(record.get("role"), hostname)
        if role is None:
            skipped.append(hostname)
            continue
        if not mgmt_ip or not _is_ip(mgmt_ip):
            skipped.append(hostname)
            continue
        mgmt_ip = str(ipaddress.ip_address(mgmt_ip))
        key = _host_key(hostname)
        # Whether a device is a switch is the design's call; what the role
        # is called is the inventory's, where it lists the device.
        # A Device label is an alias only when it names this switch alone.
        # The actual hostname always takes precedence over that label.
        names = [key]
        label = _host_key(record.get("device"))
        if label and label != names[0] and len(named.get(label, ())) == 1:
            names.append(label)
        group = _inventory_group(names, roles, shortened, named) if roles else None
        effective = (group or role).lower()
        given = bool(group or _design_role(record.get("role")))
        # A punctuation-stripped IPAM label must not silently merge two
        # different rollout groups. Case has no meaning in a role, and a
        # space is written as the underscore of an Ansible group.
        if given:
            source = re.sub(r"\s+", "_", str(group or record.get("role")).strip())
            previous = role_sources.setdefault((group or role).casefold(), source)
            if source.casefold() != previous.casefold():
                raise ValueError(f'Conflicting role labels {previous!r} and {source!r} '
                                 f'produce the same role {group or role!r}')
        if key in seen_hosts:
            entry, role_given = seen_hosts[key]
            if entry["ip"] != mgmt_ip:
                raise ValueError(f'Conflicting management addresses for {hostname}: '
                                 f'{entry["ip"]} and {mgmt_ip}')
            # A sheet without a Role column only guesses it from the name.
            if given and role_given and entry["role"] != effective:
                raise ValueError(f'Conflicting roles for {hostname}: {entry["role"]} and {effective}')
            if given and not role_given:
                entry["role"] = effective
                seen_hosts[key] = entry, True
            continue
        entry = {"ip": mgmt_ip, "hostname": hostname, "role": effective}
        seen_hosts[key] = entry, given
        if group:
            from_inventory += 1
            if effective != role:
                renamed.append({"hostname": hostname, "role": effective, "ipam": role})
        entries.append(entry)

    # A second sheet can lack the role or address that the first one gives.
    skipped = [name for name in skipped if _host_key(name) not in seen_hosts]
    entries.sort(key=lambda e: (_ROLE_SORT.get(e["role"], 8), _ip_sort_key(e["ip"])))

    draft_devices = CommentedMap()
    for entry in entries:
        address, hostname, role = entry['ip'], entry['hostname'], entry['role']
        if address in draft_devices:
            raise ValueError(f'Multiple IPAM switches use management address {address}')
        if ':' in address:
            address = DoubleQuotedScalarString(address)
        original = existing_by_name.get(_host_key(hostname), {})
        previous = original.get('value')
        if isinstance(previous, dict) and (previous.keys() - {'hostname', 'role'} or
                                           previous.ca.items):
            value = previous.copy()
            value['hostname'] = device_text(hostname)
            value['role'] = device_text(role)
        else:
            value = f'{hostname} @{role}' if role else device_text(hostname)
        draft_devices[address] = value
        if existing_comments and original.get('key') in existing_comments.items:
            draft_devices.ca.items[address] = existing_comments.items[original['key']]
    config.setdefault('defaults', {'username': 'cumulus'})
    config['devices'] = draft_devices
    output = io.StringIO()
    if not existing_yaml:
        output.write('# devices.yaml draft generated by NFA Inventory from the IPAM design.\n')
    writer = YAML()
    writer.default_flow_style = False
    writer.dump(config, output)
    yaml_text = output.getvalue()

    diff = _devices_diff(existing_devices, entries)
    renamed.sort(key=lambda item: item["hostname"].lower())
    return {"yaml": yaml_text, "diff": diff, "skipped": skipped,
            "roles": {"devices": len(entries), "from_inventory": from_inventory, "renamed": renamed}}


def _ip_sort_key(ip):
    try:
        address = ipaddress.ip_address(ip)
        return (0, address.version, int(address), getattr(address, 'scope_id', '') or '')
    except ValueError:
        return (1, 0, 0, ip)


def _devices_diff(existing, generated):
    """added/removed/changed keyed by hostname (case-insensitive)."""
    def index(items):
        out = {}
        for item in items:
            host = str(item.get("hostname") or "").strip()
            if host:
                out[_host_key(host)] = {
                    "ip": str(item.get("ip") or ""),
                    "hostname": host,
                    "role": str(item.get("role") or "").lstrip("@"),
                }
        return out

    old = index(existing)
    new = index(generated)
    added, removed, changed = [], [], []
    for key, item in new.items():
        if key not in old:
            added.append(item)
        elif old[key]["ip"] != item["ip"] or old[key]["role"] != item["role"]:
            changed.append({"hostname": item["hostname"], "from": old[key], "to": item})
    for key, item in old.items():
        if key not in new:
            removed.append(item)
    added.sort(key=lambda i: i["hostname"].lower())
    removed.sort(key=lambda i: i["hostname"].lower())
    changed.sort(key=lambda i: i["hostname"].lower())
    return {"added": added, "removed": removed, "changed": changed}


# ---------------------------------------------------------------------------
# 3. IPAM/P2P design -> topology_config.yaml
# ---------------------------------------------------------------------------

# Role -> (layer, icon) for the generated device_categories draft. Layer numbers
# follow the shipped topology_config.yaml example (firewall top, core bottom).
_ROLE_TOPO = {
    "firewall": (1, "firewall"),
    "border": (2, "switch"),
    "spine": (3, "switch"),
    "leaf": (4, "switch"),
    "access": (7, "switch"),
    "core": (6, "switch"),
}
_TOPO_ORDER = ("firewall", "border", "spine", "leaf", "core", "access")


def _family_pattern(hostnames, role):
    """Anchored hostname-family regex for one role group.

    'tan-spine-01..04' -> '^tan-spine', in lower case. Falls back to the
    sanitized role text when the hostnames share no usable prefix.
    """
    names = sorted({str(h).strip() for h in hostnames if str(h).strip()})
    if names:
        prefix = names[0]
        for name in names[1:]:
            while prefix and not name.lower().startswith(prefix.lower()):
                prefix = prefix[:-1]
        # Trim dangling numbering ('tan-spine-0' / 'oob-tor-1-' -> family name).
        prefix = re.sub(r"[\d_-]+$", "", prefix)
        if len(prefix) >= 3:
            # Escape only real regex metacharacters: re.escape would emit
            # '\-' which is an invalid escape inside YAML double quotes.
            # generate_topology.py matches a pattern against the name in lower case.
            return "^" + re.sub(r"([.^$*+?{}\[\]|()\\])", r"\\\1", prefix.lower())
    fallback = re.sub(r"[^A-Za-z0-9_-]+", "-", str(role or "").strip()).strip("-")
    return fallback.lower().replace("_", "-") or "switch"


_OOB_PLANE_RE = re.compile(r"oob|mgmt|ipmi")
# What a role or a hostname says about the row of a family, top row first.
# "fw" and "tor" count as words only: a storage-leaf is no ToR.
_NAME_TIERS = (
    ("firewall", re.compile(r"(?<![a-z])fw(?![a-z])|firewall")),
    ("edge", re.compile(r"border|brdr|edge|\bbdr\b")),
    ("super", re.compile(r"core|sspine|super")),
    ("spine", re.compile(r"spine|\bsp\b")),
    ("leaf", re.compile(r"leaf|\blf\b")),
    ("tor", re.compile(r"(?<![a-z])tor(?![a-z])|access")),
)
_NAME_TIER_ROW = dict((name, row) for row, (name, _) in enumerate(_NAME_TIERS))
# A host family this large gets a stagger rule: one row of it is too wide to read.
_STAGGER_FROM = 17


def _name_tier(role, sample_host):
    text = ("%s %s" % (role or "", sample_host or "")).lower()
    for name, pattern in _NAME_TIERS:
        if pattern.search(text):
            return name
    return ""


def _family_icon(role, sample_host):
    tier = _name_tier(role, sample_host)
    return "firewall" if tier == "firewall" else "router" if tier == "edge" else "switch"


def _shared_words(names):
    """What a set of hostnames starts with, in whole words: 'ew-p1' of
    ew-p1-spine-01 and ew-p1-leaf-03. Without one, the first word most of
    them (60%) start with; '' when there is none."""
    words = [re.split(r"[-_]", str(name).lower()) for name in names]
    if not words:
        return ""
    lead = []
    for index, word in enumerate(words[0][:-1]):
        if not all(index < len(other) - 1 and other[index] == word for other in words):
            break
        lead.append(word)
    while lead and lead[-1].isdigit():
        lead.pop()
    if lead:
        return "-".join(lead)
    first = {}
    for parts in words:
        if len(parts) > 1:
            first[parts[0]] = first.get(parts[0], 0) + 1
    best = sorted(first.items(), key=lambda item: (-item[1], item[0]))[:1]
    return best[0][0] if best and best[0][1] >= 0.6 * len(words) else ""


def _regex_text(text):
    """text as a regular expression that matches it, with only real
    metacharacters escaped (re.escape also escapes '-')."""
    return re.sub(r"([.^$*+?{}\[\]|()\\])", r"\\\1", text)


def _listed(hosts):
    """Patterns that name hosts one by one, each with the hosts it names:
    [(pattern, hosts)]. Setup takes a pattern of up to 512 characters."""
    parts = [[]]
    for host in hosts:
        if parts[-1] and len("|".join(_regex_text(other) for other in parts[-1] + [host])) > 480:
            parts.append([])
        parts[-1].append(host)
    return [("^(?:%s)$" % "|".join(_regex_text(host) for host in part), part) for part in parts]


def _own_pattern(hosts, role, foreign):
    """The pattern of one family: the anchored prefix its hostnames share.

    Where that prefix misses a device of the family or takes one of another
    family (rack1-leaf-01 and rack1-spine-01 share 'rack'), the word all its
    names hold that takes the fewest others is the pattern ('leaf').
    """
    names = [host.lower() for host in hosts]
    pattern = _family_pattern(hosts, role)

    def taken(candidate):
        return sum(1 for name in foreign if re.search(candidate, name))

    def whole(candidate):
        return all(re.search(candidate, name) for name in names)

    if whole(pattern) and not taken(pattern):
        return pattern
    words = None
    for name in names:
        mine = set(re.sub(r"\d+$", "", word) for word in re.split(r"[-_.]", name))
        words = mine if words is None else words & mine
    best = sorted((taken(_regex_text(word)), -len(word), word) for word in words or () if len(word) >= 3)
    if best and (not whole(pattern) or best[0][0] < taken(pattern)):
        return _regex_text(best[0][2])
    return pattern


def _network_links(p2p):
    """The links of the P2P design that are cables of the network: a power
    cable is none, topology.dot leaves it out as well."""
    return [link for link in ai_p2p.expected_links(p2p)
            if str((link.get("meta") or {}).get("connection_type") or "").lower() not in _EXCLUDED_CTYPES]


def _cabled_parts(p2p, role_of):
    """The switches the P2P design cables to each other, in parts that share
    no cable: {(role, hostname): part}, the part being its first switch.

    As for the fabrics (_topology_fabrics), a cable between the OOB plane and
    another network joins no two parts, nor does a firewall. A part holds
    switches of two roles or more: a switch that is cabled to no switch of
    another role (its uplinks are not in the design yet) is in no part.
    """
    pairs = set()
    for link in _network_links(p2p) if p2p is not None else ():
        ends = []
        for dev in (link.get("a_dev"), link.get("b_dev")):
            found = [role_of[key] for key in ai_p2p._ordered_device_keys(dev) if key in role_of]
            ends.append(found[0] if found else None)
        if None in ends or any(_name_tier(*end) == "firewall" for end in ends):
            continue
        if len(set(bool(_OOB_PLANE_RE.search(("%s %s" % end).lower())) for end in ends)) == 1:
            pairs.add(tuple(ends))
    part_of = {}
    for group in _linked_groups(list(dict.fromkeys(role_of.values())), pairs):
        if len(set(role for role, _ in group)) > 1:
            part_of.update((switch, group[0]) for switch in group)
    return part_of


def _topology_families(ipam, p2p=None, device_aliases=None):
    """The switch families of the IPAM fabric sheet, one per hostname pattern.

    The switches of one role are one family. Where the P2P design cables
    them in parts that share no cable (the spines of two fabrics, see
    _cabled_parts) and their names tell the parts apart, every part is a
    family of its own. The pattern of a family is for the names topology.dot
    has ("live"): those of `device_aliases`, where a switch has one.

    Returns (families, member): the families in the order of the design, and
    the family of every device key (hostname and design label).
    """
    device_aliases = device_aliases or {}
    by_role, role_of, live = {}, {}, {}
    for record in (ipam.get("fabric") if isinstance(ipam, dict) else []) or []:
        hostname = str(record.get("hostname") or record.get("device") or "").strip()
        role = _switch_role(record.get("role"), hostname)
        if not role or not hostname:
            continue
        by_role.setdefault(role, []).append(hostname)
        labels = (hostname.lower(), str(record.get("device") or "").strip().lower())
        live[hostname] = next((device_aliases[name] for name in labels if device_aliases.get(name)), hostname)
        for name in (record.get("hostname"), record.get("device")):
            for key in ai_p2p._device_keys(name):
                if key:
                    role_of.setdefault(key, (role, hostname))
    part_of = _cabled_parts(p2p, role_of)
    split = []  # (role, part, hostnames): the part is None for a role in one piece
    for role, hosts in by_role.items():
        parts = {}
        for host in hosts:
            if (role, host) in part_of:
                parts.setdefault(part_of[(role, host)], []).append(host)
        prefix = dict((part, _family_pattern(names, role)) for part, names in parts.items())
        # The names have to tell the parts apart as well (fe-spine, be-spine):
        # leaf-07 and leaf-08, whose uplinks the design does not hold yet, stay
        # leaves of the fabric of leaf-01.
        if len(parts) < 2 or not all(
                prefix[part].startswith("^") and not any(
                    re.search(prefix[part], host.lower()) for other in parts if other != part for host in parts[other])
                for part in parts):
            split.append((role, None, hosts))
            continue
        pieces = dict((part, []) for part in list(parts) + [None])
        for host in hosts:
            # In no part: with the first that has its name, else with those left over.
            part = part_of.get((role, host)) or next(
                (part for part in parts if re.search(prefix[part], host.lower())), None)
            pieces[part].append(host)
        split += [(role, part, names) for part, names in pieces.items() if names]
    families, by_pattern, of_switch = [], {}, {}
    for role, part, hosts in split:
        pattern = _own_pattern([live[host] for host in hosts], role,
                               [live[host].lower() for other, at, names in split
                                if (other, at) != (role, part) for host in names])
        family = by_pattern.get((pattern, part))
        if family is None:
            family = by_pattern[(pattern, part)] = {
                "id": len(families), "roles": [], "hosts": [], "live": [], "pattern": pattern,
                "tier": _name_tier(role, hosts[0]), "icon": _family_icon(role, hosts[0]),
                "oob": bool(_OOB_PLANE_RE.search(("%s %s" % (role, hosts[0])).lower())),
                # ew-p1-spine and ew-p2-spine: the same family of two planes
                "twin": re.sub(r"\d+", "", pattern.lower()),
            }
            families.append(family)
        family["roles"].append(role)
        family["hosts"] += hosts
        family["live"] += [live[host] for host in hosts]
        of_switch.update(((role, host), family) for host in hosts)
    return families, dict((key, of_switch[switch]) for key, switch in role_of.items())


def _topology_links(p2p, member, device_aliases=None):
    """The cables of the P2P design, counted by family.

    between[(a, b)]: cables between two switch families (both directions).
    hosts[a]: cables from switch family a to devices that are no switch.
    endpoints[word]: the devices that are no switch, by the first word of
    their name (with the code of a site before it: "mx-gpu" of mx-gpu-001),
    each with its cables to the switch families. A device has
    the name topology.dot gives it: that of `device_aliases`, where it has one.
    """
    between, hosts, endpoints = {}, {}, {}
    if p2p is None:
        return between, hosts, endpoints
    for link in _network_links(p2p):
        ends = []
        for dev in (link.get("a_dev"), link.get("b_dev")):
            dev = str(dev or "").strip()
            found = [member[key] for key in ai_p2p._ordered_device_keys(dev) if key in member]
            ends.append((dev, found[0]["id"] if found else None))
        (a_dev, a), (b_dev, b) = ends
        if a is not None and b is not None:
            if a != b:
                between[(a, b)] = between.get((a, b), 0) + 1
                between[(b, a)] = between.get((b, a), 0) + 1
            continue
        if a is None and b is None:
            continue
        dev, family = (b_dev, a) if b is None else (a_dev, b)
        # A switch the IPAM design does not list is no endpoint of the fabric.
        if not dev or _map_switch_role("", dev) is not None:
            continue
        hosts[family] = hosts.get(family, 0) + 1
        dev = (device_aliases or {}).get(dev.lower(), dev)
        # Whitespace names can never appear in topology.dot/LLDP, so a rule
        # for them would be dead weight in the config.
        if _WS_RE.search(dev):
            continue
        word = re.match(r"(?:[^-_]{1,2}[-_])*[^-_]{3,}", dev.lower())
        if word:
            word = word.group()
            cables = endpoints.setdefault(word, {}).setdefault(dev, {})
            cables[family] = cables.get(family, 0) + 1
    return between, hosts, endpoints


def _linked_groups(ids, between):
    """The ids in groups that are cabled to each other, in the order of ids."""
    group = dict((item, item) for item in ids)

    def root(item):
        while group[item] != item:
            group[item] = group[group[item]]
            item = group[item]
        return item

    for a, b in between:
        if a in group and b in group and root(a) != root(b):
            low, high = sorted((root(a), root(b)))
            group[high] = low
    out = {}
    for item in ids:
        out.setdefault(root(item), []).append(item)
    return list(out.values())


def _topology_fabrics(families, between):
    """Which families are drawn as one fabric: [{"families": [id], "pods": [[id]]}].

    The OOB plane is one fabric. The other families are a fabric with those
    they are cabled to; a firewall joins a fabric and never joins two.
    Groups that hold the same families but for a number (ew-p1-*, ew-p2-*)
    are the planes or pods of one fabric. Without cabling every family of a
    plane is in one fabric.
    """
    by_id = dict((family["id"], family) for family in families)

    def size(fabric):
        return sum(len(by_id[item]["hosts"]) for item in fabric["families"])

    fabrics = []
    for plane in (True, False):
        mine = [family["id"] for family in families if family["oob"] is plane]
        if not mine:
            continue
        plain = set(item for item in mine if by_id[item]["tier"] != "firewall")
        cabled = [item for item in mine
                  if item in plain and any(a == item and b in plain for a, b in between)]
        by_shape = {}
        for group in _linked_groups(cabled, between):
            shape = tuple(sorted(by_id[item]["twin"] for item in group))
            by_shape.setdefault(shape, []).append(group)
        found = []
        for shape, same in by_shape.items():
            if len(same) > 1 and len(set(shape)) == len(shape):
                found.append({"families": [item for group in same for item in group], "pods": same})
            else:
                found += [{"families": group, "pods": []} for group in same]
        if plane or not found:
            # The OOB plane, or nothing to tell fabrics apart by: one fabric.
            found = [{"families": [item for fabric in found for item in fabric["families"]],
                      "pods": [pod for fabric in found for pod in fabric["pods"]]}]
        for item in mine:
            if any(item in fabric["families"] for fabric in found):
                continue
            cables = [sum(count for (a, b), count in between.items() if a == item and b in fabric["families"])
                      for fabric in found]
            if max(cables):
                home = found[cables.index(max(cables))]
            else:
                edged = [fabric for fabric in found
                         if any(by_id[other]["tier"] == "edge" for other in fabric["families"])]
                home = max(edged if by_id[item]["tier"] == "firewall" and edged else found, key=size)
            home["families"].append(item)
        fabrics += found
    return fabrics


def _fabric_rows(fabric, by_id, between, hosts):
    """The families of one fabric in rows, the top row first.

    The cabling decides: the families that serve the endpoints are the bottom
    row, and every other family is as many rows above as it is cables away.
    Names decide only where the cabling does not: which row is the bottom one
    when the design lists no endpoint, that a leaf or ToR is no top row, and
    the rows of a fabric without cabling.
    """
    pod_of = dict((item, index) for index, pod in enumerate(fabric["pods"]) for item in pod)
    node_of = dict((item, by_id[item]["twin"] if item in pod_of else item) for item in fabric["families"])
    members = {}
    for item in fabric["families"]:
        members.setdefault(node_of[item], []).append(item)
    tier = dict((node, by_id[items[0]]["tier"]) for node, items in members.items())
    adj = dict((node, {}) for node in members)
    cables = dict((node, 0) for node in members)
    to_hosts = dict((node, sum(hosts.get(item, 0) for item in items)) for node, items in members.items())
    for (a, b), count in between.items():
        if a in node_of:
            cables[node_of[a]] += count
            if b in node_of and node_of[a] != node_of[b]:
                adj[node_of[a]][node_of[b]] = adj[node_of[a]].get(node_of[b], 0) + count
    switches = [node for node in members if tier[node] != "firewall"]
    linked = [node for node in switches if any(tier[other] != "firewall" for other in adj[node])]
    level = {}
    if linked:
        bottoms = []
        # Once for every part of the fabric that is cabled to no other part.
        while len(level) < len(linked):
            left = [node for node in linked if node not in level]
            bottom = [node for node in left
                      if to_hosts[node] and to_hosts[node] >= 0.3 * (cables[node] + to_hosts[node])]
            if not bottom:
                named = [node for node in left if tier[node]]
                if named:
                    lowest = max(_NAME_TIER_ROW[tier[node]] for node in named)
                    bottom = [node for node in named if _NAME_TIER_ROW[tier[node]] == lowest]
                else:
                    degree = dict(
                        (node, sum(adj[node].values()) / float(sum(len(by_id[item]["hosts"]) for item in members[node])))
                        for node in left)
                    bottom = [node for node in left if degree[node] <= min(degree.values())]
            for node in bottom:
                level[node] = 0
            bottoms += bottom
            queue = list(bottom)
            for node in queue:
                for other in adj[node]:
                    if other in linked and other not in level:
                        level[other] = level[node] + 1
                        queue.append(other)
        # A leaf or ToR with nothing above it hangs off its neighbours.
        for node in linked:
            near = [level[other] for other in adj[node] if other in level]
            if node not in bottoms and tier[node] in ("leaf", "tor") and near and max(near) < level[node]:
                level[node] = max(0, min(near) - 1)
        top, low = max(level.values()), min(level.values())
        for node in switches:
            if node in level:
                continue
            # No cable in this fabric: beside the family of the same kind,
            # else above the nearest kind below it, else below them all. A
            # name that says nothing joins the bottom row.
            same = [level[other] for other in linked if tier[other] == tier[node]]
            below = [level[other] for other in linked
                     if tier[node] and tier[other] and _NAME_TIER_ROW[tier[other]] > _NAME_TIER_ROW[tier[node]]]
            level[node] = (same[0] if tier[node] and same else max(below) + 0.5 if below
                           else low - 1 if tier[node] else low)
        for node in members:
            if tier[node] != "firewall":
                continue
            near = [(level[other], tier[other]) for other in adj[node] if other in level]
            # On top when it is cabled to the top of the fabric; one that
            # hangs off the leaves is an endpoint below them.
            if not near or any(at >= top or kind == "edge" for at, kind in near):
                level[node] = top + 1
            else:
                level[node] = min(at for at, kind in near) - 1
    else:
        for node in members:
            level[node] = -_NAME_TIER_ROW.get(tier[node], len(_NAME_TIERS))
    rows = []
    for at in sorted(set(level.values()), reverse=True):
        row = [item for node in members if level[node] == at for item in members[node]]
        rows.append(sorted(row, key=lambda item: (pod_of.get(item, -1), by_id[item]["pattern"])))
    return rows


_TOPO_HEADER = """# topology_config.yaml draft generated by NFA Inventory from the IPAM and P2P design.
# Review layers/icons before applying.
#
# Topology Generation Mode:
# - minimal: uses generate_topology.py (faster, basic topology)
# - full:    uses generate_topology_full.py (comprehensive, detailed topology)

topology: minimal  # [full] or [minimal]

# Pattern matching supports REGEX against the device hostname:
#   - "spine"           matches any device containing "spine"
#   - "^spine-"         matches devices starting with "spine-"
#   - "leaf-[0-9]+$"    matches devices ending with "leaf-" + numbers
#   - "border|edge"     matches devices containing "border" OR "edge"
# The first matching pattern wins.
#
# Layer: lower number = higher in the diagram. Each fabric has a range of its
# own (1-9, 11-19, ...): Topology v2 draws layers that sit far apart as
# separate fabrics. The planes or pods of one fabric share their layers.
#
# Group (Topology v2 only): the fabric a category is drawn in and, after a
# slash, the pod inside it. Remove it to let the links decide.
#
# Icons: switch, router, firewall [EndPoint], server [EndPoint],
#        host [EndPoint], unknown [EndPoint]
"""


def ipam_to_topology_config_yaml(ipam, p2p=None, device_aliases=None):
    """Draft a topology_config.yaml from the design's own device families.

    Every switch role in the IPAM fabric sheet becomes a device_categories
    entry whose pattern is the anchored common hostname prefix of that family
    ('^tan-spine'). The cabling of the P2P design says which families are one
    fabric and in which row each sits (see _topology_fabrics, _fabric_rows);
    each fabric gets a layer range of its own, the OOB plane first, and the
    planes of a fabric share their layers. The endpoints of the P2P design
    (servers, DGX trays) get a category in the row below the fabric most of
    their cables go to, each device by its own cables; a family too large
    for one row becomes a stagger special_rule when its names carry a usable
    row number.

    device_aliases ({lower(designLabel): liveName}, as for p2p_to_topology_dot)
    gives the names topology.dot has: the patterns are written for those.
    """
    families, member = _topology_families(ipam, p2p, device_aliases)
    between, hosts, endpoints = _topology_links(p2p, member, device_aliases)
    by_id = dict((family["id"], family) for family in families)
    lines = [_TOPO_HEADER, "device_categories:", ""]
    if not families:
        # Nothing recognized: still emit a valid, minimal skeleton.
        for layer, pattern in ((1, "spine"), (3, "leaf")):
            lines += ['  - pattern: "%s"' % pattern,
                      "    layer: %d" % layer, '    icon: "switch"', ""]
        lines += ["# Default category for unmatched devices",
                  "default:", "  layer: 7", '  icon: "host"']
        return "\n".join(lines) + "\n"

    fabrics = _topology_fabrics(families, between)
    for fabric in fabrics:
        fabric["rows"] = _fabric_rows(fabric, by_id, between, hosts)
        fabric["label"] = _shared_words([host for item in fabric["families"] for host in by_id[item]["hosts"]])
        fabric["oob"] = by_id[fabric["families"][0]]["oob"]
        fabric["edge"] = any(by_id[item]["tier"] in ("firewall", "edge") for item in fabric["families"])
        fabric["endpoints"] = []
    # The OOB plane first, then the fabric with the way out, then the tallest.
    fabrics.sort(key=lambda fabric: (not fabric["oob"], not fabric["edge"], -len(fabric["rows"]),
                                     fabric["label"]))
    fabric_of = dict((item, fabric) for fabric in fabrics for item in fabric["families"])
    switch_names = [host.lower() for family in families for host in family["live"]]
    stagger = []
    # Every device by its own cables: server-fe-01 is no server of the back
    # end because server-be-01 is.
    homes_of = {}
    for word, devices in sorted(endpoints.items()):
        homes = homes_of[word] = {}
        for dev, to in devices.items():
            cables = {}
            for item, count in to.items():
                home = fabrics.index(fabric_of[item])
                cables[home] = cables.get(home, 0) + count
            # One cable of data and one of the BMC: the server belongs to the first.
            homes.setdefault(min(cables, key=lambda index: (-cables[index], fabrics[index]["oob"], index)), []).append(dev)
    # Where a word sits below two fabrics, the categories bring their names
    # along: further down, they put the more specific pattern first.
    apart = any(len(homes) > 1 for homes in homes_of.values())
    for word, homes in homes_of.items():
        plain = {}
        for index in sorted(homes):
            home, names = fabrics[index], sorted(homes[index])
            elsewhere = [name.lower() for other in homes if other != index for name in homes[other]]
            rule = None
            if len(names) >= _STAGGER_FROM:
                two_num = re.compile(r"^%s-\d+-(\d+)" % re.escape(word), re.IGNORECASE)
                one_num = re.compile(r"^%s-(\d+)" % re.escape(word), re.IGNORECASE)
                for candidate in (two_num, one_num):
                    if sum(1 for name in names if candidate.match(name)) >= 0.8 * len(names):
                        rule = candidate.pattern
                        break
            # A special rule is read before every category: its pattern must
            # not take a switch (storage-leaf-01 for the hosts storage-*),
            # nor a device of the word that sits below another fabric.
            pattern = "^" + re.escape(word)
            if rule and any(re.search(pattern, name) for name in switch_names + elsewhere):
                pattern = rule.replace("(", "").replace(")", "")
            if rule and not any(re.search(pattern, name) for name in switch_names + elsewhere):
                stagger.append((home, pattern, rule))
            elif rule and elsewhere:
                # No pattern tells them from the others of the word: by name.
                lowered = sorted(set(name.lower() for name in names))
                stagger += [(home, listed, rule) for listed, _ in _listed(lowered)]
            else:
                plain[index] = names
        # A category for every fabric the devices of the word sit below: the
        # prefix their names share (^server-fe). Where that takes a device
        # below another fabric, the fewer are listed by name.
        shared = {}
        for index, names in plain.items():
            found = _family_pattern(names, word)
            shared[index] = found if found.startswith("^" + word) else "^" + re.escape(word)
        while plain:
            free = [index for index in sorted(plain)
                    if not any(re.search(shared[index], name.lower())
                               for other in plain if other != index for name in plain[other])]
            index = free[0] if free else min(plain, key=lambda index: (len(plain[index]), index))
            names = plain.pop(index)
            lowered = sorted(set(name.lower() for name in names))
            for pattern, part in [(shared[index], lowered)] if free else _listed(lowered):
                if not any(family["pattern"] == pattern for family in families):
                    fabrics[index]["endpoints"].append((word, pattern, len(names), part if apart else []))

    layer = 1
    categories = []  # (comment, pattern, layer, icon, group, hostnames)
    for fabric in fabrics:
        pod_of = dict((item, _shared_words([host for other in pod for host in by_id[other]["hosts"]]))
                      for pod in fabric["pods"] for item in pod)
        if len(set(pod_of.values())) < len(fabric["pods"]) or not all(pod_of.values()):
            pod_of = dict((item, "pod %d" % (index + 1))
                          for index, pod in enumerate(fabric["pods"]) for item in pod)
        fabric["first"] = layer
        for row in fabric["rows"]:
            for item in row:
                family = by_id[item]
                group = fabric["label"]
                if group and pod_of.get(item):
                    group += "/" + pod_of[item]
                comment = "%s (%d device%s)" % (", ".join(family["roles"]), len(family["hosts"]),
                                                "" if len(family["hosts"]) == 1 else "s")
                categories.append((comment, family["pattern"], layer, family["icon"], group,
                                   [host.lower() for host in family["live"]]))
            layer += 1
        fabric["below"] = layer
        if fabric["endpoints"] or any(home is fabric for home, _, _ in stagger):
            for word, pattern, count, names in fabric["endpoints"]:
                comment = "%s (%d endpoint%s of the P2P design)" % (word, count, "" if count == 1 else "s")
                categories.append((comment, pattern, layer, "server", fabric["label"], names))
            layer += 1
        fabric["last"] = layer - 1
        # The next fabric starts a range of its own, five layers away or more.
        layer = 10 * ((layer + 12) // 10) + 1
    # A pattern that also matches the devices of a later family would take
    # them (the first match wins): the later, more specific one goes first.
    index = 0
    while index < len(categories):
        taker = next((at for at in range(index)
                      if any(re.search(categories[at][1], host) for host in categories[index][5])), None)
        if taker is not None:
            categories.insert(taker, categories.pop(index))
        index += 1
    # What is left: a family some of whose devices another pattern still
    # takes, or whose pattern misses them, is listed by name, first.
    named = []
    for entry in categories:
        if any(next((other for other in categories if re.search(other[1], host)), None) is not entry
               for host in entry[5]):
            named.append(entry)
    for entry in named:
        categories.remove(entry)
        for pattern, _ in reversed(_listed(entry[5])):
            categories.insert(0, (entry[0], pattern) + entry[2:])
    shown = None
    for comment, pattern, at, icon, group, _ in categories:
        fabric = next(fabric for fabric in fabrics if fabric["first"] <= at <= fabric["last"])
        if fabric is not shown:
            shown = fabric
            lines += ["  # ---- %s: layers %d-%d ----" % (
                fabric["label"] or ("OOB" if fabric["oob"] else "fabric"), fabric["first"], fabric["last"]), ""]
        lines += ["  # " + comment,
                  # Double-escape: a single '\.' is an invalid escape inside a
                  # YAML double-quoted scalar (yaml.safe_load rejects the file).
                  '  - pattern: "%s"' % pattern.replace("\\", "\\\\"),
                  "    layer: %d" % at,
                  '    icon: "%s"' % icon]
        if group:
            lines += ['    group: "%s"' % group.replace("\\", "\\\\").replace('"', '\\"')]
        lines += [""]

    if stagger:
        lines += ["# Host rows (staggered bricks in the visualization)",
                  "special_rules:"]
        for home, pattern, number_regex in stagger:
            lines += ['  - pattern: "%s"' % pattern.replace("\\", "\\\\"),
                      '    type: "stagger"',
                      '    number_regex: "%s"' % number_regex.replace("\\", "\\\\"),
                      "    layer: %d" % home["below"],
                      '    icon: "server"',
                      ""]

    lines += ["# Default category for unmatched devices",
              "default:",
              "  layer: %d" % (10 * ((fabrics[-1]["last"] + 13) // 10)),
              '  icon: "host"']
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _load_p2p(path):
    return ai_p2p.load_connections(path)


def _load_ipam(path):
    text = Path(path).read_text(encoding="utf-8")
    stripped = text.strip()
    if stripped.startswith("{"):
        return json.loads(stripped)
    return ai_ipam.parse_workbook(path)


def main(argv):
    if len(argv) < 3:
        print("usage: python3 ai_generate.py <topology-dot|devices|topology-config|"
              "validate-p2p> <input> [extra]", file=sys.stderr)
        return 2
    mode, inp = argv[1], argv[2]
    extra = argv[3] if len(argv) > 3 else None
    if mode == "topology-dot":
        sys.stdout.write(p2p_to_topology_dot(_load_p2p(inp)))
    elif mode == "validate-p2p":
        json.dump(validate_p2p(_load_p2p(inp)), sys.stdout, indent=2)
        print()
    elif mode == "devices":
        existing = Path(extra).read_text(encoding="utf-8") if extra else None
        result = ipam_to_devices_yaml(_load_ipam(inp), existing_yaml=existing)
        sys.stdout.write(result["yaml"])
        print("\n# ---- diff ----", file=sys.stderr)
        json.dump(result["diff"], sys.stderr, indent=2)
    elif mode == "topology-config":
        p2p = _load_p2p(extra) if extra else None
        sys.stdout.write(ipam_to_topology_config_yaml(_load_ipam(inp), p2p=p2p))
    else:
        print("unknown mode: %s" % mode, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
