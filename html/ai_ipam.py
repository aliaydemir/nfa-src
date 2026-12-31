#!/usr/bin/env python3
"""IPAM (IP-Allocation / logical design) workbook parser for NFA Ask-AI.

Parses real-world IP allocation/assignment workbooks (.xlsx/.xlsm) into a
canonical JSON shape so the Inventory page and Ask-AI can answer addressing
questions and diff design vs live state (devices.yaml, BGP loopbacks/ASNs).

The xlsx reader is reused from ai_p2p (same directory); this module only adds
IPAM-specific header sniffing. Data tabs are detected by header sniffing,
never by sheet names, so Change Log / Topology / README style tabs fail the
sniff naturally and land in skipped_sheets.

Recognized schema families (field-verified against real workbooks):
  - Assignment blocks: DEVICE/HOSTNAME/INTERFACE/IP ADDRESS/MASK/GATEWAY/VLAN
    header clusters, possibly repeated side-by-side across the column axis of
    one sheet (each block is parsed independently) -> hosts
  - Subnet catalogs: VRF/VLAN/Network/GW/Purpose, Name+Subnet, or
    Subnet-CIDR/VLAN/VRF/Gateway/Purpose rows; several mini-tables may stack
    vertically inside one sheet -> subnets
  - Fabric inventory: Device/Hostname/Role/Management IP/Loopback IP/ASN
    tables -> fabric (ASN scientific-notation artifacts are normalized)
  - Wide host tables: hostname plus many IP columns (Rail0..N, bmc_ip/bmc_net
    pairs, '<role> IP') -> hosts
  - L3 links: Source/Interface/IP <-> Destination/Interface/IP intent rows,
    including border eBGP variants (Local IP / Peer IP) -> l3_links

Top-level:
    {format, source_file, generated_at, total_records,
     subnets: [{name, prefix, gateway?, vrf?, vlan?, type?, sheet}],
     hosts: [{hostname, assignments: [{role_or_interface, ip,
                                       prefixlen_or_mask?, gateway?, vlan?,
                                       vrf?}], sheet}],
     fabric: [{hostname, role?, mgmt_ip?, loopback_ip?, asn?, device?, sheet}],
     l3_links: [{a_host, a_if, a_ip, b_host, b_if, b_ip, mask?, sheet}],
     skipped_sheets: [...], warnings: [...]}

IPs are validated with the ipaddress module; invalid values are reported in
warnings, never stored in records. Blank/tbd cells are tolerated (counted in
warnings, excluded from truth outputs).

CLI: python3 ai_ipam.py <file.xlsx|file.xlsm> [--summary]
"""

from __future__ import annotations

import ipaddress
import json
import re
import sys
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ai_p2p import iter_workbook_sheets, read_workbook, _clean_value  # noqa: E402,F401

CANONICAL_FORMAT = "ipam"

MAX_WARNING_EXAMPLES = 3

_PLACEHOLDERS = {
    "", "tbd", "tba", "n/a", "na", "none", "null", "-", "--", "?", "x", "xx",
    "l2-only", "l2 only", "l2only",
    "#n/a", "#ref!", "#name?", "#value!",  # a formula of Excel that failed
}


def _squash(value):
    """Header text lowered with everything non-alphanumeric removed."""
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _is_placeholder(text):
    return str(text or "").strip().lower() in _PLACEHOLDERS


# ---------------------------------------------------------------------------
# IP / mask / ASN normalization
# ---------------------------------------------------------------------------

def _parse_ip(value):
    """-> (ip, prefixlen_or_None, status); status is 'ok'|'blank'|'invalid'.

    Accepts bare addresses and CIDR-suffixed cells ('192.0.2.0/31').
    """
    text = _clean_value(value)
    if _is_placeholder(text):
        return "", None, "blank"
    core, prefixlen = text, None
    if "/" in text:
        core, _, suffix = text.partition("/")
        core, suffix = core.strip(), suffix.strip()
        if not suffix.isdigit():
            return "", None, "invalid"
        prefixlen = int(suffix)
    try:
        ip = ipaddress.ip_address(core)
    except ValueError:
        return "", None, "invalid"
    if prefixlen is not None and prefixlen > ip.max_prefixlen:
        return "", None, "invalid"
    return str(ip), prefixlen, "ok"


def _addresses(value):
    """The addresses of a cell that holds several (a line or a comma each), else the cell as it is."""
    parts = re.split(r"[\s,;]+", _clean_value(value))
    return parts if len(parts) > 1 and all(_parse_ip(part)[2] == "ok" for part in parts) else [value]


def _parse_prefix(value):
    """-> (network_cidr, status); status is 'ok'|'blank'|'invalid'."""
    text = _clean_value(value)
    if _is_placeholder(text):
        return "", "blank"
    if "/" not in text:
        return "", "invalid"
    try:
        net = ipaddress.ip_network(text, strict=False)
    except ValueError:
        return "", "invalid"
    return str(net), "ok"


def _norm_mask(value):
    """'/23' -> '23'; dotted masks and bare numbers pass through cleaned."""
    text = _clean_value(value)
    if _is_placeholder(text):
        return ""
    if text.startswith("/"):
        text = text[1:].strip()
    return text


