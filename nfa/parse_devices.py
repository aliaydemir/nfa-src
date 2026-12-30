#!/usr/bin/env python3
"""
parse_devices.py - YAML to Bash Array Converter for NFA
========================================================

PURPOSE:
    Converts devices.yaml to bash associative array format.
    Supports role-based filtering with @role syntax.

USAGE:
    python3 parse_devices.py              # all devices
    python3 parse_devices.py -r spine     # only spine devices
    python3 parse_devices.py --role leaf  # only leaf devices
    python3 parse_devices.py --list-roles # show available roles

OUTPUT:
    Bash associative array declaration that can be sourced.
    Format: declare -A devices=(["IP"]="username hostname")

DEVICE FORMAT:
    Simple:   10.10.100.10: Spine1
    With role: 10.10.100.10: Spine1 @spine
    Extended:  10.10.100.10:
                 hostname: Spine1
                 username: admin
                 role: spine

REQUIREMENTS:
    - Python 3.9+ with PyYAML (pip install pyyaml)
    - devices.yaml in same directory

Copyright (c) 2024 LLDPq Project
Licensed under MIT License - see LICENSE file for details
"""

import yaml
import sys
import os
import re
import argparse
import json
import shlex
import importlib.util

if __package__:
    from .addressing import address_family, normalize_address
else:
    # setup_safety and other CGI helpers load this parser by absolute path.
    # Load its sibling without depending on the caller's cwd or sys.path.
    _addressing_spec = importlib.util.spec_from_file_location(
        "_nfa_addressing", os.path.join(os.path.dirname(__file__), "addressing.py"))
    _addressing = importlib.util.module_from_spec(_addressing_spec)
    _addressing_spec.loader.exec_module(_addressing)
    address_family, normalize_address = _addressing.address_family, _addressing.normalize_address

class UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of last-wins"""

    def construct_mapping(self, node, deep=False):
        # yaml.safe_load silently collapses duplicate IP keys last-wins,
        # dropping a device from all collection.  Fail loudly instead.
        seen = set()
        for key_node, _value_node in node.value:
            # Merge keys (<<: *anchor) are expanded by flatten_mapping in the
            # parent constructor; constructing them here would fail.
            if key_node.tag == 'tag:yaml.org,2002:merge':
                continue
            key = self.construct_object(key_node, deep=deep)
            try:
                if key in seen:
                    raise yaml.constructor.ConstructorError(
                        "while constructing a mapping", node.start_mark,
                        f"found duplicate key {key!r}", key_node.start_mark)
                seen.add(key)
            except TypeError:
                # Unhashable keys are rejected by SafeConstructor itself.
                pass
        return super().construct_mapping(node, deep)

def load_devices_yaml(yaml_file="devices.yaml"):
    """Load and parse devices.yaml configuration"""
    try:
        with open(yaml_file, 'r') as f:
            config = yaml.load(f, Loader=UniqueKeyLoader)
        if config is None:
            return {}
        if not isinstance(config, dict):
            print(f"ERROR: {yaml_file} must contain a YAML mapping", file=sys.stderr)
            sys.exit(1)
        return config
    except FileNotFoundError:
        print(f"ERROR: {yaml_file} not found", file=sys.stderr)
        sys.exit(1)
    except yaml.YAMLError as e:
        print(f"ERROR: Invalid YAML in {yaml_file}: {e}", file=sys.stderr)
        sys.exit(1)
    except UnicodeDecodeError:
        print(f"ERROR: {yaml_file} is not saved as UTF-8. Save it as UTF-8, or correct it in Setup.", file=sys.stderr)
        sys.exit(1)

def parse_inline_role(value):
    """Parse 'Hostname @role' format, returns (hostname, role)"""
    if not isinstance(value, str):
        return value, None
    
    # Match: "Hostname @role" or "Hostname"
    match = re.match(r'^(.+?)\s+@([A-Za-z0-9_.-]+)$', value.strip())
    if match:
        return match.group(1).strip(), match.group(2).lower()
    return value.strip(), None

# SSH receives the principal as part of a destination argument. Accept
# legacy domain and tagged accounts, but never an option-like destination.
SSH_USERNAME_RE = re.compile(r'(?!-)[A-Za-z0-9_.@+\\-]+')


def get_all_devices(config):
    """Parse all devices from config, returns list of (ip, username, hostname, role)"""
    defaults = config.get('defaults', {})
    if not isinstance(defaults, dict):
        print("ERROR: 'defaults' must be a YAML mapping", file=sys.stderr)
        sys.exit(1)
    default_username = defaults.get('username', 'cumulus')
    
    devices = config.get('devices', {})
    if not devices:
        return []
    if not isinstance(devices, dict):
        print("ERROR: 'devices' must be a YAML mapping, one line for each switch with a "
              "blank behind the colon: '  192.0.2.1: leaf-01 @leaf'", file=sys.stderr)
        sys.exit(1)
    
    result = []
    addresses_seen = {}
    hostnames_seen = {}
    for ip, device_config in devices.items():
        if isinstance(device_config, str):
            # Simple format: IP: hostname or IP: hostname @role
            hostname, role = parse_inline_role(device_config)
            username = default_username
        elif isinstance(device_config, dict):
            # Extended format: IP: {hostname: x, username: y, role: z}
            hostname = device_config.get('hostname')
            if hostname is None:
                # A typo'd hostname key used to fall back to a literal
                # 'unknown' device that was collected and SSH'd for real.
                print(f"ERROR: Device {ip}: missing hostname key", file=sys.stderr)
                sys.exit(1)
            username = device_config.get('username', default_username)
            role = device_config.get('role', None)
            # YAML 'role: false' parses as bool False; treat it like null
            # (no role) instead of the never-matchable string 'False'.
            if role is None or role is False:
                role = None
            else:
                role = str(role).lower()
        else:
            # 192.0.2.1: 101 is a number for YAML, and "yes" or "on" a truth value.
            reason = ('no hostname' if device_config is None else
                      'write its hostname in quotation marks, YAML reads it as '
                      f'{device_config!r}' if isinstance(device_config, (bool, int, float)) else
                      'expected a hostname')
            print(f"ERROR: Invalid device config for {ip}: {reason}", file=sys.stderr)
            sys.exit(1)
        
        fields = {
            'address': str(ip).strip(),
            'username': str(username).strip(),
            'hostname': str(hostname).strip(),
            'role': str(role).strip() if role is not None else '',
        }
        invalid_field = next(
            (name for name, value in fields.items()
             if any(char in value for char in ('\x00', '\n', '\r'))),
            None,
        )
        if invalid_field:
            print(
                f"ERROR: Device {fields['address']!r} has unsupported control "
                f"characters in {invalid_field}",
                file=sys.stderr,
            )
            sys.exit(1)

        try:
            fields['address'] = normalize_address(fields['address'], allow_hostname=True)
        except ValueError as exc:
            print(
                f"ERROR: Invalid device address {fields['address']!r}: {exc}",
                file=sys.stderr,
            )
            sys.exit(1)
        address_key = fields['address']
        if address_key in addresses_seen:
            print(
                f"ERROR: Duplicate device address {address_key!r}; "
                f"{str(ip)!r} and {addresses_seen[address_key]!r} refer to the same address",
                file=sys.stderr,
            )
            sys.exit(1)
        addresses_seen[address_key] = str(ip)
        # Keep common legacy SSH principals such as DOMAIN\user and user+tag.
        # Values are transported as NUL-delimited data and passed as quoted
        # argv, so these characters no longer require generated-shell output.
        if not SSH_USERNAME_RE.fullmatch(fields['username']):
            print(
                f"ERROR: Invalid SSH username for device {fields['address']!r}",
                file=sys.stderr,
            )
            sys.exit(1)
        # Parentheses are safe in quoted argv/file operations and occurred in
        # older inventories. Whitespace remains rejected because assets.ini and
        # freshness/report parsers use whitespace-delimited hostname fields.
        if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}', fields['hostname'])
                or '..' in fields['hostname']):
            print(
                f"ERROR: Invalid hostname for device {fields['address']!r}: "
                f"{fields['hostname']!r}",
                file=sys.stderr,
            )
            sys.exit(1)
        if fields['role'] and not re.fullmatch(r'[A-Za-z0-9_.-]+', fields['role']):
            print(
                f"ERROR: Invalid role for device {fields['address']!r}",
                file=sys.stderr,
            )
            sys.exit(1)

        # Hostnames are the stable identity used by assets.ini, cache JSON and
        # all analysis reports.  Two addresses sharing one hostname would make
        # collection coverage ambiguous and allow the later row/cache entry to
        # silently replace the first.  Treat DNS-style case variants as the
        # same hostname as well.
        hostname_key = fields['hostname'].rstrip('.').casefold()
        if hostname_key in {'created', 'device-name', 'summary'}:
            print(
                f"ERROR: Reserved hostname {fields['hostname']!r} cannot be used "
                "in the Assets report or Fabric Scan cache",
                file=sys.stderr,
            )
            sys.exit(1)
        if hostname_key in hostnames_seen:
            print(
                f"ERROR: Duplicate hostname {fields['hostname']!r} for device "
                f"{fields['address']!r}; already used by "
                f"{hostnames_seen[hostname_key]!r}",
                file=sys.stderr,
            )
            sys.exit(1)
        hostnames_seen[hostname_key] = fields['address']

        result.append((
            fields['address'],
            fields['username'],
            fields['hostname'],
            fields['role'] or None,
        ))
    
    return result

def misplaced_devices(config):
    """Addresses that stand beside ``devices:`` and not under it.

    One line without its indentation at the end of the file: the switch was not
    monitored, and nothing said so.
    """
    return [str(key) for key in config if address_family(str(key).strip())]


def load_provision_devices(path):
    """Apply collector normalization to Provision's nested and legacy flat maps."""
    try:
        config = load_devices_yaml(path)
        if 'devices' not in config:
            config['devices'] = {
                key: value for key, value in config.items()
                if key not in ('defaults', 'endpoint_hosts', 'inactive_ssh_users')
            }
        rows = get_all_devices(config)
    except SystemExit as exc:
        # The parser also runs as a CLI. Its errors must abort the CGI action
        # cleanly rather than leaving a partially populated target list.
        raise ValueError('Invalid devices.yaml. Check inventory and collector logs.') from exc
    default = str(config.get('defaults', {}).get('username', 'cumulus')).strip()
    if not SSH_USERNAME_RE.fullmatch(default):
        raise ValueError('Invalid default SSH username in devices.yaml')
    return default, rows


