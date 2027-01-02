#!/usr/bin/python3
"""
lldp-validate.py - LLDP Validation for NFA
==========================================

PURPOSE:
    Validates LLDP data and generates a report.
    Maintains backward compatibility with existing scripts.

Copyright (c) 2024 LLDPq Project
Licensed under MIT License - see LICENSE file for details
"""
import functools
import json
import os
import pwd
import re
import secrets
import stat
import shutil
import subprocess
import sys
import tempfile
import time
import yaml
from datetime import datetime

try:
    from topology_edges import (
        DeviceNameResolver,
        collection_resolver,
        BMC_NAME,
        data_neighbors,
        observation_resolver,
        parse_endpoint_hosts,
        LLDPNeighbor,
        TopologyEdge,
        cannot_be_compared,
        disputed_ports,
        is_eth0,
        iter_lldp_neighbors,
        learn_cards,
        read_cards,
        parse_idle_ports,
        parse_shut_ports,
        managed_addresses,
        parse_topology_file,
        port_key,
    )
    import not_as_configured
except ImportError:  # Source-tree imports used by unit tests.
    from nfa.topology_edges import (
        DeviceNameResolver,
        collection_resolver,
        BMC_NAME,
        data_neighbors,
        observation_resolver,
        parse_endpoint_hosts,
        LLDPNeighbor,
        TopologyEdge,
        cannot_be_compared,
        disputed_ports,
        is_eth0,
        iter_lldp_neighbors,
        learn_cards,
        read_cards,
        parse_idle_ports,
        parse_shut_ports,
        managed_addresses,
        parse_topology_file,
        port_key,
    )
    from nfa import not_as_configured


