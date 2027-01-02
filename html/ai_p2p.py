#!/usr/bin/env python3
"""P2P (point-to-point cabling design) workbook parser for NFA Ask-AI.

Parses real-world P2P cabling workbooks (.xlsx/.xlsm, one row per cable:
source rack/RU/host/port/transceiver <-> destination) into a canonical JSON
shape so Ask-AI can answer design questions, diff design vs live LLDP, and
enrich link incidents with cable metadata.

Stdlib only: xlsx/xlsm files are read with zipfile + xml.etree (sharedStrings
plus per-sheet XML streamed one sheet at a time). Data tabs are detected by
header sniffing (rack/U/name/port column cluster appearing twice), never by
sheet names, so BOM / Change Log / Floor plan style tabs fail the sniff
naturally and land in skipped_sheets.

Canonical record shape (flat, one record per cable):
    {source_rack, source_ru, source_name, source_port, source_transceiver,
     dest_rack, dest_ru, dest_name, dest_port, dest_transceiver,
     connection_type, sheet_name, network_type, row_number,
     cable_length?, cable_type?, cable_part?, seq?, bundle_id?,
     compute_tray_id?, shuffle_box_id?, cassette_id?, shuffle_port?, unresolved?}

Top-level:
    {format, source_file, generated_at, total_connections,
     connections: [...], skipped_sheets: [...], warnings: [...]}

CLI: python3 ai_p2p.py <file.xlsx|file.xlsm|connections.json> [--summary]
"""

from __future__ import annotations

import json
import re
import sys
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

CANONICAL_FORMAT = "nfa-p2p-v1"

_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

MAX_HEADER_SCAN_ROWS = 50
# Cap on materialized rows per sheet: a stray formatting cell at the Excel
# bottom (row 1,048,576) must not balloon into a million padded empty rows.
MAX_SHEET_ROWS = 100_000

BASE_FIELDS = (
    "source_rack", "source_ru", "source_name", "source_port", "source_transceiver",
    "dest_rack", "dest_ru", "dest_name", "dest_port", "dest_transceiver",
)
PATH_FIELDS = ("compute_tray_id", "shuffle_box_id", "cassette_id", "shuffle_port")
OPTIONAL_FIELDS = ("cable_length", "cable_type", "cable_part", "seq", "bundle_id") + PATH_FIELDS

_PLACEHOLDER_NAMES = {"", "tbd", "tba", "n/a", "na", "none", "null", "-", "--", "?", "x", "xx",
                      "#n/a", "#ref!", "#name?", "#value!"}  # the last four: a formula of Excel that failed
_PLACEHOLDER_MARKERS = ("customer", "tbd", "to be determined", "future", "not used", "spare port")

# Ports that mark a row as OOB/BMC management plane even inside compute sheets
# (eth0 is the Cumulus switch OOB port).
_BMC_PORT_TOKENS = {"bmc", "bfbmc", "bf-bmc", "bf bmc", "ipmi", "mgmt", "mgmt0", "idrac", "ilo", "eth0"}
_POWER_NAME_RE = re.compile(
    r"\b(?:PDU|PSU)\d*\b|\bPWR\b|\bPOWER\s*(?:SHELF|SHLF|SHLVS?)?\b"
    r"|(?:PWR|POWER)[-_ ]?SH(?:E?LF|LVS?)",
    re.IGNORECASE)


# ---------------------------------------------------------------------------
# Workbook reading (zipfile + xml.etree, streamed one sheet at a time)
# ---------------------------------------------------------------------------

def _col_ref_to_index(ref):
    """'AB12' -> 27 (0-based column index)."""
    idx = 0
    for ch in ref:
        if ch.isalpha():
            idx = idx * 26 + (ord(ch.upper()) - ord("A") + 1)
        else:
            break
    return idx - 1


def _load_shared_strings(zf):
    try:
        data = zf.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    strings = []
    root = ET.fromstring(data)
    for si in root:
        parts = []
        for elem in si.iter():
            if elem.tag == _M + "t" and elem.text:
                parts.append(elem.text)
        strings.append("".join(parts))
    return strings


class DateCell(str):
    """The number of a cell that Excel shows as a date.

    A port 1/1 or a unit 1-8 typed into a cell that is not formatted as Text
    becomes one, and what was typed cannot be told from the number.
    """


class SheetRows(list):
    """The rows of one sheet, positional lists.

    ``above`` leads from a cell that a merged cell covers, (row, column) from
    0, to the row that holds its value. ``hidden``: Excel does not show the
    sheet.
    """

    def __init__(self, rows=()):
        super().__init__(rows)
        self.above = {}
        self.hidden = self.cut = False


def _date_styles(zf):
    """The cell styles that show a number as a date or a time."""
    try:
        root = ET.fromstring(zf.read("xl/styles.xml"))
    except KeyError:
        return set()
    date_ids = set(range(14, 23)) | set(range(27, 37)) | set(range(45, 48)) | set(range(50, 59))
    for fmt in root.findall(_M + "numFmts/" + _M + "numFmt"):
        code = fmt.get("formatCode", "")
        code = re.sub(r'"[^"]*"|\\.|\[[^]]*\]', "", code).lower()
        if re.search(r"[ymdhs]", code):
            date_ids.add(int(fmt.get("numFmtId", "0")))
    return {i for i, xf in enumerate(root.findall(_M + "cellXfs/" + _M + "xf"))
            if int(xf.get("numFmtId", "0")) in date_ids}


def _hidden_sheets(zf):
    sheets = ET.fromstring(zf.read("xl/workbook.xml")).find(_M + "sheets")
    return {sheet.get("name") or "" for sheet in (sheets if sheets is not None else ())
            if (sheet.get("state") or "visible") != "visible"}


def _sheet_targets(zf):
    """Ordered [(sheet_name, zip_member_path)] for worksheet tabs."""
    wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
    rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rel_map = {rel.get("Id"): rel.get("Target") or "" for rel in rel_root}
    out = []
    sheets_el = wb_root.find(_M + "sheets")
    if sheets_el is None:
        if wb_root.tag.startswith("{http://purl.oclc.org/ooxml/"):
            raise ValueError("the workbook is saved as Strict Open XML: save it in Excel as Excel Workbook (.xlsx)")
        return out
    names = set(zf.namelist())
    for sheet in sheets_el:
        name = sheet.get("name") or ""
        target = rel_map.get(sheet.get(_R_ID) or "", "")
        if not target:
            continue
        target = target.lstrip("/")
        if not target.startswith("xl/"):
            target = "xl/" + target
        if "worksheets/" not in target or target not in names:
            continue  # chartsheets, macros, missing members
        out.append((name, target))
    return out


def _cell_value(cell, shared):
    ctype = cell.get("t") or "n"
    if ctype == "inlineStr":
        parts = []
        for elem in cell.iter():
            if elem.tag == _M + "t" and elem.text:
                parts.append(elem.text)
        return "".join(parts) if parts else None
    v = cell.find(_M + "v")
    if v is None or v.text is None:
        return None
    if ctype == "s":
        try:
            return shared[int(v.text)]
        except (ValueError, IndexError):
            return None
    if ctype == "b":
        return "TRUE" if v.text.strip() == "1" else "FALSE"
    # 'n', 'str' (cached formula string), 'e' -> raw text
    return v.text


def _is_date_cell(cell, dates):
    ctype, style = cell.get("t") or "n", cell.get("s") or "0"
    return ctype == "d" or (ctype == "n" and style.isdigit() and int(style) in dates)


def _stream_sheet_rows(zf, target, shared, dates=(), merges=None):
    """Yield (excel_row_number, list_of_values) for one sheet, streaming.

    ``merges``, a list to fill, gets the merged ranges, which stand behind the rows.
    """
    with zf.open(target) as fh:
        seq = 0
        for _event, elem in ET.iterparse(fh, events=("end",)):
            if elem.tag == _M + "mergeCell" and merges is not None:
                merges.append(elem.get("ref") or "")
            if elem.tag != _M + "row":
                continue
            seq += 1
            try:
                row_num = int(elem.get("r") or seq)
            except ValueError:
                row_num = seq
            cells = {}
            for cell in elem:
                if cell.tag != _M + "c":
                    continue
                ref = cell.get("r")
                col = _col_ref_to_index(ref) if ref else len(cells)
                if col < 0:
                    col = len(cells)
                value = _cell_value(cell, shared)
                cells[col] = DateCell(value) if value and _is_date_cell(cell, dates) else value
            width = max(cells) + 1 if cells else 0
            yield row_num, [cells.get(i) for i in range(width)]
            elem.clear()


def _covered_cells(merges, height):
    """(row, column) of the cells that a merge covers downwards -> the row of its value, from 0."""
    above = {}
    for ref in merges:
        match = re.fullmatch(r"([A-Z]{1,3})([1-9]\d*):[A-Z]{1,3}([1-9]\d*)", ref)
        if not match:
            continue
        first, last = int(match[2]) - 1, min(int(match[3]), height) - 1
        if last <= first or len(above) > 4 * MAX_SHEET_ROWS:
            continue
        column = _col_ref_to_index(match[1])
        above.update(((row, column), first) for row in range(first + 1, last + 1))
    return above


def iter_workbook_sheets(path):
    """Yield (sheet_name, SheetRows) one sheet at a time; rows are positional lists.

    Row index in the returned list matches Excel row number - 1 (gaps from
    sparse workbooks are padded with empty lists). Rows beyond MAX_SHEET_ROWS
    are dropped: real design sheets are hundreds of rows, so anything further
    down is stray formatting noise that would only materialize padding.
    """
    with zipfile.ZipFile(str(path)) as zf:
        shared, dates, hidden = _load_shared_strings(zf), _date_styles(zf), _hidden_sheets(zf)
        for name, target in _sheet_targets(zf):
            rows, merges = SheetRows(), []
            rows.hidden = name in hidden
            for row_num, values in _stream_sheet_rows(zf, target, shared, dates, merges):
                if row_num > MAX_SHEET_ROWS:
                    rows.cut = True
                    break
                while len(rows) < row_num - 1:
                    rows.append([])
                if len(rows) == row_num - 1:
                    rows.append(values)
                else:  # out-of-order/duplicate row refs: keep last
                    rows[row_num - 1] = values
            rows.above = _covered_cells(merges, len(rows))
            yield name, rows


def read_workbook(path):
    """Read an .xlsx/.xlsm workbook -> {sheet_name: rows(list[list[str|None]])}."""
    return dict(iter_workbook_sheets(path))


# ---------------------------------------------------------------------------
# Value cleaning
# ---------------------------------------------------------------------------

_FLOAT_ARTIFACT_RE = re.compile(r"^\d+\.0+$")


