#!/usr/bin/env bash
# Fabric Table Scanner - Collects MAC/ARP/Route tables from all devices
# Results stored in monitor-results/fabric-tables/ for fast search

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"
set -o pipefail

# A scheduled scan must never publish into a fallback tree after a partial
# upgrade. Explicit NFA_DIR remains available to the isolated test harness.
NFA_CONFIG_HELPER="${NFA_CONFIG_HELPER:-/usr/local/bin/nfa-config}"
if [[ -x "$NFA_CONFIG_HELPER" ]]; then
    NFA_CONFIG_ASSIGNMENTS=$("$NFA_CONFIG_HELPER" --require-config \
        --require-key NFA_DIR) || {
        echo "fabric-scan: required runtime configuration is missing or unreadable" >&2
        exit 1
    }
    eval "$NFA_CONFIG_ASSIGNMENTS"
    unset NFA_CONFIG_ASSIGNMENTS
elif [[ -z "${NFA_DIR:-}" ]]; then
    echo "fabric-scan: required config helper is missing: $NFA_CONFIG_HELPER" >&2
    exit 1
fi
[[ -n "${NFA_DIR:-}" ]] || exit 1

# fabric-scan also runs on its own one-minute cron, so the conf toggle must
# gate the script itself, not only the bin/nfa pipeline. The explicit web
# "scan now" trigger bypasses the toggle via NFA_FABRIC_SCAN_FORCE=1.
case "$(printf '%s' "${SKIP_FABRIC_SCAN:-false}" | tr '[:upper:]' '[:lower:]')" in
    true|1|yes|y|on)
        if [[ "${NFA_FABRIC_SCAN_FORCE:-0}" != "1" ]]; then
            echo "fabric scan disabled by configuration (SKIP_FABRIC_SCAN)" >&2
            exit 0
        fi
        ;;
esac

# Setup switches the collection schedule off by writing a day that never
# comes. The one-minute cron must then not keep scanning the fabric on its
# own. A scan inside a pipeline run and the explicit web "scan now" still run.
if [[ "${NFA_CRON:-}" == "0 0 31 2 *" && "${NFA_FABRIC_SCAN_FORCE:-0}" != "1" && \
      "${NFA_MONITOR_LOCK_HELD:-0}" != "1" ]]; then
    echo "fabric scan not started: the collection schedule is off (NFA_FABRIC_SCAN_FORCE=1 runs it once)" >&2
    exit 0
fi

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cd "$NFA_DIR" || exit 1

# Configuration
MAX_PARALLEL="${FABRIC_SCAN_MAX_PARALLEL:-100}"
SSH_TIMEOUT="${FABRIC_SCAN_SSH_TIMEOUT:-60}"
OUTPUT_DIR="${FABRIC_SCAN_OUTPUT_DIR:-monitor-results/fabric-tables}"
DEVICES_FILE="${FABRIC_SCAN_DEVICES_FILE:-devices.yaml}"
PING_BIN="${FABRIC_SCAN_PING_BIN:-ping}"
LOCK_FILE="${FABRIC_SCAN_LOCK_FILE:-/tmp/nfa-fabric-scan.lock}"

case "$MAX_PARALLEL" in
    ''|*[!0-9]*|0) MAX_PARALLEL=100 ;;
esac
case "$SSH_TIMEOUT" in
    ''|*[!0-9]*|0) SSH_TIMEOUT=60 ;;
esac
FABRIC_SCAN_MIN_INTERVAL_SECONDS="${FABRIC_SCAN_MIN_INTERVAL_SECONDS:-300}"
case "$FABRIC_SCAN_MIN_INTERVAL_SECONDS" in
    ''|*[!0-9]*) FABRIC_SCAN_MIN_INTERVAL_SECONDS=300 ;;
esac
LAST_SUCCESS_FILE="${FABRIC_SCAN_LAST_SUCCESS_FILE:-monitor-results/.fabric-scan-last-success}"

# The one-minute cron dispatch must not degenerate into continuous
# full-fabric collection holding the global pipeline lock. Skip quietly while
# the last successful scan is still fresh; the explicit web "scan now"
# trigger bypasses the gate the same way it bypasses SKIP_FABRIC_SCAN.
# A device list saved since then has not been scanned yet, however fresh the
# tables of the list before it are.
if [[ "$FABRIC_SCAN_MIN_INTERVAL_SECONDS" -gt 0 && \
      "${NFA_FABRIC_SCAN_FORCE:-0}" != "1" ]]; then
    last_scan_success=0
    if [[ -f "$LAST_SUCCESS_FILE" ]]; then
        last_scan_success=$(cat "$LAST_SUCCESS_FILE" 2>/dev/null || echo 0)
    fi
    case "$last_scan_success" in
        ''|*[!0-9]*) last_scan_success=0 ;;
    esac
    scan_now=$(date +%s)
    devices_saved=$(date -r "$DEVICES_FILE" +%s 2>/dev/null || echo 0)
    if (( last_scan_success > 0 && last_scan_success <= scan_now &&
          scan_now - last_scan_success < FABRIC_SCAN_MIN_INTERVAL_SECONDS &&
          (devices_saved <= last_scan_success || devices_saved > scan_now) )); then
        exit 0
    fi
fi

if ! command -v flock >/dev/null 2>&1; then
    echo "fabric-scan requires flock (util-linux)" >&2
    exit 1
fi