def web_topology_directory():
    """Resolve the directory the legacy topology publication writes into.

    Mirrors the generator's own WEB_ROOT resolution so the privilege probe below
    tests the directory that will actually be written.
    """
    web_root = os.environ.get("WEB_ROOT")
    if not web_root:
        try:
            with open("/etc/nfa.conf", "r", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("WEB_ROOT="):
                        web_root = re.split(r"\s#", line.split("=", 1)[1])[0].strip().strip('"').strip("'")
                        break
        except OSError:
            web_root = None
    return os.path.join(web_root or "/var/www/html", "topology")


def local_publication_command(directory):
    """Decide once whether the legacy topology publication has to escalate.

    Any escalation is non-interactive: this runs from cron too, where a bare
    sudo has no tty and fails immediately rather than prompting.
    """
    if os.access(directory, os.W_OK):
        return []
    probe = subprocess.run(
        ["sudo", "-n", "true"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if probe.returncode == 0:
        return ["sudo", "-n"]
    try:
        account = pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        account = f"uid {os.geteuid()}"
    raise RuntimeError(
        f"{directory} is not writable by {account} and passwordless sudo "
        "is unavailable"
    )


def load_topology_config(config_path="topology_config.yaml"):
    """Load topology configuration to determine which script to use"""
    if os.path.exists(config_path):
        try:
            with open(config_path, 'r') as f:
                config = yaml.safe_load(f)
                return config.get('topology', 'minimal')  # Default to minimal
        except Exception as e:
            print(f"Warning: Could not read topology config: {e}")
            return 'minimal'
    else:
        print("Warning: topology_config.yaml not found, using minimal topology")
        return 'minimal'

def get_topology_script_name(config_path="topology_config.yaml"):
    """Determine which topology script to use based on config"""
    topology_type = load_topology_config(config_path)

    if topology_type == 'full':
        script_name = "generate_topology_full.py"
        print("Using full topology generation")
    else:
        script_name = "generate_topology.py"
        print("Using minimal topology generation")

    return script_name


def snapshot_topology(source_path, destination_directory):
    """Take one immutable run-local topology snapshot for report and graph output."""
    descriptor, snapshot_path = tempfile.mkstemp(
        prefix='.topology.snapshot.', suffix='.dot', dir=destination_directory
    )
    try:
        with os.fdopen(descriptor, 'wb') as target, open(source_path, 'rb') as source:
            shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())
        return snapshot_path
    except Exception:
        try:
            os.unlink(snapshot_path)
        except FileNotFoundError:
            pass
        raise

def _parse_port_metric_section(content, marker):
    """Parse ``<port> <positive-int>`` lines from the last marker block.

    PORT_SPEED / PORT_MTU sections share this shape; devices that predate a
    marker simply produce an empty map, so consumers must treat the metric as
    best-effort.
    """
    values = {}
    matches = re.findall(
        rf'==={marker}_START===(.*?)==={marker}_END===', content, re.DOTALL)
    if matches:
        for line in matches[-1].strip().split('\n'):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    value = int(parts[-1])
                except ValueError:
                    continue
                if value > 0:
                    values[parts[0]] = value
    return values


_PORT_LINK_TOKEN_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')


def _parse_port_link_section(content):
    """Parse ``<port> fec=<token> autoneg=<token>`` lines from PORT_LINK.

    The section only exists on collectors that ship the ethtool query, and
    only carrier-up ports report; consumers must treat both attributes as
    best-effort.  Values are single collector-sanitized tokens; anything
    else (untrusted device output) is dropped.
    """
    values = {}
    matches = re.findall(
        r'===PORT_LINK_START===(.*?)===PORT_LINK_END===', content, re.DOTALL)
    if matches:
        for line in matches[-1].strip().split('\n'):
            parts = line.split()
            if len(parts) < 2:
                continue
            attrs = {}
            for token in parts[1:]:
                key, sep, value = token.partition('=')
                if (sep and key in ('fec', 'autoneg')
                        and _PORT_LINK_TOKEN_RE.fullmatch(value)
                        and value.lower() != 'unknown'):
                    attrs[key] = value
            if attrs:
                values[parts[0]] = attrs
    return values


@functools.lru_cache(maxsize=1024)      # the ports of a fabric have the same few lists
def _vlan_numbers(text):
    """The numbers of "10 20-29", also with commas."""
    numbers = set()
    for part in re.split(r'[\s,]+', text):
        ends = [int(end) for end in part.split('-') if end.isdigit()]
        if ends and 0 < ends[0] <= ends[-1] < 4096:
            numbers.update(range(ends[0], ends[-1] + 1))
    return frozenset(numbers)


def _vlan_ranges(numbers):
    """The way back: "10,20-29"."""
    ranges = []
    for number in sorted(numbers):
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    return ','.join(f'{first}-{last}' if last > first else str(first) for first, last in ranges)


def _configured_vlans(port, bridge):
    """What ifupdown2 gives a port with the lines *port* in a bridge with the lines *bridge*."""
    if 'bridge-vlan-vni-map' in port:
        return _vlan_numbers(' '.join(pair.partition('=')[0] for pair in port['bridge-vlan-vni-map'].split()))
    if 'bridge-access' in port:
        return _vlan_numbers(port['bridge-access'])
    vlans = _vlan_numbers(port.get('bridge-vids', bridge.get('bridge-vids', '')))
    return vlans if port.get('bridge-allow-untagged') == 'no' else vlans | _vlan_numbers(port.get('bridge-pvid', bridge.get('bridge-pvid', '1')))


def _parse_interfaces_file(content):
    """({port: the MTU that the file of the switch gives it}, [the VRFs in it]), None for each without a reading of that file.

    The collected configuration is up to twelve hours old: after a planned change each port had
    "another MTU than configured" until the next one, and a VRF that was deleted had "disappeared".
    """
    blocks = re.findall(r'===BRIDGE_VLANS_START===\n(.*?)---\n', content, re.DOTALL)
    if not blocks or not re.search(r'(?m)^\s*iface\s', blocks[-1]) or re.search(r'(?m)^\s*%', blocks[-1]):
        return None, None
    found, vrfs, port = {}, set(), ''
    for line in blocks[-1].splitlines():
        word, value = (line.split(None, 1) + ['', ''])[:2]
        if word == 'iface':
            port = (value.split() or [''])[0]
        elif word == 'mtu' and value.strip().isdigit():
            found.setdefault(port, int(value))
        elif word == 'vrf-table':
            vrfs.add(port)
    return found, sorted(vrfs)


def _parse_bridge_vlans(content):
    """The ports of the VLAN-aware bridges that are up, and which of them lack a VLAN of their configuration.

    ``{"ports": [port], "checked": [port], "missing": {port: {"missing", "configured", "running"}}}``,
    or None without a reading of both sides. "ports" has those without a link as well; it is not
    there when a bridge names its ports by a glob. A host that is configured into a VLAN reaches
    nobody when the bridge does not have it on that port, and the link is up all the same.
    A port is judged by lines of its own only: what a template, a range or a glob of a
    file that somebody writes by hand makes of it does not stand there.
    """
    blocks = re.findall(r'===BRIDGE_VLANS_START===\n(.*?)===BRIDGE_VLANS_END===', content, re.DOTALL)
    parts = blocks[-1].split('---\n') if blocks else ()
    if len(parts) != 3:
        return None
    try:
        running = {row['ifname']: {number for vlan in row['vlans'] for number in range(vlan['vlan'], vlan.get('vlanEnd', vlan['vlan']) + 1)}
                   for row in json.loads(parts[2])}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    stanzas, stanza = {}, {}
    for line in parts[0].splitlines():
        word, value = (line.split(None, 1) + [''])[:2]
        if word.startswith('%'):
            return None
        word = word.replace('_', '-')       # ifupdown2 reads bridge_access as well
        if word == 'iface':
            stanza = {}
            stanzas.setdefault((value.split() or [''])[0], []).append(stanza)
        elif word in ('bridge-ports', 'bridge-vlan-vni-map'):
            stanza[word] = f"{stanza.get(word, '')} {value}"
        else:
            # Of several lines ifupdown2 takes the first
            stanza.setdefault('bridge-vids' if word == 'bridge-trunk' else word, value.strip())
    states = dict(line.split('/operstate:', 1) for line in parts[1].splitlines() if '/operstate:' in line)
    ports, checked, missing = [], [], {}
    for bridge in (stanza for found in stanzas.values() for stanza in found):
        if bridge.get('bridge-vlan-aware') != 'yes':
            continue
        for port in bridge.get('bridge-ports', '').split():
            ports.append(port)
            # A VXLAN device has no carrier to tell of: "unknown"
            if states.get(port) not in ('up', 'unknown') or port not in stanzas:
                continue
            # With 802.1X hostapd writes a second one, with the VLAN of the RADIUS server
            own = [stanza for stanza in stanzas[port] if stanza] or [{}]
            configured = min((_configured_vlans(stanza, bridge) for stanza in own), key=lambda vlans: len(vlans - running.get(port, set())))
            checked.append(port)
            lacking = configured - running.get(port, set())
            if lacking:
                missing[port] = {'missing': _vlan_ranges(lacking), 'configured': _vlan_ranges(configured),
                                 'running': _vlan_ranges(running.get(port, ()))}
    named = {} if {'glob', 'regex'} & {*ports} else {'ports': sorted(ports, key=port_key)}
    return {**named, 'checked': sorted(checked, key=port_key), 'missing': missing}


def _parse_maintenance(content, answered):
    """{unit: since when} of the maintenance units that are on, by the clock of this server; None for a switch that has no such file."""
    blocks = re.findall(r'===MAINTENANCE_START===\n(.*?)===MAINTENANCE_END===', content, re.DOTALL)
    clocks, _, units = (blocks[-1] if blocks else '').partition('\n')
    try:
        now, written = map(int, clocks.split())
        return {unit['name']: int(answered) - max(now - written, 0)
                for unit in json.loads(units)['maintenance_units'] if unit['mode'] == 'enabled'}
    except (ValueError, KeyError, TypeError):
        return None


def get_own_checks(lldp_dir):
    """What the devices say of themselves, for write_neighbors_sidecar(): {name of the check: {device: its answer}}."""
    vlans, maintenance, state, mtus, vrfs, passwords = {}, {}, {}, {}, {}, {}
    for filename in os.listdir(lldp_dir):
        if filename.endswith('_lldp_result.ini'):
            with open(os.path.join(lldp_dir, filename), encoding='utf-8', errors='replace') as handle:
                content, answered = handle.read(), os.fstat(handle.fileno()).st_mtime
            device = filename[:-len('_lldp_result.ini')]
            vlans[device], maintenance[device] = _parse_bridge_vlans(content), _parse_maintenance(content, answered)
            state[device], passwords[device] = not_as_configured.parse(content, answered), not_as_configured.factory_password(content)
            mtus[device], vrfs[device] = _parse_interfaces_file(content)
    return {name: {device: answer for device, answer in found.items() if answer is not None}
            for name, found in (('bridge_vlans', vlans), ('maintenance', maintenance), ('own_state', state), ('file_mtus', mtus), ('file_vrfs', vrfs),
                                ('factory_passwords', passwords))}


def parse_lldp_output(filename, known_device_names=(), *, resolver=None, cards=None):
    neighbors = []
    port_status = {}

    resolver = resolver or DeviceNameResolver(known_device_names)
    with open(filename, 'r', encoding='utf-8', errors='replace') as file:
        content = file.read()

        # The topology view and wiring validator share this exact TLV parser and
        # hostname/interface normalization contract.
        for neighbor in iter_lldp_neighbors(
                content, resolver=resolver, cards=cards,
                owner=os.path.basename(filename).removesuffix('_lldp_result.ini')):
            neighbors.append({
                'interface': neighbor.local_port,
                'sys_name': neighbor.device or 'Unknown',
                'port_id': neighbor.remote_port or 'Unknown',
                **({'mac': neighbor.mac} if neighbor.mac else {}),
                **({'said': neighbor.said} if BMC_NAME.search(neighbor.said) else {}),
            })
        port_status_matches = re.findall(r'===PORT_STATUS_START===(.*?)===PORT_STATUS_END===', content, re.DOTALL)
        if port_status_matches:
            port_status_section = port_status_matches[-1]
            port_status_lines = port_status_section.strip().split('\n')
            for line in port_status_lines:
                line = line.strip()
                if line:
                    parts = line.split()
                    if len(parts) >= 2:
                        port_name = parts[0]
                        status = parts[-1].upper()
                        # Device output is untrusted; anything outside the
                        # report contract would break the strict aggregate
                        # parser in the browser for every user.
                        if status not in ('UP', 'DOWN', 'UNKNOWN', 'N/A'):
                            status = 'UNKNOWN'
                        port_status[port_name] = status

        port_speed = _parse_port_metric_section(content, 'PORT_SPEED')
        port_mtu = _parse_port_metric_section(content, 'PORT_MTU')
        port_link = _parse_port_link_section(content)
        port_shut = parse_shut_ports(content)
        closed, never_up = ({port for port in ports if port_status.get(port) == 'DOWN'} for ports in parse_idle_ports(content))
        port_attrs = {}
        for port_name in set(port_speed) | set(port_mtu) | set(port_link) | (set(port_shut) & set(port_status)) | closed | never_up:
            attrs = {}
            if port_name in port_speed:
                attrs['speed'] = port_speed[port_name]
            if port_name in port_mtu:
                attrs['mtu'] = port_mtu[port_name]
            attrs.update(port_link.get(port_name, {}))
            if port_name in port_shut:
                attrs['shut_by'] = port_shut[port_name]
            if port_name in closed:
                attrs['admin_down'] = True
            if port_name in never_up:
                attrs['never_up'] = True
            port_attrs[port_name] = attrs

    return neighbors, port_status, port_attrs

def get_device_neighbors(lldp_dir, known_device_names=(), *, resolver=None, cards=None):
    device_neighbors = {}
    device_port_status = {}
    device_port_attrs = {}
    files_in_order = sorted(os.listdir(lldp_dir))
    for filename in files_in_order:
        if filename.endswith("_lldp_result.ini"):
            device_name = filename.replace("_lldp_result.ini", "")
            filepath = os.path.join(lldp_dir, filename)
            neighbors, port_status, port_attrs = parse_lldp_output(
                filepath, known_device_names, resolver=resolver, cards=cards)
            device_neighbors[device_name] = neighbors
            device_port_status[device_name] = port_status
            device_port_attrs[device_name] = port_attrs
    return device_neighbors, device_port_status, device_port_attrs, files_in_order

def _neighbor_sort_key(neighbor, resolver):
    return (
        resolver.key(neighbor.device),
        port_key(neighbor.remote_port),
        neighbor.device or '',
        neighbor.remote_port or '',
    )


def _group_neighbors(neighbors, resolver, planned=None, devices=()):
    grouped = {}
    seen = set()
    heard = [LLDPNeighbor(
        local_port=str(raw.get('interface') or '').strip(', '),
        device=resolver.canonical(
            str(raw.get('sys_name') or 'Unknown').strip()
        ),
        remote_port=str(raw.get('port_id') or 'Unknown').strip(),
        said=str(raw.get('said') or ''),
    ) for raw in neighbors]
    for neighbor in data_neighbors(heard, planned or {}, devices, resolver):
        if not neighbor.local_port:
            continue
        identity = (
            neighbor.local_port,
            resolver.key(neighbor.device),
            port_key(neighbor.remote_port),
        )
        if identity in seen:
            continue
        seen.add(identity)
        grouped.setdefault(neighbor.local_port, []).append(neighbor)
    for candidates in grouped.values():
        candidates.sort(key=lambda item: _neighbor_sort_key(item, resolver))
    return grouped


def write_neighbors_sidecar(destination_path, device_neighbors, resolver, created_at,
                            device_port_status=None, device_port_attrs=None, *, scan_id=None, bridge_vlans=None, maintenance=None, own_state=None,
                            file_mtus=None, file_vrfs=None, cards=None, factory_passwords=None):
    """Serialize every observed LLDP neighbor for display enrichment.

    The wiring aggregate intentionally omits ports whose neighbor is an
    unmanaged endpoint host, so analysis pages (BER neighbor columns) consume
    this sidecar instead.  Best-effort artifact: it is not part of the
    rollback-capable wiring report transaction.

    The additive top-level ``ports`` map carries per-port oper/speed/mtu
    (plus best-effort fec/autoneg from carrier-up ethtool queries, why the
    switch itself holds a port down, and of a port without a link whether somebody
    has shut it and whether it had one since the switch started) for every
    collected physical port (link-consistency analysis needs attributes for
    both ends of a link, including ports without a chosen neighbor).
    ``bridge_vlans`` names the ports of each bridge that were compared with
    their configuration, and the VLANs that are missing on them, and
    ``maintenance`` the switches that can be put into maintenance mode, with
    the units that are in it and since when. ``own_state`` has what each
    switch does otherwise than its own files say, ``file_mtus`` the MTU that
    its file gives a port, ``file_vrfs`` the VRFs in it, and ``cards`` what learn_cards() keeps for the next scan.
    Existing ``neighbors`` consumers are unaffected.
    """
    neighbors = {}
    ambiguous = {}
    incomplete = {}
    # The port map uses collection filenames. Keep neighbor references in
    # that same namespace even if a plan abbreviates the managed hostname.
    collected = {resolver.key(name): name for name in device_neighbors}
    for device in sorted(device_neighbors, key=str.casefold):
        grouped = _group_neighbors(device_neighbors[device], resolver)
        ports = {}
        for local_port in sorted(grouped, key=port_key):
            candidates = grouped[local_port]
            if len(candidates) > 1:
                # Preserve all distinct observations for diagnostics, without
                # assigning one of them to legacy single-neighbor consumers.
                ambiguous.setdefault(device, {})[local_port] = [
                    {'device': peer.device, 'port': peer.remote_port} for peer in candidates
                ]
                continue
            chosen, = candidates
            peer = {
                'device': collected.get(resolver.key(chosen.device), chosen.device),
                'port': chosen.remote_port,
            }
            # A partly decoded advertisement is not silence. Preserve it
            # separately so it can disprove a one-way cable without becoming
            # a usable neighbor for consumers of the legacy map.
            if 'Unknown' in peer.values():
                incomplete.setdefault(device, {})[local_port] = peer
            else:
                ports[local_port] = peer
        if ports:
            neighbors[device] = ports
    device_port_status = device_port_status or {}
    device_port_attrs = device_port_attrs or {}
    port_details = {}
    for device in sorted(set(device_port_status) | set(device_port_attrs),
                         key=str.casefold):
        status_map = device_port_status.get(device) or {}
        attrs_map = device_port_attrs.get(device) or {}
        ports = {}
        for local_port in sorted(set(status_map) | set(attrs_map), key=port_key):
            entry = {}
            if local_port in status_map:
                entry['oper'] = status_map[local_port]
            for key in ('speed', 'mtu', 'fec', 'autoneg', 'shut_by', 'admin_down', 'never_up'):
                value = (attrs_map.get(local_port) or {}).get(key)
                if value is not None:
                    entry[key] = value
            if entry:
                ports[local_port] = entry
        if ports:
            port_details[device] = ports
    payload = {'version': 1, 'created': created_at, 'neighbors': neighbors,
               'ports': port_details}
    if bridge_vlans:
        payload['bridge_vlans'] = bridge_vlans
    if maintenance:
        payload['maintenance'] = maintenance
    if own_state:
        payload['own_state'] = own_state
    if file_mtus:
        payload['file_mtus'] = file_mtus
    if file_vrfs:
        payload['file_vrfs'] = file_vrfs
    if factory_passwords:
        payload['factory_passwords'] = factory_passwords
    if cards:
        payload['cards'] = cards
    if scan_id:
        payload['scan_id'] = scan_id
    if ambiguous:
        payload['ambiguous_neighbors'] = ambiguous
    if incomplete:
        payload['incomplete_neighbors'] = incomplete
    directory = os.path.dirname(os.path.abspath(destination_path))
    descriptor, temporary_path = tempfile.mkstemp(
        prefix='.lldp_neighbors.json.', dir=directory
    )
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            # Analysis cron jobs and the web service read this without going
            # through the publisher's chmod, so keep the readable floor here.
            os.fchmod(handle.fileno(), 0o644)
            json.dump(payload, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, destination_path)
    except Exception:
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass
        raise


def _candidate_ports(peers, side, limit=16):
    """Keep the seven-column report shape without picking a winning peer."""
    more = [f"+{len(peers) - limit}-more"] if len(peers) > limit else []
    return side + "=" + ",".join([f"{p.device}:{p.remote_port}" for p in peers[:limit]] + more)


def check_connections(
        topology_file_or_edges, device_neighbors, device_port_status,
        managed_devices=None, resolver=None):
    """Compare normalized LLDP observations with one semantic topology.

    Results remain port-oriented for backward compatibility.  A managed device
    with no collection still receives explicit No-Info rows, while
    unmanaged endpoint hosts never get synthetic local rows.
    """
    if isinstance(topology_file_or_edges, (str, os.PathLike)):
        edges = parse_topology_file(os.fspath(topology_file_or_edges),
                                    managed=managed_devices or device_neighbors)
    else:
        edges = list(topology_file_or_edges)
        if any(not isinstance(edge, TopologyEdge) for edge in edges):
            raise TypeError('topology edges must be TopologyEdge instances')

    if managed_devices is None:
        managed_devices = list(device_neighbors)
    else:
        managed_devices = list(managed_devices)
    known_names = list(managed_devices) + list(device_neighbors)
    known_names.extend(
        name for edge in edges for name in (edge.left_device, edge.right_device)
    )
    resolver = resolver or observation_resolver(
        known_names, (peer.get('sys_name') for peers in device_neighbors.values()
                      for peer in peers if peer.get('sys_name')), managed=managed_devices)
    managed_device_keys = {
        resolver.key(name) for name in managed_devices
    } - {''}

    collected_by_key = {}
    for collected_name in device_neighbors:
        key = resolver.key(collected_name)
        if key in collected_by_key and collected_by_key[key] != collected_name:
            raise ValueError(
                'Multiple LLDP collection files resolve to the same device: '
                f'{collected_by_key[key]} and {collected_name}'
            )
        collected_by_key[key] = collected_name

    ordered_devices = []
    ordered_keys = set()
    for name in managed_devices:
        key = resolver.key(name)
        if key and key not in ordered_keys:
            ordered_devices.append((resolver.canonical(name), key))
            ordered_keys.add(key)
    # Preserve compatibility for direct callers with collection inputs that are
    # not represented in devices.yaml.
    for name in device_neighbors:
        key = resolver.key(name)
        if key and key not in ordered_keys:
            ordered_devices.append((resolver.canonical(name), key))
            ordered_keys.add(key)

    # Index both ports, including a planned cable between ports on one switch.
    expected_by_device = {}
    for edge in edges:
        a, p, b, q = edge.as_tuple()
        expected_by_device.setdefault(resolver.key(a), []).append((p, b, q))
        expected_by_device.setdefault(resolver.key(b), []).append((q, a, p))
    grouped = {key: _group_neighbors(
        device_neighbors[name], resolver, {port_key(port): {far} for port, _, far in expected_by_device.get(key, ())},
        expected_by_device.keys()) for key, name in collected_by_key.items()}
    advertisements = {
        key: {port: [(peer.device, peer.remote_port) for peer in peers
                     if 'Unknown' not in (peer.device, peer.remote_port)]
              for port, peers in ports.items()}
        for key, ports in grouped.items()
    }
    disputed = disputed_ports(advertisements, resolver)
    # Two servers with one hostname are not collected themselves. Only the
    # switch ports that hear the name can tell which cables to check.
    claimants = {}
    for key, ports in advertisements.items():
        for port, peers in ports.items():
            for name, remote_port in peers:
                target = (resolver.key(name), port_key(remote_port))
                if target in disputed:
                    claimants.setdefault(target, []).append(
                        LLDPNeighbor(remote_port, collected_by_key[key], port))
    for places in claimants.values():
        places.sort(key=lambda item: _neighbor_sort_key(item, resolver))
    results = {}
    for device, device_key in ordered_devices:
        collected_name = collected_by_key.get(device_key)
        collection_available = collected_name is not None
        port_status = device_port_status.get(collected_name, {}) if collected_name else {}
        neighbors_by_port = grouped.get(device_key, {})
        device_results = []
        expected_local_ports = set()

        for expected_interface, expected_neighbor_sys_name, expected_neighbor_port in (
                expected_by_device.get(device_key, ())):
            # Management links are deliberately excluded as a whole, whether
            # present or absent, so row counts cannot change when LLDP appears.
            if is_eth0(expected_interface) or is_eth0(expected_neighbor_port):
                continue
            expected_local_ports.add(expected_interface)
            candidates = neighbors_by_port.get(expected_interface, [])
            interface_port_status = str(
                port_status.get(
                    expected_interface,
                    'N/A',
                )
            ).upper()
            active_neighbor = None
            ambiguity = None
            reason = ''

            if interface_port_status == 'DOWN':
                status = 'Fail'
                reason = 'Local port is down'
            elif not collection_available:
                status = 'No-Info'
                reason = 'Managed device collection unavailable'
            elif not candidates:
                status = 'No-Info'
                reason = 'No LLDP neighbor on expected port'
            elif len(candidates) > 1:
                status = 'Fail'
                reason = 'Ambiguous LLDP neighbors on local port'
                ambiguity = _candidate_ports(candidates, "local")
            else:
                active_neighbor = candidates[0]
                if (resolver.key(active_neighbor.device) == resolver.key(expected_neighbor_sys_name)
                        and port_key(active_neighbor.remote_port) == port_key(expected_neighbor_port)):
                    remote = (resolver.key(active_neighbor.device), port_key(active_neighbor.remote_port))
                    remote_peers = grouped.get(remote[0], {}).get(remote[1], ())
                    if remote in disputed or len(remote_peers) > 1:
                        status = 'Fail'
                        reason = 'Ambiguous LLDP neighbors on remote port'
                        ambiguity = _candidate_ports(
                            remote_peers if len(remote_peers) > 1 else claimants[remote], "remote")
                    else:
                        status = 'Pass'
                        reason = 'Expected LLDP neighbor selected'
                elif cannot_be_compared(*(None if said == 'Unknown' else said for said in (active_neighbor.device, active_neighbor.remote_port)),
                                        expected_neighbor_sys_name, resolver.key(expected_neighbor_sys_name) in managed_device_keys, resolver):
                    status = 'No-Info'
                    reason = 'LLDP neighbor without a name that can be compared'
                else:
                    status = 'Fail'
                    reason = 'LLDP neighbor mismatch'

            device_results.append({
                'Port': expected_interface,
                'interface': expected_interface,
                'Status': status,
                'Exp-Nbr': resolver.canonical(expected_neighbor_sys_name),
                'Exp-Nbr-Port': expected_neighbor_port,
                'Act-Nbr': 'Ambiguous' if ambiguity else (
                    active_neighbor.device if active_neighbor else 'None'),
                'Act-Nbr-Port': ambiguity or (
                    active_neighbor.remote_port if active_neighbor else 'None'),
                'Port-Status': interface_port_status,
                'Reason': reason,
            })

        # An otherwise-unconfigured local port is a wiring warning only when it
        # reaches another managed device.  External endpoints commonly advertise
        # LLDP on server-facing ports without being part of the managed fabric;
        # they must not inflate wiring failures.  Configured topology ports are
        # handled above, so an explicitly modeled endpoint (or a wrong endpoint
        # on a modeled port) still receives the normal exact-match validation.
        for local_port in sorted(neighbors_by_port):
            if local_port in expected_local_ports or is_eth0(local_port):
                continue
            candidates = [
                candidate for candidate in neighbors_by_port[local_port]
                if not is_eth0(candidate.remote_port)
                and resolver.key(candidate.device) in managed_device_keys
            ]
            if not candidates:
                continue
            active_neighbor = candidates[0] if len(candidates) == 1 else None
            device_results.append({
                'Port': local_port,
                'interface': local_port,
                'Status': 'Fail',
                'Exp-Nbr': 'None',
                'Exp-Nbr-Port': 'None',
                'Act-Nbr': active_neighbor.device if active_neighbor else 'Ambiguous',
                'Act-Nbr-Port': active_neighbor.remote_port if active_neighbor else (
                    _candidate_ports(candidates, "local")),
                'Port-Status': str(port_status.get(local_port, 'N/A')).upper(),
                'Reason': (
                    'Ambiguous unexpected LLDP neighbors'
                    if len(candidates) > 1 else 'Unexpected LLDP neighbor'
                ),
            })
        results[device] = device_results
    return results


def write_results_report(output_file, results, created_at, *, scan_id=None):
    """Serialize the backward-compatible aggregate consumed by NFA pages."""
    output_file.write(f"Created on {created_at}\n")
    if scan_id:
        output_file.write(f"# NFA LLDP scan: {scan_id}\n")
    output_file.write("\n")
    for device in sorted(results, key=str.casefold):
        total_length = 96
        device_length = len(device)
        # The strict aggregate parser requires visible '=' delimiters even for
        # the longest hostname accepted by devices.yaml.
        equal_count = max(3, (total_length - device_length - 2) // 2)
        equal_str = "=" * equal_count
        header = f"{equal_str} {device} {equal_str}"
        if len(header) < total_length:
            header += "=" * (total_length - len(header))
        output_file.write(header + "\n\n")
        output_file.write("--------------------------------------------------------------------------------------------------------------------------\n")
        output_file.write(f"{'Port':<10} {'Status':<10} {'Exp-Nbr':<28} {'Exp-Nbr-Port':<16} {'Act-Nbr':<28} {'Act-Nbr-Port':<12} {'Port-Status'}\n")
        output_file.write("--------------------------------------------------------------------------------------------------------------------------\n")
        for res in results[device]:
            output_file.write(f"{res['Port']:<10} {res['Status']:<10} {res['Exp-Nbr']:<28} {res['Exp-Nbr-Port']:<16} {res['Act-Nbr']:<28} {res['Act-Nbr-Port']:<12} {res['Port-Status']}\n")
        output_file.write("\n\n")
    if results and not any(results.values()):
        # Distinguish a complete zero-row run from a truncated publication.
        output_file.write("# NFA LLDP complete: 0 rows\n")

def main():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    lldp_results_folder = os.path.join(script_dir, "lldp-results")
    input_folder = os.environ.get("NFA_LLDP_INPUT_DIR", lldp_results_folder)
    input_folder = os.path.realpath(input_folder)
    if os.path.commonpath((input_folder, os.path.realpath(lldp_results_folder))) != \
            os.path.realpath(lldp_results_folder):
        print("Error validating LLDP data: input directory is outside lldp-results")
        return 1
    topology_file = os.path.join(script_dir, "topology.dot")
    output_file_path = os.path.join(lldp_results_folder, "lldp_results.ini")
    temp_output_path = None
    topology_snapshot_path = None
    previous_output_path = None
    new_output_active = False
    stage_only = os.environ.get("NFA_LLDP_STAGE_ONLY") == "1"

    try:
        # Feed the same run-local inventory to Wiring and the generator.
        # Only validated names and addresses go over the pipe.
        inventory = managed_addresses(os.path.join(script_dir, 'devices.yaml')) or {}
        managed_devices = list(inventory)
        inventory_data = json.dumps(inventory).encode('utf-8')
        topology_snapshot_path = snapshot_topology(topology_file, input_folder)
        topology_edges = parse_topology_file(topology_snapshot_path, managed=managed_devices)
        known_device_names = list(managed_devices)
        known_device_names.extend(
            name for edge in topology_edges
            for name in (edge.left_device, edge.right_device)
        )
        endpoints, _ = parse_endpoint_hosts(os.path.join(script_dir, 'devices.yaml'))
        resolver, _ = collection_resolver(
            input_folder, [*known_device_names, *sorted(endpoints)], managed_devices,
            (edge.as_tuple() for edge in topology_edges))
        cards = read_cards(os.path.join(lldp_results_folder, "lldp_neighbors.json"))
        (device_neighbors, device_port_status, device_port_attrs,
         _files_in_order) = get_device_neighbors(
            input_folder, resolver=resolver, cards=cards
        )
        cards = learn_cards(
            [[peer.get('mac'), *(None if peer[name] == 'Unknown' else peer[name] for name in ('sys_name', 'port_id'))]
             for peers in device_neighbors.values() for peer in peers], cards, time.time())
        results = check_connections(
            topology_edges,
            device_neighbors,
            device_port_status,
            managed_devices=managed_devices,
            resolver=resolver,
        )
        date_str = datetime.now().strftime('%Y-%m-%d %H-%M-%S')
        # Consecutive runs can share a timestamp and identical Wiring rows
        # while port attributes change. Identify the pair independently.
        scan_id = secrets.token_hex(16)
        script_name = get_topology_script_name(
            os.path.join(script_dir, 'topology_config.yaml')
        )
        generate_topology_script = os.path.join(os.path.dirname(__file__), script_name)

        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=lldp_results_folder,
            prefix=".lldp_results.ini.",
            delete=False,
        ) as output_file:
            temp_output_path = output_file.name
            try:
                report_mode = stat.S_IMODE(os.stat(output_file_path).st_mode)
            except FileNotFoundError:
                report_mode = 0o664
            # Web-served output: nginx must always retain read access.
            os.fchmod(output_file.fileno(), report_mode | 0o644)
            write_results_report(output_file, results, date_str, scan_id=scan_id)
            output_file.flush()
            os.fsync(output_file.fileno())

        if stage_only:
            # check-lldp.sh owns the final multi-file commit.  Keep both the
            # aggregate and topology in its private collection tree so any
            # post-processing/publication failure leaves every LKG destination
            # untouched.
            staged_report = os.path.join(input_folder, "lldp_results.ini")
            staged_topology = os.path.join(input_folder, "topology.js")
            os.replace(temp_output_path, staged_report)
            temp_output_path = None
            try:
                write_neighbors_sidecar(
                    os.path.join(input_folder, "lldp_neighbors.json"),
                    device_neighbors, resolver, date_str,
                    device_port_status, device_port_attrs, scan_id=scan_id, cards=cards,
                    **get_own_checks(input_folder),
                )
            except Exception as sidecar_exc:
                print(f"Warning: could not stage LLDP neighbor sidecar: {sidecar_exc}")
            # Generation scales with fabric size, so the ceiling is generous; it
            # exists only so a wedged generator cannot stall the LLDP pipeline
            # indefinitely and block every later collection cycle.
            subprocess.run(
                [sys.executable, generate_topology_script, input_folder,
                 staged_topology, '--topology-file', topology_snapshot_path, '--inventory-stdin'],
                input=inventory_data, check=True,
                env=dict(os.environ, NFA_LLDP_SCAN_ID=scan_id),
                cwd=script_dir,
                timeout=600,
            )
            if not os.path.isfile(staged_topology) or os.path.getsize(staged_topology) == 0:
                raise RuntimeError("topology generator did not create a staged output")
            return 0

        # Compatibility path for direct validator callers: activate the complete
        # local report, retain the previous report, and roll it back if legacy
        # direct topology publication fails.
        if os.path.exists(output_file_path):
            descriptor, previous_output_path = tempfile.mkstemp(
                dir=lldp_results_folder, prefix=".lldp_results.previous."
            )
            os.close(descriptor)
            os.unlink(previous_output_path)
            os.replace(output_file_path, previous_output_path)
        os.replace(temp_output_path, output_file_path)
        temp_output_path = None
        new_output_active = True
        if input_folder != os.path.realpath(lldp_results_folder):
            shutil.copy2(
                output_file_path, os.path.join(input_folder, "lldp_results.ini")
            )
        subprocess.run(
            [*local_publication_command(web_topology_directory()),
             "python3", generate_topology_script, input_folder,
             '--topology-file', topology_snapshot_path, '--inventory-stdin'],
            input=inventory_data, check=True,
            cwd=script_dir,
            timeout=600,
        )
        if previous_output_path:
            os.unlink(previous_output_path)
            previous_output_path = None
        try:
            write_neighbors_sidecar(
                os.path.join(lldp_results_folder, "lldp_neighbors.json"),
                device_neighbors, resolver, date_str,
                device_port_status, device_port_attrs, scan_id=scan_id, cards=cards,
                **get_own_checks(input_folder),
            )
        except Exception as sidecar_exc:
            print(f"Warning: could not write LLDP neighbor sidecar: {sidecar_exc}")

        # The caller owns the private collection directory and removes it as a
        # unit.  Do not perform fallible per-file cleanup after both the report
        # and topology have already been published: a cleanup error here would
        # otherwise roll back only lldp_results.ini and leave topology.js from
        # the new run active.
        return 0
    except Exception as exc:
        if previous_output_path and os.path.exists(previous_output_path):
            try:
                if new_output_active and os.path.exists(output_file_path):
                    os.unlink(output_file_path)
                os.replace(previous_output_path, output_file_path)
                previous_output_path = None
            except OSError as restore_exc:
                print(f"CRITICAL: could not restore previous LLDP report: {restore_exc}")
        elif new_output_active and os.path.exists(output_file_path):
            try:
                os.unlink(output_file_path)
            except OSError as cleanup_exc:
                print(f"CRITICAL: could not remove failed LLDP report: {cleanup_exc}")
        print(f"Error validating LLDP data: {exc}")
        return 1
    finally:
        if temp_output_path:
            try:
                os.unlink(temp_output_path)
            except FileNotFoundError:
                pass
        if topology_snapshot_path:
            try:
                os.unlink(topology_snapshot_path)
            except OSError as cleanup_exc:
                # The report/topology transaction has already reached its
                # terminal state.  A best-effort snapshot cleanup must not
                # turn a successful publication into a failed collection.
                print(
                    f"Warning: could not remove topology snapshot: {cleanup_exc}",
                    file=sys.stderr,
                )


if __name__ == "__main__":
    sys.exit(main())
