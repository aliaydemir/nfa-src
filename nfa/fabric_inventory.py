"""Read NFA Fabric targets without invoking Ansible plugins or playbooks."""
from pathlib import Path
import re
import shlex



def hostnames(word):
    """Expand INI host ranges without loading project plugins or running plays."""
    import string

    if '[' not in word:
        return [re.sub(r'^([^:]+):[0-9]+$', r'\1', word)]
    word = re.sub(r':[0-9]+$', '', word)
    names = ['']
    while '[' in word:
        prefix, _, rest = word.partition('[')
        limits, end, word = rest.partition(']')
        match = re.fullmatch(r'(\d*|[A-Za-z]):(\d+|[A-Za-z])(?::([+-]?\d+))?', limits)
        if not end or not match:
            raise ValueError("Invalid host range")
        first, last, stride = match.groups()
        start = first or '0'
        step = int(stride or '1')
        if not step:
            raise ValueError("Host range step cannot be zero")
        if start.isdecimal() and last.isdecimal():
            lo, hi = int(start), int(last)
            width = len(start) if start.startswith('0') else 1
            if width > 1 and len(last) != width:
                raise ValueError("Inconsistent host range padding")
            # Ansible uses the exclusive stop end + 1 even for negative steps.
            values = range(lo, hi + 1, step)
            def render(value):
                return str(value).zfill(width)
        elif start.isalpha() and last.isalpha():
            lo, hi = string.ascii_letters.index(start), string.ascii_letters.index(last)
            if lo > hi:
                raise ValueError("Invalid alphabetic host range")
            values = string.ascii_letters[lo:hi + 1:step]
            render = str
        else:
            raise ValueError("Inconsistent host range")
        if not values or len(values) * len(names) > 65536:
            raise ValueError("Invalid or oversized host range")
        names = [name + prefix + render(n) for name in names for n in values]
    return [name + word for name in names]


# Blocks of the vars files that hold named entries, and blocks inside of those
ENTRIES = frozenset(('vlan_profiles', 'sw_port_profiles', 'bgp_profiles', 'vrfs', 'interfaces', 'bonds',
                     'vlans', 'peer_groups'))
BLOCKS = frozenset(('vrr', 'bgp', 'peers', 'ipv4_unicast_af', 'ipv6_unicast_af', 'l2vpn_evpn_af', 'route_import'))


def filled(node, entries=False):
    """The data of a vars file, for pages that only read it: a profile, VRF or
    bond with nothing under its name is null in YAML and an empty one here.
    The pages know a port and a sub-interface without a value themselves."""
    if not isinstance(node, dict):
        return node
    result = {}
    for key, value in node.items():
        if value is None and (entries or key in ENTRIES or key in BLOCKS):
            value = {}
        result[key] = filled(value, key in ENTRIES and key != 'interfaces')
    return result


def read_inventory(path):
    """Return direct members and parent edges from a single INI source."""
    groups, parents = {}, {}
    group, kind = 'ungrouped', None
    # Ansible reads a file with a comment that is not UTF-8 as well
    for line in Path(path).read_text(errors='replace').splitlines():
        line = line.strip()
        if not line or line.startswith(('#', ';')):
            continue
        section = re.fullmatch(r'\[([^:\]]+)(?::(vars|children))?\](?:\s*[#;].*)?', line)
        if section:
            group, kind = section.groups()
            continue
        if kind == 'vars':
            continue
        parts = shlex.split(line, comments=True)
        if not parts:
            continue
        if kind == 'children':
            parents.setdefault(parts[0], []).append(group)
            continue
        address = next((p.partition('=')[2] for p in parts[1:] if p.startswith('ansible_host=')), None)
        members = groups.setdefault(group, {})
        for host in hostnames(parts[0]):
            if address and members.get(host) and members[host] != address:
                raise ValueError(f'Conflicting inventory addresses for {host}')
            members[host] = address or members.get(host)
    return groups, parents


def inventory_info(root, host):
    """Use the same file as list-devices, even when a host has no address."""
    inventory = Path(root) / 'inventory'
    for name in ('inventory.ini', 'hosts'):
        path = inventory / name
        if path.is_file():
            groups, parents = read_inventory(path)
            break
    else:
        return [], None
    direct = [group for group, members in groups.items() if host in members]
    addresses = {groups[group][host] for group in direct if groups[group][host]}
    if len(addresses) > 1:
        raise ValueError(f'Conflicting inventory addresses for {host}')
    # Traverse children -> parents, including transitive membership and diamonds.
    seen = dict.fromkeys(direct)
    pending = direct.copy()
    while pending:
        for parent in parents.get(pending.pop(), ()):
            if parent not in seen:
                seen[parent] = None
                pending.append(parent)
    return list(seen), next(iter(addresses), None)


def command_target(conf, root, host, *, use_default_for_ini=False):
    """Resolve a managed command target. Never turn a parse error into a fallback."""
    if __package__:
        from .parse_devices import load_provision_devices
    else:
        from parse_devices import load_provision_devices

    path = Path(conf.get('NFA_DIR') or Path.home() / 'nfa') / 'devices.yaml'
    default_user = 'cumulus'
    if path.is_file():
        try:
            default_user, rows = load_provision_devices(path)
        except ValueError as exc:
            raise ValueError(f'devices.yaml could not be parsed: {exc}') from exc
        for ip, user, name, _role in rows:
            if name == host:
                return ip, user
    # Individual commands historically use cumulus for Ansible-only hosts.
    # The two batch actions use the configured default SSH principal.
    return (inventory_info(root, host)[1] if root else None), (default_user if use_default_for_ini else 'cumulus')