# The main NFA pipeline invokes this scanner after report publication while
# still holding descriptor 9.  Scheduled standalone scans must acquire that
# same global lock first so their SSH fan-out cannot overlap asset, LLDP or
# monitor collection.  Keep the dedicated fabric lock as the second lock in a
# consistent global->fabric order.
global_lock_is_inherited=false
if [[ "${NFA_MONITOR_LOCK_HELD:-0}" == "1" ]] && { : >&9; } 2>/dev/null; then
    global_lock_is_inherited=true
fi
if [[ "$global_lock_is_inherited" != "true" ]]; then
    GLOBAL_LOCK_FILE="${NFA_MONITOR_LOCK_FILE:-/tmp/nfa-monitor.lock}"
    # A lock file that root left behind cannot be written, but it can be locked.
    { exec 9>"$GLOBAL_LOCK_FILE"; } 2>/dev/null || exec 9<"$GLOBAL_LOCK_FILE" || {
        echo "Could not open NFA pipeline lock: $GLOBAL_LOCK_FILE" >&2
        exit 1
    }
    if ! flock -n 9; then
        echo "NFA collection is running; scheduled fabric scan skipped" >&2
        exit 75
    fi
    export NFA_MONITOR_LOCK_HELD=1
fi

{ exec 8>"$LOCK_FILE"; } 2>/dev/null || exec 8<"$LOCK_FILE" || {   # root's file can be read
    echo "Could not open fabric scan lock: $LOCK_FILE" >&2
    exit 1
}
if ! flock -n 8; then
    echo "Another fabric scan is already running" >&2
    exit 75
fi

STAGING_DIR=""
PUBLISH_DIR=""
cleanup_fabric_scan() {
    [[ -n "$STAGING_DIR" && -d "$STAGING_DIR" ]] && rm -rf -- "$STAGING_DIR"
    [[ -n "$PUBLISH_DIR" && -e "$PUBLISH_DIR" ]] && rm -rf -- "$PUBLISH_DIR"
}
trap cleanup_fabric_scan EXIT

# Check if host is reachable.
is_reachable() {
    local ip="$1"
    local -a family=()
    [[ "$ip" == *:* ]] && family=(-6)
    "$PING_BIN" "${family[@]}" -c 1 -W 1 "$ip" >/dev/null 2>&1
}

write_collection_status() {
    local hostname="$1" status="$2" reason="${3:-}"
    printf '%s\t%s\n' "$status" "$reason" > "$STAGING_DIR/status/${hostname}.status"
}

validate_raw_snapshot() {
    python3 - "$1" <<'PYEOF'
import sys

expected = [
    "ARP", "VRFMAP", "IFACEVRF", "MAC", "VTEP", "BOND",
    "LOOPBACKS", "NEXTHOPS", "ROUTES", "END",
]
try:
    with open(sys.argv[1], "r", encoding="utf-8", errors="replace") as fh:
        lines = [line.strip() for line in fh]
    markers = [
        line[3:-3]
        for line in lines
        if line.startswith("===") and line.endswith("===")
    ]
except OSError:
    sys.exit(1)

if any(line.startswith("__NFA_COLLECTION_ERROR__:") and
       line != "__NFA_COLLECTION_ERROR__:BMC_LINK" for line in lines):
    sys.exit(1)

# BMC link state is additive and independently validated.  An unsupported
# iproute2 JSON command must not invalidate the existing fabric tables.
markers = [marker for marker in markers if marker != "BMC_LINK"]
if markers != expected:
    sys.exit(1)
PYEOF
}