_ASN_RE = re.compile(r"^\d+(?:\.\d+)?(?:[eE]\+?\d+)?$")


def _norm_asn(value):
    """Normalize an ASN cell ('4200000101', '4.200000101E9', '65100.0')."""
    text = re.sub(r"(?i)^asn?[ -]*(?=\d)", "", _clean_value(value))
    if not text or not _ASN_RE.match(text):
        return ""
    high, dot, low = text.partition(".")
    if dot and low.isdigit() and 0 < int(high) < 65536 and int(low) < 65536:
        return str(int(high) * 65536 + int(low))
    try:
        asn = int(float(text))
    except (ValueError, OverflowError):
        return ""
    if not 0 < asn < 2 ** 32:
        return ""
    return str(asn)


# ---------------------------------------------------------------------------
# Header vocabulary
# ---------------------------------------------------------------------------

_HOSTNAME_HEADERS = {
    "hostname", "hostnames", "host", "nvishostname", "nvisvendorhostname",
    "vendorhostname", "devicename", "customerhostname",
}
_DEVICE_HEADERS = {"device", "server", "node"}
_INTERFACE_HEADERS = {"interface", "iface", "interfaces", "port"}
_IP_RE = re.compile(r"^ip(?:address|addr)?$")
_MASK_HEADERS = {"mask", "subnetmask", "netmask"}
_SUBNET_HEADERS = {"subnet", "subnets", "subnetcidr", "cidr", "prefix", "iprange"}


_MGMT_RE = re.compile(r"(?:oob)?(?:management|mgmt0?|oob|eth0)(?:(?:ip)?(?:v4)?(?:address|addr)?(?:eth0)?|ip(?:v4)?(?:address|addr)?mask)")
_GATEWAY_WORDS = ("gateway", "defaultgateway", "defaultgw", "anycastgateway")


def _skip_header(raw):
    """Helper/underscore columns (_pfx, _netint...) are never mapped."""
    return str(raw or "").strip().startswith("_")


def _is_hostname_header(sq):
    return sq in _HOSTNAME_HEADERS


def _is_device_header(sq):
    return sq in _DEVICE_HEADERS


# ---------------------------------------------------------------------------
# Family 1: assignment blocks (side-by-side repeatable)
# ---------------------------------------------------------------------------

def _assign_kind(sq):
    if _is_hostname_header(sq):
        return "hostname"
    if _is_device_header(sq):
        return "device"
    if sq in _INTERFACE_HEADERS:
        return "interface"
    if _IP_RE.match(sq):
        return "ip"
    if sq in _MASK_HEADERS:
        return "mask"
    if sq in _SUBNET_HEADERS:
        return "subnet"
    if sq == "gw" or sq.startswith(_GATEWAY_WORDS):
        return "gateway"
    if sq.startswith("vlan"):
        return "vlan"
    if sq.startswith("vrf"):
        return "vrf"
    return ""


def _map_assignment_blocks(values):
    """Map repeated NODE/INTERFACE/IP header clusters across the column axis.

    Returns a list of column maps, one per block (empty list if the row is
    not an assignment header).
    """
    blocks = []
    cur = None
    for idx, raw in enumerate(values):
        text = str(raw or "").strip()
        if not text or _skip_header(text):
            continue
        kind = _assign_kind(_squash(text))
        if not kind:
            continue
        if kind in ("hostname", "device"):
            if cur is not None and "ip" in cur:
                blocks.append(cur)
                cur = None
            if cur is None:
                cur = {}
            if kind == "hostname" and "hostname" in cur:
                cur.setdefault("hostname2", idx)
            else:
                cur.setdefault(kind, idx)
        elif cur is not None:
            cur.setdefault(kind, idx)
    if cur is not None:
        blocks.append(cur)
    return [
        b for b in blocks
        if ("hostname" in b or "device" in b) and "ip" in b and "interface" in b
    ]


def _cell(values, col_map, key):
    idx = col_map.get(key, -1)
    if idx < 0 or idx >= len(values):
        return ""
    return _clean_value(values[idx])


def _looks_like_header_repeat(name):
    sq = _squash(name)
    return _is_hostname_header(sq) or _is_device_header(sq)


class _SheetStats:
    """Per-sheet blank/invalid accounting -> aggregated warnings."""

    def __init__(self, sheet_name):
        self.sheet_name = sheet_name
        self.blank = self.nameless = 0
        self.invalid = []
        self.asns = []
        self.columns = {}

    def note_invalid(self, raw):
        self.invalid.append(_clean_value(raw))

    def warnings(self, blank_label="row(s) with blank/tbd IP skipped"):
        out = []
        if self.blank:
            out.append("sheet '%s': %d %s" % (self.sheet_name, self.blank, blank_label))
        if self.nameless:
            out.append("sheet '%s': %d row(s) have an IP address and no name beside it; skipped. "
                       "Write the name in every row, or merge its cell over them" % (self.sheet_name, self.nameless))
        if self.asns:
            out.append("sheet '%s': %d AS number(s) not read (e.g. %s)" % (
                self.sheet_name, len(self.asns), ", ".join(repr(v) for v in self.asns[:MAX_WARNING_EXAMPLES])))
        if self.columns:
            out.append("sheet '%s': column(s) with IP addresses that are not read: %s" % (
                self.sheet_name, ", ".join("'%s'" % name for name in list(self.columns)[:8])))
        if self.invalid:
            examples = ", ".join(repr(v) for v in self.invalid[:MAX_WARNING_EXAMPLES])
            out.append(
                "sheet '%s': %d invalid IP/prefix value(s) skipped (e.g. %s)"
                % (self.sheet_name, len(self.invalid), examples)
            )
        return out