def _clean_value(value):
    """Normalize a cell value to a clean string ('' for empty)."""
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    if _FLOAT_ARTIFACT_RE.match(text):
        return text.split(".", 1)[0]
    if "/" in text and "." in text:
        parts = text.split("/")
        if all(_FLOAT_ARTIFACT_RE.match(p) or p.isdigit() for p in parts if p):
            text = "/".join(p.split(".", 1)[0] for p in parts)
    return text


def _norm_header(value):
    """Lowercase header text with separators collapsed to single spaces."""
    text = str(value or "").strip().lower()
    text = re.sub(r"[_/\\.\-]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _squash_header(value):
    """Header text lowered with all separators removed (flat-header matching)."""
    return re.sub(r"[\s_/\\.\-#]+", "", str(value or "").strip().lower())


# ---------------------------------------------------------------------------
# Header sniffing
# ---------------------------------------------------------------------------

_FLAT_PATTERNS = (
    ("source_rack", re.compile(r"^(?:source|src)rack$")),
    ("source_ru", re.compile(r"^(?:source|src)r?u$")),
    ("source_name", re.compile(r"^(?:source|src)(?:host)?na?me$")),
    ("source_port", re.compile(r"^(?:source|src)(?:physical|hca|bf\d?)?port$")),
    ("source_transceiver", re.compile(r"^(?:source|src)(?:transceiver|optics?|sfp|module)$")),
    ("dest_rack", re.compile(r"^(?:dest(?:ination)?|dst)rack$")),
    ("dest_ru", re.compile(r"^(?:dest(?:ination)?|dst)r?u$")),
    ("dest_name", re.compile(r"^(?:dest(?:ination)?|dst)(?:host)?na?me$")),
    ("dest_port", re.compile(r"^(?:dest(?:ination)?|dst)(?:physical)?port$")),
    ("dest_transceiver", re.compile(r"^(?:dest(?:ination)?|dst)(?:transceiver|optics?|sfp|module)$")),
    ("cable_length", re.compile(r"^cablelength$")),
    ("cable_length", re.compile(r"^calculatedcablelength$")),
    ("cable_type", re.compile(r"^cabletype$")),
    ("cable_part", re.compile(r"^cablepart(?:no|number)?$")),
    ("seq", re.compile(r"^seq$")),
    ("bundle_id", re.compile(r"^bundleid$")),
)

_NAME_TOKENS = {"name", "hostname", "nae", "device name", "host name"}
_RACK_TOKENS = {"rack", "rack name", "rack id"}
_RU_TOKENS = {"u", "ru", "u#", "ru#", "rack u", "unit", "u pos", "u position"}
# Cable-level labels can occur before, between or after the two endpoint
# blocks. Keep generic Tray Name / Tray Port helper columns out of this map.
_PATH_HEADERS = {key.replace("_", ""): key for key in PATH_FIELDS}
_PATH_HEADERS.update({
    "computetray": "compute_tray_id",
    "shufflebox": "shuffle_box_id",
    "cassette": "cassette_id",
    "shuffleboxport": "shuffle_port",
})
# Superset of _NAME_TOKENS used only for re-header row detection inside
# _parse_sheet. Kept separate so column-mapping code stays unaffected.
_REHEADER_TOKENS = _NAME_TOKENS | {
    "device", "switch", "switch name",
    "source name", "source", "src", "src name", "source hostname",
    "dest name", "dest", "dst", "dst name", "dest hostname",
    "far end", "far end name", "target name",
}


# The port of a part that the cable passes on its way. The front panel is that of the switch.
_PASSIVE_PORT_RE = re.compile(
    r"\b(?:shuffle|shufflebox|cassette|tray|patch|patchpanel|pp|odf)\b|(?<!front )\bpanel\b")
_LANE_RE = re.compile(r"^(?:breakout|lane|breakout lane)$")
# What a column of ports can hold, and how unlikely it is an end of the cable. That of a panel is
# one only in a row that has no other ports (_map_header_row).
_PORT_KINDS = {"port": 0, "other port": 1, "breakout port": 2, "service port": 2, "panel port": 3}


def _port_kind(norm):
    """The kind of a port column, '' for another column.

    "GPU Port" is another port, and "Console Port", "BMC Port" and "PDU Port" are for the service:
    an end of the cable only where that end has no "Port", "Switch Port" or "NIC" of its own.
    """
    norm = re.sub(r"(?<=[a-z0-9]) (?:interface|intf)$", " port", norm)
    if norm in ("hca", "port", "ports", "hca port", "bf port", "physical port",
                "switch port", "port a", "port b") or re.match(r"^(?:hca|bf\d?)? ?ports?$", norm):
        return "port"
    owner = norm.removesuffix(" port")
    if owner == norm:
        return ""
    if _PASSIVE_PORT_RE.search(norm):
        return "panel port"
    if re.search(r"\b(?:breakout|lag|bond)$", owner):
        return "breakout port"
    if re.search(r"\b(?:console|serial|usb|bmc|ipmi|idrac|ilo|oob|mgmt|management|pdu|power)$", owner):
        return "service port"
    return "port" if owner in _DEVICE_WORDS or re.fullmatch(r"hca|bf\d?|nic|physical|front panel", owner) else "other port"


def _is_transceiver_header(norm):
    return ("transceiver" in norm or norm in ("optic", "optics", "sfp", "module")) and "cable" not in norm


def _map_flat_header(values):
    col_map = {}
    for idx, raw in enumerate(values):
        squashed = _squash_header(raw)
        if not squashed:
            continue
        for key, pattern in _FLAT_PATTERNS:
            if key not in col_map and pattern.match(squashed):
                col_map[key] = idx
                break
    return col_map


def _section_bounds(prev_values, width):
    """Find (src_start, dest_start, dest_end) from a SOURCE/DEST grouping row."""
    if not prev_values:
        return None
    src_start = dest_start = None
    for idx, raw in enumerate(prev_values):
        norm = _norm_header(raw)
        if not norm:
            continue
        if src_start is None and (norm.startswith("source") or norm == "src"):
            src_start = idx
        elif src_start is not None and dest_start is None and norm.startswith(("dest", "dst", "target", "far end")):
            dest_start = idx
    if src_start is None or dest_start is None:
        return None
    dest_end = width
    for idx in range(dest_start + 1, len(prev_values)):
        norm = _norm_header(prev_values[idx])
        if norm and not norm.startswith(("dest", "dst")):
            dest_end = idx
            break
    return src_start, dest_start, dest_end


# A plan names its columns in many ways: "Source Device", "A-End Port", "Device B",
# "From | Port | To | Port", "Switch | Switch Port | Server | NIC". Asked only when the
# narrower patterns above find no table in a row.
_SIDES = (
    ("source_", ("source", "src", "from", "local", "near end", "a end", "a side", "end a", "side a", "a")),
    ("dest_", ("destination", "dest", "dst", "to", "target", "remote", "far end", "peer", "neighbor", "neighbour",
               "z end", "z side", "end z", "side z", "b end", "b side", "end b", "side b", "z", "b")),
)
_DEVICE_WORDS = _NAME_TOKENS | {
    "device", "host", "switch", "switch name", "server", "server name", "node", "node name", "system", "leaf", "spine"}
_INTERFACE_WORDS = {"interface", "interface name", "intf", "port name", "nic", "nic port"}
_ADDRESS_WORDS = {"ip", "ips", "ipv4", "ipv6", "subnet", "prefix", "cidr", "netmask", "gateway"}
_OTHER_WORDS = _ADDRESS_WORDS | {"vlan", "vlans", "vni", "vrf", "speed", "mtu", "description"}


def _place_ports(col_map, found, heads):
    """Give each end its port column; *found* is [(side prefix or '', kind, column)].

    Both are chosen together: the likeliest kinds, two columns that stand alike beside their
    devices, and two of one heading before a likelier one ("Device | QSFP Port | Device |
    QSFP Port | Interface"). Among equals it is the first.
    """
    source, dest = ([("port", col_map[side + "port"])] if side + "port" in col_map else
                    [(kind, idx) for where, kind, idx in found if where == side]
                    or [(kind, idx) for where, kind, idx in found if not where] for side, _words in _SIDES)
    names = [col_map.get(side + "name", -1) for side, _words in _SIDES]

    def stands(idx, name):
        """Behind its device, or in front of it, with no other one between them."""
        return {max((other for other in names if other < idx), default=None) == name and "behind",
                min((other for other in names if other > idx), default=None) == name and "before"} - {False}

    def cost(one, a, two, b):
        mine, its = stands(a, names[0]), stands(b, names[1])
        # "NIC | Port" is the card and its socket
        sockets = sum(heads[idx] == "port" and idx > 0 and heads[idx - 1] in ("nic", "hca") for idx in (a, b))
        return (_PORT_KINDS[one] + _PORT_KINDS[two] + 2 * sockets + (heads[a] != heads[b]) * (1 + (one != two))
                + (0 if mine & its else 3 if mine and its else 9))

    pairs = [(cost(one, a, two, b), a, b) for one, a in source for two, b in dest if a != b]
    if pairs:
        _cost, col_map["source_port"], col_map["dest_port"] = min(pairs)


def _side_and_text(raw):
    """(side prefix or '', the rest) of a header cell: "Peer QSFP Port" is the "qsfp port" of the far end."""
    text = _norm_header(raw)
    side = ""
    for prefix, words in _SIDES:
        for word in words:
            if text == word or text.startswith(word + " ") or text.endswith(" " + word):
                side = prefix
                text = text[len(word):].strip() if (text + " ").startswith(word + " ") else text[:-len(word)].strip()
                break
        if side:
            break
    return side, text


def _worded_column(raw):
    """(side prefix or '', what the column holds or '') of a header cell in such words."""
    side, text = _side_and_text(raw)
    if text in _DEVICE_WORDS or (side and not text):
        return side, "name"
    if text in _INTERFACE_WORDS or _port_kind(text):
        return side, _port_kind(text) or "port"
    if text in _RACK_TOKENS:
        return side, "rack"
    if text in _RU_TOKENS:
        return side, "ru"
    return side, "transceiver" if text and _is_transceiver_header(text) else ""


def _map_worded_header(values):
    """Map a header in other words. A column without a side is the source's, the next of its kind the destination's."""
    if any(_ADDRESS_WORDS & set(_norm_header(raw).split()) for raw in values):
        return {}       # an address plan names both ends as well
    columns = [(idx,) + _worded_column(raw) for idx, raw in enumerate(values) if str(raw or "").strip()]
    col_map = {}

    def place(kind, found):
        for idx, side, _kind in found:
            if side:
                col_map.setdefault(side + kind, idx)
        free = [prefix + kind for prefix, _words in _SIDES if prefix + kind not in col_map]
        col_map.update(zip(free, sorted([idx for idx, side, _kind in found if not side][:len(free)])))

    for kind in ("name", "rack", "ru", "transceiver"):
        place(kind, [column for column in columns if column[2] == kind])
    # "Switch | Switch Port": that port is the one of this device, wherever another one stands
    heads = [_norm_header(raw) for raw in values]
    for prefix, _words in _SIDES:
        own = heads[col_map[prefix + "name"]] + " port" if prefix + "name" in col_map else ""
        idx = next((i for i, head in enumerate(heads) if head == own and i not in col_map.values()), None)
        if idx is not None:
            col_map[prefix + "port"] = idx
    _place_ports(col_map, [(side, kind, idx) for idx, side, kind in columns
                           if kind in _PORT_KINDS and idx not in col_map.values()], [_side_and_text(raw)[1] for raw in values])
    if _is_complete(col_map):
        for idx, raw in enumerate(values):
            norm = _norm_header(raw)
            for key, words in (("seq", ("seq", "seq#", "sequence")), ("bundle_id", ("bundle id", "bundleid", "bundle")),
                               ("cable_length", ("cable length", "length")), ("cable_type", ("cable type",))):
                if norm in words:
                    col_map.setdefault(key, idx)
    return col_map


def _map_section(values, start, end, prefix):
    """Map one SOURCE or DEST column section of a split header row."""
    col_map = {}
    ports = []

    def put(key, idx):
        if key not in col_map:
            col_map[key] = idx

    for idx in range(start, min(end, len(values))):
        norm = _norm_header(values[idx])
        if not norm:
            continue
        if "tray" in norm:
            continue
        if norm in _RACK_TOKENS:
            put(prefix + "rack", idx)
        elif norm in _RU_TOKENS:
            put(prefix + "ru", idx)
        elif norm in _NAME_TOKENS:
            put(prefix + "name", idx)
        elif _is_transceiver_header(norm):
            put(prefix + "transceiver", idx)
        elif _port_kind(norm):
            ports.append((_PORT_KINDS[_port_kind(norm)], idx))
        elif "length" in norm and "cable" in norm or norm == "length":
            put("cable_length", idx)
        elif "cable" in norm and "type" in norm:
            put("cable_type", idx)
        elif "cable" in norm and ("part" in norm or "p n" in norm or "pn" == norm.replace("cable ", "")):
            put("cable_part", idx)
    if ports:
        col_map[prefix + "port"] = min(ports)[1]
    return col_map


def _map_prefix(values, end):
    """Map SEQ / Bundle_ID style prefix columns before the SOURCE section."""
    col_map = {}
    for idx in range(0, min(end, len(values))):
        norm = _norm_header(values[idx])
        if norm in ("seq", "seq#", "sequence") and "seq" not in col_map:
            col_map["seq"] = idx
        elif norm in ("bundle id", "bundleid", "bundle") and "bundle_id" not in col_map:
            col_map["bundle_id"] = idx
    return col_map


def _map_split_header(values, prev_values):
    """Map a two-row header (SOURCE/DEST grouping row + real header row)."""
    width = len(values)
    bounds = _section_bounds(prev_values, width)
    if bounds is None:
        # Fallback: split at the second rack-like column (no grouping row).
        rack_idx = [i for i, v in enumerate(values) if _norm_header(v) in _RACK_TOKENS]
        if len(rack_idx) < 2:
            return {}
        bounds = (rack_idx[0], rack_idx[1], width)
    src_start, dest_start, dest_end = bounds
    col_map = {}
    col_map.update(_map_prefix(values, src_start))
    col_map.update(_map_section(values, src_start, dest_start, "source_"))
    col_map.update(_map_section(values, dest_start, dest_end, "dest_"))
    return col_map


_REPEAT_NUMBER_RE = re.compile(r"^(.*\D)\s?\d{1,3}$")


def _without_repeat_numbers(values):
    """A header row without the numbers a spreadsheet table gives to repeated column names.

    A table cannot hold two columns of one name. On a sheet that lists both
    ends of a cable the second 'Port' therefore becomes 'Port2', the second
    'Name' 'Name3', the second 'Rack' 'Rack5'. The number is taken off only
    when the text before it is a column earlier in the same row, so 'Port1'
    beside 'Port2', or 'BF3', stay as they are.
    """
    seen = set()
    cleaned = []
    for raw in values:
        text = str(raw).strip() if raw is not None else ""
        match = _REPEAT_NUMBER_RE.match(text)
        if match and _norm_header(match.group(1)) in seen:
            raw = match.group(1).rstrip()
            text = raw
        norm = _norm_header(text)
        if norm:
            seen.add(norm)
        cleaned.append(raw)
    return cleaned


def _map_paired_header(values):
    """Map a one-row header that names the columns of both ends alike.

    The first column of a kind is the source's and the second the
    destination's, wherever it stands: the second block is often mirrored
    (Port, Name, U, Rack), so that the two ports sit side by side.
    """
    col_map = {}
    ports = []

    def put(kind, idx):
        for prefix in ("source_", "dest_"):
            if prefix + kind not in col_map:
                col_map[prefix + kind] = idx
                return

    for idx, raw in enumerate(values):
        norm = _norm_header(raw)
        if not norm or "tray" in norm:
            continue
        if norm in _RACK_TOKENS:
            put("rack", idx)
        elif norm in _RU_TOKENS:
            put("ru", idx)
        elif norm in _NAME_TOKENS:
            put("name", idx)
        elif _is_transceiver_header(norm):
            put("transceiver", idx)
        elif _port_kind(norm) or norm in _INTERFACE_WORDS:
            ports.append(("", _port_kind(norm) or "port", idx))
        elif ("length" in norm and "cable" in norm) or norm == "length":
            col_map.setdefault("cable_length", idx)
        elif "cable" in norm and "type" in norm:
            col_map.setdefault("cable_type", idx)
        elif "cable" in norm and ("part" in norm or "p n" in norm):
            col_map.setdefault("cable_part", idx)
        elif norm in ("seq", "seq#", "sequence"):
            col_map.setdefault("seq", idx)
        elif norm in ("bundle id", "bundleid", "bundle"):
            col_map.setdefault("bundle_id", idx)
    _place_ports(col_map, ports, [_norm_header(raw) for raw in values])
    return col_map


def _without_its_number(raw):
    """Leaf, NIC and Port for the headings "Leaf 1", "NIC2" and "PortB"."""
    return re.sub(r"(?<=\D)\d{1,3}$|(?<=[a-z])[AB]$", "", str(raw or ""))


def _has_third_device(values, col_map):
    """True when a device column stays over and nobody can say which two are the ends of a cable.

    "Server | Switch A | Port A | Switch B | Port B" has two cables in a row, and none from A
    to B. Source and Dest leave no doubt, nor do Device A and Device B, the words of NetBox for
    the two ends, and a device right of the table is another cable, which _not_read() names.
    """
    spare = [idx for idx, raw in enumerate(values)
             if _worded_column(_without_its_number(raw)) == ("", "name") and idx not in col_map.values()]
    heads = [_norm_header(values[col_map[side + "name"]]) for side in ("source_", "dest_")]
    switch = r"(?:switch|leaf|tor)(?: switch| name)?"
    lettered = any(re.fullmatch(r"%s [abz]|[abz] %s" % (switch, switch), head) for head in heads)
    last = max(col_map[side + kind] for side in ("source_", "dest_") for kind in ("name", "port"))
    return bool(spare) and (lettered or spare[0] < last and not all(_worded_column(head)[0] for head in heads))


def _is_complete(col_map):
    return all(k in col_map for k in ("source_name", "source_port", "dest_name", "dest_port"))


def _map_header_row(values, prev_values):
    """The column map of a header row in any layout this parser knows, {} when it is none.

    None for a header that names more than two devices (_has_third_device), or the port of a
    panel for one end: reading it would be a guess.
    """
    values = _without_repeat_numbers(values)
    ends = [None if _port_kind(_side_and_text(raw)[1]) == "panel port" else raw for raw in values]
    for sides_named, col_map in (layout for row in ([ends, values] if ends != values else [values]) for layout in (
        (True, _map_flat_header(row)),
        (True, _map_split_header(row, prev_values)),
        (False, _map_paired_header(row)),
        (False, _map_worded_header(row)),
    )):
        if _is_complete(col_map):
            if not sides_named and _has_third_device(values, col_map) or sum(
                    _port_kind(_norm_header(values[col_map[side + "port"]])) == "panel port" for side, _words in _SIDES) == 1:
                return None
            # Multiple columns for one role cannot identify a unique group.
            paths = {}
            for idx, raw in enumerate(values):
                key = _PATH_HEADERS.get(_squash_header(raw))
                if key:
                    paths[key] = idx if key not in paths else None
            col_map.update((key, idx) for key, idx in paths.items() if idx is not None)
            return col_map
    return {}


def _half_a_cabling_header(values, addresses=False):
    """True for a row that names a device column and a port column, but not both ends. An address plan has them too."""
    norms = [_norm_header(raw) for raw in values]
    kinds = [_worded_column(raw)[1] for raw in values]
    names = sum(1 for norm, kind in zip(norms, kinds) if kind == "name" or norm.endswith(" name"))
    ports = sum(1 for norm, kind in zip(norms, kinds) if kind.endswith("port") or _port_kind(norm))
    return names >= 1 and ports >= 1 and (addresses or not any(_ADDRESS_WORDS & set(norm.split()) for norm in norms))


def _second_table(values, col_map):
    """True when a header row names both ends of a cable once more, right of the table that is read."""
    end = max(col_map[side + kind] for side in ("source_", "dest_") for kind in ("name", "port")) + 1
    return bool(_map_header_row([None] * end + _without_repeat_numbers(values)[end:], []))


def _not_read(values, prev_values, col_map):
    """The headings of the device and port columns that a cable is not read from, as they are written."""
    start, _dest, end = _section_bounds(prev_values, len(values)) or (0, 0, len(values))
    return ["'%s'" % _clean_value(values[idx]) for idx, raw in enumerate(_without_repeat_numbers(values))
            if start <= idx < end and idx not in col_map.values()
            and (_worded_column(_without_its_number(raw))[1] in {"name", *_PORT_KINDS} - {"panel port"}
                 or _LANE_RE.search(_norm_header(raw)))]


def sniff_header(rows):
    """Find the data table header in a sheet by header sniffing.

    Returns (header_row_index, col_map) with 0-based row index, or (-1, {})
    when the sheet does not look like a P2P data tab.
    """
    limit = min(len(rows), MAX_HEADER_SCAN_ROWS)
    for idx in range(limit):
        values = rows[idx]
        if not values:
            continue
        col_map = _map_header_row(values, rows[idx - 1] if idx > 0 else [])
        if col_map:
            return idx, col_map
    return -1, {}


def _cabling_header_with_addresses(rows):
    """The address columns of a header that would be one of cabling without them, else []."""
    for values in rows[:MAX_HEADER_SCAN_ROWS]:
        columns = [idx for idx, raw in enumerate(values) if _ADDRESS_WORDS & set(_norm_header(raw).split())]
        if columns and _map_worded_header([None if idx in columns else raw for idx, raw in enumerate(values)]):
            return [_clean_value(values[idx]) for idx in columns]
    return []


def _unread_cabling_header(rows):
    """The header texts of a sheet that looks like a cabling table and is not read, else None."""
    for idx in range(min(len(rows), MAX_HEADER_SCAN_ROWS)):
        values = rows[idx]
        if values and _half_a_cabling_header(values):
            return [str(raw).strip() for raw in values if str(raw or "").strip()]
    # "Server | Leaf 1 | Port 1 | Leaf 2 | Port 2", in the first row: below it leaf1 is a device
    for values in rows[:MAX_HEADER_SCAN_ROWS]:
        header = [str(raw).strip() for raw in values if str(raw or "").strip()]
        if len(header) > 3:
            return header if _half_a_cabling_header([_without_its_number(raw) for raw in header]) else None
    return None


# ---------------------------------------------------------------------------
# Classification (sheet name + endpoint signals)
# ---------------------------------------------------------------------------

_SHEET_CLASS_RULES = (
    # (connection_type, network_type, pattern) -- first match wins
    ("oob", "eth", re.compile(r"\bOOB\b|IPMI|\bBMC\b", re.IGNORECASE)),
    ("ctrl", "eth", re.compile(r"\bCTRL\b|CONTROL\s*PLANE|CONTROL\s*NET", re.IGNORECASE)),
    ("mgmt", "eth", re.compile(r"\bMGMT\b|MANAGEMENT|MLEAF|M[-_ ]LEAF", re.IGNORECASE)),
    ("tan", "eth", re.compile(r"\bTAN\b|BRDR|BORDER", re.IGNORECASE)),
    ("vast", "eth", re.compile(r"\bVAST\b", re.IGNORECASE)),
    ("storage", "eth", re.compile(r"STORAGE|\bSTOR\b|SLEAF|\bSL\b[-_ ]|\bHPS\b", re.IGNORECASE)),
    ("in-rack", "eth", re.compile(r"IN[-_ ]?RACK", re.IGNORECASE)),
    ("converged", "eth", re.compile(r"CONVERGED|CONV[-_ ]?ETH", re.IGNORECASE)),
    ("inband", "eth", re.compile(r"IN[-_ ]?BAND|\bINB\b", re.IGNORECASE)),
)

_NAMED_COMPUTE_SHEET_RE = re.compile(
    r"GB\d|DGX|HGX|\bGPU\b|CLEAF|CSPINE|\bCL\b|\bCS\b|CL\s*TO|RAIL\s*\d|COMPUTE|"
    r"(?<![A-Z0-9])(?:IB|[XNH]DR)(?![A-Z])|IBLEAF|INFINI\s*BAND|\bHCA\b|\bUFM\b",
    re.IGNORECASE,
)
# These words fit the tab of any fabric. They classify a tab that stands
# alone, but are no evidence against another sheet with the same cable.
_COMPUTE_SHEET_RE = re.compile(
    _NAMED_COMPUTE_SHEET_RE.pattern + r"|SU\d|LEAF|SPINE", re.IGNORECASE)
_INFINIBAND_SHEET_RE = re.compile(
    r"(?<![A-Z0-9])(?:IB|[XNH]DR)(?![A-Z])|IBLEAF|INFINI\s*BAND|\bHCA\b|\bUFM\b", re.IGNORECASE)
_ETHERNET_SHEET_RE = re.compile(r"(?<![A-Z0-9])ETH(?:ERNET)?(?![A-Z])", re.IGNORECASE)
# Only Cumulus names its ports like this, and Cumulus switches Ethernet.
_ETHERNET_PORT_RE = re.compile(r"swp\d", re.IGNORECASE)

_SECTION_RULES = (
    ("compute", "ib", re.compile(r"COMPUTE\s*FABRIC", re.IGNORECASE)),
    ("converged", "eth", re.compile(r"CONVERGED", re.IGNORECASE)),
    ("tan", "eth", re.compile(r"TAN\s*(?:FABRIC|NETWORK)", re.IGNORECASE)),
    ("oob", "eth", re.compile(r"OOB\s*(?:FABRIC|NETWORK)", re.IGNORECASE)),
    ("storage", "eth", re.compile(r"STOR(?:AGE)?\s*(?:FABRIC|NETWORK)|VAST", re.IGNORECASE)),
    ("ctrl", "eth", re.compile(r"(?:CTRL|CONTROL|MGMT|MANAGEMENT)\s*(?:FABRIC|NETWORK|PLANE)", re.IGNORECASE)),
)


def _section_for_sheet(sheet_name):
    """Return (connection_type, network_type) if a non-data tab is a section divider."""
    for ctype, ntype, pattern in _SECTION_RULES:
        if pattern.search(sheet_name):
            return ctype, ntype
    return None


def _classify_sheet(sheet_name, section):
    """Return (connection_type, network_type) for a data sheet."""
    for ctype, ntype, pattern in _SHEET_CLASS_RULES:
        if pattern.search(sheet_name):
            return ctype, ntype
    if _COMPUTE_SHEET_RE.search(sheet_name):
        if section and section[0] != "compute":
            return section  # e.g. CLeaf/Spine tabs under a Converged Ethernet section
        if _ETHERNET_SHEET_RE.search(sheet_name) and not _INFINIBAND_SHEET_RE.search(sheet_name):
            return "compute", "eth"
        return "compute", "ib"
    if section:
        return section
    return "general", "eth"


def _classify_row(record, sheet_ctype, sheet_ntype, infiniband=False):
    """Row-level fabric separation: OOB/BMC/power rows must not be compute.

    A cable between two swp ports is Ethernet in a tab that does not say
    ``infiniband`` itself.
    """
    sport = record["source_port"].strip().lower()
    dport = record["dest_port"].strip().lower()
    # Power-plane naming wins over the BMC-port check: power shelves commonly
    # expose a 'mgmt' port, which would otherwise classify them as oob.
    names = record["source_name"] + " " + record["dest_name"]
    if _POWER_NAME_RE.search(names):
        return "power", "eth"
    if sport in _BMC_PORT_TOKENS or dport in _BMC_PORT_TOKENS:
        return "oob", "eth"
    # Word boundaries keep 'foobar' safe while catching any-case 'oob' at the
    # name start ('oob-spine-01'), middle or end.
    if re.search(r"\boob\b", names, re.IGNORECASE):
        if sheet_ctype in ("compute", "converged"):
            return "oob", "eth"
    if (sheet_ntype == "ib" and not infiniband
            and _ETHERNET_PORT_RE.match(sport) and _ETHERNET_PORT_RE.match(dport)):
        return sheet_ctype, "eth"
    return sheet_ctype, sheet_ntype


def _is_placeholder_name(name):
    low = name.strip().lower()
    if low in _PLACEHOLDER_NAMES:
        return True
    return any(marker in low for marker in _PLACEHOLDER_MARKERS)


# ---------------------------------------------------------------------------
# Workbook -> canonical dict
# ---------------------------------------------------------------------------

def _cell(values, col_map, key):
    idx = col_map.get(key, -1)
    if idx < 0 or idx >= len(values):
        return ""
    return _clean_value(values[idx])


def _set_optional(record, key, value):
    # Never create a shared physical group from missing or placeholder IDs.
    if key in PATH_FIELDS and (_is_placeholder_name(value) or value.lower() in {"unknown", "tbc"}):
        return
    if value:
        record[key] = value


def _parse_sheet(sheet_name, rows, section):
    """Parse one data sheet. Returns (records, warnings) or (None, None) if not a data tab."""
    header_idx, col_map = sniff_header(rows)
    if header_idx < 0:
        return None, None

    sheet_ctype, sheet_ntype = _classify_sheet(sheet_name, section)
    infiniband = bool(_INFINIBAND_SHEET_RE.search(sheet_name))
    records = []
    warnings = []
    unresolved_count = 0
    dated = []          # rows where a date stands for a port, a name, a rack or a unit
    last_bundle = ("", -10)  # (bundle_id, row_number) for merged-cell forward fill
    above = getattr(rows, "above", {})

    def name_the_rest(row_idx):
        """Say which columns of this header are not read."""
        headings = rows[row_idx]
        left = _not_read(headings, rows[row_idx - 1] if row_idx else [], col_map)
        if _second_table(headings, col_map):
            text = ("sheet '%s': a second cabling table stands to the right of the first one and is not read; "
                    "put it below, or on a sheet of its own" % sheet_name)
        elif left:
            ends = tuple("'%s'" % _clean_value(headings[col_map[key]])
                         for key in ("source_name", "source_port", "dest_name", "dest_port"))
            text = "sheet '%s': %s %s not read. A row is one cable, from %s %s to %s %s" % (
                (sheet_name, ", ".join(left[:8]), "are" if len(left) > 1 else "is") + ends)
        else:
            return
        if text not in warnings:
            warnings.append(text)

    def refuse(row_idx):
        """Say which table of the sheet is not read, and from which row on."""
        warnings.append("sheet '%s', row %d: has device and port columns (%s) but the two ends of a cable were not "
                        "recognised; the rows below it are skipped"
                        % (sheet_name, row_idx + 1, ", ".join(str(raw).strip() for raw in rows[row_idx] if str(raw or "").strip())))

    for row_idx in range(header_idx):
        if rows[row_idx] and _map_header_row(rows[row_idx], rows[row_idx - 1] if row_idx else []) is None:
            refuse(row_idx)
    name_the_rest(header_idx)
    name_columns = col_map["source_name"], col_map["dest_name"]

    def cell(row_idx, key):
        values, column = rows[row_idx], col_map.get(key, -1)
        value = values[column] if 0 <= column < len(values) else None
        if isinstance(value, DateCell):
            return value
        # A device that is written once beside all of its cables
        if not _clean_value(value) and key.endswith(("_name", "_rack", "_ru")) and (row_idx, column) in above:
            top = rows[above[row_idx, column]]
            value = top[column] if column < len(top) else None
        return _clean_value(value)

    for row_idx in range(header_idx + 1, len(rows)):
        values = rows[row_idx]
        if not values:
            continue
        record = {key: cell(row_idx, key) for key in BASE_FIELDS}
        has_date = [key for key, value in record.items() if isinstance(value, DateCell)]
        record.update((key, "") for key in has_date)
        src_name, dst_name = record["source_name"], record["dest_name"]
        # Repeated header rows inside the sheet (e.g. a second sub-table with
        # its own Source/Dest header). Uses the broader _REHEADER_TOKENS set so
        # terms like "source", "dest", "switch" are caught, while _NAME_TOKENS
        # stays narrow for column-mapping purposes. When the new sub-table has a
        # different column layout, adopt it so subsequent rows parse correctly.
        old_columns = _norm_header(src_name) in _REHEADER_TOKENS or _norm_header(dst_name) in _REHEADER_TOKENS
        headed = [_norm_header(name) in _REHEADER_TOKENS or _worded_column(name)[1] == "name" for name in (src_name, dst_name)]
        # A second table can shift both name columns. Only a complete
        # header elsewhere in the row can replace the current column map.
        # It stands behind an empty row, or has a port where the devices were;
        # "TBD | TBD | Server | NIC" is a cable that is not planned yet.
        half = _half_a_cabling_header(values, addresses=True) and (
            not any(map(_clean_value, rows[row_idx - 1] or ())) or any(
                _worded_column(name)[1].endswith("port") for name in (src_name, dst_name)))
        if (not col_map or any(headed) or half
                or any(_norm_header(value) in _NAME_TOKENS
                       or _squash_header(value).endswith(("name", "nme")) for value in values)):
            new_map = _map_header_row(values, rows[row_idx - 1] if row_idx > 0 else [])
            # A table of something else, such as the VLAN of each port. Switch 1 and Port 5 are no headings
            if not new_map and half and not re.search(r"(?<!ipv)\d", " ".join(map(_norm_header, values))) and not (
                    all(headed) and not _OTHER_WORDS & set(_norm_header(record["source_port"] + " " + record["dest_port"]).split())):
                new_map = None
            if new_map:
                col_map = new_map
                name_the_rest(row_idx)
            elif new_map is None:
                col_map = {}        # the rows below belong to it, not to the table above
                refuse(row_idx)
            if new_map or new_map is None or old_columns:
                continue
        # Section banner: a row merged horizontally echoes the same text into
        # every cell. Skip it when both name columns are identical and ports are
        # empty (or contain the same echoed text).
        if src_name and src_name == dst_name:
            if {record["source_port"], record["dest_port"]} <= {"", src_name}:
                continue
        src_ph, dst_ph = _is_placeholder_name(src_name), _is_placeholder_name(dst_name)
        if src_ph and dst_ph:
            continue  # neither endpoint usable: furniture/blank row

        row_number = row_idx + 1
        ctype, ntype = _classify_row(record, sheet_ctype, sheet_ntype, infiniband)
        record["connection_type"] = ctype
        record["sheet_name"] = sheet_name
        record["network_type"] = ntype
        record["row_number"] = row_number
        for key in OPTIONAL_FIELDS:
            if key in col_map:
                _set_optional(record, key, _cell(values, col_map, key))
        # Bundle IDs live in merged cells: forward-fill across contiguous rows
        if "bundle_id" in col_map:
            if record.get("bundle_id"):
                last_bundle = (record["bundle_id"], row_number)
            elif last_bundle[0] and row_number == last_bundle[1] + 1:
                record["bundle_id"] = last_bundle[0]
                last_bundle = (last_bundle[0], row_number)
        if src_ph or dst_ph or _is_placeholder_name(record["source_port"]) or _is_placeholder_name(record["dest_port"]):
            record["unresolved"] = True
            if not has_date:
                unresolved_count += 1
        if has_date:
            dated.append(row_number)
        records.append(record)

    # "Server | NIC 1 | ToR 1 | Server | NIC 2 | ToR 2": one device twice, and no cable
    if records and not any(_worded_column(rows[header_idx][col])[0] for col in name_columns) and all(
            record["source_name"].lower() == record["dest_name"].lower() for record in records):
        return None, None

    if unresolved_count:
        warnings.append(
            "sheet '%s': %d row(s) with unresolved peer (tbd/customer-provided/blank); "
            "kept but excluded from link-truth outputs" % (sheet_name, unresolved_count)
        )
    if dated:
        warnings.append(
            "sheet '%s': Excel has made a date of a port, a rack or a unit, such as 1/1 or 1-8, in %d row(s) (%s%s); "
            "they are read as blank. Format the column as Text and type them again"
            % (sheet_name, len(dated), ", ".join(str(row) for row in dated[:8]), ", ..." if len(dated) > 8 else "")
        )
    return records, warnings


def cable_device_key(records):
    """Only fold FQDNs with a unique first label for cable identity."""
    names = (record.get(side + "_name", "") for record in records for side in ("source", "dest"))
    return _breakout_device_key(names)


def _cable_key(record, device_key):
    """One cable, whichever end a sheet lists first."""
    a = (device_key(record.get("source_name")), _port_key(record.get("source_port")))
    b = (device_key(record.get("dest_name")), _port_key(record.get("dest_port")))
    return (a, b) if a <= b else (b, a)


def _reconcile_network(rows, conflicts, compute_sheets=()):
    """Keep the same network for a cable regardless of which copy survives.

    `conflicts` collects the cables of each outcome for _conflict_warnings.
    `compute_sheets` stand below the compute divider tab of their workbook.
    """
    if len(rows) < 2 or len({row["network_type"] for row in rows}) == 1:
        return

    def names_network(row):
        sheet = row.get("sheet_name")
        return row["connection_type"] != "general" and (
            row["network_type"] != "ib" or not sheet or sheet in compute_sheets
            or bool(_NAMED_COMPUTE_SHEET_RE.search(sheet)))

    sources = sorted("'%s' row %s (%s)" % (r.get("sheet_name") or "JSON", r.get("row_number", "?"), r["network_type"])
                     for r in rows)
    # A generic tab defaults to Ethernet. A named network provides better
    # evidence. Two named networks that disagree leave only the full scope.
    explicit = [row for row in rows if names_network(row)]
    if not explicit:
        network, connection = "eth", "general"
        choice = "using eth. Name a tab with InfiniBand cables IB, NDR or XDR"
    elif len({row["network_type"] for row in explicit}) == 1:
        network = explicit[0]["network_type"]
        connection = explicit[0]["connection_type"]
        choice = "using " + network
    else:
        network, connection = "unknown", "general"
        choice = "included in full scope only"
    example, cables, sheets = conflicts.setdefault(choice, (" and ".join(sources), [], set()))
    cables.append(rows)
    sheets.update(r.get("sheet_name") or "JSON" for r in rows)
    for row in rows:
        row["network_type"] = network
        row["connection_type"] = connection


def _conflict_warnings(conflicts):
    """One warning per outcome: a master tab repeats every cable of its parts."""
    return ["network type conflict for the same cable on %s%s, %s" % (
        example, " (and %d more on %d sheets)" % (len(cables) - 1, len(sheets)) if len(cables) > 1 else "", choice)
            for choice, (example, cables, sheets) in conflicts.items()]


def _reconcile_path(rows, warnings):
    """Keep an explicit route even if only a repeated master sheet has it."""
    if len(rows) < 2 or any(row.get("unresolved") for row in rows):
        return
    path = {}
    for key in PATH_FIELDS:
        labels = {str(row[key]) for row in rows if row.get(key)}
        if len(labels) > 1:
            # Never combine the port of one route with another box.
            first = rows[0]
            warnings.append("conflicting physical paths for %s %s to %s %s, path omitted"
                            % (first.get("source_name", ""), first.get("source_port", ""),
                               first.get("dest_name", ""), first.get("dest_port", "")))
            for row in rows:
                for field in PATH_FIELDS:
                    row.pop(field, None)
            return
        if labels:
            path[key] = labels.pop()
    for row in rows:
        row.update(path)


def _reconciled_records(records, warnings, *, device_key=None):
    """Resolve duplicate networks and routes in JSON, including stored designs.

    Keep the rows for duplicate diagnostics. Only conflicting copies need
    changing, and reading a design must never rewrite the caller's records.
    """
    records = list(records)
    if (len({r.get("network_type") or "eth" for r in records}) < 2
            and not any(key in r for r in records for key in PATH_FIELDS)):
        return records
    device_key = device_key or cable_device_key(records)
    groups = {}
    for i, record in enumerate(records):
        if not record.get("unresolved"):
            groups.setdefault(_cable_key(record, device_key), []).append(i)
    conflicts = {}
    for indices in groups.values():
        if len(indices) < 2:
            continue
        rows = []
        for i in indices:
            row = records[i] = dict(records[i])
            row["network_type"] = row.get("network_type") or "eth"
            row["connection_type"] = row.get("connection_type") or "general"
            rows.append(row)
        _reconcile_network(rows, conflicts)
        _reconcile_path(rows, warnings)
    warnings.extend(_conflict_warnings(conflicts))
    return records


def _repeating_sheets(sheets, warnings, compute_sheets=()):
    """Names of the sheets whose every cable is listed on other sheets.

    A workbook often carries a master or summary tab beside the tabs it was
    made from. Counted with them, every cable is there twice. The largest
    sheet is judged first, so the master goes and its parts stay. For equal
    sets drop a named master or summary before the individual tab. Keep the
    earlier copy otherwise.
    """
    keys, copies, order = {}, {}, {}
    # Distinct cabling tabs can describe two managed devices such as
    # "leaf" and "leaf.east". Only a labelled master/summary can abbreviate
    # a detail row, and only if a single detail cable matches that alias.
    def exact(name):
        return str(name or "").strip().casefold()

    summaries = {name for name, _, _ in sheets
                 if re.search(r"\b(master|summary)\b", name, re.IGNORECASE)}
    aliases = {}
    if summaries:
        device_key = cable_device_key(record for _, rows, _ in sheets for record in rows)
        for name, rows, _ in sheets:
            if name not in summaries:
                for row in rows:
                    aliases.setdefault(_cable_key(row, device_key), set()).add(_cable_key(row, exact))
    for index, (name, records, _) in enumerate(sheets):
        cables = keys[name] = set()
        for record in records:
            cable = _cable_key(record, exact)
            if name in summaries:
                matches = aliases.get(_cable_key(record, device_key), ())
                if len(matches) == 1:
                    cable = next(iter(matches))
            cables.add(cable)
            copies.setdefault(cable, []).append(record)
        order[name] = (-len(cables), name not in summaries, -index)
    listed, conflicts = {}, {}
    for cable, rows in copies.items():
        listed[cable] = len({row["sheet_name"] for row in rows})
        _reconcile_network(rows, conflicts, compute_sheets)
        _reconcile_path(rows, warnings)
    warnings.extend(_conflict_warnings(conflicts))
    repeating = set()
    for name in sorted(keys, key=order.get):
        cables = keys[name]
        if cables and all(listed[cable] > 1 for cable in cables):
            repeating.add(name)
            for cable in cables:
                listed[cable] -= 1
    return repeating


def parse_workbook(path):
    """Parse a P2P workbook into the canonical dict."""
    path = Path(path)
    sheets = []
    skipped = []
    unread = []
    addressed = []
    hidden = []
    section = None
    compute_sheets = set()
    for sheet_name, rows in iter_workbook_sheets(path):
        records, sheet_warnings = _parse_sheet(sheet_name, rows, section)
        if records and rows.hidden:
            # Old cables, as a rule, and an error in one names a sheet that nobody sees.
            skipped.append(sheet_name)
            hidden.append((sheet_name, len(records)))
            continue
        if records is None:
            skipped.append(sheet_name)
            divider = _section_for_sheet(sheet_name)
            if divider:
                section = divider
            header = _unread_cabling_header(rows)
            if header:
                unread.append((sheet_name, header))
            elif not rows.hidden:
                addressed.append((sheet_name, _cabling_header_with_addresses(rows)))
            continue
        sheets.append((sheet_name, records, sheet_warnings))
        if section and section[0] == "compute":
            compute_sheets.add(sheet_name)

    connections = []
    warnings = []
    if not sheets:
        # Said first: a caller that shows a few warnings must show this one.
        warnings.append(
            "no cabling sheet was recognised in this workbook (%d sheet(s) skipped): a cabling sheet "
            "names a device and a port for each end of a cable, as Source/Dest Name and Port or as "
            "Name and Port twice" % len(skipped)
        )
        for sheet_name, columns in addressed:
            if columns:
                warnings.append(
                    "sheet '%s' names both ends of a cable, and with its address column(s) %s it counts as "
                    "an address plan. Without them it is read as cabling"
                    % (sheet_name, ", ".join("'%s'" % column for column in columns[:4]))
                )
    repeating = _repeating_sheets(sheets, warnings, compute_sheets)
    for sheet_name, records, sheet_warnings in sheets:
        if sheet_name in repeating:
            skipped.append(sheet_name)
            warnings.append(
                "sheet '%s': all %d cable(s) are also on other sheets (a master or summary tab); "
                "not counted twice" % (sheet_name, len(records))
            )
            continue
        if not records:
            warnings.append("sheet '%s': data header found but no connection rows" % sheet_name)
        connections.extend(records)
        warnings.extend(sheet_warnings)
    for sheet_name, count in hidden:
        warnings.append("sheet '%s' is hidden in the workbook: its %d cable(s) are left out. "
                        "Unhide it in Excel if they belong to the plan" % (sheet_name, count))
    for sheet_name, header in unread:
        shown = ", ".join(header[:12]) + (", ..." if len(header) > 12 else "")
        warnings.append(
            "sheet '%s': has device and port columns (%s) but the two ends of a cable were not "
            "recognised; skipped" % (sheet_name, shown)
        )
    return {
        "format": CANONICAL_FORMAT,
        "source_file": path.name,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "total_connections": len(connections),
        "connections": connections,
        "skipped_sheets": skipped,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Artifact ingestion (p2p-parser connections.json) + generic loader
# ---------------------------------------------------------------------------

def _normalize_record(raw, default_ctype=""):
    record = {}
    for key in BASE_FIELDS:
        record[key] = _clean_value(raw.get(key, ""))
    record["connection_type"] = str(raw.get("connection_type") or default_ctype or "general")
    record["sheet_name"] = str(raw.get("sheet_name") or "")
    record["network_type"] = str(raw.get("network_type") or "eth")
    if raw.get("row_number") is not None:
        record["row_number"] = raw["row_number"]
    for key in OPTIONAL_FIELDS:
        if key in PATH_FIELDS and isinstance(raw.get(key), (dict, list, bool)):
            continue
        if key in raw:
            _set_optional(record, key, _clean_value(raw[key]))
    if raw.get("unresolved") or any(
        _is_placeholder_name(record[key])
        for key in ("source_name", "dest_name", "source_port", "dest_port")
    ):
        record["unresolved"] = True
    return record


def _normalize_parsed_json(data, source_name=""):
    """Normalize a parsed dict/list (canonical or p2p-parser artifact) to canonical."""
    if isinstance(data, list):
        records = [_normalize_record(r) for r in data if isinstance(r, dict)]
        base = {}
    elif isinstance(data, dict):
        base = data
        if isinstance(data.get("connections"), list):
            records = [_normalize_record(r) for r in data["connections"] if isinstance(r, dict)]
        elif isinstance(data.get("connections_by_type"), dict):
            # p2p-parser artifact layout: {connection_type: [records]}
            records = []
            for ctype, recs in data["connections_by_type"].items():
                if not isinstance(recs, list):
                    continue
                for raw in recs:
                    if isinstance(raw, dict):
                        records.append(_normalize_record(raw, default_ctype=str(ctype)))
        else:
            raise ValueError("unrecognized connections JSON layout (no 'connections' or 'connections_by_type')")
    else:
        raise ValueError("unsupported connections payload type: %s" % type(data).__name__)
    warnings = list(base.get("warnings") or [])
    records = _reconciled_records(records, warnings)
    return {
        "format": str(base.get("format") or CANONICAL_FORMAT),
        # _source_file: the name the design was uploaded with, in its published copy
        "source_file": str(base.get("_source_file") or base.get("source_file") or source_name),
        "generated_at": str(base.get("generated_at") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
        "total_connections": len(records),
        "connections": records,
        "skipped_sheets": list(base.get("skipped_sheets") or []),
        "warnings": warnings,
    }


def load_connections(path_or_json):
    """Load P2P connections from a workbook path, a connections.json path,
    a JSON string, or an already-parsed dict/list. Returns the canonical dict."""
    if isinstance(path_or_json, (dict, list)):
        return _normalize_parsed_json(path_or_json)
    text = str(path_or_json).strip()
    if text.startswith("{") or text.startswith("["):
        return _normalize_parsed_json(json.loads(text))
    path = Path(text)
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm", ".xltx", ".xltm"):
        return parse_workbook(path)
    if suffix == ".json":
        with open(path, "r", encoding="utf-8") as fh:
            return _normalize_parsed_json(json.load(fh), source_name=path.name)
    raise ValueError("unsupported P2P input: %s (expected .xlsx/.xlsm/.json)" % path)


# ---------------------------------------------------------------------------
# Query helpers (Ask-AI wiring)
# ---------------------------------------------------------------------------

def _records_of(conns):
    if isinstance(conns, dict):
        return conns.get("connections") or []
    return conns or []


def _device_name(name):
    return str(name or "").strip().lower().removesuffix(".")


def _device_keys(name):
    low = _device_name(name)
    keys = {low}
    if "." in low:
        keys.add(low.split(".", 1)[0])  # FQDN -> short name
    return keys


# Some cabling workbooks write the breakout separator as a hyphen: '64-2' is
# '64/2' and '31-2-1' is '31/2/1'. Only a port made of numbers alone is read
# this way; 'BF3-1' or '(TAN)1-1' stay as written.
_HYPHEN_PORT_RE = re.compile(r"^\d+(?:-\d+){1,2}$")


def _written_port(port):
    """A design port as written: cleaned, lowercase, without spaces."""
    return _clean_value(port).lower().replace(" ", "")


def _port_text(port):
    """The spelling the readers of a design port compare: _written_port() with
    the hyphen form of a breakout turned into the slash one."""
    p = _written_port(port)
    if _HYPHEN_PORT_RE.match(p):
        return p.replace("-", "/")
    return p


def _port_aliases(port):
    """Tolerant port aliases: '41/1' <-> 'swp41s0', '41' <-> 'swp41', float artifacts.

    Includes the three-part port/cage/split notation some P2P workbooks use:
    '3/1/2' = port 3, cage 1, split 2 (1-based) <-> 'swp3s1'. The hyphen
    spelling of both ('41-1', '3-1-2') reads as the slash one and stays an
    alias itself.
    """
    p = _port_text(port)
    if not p:
        return set()
    aliases = {p, _written_port(port)}
    m = re.match(r"^swp(\d+)s(\d+)$", p)
    if m:
        aliases.add("%s/%d" % (m.group(1), int(m.group(2)) + 1))
        aliases.add("%s/1/%d" % (m.group(1), int(m.group(2)) + 1))
    m = re.match(r"^swp(\d+)$", p)
    if m:
        aliases.add(m.group(1))
        aliases.add(m.group(1) + "/1")
        aliases.add(m.group(1) + "/1/1")
    m = re.match(r"^(\d+)/(\d+)$", p)
    if m:
        aliases.add("swp%ss%d" % (m.group(1), int(m.group(2)) - 1))
        if m.group(2) == "1":
            aliases.add("swp" + m.group(1))
    m = re.match(r"^(\d+)/(\d+)/(\d+)$", p)
    if m:
        # Without group context the breakout mode (2x/4x/8x, p2p-parser's
        # formula family) is ambiguous: accept every candidate lane. Use
        # resolve_port_map() when the whole design is available.
        x, y, z = m.group(1), int(m.group(2)), int(m.group(3))
        for lane in {y - 1, z - 1, (y - 1) * 2 + (z - 1), (y - 1) * 4 + (z - 1)}:
            aliases.add("swp%ss%d" % (x, lane))
        aliases.add("%s/%d" % (x, z))
        if y == 1 and z == 1:
            aliases.add("swp" + x)
    if re.match(r"^\d+$", p):
        aliases.add("swp" + p)
    return aliases


def _port_key(port):
    """Canonical single key for dedup: the two-part 'X/Y' slash form.

    Alias-equivalent spellings must collide: 'swpXsY' -> 'X/(Y+1)', and whole
    ports 'swpX'/'X' -> 'X/1' (lane 1 of an unsplit port, matching
    _port_aliases). Two-part 'X/Y' is kept as-is; three-part 'X/Y/Z' is kept
    unchanged because the breakout mode is ambiguous without group context.
    """
    p = _port_text(port)
    if not p:
        return ""
    m = re.match(r"^swp(\d+)s(\d+)$", p)
    if m:
        return "%s/%d" % (m.group(1), int(m.group(2)) + 1)
    m = re.match(r"^(?:swp)?(\d+)$", p)
    if m:
        return m.group(1) + "/1"
    return p


# Sub-port counts a breakout can give (per group or per port): a cage is
# split 2x, 4x or 8x, never wider.
_BREAKOUT_STEPS = (1, 2, 4, 8)


def _breakout_step(count):
    """Smallest breakout size holding `count` sub-ports; 0 when none does."""
    for step in _BREAKOUT_STEPS:
        if step >= count:
            return step
    return 0


# The LLDP stage rewrites its neighbour sidecar on every run. Past this age
# the stage has stopped publishing and the port list no longer describes the
# switches; a stamp further ahead than the second value is a clock fault and
# the file time dates the file instead (the rule nfa/duplicate_analyzer.py
# applies to the same file).
LIVE_PORTS_MAX_AGE_SEC = 24 * 3600
LIVE_PORTS_MAX_AHEAD_SEC = 2 * 3600


def design_live_ports(live_ports, device_aliases=None):
    """Live interface inventory that design labels can look up.

    live_ports is {live device name: interface names} (the 'ports' section of
    lldp_neighbors.json works as is). P2P workbooks often label a switch
    differently from its hostname, so every {lower(designLabel): liveName}
    display alias also gets the inventory of the switch it names.
    """
    if not isinstance(live_ports, dict) or not live_ports:
        return None
    device_key = _breakout_device_key((), live_ports)
    by_key = {device_key(name): ports for name, ports in live_ports.items()}
    merged = dict(live_ports)
    for label, real in (device_aliases or {}).items():
        key = device_key(real)
        if key in by_key:
            merged.setdefault(label, by_key[key])
    return merged


def _wiring_matches(path, sidecar):
    """Header contract of lldp_report.matches_lldp_scan for standalone web tools."""
    try:
        with Path(path).with_name("lldp_results.ini").open(encoding="utf-8") as handle:
            created, marker = handle.readline(128).strip(), handle.readline(128).strip()
    except FileNotFoundError:
        return "scan_id" not in sidecar
    except (OSError, UnicodeError):
        return False
    if created != f"Created on {sidecar.get('created')}":
        return False
    if "scan_id" in sidecar:
        scan_id = sidecar["scan_id"]
        return (isinstance(scan_id, str) and bool(re.fullmatch("[0-9a-f]{32}", scan_id))
                and marker == "# NFA LLDP scan: " + scan_id)
    return not marker.startswith("# NFA LLDP scan")


def load_live_ports(path, device_aliases=None, now=None, *, warnings=None):
    """Live interface inventory for resolve_port_map() from the LLDP neighbour
    sidecar (lldp-results/lldp_neighbors.json): its 'ports' section,
    {device: {interface name: attributes}}, one entry per collected port,
    re-keyed through design_live_ports() when display aliases are given.

    None when the file is missing, unreadable, malformed, without ports or
    stale, so a caller then gets exactly the inventory-free resolution.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            sidecar = json.load(handle)
        written = Path(path).stat().st_mtime
    except (OSError, ValueError, RecursionError):
        return None
    ports = sidecar.get("ports") if isinstance(sidecar, dict) else None
    if not isinstance(ports, dict) or not ports:
        return None
    if not _wiring_matches(path, sidecar):
        if warnings is not None:
            warnings.append("Live port data does not match the current Wiring scan. "
                            "Breakout widths use the design only. Run LLDP again to verify them.")
        return None
    now = time.time() if now is None else now
    try:
        # 'created' is the local wall clock of the LLDP run.
        created = time.mktime(time.strptime(
            str(sidecar.get("created")), "%Y-%m-%d %H-%M-%S"))
    except (ValueError, OverflowError):
        created = written
    if created - now > LIVE_PORTS_MAX_AHEAD_SEC:
        created = written
    if not -LIVE_PORTS_MAX_AHEAD_SEC <= now - created <= LIVE_PORTS_MAX_AGE_SEC:
        return None
    return design_live_ports(ports, device_aliases)


def _breakout_device_key(names, live_names=()):
    """key(name) for the breakout fit, built over the known device names.

    A short name can stand for one FQDN. When two sites use the same
    label, even a third device bearing that label cannot merge the sites.
    An unknown FQDN must not match another site's unique short alias.
    """
    # Independent live entries override the design's spelling shortcuts.
    # A lone live short name may still identify a single FQDN in a workbook.
    live = {_device_name(name) for name in live_names}
    claims = {}
    for low in live:
        if "." in low:
            short = low.split(".", 1)[0]
            owners = claims.setdefault(short, set())
            owners.add(low)
            if short in live:
                owners.add(short)
    for name in names:
        low = _device_name(name)
        if "." in low:
            claims.setdefault(low.split(".", 1)[0], set()).add(low)

    def key(name):
        low = _device_name(name)
        if "." not in low:
            return low
        short = low.split(".", 1)[0]
        owners = claims.get(short)
        return short if not owners or (len(owners) == 1 and low in owners) else low
    return key


class _DevicePortMap(dict):
    """Preserve the device identity rule used when indexing a design."""

    def __init__(self, device_key):
        super().__init__()
        self.device_key = device_key
        self.stacks = set()         # see is_stack_port()


def _index_keys(index, name):
    if isinstance(index, _DevicePortMap):
        return (index.device_key(name),)
    return _ordered_device_keys(name)


def is_stack_port(resolved, name, port):
    """True for 1/0/24, the port of a stack of Catalyst switches, which they call Gi1/0/24.

    That such a device is meant, and no breakout that somebody counts from 0, shows a port
    above eight: no port of a Cumulus switch has more lanes.
    """
    return bool(re.fullmatch(r"\d+/0+/0*[1-9]\d*", _port_text(port))) and any(
        key in resolved.stacks for key in _index_keys(resolved, name))


def design_device_key(conns, live_ports=None):
    """key(name) telling the devices of a design apart: _breakout_device_key
    over every endpoint name of the design and every device of the live
    inventory. The keys of resolve_port_map() are made with it."""
    return _breakout_device_key(
        (record.get(side + "_name", "") for record in _records_of(conns)
         if isinstance(record, dict) for side in ("source", "dest")),
        live_ports if isinstance(live_ports, dict) else ())


def _live_port_index(live_ports, device_key=None):
    """{device_key: {port number: highest live sub-port index}} from a live
    interface inventory {device: interface names}; -1 = swpX itself is live
    (unsplit). Names other than swpX / swpXsN are ignored. device_key is the
    _breakout_device_key() function of the fit."""
    index = {}
    if not isinstance(live_ports, dict):
        return index
    if device_key is None:
        device_key = _breakout_device_key((), live_ports)
    for name, ports in live_ports.items():
        dev = device_key(name)
        if not dev or not isinstance(ports, (dict, list, tuple, set, frozenset)):
            continue
        per_port = index.setdefault(dev, {})
        for port in ports:
            m = re.match(r"^swp(\d+)(?:s(\d+))?$", str(port).strip().lower())
            if not m:
                continue
            sub = -1 if m.group(2) is None else int(m.group(2))
            base = int(m.group(1))
            per_port[base] = max(per_port.get(base, -1), sub)
    return index


def _subs_per_group(own_y, own_z, live_top, device_z):
    """(sub-ports per group, evidence, other widths) for one three-part port.

    own_y / own_z are the highest group and sub the port's own rows use,
    live_top the highest live sub-port index of swpX (None = no inventory,
    -1 = unsplit) and device_z the widest sub of any three-part port on the
    device. Evidence is 'rows', 'live' or 'device'. Other widths are the
    sub-ports per group the same live port gives when the design counts more
    groups than its rows show (see below); empty when the evidence is firm.
    """
    if own_y == 1:
        return own_z, "rows", ()  # every row sits in group 1: lane = Z-1 for any width
    groups = _breakout_step(own_y)
    fitting = [w for w in _BREAKOUT_STEPS
               if groups and w >= own_z and groups * w <= _BREAKOUT_STEPS[-1]]
    if len(fitting) == 1:
        return fitting[0], "rows", ()
    # A live sub-port swpXsN proves at least N+1 sub-ports; the inventory may
    # be partial (LLDP report rows), so the count is the highest index seen
    # rounded up to a breakout size, never the number of names.
    total = _breakout_step(live_top + 1) if live_top is not None and live_top >= 0 else 0
    if total and groups and total % groups == 0 and total // groups >= own_z:
        # The live count settles the width only for the groups the rows
        # show. Rows reaching group 2 of a port with 4 or 8 sub-ports are two
        # groups of two/four (the documented notation, used here) or the
        # first legs of a design written with one group per leg.
        others = tuple(total // more for more in _BREAKOUT_STEPS
                       if more > groups and total % more == 0
                       and total // more >= own_z)
        return total // groups, "live", others
    return device_z, "device", ()


def _fit_breakout_ports(conns, live_ports=None):
    """Resolve every named three-part port -> (resolved map, per-port fits).

    One fit per device+port: device (label), device_key, port (number), rows
    [(group, sub, design text)], groups / subs (highest the port's own rows
    use), width (subs per group used), source ('rows' | 'live' | 'device'),
    device_width, other_widths (see _subs_per_group) and guessed: True when
    the names of the rows beyond group 1 rest on a width nothing proves (it
    was borrowed from another port, or the live sub-ports fit another group
    count as well). ai_generate.validate_p2p reports on them.
    """
    groups = {}
    device_max_z = {}
    labels = {}
    records = [record for record in _records_of(conns) if isinstance(record, dict)]
    device_key = design_device_key(conns, live_ports)
    for record in records:
        for side in ("source", "dest"):
            name = record.get(side + "_name", "")
            port = _port_text(record.get(side + "_port", ""))
            m = re.match(r"^(\d+)/(\d+)/(\d+)$", port)
            if not name or not m:
                continue
            dev = device_key(name)
            if not dev:
                continue
            labels.setdefault(dev, str(name).strip())
            group = groups.setdefault((dev, int(m.group(1))), set())
            group.add((int(m.group(2)), int(m.group(3)), port))
            device_max_z[dev] = max(device_max_z.get(dev, 1), int(m.group(3)))
    live = _live_port_index(live_ports, device_key)
    resolved = _DevicePortMap(device_key)
    resolved.stacks.update(dev for (dev, _x), entries in groups.items()
                           if any(not y and z > _BREAKOUT_STEPS[-1] for y, z, _port in entries))
    fits = []
    for (dev, x), entries in groups.items():
        own_y = max(entry[0] for entry in entries)
        own_z = max(entry[1] for entry in entries)
        # 1/0/24 and 1/1/48 are the unit, the slot and the port of another make: no port has
        # a lane 0 or more than eight of them
        if max(own_y, own_z) > _BREAKOUT_STEPS[-1] or any(0 in entry[:2] for entry in entries):
            continue
        live_top = live.get(dev, {}).get(x)
        # Sub-ports per group are decided per port: by the port's own rows
        # when only one breakout fits them, else by the live sub-ports of
        # swpX, and only then by the widest three-part port of the device (a
        # port may leave trailing lanes uncabled: 3/1/1 + 3/2/1 next to a port
        # reaching sub 4 still means lanes s0 and s4).
        width, source, others = _subs_per_group(
            own_y, own_z, live_top, device_max_z[dev])
        # An unsplit port written X/1/1: the switch has swpX, not swpXs0.
        whole = live_top == -1 and own_y == 1 and own_z == 1
        for y, z, port in entries:
            resolved[(dev, port)] = (
                "swp%d" % x if whole
                else "swp%ds%d" % (x, (y - 1) * width + (z - 1)))
        fits.append({
            "device": labels[dev], "device_key": dev, "port": x,
            "rows": sorted(entries), "groups": own_y, "subs": own_z,
            "width": width, "source": source,
            "device_width": device_max_z[dev],
            "other_widths": list(others),
            "guessed": bool(others) or (source == "device" and width != own_z),
        })
    return resolved, fits


def _guessed_ports(fits):
    """{(device_key, design text)} of the resolved ports whose sub-port name
    is a guess: the rows beyond group 1 of a fit marked guessed."""
    return {(fit["device_key"], port)
            for fit in fits if fit["guessed"]
            for y, _z, port in fit["rows"] if y > 1}


def resolve_port_map(conns, live_ports=None):
    """Group-fitted OS spelling for three-part 'X/Y/Z' design ports.

    'X/Y/Z' = port X, group Y, sub Z (all 1-based). The OS lane is
    s = (Y-1)*W + (Z-1), where W (subs per group) is decided per port, so a
    switch may mix breakout widths:

      1. the port's own rows, when only one breakout fits them (rows
         1/1/1..1/2/4 can only be an 8x split, so 1/2/1 -> swp1s4);
      2. the live interface inventory, when the caller has one: the sub-ports
         of swpX that exist on the switch divided by the groups in use;
      3. the widest sub of any three-part port on the device, as before.

    Rows alone cannot tell a narrow split from a sparsely cabled wide one
    (1/1/1 + 1/2/1 is a 2x port or two legs of a 4x/8x port), which is why
    the inventory outranks the device-wide value. This is p2p-parser's
    breakout formula family (2x_group/2x_sub/4x/8x) in one general form.
    Even the inventory leaves one case open: rows that stop at group 2 of a
    port with 4 or 8 live sub-ports are read as two groups (the family
    above), and the fit is marked guessed because a design written with one
    group per leg would give other names (see _fit_breakout_ports).

    live_ports is {device: interface names} (any iterable of names, or a
    mapping keyed by them such as the 'ports' section of lldp_neighbors.json).
    With it, a port whose only row is X/1/1 and whose swpX is live without
    sub-ports resolves to 'swpX' instead of 'swpXs0'.

    html/lldp.html resolvePortMapJs is the browser mirror: keep both in step.

    Returns {(device_key, port_text): 'swpXsN' | 'swpX'} with device_key
    from _breakout_device_key() (the lowercase short name, or the full name
    of an FQDN that shares its first label with another device) and
    port_text the cleaned lowercase design port. Use resolved_os_port() to
    look an entry up by device name.
    """
    return _fit_breakout_ports(conns, live_ports)[0]


def _resolved_key(resolved, name, port):
    """The resolve_port_map() key of a device name + design port, or None."""
    p = _port_text(port)
    if not p:
        return None
    for key in _index_keys(resolved, name):
        if (key, p) in resolved:
            return (key, p)
    return None


def resolved_os_port(resolved, name, port):
    """Look up a resolve_port_map() entry by any device spelling; '' if absent."""
    key = _resolved_key(resolved, name, port)
    return resolved[key] if key else ""


def _meta_of(record):
    meta = {
        "sheet_name": record.get("sheet_name", ""),
        "network_type": record.get("network_type", ""),
        "connection_type": record.get("connection_type", ""),
    }
    if "row_number" in record and record["row_number"] is not None:
        meta["row_number"] = record["row_number"]
    for key in OPTIONAL_FIELDS:
        if record.get(key):
            meta[key] = record[key]
    return meta


def _entry_of(record, side, peer):
    entry = {
        "device": record.get(side + "_name", ""),
        "port": record.get(side + "_port", ""),
        "rack": record.get(side + "_rack", ""),
        "ru": record.get(side + "_ru", ""),
        "transceiver": record.get(side + "_transceiver", ""),
        "peer_device": record.get(peer + "_name", ""),
        "peer_port": record.get(peer + "_port", ""),
        "peer_rack": record.get(peer + "_rack", ""),
        "peer_ru": record.get(peer + "_ru", ""),
        "peer_transceiver": record.get(peer + "_transceiver", ""),
        "unresolved": bool(record.get("unresolved")),
    }
    entry.update(_meta_of(record))
    return entry


def _ordered_device_keys(name):
    """_device_keys() in input-first order, matching the browser Set."""
    low = _device_name(name)
    if not low:
        return []
    keys = [low]
    if "." in low:
        short = low.split(".", 1)[0]
        if short not in keys:
            keys.append(short)
    return keys


def _ordered_port_aliases(port):
    """_port_aliases() with the caller's exact normalized spelling first."""
    exact = _port_text(port)
    if not exact:
        return []
    return [exact, *sorted(_port_aliases(port) - {exact})]


def build_port_index(conns, live_ports=None):
    """Build the browser-equivalent precise-first device/port design index.

    The first writer of a (device, port) key wins, in this order:

      1. group-fitted OS spellings of three-part ports that rest on evidence;
      2. design ports that need no fitting (OS names, two-part, plain numbers)
         under their tolerant aliases;
      3. group-fitted spellings that are a guess (_guessed_ports): they must
         not take a port from a row that names it outright;
      4. the design text of three-part ports: only the exact text when the
         spelling is firm (its other candidate lanes are other legs of the
         port), every tolerant alias when it is a guess.

    live_ports is the optional live interface inventory of resolve_port_map().
    html/lldp.html buildP2pIndex is the browser mirror: keep both in step.
    """
    resolved, fits = _fit_breakout_ports(conns, live_ports)
    guessed = _guessed_ports(fits)
    entries = []
    reservations = []
    for record in _records_of(conns):
        if not isinstance(record, dict):
            continue
        for side, peer in (("source", "dest"), ("dest", "source")):
            name = record.get(side + "_name", "")
            port = record.get(side + "_port", "")
            if not _ordered_device_keys(name) or not _port_aliases(port):
                continue
            key = _resolved_key(resolved, name, port)
            bucket = reservations if record.get("unresolved") else entries
            bucket.append((
                name,
                port,
                resolved[key] if key else "",
                key in guessed,
                _entry_of(record, side, peer),
            ))

    index = _DevicePortMap(resolved.device_key)

    # A duplicate assignment makes both ends unreliable for the CSV join.
    # A firmly fitted lane is the same endpoint as the written OS port.
    # A guessed width cannot establish ownership of a particular lane.
    def endpoint(name, port):
        key = _resolved_key(resolved, name, port)
        if key and key not in guessed:
            port = resolved[key]
        return index.device_key(name), _port_key(port)

    assigned, conflicts = {}, set()
    for name, port, _, _, entry in entries:
        here = endpoint(name, port)
        peer = endpoint(entry["peer_device"], entry["peer_port"])
        if here in assigned and assigned[here] != peer:
            conflicts.add(here)
        assigned[here] = peer
    if conflicts:
        def usable(entry):
            return (endpoint(entry["device"], entry["port"]) not in conflicts and
                    endpoint(entry["peer_device"], entry["peer_port"]) not in conflicts)
        entries = [row for row in entries if usable(row[-1])]

    def add(name, port, entry):
        device_key = index.device_key(name)
        for port_key in _port_aliases(port):
            index.setdefault((device_key, port_key), entry)

    for name, _port, resolved_port, guess, entry in entries:
        if resolved_port and not guess:
            add(name, resolved_port, entry)
    for name, port, resolved_port, _guess, entry in entries:
        if not resolved_port:
            add(name, port, entry)
    for name, _port, resolved_port, guess, entry in entries:
        if resolved_port and guess:
            add(name, resolved_port, entry)
    for name, port, resolved_port, guess, entry in entries:
        if resolved_port and guess:
            add(name, port, entry)
        elif resolved_port:
            exact = _port_text(port)
            index.setdefault((index.device_key(name), exact), entry)
    # Unresolved rows can describe a spare port but cannot claim an
    # assigned one, even when a conflict suppressed its CSV metadata.
    for name, port, fitted, _guess, entry in reservations:
        if endpoint(name, port) not in assigned:
            add(name, fitted or port, entry)
    return index


def lookup_by_device_port(index, device, port):
    """Return one precise-first entry from build_port_index(), or None."""
    for device_key in _index_keys(index, device):
        for port_key in _ordered_port_aliases(port):
            found = index.get((device_key, port_key))
            if found is not None:
                return found
    return None


def lookup(conns, device, port=None):
    """Design peers for a device (optionally one port), with cable metadata.

    Matching is case/format tolerant: FQDN short names, '41/1' breakout
    notation and swp-style names ('swp41s0') are treated as equivalent.
    """
    device_key = design_device_key(conns)
    wanted = device_key(device)
    want_ports = _port_aliases(port) if port else None
    results = []
    for record in _records_of(conns):
        for side, peer in (("source", "dest"), ("dest", "source")):
            name = record.get(side + "_name", "")
            if not wanted or device_key(name) != wanted:
                continue
            if want_ports is not None and not (_port_aliases(record.get(side + "_port", "")) & want_ports):
                continue
            results.append(_entry_of(record, side, peer))
            break  # one match per record even if device appears on both sides
    return results


def expected_links(conns, network_type=None, *, device_key=None):
    """Deduped, resolved-only design links: [{a_dev, a_port, b_dev, b_port, meta}].

    Unresolved rows (tbd/customer-provided/blank peers) are excluded so this
    can be used as link truth when diffing design vs live LLDP.
    """
    records = _reconciled_records(_records_of(conns), [], device_key=device_key)
    device_key = device_key or cable_device_key(records)
    seen = {}
    for record in records:
        if record.get("unresolved"):
            continue
        if network_type and record.get("network_type") != network_type:
            continue
        a = (record.get("source_name", ""), record.get("source_port", ""))
        b = (record.get("dest_name", ""), record.get("dest_port", ""))
        if not a[0] or not b[0]:
            continue
        key = _cable_key(record, device_key)
        if key in seen:
            continue
        # Keep source->dest orientation from the design sheet
        seen[key] = {
            "a_dev": a[0], "a_port": a[1],
            "b_dev": b[0], "b_port": b[1],
            "meta": _meta_of(record),
        }
    return list(seen.values())


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _print_summary(result):
    print("format:            %s" % result.get("format", ""))
    print("source_file:       %s" % result.get("source_file", ""))
    print("total_connections: %s" % result.get("total_connections", 0))
    per_sheet = {}
    per_class = {}
    unresolved = 0
    for record in result.get("connections", []):
        per_sheet[record.get("sheet_name", "")] = per_sheet.get(record.get("sheet_name", ""), 0) + 1
        ckey = "%s/%s" % (record.get("connection_type", ""), record.get("network_type", ""))
        per_class[ckey] = per_class.get(ckey, 0) + 1
        if record.get("unresolved"):
            unresolved += 1
    print("unresolved rows:   %d" % unresolved)
    print("\nconnections per sheet:")
    for name, count in per_sheet.items():
        print("  %-40s %6d" % (name, count))
    print("\nconnections per type (connection_type/network_type):")
    for name in sorted(per_class):
        print("  %-40s %6d" % (name, per_class[name]))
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
        print("usage: python3 ai_p2p.py <file.xlsx|file.xlsm|connections.json> [--summary]", file=sys.stderr)
        return 2
    try:
        result = load_connections(args[0])
    except (OSError, ValueError, zipfile.BadZipFile, json.JSONDecodeError, ET.ParseError) as exc:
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