# Collect data from a single device
collect_device_data() {
    local ip="$1"
    local hostname="$2"
    local username="${3:-cumulus}"
    local raw_file="$STAGING_DIR/raw/${hostname}.txt"
    local output_file="$STAGING_DIR/data/${hostname}.json"
    local ssh_status ping_reachable=true connect_timeout=5

    # A failed host keeps its last-known-good JSON. The parent process will
    # mark that snapshot stale and record the failure in summary.json.
    # ICMP is only a fast hint: devices may drop echo requests, so the SSH
    # collection below stays authoritative. A ping-failed host only gets a
    # tighter connect bound so silent hosts free their slot sooner.
    if ! is_reachable "$ip"; then
        ping_reachable=false
        connect_timeout=3
    fi

    # Collect into a private raw file. Do not parse or publish partial stdout.
    timeout "$SSH_TIMEOUT" ssh -o StrictHostKeyChecking=no -o ConnectTimeout="$connect_timeout" \
        -o BatchMode=yes "${username}@${ip}" '
        echo "===ARP==="
        _arp_output=$(/usr/sbin/ip neigh show 2>/dev/null)
        _arp_status=$?
        if [ "$_arp_status" -ne 0 ]; then
            echo "__NFA_COLLECTION_ERROR__:ARP"
        else
            printf "%s\n" "$_arp_output"
        fi
        echo "===VRFMAP==="
        _vrf_output=$(/usr/sbin/ip vrf list 2>/dev/null)
        _vrf_status=$?
        if [ "$_vrf_status" -ne 0 ]; then
            echo "__NFA_COLLECTION_ERROR__:VRFMAP"
        else
            printf "%s\n" "$_vrf_output"
        fi
        echo "===IFACEVRF==="
        for i in /sys/class/net/*/master; do
            n=${i%/master}
            n=${n##*/}
            m=$(readlink "$i" 2>/dev/null)
            m=${m##*/}
            [ -n "$m" ] && echo "$n $m"
        done 2>/dev/null
        echo "===MAC==="
        _fdb_output=$(/usr/sbin/bridge fdb show 2>/dev/null)
        _fdb_status=$?
        if [ "$_fdb_status" -ne 0 ]; then
            echo "__NFA_COLLECTION_ERROR__:FDB"
        else
            printf "%s\n" "$_fdb_output"
        fi
        echo "===VTEP==="
        if [ "$_fdb_status" -ne 0 ]; then
            echo "__NFA_COLLECTION_ERROR__:VTEP"
        else
            printf "%s\n" "$_fdb_output" | grep "dst " || true
        fi
        echo "===BOND==="
        for b in /sys/class/net/*/bonding/slaves; do
            [ -f "$b" ] && echo "$(basename $(dirname $(dirname $b))):$(cat $b)"
        done 2>/dev/null
        echo "===BMC_LINK==="
        _bmc_link_output=$(/usr/sbin/ip -j -d link show 2>/dev/null)
        if [ "$?" -ne 0 ]; then
            echo "__NFA_COLLECTION_ERROR__:BMC_LINK"
        else
            printf "%s\n" "$_bmc_link_output"
        fi
        echo "===LOOPBACKS==="
        _loopback_output=$(/usr/sbin/ip -4 addr show lo 2>/dev/null)
        _loopback_status=$?
        if [ "$_loopback_status" -ne 0 ]; then
            echo "__NFA_COLLECTION_ERROR__:LOOPBACKS"
        else
            printf "%s\n" "$_loopback_output" | awk "/inet / {print \$2}"
            # With the interface: every address of the switch itself.
            /usr/sbin/ip -4 -o addr show scope global 2>/dev/null | awk "{print \$4, \$2}"
        fi
        echo "===NEXTHOPS==="
        _nexthop_output=$(/usr/sbin/ip nexthop show 2>/dev/null)
        _nexthop_status=$?
        if [ "$_nexthop_status" -ne 0 ]; then
            echo "__NFA_COLLECTION_ERROR__:NEXTHOPS"
        else
            printf "%s\n" "$_nexthop_output"
        fi
        echo "===ROUTES==="
        echo "VRF:default"
        _default_routes=$(/usr/sbin/ip route show 2>/dev/null)
        _route_status=$?
        if [ "$_route_status" -ne 0 ]; then
            echo "__NFA_COLLECTION_ERROR__:ROUTES_DEFAULT"
        else
            printf "%s\n" "$_default_routes"
        fi
        for vrf in $(printf "%s\n" "$_vrf_output" | awk \
            "NR>1 && NF==2 && \$1 !~ /^-+\$/ && \$1 != \"Name\" && \$1 != \"default\" {print \$1}"); do
            echo "VRF:$vrf"
            _vrf_routes=$(/usr/sbin/ip route show vrf "$vrf" 2>/dev/null)
            _route_status=$?
            if [ "$_route_status" -ne 0 ]; then
                echo "__NFA_COLLECTION_ERROR__:ROUTES_VRF:$vrf"
            else
                printf "%s\n" "$_vrf_routes"
            fi
        done
        echo "===END==="
    ' > "$raw_file" 2>/dev/null
    ssh_status=$?
    date -u +%Y-%m-%dT%H:%M:%SZ > "$STAGING_DIR/raw/${hostname}.checked-at"

    if [[ $ssh_status -ne 0 ]]; then
        if [[ "$ping_reachable" == "false" ]]; then
            write_collection_status "$hostname" "unreachable" "ping_and_ssh_failed"
            return 10
        fi
        write_collection_status "$hostname" "ssh-failed" "ssh_status_${ssh_status}"
        return 11
    fi
    if [[ ! -s "$raw_file" ]] || ! validate_raw_snapshot "$raw_file"; then
        write_collection_status "$hostname" "invalid" "partial_or_invalid_output"
        return 12
    fi
    
    # Parse the completed snapshot. Source data is read as data from a file,
    # never interpolated into Python source.
    if ! python3 - "$raw_file" "$output_file" "$hostname" "$ip" <<'PYEOF'
import ipaddress
import json
import re
import sys
from datetime import datetime

raw_file, output_file, hostname, address = sys.argv[1:5]
with open(raw_file, 'r', encoding='utf-8', errors='replace') as fh:
    raw = fh.read()

# Parse sections
sections = {}
current = None
for line in raw.split('\n'):
    if line.startswith('===') and line.endswith('==='):
        current = line.strip('=')
        sections[current] = []
    elif current:
        sections[current].append(line)

# Build VRF mapping
vrf_list = set()
iface_vrf = {}
for line in sections.get('VRFMAP', []):
    if line and not line.startswith('Name') and not line.startswith('-'):
        parts = line.split()
        if len(parts) == 2:  # not "No VRF has been configured"
            vrf_list.add(parts[0])

for line in sections.get('IFACEVRF', []):
    parts = line.split()
    if len(parts) >= 2 and parts[1] in vrf_list:
        iface_vrf[parts[0]] = parts[1]

# Parse ARP
NEIGHBOR_STATES = ('REACHABLE', 'STALE', 'DELAY', 'PROBE', 'FAILED',
                   'PERMANENT', 'NOARP', 'INCOMPLETE')
arp_entries = []
for line in sections.get('ARP', []):
    if not line.strip():
        continue
    parts = line.split()
    if len(parts) < 4:
        continue
    ip_addr = parts[0]
    iface = mac = state = ''
    for i, p in enumerate(parts):
        if p == 'dev' and i+1 < len(parts): iface = parts[i+1]
        if p == 'lladdr' and i+1 < len(parts): mac = parts[i+1]
    # The state is not always the last word: "PERMANENT proto zebra",
    # "extern_learn NOARP proto zebra".
    state = next((p for p in reversed(parts) if p in NEIGHBOR_STATES), '')
    # A failed resolution usually has no lladdr. Preserve the negative
    # observation so a connected route cannot imply successful delivery.
    if (mac or (iface and state in ('FAILED', 'INCOMPLETE'))) and not re.search(r'-v\d+$', iface):
        vrf = iface_vrf.get(iface, 'default')
        neighbor = {'ip': ip_addr, 'mac': mac, 'interface': iface, 'vrf': vrf, 'state': state}
        if 'extern_learn' in parts:
            neighbor['extern_learn'] = True
        arp_entries.append(neighbor)

# Parse MAC
mac_entries = []
segment_macs = []
remote_fdb = set()
for line in sections.get('MAC', []):
    if not line.strip():
        continue
    # Skip permanent entries that are switch's own MACs (usually on bridge interface)
    # But keep physical port entries even if marked permanent
    if 'permanent' in line and 'dev br' in line:
        continue
    parts = line.split()
    if len(parts) < 3:
        continue
    mac = parts[0]
    iface = vlan = dst = ''
    is_permanent = 'permanent' in line
    for i, p in enumerate(parts):
        if p == 'dev' and i+1 < len(parts): iface = parts[i+1]
        if p == 'vlan' and i+1 < len(parts): vlan = parts[i+1]
        if p == 'dst' and i+1 < len(parts): dst = parts[i+1]
    # Skip bridge interface entries (switch's own MACs)
    if iface and iface.startswith('br'):
        continue
    if mac and iface:
        entry = {'mac': mac, 'interface': iface, 'vlan': vlan}
        if 'extern_learn' in parts:
            entry['extern_learn'] = True
        if dst:
            entry['remote_vtep'] = dst
        if dst or 'nhid' in parts:
            remote_fdb.add((mac.lower(), iface))
        if 'nhid' in parts[:-1]:        # several far ends, as EVPN multihoming has them
            segment_macs.append((entry, parts[parts.index('nhid') + 1]))
        if is_permanent:
            entry['type'] = 'static'
        mac_entries.append(entry)

# The VLAN and tunnel destination can be advertised on separate FDB
# lines. Do not mark the same MAC learned on another device or port.
for entry in mac_entries:
    if (entry['mac'].lower(), entry['interface']) in remote_fdb:
        entry['remote'] = True

# Parse VTEP
vtep_entries = []
for line in sections.get('VTEP', []):
    if not line.strip():
        continue
    parts = line.split()
    mac = dst = vni = ''
    if parts:
        mac = parts[0]
    for i, p in enumerate(parts):
        if p == 'dst' and i+1 < len(parts): dst = parts[i+1]
        if p in ['vni', 'src_vni'] and i+1 < len(parts): vni = parts[i+1]
    if dst:
        vtep_entries.append({'mac': mac, 'remote_vtep': dst, 'vni': vni})

# Parse BOND members (format: bondname:swp1 swp2)
bond_members = {}
for line in sections.get('BOND', []):
    if not line.strip() or ':' not in line:
        continue
    bond_name, members = line.split(':', 1)
    if members.strip():
        bond_members[bond_name] = members.strip().split()

# Add bond_ports to MAC entries
for entry in mac_entries:
    iface = entry.get('interface', '')
    if iface in bond_members:
        entry['bond_ports'] = bond_members[iface]

# Parse NEXTHOPS table (ip nexthop show)
# Format: "id 18578 via 10.10.10.4 dev vlan4063_l3 scope link proto zebra onlink"
# Format: "id 40050 group 18578/18635/18652 proto zebra"
# Format: "id 40051 group 18578,255/18635,255 proto zebra" (weighted: id,weight)
def route_hop(parts):
    fields = dict(zip(parts, parts[1:]))
    gateway = fields.get('via', '')
    if gateway in ('inet', 'inet6'):
        gateway = fields.get(gateway, '')
    return gateway, fields.get('dev', ''), 'linkdown' in parts or 'dead' in parts


nexthop_table = {}
groups = {}
for line in sections.get('NEXTHOPS', []):
    parts = line.split()
    if len(parts) < 3 or parts[0] != 'id':
        continue
    nhid = parts[1]
    if parts[2] == 'group' and len(parts) > 3:
        groups[nhid] = [member.split(',', 1)[0] for member in parts[3].split('/')]
    else:
        nexthop_table[nhid] = route_hop(parts)


def route_blocks(lines):
    """Read the whole group before deciding whether any exits remain."""
    header, members = '', []
    for line in lines:
        line = line.strip()
        if line.startswith(('nexthop ', 'nexthop\t')):
            if header:
                members.append(route_hop(line.split()))
            continue
        if header:
            yield header, members
        header, members = line, []
    if header:
        yield header, members


def usable_hops(nhid, members):
    # The kernel can print a group twice. A down flag in either record
    # takes precedence. Link-local addresses are scoped to their interface.
    hops = {}
    for key in groups.get(nhid, [nhid]):
        if key in nexthop_table:
            ip, dev, down = nexthop_table[key]
            if ip or dev:
                hops[ip, dev] = down or hops.get((ip, dev), False)
    for ip, dev, down in members:
        if ip or dev:
            hops[ip, dev] = down or hops.get((ip, dev), False)
    return [{'ip': ip, 'interface': dev} for (ip, dev), down in hops.items() if not down]


for entry, nhid in segment_macs:
    far_ends = sorted({hop['ip'] for hop in usable_hops(nhid, []) if hop['ip']})
    if far_ends:
        entry['remote_vteps'] = far_ends


# Parse ROUTES (per VRF)
route_entries = {}
current_vrf = 'default'
for line, members in route_blocks(sections.get('ROUTES', [])):
    if line.startswith('VRF:'):
        current_vrf = line[4:]
        route_entries.setdefault(current_vrf, [])
        continue
    parts = line.split()
    # A negative route still participates in longest-prefix lookup. Dropping
    # it would make the less specific forwarding route look usable.
    reject = parts[0] if parts[0] in {'blackhole', 'unreachable', 'prohibit', 'throw', 'reject'} else ''
    if reject:
        parts = parts[1:]
        if not parts:
            continue
    prefix = parts[0]
    
    # Convert 'default' to '0.0.0.0/0'
    if prefix == 'default':
        prefix = '0.0.0.0/0'
    if reject:
        try:
            prefix = str(ipaddress.ip_network(prefix, strict=False))
        except ValueError:
            continue
    
    nexthop, interface, down = route_hop(parts)
    nhid = ''
    protocol = ''
    metric = ''
    
    for i, p in enumerate(parts):
        if p == 'nhid' and i+1 < len(parts): nhid = parts[i+1]
        if p == 'proto' and i+1 < len(parts): protocol = parts[i+1]
        if p == 'metric' and i+1 < len(parts): metric = parts[i+1]
    
    if protocol == 'redirect':
        continue
    if protocol == 'kernel' and not interface and not reject and not members and not nhid:
        continue

    entry = {
        'prefix': prefix,
        'nexthop': nexthop,
        'interface': interface,
        'protocol': protocol,
        'metric': metric
    }
    if protocol in ('kernel', 'connected', 'local') and not nexthop and 'src' in parts[:-1]:
        entry['src'] = parts[parts.index('src') + 1]
    # A single typed nexthop can also be repeated inline. Combine link
    # state only for the same gateway and port (including scoped addresses).
    if nhid and nexthop and not members:
        down = down or any(
            nexthop_table.get(key) == (nexthop, interface, True)
            for key in groups.get(nhid, [nhid])
        )
    if not reject and down:
        reject = 'unreachable'
    if not reject and (members or (nhid and not nexthop)):
        resolved = usable_hops(nhid, members)
        if not resolved:
            # Retain this prefix. A less specific route must not be used
            # when all members are down or an id could not be resolved.
            reject = 'unreachable'
            entry['reason'] = 'no_usable_nexthop'
        elif len(resolved) == 1:
            entry['nexthop'] = resolved[0]['ip']
            entry['interface'] = resolved[0]['interface'] or interface
        else:
            entry['nexthop'] = 'ECMP'
            entry['ecmp_nexthops'] = resolved
    if reject:
        entry['type'] = reject
        entry['nexthop'] = reject
    route_entries.setdefault(current_vrf, []).append(entry)

# Parse LOOPBACK IPs. The address of a VRF device is a loopback in that VRF;
# the kernel does not list it among the routes of the VRF.
loopback_ips = []
vrf_loopbacks = {}
addresses = []
for line in sections.get('LOOPBACKS', []):
    line, _, interface = line.strip().partition(' ')
    if line and '/' in line:
        ip_part = line.split('/')[0]
        if interface:
            addresses.append({'ip': ip_part, 'interface': interface, 'vrf': (
                interface if interface in vrf_list else iface_vrf.get(interface, 'default'))})
        if interface in vrf_list:
            vrf_loopbacks.setdefault(interface, []).append(ip_part)
        elif not interface and ip_part != '127.0.0.1':
            loopback_ips.append(ip_part)

result = {
    'arp': arp_entries,
    'mac': mac_entries,
    'vtep': vtep_entries,
    'bonds': bond_members,
    'routes': route_entries,
    'loopbacks': loopback_ips,
    'vrf_loopbacks': vrf_loopbacks,
    'addresses': addresses,
    'lldp': [],  # Skip LLDP for now to keep it simple
    '_collection': {
        'status': 'current',
        'checked_at': datetime.now().astimezone().isoformat(),
        'last_success': datetime.now().astimezone().isoformat(),
        'error': None,
        'address': address,
    },
}

with open(output_file, 'w', encoding='utf-8') as f:
    json.dump(result, f)
PYEOF

    then
        rm -f "$output_file"
        write_collection_status "$hostname" "invalid" "parse_failed"
        return 13
    fi

    # Keep raw sections until BMC's independent source merge below.  The
    # enclosing private staging directory is removed by the EXIT trap.
    write_collection_status "$hostname" "current" ""
    return 0
}

prepare_publish_tree() {
    local staged_file output_parent output_name

    output_parent=$(dirname -- "$OUTPUT_DIR") || return 1
    output_name=$(basename -- "$OUTPUT_DIR") || return 1
    PUBLISH_DIR=$(mktemp -d "$output_parent/.${output_name}.publish.XXXXXXXXXX") || return 1

    # Preserve non-managed files, but rebuild the complete managed JSON set.
    # Publication never mutates the active tree while files are being copied.
    if [[ -d "$OUTPUT_DIR" ]] && ! cp -a "$OUTPUT_DIR/." "$PUBLISH_DIR/"; then
        return 1
    fi
    rm -f -- "$PUBLISH_DIR"/*.json || return 1

    for staged_file in "$STAGING_DIR/data"/*.json; do
        [[ -f "$staged_file" ]] || continue
        if ! cp "$staged_file" "$PUBLISH_DIR/$(basename -- "$staged_file")"; then
            return 1
        fi
    done
    if ! cp "$STAGING_DIR/summary.json" "$PUBLISH_DIR/summary.json" ||
       ! chmod 775 "$PUBLISH_DIR" ||
       ! chmod 664 "$PUBLISH_DIR"/*.json; then
        return 1
    fi
}

exchange_publish_tree() {
    # Linux renameat2(RENAME_EXCHANGE) and macOS renamex_np(RENAME_SWAP) swap
    # two same-filesystem directory names atomically. Return 2 when the host
    # lacks either primitive so the guarded rollback fallback can be used.
    # EXDEV counts as lacking it: overlayfs refuses to rename a directory of
    # a lower layer, which is what the active tree is in a container that has
    # no volume on monitor-results. mv copies such a directory instead.
    python3 - "$OUTPUT_DIR" "$PUBLISH_DIR" <<'PYEOF'
import ctypes
import errno
import os
import sys

active, candidate = map(os.fsencode, sys.argv[1:3])
libc = ctypes.CDLL(None, use_errno=True)

if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
    rename_swap = 0x00000002
    fn = libc.renamex_np
    fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    result = fn(active, candidate, rename_swap)
elif hasattr(libc, "renameat2"):
    at_fdcwd = -100
    rename_exchange = 0x2
    fn = libc.renameat2
    fn.argtypes = [
        ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
        ctypes.c_uint,
    ]
    fn.restype = ctypes.c_int
    result = fn(at_fdcwd, active, at_fdcwd, candidate, rename_exchange)
else:
    sys.exit(2)

if result == 0:
    sys.exit(0)
error = ctypes.get_errno()
if error in {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EXDEV}:
    sys.exit(2)
raise OSError(error, os.strerror(error))
PYEOF
}

publish_complete_tree() {
    local exchange_status rollback_dir old_hup old_int old_term

    restore_signal_traps() {
        if [[ -n "$old_hup" ]]; then eval "$old_hup"; else trap - HUP; fi
        if [[ -n "$old_int" ]]; then eval "$old_int"; else trap - INT; fi
        if [[ -n "$old_term" ]]; then eval "$old_term"; else trap - TERM; fi
    }

    if [[ ! -d "$OUTPUT_DIR" ]]; then
        if mv "$PUBLISH_DIR" "$OUTPUT_DIR"; then
            PUBLISH_DIR=""
            return 0
        fi
        return 1
    fi

    if exchange_publish_tree; then
        # After the exchange this path contains the previous complete tree.
        if ! rm -rf -- "$PUBLISH_DIR"; then
            echo "Warning: old fabric cache cleanup failed at $PUBLISH_DIR" >&2
        fi
        PUBLISH_DIR=""
        return 0
    else
        exchange_status=$?
    fi
    [[ $exchange_status -eq 2 ]] || return 1

    # Portable fallback. Mask termination during the short two-rename commit,
    # and restore the previous tree if the second rename cannot complete.
    rollback_dir=$(mktemp -d "$(dirname -- "$OUTPUT_DIR")/.fabric-rollback.XXXXXXXXXX") || return 1
    rmdir "$rollback_dir" || return 1
    old_hup=$(trap -p HUP)
    old_int=$(trap -p INT)
    old_term=$(trap -p TERM)
    trap '' HUP INT TERM
    if ! mv "$OUTPUT_DIR" "$rollback_dir"; then
        restore_signal_traps
        return 1
    fi
    if mv "$PUBLISH_DIR" "$OUTPUT_DIR"; then
        PUBLISH_DIR=""
        if ! rm -rf -- "$rollback_dir"; then
            echo "Warning: old fabric cache cleanup failed at $rollback_dir" >&2
        fi
        exchange_status=0
    else
        exchange_status=1
        if ! mv "$rollback_dir" "$OUTPUT_DIR"; then
            echo "CRITICAL: fabric cache rollback is retained at $rollback_dir" >&2
        fi
    fi
    restore_signal_traps
    return "$exchange_status"
}

prepare_last_known_snapshot() {
    local hostname="$1" reason="$2" address="$3"
    local existing_file="$OUTPUT_DIR/${hostname}.json"
    local staged_file="$STAGING_DIR/data/${hostname}.json"

    if python3 - "$existing_file" "$staged_file" "$reason" "$address" <<'PYEOF'
import json
import os
import sys
from datetime import datetime

source, destination, reason, address = sys.argv[1:5]
try:
    with open(source, 'r', encoding='utf-8') as fh:
        data = json.load(fh)
except FileNotFoundError:
    sys.exit(10)
except ValueError:
    sys.exit(11)
if not isinstance(data, dict):
    sys.exit(11)

collection = data.get('_collection')
if not isinstance(collection, dict):
    collection = {}
if collection.get('address') and collection['address'] != address:
    # A reused hostname is insufficient evidence of device identity.
    sys.exit(12)
if collection.get('status') == 'unavailable' and not any(
        key in data for key in ('arp', 'mac', 'routes')):
    sys.exit(11)  # BMC-only cache has no last-known-good fabric snapshot
last_success = collection.get('last_success') or collection.get('checked_at')
if not last_success:
    last_success = datetime.fromtimestamp(os.path.getmtime(source)).astimezone().isoformat()
collection.update({
    'status': 'stale',
    'checked_at': datetime.now().astimezone().isoformat(),
    'last_success': last_success,
    'error': reason,
})
data['_collection'] = collection
with open(destination, 'w', encoding='utf-8') as fh:
    json.dump(data, fh)
PYEOF
    then
        write_collection_status "$hostname" "stale" "$reason"
    else
        # A missing or malformed cache can be replaced. On I/O or staging
        # failures no device may lose its previous good network tables.
        case "$?" in
            10) ;;
            11) reason="${reason};invalid_lkg" ;;
            12) reason="${reason};management_address_changed" ;;
            *) return 1 ;;
        esac
        rm -f "$staged_file"
        write_collection_status "$hostname" "unavailable" "$reason"
    fi
}

build_summary() {
    python3 - "$STAGING_DIR/inventory.tsv" "$STAGING_DIR/status" \
        "$STAGING_DIR/data" "$device_count" "$STAGING_DIR/summary.json" <<'PYEOF'
import json
import os
import sys
from datetime import datetime

inventory_file, status_dir, staged_dir, expected_count, summary_file = sys.argv[1:6]
summary = {
    'timestamp': datetime.now().astimezone().isoformat(),
    'complete': True,
    'status_counts': {'current': 0, 'stale': 0, 'unavailable': 0},
    'devices': [],
}
# vtep_count of a switch is its forwarding entries with a remote VTEP
remote_vteps = set()

with open(inventory_file, 'r', encoding='utf-8') as inventory:
    for line in inventory:
        address, username, hostname = line.rstrip('\n').split('\t', 2)
        status_path = os.path.join(status_dir, hostname + '.status')
        with open(status_path, 'r', encoding='utf-8') as status_file:
            status, reason = (status_file.readline().rstrip('\n').split('\t', 1) + [''])[:2]

        if status not in {'current', 'stale', 'unavailable'}:
            status = 'unavailable'
        summary['status_counts'][status] += 1
        if status != 'current':
            summary['complete'] = False

        # Publish only counts derived from the exact candidate being
        # activated. A read failure must leave the preceding tree intact.
        candidate = os.path.join(staged_dir, hostname + '.json')
        with open(candidate, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        collection = data.get('_collection', {})
        if collection.get('status') != status:
            raise ValueError(f'Inconsistent staging status for {hostname}')
        summary['devices'].append({
            'hostname': hostname,
            'address': address,
            'status': status,
            'collection_error': reason or collection.get('error'),
            'last_success': collection.get('last_success'),
            'arp_count': len(data.get('arp', [])),
            'mac_count': len(data.get('mac', [])),
            'vtep_count': len(data.get('vtep', [])),
            'lldp_count': len(data.get('lldp', [])),
        })
        remote_vteps.update(row['remote_vtep'] for row in data.get('vtep', []) if row.get('remote_vtep'))
summary['remote_vteps'] = len(remote_vteps)

# The dispatcher traverses the validated inventory directly; the summary
# reader uses a separate staging file. Verify both observations agree.
names = {row['hostname'] for row in summary['devices']}
dispatched = {name[:-7] for name in os.listdir(status_dir) if name.endswith('.status')}
if len(names) != int(expected_count) or len(summary['devices']) != len(names) or names != dispatched:
    raise ValueError('Incomplete fabric scan inventory')

with open(summary_file, 'w', encoding='utf-8') as fh:
    json.dump(summary, fh, indent=2)
PYEOF
}

# Main execution. Inventory must parse completely before the existing cache is
# inspected, pruned, or published.
echo "Fabric Scan - Collecting network tables"
echo "========================================"

scan_started=$(date +%s)
source "$SCRIPT_DIR/load_devices.sh"
if ! load_devices "$SCRIPT_DIR/parse_devices.py" -f "$DEVICES_FILE"; then
    echo "Invalid device inventory; existing fabric cache was preserved." >&2
    exit 1
fi

declare -A expected_hosts=()
for ip in "${!devices[@]}"; do
    IFS=' ' read -r username hostname <<< "${devices[$ip]}"
    if [[ "$hostname" == "summary" ]]; then
        echo "Reserved hostname in device inventory: $hostname" >&2
        exit 1
    fi
    if [[ -n "${expected_hosts[$hostname]+present}" ]]; then
        echo "Duplicate hostname in device inventory: $hostname" >&2
        exit 1
    fi
    expected_hosts["$hostname"]="$ip"
done

STAGING_DIR=$(mktemp -d "${TMPDIR:-/tmp}/nfa-fabric-scan.XXXXXX") || exit 1
mkdir -p "$STAGING_DIR/raw" "$STAGING_DIR/data" "$STAGING_DIR/status" || exit 1
for ip in "${!devices[@]}"; do
    IFS=' ' read -r username hostname <<< "${devices[$ip]}"
    if ! printf '%s\t%s\t%s\n' "$ip" "$username" "$hostname" >> "$STAGING_DIR/inventory.tsv"; then
        echo "Could not stage inventory for $hostname. Previous fabric cache preserved." >&2
        exit 1
    fi
done
mkdir -p "$OUTPUT_DIR" || exit 1

device_count=${#devices[@]}
echo "Devices: $device_count"
echo "Collecting..."

declare -a scan_failures=()
active_jobs=0

# Free a dispatch slot as soon as ANY collector exits instead of waiting for
# jobs in launch order: FIFO waits let a single slow or timing-out device
# block the launch pipeline behind it (head-of-line blocking). Failures are
# read back from the per-host status files after the fan-out, so per-pid exit
# statuses are not needed for slot management.
scan_supports_wait_n=true
if ! ( : & wait -n ) 2>/dev/null; then
    scan_supports_wait_n=false
fi

run_scan_job() {
    if collect_device_data "$1" "$2" "$3"; then
        printf '.'
    else
        printf 'x'
    fi
}

for ip in "${!devices[@]}"; do
    IFS=' ' read -r username hostname <<< "${devices[$ip]}"
    run_scan_job "$ip" "$hostname" "$username" 8>&- 9>&- &
    ((active_jobs++))
    if (( active_jobs >= MAX_PARALLEL )); then
        if [[ "$scan_supports_wait_n" == "true" ]]; then
            wait -n 2>/dev/null || true
            ((active_jobs--)) || true
        else
            # Bash without wait -n: drain the whole batch before refilling.
            wait || true
            active_jobs=0
        fi
    fi
done
wait || true
echo ""

# Convert failed device snapshots into explicitly stale LKG copies. A host
# without a valid prior snapshot is listed as unavailable in summary.json.
for ip in "${!devices[@]}"; do
    IFS=' ' read -r username hostname <<< "${devices[$ip]}"
    status_file="$STAGING_DIR/status/${hostname}.status"
    if [[ ! -f "$status_file" ]]; then
        write_collection_status "$hostname" "unavailable" "missing_child_status"
    fi
    IFS=$'\t' read -r collection_status collection_reason < "$status_file"
    if [[ "$collection_status" != "current" ]]; then
        scan_failures+=("${hostname}:${collection_status}")
        if ! prepare_last_known_snapshot "$hostname" "${collection_reason:-collection_failed}" "$ip"; then
            echo "Could not stage cached tables for $hostname. Previous fabric cache preserved." >&2
            exit 1
        fi
    fi
done

if ! MONITOR_DATA_MAX_AGE_MINUTES="${MONITOR_DATA_MAX_AGE_MINUTES:-30}" \
    python3 "$SCRIPT_DIR/bmc_collection.py" "$STAGING_DIR/inventory.tsv" \
    "$STAGING_DIR/raw" "$STAGING_DIR/data" "$OUTPUT_DIR" \
    "$NFA_DIR/bmc.yaml" "$NFA_DIR/lldp-results/lldp_neighbors.json"; then
    echo "Could not merge BMC observations; existing fabric cache was preserved." >&2
    exit 1
fi

if ! build_summary; then
    echo "Could not build fabric scan summary; existing cache was preserved." >&2
    exit 1
fi

# A valid inventory is authoritative. Count retired artifacts for the status
# message; the complete candidate tree omits them and is activated as one unit.
retired_count=0
for cached_file in "$OUTPUT_DIR"/*.json; do
    [[ -f "$cached_file" ]] || continue
    cached_host=$(basename "$cached_file" .json)
    [[ "$cached_host" == "summary" ]] && continue
    if [[ -z "${expected_hosts[$cached_host]+present}" ]]; then
        ((retired_count++))
    fi
done

if ! prepare_publish_tree || ! publish_complete_tree; then
    echo "Fabric cache publication failed; the previous complete tree was preserved." >&2
    exit 1
fi

# Gate reference for the scheduled one-minute cron: only a published scan
# counts as a completion. A device list saved while it ran was not read by it:
# such a scan counts from before its start, so the list is newer for the gate.
scan_counts_from=$(date +%s)
devices_saved=$(date -r "$DEVICES_FILE" +%s 2>/dev/null || echo 0)
if (( devices_saved >= scan_started && devices_saved <= scan_counts_from )); then
    scan_counts_from=$((scan_started - 1))
fi
echo "$scan_counts_from" > "$LAST_SUCCESS_FILE" 2>/dev/null || true

[[ $retired_count -gt 0 ]] && echo "Removed $retired_count retired fabric cache files"
python3 - "$STAGING_DIR/summary.json" "$OUTPUT_DIR" <<'PYEOF'
import json
import sys
with open(sys.argv[1], 'r', encoding='utf-8') as fh:
    summary = json.load(fh)
counts = summary['status_counts']
print(
    f"Scan complete: {len(summary['devices'])} devices "
    f"({counts['current']} current, {counts['stale']} stale, "
    f"{counts['unavailable']} unavailable)"
)
print(f"Results: {sys.argv[2]}/")
PYEOF

if [[ ${#scan_failures[@]} -gt 0 ]]; then
    printf 'Fabric scan completed with partial coverage: %d device collections unavailable or stale\n' \
        "${#scan_failures[@]}" >&2
fi
exit 0