def _assignment_from_block(values, block, stats):
    """Build one assignment dict from a data row and a block col map."""
    ip, prefixlen, status = _parse_ip(_cell(values, block, "ip"))
    if status == "blank":
        stats.blank += 1
        return None
    if status == "invalid":
        stats.note_invalid(_cell(values, block, "ip"))
        return None
    assignment = {
        "role_or_interface": _cell(values, block, "interface"),
        "ip": ip,
    }
    mask = _norm_mask(_cell(values, block, "mask"))
    if not mask and prefixlen is not None:
        mask = str(prefixlen)
    if not mask and "subnet" in block:
        prefix, pstatus = _parse_prefix(_cell(values, block, "subnet"))
        if pstatus == "ok":
            mask = prefix.rsplit("/", 1)[1]
    if mask:
        assignment["prefixlen_or_mask"] = mask
    gw, _, gw_status = _parse_ip(_cell(values, block, "gateway"))
    if gw_status == "ok":
        assignment["gateway"] = gw
    for key in ("vlan", "vrf"):
        value = _cell(values, block, key)
        if value and not _is_placeholder(value):
            assignment[key] = value
    return assignment


def _assignment_row(values, blocks, hosts, sheet_name, stats):
    for block in blocks:
        hostname = (_cell(values, block, "hostname") or _cell(values, block, "hostname2")
                    or _cell(values, block, "device"))
        if not hostname or _is_placeholder(hostname) or _looks_like_header_repeat(hostname):
            stats.nameless += _parse_ip(_cell(values, block, "ip"))[2] == "ok"
            continue
        for address in _addresses(_cell(values, block, "ip")):
            row = list(values)
            row[block["ip"]:block["ip"] + 1] = [address]
            assignment = _assignment_from_block(row, block, stats)
            if assignment is None:
                continue
            record = hosts.setdefault(hostname, {
                "hostname": hostname, "assignments": [], "sheet": sheet_name,
            })
            record["assignments"].append(assignment)


# ---------------------------------------------------------------------------
# Family 2: L3 links (source/dest or border-eBGP local/peer intent rows)
# ---------------------------------------------------------------------------

_A_SIDE_PREFIXES = ("source", "src", "local", "border", "near")
_B_SIDE_PREFIXES = ("destination", "dest", "dst", "remote", "peer", "far", "firewall")

_L3_HOST_RE = re.compile(r"^(?:hostname|host|switch|device|node|name|router)$")
_L3_IP_RE = re.compile(r"^ip(?:address|addr)?\d*$")
_L3_IF_RE = re.compile(r"^(?:interface|iface|port|int)$")


def _l3_field(sq):
    """-> ('a'|'b'|'', 'host'|'if'|'ip'|'mask'|'asn'|'vrf'|'') for one header."""
    side = ""
    rest = sq
    stripped = True
    while stripped:
        stripped = False
        for prefix in _A_SIDE_PREFIXES + _B_SIDE_PREFIXES:
            if rest.startswith(prefix) and len(rest) > len(prefix):
                if not side:
                    side = "a" if prefix in _A_SIDE_PREFIXES else "b"
                rest = rest[len(prefix):]
                stripped = True
                break
    if _L3_HOST_RE.match(rest):
        return side, "host"
    if _L3_IF_RE.match(rest):
        return side, "if"
    if _L3_IP_RE.match(rest):
        return side, "ip"
    if rest in _MASK_HEADERS:
        return side, "mask"
    if rest == "asn":
        return side, "asn"
    if rest == "vrf":
        return side, "vrf"
    return side, ""


def _map_l3(values):
    col_map = {}
    for idx, raw in enumerate(values):
        text = str(raw or "").strip()
        if not text or _skip_header(text):
            continue
        side, field = _l3_field(_squash(text))
        if not field:
            continue
        if field in ("mask", "vrf") and not side:
            col_map.setdefault(field, idx)
            continue
        if not side:
            continue
        col_map.setdefault(side + "_" + field, idx)
    if all(k in col_map for k in ("a_host", "a_ip", "b_ip")):
        return col_map
    return {}