def inventory_ssh_users(config, bindings, previous=(), *, plan_missing_mac=True, moves=None):
    """Keep disabled accounts outside the collector's active devices map.

    The private projection in devices.yaml is never supplied by a CSV row.
    A hostname or a reused address alone cannot reattach an old account.
    """
    def key(row):
        return str(row.get('hostname') or '').strip().rstrip('.').casefold()

    def identity(row):
        mac = str(row.get('mac') or '').lower()
        serial = str(row.get('serial') or '').strip()
        fields = {}
        if re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', mac):
            fields['mac'] = mac
        if serial.lower() not in ('', '-', 'na', 'n/a', 'not specified', 'none'):
            fields['serial'] = serial
        return fields

    old = {key(row): row for row in previous or ()}
    users = {key(row): row['username'] for row in (config.get('devices', config) or {}).values()
             if isinstance(row, dict) and row.get('hostname') and row.get('username')}
    stored = config.get('inactive_ssh_users', {})
    if not isinstance(stored, dict):
        raise ValueError('inactive_ssh_users must be a mapping')
    inactive, restored = {}, {}
    for row in bindings:
        name = key(row)
        # A rename is resolved against the locked inventory by the caller.
        # Never take an old hostname or a username directly from the form.
        source = key((moves or {}).get(row.get('hostname'), row))
        current = identity(row)
        planned = (row.get('commented') or row.get('inv_status') == 'planned'
                   or not row.get('ip') or
                   (plan_missing_mac and row.get('dhcp', True) and 'mac' not in current))
        record = stored.get(source, {})
        if planned and source in users and source in old:
            record = dict(identity(old[source]), username=str(users[source]))
        if not isinstance(record, dict) or not record.get('username'):
            continue
        saved = identity(record)
        common = set(saved).intersection(current)
        if not saved or any(saved[field] != current[field] for field in common):
            continue
        if planned:
            inactive[name] = dict(saved, username=str(record['username']))
        elif common and source not in users:
            restored[name] = str(record['username'])
    return inactive, restored


def quote_inventory_scalar(value):
    """Preserve a YAML 1.1 implicit scalar as text when emitting with ruamel."""
    if yaml.resolver.Resolver().resolve(yaml.ScalarNode, value, (True, False)) == 'tag:yaml.org,2002:str':
        return value
    from ruamel.yaml.scalarstring import DoubleQuotedScalarString
    return DoubleQuotedScalarString(value)


