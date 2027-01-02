#!/bin/bash
# Search API - MAC/ARP Table Backend
# Backend for search.html

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

source "$(dirname "$0")/auth-guard.sh"
require_auth

# Load allowlisted config data through the fixed, root-owned parser.  A partial
# upgrade must fail explicitly: silently falling back to the CGI user's HOME
# makes every device lookup use the wrong inventory while still returning 200.
NFA_CONFIG_HELPER="${NFA_CONFIG_HELPER:-/usr/local/bin/nfa-config}"
config_bootstrap_error() {
    echo "Status: 500 Internal Server Error"
    echo "Content-Type: application/json"
    echo ""
    printf '%s\n' '{"success": false, "error": "NFA runtime configuration is unavailable; complete or repair the installation"}'
    exit 0
}
if [[ ! -x "$NFA_CONFIG_HELPER" ]]; then
    config_bootstrap_error
fi
if ! NFA_CONFIG_ASSIGNMENTS=$("$NFA_CONFIG_HELPER" --require-config \
    --require-key NFA_DIR --require-key NFA_USER --require-key WEB_ROOT \
    2>/dev/null); then
    config_bootstrap_error
fi
if ! eval "$NFA_CONFIG_ASSIGNMENTS"; then
    config_bootstrap_error
fi
unset NFA_CONFIG_ASSIGNMENTS

# Set defaults (use $HOME for portable fallback)
NFA_DIR="${NFA_DIR:-$HOME/nfa}"
NFA_USER="${NFA_USER:-$(whoami)}"
SCRIPT_DIR="$(dirname "$(readlink -f "$0")")"

# Export for Python scripts
export NFA_DIR NFA_USER WEB_ROOT