def _l3_row(values, col_map, links, sheet_name, stats):
    a_host = _cell(values, col_map, "a_host")
    if not a_host or _is_placeholder(a_host) or _looks_like_header_repeat(a_host):
        return
    a_ip, a_pfx, a_status = _parse_ip(_cell(values, col_map, "a_ip"))
    b_ip, _, b_status = _parse_ip(_cell(values, col_map, "b_ip"))
    if a_status == "invalid" or b_status == "invalid":
        stats.note_invalid(_cell(values, col_map, "a_ip" if a_status == "invalid" else "b_ip"))
        return
    if a_status == "blank" or b_status == "blank":
        stats.blank += 1
        return
    link = {
        "a_host": a_host,
        "a_if": _cell(values, col_map, "a_if"),
        "a_ip": a_ip,
        "b_host": _cell(values, col_map, "b_host"),
        "b_if": _cell(values, col_map, "b_if"),
        "b_ip": b_ip,
        "sheet": sheet_name,
    }
    mask = _norm_mask(_cell(values, col_map, "mask"))
    if not mask and a_pfx is not None:
        mask = str(a_pfx)
    if mask:
        link["mask"] = mask
    for key in ("a_asn", "b_asn"):
        asn = _norm_asn(_cell(values, col_map, key))
        if asn:
            link[key] = asn
    vrf = _cell(values, col_map, "vrf")
    if vrf:
        link["vrf"] = vrf
    links.append(link)


# ---------------------------------------------------------------------------
# Family 3: fabric inventory (Device/Hostname/Role/Mgmt IP/Loopback/ASN)
# ---------------------------------------------------------------------------

def _map_fabric(values):
    col_map = {}
    for idx, raw in enumerate(values):
        text = str(raw or "").strip()
        if not text or _skip_header(text):
            continue
        sq = _squash(text)
        if sq == "customerhostname":
            col_map.setdefault("customer", idx)
        elif _is_hostname_header(sq):
            col_map.setdefault("hostname", idx)
        elif _is_device_header(sq) or sq == "switch":
            col_map.setdefault("device", idx)
        elif sq == "role":
            col_map.setdefault("role", idx)
        elif _MGMT_RE.fullmatch(sq):
            col_map.setdefault("mgmt_ip", idx)
        elif (sq in ("lo", "lo0", "routerid", "loip", "lo0ip", "iploopback")
              or sq.startswith("loopback") or sq.startswith("looback")):
            col_map.setdefault("loopback_ip", idx)
        elif re.fullmatch(r"(?:bgp|local)?as(?:n|number|num|no)?(?:bgp)?", sq):
            col_map.setdefault("asn", idx)
        elif sq == "fabric":
            col_map.setdefault("fabric", idx)
    if "hostname" not in col_map and "device" not in col_map:
        return {}
    if "loopback_ip" in col_map or "asn" in col_map or (
            "mgmt_ip" in col_map and "role" in col_map):
        return col_map
    return {}


def _fabric_row(values, col_map, records, sheet_name, stats):
    hostname = (_cell(values, col_map, "hostname") or _cell(values, col_map, "device")
                or _cell(values, col_map, "customer"))
    if not hostname or _is_placeholder(hostname) or _looks_like_header_repeat(hostname):
        return
    record = {"hostname": hostname, "sheet": sheet_name}
    device = _cell(values, col_map, "device")
    if device and device != hostname:
        record["device"] = device
    role = _cell(values, col_map, "role")
    if role and not _is_placeholder(role):
        record["role"] = role
    fabric = _cell(values, col_map, "fabric")
    if fabric:
        record["fabric"] = fabric
    for key in ("mgmt_ip", "loopback_ip"):
        raw = _cell(values, col_map, key)
        ip, _, status = _parse_ip(raw)
        if status == "ok":
            record[key] = ip
        elif status == "invalid":
            stats.note_invalid(raw)
    asn = _norm_asn(_cell(values, col_map, "asn"))
    if asn:
        record["asn"] = asn
    elif not _is_placeholder(_cell(values, col_map, "asn")):
        stats.asns.append(_cell(values, col_map, "asn"))
    if len(record) > 2:
        records.append(record)


# ---------------------------------------------------------------------------
# Family 4: subnet catalogs (re-sniffed row by row: mini-tables can stack)
# ---------------------------------------------------------------------------

def _map_catalog(values):
    col_map = {}
    for idx, raw in enumerate(values):
        text = str(raw or "").strip()
        if not text or _skip_header(text):
            continue
        sq = _squash(text)
        if sq in _SUBNET_HEADERS:
            col_map.setdefault("subnet", idx)
        elif sq in ("network", "networks"):
            col_map.setdefault("network", idx)
        elif sq in ("name", "networkname", "subnetname"):
            col_map.setdefault("name", idx)
        elif sq in ("purpose", "purposedescription", "usage", "use"):
            col_map.setdefault("purpose", idx)
        elif sq in ("description", "desc"):
            col_map.setdefault("description", idx)
        elif sq == "gw" or sq.endswith("gw") or sq.startswith(_GATEWAY_WORDS):
            col_map.setdefault("gateway", idx)
        elif sq.startswith("vlan"):
            col_map.setdefault("vlan", idx)
        elif sq in ("vrf", "vrfname"):
            col_map.setdefault("vrf", idx)
        elif sq in ("type", "fabric"):
            col_map.setdefault("type", idx)
    if "subnet" not in col_map and "network" not in col_map:
        return {}
    prefix_key = "subnet" if "subnet" in col_map else "network"
    extras = set(col_map) - {prefix_key}
    if not extras:
        return {}
    col_map["_prefix"] = col_map[prefix_key]
    return col_map