def validate_inventory_candidate(content, directory):
    """Check exactly what the collectors will read before a Provision write."""
    import contextlib
    import io

    try:
        data = yaml.load(content, Loader=UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid devices.yaml: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("devices.yaml must contain a mapping")
    # Validate exactly the document the collector will read. Provision
    # migrates flat legacy input before submitting the rendered candidate.
    if not isinstance(data.get('devices'), dict):
        raise ValueError("devices.yaml 'devices' must be a mapping")
    misplaced = misplaced_devices(data)
    if misplaced:
        raise ValueError(f"devices.yaml has {', '.join(misplaced)} beside 'devices:' and not "
                         "under it. Indent the line like the others, or remove it.")
    errors = io.StringIO()
    try:
        with contextlib.redirect_stderr(errors):
            records = get_all_devices(data)
    except SystemExit as exc:
        raise ValueError(errors.getvalue().strip() or "Invalid devices.yaml") from exc
    try:
        with open(os.path.join(directory, 'topology.dot'), encoding='utf-8') as source:
            plan = source.read()
    except FileNotFoundError:
        return
    if __package__:
        from .topology_edges import parse_topology_text
    else:
        from topology_edges import parse_topology_text
    parse_topology_text(plan, managed=[name for _, _, name, _ in records])


def generate_bash_array(devices_list):
    """Convert device list to bash array compatible with bash 3.2+"""
    
    if not devices_list:
        print("ERROR: No devices found", file=sys.stderr)
        sys.exit(1)
    
    device_ips = []
    device_entries = []
    
    for ip, username, hostname, role in devices_list:
        # Keep the legacy shell output for external callers, but quote every
        # YAML-derived value so evaluating this output cannot execute it.
        device_ips.append(shlex.quote(ip))
        device_entries.append(shlex.quote(f"{username} {hostname}"))
    
    # Generate bash arrays (compatible with older bash)
    bash_output = f"""# Device IPs
device_ips=({' '.join(device_ips)})

# Device info (username hostname)
device_info=({' '.join(device_entries)})

# Create associative array compatible function
declare -A devices
for i in "${{!device_ips[@]}}"; do
    devices["${{device_ips[i]}}"]="${{device_info[i]}}"
done"""
    
    return bash_output

def generate_nul_records(devices_list):
    """Write machine-readable NUL-delimited device records to stdout."""
    if not devices_list:
        print("ERROR: No devices found", file=sys.stderr)
        sys.exit(1)

    output = sys.stdout.buffer
    for ip, username, hostname, role in devices_list:
        for value in (ip, username, hostname, role or ''):
            output.write(value.encode('utf-8'))
            output.write(b'\0')

def generate_json_records(devices_list):
    """Write device records as JSON for non-shell consumers."""
    if not devices_list:
        print("ERROR: No devices found", file=sys.stderr)
        sys.exit(1)

    json.dump([
        {
            'address': ip,
            'username': username,
            'hostname': hostname,
            'role': role,
        }
        for ip, username, hostname, role in devices_list
    ], sys.stdout, ensure_ascii=False)
    sys.stdout.write('\n')

def list_roles(devices_list):
    """List all available roles"""
    roles = set()
    for ip, username, hostname, role in devices_list:
        if role:
            roles.add(role)
    
    if roles:
        print("Available roles:")
        for role in sorted(roles):
            count = sum(1 for d in devices_list if d[3] == role)
            print(f"  @{role} ({count} devices)")
    else:
        print("No roles defined. Use '@role' syntax in devices.yaml:")
        print("  10.10.100.10: Spine1 @spine")
        print("  10.10.100.12: Leaf1 @leaf")

def main():
    """Main function"""
    parser = argparse.ArgumentParser(
        description='Convert devices.yaml to bash array format',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Examples:
  python3 parse_devices.py              # all devices
  python3 parse_devices.py -r spine     # only @spine devices
  python3 parse_devices.py --list-roles # show available roles
'''
    )
    parser.add_argument('-r', '--role', help='Filter devices by role')
    parser.add_argument('-f', '--file', help='Path to custom devices.yaml (overrides default)')
    parser.add_argument('--list-roles', action='store_true', help='List available roles')
    parser.add_argument(
        '--format',
        choices=('bash', 'nul', 'json'),
        default='bash',
        help='Output format (default: bash; internal callers should use nul)',
    )
    args = parser.parse_args()
    
    # Resolve devices.yaml path: -f flag > NFA_DIR/devices.yaml > ~/nfa/devices.yaml
    if args.file:
        yaml_file = args.file
    else:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        yaml_file = os.path.join(script_dir, "devices.yaml")
    
    # Load configuration
    config = load_devices_yaml(yaml_file)
    misplaced = misplaced_devices(config)
    if misplaced:
        more = f' and {len(misplaced) - 5} more' if len(misplaced) > 5 else ''
        print(f"WARNING: {yaml_file}: not under 'devices:', so not monitored: "
              f"{', '.join(misplaced[:5])}{more}", file=sys.stderr)
    
    # Get all devices
    all_devices = get_all_devices(config)
    
    if args.list_roles:
        list_roles(all_devices)
        return
    
    # Filter by role if specified
    if args.role:
        role_filter = args.role.lower()
        filtered = [d for d in all_devices if d[3] == role_filter]
        if not filtered:
            print(f"ERROR: No devices found with role '@{args.role}'", file=sys.stderr)
            list_roles(all_devices)
            sys.exit(1)
        all_devices = filtered
    
    if args.format == 'nul':
        generate_nul_records(all_devices)
    elif args.format == 'json':
        generate_json_records(all_devices)
    else:
        # Backward-compatible output for external callers.
        print(generate_bash_array(all_devices))

if __name__ == "__main__":
    main()
