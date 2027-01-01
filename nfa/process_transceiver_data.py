#!/usr/bin/env python3
"""
Process transceiver inventory data collected by monitor.sh

Parses vendor info from ethtool -m (optical-data/) and
FW versions from mlxlink (transceiver-data/) to build
a fabric-wide transceiver inventory.

Copyright (c) 2024 LLDPq Project
Licensed under MIT License - see LICENSE file for details
"""

import os
import re
import json
import sys
import tempfile
from datetime import datetime, timezone

import export_artifacts
from collection_freshness import optics_left_out
from parse_devices import get_all_devices, load_devices_yaml

try:
    from device_names import canonical
except Exception:
    def canonical(_n):
        return _n


def _inventory_hostnames():
    """Managed hostnames from devices.yaml; None when unavailable.

    An unreadable or empty inventory must not gate (or prune) anything:
    processing every collected file beats deleting the whole domain."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    try:
        config = load_devices_yaml(os.path.join(script_dir, 'devices.yaml'))
        hostnames = {
            hostname for _addr, _user, hostname, _role in get_all_devices(config)
        }
    except (Exception, SystemExit):
        return None
    return hostnames or None


# An active optical cable is told from an active copper one by what ethtool names, or by its laser
OPTICAL_CABLE = re.compile(r'(?<![a-z])aoc(?![a-z])|active optical')
LASER_ON = re.compile(r'^\s*laser (?:bias current|output power)\s*:\s*0*\.?0*[1-9]', re.M)
LIGHT_SOURCE = re.compile(r'^\s*transmitter technology\s*:[^\n]*\d nm\b', re.M)
CABLE_LENGTH = re.compile(r'^\s*(?:cable assembly length|length \(copper(?: or active cable)?\))\s*:\s*([\d.]+)\s*m\b', re.M)


def module_medium(lines):
    """(what a module is, metres of a cable or None), from the lines of ethtool -m that describe it.

    The length is that of a cable: a module prints there how far its light goes over a fibre (OM4).
    """
    metres = CABLE_LENGTH.search('\n'.join(lines).lower())
    metres = float(metres.group(1)) if metres else 0
    # "Length (Copper or Active cable)" stands in every module, and a serial number can hold any word
    text = '\n'.join(line for line in lines if not re.match(r'\s*(?:vendor|serial|date|length)', line, re.I)).lower()
    light = LIGHT_SOURCE.search(text)
    if 'rj45' in text or re.search(r'\d+g?base-t\b', text):
        return 'RJ45 module', None
    if OPTICAL_CABLE.search(text):
        medium = 'active optical cable'
    elif 'copper cable' in text or 'passive cable' in text or 'passive cu cmplnce' in text or 'base-cr' in text:
        medium = 'active copper cable' if re.search(r'active equalizers|active copper', text) else 'copper cable'
    elif light and 'no separable connector' in text or 'active cable' in text and (light or LASER_ON.search(text)):
        medium = 'active optical cable'
    elif 'active cable' in text:
        medium = 'active cable'
    elif light or re.search(r'^\s*laser wavelength\s*:\s*0*[1-9]', text, re.M):
        return 'optical module', None
    else:
        return '', None
    return medium, (int(metres) if metres == int(metres) else metres) or None


def parse_optical_vendor_info(filepath):
    """Parse vendor/model info from ethtool -m output (optical-data/*.txt)"""
    modules = {}

    try:
        with open(filepath, 'r') as f:
            content = f.read()

        sections = content.split('--- Interface:')

        for section in sections[1:]:
            lines = section.strip().split('\n')
            if not lines:
                continue

            # The key is the whole interface name.  A word-only match filed
            # a VLAN sub-interface ("swp6.100") under its parent "swp6", so
            # its block could replace the parent's module entry.
            iface_match = re.match(r'(\S+)', lines[0].strip())
            if not iface_match:
                continue

            iface = iface_match.group(1)
            # A sub-interface rides its parent's module and has none of its
            # own, whatever its block holds.
            if '.' in iface:
                continue
            data = '\n'.join(lines[1:])

            identifier = ''
            vendor = ''
            part_number = ''
            serial = ''
            vendor_rev = ''
            connector = ''

            for line in lines[1:]:
                line = line.strip()
                if line.startswith('Identifier'):
                    m = re.search(r'\((.+?)\)', line)
                    if m:
                        identifier = m.group(1).split()[0]
                        if 'Common Management Interface' in line:
                            # "QSFP+ or later with ... (CMIS)": a 200G or 400G
                            # module, not the 40G one that is called QSFP+.
                            identifier = identifier.rstrip('+') + ' (CMIS)'
                    elif ':' in line:
                        identifier = line.split(':', 1)[1].strip()
                elif line.startswith('Vendor name'):
                    vendor = line.split(':', 1)[1].strip() if ':' in line else ''
                elif line.startswith('Vendor PN'):
                    part_number = line.split(':', 1)[1].strip() if ':' in line else ''
                elif line.startswith('Vendor SN') or line.startswith('Vendor Serial'):
                    serial = line.split(':', 1)[1].strip() if ':' in line else ''
                elif line.startswith('Vendor rev'):
                    vendor_rev = line.split(':', 1)[1].strip() if ':' in line else ''
                elif line.startswith('Connector'):
                    m = re.search(r'\((.+?)\)', line)
                    if m:
                        connector = m.group(1)

            if vendor or part_number:
                medium, length_m = module_medium(lines[1:])
                modules[iface] = {
                    'identifier': identifier,
                    'vendor': vendor,
                    'part_number': part_number,
                    'serial': serial,
                    'vendor_rev': vendor_rev,
                    'connector': connector,
                    'medium': medium,
                    'length_m': length_m
                }

    except Exception as e:
        # None (unlike {}) tells the caller this host failed to parse so the
        # gap is disclosed instead of silently published as zero modules.
        print(f"Failed to parse optical vendor info from {filepath}: {e}",
              file=sys.stderr)
        return None

    return modules


def parse_transceiver_fw(filepath):
    """Parse mlxlink output (transceiver-data/*.txt).

    Returns: (fw_versions dict, cable_byte130 dict, status string, status detail string)
        status: 'ok', 'skipped_model', 'skipped_unknown', 'no_data',
                'failed', 'unreachable' (no file)
    """
    fw_versions = {}
    cable_byte130 = {}
    status = 'ok'
    detail = ''

    if not os.path.exists(filepath):
        return fw_versions, cable_byte130, 'unreachable', ''

    try:
        with open(filepath, 'r') as f:
            # mlxlink of Cumulus 5.14 and 5.15 mixes colour codes into its
            # answer (NVIDIA 4734395): no part of a version.
            content = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', f.read())
    except Exception:
        return fw_versions, cable_byte130, 'failed', 'read_error'

    lines = content.splitlines()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue

        if stripped.startswith('#'):
            marker = stripped.lstrip('#').strip().lower()
            if marker.startswith('skipped model'):
                status = 'skipped_model'
                detail = stripped.lstrip('#').strip()[len('skipped model'):].strip()
            elif marker.startswith('skipped unknown model'):
                status = 'skipped_unknown'
                detail = ''
            elif marker.startswith('no firmware data'):
                status = 'no_data'
                detail = ''
            elif marker.startswith('failed'):
                status = 'failed'
                detail = stripped.lstrip('#').strip()
            continue

        if '|' in stripped:
            parts = stripped.split('|')
            iface = parts[0].strip()
            for part in parts[1:]:
                part = part.strip()
                fw_match = re.search(r'FW Version\s*:\s*(.+)', part)
                if fw_match and fw_match.group(1).strip().lower() not in ('n/a', 'unknown', '-'):
                    fw_versions[iface] = fw_match.group(1).strip()
                    continue

                byte_match = re.search(
                    r'(?:Cable-Byte130|CABLE_BYTE130|page\[1\]\.Byte\[130\])\s*:\s*(0x[0-9A-Fa-f]+)',
                    part
                )
                if byte_match:
                    cable_byte130[iface] = byte_match.group(1).strip()

    if fw_versions or cable_byte130:
        status = 'ok'

    return fw_versions, cable_byte130, status, detail


def _firmware_time(stamp):
    """Display a collection stamp in the existing status-detail CSV column."""
    try:
        return datetime.fromtimestamp(stamp, timezone.utc).isoformat() if stamp else 'unknown'
    except (ValueError, OSError, TypeError, OverflowError):
        return 'unknown'


def _module_readings(readings, vendor_info):
    """Index breakout readings by physical module, without crossing serials."""
    by_module = {}
    for iface, reading in readings.items():
        match = re.fullmatch(r'(swp\d+)s\d+', iface)
        if match and iface in vendor_info:
            by_module.setdefault((match.group(1), vendor_info[iface]['serial']), reading)
    return by_module


def process_transceiver_data(optical_dir='monitor-results/optical-data',
                              transceiver_dir='monitor-results/transceiver-data',
                              output_dir='monitor-results'):
    """Build transceiver inventory from optical + mlxlink data"""

    inventory = _inventory_hostnames()

    # Retired hosts must not keep publishing stale FW rows. Prune only this
    # domain's own raw files; optical-data raw files belong to monitor.sh.
    if inventory is not None:
        try:
            for filename in sorted(os.listdir(transceiver_dir)):
                if not filename.endswith('_transceiver.txt'):
                    continue
                if filename.removesuffix('_transceiver.txt') not in inventory:
                    try:
                        os.unlink(os.path.join(transceiver_dir, filename))
                    except OSError:
                        pass
        except OSError:
            pass

    # Per-device FW collection outcomes written by collect-transceiver-fw.sh:
    # {"<host>": {"status": "ok"|"failed", "attempted_at": epoch,
    #             "last_success_at": epoch|null}}.  Absent file tolerated.
    collection_outcomes = {}
    try:
        with open(os.path.join(transceiver_dir, 'collection-status.json'), 'r') as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            collection_outcomes = loaded
    except (OSError, ValueError):
        pass

    all_modules = []
    missing = set(inventory if inventory is not None else collection_outcomes)
    parse_failed = []
    left_out = {}      # {switch: why monitor.sh read no module there}
    skipped_hosts = []

    for filename in sorted(os.listdir(optical_dir)):
        if not filename.endswith('_optical.txt'):
            continue

        hostname = filename.replace('_optical.txt', '')
        if inventory is not None and hostname not in inventory:
            skipped_hosts.append(hostname)
            continue
        missing.discard(hostname)
        optical_path = os.path.join(optical_dir, filename)
        transceiver_path = os.path.join(transceiver_dir, f'{hostname}_transceiver.txt')

        vendor_info = parse_optical_vendor_info(optical_path)
        if vendor_info is None:
            parse_failed.append(hostname)
            continue
        with open(optical_path, encoding='utf-8', errors='replace') as f:
            release = re.search(r'^__NFA_COLLECTION_ERROR__:OPTICAL_RELEASE:(\S+)$', f.read(400), re.M)
        if release:
            left_out[hostname] = optics_left_out(release.group(1))
        fw_info, cable_byte130_info, fw_status, fw_detail = parse_transceiver_fw(transceiver_path)
        host_outcome = collection_outcomes.get(hostname)
        if not isinstance(host_outcome, dict):
            host_outcome = None
        fw_by_module = _module_readings(fw_info, vendor_info)
        byte_by_module = _module_readings(cable_byte130_info, vendor_info)

        for iface, info in vendor_info.items():
            match = re.fullmatch(r'(swp\d+)(?:s\d+)?', iface)
            cage = match.group(1) if match else iface
            identity = (cage, info['serial'])
            fw = fw_info.get(iface) or fw_info.get(cage) or fw_by_module.get(identity, '')
            cable_byte130 = (cable_byte130_info.get(iface) or cable_byte130_info.get(cage)
                             or byte_by_module.get(identity, ''))

            module_status, module_detail = fw_status, fw_detail
            if host_outcome and host_outcome.get('status') == 'failed':
                # A failed attempt leaves the last good raw file in place.
                # Preserve its version as evidence, never as a fresh reading.
                module_status = 'failed'
                module_detail = 'Scan failed at ' + _firmware_time(host_outcome.get('attempted_at'))
                if fw:
                    module_detail += '; cached firmware from ' + _firmware_time(
                        host_outcome.get('last_success_at'))
            elif not fw and module_status == 'ok':
                # A successful host scan can return a different cage's
                # version, or only a cable byte for this one.
                module_status = 'no_data'
                module_detail = 'No firmware version returned for this module'

            # ethtool -m answers every breakout sibling of a cage with the
            # same module, so the row names the module it belongs to: device
            # and cage (swp<N>), plus the serial when one is printed.  Two
            # serials in one cage are two modules.
            module_key = '/'.join(
                part for part in (hostname, cage, info['serial']) if part)

            module = {
                'device': hostname,
                'port': iface,
                'module': module_key,
                'identifier': info['identifier'],
                'vendor': info['vendor'],
                'part_number': info['part_number'],
                'serial': info['serial'],
                'vendor_rev': info['vendor_rev'],
                'connector': info.get('connector', ''),
                'fw_version': fw,
                'cable_byte130': cable_byte130,
                'fw_status': module_status,
                'fw_status_detail': module_detail,
                'medium': info.get('medium', ''),
                'length_m': info.get('length_m')
            }
            if host_outcome is not None:
                # Additive stamps so consumers can flag stale FW rows.
                module['fw_collection_status'] = host_outcome.get('status')
                module['fw_attempted_at'] = host_outcome.get('attempted_at')
                module['fw_collected_at'] = host_outcome.get('last_success_at') if fw else None
            all_modules.append(module)

    # Build summary
    unique_models = set()
    devices_with_modules = set()
    fw_by_model = {}
    status_counts = {}

    # all_modules holds one row per port.  A physical module is counted once,
    # however many breakout ports it serves; of its rows the first one that
    # carries a firmware version speaks for it.
    physical_modules = {}
    for m in all_modules:
        devices_with_modules.add(m['device'])
        pn = m['part_number']
        if pn:
            unique_models.add(pn)
        seen = physical_modules.get(m['module'])
        if seen is None or (m['fw_version'] and not seen['fw_version']):
            physical_modules[m['module']] = m

    for m in physical_modules.values():
        pn = m['part_number']
        if pn and m['fw_version'] and m['fw_status'] == 'ok':
            fw = m['fw_version']
            if pn not in fw_by_model:
                fw_by_model[pn] = {}
            fw_by_model[pn][fw] = fw_by_model[pn].get(fw, 0) + 1
        st = m.get('fw_status', 'ok')
        status_counts[st] = status_counts.get(st, 0) + 1

    mixed_fw_models = [pn for pn, versions in fw_by_model.items() if len(versions) > 1]

    if skipped_hosts:
        print("Skipping optical files for hosts not in inventory: "
              + ", ".join(skipped_hosts), file=sys.stderr)
    if parse_failed:
        print(f"Vendor info parse failed for {len(parse_failed)} host(s): "
              + ", ".join(parse_failed), file=sys.stderr)

    result = {
        # Timezone-aware UTC: the browser parses the "+00:00" offset as an
        # absolute instant, so the stale-age check is TZ-independent.
        'last_update': datetime.now(timezone.utc).isoformat(),
        'modules': all_modules,
        'parse_failed': parse_failed,
        'missing_optical': sorted(missing),
        'left_out': left_out,
        'summary': {
            'total_modules': len(physical_modules),
            'total_ports': len(all_modules),
            'unique_models': len(unique_models),
            'devices_with_modules': len(devices_with_modules),
            'fw_versions': fw_by_model,
            'mixed_fw_models': mixed_fw_models,
            'status_counts': status_counts,
            'parse_failed_count': len(parse_failed),
            'missing_optical_count': len(missing)
        }
    }

    output_path = os.path.join(output_dir, 'transceiver_inventory.json')
    # Publish via tmp+fsync+rename so readers never observe partial JSON
    fd, tmp_path = tempfile.mkstemp(
        prefix='.transceiver_inventory.json.', dir=output_dir)
    try:
        mode = (os.stat(output_path).st_mode & 0o7777) if os.path.exists(output_path) else 0o664
        # Web-served output: nginx must always retain read access.
        os.fchmod(fd, mode | 0o644)
        with os.fdopen(fd, 'w') as f:
            # Compact separators: the inventory carries one record per module
            # across the fabric, indentation nearly doubles the payload.
            json.dump(result, f, separators=(',', ':'))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, output_path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    # Public machine-readable export, published to the web tree by
    # collect-transceiver-fw.sh alongside the inventory it derives from.
    # The additive collection stamps stay out of the registry-governed rows.
    export_rows = [
        {key: value for key, value in
         dict(m, device=canonical(m['device'])).items()
         if key in export_artifacts.EXPORT_SCHEMAS['transceiver']}
        for m in all_modules
    ]
    export_artifacts.write_export(
        output_dir, 'transceiver', export_rows, result['summary'],
        'partial' if missing or parse_failed or left_out else None,
        subdir=None, basename='transceiver-export')

    print(f"Transceiver inventory: {len(physical_modules)} modules on "
          f"{len(all_modules)} ports across "
          f"{len(devices_with_modules)} devices, {len(unique_models)} unique models"
          f"{f', {len(mixed_fw_models)} with mixed FW' if mixed_fw_models else ''}")


if __name__ == '__main__':
    process_transceiver_data()