def _catalog_name(values, col_map):
    for key in ("name", "network", "purpose", "description"):
        if key == "network" and col_map.get("_prefix") == col_map.get("network"):
            continue  # 'Network' column is the prefix itself, not a name
        value = _cell(values, col_map, key)
        if value and not _is_placeholder(value):
            return value
    return ""


def _catalog_row(values, col_map, records, sheet_name, stats):
    raw = _cell(values, col_map, "_prefix")
    prefix, status = _parse_prefix(raw)
    if status == "blank":
        return
    if status == "invalid":
        stats.note_invalid(raw)
        return
    record = {"name": _catalog_name(values, col_map), "prefix": prefix,
              "sheet": sheet_name}
    gw, _, gw_status = _parse_ip(_cell(values, col_map, "gateway"))
    if gw_status == "ok":
        record["gateway"] = gw
    for key in ("vrf", "vlan", "type"):
        value = _cell(values, col_map, key)
        if value and not _is_placeholder(value):
            record[key] = value
    records.append(record)


# ---------------------------------------------------------------------------
# Family 5: wide host tables (hostname + many IP columns)
# ---------------------------------------------------------------------------

_RAIL_RE = re.compile(r"^rail\d+$")
# Gateway-ish '<stem> ip' columns ('gw ip', 'gateway ip', 'def gw ip', 'mgmt
# gw ip'...) describe the subnet, not a per-host assignment: never map them.
_GATEWAY_STEM_RE = re.compile(r"(?:gw|gateway)$")


def _map_wide_host(values):
    host_col = device_col = host_fallback_col = global_mask = None
    ip_cols = []       # [(idx, header_text, stem)]
    mask_cols = {}     # stem -> idx
    for idx, raw in enumerate(values):
        text = str(raw or "").strip()
        if not text or _skip_header(text):
            continue
        sq = _squash(text)
        if _is_hostname_header(sq):
            if host_col is None:
                host_col = idx
            elif host_fallback_col is None:
                host_fallback_col = idx
        elif _is_device_header(sq):
            if device_col is None:
                device_col = idx
        elif _RAIL_RE.match(sq):
            ip_cols.append((idx, text, sq))
        elif _IP_RE.match(sq):
            ip_cols.append((idx, text, ""))
        elif (sq.endswith("ip") and len(sq) > 2 and "mac" not in sq
              and not _GATEWAY_STEM_RE.search(sq[:-2])):
            ip_cols.append((idx, text, sq[:-2]))
        elif sq in ("cidr", "mask", "subnetmask") and global_mask is None:
            global_mask = idx
        elif sq.endswith("net") and len(sq) > 3:
            mask_cols[sq[:-3]] = idx
        elif sq.endswith("mask") and len(sq) > 4:
            mask_cols[sq[:-4]] = idx
    if host_col is None:
        host_col = device_col
    if host_col is None or not ip_cols:
        return {}
    result = {"host": host_col, "ips": ip_cols, "masks": mask_cols,
              "global_mask": global_mask}
    if host_fallback_col is not None:
        result["host_fallback"] = host_fallback_col
    return result


def _wide_host_row(values, wide_map, hosts, sheet_name, stats):
    host_col = wide_map["host"]
    host_fallback_col = wide_map.get("host_fallback")
    if host_col >= len(values):
        return
    hostname = _clean_value(values[host_col])
    if (not hostname or _is_placeholder(hostname)) and host_fallback_col is not None:
        if host_fallback_col < len(values):
            hostname = _clean_value(values[host_fallback_col])
    if not hostname or _is_placeholder(hostname) or _looks_like_header_repeat(hostname):
        return
    assignments = []
    for idx, header, stem in wide_map["ips"]:
        raw = values[idx] if idx < len(values) else None
        ip, prefixlen, status = _parse_ip(raw)
        if status == "blank":
            continue  # sparse wide tables: empty cells are normal
        if status == "invalid":
            stats.note_invalid(raw)
            continue
        assignment = {"role_or_interface": header, "ip": ip}
        mask = ""
        if stem in wide_map["masks"]:
            mask = _norm_mask(_cell(values, {"m": wide_map["masks"][stem]}, "m"))
        if not mask and prefixlen is not None:
            mask = str(prefixlen)
        if not mask and wide_map["global_mask"] is not None:
            mask = _norm_mask(_cell(values, {"m": wide_map["global_mask"]}, "m"))
        if mask:
            assignment["prefixlen_or_mask"] = mask
        assignments.append(assignment)
    if not assignments:
        return
    record = hosts.setdefault(hostname, {
        "hostname": hostname, "assignments": [], "sheet": sheet_name,
    })
    record["assignments"].extend(assignments)


# ---------------------------------------------------------------------------
# Sheet dispatch + workbook -> canonical dict
# ---------------------------------------------------------------------------