# Tracepath calls its evidence old by the schedules that collect it: the
# tables after two scan intervals, never under 30 minutes, as the Routes page
# does; the LLDP links after the window of the monitoring reports.
scan_interval="${FABRIC_SCAN_MIN_INTERVAL_SECONDS:-300}"
[[ "$scan_interval" =~ ^[0-9]{1,6}$ ]] || scan_interval=300
report_window="${MONITOR_DATA_MAX_AGE_MINUTES:-30}"
[[ "$report_window" =~ ^[0-9]{1,6}$ ]] || report_window=30
scan_max_age=$((10#$scan_interval * 2))
export TRACEPATH_SCAN_MAX_AGE_SECONDS=$((scan_max_age > 1800 ? scan_max_age : 1800))
export TRACEPATH_LLDP_MAX_AGE_SECONDS=$((10#$report_window * 60))

# Output JSON header
echo "Content-Type: application/json"
echo ""

# Parse query string
parse_query() {
    local query="$QUERY_STRING"
    ACTION=$(echo "$query" | grep -oP 'action=\K[^&]*' | head -1)
    DEVICE=$(echo "$query" | grep -oP 'device=\K[^&]*' | head -1 | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))" 2>/dev/null)
    SEARCH=$(echo "$query" | grep -oP 'search=\K[^&]*' | head -1 | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))" 2>/dev/null)
    # Normalize dash (aa-bb-cc-dd-ee-ff) and dot (aabb.ccdd.eeff) MAC notations
    # to the colon format used by bridge fdb / ip neigh output
    if [[ -n "$SEARCH" ]]; then
        SEARCH=$(echo "$SEARCH" | python3 -c '
import re, sys
term = sys.stdin.read().strip()
if re.fullmatch(r"(?:[0-9a-fA-F]{2}-){5}[0-9a-fA-F]{2}", term):
    term = term.replace("-", ":")
elif re.fullmatch(r"(?:[0-9a-fA-F]{4}\.){2}[0-9a-fA-F]{4}", term):
    digits = term.replace(".", "")
    term = ":".join(digits[i:i+2] for i in range(0, 12, 2))
print(term)
' 2>/dev/null)
    fi
}

# Exact-key query parameter lookup.  grep substring extraction lets keys
# overlap (vrf= also matches inside dst_vrf=), so parse the query string with
# a real parser and keep blank values ("vrf=") distinct from missing keys.
get_query_param() {
    printf '%s' "$QUERY_STRING" | python3 -c '
import sys
import urllib.parse

params = urllib.parse.parse_qs(sys.stdin.read(), keep_blank_values=True)
print(params.get(sys.argv[1], [""])[0])
' "$1" 2>/dev/null
}

# Search and the collectors must consume one inventory contract.  Calling the
# canonical parser here keeps type normalization, legacy usernames (for
# example DOMAIN\user and user+tag), validation and error handling identical.
inventory_json() {
    local parser="$NFA_DIR/parse_devices.py"
    local inventory="$NFA_DIR/devices.yaml"
    [[ -f "$parser" && -f "$inventory" ]] || return 1
    python3 "$parser" --format json --file "$inventory"
}

# Resolve SSH target (username@address) from the validated inventory JSON.
# Usage: ssh_target=$(get_ssh_target "$DEVICE")
get_ssh_target() {
    local address="$1"
    local target
    if ! target=$(inventory_json | python3 -c '
import json
import sys

requested = sys.argv[1]
try:
    records = json.load(sys.stdin)
    matches = [record for record in records if record.get("address") == requested]
    if len(matches) != 1:
        raise ValueError("unknown device")
    record = matches[0]
    username = record.get("username", "")
    address = record["address"]
    print(f"{username}@{address}" if username else address)
except (KeyError, TypeError, ValueError, json.JSONDecodeError):
    raise SystemExit(1)
' "$address"); then
        return 1
    fi
    printf '%s\n' "$target"
}

# List devices from the same normalized parser output used by every collector.
list_devices() {
    local records
    if ! records=$(inventory_json 2>/dev/null); then
        if [[ "$(inventory_json 2>&1 >/dev/null)" == "ERROR: No devices found" ]]; then
            printf '%s\n' '{"success": false, "no_devices": true, "error": "No devices yet. Add them under Assets \u2192 Edit Devices."}'
            return
        fi
        printf '%s\n' '{"success": false, "error": "Device inventory is invalid or unavailable"}'
        return
    fi
    printf '%s' "$records" | python3 -c '
import json
import sys

try:
    records = json.load(sys.stdin)
    devices = [
        {"ip": record["address"], "hostname": record["hostname"]}
        for record in records
    ]
    devices.sort(key=lambda item: (item["hostname"].casefold(), item["ip"]))
    print(json.dumps({"success": True, "devices": devices}))
except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
    print(json.dumps({"success": False, "error": f"Invalid device inventory: {exc}"}))
'
}

# Get MAC table from a device
get_mac_table() {
    local device="$1"
    local search="$2"
    
    if [[ -z "$device" ]]; then
        echo '{"success": false, "error": "Device not specified"}'
        return
    fi
    
    # SSH to device using NFA user's SSH keys
    local ssh_target
    if ! ssh_target=$(get_ssh_target "$device"); then
        echo '{"success": false, "error": "Invalid or unknown device"}'
        return
    fi
    local ssh_output
    ssh_output=$(sudo -u "$NFA_USER" timeout 30 ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 -o BatchMode=yes "$ssh_target" '
        # Get bridge FDB (MAC table)
        if ! /usr/sbin/bridge fdb show 2>/dev/null; then
            exit 41
        fi
        echo "---BOND_MAP---"
        # Bond member ports (same "bond:swp1 swp2" format the fabric scan uses)
        # so live results carry the same Physical Ports data as cached results.
        for b in /sys/class/net/*/bonding/slaves; do
            [ -f "$b" ] && echo "$(basename $(dirname $(dirname $b))):$(cat $b)"
        done 2>/dev/null
        exit 0
    ' 2>/dev/null)

    if [[ $? -ne 0 ]]; then
        echo '{"success": false, "error": "Failed to connect to device"}'
        return
    fi

    # Keep SSH output on stdin so device-controlled text is never Python source.
    printf '%s' "$ssh_output" | python3 /dev/fd/3 "$search" 3<<'PYTHON'
import json
import os
import re
import sys

raw = sys.stdin.read()
search = sys.argv[1].lower()
# A MAC address, or a part of one, as other vendors write it: 4d69, 0a8e.54a6, 44-38-39
mac_part = (re.sub(r'[.-]', '', search)
            if re.fullmatch(r'[\da-f.-]{4,17}', search) and re.search(r'[a-f]|^\d\d-\d\d|^\d{4}[.-]\d|^\d{12}$', search) else '')
def in_mac(mac):
    return search in mac.lower() or bool(mac_part) and mac_part in mac.lower().replace(':', '')

# Split FDB output from the bond membership map appended by the remote script.
sections = raw.split('---BOND_MAP---', 1)
output = sections[0]
bond_members = {}
if len(sections) > 1:
    for bond_line in sections[1].strip().split('\n'):
        if ':' not in bond_line:
            continue
        bond_name, members = bond_line.split(':', 1)
        bond_name = bond_name.strip()
        if bond_name and members.strip():
            bond_members[bond_name] = members.strip().split()

entries = []
parse_candidates = 0
parsed_count = 0
malformed_count = 0
for line in output.strip().split('\n'):
    if not line.strip():
        continue
    # Same rule as the cached parser (nfa/fabric-scan.sh MAC section):
    # drop only the switch's own bridge addresses; permanent entries on
    # physical ports stay and are tagged static below.
    if "permanent" in line and "dev br" in line:
        continue
    parse_candidates += 1

    parts = line.split()
    if len(parts) >= 3:
        mac = parts[0]
        # Find interface (usually after 'dev')
        iface = ""
        vlan = ""
        for i, p in enumerate(parts):
            if p == "dev" and i + 1 < len(parts):
                iface = parts[i + 1]
            if p == "vlan" and i + 1 < len(parts):
                vlan = parts[i + 1]

        if not re.fullmatch(r'(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}', mac) or not iface:
            malformed_count += 1
            continue
        parsed_count += 1
        # Skip bridge interface entries (switch's own MACs) — same rule as
        # nfa/fabric-scan.sh, so live and cached results agree.
        if iface.startswith("br"):
            continue

        entry = {
            "mac": mac,
            "interface": iface,
            "vlan": vlan,
            "type": "static" if "permanent" in line else "dynamic"
        }
        if iface in bond_members:
            entry["bond_ports"] = bond_members[iface]

        # Apply search filter
        if search:
            if in_mac(mac) or search in iface.lower() or search in vlan.lower():
                entries.append(entry)
        else:
            entries.append(entry)
    else:
        malformed_count += 1

if parse_candidates and parsed_count == 0:
    print(json.dumps({"success": False, "error": "Unable to parse MAC table response"}))
else:
    limit = len(entries) if os.environ.get("NFA_SEARCH_ALL") else 200
    # The page hides remote EVPN entries (vxlan), which usually outnumber
    # the local ones; rank local entries first so the limit cannot drop them.
    entries.sort(key=lambda entry: entry["interface"].startswith("vxlan"))
    returned = entries[:limit]
    print(json.dumps({
        "success": True,
        "entries": returned,
        "total": len(entries),
        "returned_total": len(returned),
        "limit": limit,
        "truncated": len(returned) < len(entries),
        "complete": malformed_count == 0,
        "partial": malformed_count > 0,
        "warnings": ([f"Skipped {malformed_count} malformed MAC entr{'y' if malformed_count == 1 else 'ies'}"]
                     if malformed_count else []),
    }))
PYTHON
}

# Get ARP table from a device
get_arp_table() {
    local device="$1"
    local search="$2"
    
    if [[ -z "$device" ]]; then
        echo '{"success": false, "error": "Device not specified"}'
        return
    fi
    
    # SSH to device - get ARP entries and interface VRF mappings
    local ssh_target
    if ! ssh_target=$(get_ssh_target "$device"); then
        echo '{"success": false, "error": "Invalid or unknown device"}'
        return
    fi
    local ssh_output
    ssh_output=$(sudo -u "$NFA_USER" timeout 30 ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 -o BatchMode=yes "$ssh_target" '
        # Get ARP table (single query, no duplicates)
        if ! /usr/sbin/ip neigh show 2>/dev/null; then
            exit 41
        fi
        echo "---VRF_MAP---"
        # Get VRF list
        /usr/sbin/ip vrf list 2>/dev/null
        echo "---IFACE_VRF---"
        # Get interface to VRF mappings
        for i in /sys/class/net/*/master; do
            n=$(echo $i | cut -d/ -f5)
            m=$(readlink $i 2>/dev/null | xargs basename 2>/dev/null)
            [ -n "$m" ] && echo "$n $m"
        done
        # The loop above legitimately ends with a failed test when the last
        # interface has no master; that must not look like an SSH failure.
        exit 0
    ' 2>/dev/null)
    
    if [[ $? -ne 0 ]]; then
        echo '{"success": false, "error": "Failed to connect to device"}'
        return
    fi
    
    # Keep SSH output on stdin so device-controlled text is never Python source.
    printf '%s' "$ssh_output" | python3 /dev/fd/3 "$search" 3<<'PYTHON'
import ipaddress
import json
import os
import re
import sys

output = sys.stdin.read()
search = sys.argv[1].lower()
# A MAC address, or a part of one, as other vendors write it: 4d69, 0a8e.54a6, 44-38-39
mac_part = (re.sub(r'[.-]', '', search)
            if re.fullmatch(r'[\da-f.-]{4,17}', search) and re.search(r'[a-f]|^\d\d-\d\d|^\d{4}[.-]\d|^\d{12}$', search) else '')
def in_mac(mac):
    return search in mac.lower() or bool(mac_part) and mac_part in mac.lower().replace(':', '')

# Parse sections. Both delimiters are emitted by the remote command; missing
# delimiters mean the response was incomplete and must not look like an empty
# but successful neighbor table.
if "---VRF_MAP---" not in output or "---IFACE_VRF---" not in output:
    print(json.dumps({"success": False, "error": "Incomplete ARP table response"}))
    raise SystemExit(0)

sections = output.split("---VRF_MAP---", 1)
arp_lines = sections[0].strip().split('\n') if len(sections) > 0 else []

vrf_list = set()
iface_to_vrf = {}

if len(sections) > 1:
    rest = sections[1].split("---IFACE_VRF---")
    # Parse VRF list
    for line in rest[0].strip().split('\n'):
        if line and not line.startswith("Name") and not line.startswith("-"):
            parts = line.split()
            if parts:
                vrf_list.add(parts[0])
    # Parse interface to VRF mappings
    if len(rest) > 1:
        for line in rest[1].strip().split('\n'):
            parts = line.split()
            if len(parts) >= 2:
                iface, master = parts[0], parts[1]
                if master in vrf_list:
                    iface_to_vrf[iface] = master

entries = []
malformed_count = 0
for line in arp_lines:
    if not line.strip():
        continue
    
    parts = line.split()
    if len(parts) < 2:
        malformed_count += 1
        continue

    ip_addr = parts[0]
    try:
        ipaddress.ip_address(ip_addr)
    except ValueError:
        malformed_count += 1
        continue

    mac = ""
    iface = ""
    state = ""
    for i, p in enumerate(parts):
        if p == "dev" and i + 1 < len(parts):
            iface = parts[i + 1]
        if p == "lladdr" and i + 1 < len(parts):
            mac = parts[i + 1]

    if not iface:
        malformed_count += 1
        continue
    # The state is not always the last word: "PERMANENT proto zebra",
    # "extern_learn NOARP proto zebra".
    state = next((p for p in reversed(parts) if p in (
        "REACHABLE", "STALE", "DELAY", "PROBE", "FAILED",
        "PERMANENT", "NOARP", "INCOMPLETE")), "")

    # FAILED/INCOMPLETE neighbor rows legitimately have no MAC and are not
    # useful search results, but they are not parser failures.
    if mac:
        if re.search(r'-v\d+$', iface):
            continue
        vrf = iface_to_vrf.get(iface, "default")
        entry = {
            "ip": ip_addr,
            "mac": mac,
            "interface": iface,
            "vrf": vrf,
            "state": state
        }

        if search:
            if (search in ip_addr.lower() or in_mac(mac) or
                search in iface.lower() or search in vrf.lower()):
                entries.append(entry)
        else:
            entries.append(entry)

limit = len(entries) if os.environ.get("NFA_SEARCH_ALL") else 500
returned = entries[:limit]
print(json.dumps({
    "success": True,
    "entries": returned,
    "total": len(entries),
    "returned_total": len(returned),
    "limit": limit,
    "truncated": len(returned) < len(entries),
    "complete": malformed_count == 0,
    "partial": malformed_count > 0,
    "warnings": ([f"Skipped {malformed_count} malformed ARP entr{'y' if malformed_count == 1 else 'ies'}"]
                 if malformed_count else []),
}))
PYTHON
}

# Get VXLAN VTEPs from a device
get_vtep_table() {
    local device="$1"
    local search="$2"
    
    if [[ -z "$device" ]]; then
        echo '{"success": false, "error": "Device not specified"}'
        return
    fi
    
    local ssh_target
    if ! ssh_target=$(get_ssh_target "$device"); then
        echo '{"success": false, "error": "Invalid or unknown device"}'
        return
    fi
    local ssh_output
    ssh_output=$(sudo -u "$NFA_USER" timeout 30 ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 -o BatchMode=yes "$ssh_target" '
        /usr/sbin/bridge fdb show 2>/dev/null
    ' 2>/dev/null)
    
    if [[ $? -ne 0 ]]; then
        echo '{"success": false, "error": "Failed to query VTEP table on device"}'
        return
    fi
    
    # Keep SSH output on stdin so device-controlled text is never Python source.
    printf '%s' "$ssh_output" | python3 /dev/fd/3 "$search" 3<<'PYTHON'
import json
import re
import sys

output = sys.stdin.read()
search = sys.argv[1].lower()
# A MAC address, or a part of one, as other vendors write it: 4d69, 0a8e.54a6, 44-38-39
mac_part = (re.sub(r'[.-]', '', search)
            if re.fullmatch(r'[\da-f.-]{4,17}', search) and re.search(r'[a-f]|^\d\d-\d\d|^\d{4}[.-]\d|^\d{12}$', search) else '')
def in_mac(mac):
    return search in mac.lower() or bool(mac_part) and mac_part in mac.lower().replace(':', '')

entries = []
vtep_summary = {}  # VTEP IP -> {vni_count, mac_count}
candidate_count = 0
parse_error_count = 0

for line in output.strip().split('\n'):
    if not line.strip():
        continue
    
    parts = line.split()
    if "dst" not in parts:
        continue
    candidate_count += 1
    mac = parts[0] if parts else ""
    vtep_ip = ""
    vni = ""
    iface = ""
    state = ""
    
    for i, p in enumerate(parts):
        if p == "dst" and i + 1 < len(parts):
            vtep_ip = parts[i + 1]
        # Handle both "vni" and "src_vni" formats
        if p in ("vni", "src_vni") and i + 1 < len(parts):
            vni = parts[i + 1]
        if p == "dev" and i + 1 < len(parts):
            iface = parts[i + 1]
    
    # Determine state from flags in the line
    if "permanent" in line:
        state = "permanent"
    elif "offload" in line:
        state = "offload"
    elif "extern_learn" in line:
        state = "learned"
    else:
        state = "dynamic"
    
    # Determine if it's a BUM entry (00:00:00:00:00:00)
    entry_type = "BUM" if mac == "00:00:00:00:00:00" else "MAC"
    
    if vtep_ip:
        # Track summary
        if vtep_ip not in vtep_summary:
            vtep_summary[vtep_ip] = {"vnis": set(), "macs": 0}
        vtep_summary[vtep_ip]["vnis"].add(vni)
        vtep_summary[vtep_ip]["macs"] += 1
        
        entry = {
            "vtep": vtep_ip, 
            "vni": vni, 
            "mac": mac, 
            "interface": iface,
            "state": state,
            "type": entry_type
        }
        if not search or search in vtep_ip.lower() or search in vni.lower() or in_mac(mac):
            entries.append(entry)
    else:
        parse_error_count += 1

# Sort by VTEP IP, then VNI, then MAC
def ip_sort_key(ip):
    try:
        return tuple(int(x) for x in ip.split('.'))
    except:
        return (255, 255, 255, 255)

entries.sort(key=lambda x: (ip_sort_key(x['vtep']), x['vni'], x['mac']))

# Build summary for header
summary = {
    "unique_vteps": len(vtep_summary),
    "total_entries": len(entries),
    "collected_entries": sum(item["macs"] for item in vtep_summary.values()),
}

if candidate_count and candidate_count == parse_error_count:
    print(json.dumps({"success": False, "error": "Unable to parse VTEP table response"}))
else:
    limit = 500
    returned = entries[:limit]
    print(json.dumps({
        "success": True,
        "entries": returned,
        "total": len(entries),
        "returned_total": len(returned),
        "limit": limit,
        "truncated": len(returned) < len(entries),
        "complete": parse_error_count == 0,
        "partial": parse_error_count > 0,
        "warnings": ([f"Skipped {parse_error_count} malformed VTEP entr{'y' if parse_error_count == 1 else 'ies'}"]
                     if parse_error_count else []),
        "summary": summary,
    }))
PYTHON
}

# Get Route table from a device
get_route_table() {
    local device="$1"
    local search="$2"
    
    if [[ -z "$device" ]]; then
        echo '{"success": false, "error": "Device not specified"}'
        return
    fi
    
    local ssh_target
    if ! ssh_target=$(get_ssh_target "$device"); then
        echo '{"success": false, "error": "Invalid or unknown device"}'
        return
    fi
    local ssh_output
    ssh_output=$(sudo -u "$NFA_USER" timeout 45 ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 -o BatchMode=yes "$ssh_target" '
        sudo vtysh -c "show ip route vrf all" 2>/dev/null
    ' 2>/dev/null)
    
    if [[ $? -ne 0 ]]; then
        echo '{"success": false, "error": "Failed to connect to device"}'
        return
    fi
    
    # Keep SSH output on stdin so device-controlled text is never Python source.
    printf '%s' "$ssh_output" | python3 /dev/fd/3 "$search" 3<<'PYTHON'
import json
import ipaddress
import re
import sys

output = sys.stdin.read()
search = sys.argv[1].lower()

# Parse vtysh output
# Format: VRF xxx:
# B>* 10.10.10.1/32 [20/0] via fe80::..., swp33s0, weight 1, 01w6d20h
# Route codes: B=BGP, C=connected, S=static, K=kernel, O=OSPF, etc.

vrf_data = {}  # {vrf_name: [routes]}
current_vrf = "default"
current_prefix = None
current_entry = None

route_codes = {
    'B': 'BGP', 'C': 'connected', 'S': 'static', 'K': 'kernel',
    'O': 'OSPF', 'R': 'RIP', 'I': 'IS-IS', 'E': 'EIGRP',
    'L': 'local', 'A': 'Babel', 'D': 'SHARP', 'T': 'table'
}

last_entry = None

def next_hop(line):
    """Where one line of a route leads: "via X, interface, ..." or "is directly connected, interface"."""
    nexthop = iface = ""
    # An unusable next hop has no interface: "via 10.0.0.4 inactive, weight 1".
    via_match = re.search(r'via\s+([^\s,]+)(\s+inactive)?,\s*(\S+)', line)
    if via_match:
        nh = via_match.group(1)
        # Skip IPv6 link-local as nexthop, use interface instead
        if nh.startswith('fe80::'):
            nexthop = "link-local"
        else:
            nexthop = nh.rstrip(',')
        if via_match.group(2):
            nexthop += " (inactive)"
        else:
            iface = via_match.group(3).rstrip(',')
    
    connected_match = re.search(r'directly connected,\s*(\S+)', line)
    if connected_match:
        nexthop = "connected"
        iface = connected_match.group(1).rstrip(',')
    return {"nexthop": nexthop or "-", "interface": iface or "-"}

for line in output.strip().split('\n'):
    line = line.rstrip()
    if not line:
        continue
    
    # Skip header lines (Codes:, etc.)
    if line.startswith('Codes:') or line.startswith('       '):
        if 'VRF' not in line:
            continue
    
    # VRF header: "VRF xxx:" or "VRF default:"
    vrf_match = re.match(r'^VRF\s+(\S+):', line)
    if vrf_match:
        current_vrf = vrf_match.group(1)
        if current_vrf not in vrf_data:
            vrf_data[current_vrf] = []
        last_entry = None
        continue
    
    # A further next hop on its own line (must check before route match). FRR resolves a
    # next hop that is on no port of the switch, "(recursive)", into those that are. Only
    # they have the "*", so the first of them is where the route leads.
    if line.startswith('  ') and '*' in line[:10] and last_entry:
        if last_entry['installed']:
            last_entry['ecmp'] += 1
        else:
            last_entry.update(next_hop(line), installed=True)
        continue
    
    # New route line: starts with route code (B, C, S, K, L, etc.)
    # Format with metric: B>* 10.10.10.1/32 [20/0] via fe80::..., swp33s0, weight 1, 01w6d20h
    # Format without metric: C>* 192.168.100.0/24 is directly connected, eth0, 01w6d20h
    
    # First try: route with [AD/metric].  Accept any single-letter FRR code
    # (route_codes above is not exhaustive, e.g. D=SHARP was mapped but not
    # parsed); unknown codes are kept as-is instead of dropping the row.
    # A table or an instance stands behind the code: "T[10]>*", "O[1]>*".
    route_match = re.match(r'^([A-Za-z])(?:\[\d+\])?([>*\s]+)\s*(\d+\.\d+\.\d+\.\d+(?:/\d+)?)\s+\[(\d+)/(\d+)\]', line)

    # Second try: route without [AD/metric] (connected, local)
    if not route_match:
        route_match_simple = re.match(r'^([A-Za-z])(?:\[\d+\])?([>*\s]+)\s*(\d+\.\d+\.\d+\.\d+(?:/\d+)?)\s+', line)
        if route_match_simple:
            code = route_match_simple.group(1)
            flags = route_match_simple.group(2)
            prefix = route_match_simple.group(3)
            ad = "0"
            metric = "0"
        else:
            continue
    else:
        code = route_match.group(1)
        flags = route_match.group(2)
        prefix = route_match.group(3)
        ad = route_match.group(4)  # Administrative distance
        metric = route_match.group(5)
    
    # Add /32 if no mask
    if '/' not in prefix:
        prefix = prefix + '/32'
    
    # Extract next hop and interface
    hop = next_hop(line)
    age = ""
    
    reject = re.search(r'\b(unreachable|blackhole|prohibit|throw|reject)\b', line, re.I)
    if reject:
        hop["nexthop"] = reject.group(1).lower()
    
    # Extract age if present (01w6d20h, or 01:17:51 for a route under a day old)
    age_match = re.search(r',\s*(\d+[wdhms]\d*[wdhms]*\d*[wdhms]*|\d{2}:\d{2}:\d{2})$', line)
    if age_match:
        age = age_match.group(1)
    
    protocol = route_codes.get(code, code)
    
    # Keep installed kernel rejections: otherwise longest-prefix matching
    # can misleadingly select a less specific forwarding route.
    # Reset last_entry so the skipped route's ECMP continuation lines cannot
    # inflate the ECMP count of the previous route.
    if protocol == 'kernel' and not (reject and '*' in flags):
        last_entry = None
        continue
    
    last_entry = {
        "prefix": prefix,
        **hop,
        "protocol": protocol,
        "ad": ad,
        "metric": metric,
        "age": age or "-",
        "ecmp": 1,  # ECMP path count
        # FRR marks the route it selected with ">" and the one in the FIB with "*".
        "selected": ">" in flags,
        "installed": "*" in flags,
    }
    
    if current_vrf not in vrf_data:
        vrf_data[current_vrf] = []
    vrf_data[current_vrf].append(last_entry)

# Build flat entries list for filtering and sorting
entries = []
for vrf, routes in vrf_data.items():
    for r in routes:
        r['vrf'] = vrf
        entries.append(r)

# Compute longest-prefix matches from the complete collected table before the
# display filter/limit is applied.  The response stays bounded (one result per
# VRF), while searches remain correct when the matching route is beyond the
# first 100 display rows.
best_matches = {}
best_match_order = []
try:
    search_ip = ipaddress.IPv4Address(search) if search else None
except ipaddress.AddressValueError:
    search_ip = None

if search_ip is not None:
    for vrf, routes in vrf_data.items():
        best_route = None
        best_rank = (-1, False, False)
        for route in routes:
            if not route['installed'] or route['nexthop'].endswith(' (inactive)'):
                continue
            try:
                network = ipaddress.IPv4Network(route['prefix'], strict=False)
            except (ipaddress.AddressValueError, ipaddress.NetmaskValueError, KeyError, ValueError):
                continue
            # Among equally long prefixes the selected, installed route is
            # the one that forwards; a losing BGP path may be listed first.
            rank = (network.prefixlen, bool(route.get('selected')), bool(route.get('installed')))
            if search_ip in network and rank > best_rank:
                best_route = dict(route)
                best_route['vrf'] = vrf
                best_rank = rank
        if best_route is None:
            best_route = {
                'prefix': 'No Route',
                'nexthop': '-',
                'interface': '-',
                'protocol': '-',
                'vrf': vrf,
                'no_route': True,
            }
        best_matches[vrf] = best_route

    best_match_order = list(vrf_data)
    best_match_order.sort(key=lambda vrf: (
        0 if vrf == 'default' else 2 if vrf == 'mgmt' else 1,
        vrf,
    ))

# Apply search filter for the bounded display table.
if search:
    filtered = []
    for e in entries:
        # A complete IP uses exact field matching so 10.0.0.1 does not match
        # 10.0.0.10 and accidentally suppress the LPM response. Partial/text
        # searches retain the existing substring behavior.
        if search_ip is not None:
            field_match = (
                e['prefix'].split('/', 1)[0].lower() == search or
                e['nexthop'].lower() == search
            )
        else:
            field_match = (
                search in e['prefix'].lower() or
                search in e['nexthop'].lower() or
                search in e['interface'].lower() or
                search in e['protocol'].lower()
            )
        if field_match:
            filtered.append(e)
        # VRF exact match or starts with
        elif e['vrf'].lower() == search or e['vrf'].lower().startswith(search):
            filtered.append(e)
    entries = filtered

# Sort: default VRF first, then alphabetical, mgmt last
def prefix_to_sortable(prefix):
    if prefix == "0.0.0.0/0":
        return (0, 0, 0, 0, 0)
    try:
        if '/' in prefix:
            ip_part, mask = prefix.rsplit('/', 1)
            mask = int(mask)
        else:
            ip_part = prefix
            mask = 32
        octets = tuple(int(o) for o in ip_part.split('.'))
        return (1,) + octets + (mask,)
    except:
        return (2, 255, 255, 255, 255, 32)

def vrf_sort_key(e):
    vrf = e['vrf']
    prefix_key = prefix_to_sortable(e['prefix'])
    if vrf == 'default':
        return (0, vrf, prefix_key)
    elif vrf == 'mgmt':
        return (2, vrf, prefix_key)
    else:
        return (1, vrf, prefix_key)

entries.sort(key=vrf_sort_key)

# Group by VRF for UI display
vrf_tables = {}
for e in entries:
    vrf = e['vrf']
    if vrf not in vrf_tables:
        vrf_tables[vrf] = []
    vrf_tables[vrf].append(e)

# Order VRF list: default first, mgmt last
vrf_order = []
if 'default' in vrf_tables:
    vrf_order.append('default')
for v in sorted(vrf_tables.keys()):
    if v not in ('default', 'mgmt'):
        vrf_order.append(v)
if 'mgmt' in vrf_tables:
    vrf_order.append('mgmt')

per_vrf_limit = 100
limited_tables = {v: vrf_tables[v][:per_vrf_limit] for v in vrf_order}
vrf_counts = {v: len(vrf_tables[v]) for v in vrf_order}
returned_total = sum(len(routes) for routes in limited_tables.values())

print(json.dumps({
    "success": True,
    "vrf_tables": limited_tables,
    "vrf_order": vrf_order,
    "vrf_counts": vrf_counts,
    "total": len(entries),
    "returned_total": returned_total,
    "truncated": returned_total < len(entries),
    "per_vrf_limit": per_vrf_limit,
    "best_matches": best_matches,
    "best_match_order": best_match_order,
}))
PYTHON
}

# Get LLDP neighbors from a device
get_lldp_neighbors() {
    local device="$1"
    local search="$2"
    
    if [[ -z "$device" ]]; then
        echo '{"success": false, "error": "Device not specified"}'
        return
    fi
    
    local ssh_target
    if ! ssh_target=$(get_ssh_target "$device"); then
        echo '{"success": false, "error": "Invalid or unknown device"}'
        return
    fi
    local ssh_output
    ssh_output=$(sudo -u "$NFA_USER" timeout 30 ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 -o BatchMode=yes "$ssh_target" '
        sudo lldpctl -f json 2>/dev/null
    ' 2>/dev/null)
    
    if [[ $? -ne 0 ]]; then
        echo '{"success": false, "error": "Failed to query LLDP on device"}'
        return
    fi
    
    # Keep SSH output on stdin so device-controlled text is never Python source.
    printf '%s' "$ssh_output" | python3 /dev/fd/3 "$search" 3<<'PYTHON'
import json
import re
import sys

output = sys.stdin.read()
search = sys.argv[1].lower()

entries = []

try:
    data = json.loads(output)
    if not isinstance(data, dict):
        raise ValueError("LLDP response is not a JSON object")
    if 'lldp' not in data:
        raise ValueError("LLDP response is missing the lldp payload")
    lldp_data = data['lldp']
    if not isinstance(lldp_data, list):
        raise ValueError("LLDP payload is not a list")
    
    # Handle array format from lldpctl
    if isinstance(lldp_data, list):
        for item in lldp_data:
            interfaces = item.get('interface', [])
            if isinstance(interfaces, list):
                for iface in interfaces:
                    iface_name = iface.get('name', '')
                    chassis_list = iface.get('chassis', [])
                    port_list = iface.get('port', [])
                    
                    neighbor = ""
                    mgmt_ip = ""
                    remote_port = ""
                    
                    # Parse chassis info
                    if chassis_list and isinstance(chassis_list, list):
                        chassis = chassis_list[0]
                        name_list = chassis.get('name', [])
                        if name_list and isinstance(name_list, list):
                            neighbor = name_list[0].get('value', '')
                        
                        mgmt_list = chassis.get('mgmt-ip', [])
                        if mgmt_list and isinstance(mgmt_list, list):
                            mgmt_ip = mgmt_list[0].get('value', '')
                    
                    # Parse port info
                    if port_list and isinstance(port_list, list):
                        port = port_list[0]
                        id_list = port.get('id', [])
                        if id_list and isinstance(id_list, list):
                            remote_port = id_list[0].get('value', '')
                        if not remote_port:
                            descr_list = port.get('descr', [])
                            if descr_list and isinstance(descr_list, list):
                                remote_port = descr_list[0].get('value', '')
                    
                    if neighbor:
                        entry = {
                            "local_port": iface_name,
                            "neighbor": neighbor,
                            "remote_port": remote_port,
                            "mgmt_ip": mgmt_ip
                        }
                        
                        if (not search or search in neighbor.lower() or
                                search in iface_name.lower() or
                                search in remote_port.lower() or
                                search in str(mgmt_ip).lower()):
                            entries.append(entry)
    
    # Sort by local port in natural order (swp1, swp1s0, swp2, swp10). The
    # split alternates text and digit runs, so every position compares
    # text with text or number with number. Text compares without case, and
    # a name that is not a string (null, a number) sorts as its text.
    entries.sort(key=lambda x: [
        int(part) if index % 2 else part.lower()
        for index, part in enumerate(
            re.split(r'([0-9]+)', str(x['local_port'] if x['local_port'] is not None else '')))
    ])
    
except (json.JSONDecodeError, TypeError, ValueError, AttributeError) as exc:
    print(json.dumps({"success": False, "error": f"Invalid LLDP response: {exc}"}))
    raise SystemExit(0)

print(json.dumps({
    "success": True,
    "entries": entries,
    "total": len(entries),
    "returned_total": len(entries),
    "truncated": False,
    "complete": True,
}))
PYTHON
}

# Where a server or another neighbor is connected, by its name: what the last LLDP check heard, and
# the design. Who looks for it at night looks for one that is switched off.
search_neighbor_names() {
    python3 - "$1" <<'PYTHON'
import json
import os
import re
import sys

nfa_dir = os.environ.get('NFA_DIR', os.path.expanduser('~/nfa'))
sys.path.insert(0, nfa_dir)
wanted = sys.argv[1].strip().lower().rstrip('.')
heard, design, ports, checked = {}, {}, {}, None
try:
    with open(f'{nfa_dir}/lldp-results/lldp_neighbors.json', encoding='utf-8') as handle:
        report, checked = json.load(handle), os.fstat(handle.fileno()).st_mtime
    ports = report.get('ports') or {}
    for kind in ('incomplete_neighbors', 'neighbors', 'ambiguous_neighbors'):
        for switch, found in (report.get(kind) or {}).items():
            for port, others in found.items():
                heard[switch, port] = [(str(other.get('device') or ''), str(other.get('port') or '').replace('Unknown', ''))
                                       for other in (others if isinstance(others, list) else [others])]
except (OSError, ValueError, AttributeError, TypeError):
    pass
try:
    import lldp_report
    for row in lldp_report.load_lldp_report(f'{nfa_dir}/lldp-results/lldp_results.ini').rows:
        if row.expected_device not in ('', 'None', 'N/A'):
            design[row.local_device, row.local_port] = (row.expected_device, row.expected_port)
except (ImportError, OSError, ValueError):
    pass

names = {name for others in heard.values() for name, _port in others} | {name for name, _port in design.values()}
# A name without a domain can be the one that was asked for with its domain
short = wanted.partition('.')[0] if re.match(r'[^.]*[a-z]', wanted) else wanted
same = {name for name in names if wanted in (name.lower(), name.lower().partition('.')[0]) or name.lower() == short}
found = same or {name for name in names if wanted in name.lower()}
entries = []
for place in {*heard, *design}:
    switch, port = place
    there = heard.get(place) or []
    for name, theirs in {*there, *([design[place]] if place in design else [])}:
        if name not in found or (place in design and name == design[place][0] and (name, theirs) != design[place] and design[place] in there):
            continue
        entries.append({'name': name, 'name_port': theirs, 'device': switch, 'port': port,
                        'heard': (name, theirs) in there,
                        'instead': ', '.join(' '.join(other).strip() for other in there if other[0] != name),
                        'unread': switch not in ports,
                        'down': str(((ports.get(switch) or {}).get(port) or {}).get('oper')).upper() == 'DOWN'})
number = lambda text: [int(part) if part.isdigit() else part for part in re.split(r'(\d+)', text.lower())]
entries.sort(key=lambda entry: (number(entry['name']), number(entry['name_port']), number(entry['device']), number(entry['port'])))
print(json.dumps({'success': True, 'entries': entries[:50], 'total': len(entries), 'names': len(found), 'checked': checked}))
PYTHON
}

# Get fabric scan status
get_scan_status() {
    python3 << 'PYTHON'
import json
import os
from datetime import datetime

nfa_dir = os.environ.get('NFA_DIR', os.path.expanduser('~/nfa'))
summary_file = f"{nfa_dir}/monitor-results/fabric-tables/summary.json"

def parse_timestamp(value):
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None

def most_recent_timestamp(values):
    parsed = [(parse_timestamp(value), value) for value in values]
    parsed = [(stamp, value) for stamp, value in parsed if stamp is not None]
    if not parsed:
        return None
    # Normalize to a numeric instant so aware and naive values can coexist.
    return max(parsed, key=lambda item: item[0].timestamp())[1]

try:
    if os.path.exists(summary_file):
        with open(summary_file) as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("Fabric scan summary is not a JSON object")

        timestamp = data.get('timestamp', '')
        devices = data.get('devices', [])
        if not isinstance(devices, list):
            raise ValueError("Fabric scan summary devices is not a list")
        device_count = len(devices)

        known_statuses = [
            device.get('status') for device in devices
            if isinstance(device, dict) and device.get('status') in {'current', 'stale', 'unavailable'}
        ]
        raw_counts = data.get('status_counts', {})
        if not isinstance(raw_counts, dict):
            raw_counts = {}
        status_counts = {}
        for status in ('current', 'stale', 'unavailable'):
            fallback = known_statuses.count(status)
            try:
                count = int(raw_counts.get(status, fallback))
            except (TypeError, ValueError):
                count = fallback
            status_counts[status] = max(0, count)
        # The per-device records are authoritative when every device has a
        # recognized status. This also repairs inconsistent legacy summaries.
        if device_count and len(known_statuses) == device_count:
            status_counts = {
                status: known_statuses.count(status)
                for status in ('current', 'stale', 'unavailable')
            }

        complete = bool(data.get(
            'complete',
            device_count > 0 and status_counts['current'] == device_count,
        ))
        if status_counts['stale'] or status_counts['unavailable']:
            complete = False

        last_success = data.get('last_success')
        if not last_success:
            last_success = most_recent_timestamp([
                device.get('last_success') for device in devices
                if isinstance(device, dict)
            ])
        if not last_success and complete:
            last_success = timestamp or None
        
        # Calculate age
        scan_time = parse_timestamp(timestamp)
        if scan_time is not None:
            now = datetime.now(scan_time.tzinfo) if scan_time.tzinfo else datetime.now()
            age_seconds = (now - scan_time).total_seconds()
            age_minutes = int(age_seconds / 60)
        else:
            age_minutes = -1
        
        print(json.dumps({
            "success": True,
            "timestamp": timestamp,
            "device_count": device_count,
            "age_minutes": age_minutes,
            "complete": complete,
            "status_counts": status_counts,
            "current_count": status_counts['current'],
            "stale_count": status_counts['stale'],
            "unavailable_count": status_counts['unavailable'],
            "devices": devices,
            "last_success": last_success,
        }))
    else:
        print(json.dumps({
            "success": True,
            "timestamp": None,
            "device_count": 0,
            "age_minutes": -1,
            "message": "No scan data available",
            "complete": False,
            "status_counts": {"current": 0, "stale": 0, "unavailable": 0},
            "current_count": 0,
            "stale_count": 0,
            "unavailable_count": 0,
            "devices": [],
            "last_success": None,
        }))
except Exception as e:
    print(json.dumps({"success": False, "error": str(e)}))
PYTHON
}

# Trigger fabric scan
run_fabric_scan() {
    local nfa_dir="${NFA_DIR:-$HOME/nfa}"
    local scan_script="$nfa_dir/fabric-scan.sh"
    # Word-boundary + end anchor: match live scan processes only (web launch
    # "bash /path/fabric-scan.sh", cron launch "bash ./fabric-scan.sh"), not
    # the cron sh -c wrapper sleeping before its dispatch, editors, or the
    # /tmp/fabric-scan.log readers a bare substring pattern would catch.
    local scan_pattern='(^|[ /])fabric-scan\.sh$'

    if [[ ! -f "$scan_script" ]]; then
        echo '{"success": false, "error": "fabric-scan.sh not found"}'
        return
    fi

    # Check if already running
    if pgrep -f "$scan_pattern" > /dev/null; then
        echo '{"success": false, "started": false, "reason": "already-running", "error": "Scan already in progress"}'
        return
    fi

    # Run scan in background. The explicit operator action overrides a
    # configured SKIP_FABRIC_SCAN and the min-interval freshness gate (the
    # script self-gates on both unless forced).
    if ! cd "$nfa_dir"; then
        echo '{"success": false, "error": "NFA directory is unavailable"}'
        return
    fi
    # Through bash: natively sudo allows the web server neither nohup nor env.
    sudo -n -u "$NFA_USER" /usr/bin/bash -c 'NFA_FABRIC_SCAN_FORCE=1 exec nohup bash "$1"' nfa "$scan_script" \
        > /tmp/fabric-scan.log 2>&1 &
    local scan_pid=$!

    # Watch the launcher briefly: alive after the probe window means the scan
    # is underway; an early exit means sudo has already propagated
    # fabric-scan.sh's status, so reap it instead of guessing from pgrep. ps
    # works regardless of the sudo uid switch.
    local started=true
    for _ in 1 2 3 4 5; do
        sleep 0.2
        if ! ps -p "$scan_pid" > /dev/null 2>&1; then
            started=false
            break
        fi
    done
    local scan_rc=0
    if [[ "$started" != true ]]; then
        wait "$scan_pid" || scan_rc=$?
    fi
    if [[ "$started" == true || "$scan_rc" -eq 0 ]]; then
        echo '{"success": true, "started": true, "message": "Fabric scan started"}'
    elif [[ "$scan_rc" -eq 75 ]]; then
        # fabric-scan.sh exits 75 when the pipeline lock or another scan is
        # active: a self-gated no-op, not a launch failure.
        echo '{"success": false, "started": false, "reason": "busy", "error": "Fabric scan skipped: NFA collection or another scan is currently running; try again in a few minutes"}'
    else
        echo '{"success": false, "started": false, "reason": "launch-failed", "error": "Fabric scan failed to launch; check /tmp/fabric-scan.log on the server"}'
    fi
}

# Search cached routes (VRF-grouped structure)
search_cached_routes() {
    local search_ip="$1"
    
    python3 - "$search_ip" <<'PYTHON'
import ipaddress
import json
import os
import sys

nfa_dir = os.environ.get('NFA_DIR', os.path.expanduser('~/nfa'))
tables_dir = f"{nfa_dir}/monitor-results/fabric-tables"
summary_file = os.path.join(tables_dir, "summary.json")
search_text = sys.argv[1].strip()

# socket.inet_aton accepts legacy abbreviated forms such as "192.168.64" and
# maps invalid input to zero in the old implementation. Route LPM must only run
# for a complete, valid IPv4 address.
try:
    search_ip = ipaddress.IPv4Address(search_text)
except ipaddress.AddressValueError:
    print(json.dumps({
        "success": False,
        "error": "A complete valid IPv4 address is required for route search",
        "code": "invalid_ipv4",
    }))
    raise SystemExit(0)

def route_is_usable(route):
    """Negative routes may win the lookup but cannot forward traffic."""
    if not isinstance(route, dict):
        return False
    protocol = str(route.get('protocol', '')).strip().lower()
    nexthop = str(route.get('nexthop', '')).strip().lower()
    route_type = str(route.get('type', '')).strip().lower()
    rejected = {'unreachable', 'blackhole', 'prohibit', 'throw', 'reject'}
    return protocol not in rejected and nexthop not in rejected and route_type not in rejected

def route_rank(route, prefix_len):
    try:
        metric = int(route.get('metric') or 0)
    except (TypeError, ValueError):
        metric = 0
    return (-prefix_len, metric, not route_is_usable(route),
            json.dumps(route, sort_keys=True, separators=(',', ':')))

def matches_summary(data, device):
    """Check optional scan metadata while accepting older summaries."""
    collection = data.get('_collection') or {}
    if not isinstance(collection, dict):
        return False
    if (device.get('address') and collection.get('address')
            and device['address'] != collection['address']):
        return False
    if device.get('last_success') and device['last_success'] != collection.get('last_success'):
        return False
    for table in ('arp', 'mac', 'vtep', 'lldp'):
        rows = data.get(table, [])
        count = device.get(table + '_count')
        if count is not None and (not isinstance(rows, list) or len(rows) != count):
            return False
    return True

def read_snapshot():
    results = {}  # vrf -> [routes with best match]
    all_vrfs = set()  # Collect all unique VRFs
    device_vrfs = {}  # Track which VRFs each device has
    warnings = []
    candidate_file_count = 0
    processed_device_count = 0
    failed_devices = []
    summary_devices = {}
    listed = False
    scan_time = ""
    snapshot_hostnames = set()

    if os.path.exists(summary_file):
        try:
            with open(summary_file) as summary_handle:
                summary = json.load(summary_handle)
            if not isinstance(summary, dict) or not isinstance(summary.get('devices', []), list):
                raise ValueError("invalid device list")
            scan_time = summary.get('timestamp') or ''
            listed = 'devices' in summary
            for device in summary.get('devices', []):
                if not isinstance(device, dict) or not device.get('hostname'):
                    warnings.append("summary.json: invalid device record")
                    continue
                summary_devices[str(device['hostname'])] = device
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            warnings.append(f"summary.json: {exc}")
    
    # First pass: collect all VRFs and find best matches
    for filename in sorted(os.listdir(tables_dir)):
        if not filename.endswith('.json') or filename == 'summary.json':
            continue
        candidate_file_count += 1
        
        hostname = os.path.splitext(filename)[0]
        if listed and hostname not in summary_devices:
            warnings.append(f"{filename}: ignored device absent from Fabric Scan summary")
            continue
        snapshot_hostnames.add(hostname)
        filepath = os.path.join(tables_dir, filename)
        
        try:
            with open(filepath) as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("snapshot is not a JSON object")
            if not matches_summary(data, summary_devices.get(hostname, {})):
                warnings.append(f"{filename}: timestamp or table counts differ from Fabric Scan summary, or device address changed")
            if 'routes' not in data:
                raise ValueError("snapshot is missing routes")
            routes = data['routes']
            if not isinstance(routes, dict):
                raise ValueError("routes is not an object")

            collection = data.get('_collection', {})
            if isinstance(collection, dict) and collection.get('status') in {'stale', 'unavailable'}:
                warnings.append(f"{filename}: snapshot status is {collection['status']}")

            processed_device_count += 1
            device_vrfs[hostname] = set()
            skipped_routes = 0
            
            for vrf, vrf_routes in routes.items():
                # Skip invalid VRF names
                if not isinstance(vrf, str) or vrf.startswith('-') or not vrf.strip():
                    skipped_routes += len(vrf_routes) if isinstance(vrf_routes, list) else 1
                    continue
                if not isinstance(vrf_routes, list):
                    warnings.append(f"{filename}: routes for VRF {vrf} is not a list")
                    continue
                    
                all_vrfs.add(vrf)
                device_vrfs[hostname].add(vrf)
                
                best_match = None
                best_rank = None
                
                for route in vrf_routes:
                    if not isinstance(route, dict):
                        skipped_routes += 1
                        continue
                    prefix = route.get('prefix', '')
                    try:
                        network = ipaddress.IPv4Network(prefix, strict=False)
                    except (ipaddress.AddressValueError, ipaddress.NetmaskValueError, TypeError, ValueError):
                        skipped_routes += 1
                        continue
                    if search_ip not in network:
                        continue
                    key = route_rank(route, network.prefixlen)
                    if best_rank is None or key < best_rank:
                        best_rank = key
                        best_match = route.copy()
                        best_match['device'] = hostname
                        best_match['vrf'] = vrf
                
                if best_match:
                    if vrf not in results:
                        results[vrf] = []
                    results[vrf].append(best_match)
            if skipped_routes:
                warnings.append(
                    f"{filename}: skipped {skipped_routes} malformed route "
                    f"entr{'y' if skipped_routes == 1 else 'ies'}"
                )
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            warnings.append(f"{filename}: {exc}")
            failed_devices.append(hostname)
    return (results, all_vrfs, device_vrfs, warnings, candidate_file_count, processed_device_count,
            summary_devices, snapshot_hostnames, failed_devices, scan_time)

try:
    if not os.path.exists(tables_dir):
        print(json.dumps({"success": False, "error": "No cached data. Run Fabric Scan first."}))
        exit()

    # Fabric Scan publishes by replacing the directory, including its summary.
    for _ in range(3):
        try:
            before = os.stat(tables_dir)
            snapshot = read_snapshot()
            after = os.stat(tables_dir)
        except FileNotFoundError:
            continue
        if os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns:
            break
    else:
        raise RuntimeError("Fabric Scan changed during search. Retry after collection finishes.")
    (results, all_vrfs, device_vrfs, warnings, candidate_file_count, processed_device_count,
            summary_devices, snapshot_hostnames, failed_devices, scan_time) = snapshot

    for hostname, device in summary_devices.items():
        status = device.get('status', 'unknown')
        if hostname not in snapshot_hostnames:
            warnings.append(f"{hostname}: {status} device has no cached snapshot")
            failed_devices.append(hostname)
        elif status in {'stale', 'unavailable'}:
            warnings.append(f"{hostname}: snapshot status is {status}")
            if status == 'unavailable':
                failed_devices.append(hostname)

    if candidate_file_count == 0:
        print(json.dumps({
            "success": False,
            "error": "No cached device data. Run Fabric Scan first.",
            "warnings": warnings,
            "partial": False,
            "complete": False,
        }))
        raise SystemExit(0)
    if processed_device_count == 0:
        print(json.dumps({
            "success": False,
            "error": "Cached route data is unreadable or invalid",
            "warnings": warnings,
            "partial": True,
            "complete": False,
            "processed_device_count": 0,
            "failed_device_count": candidate_file_count,
        }))
        raise SystemExit(0)
    
    # Second pass: preserve the existing synthetic "No Route" row and also
    # expose per-VRF coverage. Without coverage, one matching device can make a
    # partially missing route look fabric-wide and consistent.
    route_coverage = {}
    devices_without_route = {}
    for vrf in all_vrfs:
        devices_with_vrf = sorted(d for d, vrfs in device_vrfs.items() if vrf in vrfs)
        matched_devices = {
            route.get('device') for route in results.get(vrf, [])
            if isinstance(route, dict) and route.get('device')
        }
        without_route = [device for device in devices_with_vrf if device not in matched_devices]
        devices_without_route[vrf] = without_route
        route_coverage[vrf] = {
            'expected_device_count': len(devices_with_vrf),
            'matched_device_count': len(matched_devices),
            'devices_without_route': without_route,
        }
        if vrf not in results:
            results[vrf] = [{
                'device': 'all',
                'vrf': vrf,
                'prefix': 'No Route',
                'nexthop': '-',
                'interface': '-',
                'protocol': '-',
                'no_route': True,
                'device_count': len(devices_with_vrf),
                'expected_device_count': len(devices_with_vrf),
                'devices_without_route': without_route,
            }]
    
    warnings = sorted(set(warnings))
    failed_devices = sorted(set(failed_devices))
    expected_device_count = len(summary_devices) if summary_devices else candidate_file_count
    print(json.dumps({
        "success": True,
        "vrf_routes": results,
        "cached": True,
        "snapshot_id": f"{after.st_ino}:{after.st_ctime_ns}:{scan_time}",
        "warnings": warnings,
        "partial": bool(warnings),
        "complete": not warnings,
        "processed_device_count": processed_device_count,
        "failed_device_count": len(failed_devices),
        "expected_device_count": expected_device_count,
        "missing_devices": failed_devices,
        "devices_without_route": devices_without_route,
        "route_coverage": route_coverage,
    }))

except Exception as e:
    print(json.dumps({"success": False, "error": str(e)}))
PYTHON
}

# Get list of VRFs from cached route data
get_vrfs() {
    python3 << 'PYTHON'
import json
import os

nfa_dir = os.environ.get('NFA_DIR', os.path.expanduser('~/nfa'))
tables_dir = f"{nfa_dir}/monitor-results/fabric-tables"


def scan_scope():
    # A missing device list is a legacy scan. An explicitly empty one
    # excludes every leftover JSON file in the directory.
    try:
        with open(os.path.join(tables_dir, "summary.json"), encoding="utf-8") as fh:
            summary = json.load(fh)
    except FileNotFoundError:
        return None
    if not isinstance(summary, dict) or not isinstance(summary.get('devices', []), list):
        raise ValueError('Invalid Fabric Scan summary')
    if 'devices' in summary:
        return {row['hostname'] for row in summary['devices'] if isinstance(row, dict) and row.get('hostname')}
    return None

def read_snapshot():
    vrfs = {'default'}
    if os.path.exists(tables_dir):
        scope = scan_scope()
        for filename in sorted(os.listdir(tables_dir)):
            if not filename.endswith('.json') or filename == 'summary.json':
                continue
            if scope is not None and filename[:-5] not in scope:
                continue
            
            filepath = os.path.join(tables_dir, filename)
            try:
                with open(filepath) as f:
                    data = json.load(f)
                
                routes = data.get('routes', {})
                for vrf in routes.keys():
                    vrfs.add(vrf)
            except:
                pass
    return vrfs


try:
    for _ in range(3):
        try:
            before = os.stat(tables_dir)
            vrfs = read_snapshot()
            after = os.stat(tables_dir)
        except FileNotFoundError:
            continue
        if os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns:
            break
    else:
        raise RuntimeError("No consistent fabric snapshot available.")

    print(json.dumps({"vrfs": sorted(list(vrfs))}))
except Exception as e:
    print(json.dumps({"vrfs": ["default"], "error": str(e)}))
PYTHON
}

# Find which VRF an IP belongs to (search across all devices)
find_ip_vrf() {
    local ip="$1"
    
    python3 - "$ip" <<'PYTHON'
import json
import os
import ipaddress
import sys

search_ip = sys.argv[1]

nfa_dir = os.environ.get('NFA_DIR', os.path.expanduser('~/nfa'))
tables_dir = f"{nfa_dir}/monitor-results/fabric-tables"

def prefix_match(ip, prefix):
    try:
        network = ipaddress.ip_network(prefix, strict=False)
        ip_addr = ipaddress.ip_address(ip)
        if ip_addr in network:
            return network.prefixlen
        return -1
    except:
        return -1


def scan_scope():
    # A missing device list is a legacy scan. An explicitly empty one
    # excludes every leftover JSON file in the directory.
    try:
        with open(os.path.join(tables_dir, "summary.json"), encoding="utf-8") as fh:
            summary = json.load(fh)
    except FileNotFoundError:
        return None
    if not isinstance(summary, dict) or not isinstance(summary.get('devices', []), list):
        raise ValueError('Invalid Fabric Scan summary')
    if 'devices' in summary:
        return {row['hostname'] for row in summary['devices'] if isinstance(row, dict) and row.get('hostname')}
    return None

def read_snapshot():
    vrfs_found = set()
    loopback_owned = False
    locally_attached_vrfs = set()
    
    if os.path.exists(tables_dir):
        scope = scan_scope()
        for filename in sorted(os.listdir(tables_dir)):
            if not filename.endswith('.json') or filename == 'summary.json':
                continue
            if scope is not None and filename[:-5] not in scope:
                continue
            
            filepath = os.path.join(tables_dir, filename)
            try:
                with open(filepath) as f:
                    data = json.load(f)
                
                # A switch loopback is reported by its owner. EVPN also
                # installs it as a neighbor on every other VTEP (L3 VNI
                # next hop), which says nothing about where it lives.
                if search_ip in (data.get('loopbacks') or []):
                    loopback_owned = True

                # Check ARP entries
                device_arp_vrfs = set()
                for arp in data.get('arp', []):
                    if (arp.get('ip') == search_ip and not arp.get('extern_learn')
                            and str(arp.get('state')).upper() not in ('FAILED', 'INCOMPLETE')):
                        vrf = arp.get('vrf', 'default')
                        vrfs_found.add(vrf if vrf else 'default')
                        device_arp_vrfs.add(vrf if vrf else 'default')
                
                # Check routes for connected networks. A default route
                # (mgmt has a kernel one) matches every address and is not
                # a connected subnet.
                device_connected_vrfs = set()
                routes = data.get('routes', {})
                for vrf, vrf_routes in routes.items():
                    for route in vrf_routes:
                        prefix = route.get('prefix', '')
                        protocol = route.get('protocol', '')
                        if protocol in ['kernel', 'connected', 'local'] and route.get('type') not in {
                                'blackhole', 'unreachable', 'prohibit', 'throw', 'reject'}:
                            if prefix and prefix_match(search_ip, prefix) > 0:
                                vrfs_found.add(vrf)
                                device_connected_vrfs.add(vrf)
                # A neighbor entry on the switch that has its subnet
                # connected is a host there, whatever else the address is.
                locally_attached_vrfs.update(device_arp_vrfs & device_connected_vrfs)
                # So is the address that a switch has on the VRF itself, on a
                # VLAN of it or on a port.
                for vrf, addresses in (data.get('vrf_loopbacks') or {}).items():
                    if search_ip in addresses:
                        vrfs_found.add(vrf)
                        locally_attached_vrfs.add(vrf)
                for row in data.get('addresses') or []:
                    if row.get('ip') == search_ip and not str(row.get('interface')).startswith(('lo', 'eth')):
                        vrfs_found.add(row.get('vrf') or 'default')
                        locally_attached_vrfs.add(row.get('vrf') or 'default')
            except:
                pass
    return vrfs_found, locally_attached_vrfs, loopback_owned


try:
    for _ in range(3):
        try:
            before = os.stat(tables_dir)
            vrfs_found, locally_attached_vrfs, loopback_owned = read_snapshot()
            after = os.stat(tables_dir)
        except FileNotFoundError:
            continue
        if os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns:
            break
    else:
        raise RuntimeError("No consistent fabric snapshot available.")

    if loopback_owned:
        # The L3 VNI entries every VTEP holds for the loopback are dropped;
        # a tenant VRF where the same address is a locally attached host stays.
        vrfs_found = {'default'} | (locally_attached_vrfs - {'mgmt'})
    result_vrfs = sorted(list(vrfs_found)) if vrfs_found else []
    # Sort: mgmt at the end so tenant/production VRFs get selected first
    def vrf_sort_key(v):
        if v == 'mgmt': return (2, v)
        if v == 'default': return (1, v)
        return (0, v)  # tenant VRFs first
    result_vrfs.sort(key=vrf_sort_key)
    print(json.dumps({"vrfs": result_vrfs}))

except Exception as e:
    print(json.dumps({"vrfs": [], "error": str(e)}))
PYTHON
}

# Trace path from source IP to destination IP, or from a switch itself (fifth argument)
trace_path_ip() {
    local source_ip="$1"
    local dest_ip="$2"
    local vrf="$3"
    local dst_vrf_param="$4"
    
    python3 - "$source_ip" "$dest_ip" "$vrf" "$dst_vrf_param" "${5:-}" <<'PYTHON'
import collections
import functools
import json
import os
import re
import ipaddress
import sys
from datetime import datetime, timezone

source_ip = sys.argv[1]
dest_ip = sys.argv[2]
vrf_hint = sys.argv[3]
dst_vrf_hint = sys.argv[4]
source_device = sys.argv[5] if len(sys.argv) > 5 else ''

nfa_dir = os.environ.get('NFA_DIR', os.path.expanduser('~/nfa'))
tables_dir = f"{nfa_dir}/monitor-results/fabric-tables"
web_root = os.environ.get('WEB_ROOT', '/var/www/html')
lldp_file = os.path.join(web_root, 'lldp_results.ini')
local_timezone = datetime.now().astimezone().tzinfo

# ─── Utility functions ───

def require_ipv4(value, label):
    """Reject malformed, IPv6 and non-canonical address input at the API edge."""
    try:
        parsed = ipaddress.ip_address(value)
    except ValueError:
        print(json.dumps({"error": f"Invalid {label} IPv4 address."}))
        raise SystemExit(0)
    if not isinstance(parsed, ipaddress.IPv4Address):
        print(json.dumps({"error": f"Invalid {label} IPv4 address."}))
        raise SystemExit(0)
    return str(parsed)

source_ip = source_device or require_ipv4(source_ip, "source")
dest_ip = require_ipv4(dest_ip, "destination")

warnings = []
warning_codes = set()

def add_warning(code, message, **details):
    """Add a stable, machine-readable warning without changing legacy fields."""
    if code in warning_codes:
        return
    warning = {"code": code, "message": message}
    warning.update(details)
    warnings.append(warning)
    warning_codes.add(code)

def parse_iso_timestamp(value):
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=local_timezone)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None

def max_age_seconds(source):
    """How old the tables (SCAN) or the links (LLDP) may be."""
    try:
        return max(60, int(os.environ.get(f'TRACEPATH_{source}_MAX_AGE_SECONDS', '1800')))
    except (TypeError, ValueError):
        return 1800

# The switches of a fabric have the same prefixes, and a question reads the tables of many
network_of = functools.lru_cache(maxsize=None)(functools.partial(ipaddress.ip_network, strict=False))
address_of = functools.lru_cache(maxsize=None)(ipaddress.ip_address)

def prefix_match(ip, prefix):
    try:
        net = network_of(prefix)
        if address_of(ip) in net:
            return net.prefixlen
        return -1
    except:
        return -1

def route_is_usable(route):
    """Negative routes may win the lookup but cannot forward traffic."""
    if not isinstance(route, dict):
        return False
    protocol = str(route.get('protocol', '')).strip().lower()
    nexthop = str(route.get('nexthop', '')).strip().lower()
    route_type = str(route.get('type', '')).strip().lower()
    rejected = {'unreachable', 'blackhole', 'prohibit', 'throw', 'reject'}
    return protocol not in rejected and nexthop not in rejected and route_type not in rejected

def route_rank(route, prefix_len):
    try:
        metric = int(route.get('metric') or 0)
    except (TypeError, ValueError):
        metric = 0
    return (-prefix_len, metric, not route_is_usable(route),
            json.dumps(route, sort_keys=True, separators=(',', ':')))

def find_best_route(ip, routes, vrf):
    best = rank = None
    for route in routes.get(vrf, []):
        length = prefix_match(ip, route.get('prefix', ''))
        if length < 0:
            continue
        key = route_rank(route, length)
        if rank is None or key < rank:
            best, rank = route, key
    return (best, -rank[0]) if best else (None, -1)

def base(name):
    """Extract base hostname: 'core-17-39 @core' -> 'core-17-39'"""
    if not isinstance(name, str) or not name:
        return ''
    return name.split(' ')[0] if ' ' in name else name

def add_vrf_loopback_routes(data):
    """The kernel does not list the address of a VRF device among the routes of the VRF."""
    for vrf, addresses in (data.get('vrf_loopbacks') or {}).items():
        data.setdefault('routes', {}).setdefault(vrf, []).extend(
            {'prefix': address + '/32', 'nexthop': '', 'interface': '', 'protocol': 'kernel',
             'metric': '', 'src': address} for address in addresses)

def load_all_data():
    all_data = {}
    invalid_files = []
    for fn in sorted(os.listdir(tables_dir)):
        if not fn.endswith('.json') or fn == 'summary.json':
            continue
        try:
            with open(os.path.join(tables_dir, fn)) as f:
                data = json.load(f)
            if (isinstance(data, dict) and isinstance(data.get('arp'), list)
                    and isinstance(data.get('routes'), dict)):
                add_vrf_loopback_routes(data)
                all_data[os.path.splitext(fn)[0]] = data
            else:
                invalid_files.append(fn)
        except (OSError, json.JSONDecodeError):
            invalid_files.append(fn)
    summary_path = os.path.join(tables_dir, 'summary.json')
    summary = None
    try:
        with open(summary_path, encoding='utf-8') as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            summary = loaded
    except (OSError, json.JSONDecodeError):
        pass
    if summary is not None and 'devices' in summary:
        if not isinstance(summary['devices'], list):
            raise ValueError('Invalid Fabric Scan device list')
        scope = {row['hostname'] for row in summary['devices'] if isinstance(row, dict) and row.get('hostname')}
        retired = sorted(set(all_data) - scope)
        if retired:
            add_warning('retired_devices_ignored',
                        'Snapshots absent from the current Fabric Scan were ignored.',
                        devices=retired)
        all_data = {host: data for host, data in all_data.items() if host in scope}
        invalid_files = [fn for fn in invalid_files if fn[:-5] in scope]
    return all_data, summary, invalid_files

def load_snapshot():
    """Fabric Scan swaps an entire directory. Retry if any read crossed that swap."""
    for _ in range(3):
        try:
            before = os.stat(tables_dir)
            snapshot = load_all_data()
            after = os.stat(tables_dir)
        except FileNotFoundError:
            # The portable publisher briefly removes the path between renames.
            continue
        if os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns:
            return snapshot
    if not os.path.exists(tables_dir):
        return {}, None, []
    add_warning('snapshot_changed', 'Fabric Scan changed during the trace. Retry after collection finishes.')
    print(json.dumps({'error': 'No consistent fabric snapshot available.',
                      'warnings': warnings, 'data_quality': {'complete': False, 'timestamp': None}}))
    raise SystemExit(0)

def matches_summary(data, device):
    """Check optional scan metadata while accepting older summaries."""
    collection = data.get('_collection') or {}
    if not isinstance(collection, dict):
        return False
    if (device.get('address') and collection.get('address')
            and device['address'] != collection['address']):
        return False
    if device.get('last_success') and device['last_success'] != collection.get('last_success'):
        return False
    for table in ('arp', 'mac', 'vtep', 'lldp'):
        rows = data.get(table, [])
        count = device.get(table + '_count')
        if count is not None and (not isinstance(rows, list) or len(rows) != count):
            return False
    return True

def load_data_quality(all_data, summary, invalid_files):
    """Describe cache coverage and surface stale/partial evidence to callers."""
    if invalid_files:
        add_warning(
            'cache_file_invalid',
            'One or more device cache files could not be read; path coverage may be incomplete.',
            invalid_files=sorted(invalid_files),
        )
    if summary is None:
        counts = {'current': 0, 'stale': 0, 'unavailable': 0}
        for data in all_data.values():
            collection = data.get('_collection', {})
            status = collection.get('status', 'current') if isinstance(collection, dict) else 'current'
            if status not in counts:
                status = 'unavailable'
            counts[status] += 1
        complete = counts['stale'] == 0 and counts['unavailable'] == 0
        quality = {
            'complete': complete,
            'timestamp': None,
            'status_counts': counts,
        }
        add_warning(
            'collection_summary_missing',
            'Fabric collection summary is unavailable; path coverage may be incomplete.'
        )
    else:
        raw_counts = summary.get('status_counts', {})
        counts = {}
        for status in ('current', 'stale', 'unavailable'):
            try:
                counts[status] = max(0, int(raw_counts.get(status, 0)))
            except (TypeError, ValueError, AttributeError):
                counts[status] = 0
        complete = bool(summary.get('complete', False))
        quality = {
            'complete': complete,
            'timestamp': summary.get('timestamp'),
            'status_counts': counts,
        }

    # A published summary describes what the scanner wrote. A removed,
    # damaged or replaced file can no longer support that coverage claim.
    expected = {d['hostname']: d
                for d in ((summary or {}).get('devices') or [])
                if isinstance(d, dict) and isinstance(d.get('hostname'), str)}
    observed = {}
    for host, data in all_data.items():
        collection = data.get('_collection', {})
        status = collection.get('status', 'current') if isinstance(collection, dict) else 'unavailable'
        observed[host] = status if status in ('current', 'stale') else 'unavailable'
    mismatch = {host for host, device in expected.items()
                if observed.get(host, 'unavailable') != device.get('status', 'current')
                or (host in all_data and not matches_summary(all_data[host], device))}
    if expected:
        mismatch.update(set(observed) - set(expected))
    counts = quality['status_counts']
    current = sum(status == 'current' for status in observed.values())
    stale = sum(status == 'stale' for status in observed.values())
    if invalid_files or mismatch or (sum(counts.values()) and
                                     (counts['current'] != current or counts['stale'] != stale)):
        total = max(sum(counts.values()), len(set(expected) | set(observed)), len(all_data) + len(invalid_files))
        counts.update(current=current, stale=stale, unavailable=total - current - stale)
        quality['complete'] = False
        add_warning('cache_coverage_mismatch',
                    'Available device snapshots do not match the Fabric Scan summary.',
                    devices=sorted(mismatch))
    if not quality['complete'] or counts.get('stale', 0) or counts.get('unavailable', 0):
        quality['complete'] = False
        add_warning(
            'partial_snapshot',
            'Trace uses partial fabric data; one or more device snapshots are stale or unavailable.',
            stale_devices=counts.get('stale', 0),
            unavailable_devices=counts.get('unavailable', 0),
            devices=sorted(mismatch | {host for host, device in expected.items() if device.get('status', 'current') != 'current'}),
        )

    timestamp = parse_iso_timestamp(quality.get('timestamp'))
    if timestamp is not None:
        age = int((datetime.now(timezone.utc) - timestamp).total_seconds())
        quality['age_seconds'] = age
        if age < -60:
            quality['complete'] = False
            add_warning('future_snapshot', 'Fabric Scan timestamp is in the future.', age_seconds=age)
        elif age > max_age_seconds('SCAN'):
            add_warning(
                'stale_snapshot',
                'Fabric data is older than the Tracepath freshness threshold.',
                age_seconds=age,
            )
    return quality

# ─── LLDP parsing ───

def load_lldp_data(all_data):
    """Parse lldp_results.ini -> neighbors, port_neighbors, link_status.
    neighbors: {device: set(neighbor_devices)}
    port_neighbors: {device: {port: neighbor_device}}
    link_status: {(device_a, device_b): {'up': N, 'down': N, 'fail': N}}

    Physical links are keyed by both endpoint ports, so reciprocal LLDP rows
    count once. Explicitly DOWN links remain in health data but are excluded
    from the routing graph.
    """
    neighbors = {}
    port_neighbors = {}  # {device: {port: neighbor}}
    link_status = {}
    quality = {
        'available': False,
        'timestamp': None,
        'age_seconds': None,
        'rows': 0,
        'invalid_rows': 0,
        'down_links': 0,
    }
    
    if not os.path.exists(lldp_file):
        return neighbors, port_neighbors, link_status, quality
    
    try:
        with open(lldp_file, encoding='utf-8') as f:
            content = f.read()

        if not content.strip():
            return neighbors, port_neighbors, link_status, quality
        quality['available'] = True
        first_nonempty = next((line.strip() for line in content.splitlines() if line.strip()), '')
        timestamp_match = re.match(
            r'^Created on (\d{4}-\d{2}-\d{2} \d{2}-\d{2}(?:-\d{2})?)$',
            first_nonempty,
        )
        if timestamp_match:
            raw_timestamp = timestamp_match.group(1)
            timestamp_format = '%Y-%m-%d %H-%M-%S' if raw_timestamp.count('-') == 4 else '%Y-%m-%d %H-%M'
            try:
                # Written before the clock was changed for summer time, or in
                # the hour that comes twice: the later reading that is not ahead of now.
                wall_time, now = datetime.strptime(raw_timestamp, timestamp_format), datetime.now(timezone.utc)
                first, second = (wall_time.replace(fold=fold).astimezone() for fold in (0, 1))
                parsed_timestamp = second if (second - now).total_seconds() <= 60 else first
                quality['timestamp'] = parsed_timestamp.isoformat()
                quality['age_seconds'] = int((now - parsed_timestamp).total_seconds())
            except ValueError:
                quality['timestamp'] = None
        
        # Resolve both sides before merging reciprocal rows or disputing
        # port ownership. Exact scan keys win. A short DOT label may fill
        # in one DNS suffix, never choose between sites or change a domain.
        names = {base(key).casefold(): base(key) for key in all_data}
        by_label = {}
        for key, name in names.items():
            by_label.setdefault(key.split('.', 1)[0], []).append(name)
        for label, matches in by_label.items():
            if len(matches) == 1:
                names.setdefault(label, matches[0])

        def scan_name(value):
            name = base(value).rstrip('.')
            return names.get(name.casefold(), name)

        current_device = None
        physical_links = {}
        invalid_neighbor_values = {
            '', '-', 'none', 'n/a', 'no-info', 'no_info', 'unknown', 'act-nbr'
        }

        # Reconcile both ends before exposing any adjacency. A one-sided
        # observation is useful only when no other row contradicts it.
        partners = {}
        reported = {}
        ambiguous = set()
        down_ports = set()
        heard = {}

        state_rank = {'up': 0, 'fail': 1, 'down': 2}
        for line in content.split('\n'):
            m = re.match(r'^=+\s+(\S+)\s+=+$', line)
            if m:
                current_device = scan_name(m.group(1))
                # Without a topology file a switch that was not read has no row
                heard.setdefault(current_device, 0)
                neighbors.setdefault(current_device, set())
                port_neighbors.setdefault(current_device, {})
                continue
            
            stripped = line.strip()
            if (not current_device or not stripped or stripped.startswith('-') or
                    stripped.startswith('Port') or stripped.startswith('Created')):
                continue
            
            parts = stripped.split()
            if len(parts) >= 7:
                local_port = parts[0]   # swp1s0
                validation_status = parts[1].upper()  # Pass/Fail/No-Info
                act_nbr_raw = parts[4]                # Actual neighbor
                act_nbr_port = parts[5]               # Actual neighbor port
                port_status = parts[6].upper()         # UP/DOWN/UNKNOWN

                local = (current_device, local_port)
                # A DOWN port normally loses its neighbor fields. Keep its
                # carrier state even when only the opposite end names the link.
                if port_status == 'DOWN':
                    down_ports.add(local)
                if act_nbr_raw == 'Ambiguous' and act_nbr_port.startswith(('local=', 'remote=')):
                    ambiguous.add(local)
                    continue
                if act_nbr_raw.lower() in invalid_neighbor_values:
                    # What the row says, not a gap in it: nearly every fabric
                    # has a port that nobody answers on
                    heard.setdefault(current_device, 0)
                    continue
                heard[current_device] = heard.get(current_device, 0) + 1

                act_nbr = scan_name(act_nbr_raw)
                quality['rows'] += 1
                if port_status == 'DOWN':
                    state = 'down'
                elif validation_status == 'FAIL':
                    state = 'fail'
                else:
                    state = 'up'

                remote_known = act_nbr_port.lower() not in invalid_neighbor_values
                remote = (act_nbr, act_nbr_port if remote_known else '')
                reported.setdefault(local, set()).add(remote)
                partners.setdefault(local, set()).add(remote)
                if remote_known:
                    partners.setdefault(remote, set()).add(local)
                # Keep a legacy unnumbered peer distinct from other ports.
                key = tuple(sorted((local, remote)))
                observation = physical_links.get(key)
                if observation is None:
                    physical_links[key] = {
                        'devices': tuple(sorted((current_device, act_nbr))),
                        'state': state,
                    }
                else:
                    if state_rank[state] > state_rank[observation['state']]:
                        observation['state'] = state
            elif parts and not stripped.startswith('='):
                quality['invalid_rows'] += 1

        quality['silent_devices'] = sorted(device for device, count in heard.items() if not count)
        disputed = ambiguous | {port for port, peers in partners.items() if len(peers) > 1}
        if disputed:
            quality['conflicting_ports'] = len(disputed)
            add_warning(
                'conflicting_lldp_ports',
                'Conflicting LLDP neighbor reports were excluded from the path graph.',
                conflicting_ports=len(disputed),
            )
        for endpoints, observation in physical_links.items():
            left, right = endpoints
            if disputed.intersection(endpoints):
                # A stale third claim does not invalidate a unique,
                # reciprocal pair. Never choose between competing reports.
                if (ambiguous.intersection(endpoints) or
                        reported.get(left) != {right} or reported.get(right) != {left}):
                    continue
            device_pair = observation['devices']
            status = link_status.setdefault(
                device_pair, {'up': 0, 'down': 0, 'fail': 0}
            )
            state = 'down' if down_ports.intersection(endpoints) else observation['state']
            status[state] += 1
            if state == 'down':
                quality['down_links'] += 1
                continue

            device_a, device_b = device_pair
            if device_a == device_b:
                continue  # A local cable cannot carry a transit hop.
            neighbors.setdefault(device_a, set()).add(device_b)
            neighbors.setdefault(device_b, set()).add(device_a)
            # A one-sided report with a known remote port proves the
            # reverse attachment too, after conflicts and down ports above.
            for (device, local_port), (neighbor, _) in ((left, right), (right, left)):
                if local_port:
                    port_neighbors.setdefault(device, {})[local_port] = neighbor
    except (OSError, UnicodeError, ValueError):
        quality['available'] = False

    return neighbors, port_neighbors, link_status, quality

def build_host_set(all_data, port_neighbors):
    """Identify hosts by cross-referencing bond ports with LLDP neighbors.
    A neighbor on a bond port = host. A neighbor on a non-bond port = fabric switch.
    """
    hosts = set()
    # A scanned switch is never a host: an MLAG peer sits on the peerlink
    # bond, and counting it as one removes both peers from the fabric graph.
    fabric_devices = {key.split(' ')[0].casefold() for key in all_data}
    
    for device_key, data in all_data.items():
        device_base = device_key.split(' ')[0] if ' ' in device_key else device_key
        bonds = data.get('bonds', {})
        if not bonds:
            continue
        
        # Collect all bond member ports
        bond_ports = set()
        for bond_name, members in bonds.items():
            if isinstance(members, str):
                for m in members.split():
                    bond_ports.add(m)
            elif isinstance(members, list):
                for m in members:
                    bond_ports.add(m)
        
        if not bond_ports:
            continue
        
        # port_neighbors keys are already canonical (base() of the LLDP
        # section header), so only an exact match identifies this device.
        # A prefix fallback would let leaf-1 absorb leaf-10's neighbors;
        # missing key = no LLDP data for the device, not a near-match.
        device_ports = port_neighbors.get(device_base)

        if not device_ports:
            continue
        
        # Any LLDP neighbor on a bond port = host
        for port, neighbor in device_ports.items():
            if port in bond_ports and neighbor.casefold() not in fabric_devices:
                hosts.add(neighbor)
    
    return hosts

def build_bond_peers(all_data, port_neighbors):
    """MLAG peers: scanned switches that face each other over a peerlink bond.

    They are same-tier neighbors, not uplinks, so neither the tier walk nor
    the transit layers may climb through them. Only a bond named like a
    peerlink qualifies; a bonded uplink to a spine stays an ordinary link.
    """
    fabric_devices = {key.split(' ')[0].casefold() for key in all_data}
    peers = {}
    for device_key, data in all_data.items():
        device = device_key.split(' ')[0]
        ports = port_neighbors.get(device) or {}
        bonds = data.get('bonds') or {}
        if not isinstance(bonds, dict):
            continue
        for bond_name, members in bonds.items():
            if 'peer' not in str(bond_name).lower():
                continue
            if isinstance(members, str):
                members = members.split()
            if not isinstance(members, list):
                continue
            for member in members:
                neighbor = ports.get(member)
                if neighbor and neighbor.casefold() in fabric_devices and neighbor != device:
                    peers.setdefault(device, set()).add(neighbor)
                    peers.setdefault(neighbor, set()).add(device)
    return peers

def determine_tiers(neighbors, hosts):
    """Determine Clos tiers using degree-based leaf identification + BFS.
    
    tier -1: host (identified via bond-port detection)
    tier  0: leaf  (lowest tier in fabric)
    tier  1: spine (1 hop from leaf)
    tier  2: core  (2 hops from leaf)
    
    Key problem: hosts may bond to spines (multi-homing), not just leaves.
    Naive BFS from host-connected devices would wrongly mark spines as tier 0.
    
    Solution: use fabric degree analysis to distinguish real leaves from
    host-connected spines. In Clos, a leaf's fabric degree (after removing
    hosts) is LOWER than its neighbors' average degree, because leaves only
    connect upward to spines. A spine connects to both leaves AND cores,
    giving it a higher degree than its individual neighbors' average.
    """
    if not neighbors:
        return {}
    
    tiers = {h: -1 for h in hosts}
    
    # Build fabric-only neighbor graph (exclude hosts)
    fabric_nbrs = {}
    for device, nbrs in neighbors.items():
        if device in hosts:
            continue
        clean = {n for n in nbrs if n not in hosts}
        if clean:
            fabric_nbrs[device] = clean
    
    if not fabric_nbrs:
        return tiers
    
    # ── Step 1: Find host-connected fabric devices ──
    host_connected = set()
    for device, nbrs in neighbors.items():
        if device in hosts or device not in fabric_nbrs:
            continue
        if any(n in hosts for n in nbrs):
            host_connected.add(device)
    
    if not host_connected:
        # No hosts detected at all — mark everything tier 0
        for d in fabric_nbrs:
            tiers[d] = 0
        return tiers
    
    # ── Step 2: Degree-based real leaf identification ──
    # Calculate fabric degree for every device (host connections excluded)
    degrees = {d: len(nbrs) for d, nbrs in fabric_nbrs.items()}
    
    # A real leaf has degree <= average of its neighbors' degrees.
    # A spine with host bonds has degree > average (it connects to
    # both leaves below AND cores above, inflating its degree).
    real_leaves = set()
    for device in host_connected:
        d_self = degrees.get(device, 0)
        nbrs = fabric_nbrs.get(device, set())
        if not nbrs:
            real_leaves.add(device)
            continue
        d_nbrs_avg = sum(degrees.get(n, 0) for n in nbrs) / len(nbrs)
        if d_self <= d_nbrs_avg:
            real_leaves.add(device)
    
    # Fallback: if ALL host-connected devices have high degree (all are spines),
    # take their lowest-degree fabric neighbors as real leaves instead.
    if not real_leaves:
        candidates = set()
        for device in host_connected:
            for nbr in fabric_nbrs.get(device, set()):
                if nbr not in host_connected:
                    candidates.add(nbr)
        if candidates:
            min_deg = min(degrees.get(d, 0) for d in candidates)
            real_leaves = {d for d in candidates
                          if degrees.get(d, 0) <= min_deg * 1.5}
    
    # Last resort: use host-connected as-is (original BFS behavior)
    if not real_leaves:
        real_leaves = host_connected
    
    # ── Step 3: BFS from real leaves ──
    for d in real_leaves:
        tiers[d] = 0
    
    visited = set(real_leaves) | hosts
    current_set = set(real_leaves)
    current_tier = 0
    
    while current_set:
        next_set = set()
        for device in current_set:
            for nbr in fabric_nbrs.get(device, set()):
                if nbr not in visited:
                    next_set.add(nbr)
                    visited.add(nbr)
        if next_set:
            current_tier += 1
            for d in next_set:
                tiers[d] = current_tier
        current_set = next_set
    
    # Any unreachable fabric device defaults to leaf
    for d in fabric_nbrs:
        if d not in tiers:
            tiers[d] = 0
    
    return tiers

def find_border_leaf_devices(src_vrf, all_data, tier_func):
    """Find ALL border leaves for inter-VRF / external traffic.
    
    Uses majority analysis: most leaves share the same default route
    nexthop pattern (pointing to spines). Border leaves have a DIFFERENT
    nexthop pattern (pointing to firewalls/routers).
    
    The "nexthop signature" is the set of exact ECMP nexthop addresses.
    The most common signature = regular leaves. Outliers = border leaves.
    A tied majority is intentionally treated as ambiguous: returning no
    border is safer than presenting a topology-order-dependent egress.
    """
    # Collect each leaf's default route nexthop signature.
    leaf_signatures = {}  # hostname -> tuple of exact nexthop addresses
    signature_tiers = {}
    
    for hostname in sorted(all_data):
        data = all_data[hostname]
        # Don't filter by tier — border leaves may get wrong tier from BFS
        # (they're not host-connected so BFS discovers them late).
        # The majority analysis itself separates border from non-border.
        if tier_func(hostname) < 0:  # only skip hosts (tier -1)
            continue
        
        routes = data.get('routes', {}).get(src_vrf, [])
        defaults = [r for r in routes if r.get('prefix') == '0.0.0.0/0']
        r, _ = find_best_route('0.0.0.0', {src_vrf: defaults}, src_vrf)
        if not route_is_usable(r):
            continue
        nh = r.get('nexthop', '')
        nexthops = set()

        if nh and nh not in ('', '-', 'ECMP', 'link-local', 'unreachable', 'connected'):
            try:
                parsed_nh = ipaddress.ip_address(nh)
                if isinstance(parsed_nh, ipaddress.IPv4Address):
                    nexthops.add(str(parsed_nh))
            except ValueError:
                pass

        if nh == 'ECMP':
            ecmp_nhs = r.get('ecmp_nexthops', [])
            for enh in ecmp_nhs:
                enh_ip = enh.get('ip', '')
                try:
                    parsed_nh = ipaddress.ip_address(enh_ip)
                    if isinstance(parsed_nh, ipaddress.IPv4Address):
                        nexthops.add(str(parsed_nh))
                except ValueError:
                    pass

        if nexthops:
            leaf_signatures[hostname] = tuple(sorted(nexthops))
            signature_tiers[hostname] = tier_func(hostname)
    
    if not leaf_signatures:
        return []
    
    # All signatures contribute to the majority because incomplete LLDP often
    # leaves regular leaves un-tiered. Once outliers are known, however, a
    # confirmed tier-0 outlier is always preferred; known spine/core outliers
    # are never returned while any tier-0 signature evidence exists.
    if len(leaf_signatures) < 2:
        return []

    # Find the most common signature (= regular leaves pointing to spines)
    from collections import Counter
    sig_counts = Counter(leaf_signatures.values())
    ranked_signatures = sorted(
        sig_counts.items(), key=lambda item: (-item[1], item[0])
    )
    if not ranked_signatures:
        return []
    if len(ranked_signatures) > 1 and ranked_signatures[0][1] == ranked_signatures[1][1]:
        return []
    most_common_sig = ranked_signatures[0][0]
    most_common_count = ranked_signatures[0][1]
    if most_common_count < 2 or most_common_count * 2 <= len(leaf_signatures):
        return []
    
    # Border leaves = leaves with a DIFFERENT signature than the majority
    outliers = [h for h, sig in leaf_signatures.items() if sig != most_common_sig]
    tier_zero_outliers = [h for h in outliers if signature_tiers.get(h) == 0]
    if tier_zero_outliers:
        return sorted(tier_zero_outliers)
    if any(tier == 0 for tier in signature_tiers.values()):
        return []
    if outliers:
        add_warning(
            'border_inference_low_confidence',
            'Border inference used devices without a confirmed leaf tier.'
        )
    return sorted(outliers)

# ─── Main logic ───

try:
    all_data, summary, invalid_files = load_snapshot()
    if not all_data:
        print(json.dumps({"error": "No cached data. Run Fabric Scan first."}))
        exit()

    data_quality = load_data_quality(all_data, summary, invalid_files)
    # A missing FIB does not remove a switch from LLDP or make a shared
    # short hostname unambiguous. Retain its identity without adding routes.
    for filename in invalid_files:
        all_data[os.path.splitext(filename)[0]] = {}
    lldp_neighbors, lldp_port_neighbors, lldp_link_status, lldp_quality = load_lldp_data(all_data)
    data_quality['lldp'] = lldp_quality
    if not lldp_quality.get('available'):
        add_warning(
            'lldp_snapshot_missing',
            'LLDP topology data is unavailable; transit-hop coverage may be incomplete.'
        )
    elif lldp_quality.get('age_seconds') is not None and lldp_quality['age_seconds'] < -60:
        data_quality['complete'] = False
        add_warning('future_lldp_snapshot', 'LLDP timestamp is in the future.',
                    age_seconds=lldp_quality['age_seconds'])
    elif lldp_quality.get('age_seconds') is not None and lldp_quality['age_seconds'] > max_age_seconds('LLDP'):
        add_warning(
            'stale_lldp_snapshot',
            'LLDP topology data is older than the Tracepath freshness threshold.',
            age_seconds=lldp_quality['age_seconds'],
        )
    if lldp_quality.get('invalid_rows', 0):
        add_warning(
            'partial_lldp_snapshot',
            'Some LLDP rows were incomplete.',
            invalid_rows=lldp_quality['invalid_rows'],
        )

    known_hosts = build_host_set(all_data, lldp_port_neighbors)
    # Only switches are scanned, so an LLDP neighbor without a snapshot is an
    # endpoint (routed GPU server, firewall) even when it is not on a bond.
    # Names are compared without case: a spelling difference must not turn a
    # switch into a host.
    scanned_devices = {base(key).casefold() for key in all_data}
    known_hosts |= {device for device in lldp_neighbors
                    if device.casefold() not in scanned_devices}
    bond_peers = build_bond_peers(all_data, lldp_port_neighbors)
    device_tiers = determine_tiers(
        {device: nbrs - bond_peers.get(device, set())
         for device, nbrs in lldp_neighbors.items()},
        known_hosts,
    )
    
    # ─── Find device by IP (prefer leaf tier) ───
    
    def get_tier(hostname):
        b = base(hostname)
        if hostname in device_tiers: return device_tiers[hostname]
        if b in device_tiers: return device_tiers[b]
        for d, t in device_tiers.items():
            if base(d) == b: return t
        return 999
    
    loopbacks = {}
    for hostname in sorted(all_data):
        addresses = all_data[hostname].get('loopbacks')
        if isinstance(addresses, list):
            for address in {value for value in addresses if isinstance(value, str) and value}:
                loopbacks.setdefault(address, []).append(hostname)

    def loopback_owners(ip):
        return loopbacks.get(ip, []) if isinstance(ip, str) else []

    def vrf_loopback_owners(ip):
        """[(switch, VRF)] with this address on the VRF device itself."""
        return [(hostname, v) for hostname in sorted(all_data)
                for v, addresses in (all_data[hostname].get('vrf_loopbacks') or {}).items() if ip in addresses]

    def own_addresses(ip):
        """{VRF: switches} with this address on a VLAN, its virtual gateway or a routed port."""
        found = {}
        for hostname in sorted(all_data):
            for row in all_data[hostname].get('addresses') or []:
                # The fabric is no way to the management port
                if row.get('ip') == ip and not str(row.get('interface')).startswith('eth'):
                    found.setdefault(row.get('vrf') or 'default', set()).add(hostname)
        return found

    # Routes name the address that a switch has on its own interface.
    switch_addresses = {route.get('src') for data in all_data.values()
                        for routes in (data.get('routes') or {}).values() for route in routes}

    def stale_device(hostname):
        collection = all_data[hostname].get('_collection')
        return isinstance(collection, dict) and collection.get('status', 'current') != 'current'

    def fabric_degree(hostname):
        return len([n for n in lldp_neighbors.get(base(hostname), set())
                    if n not in known_hosts])

    def connected_route(route, ip):
        return (route.get('protocol') in ('connected', 'kernel', 'local')
                and route_is_usable(route)
                and prefix_match(ip, route.get('prefix', '')) > 0)

    def forwards_elsewhere(data, vrf, ip):
        route, length = find_best_route(ip, data.get('routes', {}), vrf)
        return (length > 0 and route_is_usable(route)
                and route.get('nexthop') not in (None, '', '-', 'connected', ip))

    def neighbor_location(data, arp):
        """Return local, unconfirmed or remote based on this VRF and interface."""
        vrf = arp.get('vrf') or 'default'
        iface = arp.get('interface') or ''
        # A stretched SVI is connected on every VTEP. An explicitly remote
        # advertisement there cannot identify the host's local attachment.
        if str(arp.get('state')).upper() in ('FAILED', 'INCOMPLETE'):
            return 'invalid'
        if arp.get('extern_learn') or forwards_elsewhere(data, vrf, arp['ip']):
            return 'remote'
        # Old snapshots have the NOARP state but no extern_learn flag.
        remote_hint = arp.get('state') == 'NOARP'
        # A more specific route (or equal prefix with a better metric)
        # supersedes stale neighbors on an older connected interface.
        route, length = find_best_route(arp['ip'], data.get('routes', {}), vrf)
        if length > 0 and route_is_usable(route):
            output = route.get('interface') or ''
            members = (data.get('bonds') or {}).get(output) or []
            if isinstance(members, str):
                members = members.split()
            matches = iface and (iface == output or iface in members)
            if iface and output and not matches:
                return 'invalid'
            if connected_route(route, arp['ip']):
                return 'local' if matches or not remote_hint else 'invalid'
        return 'remote' if remote_hint else 'unconfirmed'

    # (address, VRF) -> every switch that its host is attached to
    attachments = {}

    def leads_to(hostname, interface, switches):
        """Whether a port or bond connects to nothing but these switches."""
        members = (all_data[hostname].get('bonds') or {}).get(interface) or [interface]
        if isinstance(members, str):
            members = members.split()
        ports = lldp_port_neighbors.get(base(hostname), {})
        neighbors = {ports[member] for member in members if member in ports}
        return bool(neighbors) and neighbors <= {base(name) for name in switches}

    def attached_switches(ip, vrf, switches):
        """The switches one host is attached to, [] when it is not one host.

        EVPN multihoming and MLAG make a host the neighbor of two switches,
        with the same MAC address. A switch that has this MAC behind a tunnel
        or behind one of the others has only resolved the address.
        """
        macs, attached = set(), set()
        for hostname in switches:
            data = all_data[hostname]
            for arp in data.get('arp', []):
                if (arp.get('ip') != ip or (arp.get('vrf') or 'default') != vrf
                        or neighbor_location(data, arp) != 'local'):
                    continue
                mac = str(arp.get('mac') or '').lower()
                macs.add(mac)
                vlan = re.search(r'(?:^vlan|\.)(\d+)$', arp.get('interface') or '')
                learned = [row for row in data.get('mac') or []
                           if str(row.get('mac')).lower() == mac
                           and (not vlan or str(row.get('vlan')) == vlan[1])]
                if not learned or any(
                        not row.get('remote')
                        and not leads_to(hostname, row.get('interface'), switches - {hostname})
                        for row in learned):
                    attached.add(hostname)
        return sorted(attached) if len(macs) == 1 and '' not in macs else []

    def find_device_prefer_leaf(ip, prefer_vrf=None, require_vrf=False,
                                allow_route_fallback=True, routing_from=None):
        # A switch loopback/VTEP address belongs to the switch that reports
        # it on lo (default VRF). EVPN installs the same address as a
        # neighbor on every other VTEP, so ARP evidence would pick whichever
        # device sorts first instead of the owner.
        owners = loopback_owners(ip)
        attached_only = False
        if owners:
            if not (require_vrf and prefer_vrf and prefer_vrf != 'default'):
                current = [owner for owner in owners if not stale_device(owner)]
                eligible = current or owners
                if len(eligible) != 1:
                    add_warning('ambiguous_loopback',
                                'A shared loopback cannot identify a unique path endpoint.',
                                ip=ip, devices=eligible)
                    # The VTEP address of an MLAG pair is at home on both
                    pair = all(base(other) in bond_peers.get(base(eligible[0]), ()) for other in eligible[1:])
                    (no_way if pair else emit_trace_error)(
                        f"Loopback {ip} has multiple owners: {', '.join(eligible)}.", candidate_devices=eligible)
                return eligible[0], 'default'
            # A tenant VRF was asked for. The address can also be a host
            # there (overlapping address space), but only a neighbor entry
            # on a switch with the subnet connected in that VRF shows it.
            attached_only = True
        own = own_addresses(ip)
        candidates = [(hostname, v, False, fabric_degree(hostname))
                      for hostname, v in {*vrf_loopback_owners(ip), *((name, v) for v, names in own.items() for name in names)}
                      if not (require_vrf and prefer_vrf and v != prefer_vrf)]
        remote_vrfs = set()
        for hostname in sorted(all_data):
            data = all_data[hostname]
            for arp in data.get('arp', []):
                if arp.get('ip') == ip:
                    v = arp.get('vrf', 'default') or 'default'
                    # The other switches of a VLAN have the address of a switch as a neighbor, like a host's
                    if v in own or require_vrf and prefer_vrf and v != prefer_vrf:
                        continue
                    location = neighbor_location(data, arp)
                    if location in ('remote', 'invalid'):
                        remote_vrfs.add(v)
                        continue
                    if attached_only and location != 'local':
                        continue
                    # Fabric degree: leaf has fewer fabric neighbors than spine.
                    # Use this to prefer leaf over spine when both have connected routes.
                    candidates.append((hostname, v, location != 'local', fabric_degree(hostname)))
        if not candidates and allow_route_fallback and not attached_only:
            for hostname in sorted(all_data):
                data = all_data[hostname]
                for v in sorted(data.get('routes', {})):
                    if require_vrf and prefer_vrf and v != prefer_vrf:
                        continue
                    if (v not in remote_vrfs and any(connected_route(r, ip) for r in data['routes'][v])
                            and not forwards_elsewhere(data, v, ip)):
                        candidates.append((hostname, v, 0, fabric_degree(hostname)))
        if not candidates:
            return None, None
        candidate_vrfs = {candidate[1] for candidate in candidates}
        if prefer_vrf not in candidate_vrfs and len(candidate_vrfs) > 1:
            emit_trace_error(
                f"IP {ip} is present in multiple VRFs ({', '.join(sorted(candidate_vrfs))}); "
                "specify a VRF for this trace.",
                candidate_vrfs=sorted(candidate_vrfs),
            )
        # Within a VRF a host can move. A stale local attachment must not
        # displace a current neighbor on a different switch.
        def sort_key(x):
            vrf_match = 0 if (prefer_vrf and x[1] == prefer_vrf) else 1
            return (vrf_match, stale_device(x[0]), x[2], x[3], base(x[0]), x[0], x[1])
        candidates.sort(key=sort_key)
        selected, vrf = candidates[0][:2]
        stale = {host for host, v, *_ in candidates if v == vrf and stale_device(host)}
        confirmed = {host for host, v, unconfirmed, _ in candidates if v == vrf and not unconfirmed}
        # Of a rack that did not answer, both switches are as old
        local = confirmed - stale or confirmed

        def routed_to(switches):
            """Those that the route of the other end to this address names."""
            via = set()
            if routing_from:
                route, length = find_best_route(ip, all_data[routing_from]['routes'], vrf)
                if length > 0 and route_is_usable(route):
                    via = {m.get('ip') or m.get('nexthop')
                           for m in route.get('ecmp_nexthops') or [route]}
            return {host for host in switches if via.intersection(all_data[host].get('loopbacks') or [])}

        if vrf in own:
            # It does not move, also when the tables of its switch are old. Of a gateway
            # that several switches share, the first one on the way answers; as the
            # source it is any of them, and the other end says which.
            near = {leaf for (source, _), leaves in attachments.items() if source == source_ip for leaf in leaves}
            attached = sorted(routing_from and (near & own[vrf] or routed_to(own[vrf]) or local) or own[vrf])
            attachments[ip, vrf] = attached
            return attached[0], vrf
        attached = [selected]
        if len(local) > 1:
            # A stretched VLAN can have multiple local records, even with
            # different MACs. Only a specific route can disambiguate them,
            # unless they are the records of one host on several switches.
            routed = routed_to(local)
            attached = (list(routed) if len(routed) == 1
                        else attached_switches(ip, vrf, routed or local))
            if not attached and local <= stale:
                attached = [selected]
            if not attached:
                add_warning('ambiguous_endpoint', 'Several devices report a local endpoint.',
                            ip=ip, vrf=vrf, devices=sorted(local))
                no_way(f"Cannot identify a unique switch for {ip} in VRF {vrf}.",
                                 candidate_devices=sorted(local))
            selected = attached[0]
        if stale and selected not in stale:
            add_warning('stale_endpoint_conflict',
                        'Current endpoint evidence supersedes a stale attachment on another switch.',
                        ip=ip, vrf=vrf, device=selected, devices=sorted(stale), stale_devices=sorted(stale))
        attachments[ip, vrf] = attached
        return selected, vrf
    
    # ─── Find on-path devices using LLDP neighbors ───
    
    def get_lldp_neighbors(device_name):
        """Get LLDP neighbors for a device (try base name match)."""
        b = base(device_name)
        if b in lldp_neighbors:
            return lldp_neighbors[b]
        for d, nbrs in lldp_neighbors.items():
            if base(d) == b:
                return nbrs
        return set()
    
    def get_link_health(src_device, dst_devices):
        """Count canonical links; validation mismatches are still physically up."""
        up, down, mismatch = 0, 0, 0
        b_src = base(src_device)
        seen_pairs = set()
        for dst in sorted(set(dst_devices)):
            b_dst = base(dst)
            if not b_src or not b_dst or b_src == b_dst:
                continue
            pair = tuple(sorted((b_src, b_dst)))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            status = lldp_link_status.get(pair, {})
            mismatched_links = status.get('fail', 0)
            up += status.get('up', 0) + mismatched_links
            down += status.get('down', 0)
            mismatch += mismatched_links
        return up, down, mismatch
    
    def find_on_path_layers(src_device, dst_device, first_hops=None):
        """Find spine and core layers between source and dest using LLDP.
        Returns list of layers, each layer is a list of device names.
        
        Tier-independent approach: instead of relying on BFS tier numbers
        (which can be wrong when not all leaves have hosts), we identify
        spines as "LLDP neighbors of a leaf that are NOT hosts and NOT
        other leaves". Cores are "spine neighbors that bridge to the
        other pod's spines".
        """
        src_nbrs = get_lldp_neighbors(src_device)
        if first_hops is not None:
            src_nbrs = src_nbrs & first_hops
        dst_nbrs = get_lldp_neighbors(dst_device)
        
        # Spine = LLDP neighbor of leaf that is:
        #   - NOT a host (tier -1)
        #   - NOT the other leaf
        #   - EXISTS in fabric data (all_data) → excludes firewalls, routers, etc.
        def is_fabric_device(d):
            """Check if device exists in fabric-scan data (managed switch)."""
            b = base(d)
            return any(base(k) == b for k in all_data)
        
        #   - NOT its MLAG peer (same tier, reached over the peerlink)
        src_peers = bond_peers.get(base(src_device), set())
        dst_peers = bond_peers.get(base(dst_device), set())
        src_spines = sorted([d for d in src_nbrs
                            if d not in known_hosts and get_tier(d) != -1
                            and d not in src_peers
                            and d != dst_device and is_fabric_device(d)])
        dst_spines = sorted([d for d in dst_nbrs
                            if d not in known_hosts and get_tier(d) != -1
                            and d not in dst_peers
                            and d != src_device and is_fabric_device(d)])

        # A layer is only on-path when both leaf sides have an active LLDP
        # attachment. Do not fill a missing side with the other side's spine;
        # that would reintroduce an explicitly DOWN edge into the rendering.
        if not src_spines or not dst_spines:
            return []
        
        # Shared spines (same pod)
        shared = sorted(set(src_spines) & set(dst_spines))
        
        if shared:
            # Same pod: leaf → shared_spines → leaf (3-stage)
            # In Clos, same-pod traffic NEVER goes through cores.
            # Single spine layer — ascending and descending are the SAME devices.
            return [
                {"tier": 1, "devices": shared, "label": "Spine"}
            ]
        else:
            # Cross-pod: leaf → src_spines → cores → dst_spines → leaf
            # Core = neighbor of src_spine that also connects to any dst_spine.
            # Must NOT be a src_spine or dst_spine itself (avoid spine-to-spine).
            all_spines = set(src_spines) | set(dst_spines)
            dst_spines_set = set(dst_spines)
            cores = set()
            for spine in src_spines:
                for nbr in get_lldp_neighbors(spine):
                    if nbr in all_spines or nbr in known_hosts:
                        continue  # skip other spines and hosts
                    # Check if this device bridges to dst pod
                    nbr_neighbors = get_lldp_neighbors(nbr)
                    if dst_spines_set & nbr_neighbors:
                        cores.add(nbr)
            
            if not cores:
                # One side hangs off the layer above the other side's spines
                # (a border leaf on the super spines):
                # leaf → spines → super spines → border, no third layer.
                if base(dst_device) in {base(d) for d in src_nbrs}:
                    return []
                src_side = sorted(s for s in src_spines
                                  if get_lldp_neighbors(s) & dst_spines_set)
                dst_side = sorted(d for d in dst_spines
                                  if get_lldp_neighbors(d) & set(src_spines))
                if not src_side or not dst_side:
                    return []

                # The upper layer is the one with no host-facing switch
                # below it apart from the two ends of this segment.
                ends = ({base(src_device), base(dst_device)}
                        | src_peers | dst_peers)

                def serves_leaves(devices):
                    return any(
                        get_lldp_neighbors(n) & known_hosts
                        for d in devices for n in get_lldp_neighbors(d)
                        if n not in ends and n not in known_hosts
                    )

                src_lower, dst_lower = serves_leaves(src_side), serves_leaves(dst_side)

                def attachment_layer(devices, upper):
                    return {"tier": 2 if upper else 1, "devices": devices,
                            "label": "Core" if upper else "Spine"}

                return [attachment_layer(src_side, dst_lower and not src_lower),
                        attachment_layer(dst_side, src_lower and not dst_lower)]
            # Only advertise spines on a complete leaf-to-leaf path.
            # Each selected core has at least one attachment on both sides.
            def connected_spines(candidates):
                return [s for s in candidates if get_lldp_neighbors(s) & cores]

            return [
                {"tier": 1, "devices": connected_spines(src_spines), "label": "Spine"},
                {"tier": 2, "devices": sorted(cores), "label": "Core"},
                {"tier": 1, "devices": connected_spines(dst_spines), "label": "Spine"},
            ]

    # ─── Follow the tables switch by switch ───
    # The way below joins the switch of the source and the switch of the destination by the
    # layers between them. That does not fit when a switch on the way bridges or routes for
    # others: gateways that are not on the switch of the host, another site behind a border, a
    # route of its own to a machine, an address that a server announces. So the tables have the
    # last word, and the only one where the way below finds no answer.

    fabric_names = {base(key): key for key in sorted(all_data, reverse=True)}
    mac_rows, interface_vrfs, routes_found, switch_owned, seats, unheard, cut_off = {}, {}, {}, {}, {}, set(), {}

    def no_tables(device):
        """A switch or machine that LLDP names and NFA has no routing tables of."""
        return not (all_data.get(device) or {}).get('routes')

    def neighbors_behind(device, interface):
        """What LLDP shows behind a port, a bond or a VLAN of one: scanned switches by their key."""
        name = str(interface).split('.')[0]
        members = (all_data[device].get('bonds') or {}).get(name) or [name]
        if isinstance(members, str):
            members = members.split()
        ports = lldp_port_neighbors.get(base(device), {})
        return {fabric_names.get(ports[member], ports[member]) for member in members if member in ports}

    def switches_behind(device, interface):
        return {name for name in neighbors_behind(device, interface) if name in all_data}

    # In the list of devices, and no answer of it yet
    unread_switches = {base(name) for name in {*all_data, *(row.get('hostname') for row in (summary or {}).get('devices') or []
                                                             if isinstance(row, dict))} if name and no_tables(name)}

    def beyond(device, interface):
        """Every switch behind a port, also one without tables: it is in the list of devices or at a peerlink."""
        return {name for name in neighbors_behind(device, interface) if name in all_data
                or base(name) in unread_switches or str(interface).startswith('peerlink')}

    def at_peerlink(device):
        """Who is at the peerlink of a switch, also one without tables."""
        return {base(peer) for bond in all_data[device].get('bonds') or {} if str(bond).startswith('peerlink')
                for peer in neighbors_behind(device, bond)}

    def best_route(device, vrf, ip):
        key = (device, vrf, ip)
        if key not in routes_found:
            routes_found[key] = find_best_route(ip, all_data[device].get('routes') or {}, vrf)
        return routes_found[key]

    def vlan_of(interface):
        number = re.search(r'(?:^vlan|\.|^br(?:idge)?[-_]?)(\d+)', str(interface or ''))
        return number[1] if number else ''

    def vrf_of(device, interface):
        """The VRF of an interface, None when no table of the switch has it."""
        if device not in interface_vrfs:
            data = all_data[device]
            interface_vrfs[device] = {row.get('interface'): vrf for vrf, routes in (data.get('routes') or {}).items()
                                      for row in routes if row.get('protocol') == 'kernel'}
            interface_vrfs[device].update((row.get('interface'), row.get('vrf') or 'default')
                                          for table in ('arp', 'addresses') for row in data.get(table) or [])
        return interface_vrfs[device].get(interface)

    def learned(device, mac, vlan):
        """{(port, None) or (tunnel, its far end or '')} where a switch has this MAC address."""
        if (device, mac) not in mac_rows:
            mac_rows[device, mac] = [row for row in all_data[device].get('mac') or [] if str(row.get('mac')).lower() == mac]
        found = set()
        for row in mac_rows[device, mac]:
            if vlan and row.get('vlan') and str(row['vlan']) != vlan:
                continue
            port = str(row.get('interface') or '')
            tunnel = row.get('remote') or row.get('remote_vtep') or port.startswith(('vxlan', 'vni'))
            found.update((port, end) for end in (row.get('remote_vteps') or [row.get('remote_vtep') or ''] if tunnel else [None]))
        # One row of a tunnel names the VLAN, another one the far end
        return {(port, end) for port, end in found if end != ''} or found

    def switches_at(device, port, mac, vlan):
        """The switches behind a port that has a MAC address. Where LLDP shows nobody, the other one of an MLAG
        pair says it: the same access switch is at both."""
        found = beyond(device, port)
        if not (found or neighbors_behind(device, port) or port.startswith('peerlink')):
            pair = {fabric_names.get(name) for name in bond_peers.get(base(device), ())} | {
                owner for address in all_data[device].get('loopbacks') or () for owner in loopback_owners(address)}
            for other in pair - {device, None}:
                for its_port, end in learned(other, mac, vlan):
                    found |= beyond(other, its_port) if end is None and not its_port.startswith('peerlink') else set()
        return found - {device}

    def plugged_in(mac, vlan):
        """{switch: port} where a MAC address is behind a port that leads to no other switch."""
        found = {device: port for device in sorted(all_data)
                 for port, end in sorted(learned(device, mac, vlan), key=str)
                 if end is None and not (port.startswith('peerlink') or switches_at(device, port, mac, vlan))}
        # A switch without any neighbor in LLDP does not tell its uplinks from its other ports
        sure = [device for device in found if lldp_neighbors.get(base(device))]
        return {device: port for device, port in found.items()
                if not sure or device in sure or any(paired(device, other) for other in sure)}

    def unread_behind(mac, vlan):
        """The switches without tables that others have a MAC address behind."""
        return {base(peer) for device in sorted(all_data) for port, end in learned(device, mac, vlan) if end is None
                for peer in switches_at(device, port, mac, vlan) if no_tables(peer)}

    def gone(device):
        """Whether a switch that has not answered is off or cut off: it had routes to the loopbacks of others
        that have answered, and none of them has one to its own."""
        def reaches(name, addresses):
            return any(length == 32 and route_is_usable(route)
                       for route, length in (best_route(name, 'default', address) for address in addresses))

        if device not in cut_off:
            own = {name: [address for address in data.get('loopbacks') or [] if loopback_owners(address) == [name]]
                   for name, data in all_data.items() if name == device or not stale_device(name) and data.get('routes')}
            mine = own.pop(device)
            cut_off[device] = bool(stale_device(device) and mine) and reaches(
                device, (address for addresses in own.values() for address in addresses)) and not any(
                reaches(name, mine) for name in own)
        return cut_off[device]

    def paired(device, other):
        """Whether two switches are an MLAG pair: by their peerlink, or by the VTEP address that they share."""
        return base(other) in bond_peers.get(base(device), ()) or bool(
            set(all_data[device].get('loopbacks') or ()).intersection(all_data[other].get('loopbacks') or ()))

    def still_behind(device, mac, vlan, ip, vrfs):
        """Whether those that have answered have a host behind this switch, or know of no other place."""
        elsewhere = False
        machine = {name for port, end in learned(device, mac, vlan) if end is None for name in neighbors_behind(device, port)}
        for other in sorted(all_data):
            for port, end in learned(other, mac, vlan) if other != device and not stale_device(other) else ():
                there = set(loopback_owners(end) if end else switches_behind(other, port) if end is None else ())
                if device in there:
                    return True
                # At a port of its own, unless the two are an MLAG pair or LLDP shows one machine at both
                elsewhere |= bool(end and there) or end is None and not (
                    beyond(other, port) or paired(device, other) or machine & neighbors_behind(other, port))
        # With EVPN multihoming the route to the host has the VTEPs of all its switches
        return not elsewhere or any(
            length == 32 and device in loopback_owners(member.get('ip') or member.get('nexthop'))
            for other in sorted(all_data) if other != device and not stale_device(other)
            for vrf in vrfs for route, length in [best_route(other, vrf, ip)] if route
            for member in route.get('ecmp_nexthops') or [route])

    def missed(device, ip, vrf):
        """'lost' when a switch cannot reach a host in its VLAN for certain, else 'unknown'.

        EVPN brings the MAC address of every host of a joined VLAN. Without EVPN a switch may
        just not have asked for the host yet, and an address of a switch is not announced.
        """
        host = None if holders(ip) else seat(ip, vrf)
        by_evpn = any(row.get('remote') or str(row.get('interface')).startswith(('vxlan', 'vni'))
                      for row in all_data[device].get('mac') or [])
        return 'lost' if host and by_evpn and not learned(device, host['mac'], '') else 'unknown'

    def remote_entry(arp):
        return bool(arp.get('extern_learn')) or arp.get('state') == 'NOARP'

    def unresolved(arp):
        return not arp.get('mac') or str(arp.get('state')).upper() in ('FAILED', 'INCOMPLETE')

    def seat(ip, vrf, only=False):
        """Where one host is: its MAC address, VLAN, neighbor entries and {switch: port}; "silent" are the
        switches that have a neighbor entry for it and its MAC address on no port.

        None when no switch or more than one MAC address has the address, in this VRF if it is known there.
        """
        if (ip, vrf, only) in seats:
            return seats[ip, vrf, only]
        seats[ip, vrf, only] = None
        entries = [(device, arp) for device in sorted(all_data) for arp in all_data[device].get('arp') or []
                   if arp.get('ip') == ip and not unresolved(arp)]
        here = [entry for entry in entries if (entry[1].get('vrf') or 'default') == vrf]
        fresh = here if here or only else entries
        fresh = [entry for entry in fresh if not stale_device(entry[0])] or fresh
        macs = {str(arp['mac']).lower() for _, arp in fresh}
        if len(macs) != 1:
            return None
        mac, = macs
        entries = [(device, arp) for device, arp in entries if str(arp['mac']).lower() == mac]
        vlans = {vlan_of(arp.get('interface')) for _, arp in fresh}
        if here:
            # A switch can have the VLAN in another VRF: an interface without an address is in VRF default
            entries = [entry for entry in entries if entry in here or vlan_of(entry[1].get('interface')) in vlans - {''}]
            vlans = {vlan_of(arp.get('interface')) for _, arp in entries}
        vlan = vlans.pop() if len(vlans) == 1 else ''
        ports = plugged_in(mac, vlan)
        # The tables of a switch that did not answer are old. The others know whether the host still is there
        vrfs = sorted({arp.get('vrf') or 'default' for _, arp in entries})
        ports = {device: port for device, port in ports.items()
                 if not stale_device(device) or not gone(device) and still_behind(device, mac, vlan, ip, vrfs)} or ports
        entries = [entry for entry in entries if not gone(entry[0]) or entry[0] in ports] or entries
        if not ports:
            # A routed port has no MAC table, and its rows age before a neighbor entry does
            for device, arp in entries:
                port = str(arp.get('interface'))
                if not (remote_entry(arp) or learned(device, mac, vlan) or port.startswith('eth')
                        or beyond(device, port)):
                    ports[device] = port
                    mac_rows[device, mac] = [{'interface': port, 'vlan': vlan}]
                    if vlan_of(port) and not port.startswith(('swp', 'bond')) and all_data[device].get('mac'):
                        unheard.add((device, mac))
        seats[ip, vrf, only] = {'mac': mac, 'vlan': vlan, 'entries': entries, 'ports': ports,
                                'silent': sorted(device for device in ports if (device, mac) in unheard)}
        return seats[ip, vrf, only]

    def doubled(ip, vrf):
        """What to say of an address that has more than one MAC address at ports of the fabric, else ''."""
        found = {}
        for device in sorted(all_data):
            for arp in all_data[device].get('arp') or []:
                name = arp.get('vrf') or 'default'
                if arp.get('ip') == ip and name == (vrf or name) and not (unresolved(arp) or stale_device(device)):
                    mac, macs = str(arp['mac']).lower(), found.setdefault(name, {})
                    macs[mac] = macs.get(mac) or sorted(plugged_in(mac, vlan_of(arp.get('interface'))))
        for name, macs in sorted(found.items()):
            places = [f"{mac} on {', '.join(devices)}" for mac, devices in sorted(macs.items()) if devices]
            if len(places) > 1:
                return f"{ip} has more than one MAC address in VRF {name}, {' and '.join(places)}."
        return ''

    def routers(host, ip, vrf):
        """{(switch, VRF)} with the network of a host on an interface of their own, its own switch first."""
        found = set()
        for device, arp in host['entries']:
            own_vrf = arp.get('vrf') or 'default'
            if any(connected_route(route, ip) and re.sub(r'-v\d+$', '', route.get('interface') or '') == arp.get('interface')
                   for route in (all_data[device].get('routes') or {}).get(own_vrf, [])):
                found.add((device, own_vrf))
        found = {pair for pair in found if pair[1] == vrf} or found
        return {pair for pair in found if pair[0] in host['ports']} or found

    def holders(ip):
        """{(switch, VRF): its interfaces} that have an address themselves."""
        if not switch_owned:
            for device, data in all_data.items():
                for vrf, addresses in [('default', data.get('loopbacks') or []), *(data.get('vrf_loopbacks') or {}).items()]:
                    for address in addresses:
                        switch_owned.setdefault(address, {}).setdefault((device, vrf), set()).add('')
                for row in data.get('addresses') or []:
                    # The fabric is no way to the management port
                    if not str(row.get('interface')).startswith('eth'):
                        switch_owned.setdefault(row.get('ip'), {}).setdefault(
                            (device, row.get('vrf') or 'default'), set()).add(row.get('interface'))
        return switch_owned.get(ip, {})

    def place(ip, vrf):
        """({(switch, VRF)} that have an address themselves, the host that has it), one of them at most. Two
        tenants can use one address, so what the VRF knows that was asked for comes first."""
        own = set(holders(ip))
        here = {pair for pair in own if pair[1] == vrf}
        if here or own and not vrf:
            return here or own, None
        host = seat(ip, vrf, only=bool(own))
        return (own, None) if own and not (host and host['ports']) else (set(), host)

    def next_hops(device, vrf, port, gateway):
        """{switch: VRF} that have the address of a next hop: in the VRF of the port, or on the same VLAN where
        the other end has another name for the VRF."""
        if gateway.startswith(('169.254.', 'fe80')):
            return {}
        own = vrf_of(device, port) or vrf
        pairs = {pair: interfaces for pair, interfaces in sorted(holders(gateway).items()) if pair[0] != device}
        return dict(pair for pair in pairs if pair[1] == own) or dict(
            pair for pair, interfaces in pairs.items() if vlan_of(port) and vlan_of(port) in map(vlan_of, interfaces))

    def onward(state, target, doors):
        """What follows on a state: (1 on another switch or 0, state), ('end', (port, next hop)), ('lost', text)
        where the switch has no way on, ('unknown', text) where NFA does not see it, ('dark', (port, next
        hop)) for a port where LLDP shows nobody, or ('unread', (None, VTEP)) at a switch without tables.

        ('route', switch, VRF)                      the switch looks the target up
        ('tunnel', switch, far end, then)           on the way to a VTEP, and there as 'then' says
        ('bridge', switch, MAC, VLAN, owner, then)  in a VLAN, to a host ('end', next hop) or to a switch:
                                                    owner is (its address, ((switch, VRF) that have it, ...))
        doors: {(switch, VRF)} that have the target on an interface of their own
        """
        kind, device, *rest = state
        if no_tables(device):
            # Only its cables are known
            near = {fabric_names.get(name) for name in lldp_neighbors.get(base(device), ())}
            if kind == 'tunnel' and not loopback_owners(rest[0]):
                # Its own VTEP. A MAC address is plugged in there, or to a switch below; what it routes is not known
                inner = rest[1]
                if inner[0] != 'bridge' or inner[3]:
                    return [('unread', (None, rest[0] or base(device)))]
                below = [peer for peer in plugged_in(inner[1], inner[2])
                         if peer in near and base(device) not in at_peerlink(peer)]
                return [(1, ('bridge', peer, *inner[1:])) for peer in below] or [
                    ('unknown', f'{base(device)} is not read by NFA') if unread_behind(inner[1], inner[2]) - {base(device)}
                    else ('end', ('', inner[4][1]))]
            ends = ({name for name, vrf in doors if vrf == rest[0]} if kind == 'route' else
                    set(loopback_owners(rest[0])) if kind == 'tunnel' else
                    set(dict(rest[2][1])) if rest[2] else set(plugged_in(rest[0], rest[1])))
            if kind == 'bridge' and not rest[2] and not ends:
                return [('end', ('', rest[3][1]))]      # no other switch has it at a port
            return ([(1, (kind, peer, *rest)) for peer in sorted(near & ends) if not no_tables(peer)]
                    or [('unknown', f'{base(device)} is not read by NFA')])
        data = all_data[device]
        if kind == 'bridge':
            mac, vlan, owner, then = rest
            address, owners = owner or (then[1] or target, ())
            owners, steps, nobody = dict(owners), [], ''
            if device in owners:
                return [(0, ('route', device, owners[device]) if then[0] == 'route' else ('tunnel', device, *then[1:]))]
            for port, end in sorted(learned(device, mac, vlan), key=str):
                if end is None:
                    peers = switches_at(device, port, mac, vlan)
                    steps += ([(1, ('bridge', peer, *rest)) for peer in sorted(peers)]
                              or [('unknown', f'{device} has {address} behind {port}, where no scanned switch is')
                                  if owner or port.startswith('peerlink') else ('end', (port, then[1]))])
                    continue
                # Tables of an older version name no far end of a host on several switches (EVPN multihoming)
                ends = [end] if end else [address for peer in plugged_in(mac, vlan)
                                          for address in (all_data[peer].get('loopbacks') or [])[:1]]
                steps += [(0, ('tunnel', device, far, ('bridge', *rest))) for far in ends]
                nobody = nobody or not ends and port
            # The row of a tunnel does not name the VLAN. A virtual gateway has one MAC address in all,
            # and so can have a machine; then only the far ends count where it is
            there = set(owners) or set(plugged_in(mac, vlan))
            several = owner or len({row.get('vlan') for row in mac_rows[device, mac]} - {None, ''}) > 1
            steps = [(step, then) for step, then in steps if step != 0 or there.intersection(loopback_owners(then[2]))
                     or there and not several and not loopback_owners(then[2])] or steps
            if steps or nobody:
                return steps or [('unknown', f'{device} has {address} behind {nobody}, and no scanned switch is its far end')]
            sure = missed(device, address, None)
            # Without EVPN a switch floods what it does not know, and a neighbor that knows it takes it on
            return [(1, ('bridge', peer, *rest)) for peer in sorted({fabric_names.get(name) for name in lldp_neighbors.get(base(device), ())} - {None})
                    if sure == 'unknown' and not no_tables(peer) and learned(peer, mac, vlan)] or [
                (sure, f'{device} has no entry for the MAC address of {address}' + (f' in VLAN {vlan}' if vlan else ''))]

        if kind == 'tunnel':
            address, then = rest
            vrf = 'default'
            if address in (data.get('loopbacks') or ()):
                if then[0] != 'route' or then[1] in data['routes']:
                    return [(0, (then[0], device, *then[1:]))]
                if then[1]:
                    return [('lost', f'{device} has no VRF {then[1]}')]
                # A downstream VNI leads into another VRF of the far switch. Its tables do not
                # say which one has the number, but it has to be one that knows the target.
                named = {name for name in data['routes'] if name not in ('default', 'mgmt')}
                into = {name for name, where in ((name, best_route(device, name, target)) for name in named)
                        if (device, name) in doors or route_is_usable(where[0]) and where[1] > 0}
                into = {name for name in into if (device, name) in doors} or into
                return ([(0, ('route', device, name)) for name in sorted(into)]
                        or [('lost', f'{device} has no VRF that knows {target}')])
        else:
            vrf, address = rest[0], target
            then = ('route', vrf)
            if (device, vrf) in holders(target):
                return [('end', ('', ''))]
        route, _ = best_route(device, vrf, address)
        if not route_is_usable(route):
            return [('lost', f'{device} has no usable route to {address} in VRF {vrf}')]
        steps, members = [], route.get('ecmp_nexthops') or [route]
        # Equal ways are equally long. So a switch without tables has the VTEP too beside one that has it,
        # as in an MLAG pair, and it is not the one that has it beside one that only leads there
        beside = {peer for member in members for peer in switches_behind(device, member.get('interface')) if not no_tables(peer)
                  } if kind == 'tunnel' else set()

        def over(peer, there):
            if not beside or not no_tables(peer):
                return 1, there
            if beside.intersection(loopback_owners(address)):
                return 1, ('tunnel', peer, '', rest[1])
            return (1, there) if loopback_owners(address) else ('unknown', f'{base(peer)} is not read by NFA')

        for member in members:
            port = member.get('interface') or route.get('interface') or ''
            gateway = member.get('ip') or member.get('nexthop')
            if gateway in (None, '', '-', 'connected'):
                gateway = address
            via = '' if gateway == address else gateway
            name = port.split('.')[0]
            behind = neighbors_behind(device, port)
            if kind == 'route' and port in data['routes']:
                steps.append((0, ('route', device, port)))      # from the table of another VRF
                continue
            if (port.endswith('_l3') or name.startswith(('vxlan', 'vni'))
                    or vrf != 'default' and not behind and loopback_owners(gateway)
                    and not connected_route(best_route(device, vrf_of(device, port) or vrf, gateway)[0] or {}, gateway)):
                # The VXLAN device itself is the exit of a downstream VNI
                into = '' if name.startswith('vxlan') else vrf_of(device, port) or vrf
                steps.append((0, ('tunnel', device, gateway, ('route', into))))
                continue
            owners = next_hops(device, vrf, port, gateway)
            arp = next((row for row in data.get('arp') or []
                        if row.get('ip') == gateway and row.get('interface') == port), None)
            if arp and unresolved(arp) and not gateway.startswith(('169.254.', 'fe80')):
                steps.append(('lost', f'{device} gets no answer from {gateway}'))
                continue
            if behind or name in (data.get('bonds') or {}) or name.startswith(('swp', 'bond', 'peerlink', 'eth')):
                peers = switches_behind(device, port)
                if peers and owners and not peers & set(owners):
                    steps.append(('unknown', f'{device} has {gateway} behind {port}, where LLDP shows another switch'))
                    continue
                for peer in sorted(peers & set(owners) or peers):
                    there = not no_tables(peer) and vrf_behind(peer, device, port) or owners.get(peer) or vrf
                    steps.append(over(peer, ('route', peer, there) if kind == 'route' else ('tunnel', peer, *rest)))
                if peers:
                    continue
                # A switch that NFA does not read, a machine, or nothing that speaks LLDP
                passing = sorted(behind) if kind == 'tunnel' else [
                    stranger for stranger in sorted(behind)
                    if {name for name, there in doors if there == vrf and name != device}
                    & {fabric_names.get(peer) for peer in lldp_neighbors.get(stranger, ())}]
                steps += [over(stranger, (kind, stranger, *rest)) for stranger in passing]
                known = behind or arp and not owners and not gateway.startswith(('169.254.', 'fe80'))
                if not passing:
                    steps.append(('end' if known and kind == 'route' else 'dark', (port, via)))
                continue
            # In a VLAN of the switch
            if owners:
                there = ('route', vrf) if kind == 'route' else ('tunnel', *rest)
                if arp is None or not learned(device, str(arp['mac']).lower(), vlan_of(port)):
                    near = set(owners) & {fabric_names.get(peer) for peer in lldp_neighbors.get(base(device), ())}
                    steps += ([(1, ('route', peer, owners[peer]) if kind == 'route' else ('tunnel', peer, *rest)) for peer in sorted(near)]
                              or [('unknown', f'{device} has no neighbor entry for {gateway}')])
                    continue
                steps.append((0, ('bridge', device, str(arp['mac']).lower(), vlan_of(port), (gateway, tuple(owners.items())), there)))
            elif arp is None and via and kind == 'route':
                steps.append(('end', (port, via)))
            elif arp is None:
                steps.append((missed(device, gateway, vrf), f'{device} has no neighbor entry for {gateway}'))
            elif kind == 'route' and not learned(device, str(arp['mac']).lower(), vlan_of(port)) and not remote_entry(arp):
                steps.append(('end', (port, via)))
            else:
                steps.append((0, ('bridge', device, str(arp['mac']).lower(), vlan_of(port), '', ('end', via))))
        return steps

    def vrf_behind(peer, device, port):
        """The VRF of the interface at the other end of a cable, also of a VLAN on it."""
        names = {name for name, other in lldp_port_neighbors.get(base(peer), {}).items() if other == base(device)}
        for bond, members in (all_data[peer].get('bonds') or {}).items():
            if names.intersection(members.split() if isinstance(members, str) else members):
                names.add(bond)
        found = {vrf_of(peer, '.'.join([name, *port.split('.')[1:]])) for name in names} - {None}
        return found.pop() if len(found) == 1 else None

    def follow(starts, target, vrf=''):
        """The shortest ways from these states to where the target is, or to where they leave the fabric.

        ([{switch: VRFs in which it routes, or none} by hops], {(switch, port, next hop)}, what is not
        shown), or (None, None, why) when no way arrives. Both are {text: whether traffic is lost there}.
        """
        own, there = place(target, vrf)
        doors = own or (routers(there, target, vrf) if there else set())
        reached, before, after = dict.fromkeys(starts, 0), {state: set() for state in starts}, {}
        queue, ends, dark, unread, lost = collections.deque(sorted(starts, key=str)), {}, {}, {}, {}
        while queue:
            state = queue.popleft()
            if state in after:
                continue
            after[state] = []
            for step, then in onward(state, target, doors):
                if step == 'end':
                    ends.setdefault(state, set()).add(then)
                elif step == 'unread':
                    unread.setdefault(state, set()).add(then)
                    lost.setdefault(state, {})[f'NFA has no tables of {base(state[1])}, which gets a part of it'] = False
                elif step == 'dark':
                    dark.setdefault(state, set()).add(then)
                    lost.setdefault(state, {})[f'{state[1]} sends it out of {then[0]}, where LLDP shows no neighbor'] = False
                elif step in ('lost', 'unknown'):
                    lost.setdefault(state, {})[then] = step == 'lost'
                else:
                    after[state].append(then)
                    far = reached[state] + step
                    if then not in reached or far < reached[then]:
                        reached[then], before[then] = far, {state}
                        (queue.append if step else queue.appendleft)(then)
                    elif far == reached[then]:
                        before[then].add(state)
        if unread and not ends:
            ends = unread
            for state in ends:
                del lost[state]
        # An address that no switch knows can be behind a port without LLDP
        ends = ends or not doors and {state: ports for state, ports in dark.items() if state[0] == 'route'}
        if not ends:
            return None, None, dict(sorted((text, sure) for texts in lost.values() for text, sure in texts.items()))
        # Where the target is counts before a nearer place where some of it is handed to a machine
        arrived = {state: ports for state, ports in ends.items() if any(not via for _, via in ports)}
        aside = {f'{state[1]} also sends it to {via}': False for state, ports in ends.items() if arrived for _, via in ports if via}
        ends = arrived or ends
        length = min(reached[state] for state in ends)

        def closure(states, graph):
            seen, todo = set(), list(states)
            while todo:
                state = todo.pop()
                if state not in seen:
                    seen.add(state)
                    todo += graph.get(state, ())
            return seen

        shown = closure([state for state in ends if reached[state] == length], before)
        back = {}
        for state, following in after.items():
            for then in following:
                back.setdefault(then, set()).add(state)
        arrives = closure(ends, back)
        levels = [{} for _ in range(length + 1)]
        for state in filter(shown.__contains__, after):     # the VRFs of a switch in the order of the way
            level = levels[reached[state]].setdefault(state[1], [])
            level += [state[2]] if state[0] == 'route' and state[2] not in level else []
        missing = {**aside, **{text: sure for state in shown for text, sure in lost.get(state, {}).items()}}
        onward_of = closure([*starts, *shown], after)
        for state in onward_of - arrives:
            missing.update(lost.get(state, {}))
        longer = {state[1] for state in onward_of & arrives - shown} - {name for level in levels for name in level}
        for then in {then for state in onward_of - shown for then in after[state] if then in shown}:
            if closure([then], after) & {state for state in onward_of - shown if then in after[state]}:
                missing[f'a part of it comes back to {then[1]}'] = True
        if longer:
            missing[f"a longer way leads over {', '.join(sorted(longer))}"] = False
        return (levels, {(state[1], *end) for state in ends if reached[state] == length for end in ends[state]
                         if not (arrived and end[1])},
                dict(sorted(missing.items())))

    def announcers(ip, vrf):
        """{(switch, VRF)} that hand an address of its own (/32) to a machine, which is no scanned switch."""
        found = {'end': set(), 'dark': set()}
        for device in sorted(all_data):
            for name, routes in (all_data[device].get('routes') or {}).items():
                own = [member.get('interface') or route.get('interface') or '' for route in routes
                       if route.get('prefix') in (ip, ip + '/32') for member in route.get('ecmp_nexthops') or [route]]
                # Most switches have it from another one
                if (not vrf or name == vrf) and not all(port.endswith('_l3') or port.startswith(('vxlan', 'vni')) for port in own):
                    todo, seen = [('route', device, name)], set()
                    while todo:
                        state = todo.pop()
                        seen.add(state)
                        for step, then in onward(state, ip, ()):
                            if step in found:
                                found[step].add((device, name))
                            elif step == 0 and then[0] != 'tunnel' and then not in seen:
                                todo.append(then)
        return found['end'] or found['dark']

    def way_of(ip, vrf, target, target_vrf):
        """The way of a host: (levels, number of the one that routes first, VRF, ends, what is not shown, error).

        Without levels the error says what is known of the host, when that is more than "not found".
        """
        host, there, (own, _) = seat(ip, vrf, only=bool(vrf)), seat(target, target_vrf), place(target, target_vrf)
        goal = ((target, tuple(sorted(own))), ('route', '')) if own else ('', ('end', ''))
        own = {pair for pair in holders(ip) if pair[1] == (vrf or 'default')} or (set() if vrf else set(holders(ip)))
        # A loopback can have moved to another switch, the address of a VLAN stays
        own = {pair for pair in own if not (gone(pair[0]) or stale_device(pair[0]) and '' in holders(ip)[pair])} or own
        if own or not (host and host['ports']):
            hidden = sorted(unread_behind(host['mac'], host['vlan'])) if host and not own else []
            far = sorted({end for device in all_data for _, end in learned(device, host['mac'], host['vlan'])
                          if end and not loopback_owners(end)}) if host and not own else []
            if hidden or far:
                return None, None, None, None, {
                    f"{ip} is behind {', '.join(hidden)}, and NFA has no tables of {'it' if len(hidden) == 1 else 'them'}" if hidden else
                    f"{ip} is behind VTEP {', '.join(far)}, which no scanned switch has": True}, None
            starts = own or announcers(ip, vrf)
            if not starts:
                twice = doubled(ip, vrf)
                return None, None, None, None, {}, twice and f'Cannot tell which way is meant: {twice}'
            return (*follow_from(starts, target, target_vrf), None)
        gates = routers(host, ip, vrf)
        both = ({(device, arp.get('interface')) for device, arp in host['entries']}
                & {(device, arp.get('interface')) for device, arp in there['entries']}) if there else set()
        if both and (not gates or any(connected_route(route, ip) and connected_route(route, target)
                                      for device, name in gates for route in all_data[device]['routes'][name])):
            # Both are in one VLAN. No switch routes between them
            name = min(gates)[1] if gates else min(arp.get('vrf') or 'default' for _, arp in host['entries'])
            levels, ends, missing = follow({('bridge', device, there['mac'], there['vlan'], *goal)
                                            for device in host['ports']}, target, target_vrf)
            return levels, None, name, ends, missing, None
        plugged_in_to = ', '.join(sorted(host['ports']))
        if not gates:
            return None, None, None, None, {}, host['vlan'] and (
                f"{ip} is in VLAN {host['vlan']} of {plugged_in_to}. No scanned switch has an address "
                "in its network, so another device routes this traffic, and NFA does not see where.")
        if {device for device, _ in gates} <= set(host['ports']):
            return (*follow_from(gates, target, target_vrf), None)

        def way_up(devices):
            """A host reaches its gateway on the way that the gateway has to it."""
            return follow({('bridge', device, host['mac'], host['vlan'], '', ('end', '')) for device in devices}, ip, min(gates)[1])

        up, _, more = way_up({device for device, _ in gates})
        if not up:
            return None, None, min(gates)[1], None, more, None
        # Of the gateways one that is nearest to it routes its traffic. The other one of a pair is as near,
        # also when nobody sees its cables
        unseen = {device for device, _ in gates if device not in up[0] and any(paired(device, other) for other in up[0])}
        gates = {pair for pair in gates if pair[0] in up[0]}
        levels, _, name, ends, missing = follow_from(gates, target, target_vrf)
        routing = sorted({device for device, _ in gates})
        if not levels:
            return None, None, name, None, missing, (
                f"No way from {ip} to {target} in VRF {name}: {', '.join(routing)} "
                f"{'routes' if len(routing) == 1 else 'route'} for it, and it is plugged in to {plugged_in_to}.")
        up, _, more = way_up(set(levels[0]))
        for device in unseen:
            more.update(way_up({device})[2])
        # The other one of an MLAG pair gets a share of what comes down, and nothing of what goes up
        more = {text: sure for text, sure in more.items() if not text.startswith('a longer way')}
        return [*reversed(up[1:]), *levels], len(up) - 1, name, ends, {**missing, **more}, None

    def follow_from(pairs, target, target_vrf):
        levels, ends, missing = follow({('route', *pair) for pair in pairs}, target, target_vrf)
        return levels, 0, min(pairs)[1], ends, missing

    def follow_tables():
        """(answer for publish_tables(), error, reasons): the way that the tables show, or why there is none."""
        ends_known = resolved_endpoints or {}
        from_vrf = ends_known.get('source_vrf') or vrf_hint
        to_vrf = ends_known.get('destination_vrf') or dst_vrf_hint or vrf_hint
        source = source_ip
        if source_device:
            levels, routes_at, vrf, ends, missing = follow_from({(source_device, from_vrf or 'default')}, dest_ip, to_vrf)
            error = None
            # An answer comes back to an address that the switch has in this VRF
            source = min((ip for ip, owners in switch_owned.items() if (source_device, from_vrf or 'default') in owners), default='')
        else:
            levels, routes_at, vrf, ends, missing, error = way_of(source_ip, from_vrf, dest_ip, to_vrf)
        if not levels:
            return None, error, missing
        own, there = place(dest_ip, to_vrf)
        # The neighbor entry of a management port says nothing about the fabric
        known = own or there and [arp for _, arp in there['entries'] if not str(arp.get('interface')).startswith('eth')]
        at = {name for _, name in own} or {arp.get('vrf') or 'default' for arp in known or ()}
        to_vrf = to_vrf if to_vrf in at or not at else min(at)
        leaves = all(via for _, _, via in ends)
        dark_end = all(port is None for _, port, _ in ends)
        inside = bool(known) and not dark_end or not leaves

        def hops(levels, routes_at, vrf, target):
            """(one hop for the switches of each level, from where a host is plugged in, the VRF at the end)."""
            found = []
            # Below the last one that routes the switches bridge to the host: it is the gateway of that VLAN
            last = max((number for number, level in enumerate(levels) if any(level.values())), default=0)
            gateways = {routes_at, last} if inside and last < len(levels) - 1 else {routes_at}
            for number, level in enumerate(levels):
                names, routing = sorted(level), sorted(name for name in level if level[name])
                vrf = ' or '.join(sorted({level[name][0] for name in routing})) or vrf
                hop = {'device': names[0], 'devices': names, 'vrf': vrf, 'role': 'transit', 'indent': number + 1}
                # In VRF default every switch routes. One layer between two switches is their spine
                if routing and not no_tables(routing[0]) and (number in (0, routes_at) or vrf != 'default' or (
                        len(levels) > 3 and all(get_tier(name) == 0 and get_lldp_neighbors(name) & known_hosts for name in names))):
                    route, _ = best_route(routing[0], level[routing[0]][0], target)
                    hop.update({key: (route or {}).get(key, '') for key in ('prefix', 'nexthop', 'protocol')},
                               role='border', label='Gateway' if number in gateways else 'Border Leaf')
                found.append(hop)
                vrf = ' or '.join(sorted({level[name][-1] for name in routing})) or vrf
            return found, vrf

        def named(path):
            """Name the transit layers: a spine, or two with a core between them."""
            edges = [number for number, hop in enumerate(path) if hop['role'] != 'transit']
            for left, right in zip(edges, edges[1:]):
                between = path[left + 1:right]
                names = {1: ['Spine'], 3: ['Spine', 'Core', 'Spine']}.get(len(between), ['Transit'] * len(between))
                if len(between) == 2:
                    lower = tuple(any(get_lldp_neighbors(peer) & known_hosts for name in hop['devices']
                                      for peer in get_lldp_neighbors(name)
                                      if peer not in known_hosts and peer not in map(base, near.get('devices') or ()))
                                  for hop, near in zip(between, (path[left], path[right])))
                    names = {(True, False): ['Spine', 'Core'], (False, True): ['Core', 'Spine'],
                             (True, True): ['Spine', 'Spine']}.get(lower, ['Transit', 'Transit'])
                for hop, label in zip(between, names):
                    if any(get_tier(name) == 0 and get_lldp_neighbors(name) & known_hosts for name in hop['devices']):
                        label = 'Transit'       # a leaf that only bridges this traffic
                    hop.update(label=label, tier={'Spine': 1, 'Core': 2}.get(label))
            for hop in path:
                devices = hop.get('devices') or []
                if len(devices) == 1:
                    del hop['devices']
                elif devices and hop['role'] in ('transit', 'border'):
                    hop['device'] = f"{hop.get('label') or 'Switches'} ({len(devices)} devices)"
                    hop['role'] = 'ecmp' if hop['role'] == 'transit' else 'border'
                elif devices:
                    hop['device'] = f'Attached to {len(devices)} switches'
            return path

        path, last_vrf = hops(levels, routes_at, vrf, dest_ip)
        vrfs = [path[0]['vrf'], last_vrf]
        path[0]['role'] = 'source'
        path[0].pop('label', None)
        if routes_at != 0:
            path[0].update(prefix='local', nexthop=f"VLAN {seat(source_ip, from_vrf, only=bool(from_vrf))['vlan']}",
                           protocol='bridged')
        machines = sorted({name for device, port, via in ends
                           for name in (neighbors_behind(device, port) if port else ())
                           or [f'{port} of {device}' if via.startswith(('169.254.', 'fe80')) else via]})
        if inside and leaves:
            # A firewall routes between two VRFs, and it is in no table. The way of the answer
            # shows where the traffic comes back, and the tables there how it goes on.
            back, _, _, back_ends, no_way_back, error = way_of(dest_ip, to_vrf, source, vrfs[0])
            entry = None
            if back and all(via for _, _, via in back_ends):
                returns = {(device, name) for device, names in back[-1].items() for name in names}
                legs = {via for _, _, via in back_ends}
                # Behind a switch that only bridges to it, the firewall is a host of its VLAN
                entry = (follow_from(returns, dest_ip, to_vrf) if returns else
                         way_of(min(legs), to_vrf, dest_ip, to_vrf) if len(legs) == 1 else None)
            if not entry or not entry[0] or all(via for _, _, via in entry[3]):
                last = path[-1]['devices']
                if back and to_vrf != vrfs[0] and not all(via for _, _, via in back_ends):
                    no_way_back, back = {f'the way back from {dest_ip} leads to no firewall': True}, None
                unread = sorted(base(name) for name, port, _ in back_ends or () if port is None)
                if unread:
                    no_way_back, back = {f"the way back from {dest_ip} leads to {', '.join(unread)}, and NFA has no tables of "
                                         f"{'it' if len(unread) == 1 else 'them'}": True}, None
                missing = {text: sure for text, sure in {**missing, **({} if back else no_way_back)}.items()
                           if not text.startswith('a longer way')}
                return None, error, {**missing, f"{', '.join(last)} {'send' if len(last) > 1 else 'sends'} it to "
                                                f"{', '.join(machines)}, which is no switch of NFA": True}
            missing.update(entry[4])
            entry, vrfs[1] = hops(*entry[:3], dest_ip)
            for hop, both in ((path[-1], 'Source' if len(path) == 1 else ''), (entry[0], 'Destination' if len(entry) == 1 else '')):
                if hop['role'] == 'transit':
                    hop['role'] = 'border'
                hop['label'] = f'{both} & Border Leaf' if both else 'Border Leaf'
            entry[-1].update(role='destination', prefix='local', protocol='connected')
            if len(entry) > 1:
                entry[-1].pop('label', None)
            for number, hop in enumerate(reversed(entry)):
                hop['indent'] = number + 1
            path += [{'device': 'External Gateway', 'role': 'external', 'indent': len(path) + 1,
                      'src_vrf': vrfs[0], 'dst_vrf': vrfs[1]}, *entry]
        elif inside:
            path[-1].update(role='destination', prefix='local', protocol='connected')
            path[-1].pop('nexthop', None)
            path[-1].pop('label', None)
            if len(path) == 1:
                path[0].update(role='source+destination', nexthop='local switching')
            for number, hop in enumerate(path):
                hop['indent'] = min(number, len(path) - 1 - number) + 1
        else:
            if len(path) == 1:
                path[0]['label'] = 'Source & Border Leaf'
            elif path[-1]['role'] == 'transit':
                path[-1].update(role='border', label='Border Leaf')
            last = next((name for name in path[-1]['devices'] if not no_tables(name)), '')
            if dark_end:
                # The address can be on this switch, or anywhere behind it
                path[-1]['label'] = 'Not read by NFA'
            else:
                path.append({'device': 'External Network', 'role': 'external', 'indent': len(path) + 1,
                             'nexthop': ', '.join(machines), 'src_vrf': vrfs[1], 'dst_vrf': 'external'})
                if last and best_route(last, (levels[-1][last] or [vrfs[1]])[-1], dest_ip)[1] == 32:
                    # Not a network: a machine has or announces this one address
                    path[-1].update(device=path[-1].pop('nexthop'), label='Next hop')
        notes = [('branch_not_followed', 'Not every branch is shown: ' + '; '.join(missing) + '.')] if missing else []
        # A neighbor of many other switches is one itself, and the way goes on there
        beyond = [name for name in machines if not inside and len(
            {fabric_names.get(peer) for peer in lldp_neighbors.get(name, ())} - {None} - {end[0] for end in ends}) > 2]
        if beyond:
            notes.append(('switch_not_read', f"NFA has no tables of {', '.join(beyond)}, where this traffic goes next."))
        strangers = sorted({base(name) for level in levels for name in level if no_tables(name)})
        if strangers:
            notes.append(('switch_not_read', f"NFA has no tables of {', '.join(strangers)}: the way over "
                          f"{'it' if len(strangers) == 1 else 'them'} is what LLDP shows."))
        # Whole: no branch is left out but longer ones and those of switches without tables, and no
        # hop mixes switches that route the traffic with others that pass it on
        unclear = [text for text in missing if not (
            text.startswith(('a longer way', 'NFA has no tables of')) or text.endswith('is not read by NFA'))]
        whole = all(len({bool(names) for names in level.values()}) == 1 for level in levels)
        if inside and dst_vrf_hint and dst_vrf_hint != vrfs[1]:
            notes.append(('destination_vrf_corrected', f'The traffic arrives in VRF {vrfs[1]}, not in the selected VRF.',
                          {'requested_vrf': dst_vrf_hint, 'detected_vrf': vrfs[1]}))
        if dark_end and known:
            vrfs[1] = to_vrf
        vrf_display = vrfs[0] if vrfs[0] == vrfs[1] else f'{vrfs[0]} -> {vrfs[1]}'
        return dict(path=[{'device': source_ip, 'role': 'endpoint_src', 'indent': 0}, *named(path),
                          {'device': dest_ip, 'role': 'endpoint_dst', 'indent': 0}],
                    vrf_display=vrf_display if known or inside else f'{vrfs[0]} -> external',
                    inter_vrf=inside and leaves, egress_resolved=not (beyond or dark_end) if leaves else None, dest_device=inside,
                    whole=whole and not unclear, longer=bool(missing),
                    gaps=whole and bool(unclear) and all('where LLDP shows no neighbor' in text for text in unclear), notes=notes, places=[(source_ip, vrfs[0], seat(source_ip, from_vrf, only=bool(from_vrf))),
                                         (dest_ip, vrfs[1], there)]), None, missing

    def ask_tables():
        """follow_tables(), and nothing when a table has a form that it does not know."""
        try:
            return follow_tables()
        except Exception as problem:
            print(f'trace-path-ip: tables not followed: {type(problem).__name__}: {problem}', file=sys.stderr)
            return None, None, {}

    def publish_tables(answer):
        """Print the way that the tables show, with its own warnings in place of those of the other way."""
        one_vrf = '->' not in answer['vrf_display']
        shown = {name for hop in answer['path'] for name in hop.get('devices') or [hop['device']]}
        warnings[warnings_before:] = [row for row in warnings[warnings_before:] if row['code'] in about_endpoints
                                      and not (one_vrf and row['code'] == 'destination_vrf_corrected')
                                      and not shown.intersection(row.get('stale_devices') or ())]
        warning_codes.intersection_update(row['code'] for row in warnings)
        data_quality['complete'] = complete_before
        del answer['whole'], answer['longer'], answer['gaps']
        for code, message, *details in answer.pop('notes'):
            add_warning(code, message, **dict(*details))
        attachments.clear()
        for ip, vrf, place in answer.pop('places'):
            if place and place['ports']:
                plugged[ip] = place
                attachments[ip, vrf] = sorted(place['ports'])
            name_doubled(ip, vrf)
        publish(**answer)
        raise SystemExit(0)

    def name_doubled(ip, vrf):
        twice = '' if place(ip, vrf)[0] else doubled(ip, vrf)
        if twice:
            add_warning('ambiguous_endpoint', f"{twice} This is the way {'to' if ip == dest_ip else 'from'} one of them.")

    def ports_of_host(ip, vrf, leaf):
        """{(port or bond, VLAN or None)} of the switch that this host is behind."""
        data, places = all_data[leaf], set()
        if ip in plugged:
            places.add((plugged[ip]['ports'].get(leaf), plugged[ip]['vlan'] or None))
        for arp in data.get('arp') or []:
            if arp.get('ip') != ip or (arp.get('vrf') or 'default') != vrf:
                continue
            interface = str(arp.get('interface') or '')
            vlan = re.search(r'(?:^vlan|\.)(\d+)$', interface)
            vlan = vlan and vlan[1]
            places.add((interface.split('.')[0], vlan))
            places.update((row.get('interface'), vlan) for row in data.get('mac') or []
                          if str(row.get('mac')).lower() == str(arp.get('mac')).lower()
                          and not row.get('remote') and (not vlan or str(row.get('vlan')) == vlan))
        for bond, members in (data.get('bonds') or {}).items():
            members = members.split() if isinstance(members, str) else members
            places |= {(member, vlan) for name, vlan in places if name == bond for member in members}
        return places

    # ─── Post-process: enrich ECMP/transit hops with link health ───
    
    def enrich_link_health(path):
        """Add links_up / links_down to ECMP and transit hops.
        
        For each ECMP/transit hop, check LLDP link status between it and
        its adjacent hops (previous and next). This gives:
          - ascending spines: link health from source leaf → spines
          - descending spines: link health from spines → dest leaf
          - cores: link health from spines → cores (both sides)
        """
        for i, hop in enumerate(path):
            if hop.get('role') not in ('ecmp', 'transit'):
                continue
            
            # Get this hop's actual device list
            ecmp_devs = hop.get('devices', [])
            if not ecmp_devs:
                d = hop.get('device', '')
                if d:
                    ecmp_devs = [d]
            ecmp_devs = [base(d) for d in ecmp_devs if d]
            if not ecmp_devs:
                continue
            
            total_up, total_down, total_mismatch = 0, 0, 0
            
            # Check links FROM previous hop → this layer
            if i > 0:
                prev = path[i - 1]
                if prev.get('role') not in ('endpoint_src', 'endpoint_dst', 'external'):
                    pdevs = prev.get('devices', [])
                    if not pdevs:
                        pd = prev.get('device', '')
                        if pd:
                            pdevs = [pd]
                    for pd in pdevs:
                        u, d, m = get_link_health(base(pd), ecmp_devs)
                        total_up += u
                        total_down += d
                        total_mismatch += m
            
            # Check links FROM this layer → next hop
            if i < len(path) - 1:
                nxt = path[i + 1]
                if nxt.get('role') not in ('endpoint_src', 'endpoint_dst', 'external'):
                    ndevs = nxt.get('devices', [])
                    if not ndevs:
                        nd = nxt.get('device', '')
                        if nd:
                            ndevs = [nd]
                    for nd in ndevs:
                        u, d, m = get_link_health(base(nd), ecmp_devs)
                        total_up += u
                        total_down += d
                        total_mismatch += m
            
            if total_up > 0 or total_down > 0:
                hop['links_up'] = total_up
                hop['links_down'] = total_down
                if total_mismatch:
                    hop['links_mismatch'] = total_mismatch
    
    def devices_of(hop):
        return ', '.join(hop.get('devices') or [hop['device']])

    def publish(path, vrf_display, inter_vrf, egress_resolved=None, dest_device=False, route_leak=None):
        """Print the answer, with what is known about its switches and links."""
        silent = {ip: host['silent'] for ip, vrf in sorted(attachments)
                  for _, host in [place(ip, vrf)] if host and host['silent']}
        if silent:
            add_warning('endpoint_silent', ' '.join(
                f"No port of {', '.join(devices)} has the MAC address of {ip}." for ip, devices in silent.items())
                + ' Only the neighbor entry is left, so the host can be off or gone.')
        # A port that its switch has shut, or that has lost the VLAN of the host, delivers
        # nothing. The neighbor entry and the routes stay for a while, and the path looked whole.
        troubles = {}
        for store in ('open-port-shut', 'open-vlan-missing'):
            path_of_store = f"{nfa_dir}/monitor-results/{store}.json"
            try:
                # Every scan writes it. An old one is of an analysis that was switched off since
                if datetime.now().timestamp() - os.path.getmtime(path_of_store) > max_age_seconds('SCAN'):
                    continue
                with open(path_of_store, encoding='utf-8') as handle:
                    open_ports = json.load(handle)['hosts']
                for (ip, v), leaves in attachments.items():
                    for leaf in leaves:
                        for part, row in (open_ports.get(leaf) or {}).items():
                            lost = re.findall(r'\d+', row['text'].partition(': ')[2]) if 'vlan' in store else []
                            if row.get('now') and any(port == part.partition(' ')[2] and (not vlan or not lost or vlan in lost)
                                                      for port, vlan in ports_of_host(ip, v, leaf)):
                                troubles[f"{ip} on {leaf}, {row['text']}"] = leaf
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
        if troubles:
            add_warning('endpoint_port', 'An endpoint is behind a port with a problem: ' + '; '.join(troubles) + '.',
                        devices=sorted(set(troubles.values())))

        off = sorted({name for hop in path for name in hop.get('devices') or [hop.get('device')] if name in all_data and gone(name)})
        if off:
            add_warning('switch_gone', f"No switch has a route to {', '.join(off)} any more, and NFA gets no answer there: off or cut off. "
                        'What the path shows of it is older.', devices=off)

        enrich_link_health(path)

        # LLDP of a switch on this path that heard nobody was not read, or does not run
        silent = sorted({base(name) for hop in path for name in (hop.get('devices') or [hop.get('device') or ''])}
                        & set(lldp_quality.get('silent_devices') or ()))
        if silent:
            add_warning(
                'partial_lldp_snapshot',
                'No LLDP neighbor is known of ' + ', '.join(silent[:5]) + (', ...' if len(silent) > 5 else '') +
                '; transit-hop coverage may be incomplete.',
                devices=silent,
            )

        result = {
            "path": path,
            "source_device": devices_of(path[1]),
            "source_ip": source_ip,
            "destination": dest_ip,
            "vrf": vrf_display,
            "inter_vrf": inter_vrf,
            "tiers_found": len(set(device_tiers.values())) if device_tiers else 0,
            "path_basis": "cached-fib-active-lldp-inference",
            "warnings": warnings,
            "data_quality": data_quality,
        }
        if egress_resolved is not None:
            result['egress_resolved'] = egress_resolved
        # Only include dest_device for fabric-local destinations
        if dest_device:
            result["dest_device"] = devices_of(path[-2])

        # Include route leak info if detected
        if route_leak:
            result["route_leak"] = route_leak

        print(json.dumps(result))

    # ─── Resolve source and dest ───

    resolved_endpoints, plugged = None, {}
    about_endpoints = {'destination_vrf_corrected', 'destination_vrf_ignored_external', 'stale_endpoint_conflict'}
    warnings_before, codes_before, complete_before = len(warnings), set(warning_codes), data_quality['complete']

    def emit_trace_error(message, **details):
        response = {"error": message, **details}
        if resolved_endpoints:
            response['resolved_endpoints'] = resolved_endpoints
        if warnings:
            response['warnings'] = warnings
        response['data_quality'] = data_quality
        print(json.dumps(response))
        raise SystemExit(0)

    def no_way(message, **details):
        """Before this answer: the tables themselves can lead there, or say where the way ends."""
        answer, error, reasons = ask_tables()
        if answer:
            publish_tables(answer)
        if error:
            del warnings[warnings_before:]
            warning_codes.intersection_update(row['code'] for row in warnings)
            message, details = error, {}
        reasons = [text for text in reasons if error or source_device or 'has no usable route' not in text]
        if reasons:
            # It is in the fabric: a switch has it behind another one
            message = message.partition(' If it is outside the fabric')[0]
            add_warning('way_breaks_off', 'The tables lead no further: ' + '; '.join(reasons) + '.')
        emit_trace_error(message, **details)

    if source_device:
        if no_tables(source_device):
            emit_trace_error(f"NFA has no tables of {source_device}.")
        others = [vrf for vrf in sorted(all_data[source_device]['routes']) if vrf not in ('mgmt', vrf_hint or 'default')
                  and best_route(source_device, vrf, dest_ip)[1] > 0]
        no_way(f"No way from {source_device} to {dest_ip} in VRF {vrf_hint or 'default'}."
               + (f" It has a route to it in VRF {', '.join(others)}." if others else ''))

    source_leaf, detected_vrf = find_device_prefer_leaf(
        source_ip, vrf_hint, require_vrf=bool(vrf_hint)
    )
    if not source_leaf:
        if loopback_owners(source_ip):
            emit_trace_error(
                f"Source IP {source_ip} is a switch loopback in VRF default, not in VRF {vrf_hint}."
            )
        no_way(f"Source IP {source_ip} not found in any device. "
               "If it is outside the fabric, trace the way to it: swap source and destination.")

    # VRF resolution starts with the source. Destination lookup must use the
    # destination hint, not the source hint, to handle overlapping address
    # space correctly.
    src_vrf = vrf_hint if vrf_hint else (detected_vrf or 'default')
    selected_dst_vrf = dst_vrf_hint if dst_vrf_hint else src_vrf

    # Check if dest IP is local to the fabric (in ANY device's ARP, any VRF).
    # Must check BEFORE error handling — external IPs (8.8.8.8) won't be in
    # any device and that's OK.
    destination_vrfs = {v for _, v in vrf_loopback_owners(dest_ip)} | set(own_addresses(dest_ip))
    remote_destination_vrfs = set()
    connected_destination_vrfs = set()
    destination_is_loopback = bool(loopback_owners(dest_ip))
    if destination_is_loopback:
        destination_vrfs.add('default')
    for hn in sorted(all_data):
        dd = all_data[hn]
        for arp in dd.get('arp', []):
            if arp.get('ip') == dest_ip and not destination_is_loopback:
                if neighbor_location(dd, arp) in ('remote', 'invalid'):
                    remote_destination_vrfs.add(arp.get('vrf') or 'default')
                else:
                    destination_vrfs.add(arp.get('vrf') or 'default')
        for route_vrf, routes in dd.get('routes', {}).items():
            if any(connected_route(r, dest_ip) for r in routes):
                connected_destination_vrfs.add(route_vrf or 'default')
    dest_is_local = bool(destination_vrfs)

    # A remote-only observation cannot justify local switching, fallback to
    # an unrelated VRF, or treating the address as an external destination.
    if remote_destination_vrfs and (not dest_is_local or
            selected_dst_vrf in remote_destination_vrfs - destination_vrfs):
        add_warning(
            'fabric_endpoint_unresolved',
            'No usable local neighbor evidence is available in the destination VRF.',
            candidate_vrfs=sorted(connected_destination_vrfs | remote_destination_vrfs),
        )
        no_way(f"Destination IP {dest_ip} has no confirmed local endpoint.")

    if not dest_is_local and connected_destination_vrfs:
        add_warning(
            'fabric_endpoint_unresolved',
            'Destination belongs to a connected fabric subnet but has no current endpoint/ARP record.',
            candidate_vrfs=sorted(connected_destination_vrfs),
        )
        emit_trace_error(
            f"Destination IP {dest_ip} is in a connected fabric subnet, but its endpoint could not be resolved."
        )

    # With incomplete data the address can belong to a switch that was not
    # read. An announced one is outside when the switches that announce it have
    # current tables. One that only the default route covers is outside when
    # every switch has tables, if only old ones, or when it is a public address.
    if not dest_is_local and (summary is None or not data_quality['complete']):
        unread = {name for name, data in all_data.items() if not data.get('routes')}
        unread |= {row.get('hostname') for row in (summary or {}).get('devices') or []
                   if isinstance(row, dict)} - set(all_data)
        route, length = find_best_route(dest_ip, all_data[source_leaf].get('routes', {}), src_vrf)
        if length > 0:
            announced_by = [loopback_owners(member.get('ip') or member.get('nexthop'))
                            for member in route.get('ecmp_nexthops') or [route]]
            outside = all(owners and not any(map(stale_device, owners)) for owners in announced_by)
        else:
            outside = (ipaddress.ip_address(dest_ip).is_global or not (
                summary is None or unread or data_quality['status_counts'].get('unavailable')))
        if not outside:
            # A route of its own leads somewhere, whichever switch was not read
            (no_way if length > 0 else emit_trace_error)(
                f"Cannot determine whether {dest_ip} is external with incomplete device data.",
                egress_resolved=False, **({'devices': sorted(unread)} if unread else {}))

    if dest_is_local:
        # First require the selected destination VRF. If the IP does not exist
        # there, preserve the old auto-correction behavior, but re-resolve the
        # leaf in the detected VRF so device and VRF cannot disagree.
        dest_leaf, detected_dest_vrf = find_device_prefer_leaf(
            dest_ip, selected_dst_vrf, require_vrf=True,
            allow_route_fallback=False, routing_from=source_leaf,
        )
        if dest_leaf:
            dst_vrf = selected_dst_vrf
        else:
            dest_leaf, detected_dest_vrf = find_device_prefer_leaf(
                dest_ip, selected_dst_vrf, allow_route_fallback=False, routing_from=source_leaf
            )
            if not dest_leaf:
                no_way(f"Destination IP {dest_ip} not found in any device.")
            dst_vrf = detected_dest_vrf or sorted(destination_vrfs)[0]
            if selected_dst_vrf != dst_vrf:
                add_warning(
                    'destination_vrf_corrected',
                    'Destination IP was not present in the selected VRF; the detected VRF was used.',
                    requested_vrf=selected_dst_vrf,
                    detected_vrf=dst_vrf,
                )

        resolved_leaf, resolved_vrf = find_device_prefer_leaf(
            dest_ip, dst_vrf, require_vrf=True,
            allow_route_fallback=False, routing_from=source_leaf,
        )
        if not resolved_leaf:
            no_way(
                f"Destination IP {dest_ip} could not be resolved in VRF {dst_vrf}."
            )
        dest_leaf, dst_vrf = resolved_leaf, resolved_vrf or dst_vrf
        # A later routing failure does not invalidate the endpoint lookup.
        # Record it before route leaking can change the working VRF.
        resolved_endpoints = dict(source_ip=source_ip, destination=dest_ip,
                                  source_vrf=src_vrf, destination_vrf=dst_vrf)
    else:
        # An external address has no destination-side fabric VRF. Treat it as
        # an exit from the source VRF and never pass None as a topology node.
        dest_leaf = None
        dst_vrf = src_vrf
        if dst_vrf_hint and dst_vrf_hint != src_vrf:
            add_warning(
                'destination_vrf_ignored_external',
                'Destination VRF was ignored because the destination is external to the fabric.',
                requested_vrf=dst_vrf_hint,
                effective_vrf=src_vrf,
            )

    vrf = src_vrf

    # ─── Route leak detection ───
    # A specific route alone is not proof of a VRF leak: a firewall route is
    # also commonly specific/BGP. Only explicit collector metadata, a dedicated
    # protocol value or a next hop in the other VRF may suppress the inter-VRF
    # gateway.
    def route_has_explicit_leak_evidence(route, from_vrf):
        if not isinstance(route, dict):
            return False
        metadata = route.get('route_leak')
        if metadata is True:
            return True
        if isinstance(metadata, dict):
            metadata_from = metadata.get('from_vrf') or metadata.get('source_vrf')
            if not metadata_from or metadata_from == from_vrf:
                return True
        leaked_from = route.get('leaked_from_vrf') or route.get('imported_from_vrf')
        if leaked_from and leaked_from == from_vrf:
            return True
        protocol = str(route.get('protocol', '')).strip().lower()
        return protocol in {'vrf-leak', 'route-leak', 'leaked'}

    def leaked_route(leaf):
        """The route to the destination when this switch has it from the destination's VRF.

        The kernel keeps the next hop of a leaked route where it was: on an
        interface of that VRF. FRR 10 writes a connected network of another
        VRF than "default" with the VRF itself as its interface.
        """
        data = all_data[leaf]
        route, length = find_best_route(dest_ip, data.get('routes', {}), src_vrf)
        if length <= 0 or not route_is_usable(route):
            return None
        theirs = {row.get('interface') for row in data.get('arp', [])
                  if (row.get('vrf') or 'default') == dst_vrf}
        theirs |= {row.get('interface') for row in data.get('routes', {}).get(dst_vrf, [])
                   if row.get('protocol') == 'kernel'}
        # A VXLAN device carries every VRF and is in none.
        theirs = {name for name in theirs if name and not name.startswith(('vxlan', 'vni'))} | {dst_vrf}
        if route_has_explicit_leak_evidence(route, dst_vrf) or all(
                member.get('interface') in theirs for member in route.get('ecmp_nexthops') or [route]):
            return route
        return None

    source_leaves = attachments.get((source_ip, src_vrf)) or [source_leaf]
    dest_leaves = (attachments.get((dest_ip, dst_vrf)) or [dest_leaf]) if dest_is_local else []

    def behind_others(ip, vrf, leaves):
        """Whether a host is plugged in to other switches than these, which only route for it."""
        own, host = place(ip, vrf)
        if own:
            return False
        for leaf in leaves:
            for arp in all_data[leaf].get('arp') or []:
                if arp.get('ip') == ip and (arp.get('vrf') or 'default') == vrf and not unresolved(arp):
                    where = str(arp['mac']).lower(), vlan_of(arp.get('interface'))
                    places = learned(leaf, *where)
                    if not places or any(end is None and not switches_at(leaf, port, *where) for port, end in places):
                        return False
        return bool(host and host['ports'] and not set(leaves).intersection(host['ports']))

    if behind_others(source_ip, src_vrf, source_leaves) or dest_leaves and behind_others(dest_ip, dst_vrf, dest_leaves):
        answer, _, _ = ask_tables()
        if answer:
            publish_tables(answer)

    def usable_attachments(leaves, can_forward, code, message):
        """Go on with the switches of a host that have a route; name the others."""
        usable = [leaf for leaf in leaves if can_forward(leaf)]
        if not usable or len(usable) == len(leaves):
            return leaves
        add_warning(code, message, devices=sorted(set(leaves) - set(usable)))
        return usable

    def delivers(leaf):
        route, length = find_best_route(dest_ip, all_data[leaf].get('routes', {}), dst_vrf)
        return length > 0 and route_is_usable(route)

    def reaches_destination(leaf, route, length):
        """A default route is a path inside the VRF only to a switch it names."""
        if length > 0 or not dest_is_local or src_vrf != dst_vrf or leaf in dest_leaves:
            return True
        return any(set(loopback_owners(member.get('ip') or member.get('nexthop'))).intersection(dest_leaves)
                   for member in route.get('ecmp_nexthops') or [route])

    def forwards(leaf):
        route, length = find_best_route(dest_ip, all_data[leaf].get('routes', {}), src_vrf)
        return route_is_usable(route) and reaches_destination(leaf, route, length)

    if len(dest_leaves) > 1:
        dest_leaves = usable_attachments(
            dest_leaves, delivers, 'destination_attachment_unrouted',
            'A switch that the destination host is attached to has no usable route to it.')
        dest_leaf = dest_leaves[0]
    if len(source_leaves) > 1:
        source_leaves = usable_attachments(
            source_leaves, forwards, 'source_attachment_unrouted',
            'A switch that the source host is attached to has no usable route to the destination.')
        source_leaf = source_leaves[0]

    def leak_info(route):
        return {
            "from_vrf": dst_vrf,
            "to_vrf": src_vrf,
            "prefix": route.get('prefix', ''),
            "protocol": route.get('protocol', '')
        }

    def name_partial_leak(switches):
        """Some of the switches that share the traffic have the leaked route, the others have not."""
        direct = [name for name in switches if leaked_route(name)]
        if direct and len(direct) < len(switches):
            data_quality['complete'] = False
            add_warning('route_leak_partial', f"{', '.join(direct)}: has the route of VRF {dst_vrf} itself "
                        "and sends its share there directly, which is not shown.", devices=direct)

    route_leak_info = None  # Track leak for UI display
    src_data = all_data.get(source_leaf, {})
    source_route, source_route_len = find_best_route(
        dest_ip, src_data.get('routes', {}), src_vrf
    )
    if not source_route or source_route_len < 0 or not route_is_usable(source_route):
        no_way(
            f"No usable route from {source_ip} to {dest_ip} in VRF {src_vrf}."
        )
    if not reaches_destination(source_leaf, source_route, source_route_len):
        no_way(
            f"No specific intra-VRF route from {source_ip} to {dest_ip} in VRF {src_vrf}."
        )

    # A neighbor entry can outlive a route change. Check the original
    # destination VRF before a verified leak folds the two path segments.
    if dest_is_local:
        final_route, _ = find_best_route(dest_ip, all_data[dest_leaf].get('routes', {}), dst_vrf)
        if final_route and not route_is_usable(final_route):
            add_warning('destination_route_rejected',
                        'The winning route at the destination switch blocks delivery.',
                        device=dest_leaf, vrf=dst_vrf, prefix=final_route.get('prefix'))
            emit_trace_error(f"No usable route to {dest_ip} on {dest_leaf} in VRF {dst_vrf}.")
        if not destination_is_loopback and (not final_route or
                prefix_match(dest_ip, final_route.get('prefix', '')) <= 0):
            add_warning('fabric_endpoint_unresolved', 'The neighbor lacks a delivery route.')
            no_way(f"No local route to {dest_ip} on {dest_leaf} in VRF {dst_vrf}.")

    if src_vrf != dst_vrf and source_leaf and dest_is_local:
        if all(leaked_route(leaf) for leaf in source_leaves):
            route_leak_info = leak_info(source_route)
            if all(route_is_usable(find_best_route(dest_ip, all_data[leaf]['routes'], dst_vrf)[0])
                   for leaf in source_leaves):
                for leaf in source_leaves:
                    leaked = leaked_route(leaf)
                    if leaked.get('nexthop') not in (None, '', '-', 'connected'):
                        # Its next hop counts, not that of a longer route which was
                        # not leaked.
                        table = all_data[leaf]['routes'][dst_vrf]
                        table[:] = [r for r in table if r.get('prefix') != dest_ip + '/32']
                        table.append(dict(leaked, prefix=dest_ip + '/32'))
                src_vrf = dst_vrf  # the packet goes on in the VRF of its next hop
            else:
                dst_vrf = src_vrf
        else:
            name_partial_leak(source_leaves)

    has_inter_vrf = (src_vrf != dst_vrf)

    # External = dest not in fabric ARP (same VRF, traffic exits via border leaf)
    dest_is_external = not dest_is_local
    has_external = has_inter_vrf  # keep for backward compat in build_path
    
    # ─── Build path ───
    
    def map_to_fabric_name(lldp_name):
        """Map LLDP hostname to fabric-table key."""
        b = base(lldp_name)
        for key in sorted(all_data):
            if base(key) == b:
                return key
        return lldp_name

    def physical_exits(device, route):
        """None means no physical constraint. An empty set means no live exit."""
        ports = lldp_port_neighbors.get(base(device), {})
        bonds = all_data[device].get('bonds') or {}
        constrained = False
        neighbors = set()
        for member in route.get('ecmp_nexthops') or [route]:
            interface = (member.get('interface') or '').split('.')[0]
            if not interface or interface in ('-', 'lo'):
                continue
            if interface not in bonds and interface not in ports and interface.startswith(
                    ('vlan', 'vxlan', 'bridge', 'br_', 'vni')):
                continue
            constrained = True
            links = bonds.get(interface, [interface])
            if isinstance(links, str):
                links = links.split()
            neighbors.update(ports[link] for link in links if link in ports)
        return neighbors if constrained else None

    def silent_neighbor(device, member):
        """On a port without LLDP the next hop is still a neighbor of the switch there."""
        gateway = member.get('ip') or member.get('nexthop')
        return any(arp.get('ip') == gateway and arp.get('interface') == member.get('interface')
                   and str(arp.get('state')).upper() not in ('FAILED', 'INCOMPLETE')
                   for arp in all_data[device].get('arp') or [])

    def filter_transit(layers, start, end, target, vrf):
        """Prune branches that cannot forward to the next active layer."""
        if not layers:
            return layers
        # Work backwards first: surviving devices need a valid exit all
        # the way to the far leaf, not just a link to the next column.
        following = {base(end)}
        exits = []
        rejected = set()
        for layer in reversed(layers):
            neighbors = {}
            for name in layer['devices']:
                device = map_to_fabric_name(name)
                routes = all_data.get(device, {}).get('routes', {})
                route, _ = find_best_route(target, routes, vrf)
                choices = get_lldp_neighbors(name) & following
                # A complete table with no covering prefix is positive
                # evidence against forwarding. Without a VRF snapshot
                # we can show the LLDP segment only as unverified.
                if route is None:
                    if vrf in routes and not stale_device(device):
                        choices.clear()
                    else:
                        data_quality['complete'] = False
                        add_warning('transit_table_unavailable',
                                    'A transit routing table could not be verified.',
                                    device=device, vrf=vrf, target=target)
                elif not route_is_usable(route):
                    choices.clear()
                else:
                    # Preserve port and gateway as a pair. A cable to the
                    # correct switch cannot override an explicit next hop
                    # owned by a different switch in the same fabric.
                    viable = set()
                    for member in route.get('ecmp_nexthops') or [route]:
                        allowed = physical_exits(device, member)
                        if allowed == set():
                            data_quality['complete'] = False
                            add_warning('transit_port_unresolved',
                                        'A routed transit exit has no active LLDP neighbor.',
                                        device=device, vrf=vrf, target=target)
                            continue
                        peers = choices if allowed is None else choices & allowed
                        gateway = member.get('ip') or member.get('nexthop')
                        owners = loopback_owners(gateway)
                        if owners:
                            peers = peers & {base(owner) for owner in owners}
                        viable.update(peers)
                    choices = viable
                if choices:
                    neighbors[name] = choices
                else:
                    rejected.add(name)
            exits.append(neighbors)
            following = set(neighbors)
        refused.update(map(base, rejected))
        if rejected:
            add_warning('transit_route_rejected',
                        'Some transit branches cannot forward toward the next layer.',
                        devices=sorted(rejected), vrf=vrf, target=target)
        if not following:
            return []
        # A core still able to reach the destination may have lost every
        # incoming branch. Keep only nodes also reachable from the source.
        seen = get_lldp_neighbors(start)
        for layer, neighbors in zip(layers, reversed(exits)):
            layer['devices'] = sorted(seen.intersection(neighbors))
            seen = {n for device in layer['devices'] for n in neighbors[device]}
        return layers

    trace_state = {'egress_resolved': True}
    # For the equal-cost exits that the path leaves out
    refused, first_hops, lookups = set(), {}, {}

    def build_path():
        path = []
        starts = source_leaves
        
        # Source endpoint
        path.append({"device": source_ip, "role": "endpoint_src", "indent": 0})
        
        def attached_hop(leaves, **fields):
            """The switch of an endpoint, or all switches it is attached to."""
            leaves = sorted(leaves)
            if len(leaves) == 1:
                return {"device": leaves[0], **fields}
            return {"device": f"Attached to {len(leaves)} switches", "devices": leaves, **fields}

        def show_source(leaves, **fields):
            """Put the source switches on the path that the rest of it starts from."""
            omitted = sorted(set(source_leaves) - set(leaves))
            if omitted:
                add_warning('source_attachment_omitted',
                            f"The source host is also attached to {', '.join(omitted)}, with a longer path or none.",
                            devices=omitted)
            path[1:2] = [attached_hop(leaves, **{
                "vrf": vrf,
                "prefix": source_route.get('prefix', ''),
                "nexthop": source_route.get('nexthop', ''),
                "protocol": source_route.get('protocol', ''),
                "role": "source", "indent": 1, **fields})]

        def destination_hop(leaves, vrf):
            omitted = sorted(set(dest_leaves) - set(leaves))
            if omitted:
                add_warning('destination_attachment_omitted',
                            f"The destination host is also attached to {', '.join(omitted)}, with a longer path or none.",
                            devices=omitted)
            return attached_hop(leaves, vrf=vrf, prefix="local", protocol="connected",
                                role="destination", indent=1)

        # Same device, same VRF — traffic stays local, no network traversal
        shared = [leaf for leaf in starts if leaf in dest_leaves]
        if shared and not has_external:
            show_source(shared, prefix="local", nexthop="local switching",
                        protocol="connected", role="source+destination")
            path.append({"device": dest_ip, "role": "endpoint_dst", "indent": 0})
            return path
        show_source(starts)
        
        # LLDP may still advertise a link after the FIB has removed it from
        # ECMP. Never infer another exit from the rest of the topology.
        def routed_vteps(start, route, vrf):
            # An explicit physical next hop stays physical, even if its
            # address is also a scanned loopback.
            result = set()
            for member in route.get('ecmp_nexthops') or [route]:
                if physical_exits(start, member) is not None:
                    continue
                ip = member.get('ip') or member.get('nexthop')
                interface = member.get('interface') or route.get('interface') or ''
                if ip and (interface.endswith('_l3') or interface.startswith(('vxlan', 'vni'))
                           or (vrf != 'default' and loopback_owners(ip))):
                    result.add(ip)
            return result

        connected = []
        for leaf in starts:
            route, _ = find_best_route(dest_ip, all_data[leaf]['routes'], src_vrf)
            own_exit = dest_is_external and route and any(
                silent_neighbor(leaf, hop) and not own_addresses(hop.get('ip') or hop.get('nexthop'))
                and not str(hop.get('ip') or hop.get('nexthop')).startswith(('169.254.', 'fe80'))      # of any neighbor
                for hop in route.get('ecmp_nexthops') or [route])
            if physical_exits(leaf, route) == set() and not own_exit:
                add_warning('source_port_unresolved',
                            'No active LLDP neighbor matches the routed physical exit on the source.')
                data_quality['complete'] = False
                if get_lldp_neighbors(leaf) and not routed_vteps(leaf, route, src_vrf):
                    continue
            connected.append(leaf)
        if not connected:
            no_way('The selected source exit has no active LLDP attachment.', egress_resolved=False)
        starts = connected

        def make_layer_hop(devices, vrf, indent, label, tier=1):
            """Create a hop dict for a layer of devices."""
            if tier == 2:
                # Bridging two spines proves physical transit, but a host-facing
                # leaf can do that too. Keep the links and avoid a false role.
                uncertain = [d for d in devices if get_tier(d) == 0 and get_lldp_neighbors(d) & known_hosts]
                if uncertain:
                    label, tier = 'Transit', None
                    add_warning(
                        'transit_role_uncertain',
                        'Host-facing switches on this transit layer cannot be confirmed as core switches.',
                        devices=uncertain,
                    )
            if len(devices) == 1:
                return {"device": devices[0], "vrf": vrf, "role": "transit",
                        "indent": indent, "label": label, "tier": tier}
            return {"device": f'{label} ({len(devices)} devices)',
                    "devices": devices, "vrf": vrf, "role": "ecmp", "indent": indent, "tier": tier}
        
        def add_ascending(path, layers, vrf, base_indent=2):
            """Add ascending layers (indent increases: 2, 3, 4, ...)."""
            for idx, layer in enumerate(layers):
                devices = sorted(set(map_to_fabric_name(d) for d in layer["devices"]))
                path.append(make_layer_hop(devices, vrf, base_indent + idx, layer["label"], layer.get("tier", 1)))
        
        def add_descending(path, layers, vrf):
            """Add descending layers (indent decreases from peak)."""
            if not layers:
                return
            peak = max(h.get('indent', 0) for h in path)
            for idx, layer in enumerate(layers):
                devices = sorted(set(map_to_fabric_name(d) for d in layer["devices"]))
                indent = max(2, peak - idx - 1)
                path.append(make_layer_hop(devices, vrf, indent, layer["label"], layer.get("tier", 1)))
        
        # ─── Helper: make border hop (single or ECMP group) ───
        def make_border_hop(borders, vrf, indent, label="Border Leaf"):
            """Create a border leaf hop — single device or ECMP group."""
            borders = sorted(set(borders))
            if len(borders) == 1:
                return {"device": borders[0], "vrf": vrf,
                        "role": "border", "indent": indent, "label": label}
            return {"device": f'{label} ({len(borders)} devices)',
                    "devices": borders, "vrf": vrf,
                    "role": "border", "indent": indent}

        def segment_routes(start, end, route, vrf):
            """Keep the first-hop constraint paired with its own transit lookup."""
            allowed = physical_exits(start, route)
            vteps = routed_vteps(start, route, vrf)
            if not vteps and allowed is None and connected_route(route, dest_ip):
                # In the same VLAN on another switch: bridged, to where its MAC is. That
                # is a tunnel, or the port to that switch, the peerlink of an MLAG pair.
                seen = {(str(arp.get('mac')).lower(), *re.findall(r'(?:^vlan|\.)(\d+)', str(arp.get('interface')))[:1])
                        for arp in all_data[start].get('arp') or []
                        if arp.get('ip') == dest_ip and (arp.get('vrf') or 'default') == vrf}
                # A virtual gateway has the same MAC in every VLAN. A tunnel entry does not say in which
                learned = [row for row in all_data[start].get('mac') or [] if any(
                    str(row.get('mac')).lower() == mac and (not vlan or not row.get('vlan') or str(row['vlan']) == vlan[0])
                    for mac, *vlan in seen)]
                vteps = {end for row in learned for end in row.get('remote_vteps') or [row.get('remote_vtep')] if end}
                vteps = vteps.intersection(all_data[end].get('loopbacks') or []) or vteps
                allowed = physical_exits(start, {'ecmp_nexthops': [
                    {'interface': row.get('interface')} for row in learned if not row.get('remote')]}) if not vteps else None
            if allowed or not vteps:
                yield allowed, dest_ip, vrf
            # Overlay members use the underlay FIB even in a mixed ECMP group.
            matching = vteps.intersection(all_data[end].get('loopbacks') or [])
            for ip in sorted(vteps):
                owners = loopback_owners(ip)
                if owners and ip not in matching:
                    if end in dest_leaves and set(owners).intersection(dest_leaves):
                        continue  # Another switch of the same host, traced on its own.
                    # Separate border candidates are each traced
                    # below. A resolved destination leaf, however,
                    # must own every advertised delivery VTEP.
                    if not matching or end in dest_leaves and vrf == dst_vrf:
                        data_quality['complete'] = False
                        onward = set()  # A switch can have a host route for a host at a port of its own.
                        for owner in owners:
                            further, _ = find_best_route(dest_ip, all_data[owner].get('routes', {}), vrf)
                            onward.update(name for vtep in routed_vteps(owner, further or {}, vrf)
                                          for name in loopback_owners(vtep))
                        names = ', '.join(owners)
                        add_warning('vtep_mismatch',
                                    f"{start} sends this traffic "
                                    + (f"not only to {end}, but also to {names}" if matching else f"to {names}, not to {end}")
                                    + (f", which sends it on to {', '.join(sorted(onward))}." if onward else "."),
                                    device=start, destination=end, target=ip, owners=owners)
                    continue
                underlay, _ = find_best_route(ip, all_data[start].get('routes', {}), 'default')
                exits = physical_exits(start, underlay) if route_is_usable(underlay) else None
                if not owners:
                    data_quality['complete'] = False
                    add_warning('vtep_owner_unknown', f"{start} sends this traffic to VTEP {ip}, which no scanned switch has.",
                                device=start, target=ip)
                if not exits:
                    add_warning('vtep_route_unresolved', f"No active underlay exit of {start} reaches VTEP {ip}.",
                                device=start, target=ip)
                    continue
                if owners:
                    yield exits, ip, 'default'

        def name_missing_exits(start, target, table, shown):
            """Traffic also takes the equal-cost exits that LLDP cannot follow: name them."""
            route, _ = find_best_route(target, all_data[start].get('routes', {}), table)
            missing = []
            for member in (route or {}).get('ecmp_nexthops') or []:
                peers = physical_exits(start, member)
                if peers is not None and not peers & shown and not (peers and peers <= refused):
                    missing.append(member['interface'])
            if missing:
                data_quality['complete'] = False
                add_warning('equal_cost_exit_unresolved',
                            f"{start} also forwards over {', '.join(sorted(missing))}. LLDP does not show "
                            "the way on from there, so it is missing in this path.",
                            device=start, ports=sorted(missing))

        def segment_paths(start, end, route, vrf, allow_partial=False):
            """Return only branches allowed by the FIB in the forwarding direction."""
            for allowed, target, table in segment_routes(start, end, route, vrf):
                # An MLAG peer is next to the start, but only a route over the
                # peerlink makes it the next hop.
                if (base(end) in get_lldp_neighbors(start)
                        and (base(end) not in bond_peers.get(base(start), set())
                             if allowed is None else base(end) in allowed)):
                    yield []
                    continue
                layers = find_on_path_layers(start, end, allowed)
                if layers:
                    # The topology prefers shared spines. If the FIB rules
                    # all of them out, other first hops can still reach the
                    # destination through a core. Never re-add a rejected hop.
                    shared = set(layers[0]['devices']) if len(layers) == 1 else set()
                    viable = filter_transit(layers, start, end, target, table)
                    if not viable and shared:
                        remaining = (allowed if allowed is not None else get_lldp_neighbors(start)) - shared
                        if remaining:
                            longer = find_on_path_layers(start, end, remaining)
                            viable = filter_transit(longer, start, end, target, table)
                    if viable:
                        first_hops.setdefault(start, set()).update(map(base, viable[0]['devices']))
                        lookups.setdefault(start, set()).add((target, table))
                        yield viable
                elif allow_partial:
                    data_quality['complete'] = False
                    add_warning('topology_path_incomplete',
                                'No active LLDP transit path was found for one or more routed segments.')
                    # None: an unverified placeholder. It must not outrank
                    # a confirmed path in shortest_layers.
                    if not get_lldp_neighbors(start) or allowed is None:
                        yield None

        def shortest_layers(paths):
            # The UI represents equal-depth parallel branches as one column
            # per hop. Padding a shorter branch would invent physical links.
            depth = min(map(len, paths.values()), default=0)
            shown = [key for key, layers in paths.items() if len(layers) == depth]
            merged = []
            for i in range(depth):
                group = [paths[key][i] for key in shown]
                devices = sorted({name for layer in group for name in layer['devices']})
                labels = {(layer['tier'], layer['label']) for layer in group}
                tier, label = labels.pop() if len(labels) == 1 else (None, 'Transit')
                merged.append({'devices': devices, 'tier': tier, 'label': label})
            return shown, merged

        def border_layers(leaves, candidates, inbound=False):
            """Combine active LLDP paths, keeping a real attachment for every exit."""
            paths = {}
            for leaf in leaves:
                for border in candidates:
                    start, end = (border, leaf) if inbound else (leaf, border)
                    vrf = dst_vrf if inbound else src_vrf
                    route, _ = find_best_route(dest_ip, all_data[start].get('routes', {}), vrf)
                    if not route_is_usable(route):
                        continue
                    for index, layers in enumerate(segment_paths(start, end, route, vrf)):
                        paths[border, leaf, index] = layers
            keys, merged = shortest_layers(paths)
            shown = sorted({border for border, _, _ in keys})
            if len(shown) != len(candidates):
                trace_state['egress_resolved'] = False
                add_warning(
                    'topology_path_incomplete',
                    'Only shortest active LLDP paths are shown. Some border leaves '
                    'have longer paths or lack a confirmed attachment.',
                    omitted_borders=sorted(set(candidates) - set(shown)),
                )
            return shown, sorted({leaf for _, leaf, _ in keys}), merged

        def external_exit(border, member):
            # A border default may be overridden by a more specific
            # route back into the fabric, including an EVPN next hop.
            if dest_is_local and leaked_route(border):
                return True     # out of this VRF, though not out of the fabric
            gateway = member.get('ip') or member.get('nexthop')
            owners = loopback_owners(gateway) if gateway else []
            if set(owners).intersection([*source_leaves, border]) or (dest_is_external and owners):
                return False
            if not dest_is_external:
                # The receiving VRF has an independent ingress check.
                return True
            adjacent = physical_exits(border, member)
            if adjacent is None:
                # The gateway may sit on an SVI, outside the LLDP graph.
                return True
            if not adjacent:
                # Or on a port, without LLDP: then it is a neighbor of the border there
                return silent_neighbor(border, member)
            return any(map_to_fabric_name(peer) not in all_data for peer in adjacent)

        def routed_exits(leaves, address, vrf):
            """The switches where the routes to an address leave the fabric.

            Comparing default routes takes several leaves. In a VRF that lives
            on few switches, follow the winning routes from its own leaves to
            the switches whose next hop is no switch of the fabric.
            """
            exits, seen, todo = set(), set(), list(leaves)
            while todo:
                leaf = todo.pop()
                if leaf in seen or leaf not in all_data:
                    continue
                seen.add(leaf)
                if address == dest_ip and dest_is_local and leaked_route(leaf):
                    exits.add(leaf)
                    continue
                route, _ = find_best_route(address, all_data[leaf].get('routes', {}), vrf)
                if not route_is_usable(route):
                    continue
                for member in route.get('ecmp_nexthops') or [route]:
                    adjacent = physical_exits(leaf, member)
                    if adjacent is not None:
                        peers = {map_to_fabric_name(peer) for peer in adjacent}
                        if peers - set(all_data):
                            exits.add(leaf)
                        todo.extend(peers)
                        continue
                    gateway = member.get('ip') or member.get('nexthop')
                    try:
                        ipaddress.ip_address(gateway)
                    except ValueError:
                        continue
                    owners = loopback_owners(gateway)
                    todo.extend(owners)
                    if not owners and gateway not in switch_addresses:
                        exits.add(leaf)
            return sorted(exits)

        def leads_out(border):
            route, _ = find_best_route(dest_ip, all_data[border].get('routes', {}), src_vrf)
            return route_is_usable(route) and any(
                external_exit(border, hop) for hop in route.get('ecmp_nexthops') or [route])

        def egress_candidates(borders):
            # A source FIB can select just one of the inferred exits. A
            # missing LLDP attachment must not redirect us to its sibling.
            nhs = [hop.get('ip') for hop in source_route.get('ecmp_nexthops', [])]
            nhs.append(source_route.get('nexthop'))
            owners = {owner for nh in nhs if nh for owner in loopback_owners(nh)}
            matching = [b for b in borders if b in owners]
            if matching or any(leads_out(owner) and (dest_is_external or source_route_len == 0 and get_tier(owner) not in (1, 2))
                               for owner in owners):
                # The route names its exits itself. One whose firewall LLDP does not show
                # today is left out above; its own route is looked at below. A route to a
                # network of the fabric names the leaf of that network and no exit.
                borders = sorted(owners)
            elif owners and (dest_is_external and source_route_len > 0 or
                             source_route_len == 0 and
                             any(get_tier(owner) not in (1, 2) for owner in owners)):
                # A /0 can point directly at a border's VTEP too. Only a
                # confirmed transit tier permits a separate inferred exit.
                add_warning('source_next_hop_unresolved',
                            'The source next hop could not be verified as an active border.',
                            next_hop_devices=sorted(owners))
                return []
            # A default route identifies a possible border. Its winning
            # route for this address overrides that general inference.
            rejected = {border for border in borders if not leads_out(border)}
            if rejected:
                add_warning('border_route_rejected',
                            'A border has no usable route for the destination.',
                            omitted_borders=sorted(rejected))
                if len(rejected) == len(borders):
                    no_way(f"No usable border route to {dest_ip} in VRF {src_vrf}.",
                                     egress_resolved=False)
            return [border for border in borders if border not in rejected]

        # ─── Build intermediate path ───
        if has_external:
            # ── Inter-VRF: Source → Border → External GW → Border → Dest ──
            # A source-side exit says nothing about reachability on re-entry.
            # Include asymmetric borders, but never use a destination-side
            # default as evidence for either half of the routed path.
            source_borders = find_border_leaf_devices(src_vrf, all_data, get_tier)
            followed = routed_exits(starts, dest_ip, src_vrf)
            if followed and all(map(leaked_route, followed)):
                # The routes lead to switches that join the two VRFs, borders or not.
                source_exits = followed
            else:
                source_exits = source_borders or followed
            borders = egress_candidates(source_exits)
            if not borders:
                add_warning('unknown_egress', 'No verified exit in the source VRF.')
                no_way(f"No verified border for VRF {src_vrf}.", egress_resolved=False)
            destination_borders = (find_border_leaf_devices(dst_vrf, all_data, get_tier)
                                   or routed_exits(dest_leaves, source_ip, dst_vrf))
            entries = []
            # The exit of a small source VRF is an entry only when the
            # receiving VRF shows none of its own.
            candidates = sorted({*source_borders, *destination_borders, *(borders if source_borders else ())}
                                or set(source_exits))
            leaks = [leaked_route(border) for border in borders]
            name_partial_leak(borders)
            if all(leaks):
                # These switches pass it on between the VRFs themselves.
                trace_state['route_leak'] = leak_info(leaks[0])
                candidates = borders
            joint = "Route Leak" if all(leaks) and not set(borders) <= set(source_borders) else "Border Leaf"
            for candidate in candidates:
                route, length = find_best_route(dest_ip, all_data[candidate].get('routes', {}), dst_vrf)
                if length > 0 and route_is_usable(route):
                    entries.append(candidate)
            # A border without the receiving VRF is missing only when no other has it.
            omitted = [name for name in candidates if name not in entries
                       and (not entries or dst_vrf in (all_data[name].get('routes') or {}))]
            if omitted:
                add_warning('border_ingress_unresolved',
                            'Some borders have no usable destination route in the receiving VRF.',
                            vrf=dst_vrf, omitted_borders=omitted)
            if not entries:
                no_way(f"No verified ingress route to {dest_ip} in VRF {dst_vrf}.",
                                 egress_resolved=False)
            mapped_borders = sorted(set(map_to_fabric_name(b) for b in borders))
            source_borders = [leaf for leaf in starts if leaf in mapped_borders]
            ends = [leaf for leaf in dest_leaves if leaf in entries]
            destination_is_border = bool(ends)
            # Source → fabric layers → Border
            if not source_borders:
                exits, reached, s2b = border_layers(starts, borders)
                if not exits:
                    no_way(f"No verified path to a border in VRF {src_vrf}.",
                                     egress_resolved=False)
                show_source(reached)
                if all(leaks):      # the way back starts where the way out has ended
                    entries = [name for name in entries if name in exits]
                s2b_asc = s2b[: (len(s2b) + 1) // 2]
                s2b_desc = s2b[(len(s2b) + 1) // 2:]
                add_ascending(path, s2b_asc, src_vrf)
                add_descending(path, s2b_desc, src_vrf)
                peak = max(h.get('indent', 0) for h in path)
                if exits and not (all(leaks) and set(exits) == set(ends)):      # else the last hop names it
                    path.append(make_border_hop(exits, src_vrf, peak + 1, joint))
            else:
                show_source(source_borders, label="Source & Border Leaf")

            remote = sorted(set(source_borders or exits) - set(ends)) if all(leaks) and destination_is_border else []
            if remote:
                data_quality['complete'] = False
                add_warning('leak_exit_remote', f"The way from {', '.join(remote)} to the switch of the "
                            "destination is not shown.", devices=remote)
            ext_indent = max(h.get('indent', 0) for h in path) + 1
            if not all(leaks):
                path.append({"device": "External Gateway", "role": "external",
                             "indent": ext_indent, "src_vrf": src_vrf, "dst_vrf": dst_vrf})

            # Border → fabric layers → Dest (symmetric descent)
            border_indent = ext_indent - 1
            if not destination_is_border:
                entries, ends, b2d = border_layers(dest_leaves, entries, inbound=True)
                if not entries:
                    add_warning('border_ingress_unresolved',
                                'No ingress border can forward toward the destination in the receiving VRF.')
                    no_way(f"No verified ingress path to {dest_ip} in VRF {dst_vrf}.",
                                     egress_resolved=False)
                if not all(leaks):
                    path.append(make_border_hop(entries, dst_vrf, border_indent))
                for idx, layer in enumerate(b2d):
                    devices = sorted(set(map_to_fabric_name(d) for d in layer["devices"]))
                    layer_indent = max(2, border_indent - idx - 1)
                    path.append(make_layer_hop(devices, dst_vrf, layer_indent, layer["label"], layer.get("tier", 1)))

            # Dest leaf + endpoint
            dest_hop = destination_hop(ends, dst_vrf)
            # Mark if dest leaf is also a border leaf
            if destination_is_border:
                dest_hop["label"] = "Destination & Border Leaf"
            path.append(dest_hop)
            path.append({"device": dest_ip, "role": "endpoint_dst", "indent": 0})
        
        elif dest_is_external:
            # ── External dest (same VRF): Source → Spines → Border → External → dest ──
            # One-way flow: indent keeps increasing (drilling deeper toward exit)
            borders = egress_candidates(find_border_leaf_devices(src_vrf, all_data, get_tier)
                                        or routed_exits(starts, dest_ip, src_vrf))
            if borders:
                mapped_borders = sorted(set(map_to_fabric_name(b) for b in borders))
                source_borders = [leaf for leaf in starts if leaf in mapped_borders]
                if not source_borders:
                    exits, reached, s2b = border_layers(starts, borders)
                    if not exits and warning_codes.intersection({
                            'vtep_route_unresolved', 'vtep_owner_unknown', 'transit_route_rejected'}):
                        no_way('No transit branch can forward to the routed border.',
                                         egress_resolved=False)
                    if reached:
                        show_source(reached)
                    # Add ALL layers as ascending (one-way, no descent)
                    add_ascending(path, s2b, src_vrf)
                    border_indent = max(h.get('indent', 0) for h in path) + 1
                    if exits:
                        path.append(make_border_hop(exits, src_vrf, border_indent))
                else:
                    show_source(source_borders, label="Source & Border Leaf")

                peak = max(h.get('indent', 0) for h in path) + 1
                path.append({"device": "External Network", "role": "external",
                             "indent": peak, "src_vrf": src_vrf, "dst_vrf": "external"})
            else:
                trace_state['egress_resolved'] = False
                add_warning(
                    'unknown_egress',
                    'The routed egress could not be mapped to a unique border leaf.'
                )
                peak = max(h.get('indent', 0) for h in path) + 1
                path.append({"device": "External Network", "role": "external",
                             "indent": peak, "src_vrf": src_vrf,
                             "dst_vrf": "external", "resolved": False})
            
            # Dest endpoint (traffic exits fabric)
            path.append({"device": dest_ip, "role": "endpoint_dst", "indent": 0})
        
        else:
            # ── Same-VRF local: Source → layers → Dest ──
            branches = {}
            for start in starts:
                route, _ = find_best_route(dest_ip, all_data[start]['routes'], src_vrf)
                for end in dest_leaves:
                    for index, layers in enumerate(segment_paths(start, end, route, src_vrf,
                                                                 allow_partial=True)):
                        branches[start, end, index] = layers
            if not branches:
                no_way('No transit branch can forward to the destination.')
            confirmed = {key: layers for key, layers in branches.items() if layers is not None}
            shown, layers = shortest_layers(confirmed or dict.fromkeys(branches, []))
            show_source({start for start, _, _ in shown})
            asc = layers[: (len(layers) + 1) // 2]
            desc = layers[(len(layers) + 1) // 2:]
            add_ascending(path, asc, src_vrf)
            add_descending(path, desc, src_vrf)
            
            # Dest leaf + endpoint
            path.append(destination_hop({end for _, end, _ in shown}, src_vrf))
            path.append({"device": dest_ip, "role": "endpoint_dst", "indent": 0})
        
        for start in first_hops:
            for target, table in sorted(lookups[start]):
                name_missing_exits(start, target, table, first_hops[start])
        return path
    
    path = build_path()
    route_leak_info = route_leak_info or trace_state.get('route_leak')

    vrf_display = f"{src_vrf} -> {dst_vrf}" if has_external else vrf
    if route_leak_info:
        vrf_display = f"{route_leak_info['to_vrf']} -> {route_leak_info['from_vrf']}"
    if dest_is_external:
        vrf_display = f"{src_vrf} -> external"
    # The tables have the last word. A whole way that they show replaces another one, and one
    # with doubts. Where they end for certain, a path must not look whole.
    answer, _, reasons = ask_tables()
    doubts = warning_codes - codes_before - about_endpoints
    same = bool(answer) and [hop.get('devices') or [hop['device']] for hop in answer['path']] == [
        hop.get('devices') or [hop['device']] for hop in path]
    # A gap in LLDP hides a spine. What routes or delivers the traffic and is not in this path is no gap
    others = answer and answer['gaps'] and {
        name for hop in answer['path'] if hop['role'] in ('source', 'border', 'destination')
        for name in hop.get('devices') or [hop['device']]}.difference(
        name for hop in path for name in hop.get('devices') or [hop['device']])
    if answer and not route_leak_info and (others or answer['whole'] and (not same or doubts and not answer['longer'])):
        publish_tables(answer)
    named = json.dumps(warnings[warnings_before:])
    lost = [text for text, gone in reasons.items() if gone
            and not ('no usable route' in text and f'"{text.split()[0]}"' in named)
            and not (text.endswith('is no switch of NFA') and any(hop['role'] == 'external' for hop in path))]
    if lost:
        # That a spine has no table of the VRF is no news beside it, and a border whose firewall
        # does not answer has a route
        unanswered = {text.split()[0] for text in lost if 'gets no answer from' in text}
        warnings[:] = [row for row in warnings if row['code'] != 'transit_table_unavailable'
                       and not (row['code'] == 'border_route_rejected' and unanswered.issuperset(row['omitted_borders']))]
        if same:
            add_warning('branch_not_followed', 'Not every branch is shown: ' + '; '.join(lost) + '.')
        else:
            add_warning('path_not_confirmed', 'The tables do not confirm this path: ' + '; '.join(lost) + '.')
    elif answer and not doubts and any('has no neighbor entry' in text for text in reasons):
        add_warning(*answer['notes'][0][:2])
    elif not answer and any(hop['role'] == 'external' for hop in path):
        # A switch that has the network itself hands nothing to a firewall, also on the way back
        at_home = [text for text in reasons if text.endswith((f'has no neighbor entry for {dest_ip}', f'has no neighbor entry for {source_ip}'))]
        if at_home:
            add_warning('path_not_confirmed', 'The tables do not confirm this path: ' + '; '.join(at_home) + '.')
    name_doubled(source_ip, src_vrf)
    if dest_is_local:
        name_doubled(dest_ip, dst_vrf)
    publish(path, vrf_display, has_external,
            egress_resolved=trace_state['egress_resolved'] if has_external or dest_is_external else None,
            dest_device=bool(dest_is_local and dest_leaf), route_leak=route_leak_info)

except Exception as e:
    print(f"trace-path-ip failed: {type(e).__name__}: {e}", file=sys.stderr)
    print(json.dumps({"error": "Trace path computation failed."}))
PYTHON
}

# Trace path from source device to destination IP
trace_path() {
    local dest_ip="$1"
    local vrf="$2"
    local source="$3"
    
    python3 - "$dest_ip" "$vrf" "$source" <<'PYTHON'
from datetime import datetime, timezone
import json
import os
import ipaddress
import sys

dest_ip = sys.argv[1]
vrf = sys.argv[2] or "default"
source_device = sys.argv[3]

nfa_dir = os.environ.get('NFA_DIR', os.path.expanduser('~/nfa'))
tables_dir = f"{nfa_dir}/monitor-results/fabric-tables"

def prefix_match(ip, prefix):
    """Check if IP matches prefix and return prefix length."""
    try:
        network = ipaddress.ip_network(prefix, strict=False)
        ip_addr = ipaddress.ip_address(ip)
        if ip_addr in network:
            return network.prefixlen
        return -1
    except:
        return -1

def route_is_usable(route):
    """Negative routes may win the lookup but cannot forward traffic."""
    if not isinstance(route, dict):
        return False
    protocol = str(route.get('protocol', '')).strip().lower()
    nexthop = str(route.get('nexthop', '')).strip().lower()
    route_type = str(route.get('type', '')).strip().lower()
    rejected = {'unreachable', 'blackhole', 'prohibit', 'throw', 'reject'}
    return protocol not in rejected and nexthop not in rejected and route_type not in rejected

def route_rank(route, prefix_len):
    try:
        metric = int(route.get('metric') or 0)
    except (TypeError, ValueError):
        metric = 0
    return (-prefix_len, metric, not route_is_usable(route),
            json.dumps(route, sort_keys=True, separators=(',', ':')))

def find_best_route(ip, routes, vrf):
    best = rank = None
    for route in routes.get(vrf, []):
        length = prefix_match(ip, route.get('prefix', ''))
        if length < 0:
            continue
        key = route_rank(route, length)
        if rank is None or key < rank:
            best, rank = route, key
    return (best, -rank[0]) if best else (None, -1)


def matches_summary(data, device):
    """Check optional scan metadata while accepting older summaries."""
    collection = data.get('_collection') or {}
    if not isinstance(collection, dict):
        return False
    if (device.get('address') and collection.get('address')
            and device['address'] != collection['address']):
        return False
    if device.get('last_success') and device['last_success'] != collection.get('last_success'):
        return False
    for table in ('arp', 'mac', 'vtep', 'lldp'):
        rows = data.get(table, [])
        count = device.get(table + '_count')
        if count is not None and (not isinstance(rows, list) or len(rows) != count):
            return False
    return True

def add_vrf_loopback_routes(data):
    """The kernel does not list the address of a VRF device among the routes of the VRF."""
    for vrf, addresses in (data.get('vrf_loopbacks') or {}).items():
        data.setdefault('routes', {}).setdefault(vrf, []).extend(
            {'prefix': address + '/32', 'nexthop': '', 'interface': '', 'protocol': 'kernel',
             'metric': '', 'src': address} for address in addresses)

def load_all_data():
    """Read the generation and all its device statuses in one snapshot."""
    try:
        with open(os.path.join(tables_dir, "summary.json"), encoding="utf-8") as fh:
            summary = json.load(fh)
    except FileNotFoundError:
        summary = {}
    if not isinstance(summary, dict) or not isinstance(summary.get('devices', []), list):
        raise ValueError('Invalid Fabric Scan summary')
    expected = {row['hostname']: row for row in summary.get('devices', [])
                if isinstance(row, dict) and row.get('hostname')}
    all_data, problems = {}, {}
    for filename in sorted(os.listdir(tables_dir)):
        if not filename.endswith('.json') or filename == 'summary.json':
            continue
        hostname = filename[:-5]
        if 'devices' in summary and hostname not in expected:
            continue
        try:
            with open(os.path.join(tables_dir, filename)) as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError('Invalid device data')
        except (OSError, ValueError):
            problems[hostname] = 'unavailable'
            continue
        add_vrf_loopback_routes(data)
        all_data[hostname] = data
        device = expected.get(hostname, {})
        if not matches_summary(data, device):
            problems[hostname] = 'mismatched'
            continue
        for record in (device, data.get('_collection') or {}):
            if record.get('status', 'current') != 'current':
                problems[hostname] = record.get('status') or 'unavailable'
                break
    for hostname in expected.keys() - all_data.keys():
        problems[hostname] = 'unavailable'
    return all_data, summary, problems


def find_device_by_nexthop(nexthop_ip, all_data, exclude_devices, vrf):
    """Find which device has the nexthop IP as its interface.

    Overlapping tenant addressing means another VRF's connected subnet must
    never resolve the hop: scan only the requested VRF, then fall back to
    the default VRF because EVPN/VXLAN nexthops are underlay (VTEP loopback)
    addresses that live in the default VRF.
    """
    # Exact loopback ownership outranks a connected tenant subnet that
    # happens to contain the same address. Never guess on ambiguous owners.
    owners = [hostname for hostname, data in all_data.items()
              if nexthop_ip in (data.get('loopbacks') or [])]
    if owners:
        return owners[0] if len(owners) == 1 and owners[0] not in exclude_devices else None
    scan_vrfs = [vrf] if vrf == 'default' else [vrf, 'default']
    for scan_vrf in scan_vrfs:
        exact, candidates = set(), set()
        for hostname, data in all_data.items():
            for route in data.get('routes', {}).get(scan_vrf, []):
                if (route.get('protocol') not in ('kernel', 'connected', 'local')
                        or route.get('nexthop') not in (None, '', '-', 'connected')):
                    continue
                length = prefix_match(nexthop_ip, route.get('prefix', ''))
                if length <= 0:
                    continue
                if length == 32 or route.get('src') == nexthop_ip:
                    exact.add(hostname)
                elif hostname not in exclude_devices:
                    candidates.add(hostname)
        # A shared SVI subnet does not identify the gateway. A matching
        # host route or interface address is stronger than subnet evidence.
        eligible = exact or candidates
        if eligible:
            return next(iter(eligible)) if len(eligible) == 1 and not eligible & exclude_devices else None

    return None

def is_destination_local(dest_ip, device_data, vrf):
    """Check if destination IP is local to this device."""
    peers = [arp for arp in device_data.get('arp', [])
             if arp.get('ip') == dest_ip and arp.get('vrf') == vrf]
    usable = [arp for arp in peers if not arp.get('extern_learn')
              and str(arp.get('state')).upper() not in ('FAILED', 'INCOMPLETE')]
    if peers and not usable:
        return False
    routes = device_data.get('routes', {})
    route, length = find_best_route(dest_ip, routes, vrf)
    if length > 0 and route_is_usable(route) and route.get('protocol') in ('kernel', 'connected', 'local'):
        output = route.get('interface') or ''
        members = (device_data.get('bonds') or {}).get(output) or []
        if isinstance(members, str):
            members = members.split()
        return not peers or any(
            (arp.get('interface') and (arp['interface'] == output or arp['interface'] in members))
            or (arp.get('state') != 'NOARP' and not (arp.get('interface') and output))
            for arp in usable)
    
    # An ARP observation only proves reachability in its recorded VRF.
    # Legacy rows without a VRF are not proof for any requested tenant.
    return 'routes' not in device_data and any(arp.get('state') != 'NOARP' for arp in usable)

try:
    for _ in range(3):
        try:
            before = os.stat(tables_dir)
            all_data, summary, problems = load_all_data()
            after = os.stat(tables_dir)
        except FileNotFoundError:
            continue
        if os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns:
            break
    else:
        print(json.dumps({"error": "No consistent fabric snapshot available."}))
        exit()

    if not all_data:
        print(json.dumps({"error": "No cached data. Run Fabric Scan first."}))
        exit()
    
    if source_device not in all_data:
        print(json.dumps({"error": f"Source device '{source_device}' not found in cached data."}))
        exit()
    
    warnings = []
    stamp = summary.get('timestamp')
    out_of_date = False
    if stamp:
        try:
            instant = datetime.fromisoformat(stamp.replace('Z', '+00:00')).astimezone(timezone.utc)
            age = (datetime.now(timezone.utc) - instant).total_seconds()
            limit = max(60, int(os.environ.get('TRACEPATH_SCAN_MAX_AGE_SECONDS', '1800')))
            out_of_date = age < -60 or age > limit
        except (TypeError, ValueError, AttributeError):
            out_of_date = True
    if out_of_date:
        warnings.append({'code': 'stale_snapshot', 'message': 'The scan timestamp is outside the freshness window.'})
    if problems or summary.get('complete') is False:
        warnings.append({'code': 'partial_snapshot', 'message': 'Device snapshots are incomplete or stale.',
                         'devices': sorted(problems)})
    path = []
    visited = set()
    current_device = source_device
    max_hops = 10
    matched_prefix = None
    
    for hop_num in range(max_hops):
        if current_device in visited:
            # Loop detected
            break
        
        visited.add(current_device)
        device_data = all_data.get(current_device, {})
        
        if not device_data:
            break
        
        # Do not continue through, or claim delivery from, an unverified hop.
        if current_device in problems or out_of_date:
            path.append(dict(device=current_device, vrf=vrf, prefix='unverified', nexthop='',
                             interface='', protocol='', snapshot_status=problems.get(current_device, 'stale')))
            break

        # A more specific negative route also overrides a connected subnet.
        routes = device_data.get('routes', {})
        best_route, prefix_len = find_best_route(dest_ip, routes, vrf)
        if best_route and not route_is_usable(best_route):
            path.append(dict(best_route, device=current_device, vrf=vrf, is_dead_end=True))
            break

        # A specific via route takes precedence over a neighbor or shared SVI.
        forwarded = (prefix_len > 0 and
                     best_route.get('nexthop') not in (None, '', '-', 'connected', dest_ip))
        if not forwarded and is_destination_local(dest_ip, device_data, vrf):
            # The address of another switch on this VLAN: bridged to it
            owners = sorted(name for name, data in all_data.items() for row in data.get('addresses') or []
                            if row.get('ip') == dest_ip and (row.get('vrf') or 'default') == vrf)
            if owners and current_device not in owners and best_route:
                path.append(dict(device=current_device, vrf=vrf, prefix=best_route.get('prefix', ''), nexthop=dest_ip,
                                 interface=best_route.get('interface', ''), protocol='connected'))
                current_device = owners[0]
                continue
            hop = {
                "device": current_device,
                "vrf": vrf,
                "prefix": "local",
                "nexthop": dest_ip,
                "interface": "",
                "protocol": "connected",
                "is_destination": True
            }
            path.append(hop)
            break
        
        if not best_route:
            # No route found
            hop = {
                "device": current_device,
                "vrf": vrf,
                "prefix": "no route",
                "nexthop": "",
                "interface": "",
                "protocol": "",
                "is_dead_end": True
            }
            path.append(hop)
            break
        
        if not matched_prefix or prefix_len > prefix_match(dest_ip, matched_prefix):
            matched_prefix = best_route.get('prefix', '')
        
        hop = {
            "device": current_device,
            "vrf": vrf,
            "prefix": best_route.get('prefix', ''),
            "nexthop": best_route.get('nexthop', ''),
            "interface": best_route.get('interface', ''),
            "protocol": best_route.get('protocol', '')
        }
        path.append(hop)
        
        # Find next hop device
        nexthop = best_route.get('nexthop', '')
        
        if not nexthop or nexthop in ['', 'ECMP']:
            # Connected route or ECMP - destination should be reachable
            break
        
        next_device = find_device_by_nexthop(nexthop, all_data, visited, vrf)
        
        if not next_device:
            # Can't find next device - might be external
            break
        
        current_device = next_device
        # A leaked route keeps its next hop in the VRF it comes from: go on there.
        beyond = {arp.get('vrf') or 'default' for arp in device_data.get('arp', [])
                  if arp.get('interface') and arp['interface'] == best_route.get('interface')
                  and not arp['interface'].startswith(('vxlan', 'vni'))}
        if len(beyond) == 1:
            vrf = beyond.pop()
    
    if path:
        result = {
            "path": path,
            "matched_prefix": matched_prefix,
            "source": source_device,
            "destination": dest_ip,
            "vrf": path[0]["vrf"]
        }
    else:
        result = {
            "path": [],
            "error": f"No route from {source_device} to {dest_ip} in VRF {vrf}"
        }
    
    result['warnings'] = warnings
    result['data_quality'] = {'complete': not warnings, 'timestamp': stamp,
                              'status_counts': summary.get('status_counts', {})}
    print(json.dumps(result))

except Exception as e:
    print(f"trace-path failed: {type(e).__name__}: {e}", file=sys.stderr)
    print(json.dumps({"error": "Trace path computation failed."}))
PYTHON
}

# The path from a switch, for Ask-AI, over all next hops and ports. trace_path follows one next
# hop by its address; its answer counts where it arrives and the other way does not.
trace_from_switch() {
    local answer other
    answer=$(trace_path_ip "" "$1" "$2" "" "$3")
    if [[ "$answer" != '{"path":'* ]]; then
        other=$(trace_path "$1" "$2" "$3")
        [[ "$other" == *'"is_destination": true'* ]] && answer="$other"
    fi
    printf '%s\n' "$answer"
}

# Search cached fabric tables (fast)
search_cached_tables() {
    local table_type="$1"
    local search="$2"
    local related_ip="${3:-}"

    python3 - "$table_type" "$search" "$related_ip" <<'PYTHON'
import ipaddress
import json
import os
import re
import sys

nfa_dir = os.environ.get('NFA_DIR', os.path.expanduser('~/nfa'))
tables_dir = f"{nfa_dir}/monitor-results/fabric-tables"
summary_file = os.path.join(tables_dir, "summary.json")
table_type = sys.argv[1]
search = sys.argv[2].lower()
related_ip = sys.argv[3] if len(sys.argv) > 3 else ''
# Convert only complete, unambiguous MAC queries. Preserve the existing
# substring semantics for partial addresses, hostnames and ports.
if re.fullmatch(r'[0-9a-f]{12}|[0-9a-f]{6}-[0-9a-f]{6}|(?:[0-9a-f]{2}-){5}[0-9a-f]{2}|(?:[0-9a-f]{4}[.-]){2}[0-9a-f]{4}', search):
    compact = search.replace('.', '').replace('-', '')
    search = ':'.join(compact[i:i+2] for i in range(0, 12, 2))
exact_mac = table_type == 'mac' and re.fullmatch(r'(?:[\da-f]{2}:){5}[\da-f]{2}', search)
# A part of one is looked for in both spellings: "4d69", "0a8e.54a6"
mac_part = (re.sub(r'[.-]', '', search)
            if re.fullmatch(r'[\da-f.-]{4,13}', search) and re.search(r'[a-f]|^\d\d-\d\d|^\d{4}[.-]\d', search) else '')

# Detect if search is a full IP → use exact match on IP/ip fields. An IPv6 address
# is stored in its short form; one that ends with "::" can be the beginning of many.
try:
    search = str(ipaddress.ip_address(search))
    is_full_ip = not search.endswith('::')
except ValueError:
    is_full_ip = False

def matches_summary(data, device):
    """Check optional scan metadata while accepting older summaries."""
    collection = data.get('_collection') or {}
    if not isinstance(collection, dict):
        return False
    if (device.get('address') and collection.get('address')
            and device['address'] != collection['address']):
        return False
    if device.get('last_success') and device['last_success'] != collection.get('last_success'):
        return False
    for table in ('arp', 'mac', 'vtep', 'lldp'):
        rows = data.get(table, [])
        count = device.get(table + '_count')
        if count is not None and (not isinstance(rows, list) or len(rows) != count):
            return False
    return True

def read_snapshot():
    entries = []
    owners = []     # switches that have the searched address themselves
    svi_locations = set()
    warnings = []
    candidate_file_count = 0
    processed_device_count = 0
    summary_devices = {}
    listed = False
    scan_time = ""
    snapshot_hostnames = set()
    failed_devices = set()

    if os.path.exists(summary_file):
        try:
            with open(summary_file) as summary_handle:
                summary = json.load(summary_handle)
            if not isinstance(summary, dict) or not isinstance(summary.get('devices', []), list):
                raise ValueError("invalid device list")
            scan_time = summary.get('timestamp') or ''
            listed = 'devices' in summary
            for device in summary.get('devices', []):
                if not isinstance(device, dict) or not device.get('hostname'):
                    warnings.append("summary.json: invalid device record")
                    continue
                summary_devices[str(device['hostname'])] = device
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            warnings.append(f"summary.json: {exc}")
    
    for filename in sorted(os.listdir(tables_dir)):
        if not filename.endswith('.json') or filename == 'summary.json':
            continue
        candidate_file_count += 1
        
        hostname = os.path.splitext(filename)[0]
        if listed and hostname not in summary_devices:
            warnings.append(f"{filename}: ignored device absent from Fabric Scan summary")
            continue
        snapshot_hostnames.add(hostname)
        filepath = os.path.join(tables_dir, filename)
        
        try:
            with open(filepath) as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("snapshot is not a JSON object")
            mismatch = not matches_summary(data, summary_devices.get(hostname, {}))
            if mismatch:
                warnings.append(f"{filename}: timestamp or table counts differ from Fabric Scan summary, or device address changed")
            processed_device_count += 1

            collection = data.get('_collection', {})
            if isinstance(collection, dict):
                collection_status = collection.get('status')
                if collection_status in {'stale', 'unavailable'}:
                    warnings.append(f"{filename}: snapshot status is {collection_status}")

            snapshot_status = 'mismatched' if mismatch else ''
            for metadata in (collection, summary_devices.get(hostname)):
                if isinstance(metadata, dict) and metadata.get('status') in ('stale', 'unavailable'):
                    snapshot_status = metadata['status']
                    break

            if table_type == 'arp' and is_full_ip:
                owners += [{'device': hostname, 'interface': own.get('interface'), 'vrf': own.get('vrf'),
                            **({'snapshot_status': snapshot_status} if snapshot_status else {})}
                           for own in data.get('addresses') or []
                           if isinstance(own, dict) and own.get('ip') == search]

            if table_type not in data:
                warnings.append(f"{filename}: snapshot is missing {table_type}")
                continue
            table_data = data[table_type]
            if not isinstance(table_data, list):
                warnings.append(f"{filename}: {table_type} is not a list")
                continue

            skipped_entries = 0
            # Use this same scan's ARP observation before applying the
            # global row limit. The browser cannot rank an omitted SVI.
            if exact_mac and not snapshot_status and isinstance(data.get('arp'), list):
                for arp in data['arp']:
                    if (not isinstance(arp, dict) or str(arp.get('mac')).lower() != search
                            or (related_ip and arp.get('ip') != related_ip)
                            or arp.get('extern_learn') or arp.get('snapshot_status')
                            or str(arp.get('state')).upper() in ('FAILED', 'INCOMPLETE')):
                        continue
                    svi = re.fullmatch(r'vlan(\d+)', str(arp.get('interface')), re.I)
                    if svi:
                        svi_locations.add((hostname, search, svi.group(1)))
            
            for cached_entry in table_data:
                if not isinstance(cached_entry, dict):
                    skipped_entries += 1
                    continue
                entry = dict(cached_entry)
                entry['device'] = hostname
                
                # Filter by search term
                if search:
                    if is_full_ip and table_type == 'arp':
                        # Full IP: exact match on IP field only (avoid 192.168.64.11 matching .111)
                        if entry.get('ip', '') != search:
                            continue
                    else:
                        # Substring match for partial IP, MAC, hostname searches
                        match = False
                        for val in entry.values():
                            if search in str(val).lower():
                                match = True
                                break
                        if not match and not (mac_part and mac_part in str(entry.get('mac')).lower().replace(':', '')):
                            continue
                
                # Skip VRR interfaces for ARP
                if table_type == 'arp':
                    iface = entry.get('interface', '')
                    if re.search(r'-v\d+$', iface):
                        continue
                # Rank stale rows behind current ones for MAC and ARP
                # before truncation, even if only the summary marked them.
                if snapshot_status:
                    entry['snapshot_status'] = snapshot_status
                
                entries.append(entry)
            if skipped_entries:
                warnings.append(
                    f"{filename}: skipped {skipped_entries} malformed {table_type} "
                    f"entr{'y' if skipped_entries == 1 else 'ies'}"
                )
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            warnings.append(f"{filename}: {exc}")
            failed_devices.add(hostname)
    return (entries, warnings, candidate_file_count, processed_device_count,
            summary_devices, snapshot_hostnames, failed_devices, scan_time, svi_locations, owners)

try:
    if not os.path.exists(tables_dir):
        print(json.dumps({"success": False, "error": "No cached data. Run Fabric Scan first."}))
        exit()

    # Fabric Scan publishes by replacing the directory, including its summary.
    for _ in range(3):
        try:
            before = os.stat(tables_dir)
            snapshot = read_snapshot()
            after = os.stat(tables_dir)
        except FileNotFoundError:
            continue
        if os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns:
            break
    else:
        raise RuntimeError("Fabric Scan changed during search. Retry after collection finishes.")
    (entries, warnings, candidate_file_count, processed_device_count,
            summary_devices, snapshot_hostnames, failed_devices, scan_time, svi_locations, owners) = snapshot

    for hostname, device in summary_devices.items():
        status = device.get('status', 'unknown')
        if hostname not in snapshot_hostnames:
            warnings.append(f"{hostname}: {status} device has no cached snapshot")
            failed_devices.add(hostname)
        elif status in {'stale', 'unavailable'}:
            warnings.append(f"{hostname}: snapshot status is {status}")
            if status == 'unavailable':
                failed_devices.add(hostname)

    if candidate_file_count == 0:
        print(json.dumps({
            "success": False,
            "error": "No cached device data. Run Fabric Scan first.",
            "warnings": warnings,
            "partial": False,
            "complete": False,
        }))
        raise SystemExit(0)
    if processed_device_count == 0:
        print(json.dumps({
            "success": False,
            "error": "Cached table data is unreadable or invalid",
            "warnings": warnings,
            "partial": True,
            "complete": False,
            "processed_device_count": 0,
            "failed_device_count": candidate_file_count,
        }))
        raise SystemExit(0)
    
    warnings = sorted(set(warnings))
    expected_device_count = len(summary_devices) if summary_devices else candidate_file_count
    limit = len(entries) if os.environ.get("NFA_SEARCH_ALL") else 500
    # The page hides remote EVPN entries (vxlan), which usually outnumber the
    # local ones; rank local entries first so the limit cannot drop them. The
    # device order also keeps a truncated view the same between requests
    # (os.listdir order is arbitrary).
    entries.sort(key=lambda entry: (
        bool(entry.get('remote') or entry.get('remote_vtep') or
             str(entry.get('interface') or '').startswith('vxlan')),
        bool(entry.get('snapshot_status')),
        bool(entry.get('extern_learn')),
        entry.get('state') in ('NOARP', 'STALE', 'FAILED', 'INCOMPLETE'),
        (entry['device'], str(entry.get('mac')).lower(), str(entry.get('vlan'))) not in svi_locations,
        str(entry.get('device') or ''),
    ))
    returned = entries[:limit]
    print(json.dumps({
        "success": True,
        "entries": returned,
        "owners": owners,
        "total": len(entries),
        "returned_total": len(returned),
        "limit": limit,
        "truncated": len(returned) < len(entries),
        "cached": True,
        "snapshot_id": f"{after.st_ino}:{after.st_ctime_ns}:{scan_time}",
        "warnings": warnings,
        "partial": bool(warnings),
        "complete": not warnings,
        "processed_device_count": processed_device_count,
        "failed_device_count": len(failed_devices),
        "expected_device_count": expected_device_count,
        "missing_devices": sorted(failed_devices),
    }))

except Exception as e:
    print(json.dumps({"success": False, "error": str(e)}))
PYTHON
}

# Main routing
parse_query

# The page shows the first rows of a long MAC or ARP list; its CSV asks for all
[[ "&$QUERY_STRING&" == *"&all=1&"* ]] && export NFA_SEARCH_ALL=1

case "$ACTION" in
    "list-devices")
        list_devices
        ;;
    "get-mac")
        get_mac_table "$DEVICE" "$SEARCH"
        ;;
    "get-arp")
        get_arp_table "$DEVICE" "$SEARCH"
        ;;
    "get-vtep")
        get_vtep_table "$DEVICE" "$SEARCH"
        ;;
    "get-route")
        get_route_table "$DEVICE" "$SEARCH"
        ;;
    "get-lldp")
        get_lldp_neighbors "$DEVICE" "$SEARCH"
        ;;
    "scan-status")
        get_scan_status
        ;;
    "run-scan")
        run_fabric_scan
        ;;
    "search-cached-mac")
        search_cached_tables "mac" "$SEARCH" "$(get_query_param related_ip)"
        ;;
    "search-cached-arp")
        search_cached_tables "arp" "$SEARCH"
        ;;
    "search-cached-routes")
        search_cached_routes "$SEARCH"
        ;;
    "search-names")
        search_neighbor_names "$SEARCH"
        ;;
    "trace-path")
        # Legacy hostname-source tracer, still called by ai-api.sh run_tracepath.
        IP=$(get_query_param ip)
        VRF=$(get_query_param vrf)
        SOURCE=$(get_query_param source)
        trace_from_switch "$IP" "$VRF" "$SOURCE"
        ;;
    "find-ip-vrf")
        IP=$(echo "$QUERY_STRING" | grep -oE 'ip=[^&]+' | cut -d= -f2 | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))")
        find_ip_vrf "$IP"
        ;;
    "trace-path-ip")
        SOURCE_IP=$(get_query_param source_ip)
        DEST_IP=$(get_query_param dest_ip)
        VRF=$(get_query_param vrf)
        DST_VRF=$(get_query_param dst_vrf)
        trace_path_ip "$SOURCE_IP" "$DEST_IP" "$VRF" "$DST_VRF"
        ;;
    "get-vrfs")
        get_vrfs
        ;;
    *)
        echo '{"success": false, "error": "Invalid action"}'
        ;;
esac