def _table(values):
    """(kind, map) of a header row, None for another row. The loosest sniff comes last."""
    for kind, sniff in (("hosts", _map_assignment_blocks), ("l3_links", _map_l3), ("fabric", _map_fabric),
                        ("subnets", _map_catalog), ("wide_hosts", _map_wide_host)):
        found = sniff(values)
        if found and kind == "subnets":
            heads = [_squash(raw) for raw in values]
            if any(_is_hostname_header(sq) or _is_device_header(sq) for sq in heads) and any(_IP_RE.match(sq) for sq in heads):
                continue        # a host in each row, and the subnet it is in: _parse_sheet reads both
        if found:
            return kind, found
    return None


def _side_by_side(rows):
    """The tables of a sheet that stand beside each other, each with its own columns.

    An empty column parts them, and the header row is a table on both sides of it.
    """
    for at, values in enumerate(rows):
        # A row with an address in it is no header. That spares the 20,000 rows of a long sheet the search.
        if re.search(r"\d\.\d|::", " ".join(str(value) for value in values if value)) or not _table(values):
            continue
        for cut in range(1, len(values) - 1):
            if any(len(row) > cut and _clean_value(row[cut]) for row in rows[at:]):
                continue
            sides = _table(values[:cut]), _table(values[cut + 1:])
            if not all(sides) or sides[0][0] == sides[1][0] == "hosts":
                continue        # blocks of one kind: _map_assignment_blocks reads them, one record per host
            return [[row[:cut] for row in rows]] + _side_by_side([row[cut + 1:] for row in rows])
    return [rows]


def _read_columns(mapping):
    """The columns that a map of _table names."""
    if isinstance(mapping, list):
        return {index for block in mapping for index in block.values()}
    found = set()
    for value in mapping.values():
        found.update([value] if isinstance(value, int) else value.values() if isinstance(value, dict)
                     else [column[0] for column in value] if isinstance(value, list) else [])
    return found


def _parse_sheet(sheet_name, rows):
    """-> ({category: records}, warnings) or (None, None) for non-data tabs.

    Every row is checked against the header sniffers in specificity order
    (assignment blocks, L3 links, fabric inventory, subnet catalog, wide host
    tables); a match switches the active table state, so mini-tables of
    different families stacked vertically inside one sheet (subnet catalogs
    above hostname/ASN tables, wide host tables below a catalog, repeated
    catalog headers, ...) all parse. The wide-host sniff is the loosest, so
    it is tried last.
    """
    stats = _SheetStats(sheet_name)
    hosts = {}
    out = {"subnets": [], "fabric": [], "l3_links": []}
    named = {}      # networks that stand beside the address of a device, each once
    state = None
    for values in rows:
        if not values:
            continue
        table = _table(values)
        if table:
            state, header, known = table, values, _read_columns(table[1])
            networks = _map_catalog(values) if table[0] == "wide_hosts" else {}
            known.update(networks.values())
            continue
        if state is None:
            continue
        category, mapping = state
        for index, raw in enumerate(values):
            text = str(raw or "")
            if index in known or not ("." in text or ":" in text) or text.startswith("255.") or _parse_ip(raw)[2] != "ok":
                continue
            known.add(index)
            name = _clean_value(header[index]) if index < len(header) else ""
            if not _skip_header(name) and not re.search(r"gw|gateway", _squash(name)):  # of its subnet
                stats.columns[name or "without a heading"] = True
        if category == "hosts":
            _assignment_row(values, mapping, hosts, sheet_name, stats)
        elif category == "wide_hosts":
            _wide_host_row(values, mapping, hosts, sheet_name, stats)
            if networks and _parse_prefix(_cell(values, networks, "_prefix"))[1] == "ok":
                found = []
                _catalog_row(values, networks, found, sheet_name, stats)
                for record in found:
                    named.setdefault(tuple(record.items()), record)
        elif category == "l3_links":
            _l3_row(values, mapping, out["l3_links"], sheet_name, stats)
        elif category == "fabric":
            _fabric_row(values, mapping, out["fabric"], sheet_name, stats)
        else:
            _catalog_row(values, mapping, out["subnets"], sheet_name, stats)
    if state is None:
        return None, None
    out["hosts"] = list(hosts.values())
    out["subnets"] += named.values()
    return out, stats.warnings()


def _unread_addresses(rows):
    """The row above the first IP addresses of a sheet that is not read, [] without an address."""
    above = []
    for values in rows:
        texts = [_clean_value(value) for value in values]
        if any(_parse_ip(text)[2] == "ok" for text in texts):
            return [text for text in above or texts if text]
        if any(texts):
            above = texts
    return []


# A name that ends, its number aside, in the word of a switch: dc1-oob-tor-01, sspine2. A server
# can have such a word further in front: core-dns-1, fw-log-01, leaf-collector-01.
# leaf01-r11 has its rack behind the number. A firewall in the list of the management network is
# none of the switches NFA reads.
_SWITCH_NAME_RE = re.compile(r"(?:leaf|spine|(?:^|[-_\d])(?:tor|sw|switch|border|edge|core|agg|sp|lf|bl))(?:(?:[-_]?\d+)*[-_]?[ab]?|(?:[-_]?\d+)+(?:[-_][a-z]{1,2}\d+)+)$")
_SERVICE_NAME_RE = re.compile(r"(?:^|[-_\d])(?:ntp|dns|dhcp|db|sql|app|web|api|log|syslog|mail|smtp|ldap|nfs|k8s|vm|srv|svc|proxy|backup|monitor)(?:$|[-_\d])")


def _named_as_switch(name):
    """Whether the name alone makes a switch of a device that no table of switches has. NFA signs in to what it takes for one."""
    import ai_generate
    short = name.split(".", 1)[0].lower()
    return bool(_SWITCH_NAME_RE.search(short) and not _SERVICE_NAME_RE.search(short)
                and not ai_generate._NONSWITCH_RE.search(short) and ai_generate._map_switch_role("", name))


def _adopt_management(result):
    """Give a switch the management address that a sheet without a Role, a loopback and an AS number has.

    Such a sheet (Hostname, Mgmt IP, Gateway) or a list of interfaces (eth0) is read as a table of hosts.
    """
    import ai_generate
    same = ai_generate.device_identity(result)
    fabric = {}
    for record in result["fabric"]:
        fabric.setdefault(same(record.get("hostname")), []).append(record)
    for host in result["hosts"]:
        for assignment in host["assignments"]:
            if not _MGMT_RE.fullmatch(_squash(assignment.get("role_or_interface"))):
                continue
            records = fabric.get(same(host["hostname"]))
            if records:
                if not any(record.get("mgmt_ip") for record in records):
                    records[0]["mgmt_ip"] = assignment["ip"]
            elif _named_as_switch(host["hostname"]):
                record = {"hostname": host["hostname"], "sheet": host["sheet"], "mgmt_ip": assignment["ip"]}
                result["fabric"].append(record)
                fabric[same(host["hostname"])] = [record]


def parse_workbook(path):
    """Parse an IP-allocation workbook into the canonical IPAM dict."""
    path = Path(path)
    result = {
        "format": CANONICAL_FORMAT,
        "source_file": path.name,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "total_records": 0,
        "subnets": [],
        "hosts": [],
        "fabric": [],
        "l3_links": [],
        "skipped_sheets": [],
        "warnings": [],
    }
    recognised = False
    for sheet_name, rows in iter_workbook_sheets(path):
        for (row, column), first in rows.above.items():
            if column < len(rows[first]) and rows[first][column] is not None:
                rows[row] += [None] * (column + 1 - len(rows[row]))
                rows[row][column] = rows[first][column]
        parsed, warnings = None, []
        for part in _side_by_side(rows):
            found, notes = _parse_sheet(sheet_name, part)
            if found is None:
                continue
            parsed = {key: (parsed or {}).get(key, []) + found[key] for key in found}
            warnings += notes
        if parsed is None:
            result["skipped_sheets"].append(sheet_name)
            header = [] if rows.hidden else _unread_addresses(rows)
            if header:
                result["warnings"].append(
                    "sheet '%s': has IP addresses, but no table that NFA knows (%s); skipped"
                    % (sheet_name, ", ".join(header[:12]) + (", ..." if len(header) > 12 else "")))
            continue
        if rows.hidden and any(parsed.values()):
            # Old addresses, as a rule, and an error in one names a sheet that nobody sees.
            result["skipped_sheets"].append(sheet_name)
            result["warnings"].append(
                "sheet '%s' is hidden in the workbook and is left out. Unhide it in Excel if it belongs to the plan" % sheet_name)
            continue
        if rows.cut:
            result["warnings"].append("sheet '%s': only its first %d rows are read. Divide it over several sheets" % (sheet_name, len(rows)))
        recognised = True
        total = 0
        for category in ("subnets", "hosts", "fabric", "l3_links"):
            records = parsed.get(category) or []
            result[category].extend(records)
            total += len(records)
        if not total:
            result["warnings"].append(
                "sheet '%s': data header found but no usable rows" % sheet_name)
        result["warnings"].extend(warnings)
    _adopt_management(result)
    if not recognised:
        result["warnings"].append(
            "no IP allocation sheet was recognised in this workbook (%d sheet(s) skipped)"
            % len(result["skipped_sheets"]))
    result["total_records"] = (
        len(result["subnets"]) + len(result["fabric"]) + len(result["l3_links"])
        + sum(len(h["assignments"]) for h in result["hosts"])
    )
    return result


# ---------------------------------------------------------------------------
# Query helpers (Ask-AI / Inventory wiring)
# ---------------------------------------------------------------------------

def _host_keys(name):
    """Case/FQDN tolerant device keys, same semantics as ai_p2p lookup."""
    low = str(name or "").strip().lower()
    keys = {low}
    if "." in low:
        keys.add(low.split(".", 1)[0])
    return keys


def lookup_host(data, hostname):
    """All design records for a hostname (case/FQDN tolerant).

    -> {'hostname', 'hosts': [host records], 'fabric': [fabric records],
        'l3_links': [link records touching the host on either side]}
    Fabric records also match on their 'device' label alias.
    """
    want = _host_keys(hostname)
    hosts = [h for h in data.get("hosts", []) if _host_keys(h.get("hostname")) & want]
    fabric = [
        f for f in data.get("fabric", [])
        if (_host_keys(f.get("hostname")) | _host_keys(f.get("device"))) & want
    ]
    l3_links = [
        l for l in data.get("l3_links", [])
        if (_host_keys(l.get("a_host")) | _host_keys(l.get("b_host"))) & want
    ]
    return {"hostname": hostname, "hosts": hosts, "fabric": fabric,
            "l3_links": l3_links}


def lookup_ip(data, ip):
    """Design records matching one IP.

    -> {'ip', 'hosts': [{hostname, sheet, assignment}], 'fabric':
        [{record, match_field}], 'subnets': [subnet records, longest prefix
        first], 'l3_links': [link records with this IP on either side]}
    """
    ip_str, _, status = _parse_ip(ip)
    result = {"ip": ip_str or _clean_value(ip), "hosts": [], "fabric": [],
              "subnets": [], "l3_links": []}
    if status != "ok":
        return result
    ip_obj = ipaddress.ip_address(ip_str)
    for host in data.get("hosts", []):
        for assignment in host.get("assignments", []):
            if assignment.get("ip") == ip_str:
                result["hosts"].append({
                    "hostname": host.get("hostname", ""),
                    "sheet": host.get("sheet", ""),
                    "assignment": assignment,
                })
    for record in data.get("fabric", []):
        for field in ("mgmt_ip", "loopback_ip"):
            if record.get(field) == ip_str:
                result["fabric"].append({"record": record, "match_field": field})
                break
    for link in data.get("l3_links", []):
        if ip_str in (link.get("a_ip"), link.get("b_ip")):
            result["l3_links"].append(link)
    matches = []
    for subnet in data.get("subnets", []):
        try:
            net = ipaddress.ip_network(subnet.get("prefix", ""))
        except ValueError:
            continue
        if net.version == ip_obj.version and ip_obj in net:
            matches.append((net.prefixlen, subnet))
    matches.sort(key=lambda item: item[0], reverse=True)
    result["subnets"] = [subnet for _, subnet in matches]
    return result


def expected_bgp(data):
    """Design BGP truth for design-vs-live checks.

    -> {hostname_lower: {'loopback': ip_or_'', 'asn': str_or_''}} from fabric
    records that carry a loopback and/or ASN. Records are merged per host
    (case-insensitively): later records fill fields earlier ones left empty,
    so an ASN-only table and a loopback table both contribute.
    """
    out = {}
    for record in data.get("fabric", []):
        hostname = str(record.get("hostname", "")).strip()
        loopback = record.get("loopback_ip", "")
        asn = record.get("asn", "")
        if not hostname or not (loopback or asn):
            continue
        entry = out.setdefault(hostname.lower(), {"loopback": "", "asn": ""})
        if loopback and not entry["loopback"]:
            entry["loopback"] = loopback
        if asn and not entry["asn"]:
            entry["asn"] = asn
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _print_summary(result):
    print("format:        %s" % result.get("format", ""))
    print("source_file:   %s" % result.get("source_file", ""))
    print("total_records: %s" % result.get("total_records", 0))
    assignments = sum(len(h["assignments"]) for h in result.get("hosts", []))
    print("subnets:       %d" % len(result.get("subnets", [])))
    print("hosts:         %d (%d assignments)" % (len(result.get("hosts", [])), assignments))
    print("fabric:        %d" % len(result.get("fabric", [])))
    print("l3_links:      %d" % len(result.get("l3_links", [])))
    per_sheet = {}
    for category in ("subnets", "hosts", "fabric", "l3_links"):
        for record in result.get(category, []):
            key = (record.get("sheet", ""), category)
            per_sheet[key] = per_sheet.get(key, 0) + 1
    print("\nrecords per sheet:")
    for (sheet, category), count in per_sheet.items():
        print("  %-40s %-10s %6d" % (sheet, category, count))
    skipped = result.get("skipped_sheets", [])
    print("\nskipped sheets (%d):" % len(skipped))
    for name in skipped:
        print("  %s" % name)
    warnings = result.get("warnings", [])
    print("\nwarnings (%d):" % len(warnings))
    for warning in warnings[:20]:
        print("  %s" % warning)
    if len(warnings) > 20:
        print("  ... and %d more" % (len(warnings) - 20))


def main(argv):
    args = [a for a in argv[1:] if a != "--summary"]
    summary = "--summary" in argv[1:]
    if len(args) != 1:
        print("usage: python3 ai_ipam.py <file.xlsx|file.xlsm> [--summary]", file=sys.stderr)
        return 2
    path = Path(args[0])
    if path.suffix.lower() not in (".xlsx", ".xlsm", ".xltx", ".xltm"):
        print("error: unsupported IPAM input: %s (expected .xlsx/.xlsm)" % path, file=sys.stderr)
        return 2
    try:
        result = parse_workbook(path)
    except (OSError, ValueError, zipfile.BadZipFile, ET.ParseError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    if summary:
        _print_summary(result)
    else:
        json.dump(result, sys.stdout, indent=2)
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
