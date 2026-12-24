"""Prepare an immutable Ansible port-bounce job from a persisted migration."""
from datetime import datetime, timezone
import ipaddress
import json
from pathlib import Path
import re
import sys

import yaml

if __package__:
    from .fabric_inventory import inventory_info
else:
    from fabric_inventory import inventory_info

UTC_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
NO_RESULT = "no deploy result recorded for this run (unreachable or skipped)"


# Ansible's async wrapper runs this on the switch independently of the
# controller/SSH connection. Always attempt ifup, including partial ifdown
# failures, and report failure if either side of the bounce failed.
BOUNCE_SCRIPT = r'''set -u
set -- {{ nfa_bounce_ports[inventory_hostname] | map('quote') | join(' ') }}
restore_ports() {
    local attempt
    for attempt in 1 2 3; do
        if timeout --kill-after=5s 30s /usr/sbin/ifup "$@"; then
            return 0
        fi
        sleep 2
    done
    echo "ERROR: ifup failed after 3 attempts: $*" >&2
    return 1
}
trap 'trap - EXIT HUP INT TERM; restore_ports "$@"; exit 1' EXIT HUP INT TERM
echo "ifdown: $*"
timeout --kill-after=5s 30s /usr/sbin/ifdown "$@"
down_rc=$?
if [ "$down_rc" -eq 0 ]; then sleep 7; fi
echo "ifup: $*"
restore_ports "$@"
up_rc=$?
trap - EXIT HUP INT TERM
if [ "$up_rc" -ne 0 ]; then exit "$up_rc"; fi
if [ "$down_rc" -ne 0 ]; then
    echo "ERROR: ifdown failed; ifup recovery succeeded" >&2
    exit "$down_rc"
fi
echo "Port bounce complete; ifup succeeded."
'''


def _peer_names(peers):
    """Interface-name peers of a list- or mapping-form 'peers' value."""
    names = []
    for name in (peers if isinstance(peers, (dict, list)) else ()):
        if not isinstance(name, str):
            continue
        try:
            ipaddress.ip_address(name)
        except ValueError:
            names.append(name)
    return names


def fabric_ports(config, bgp_profiles):
    """Ports of one host that never carry a sw_port_profile and are never bounced.

    Returns {port: reason} for every interface the role renders as a BGP
    unnumbered neighbor and for every mlag.peerlink_members entry. The peer
    sources follow routing_configs.j2: vrfs.<vrf>.bgp.peers, the peer-groups of
    the VRF's bgp_profile, and per-host peer_group_overrides that replace a
    peer-group's peers. Peers named by an IP address are numbered neighbors,
    not ports.
    """
    ports = {}
    config = config if isinstance(config, dict) else {}
    bgp_profiles = bgp_profiles if isinstance(bgp_profiles, dict) else {}
    vrfs = config.get("vrfs")
    for vrf_name, vrf in (vrfs.items() if isinstance(vrfs, dict) else ()):
        bgp = vrf.get("bgp") if isinstance(vrf, dict) else None
        if not isinstance(bgp, dict):
            continue
        names = _peer_names(bgp.get("peers"))
        profile_name = bgp.get("bgp_profile")
        profile = bgp_profiles.get(profile_name) if isinstance(profile_name, str) else None
        groups = profile.get("peer_groups") if isinstance(profile, dict) else None
        overrides = bgp.get("peer_group_overrides")
        if not isinstance(overrides, dict):
            overrides = config.get("bgp_peer_group_overrides")
        if not isinstance(overrides, dict):
            overrides = {}
        for group_name, group in (groups.items() if isinstance(groups, dict) else ()):
            override = overrides.get(group_name)
            if isinstance(override, dict) and override.get("peers"):
                names += _peer_names(override["peers"])
            elif isinstance(group, dict):
                names += _peer_names(group.get("peers"))
        for name in names:
            ports.setdefault(name, f"BGP unnumbered peer in vrf {vrf_name}")
    mlag = config.get("mlag")
    if isinstance(mlag, dict):
        for name in _peer_names(mlag.get("peerlink_members")):
            ports.setdefault(name, "MLAG peerlink member")
    return ports


# get-device reads bgp_profiles.yaml on every call, so the C loader is used
# where PyYAML has it; it builds the same objects as safe_load.
class _ProfilesLoader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    """Safe loader that builds a value with an application tag as plain data."""


def _untagged(loader, _suffix, node):
    # Ansible accepts tags PyYAML does not know (password: !vault | ...,
    # !unsafe '...'). Only peer names are read from the file, so such a value
    # must not make it unreadable. Tags under tag:yaml.org (python/object) do
    # not start with '!' and stay refused; syntax errors still propagate.
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)


_ProfilesLoader.add_multi_constructor("!", _untagged)


def _group_value(root, group, stem, key, conflicts=None):
    if group in {".", ".."} or Path(group).name != group:
        raise ValueError("Invalid inventory group name")
    directory = Path(root) / "inventory" / "group_vars" / group
    values = []
    for suffix in (".yaml", ".yml"):
        path = directory / (stem + suffix)
        if path.is_file():
            with path.open() as stream:
                data = yaml.load(stream, Loader=_ProfilesLoader) or {}
            if not isinstance(data, dict):
                if key == "bgp_profiles":
                    continue  # no named profile key
                raise ValueError(f"Invalid group file {path}")
            # An empty key (vrfs:) is a placeholder and defines nothing.
            if data.get(key) is not None:
                if not isinstance(data[key], dict):
                    raise ValueError(f"Invalid {key} in {path}")
                values.append(data[key])
    if len(values) > 1 and values[0] != values[1]:
        _conflict(f"Conflicting {stem} files in {directory}", conflicts)
    return values[-1] if values else None


def _conflict(message, conflicts):
    if conflicts is None:
        raise ValueError(message)
    if message not in conflicts:
        conflicts.append(message)


def load_bgp_profiles(root):
    return _group_value(root, "all", "bgp_profiles", "bgp_profiles") or {}


def inventory_group(root, host):
    """Primary display group only. Protection considers every membership."""
    groups, _ = inventory_info(root, host)
    return groups[0] if groups else None


def with_group_vrfs(root, host, config, groups=None, conflicts=None):
    """Inherit VRFs and MLAG independently without writing either to host_vars.

    Do not guess Ansible's variable precedence when several groups supply
    competing values. A host-level key (even an empty mapping) wins outright.
    A page that only shows the config passes a list: it then gets the value of
    the first group and the conflicts are added to the list.
    """
    if not isinstance(config, dict):
        return config
    if groups is None:
        groups, _ = inventory_info(root, host)
    merged = config
    for key in ("vrfs", "mlag"):
        if key in config:
            continue
        inherited = None
        for group in dict.fromkeys([*groups, "all"]):
            value = _group_value(root, group, key, key, conflicts)
            if value is None:
                continue
            if inherited is None:
                inherited = value
            elif value != inherited:
                _conflict(f"Conflicting inherited {key} for {host}", conflicts)
        if inherited is not None:
            merged = {**merged, key: inherited}
    return merged


def shadowing_host_vars(root, host):
    """What Ansible loads instead of host_vars/<host>.yaml or .yml, or None.

    Ansible looks for host_vars/<host> itself (a directory, or a file without
    an extension) before any extension and stops at the first hit, so the
    <host>.yaml / <host>.yml that NFA reads and writes is then never loaded.
    Returns 'host_vars/<host>/' for a directory and 'host_vars/<host>' for a file.
    """
    bare = Path(root) / "inventory" / "host_vars" / host
    if not bare.exists():
        return None
    return f"host_vars/{host}/" if bare.is_dir() else f"host_vars/{host}"


def prepare(root, plan_id, limit):
    root = Path(root)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", plan_id):
        raise ValueError("Invalid migration plan ID")
    plan = json.loads((root / ".migrations" / (plan_id + ".json")).read_text())
    if plan.get("id") != plan_id:
        raise ValueError("Migration plan ID does not match its record")
    hosts = [host for host in limit.split(",") if host and host != "localhost"]
    if not hosts or len(set(hosts)) != len(hosts):
        raise ValueError("No devices or duplicate devices in bounce request")
    port_map = {}
    bgp_profiles = load_bgp_profiles(root)
    for host in hosts:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host):
            raise ValueError("Invalid migration host")
        applied = plan.get("changes", {}).get(host, {}).get("applied", [])
        if not applied:
            raise ValueError(f"No applied migration ports for {host}")
        path = root / "inventory" / "host_vars" / (host + ".yaml")
        shadow = shadowing_host_vars(root, host)
        if shadow and (path.exists() or path.with_suffix(".yml").exists()):
            # Same reason as for the two files below: the plan is checked
            # against a file that Ansible does not load.
            edited = path.name if path.exists() else path.with_suffix(".yml").name
            raise ValueError(f"{host} has {shadow} next to {edited}; "
                             f"Ansible loads only {shadow}. Merge them before bouncing ports")
        if path.exists() and path.with_suffix(".yml").exists():
            # The plan is checked against <host>.yaml while Ansible deploys
            # <host>.yml: the ports would go down for a config that never
            # reached the switch.
            raise ValueError(f"{host} has two host_vars files ({host}.yaml and {host}.yml); "
                             f"Ansible loads only {host}.yml. Merge them before bouncing ports")
        if not path.exists():
            path = path.with_suffix(".yml")
        config = yaml.safe_load(path.read_text()) or {}
        fabric = fabric_ports(with_group_vrfs(root, host, config), bgp_profiles)
        ports = []
        for entry in applied:
            section, port = entry.get("section"), entry.get("name")
            if section not in ("interfaces", "bonds") or not isinstance(port, str) or \
                    not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", port):
                raise ValueError(f"Invalid migration port for {host}")
            if port in fabric:
                raise ValueError(f"{host}/{port} is a fabric port ({fabric[port]}) and must not be bounced; "
                                 "deploy without the port bounce")
            current = (config.get(section) or {}).get(port)
            if not isinstance(current, dict) or \
                    (current.get("sw_port_profile") or "") != (entry.get("new") or ""):
                raise ValueError(f"Migration changed since apply: {host}/{port}; refresh the plan")
            if port not in ports:
                ports.append(port)
        port_map[host] = ports
    # The caller holds the same project lock until deployment and bounce
    # finish. A timestamp alone cannot distinguish two runs in one second.
    backups = root / "backups"
    prior_runs = sorted(p.name for p in backups.iterdir()) if backups.exists() else []
    return [{
        "name": f"Restore ports after migration {plan_id}",
        "hosts": hosts, "gather_facts": False, "become": True,
        "vars": {"nfa_bounce_ports": port_map, "nfa_prior_runs": prior_runs},
        "tasks": [{
            "name": "Bounce ports with remote ifup recovery",
            "ansible.builtin.shell": BOUNCE_SCRIPT,
            "args": {"executable": "/bin/bash"},
            "async": 240, "poll": 2,
            "register": "nfa_bounce_result",
        }],
    }, {
        # Ansible otherwise returns rc=0 when no inventory host matches. A
        # successful job requires an observed result from every selected host.
        "name": "Confirm restoration on every selected switch",
        "hosts": "localhost", "connection": "local",
        "gather_facts": False, "become": False,
        "tasks": [{
            "name": "Require a successful ifup result for every device",
            "ansible.builtin.assert": {
                "that": ["item in hostvars",
                         "(hostvars[item].nfa_bounce_result | default({})).get('rc', 1) == 0"],
                "fail_msg": "Port restoration was not confirmed for {{ item }}",
            },
            "loop": hosts,
        }],
    }]


def deployed_hosts(root, hosts, since, prior_runs=None):
    """Split hosts by the deploy result this run recorded for them.

    The deploy playbook writes backups/<run>/<host>-result.json for every host
    that gets past its reachability check, and backups/ keeps the results of
    earlier runs. A host counts as deployed only when a result finished at or
    after `since` (UTC, YYYY-MM-DDTHH:MM:SSZ) has status "applied". Returns
    (applied, skipped) where skipped maps host -> reason.
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    excluded = set(prior_runs or ())
    applied, skipped = [], {}
    for host in hosts:
        latest = None
        for path in (Path(root) / "backups").glob(f"*/{host}-result.json"):
            if path.parent.name in excluded:
                continue
            try:
                result = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(result, dict) or result.get("host") != host or \
                    result.get("playbook") != "deploy":
                continue
            finished = result.get("finished_utc")
            if not isinstance(finished, str) or not UTC_STAMP.fullmatch(finished) or not since <= finished <= now:
                continue
            # Older plans lack a snapshot. A receipt in their start second
            # could still belong to the preceding job.
            if prior_runs is None and finished == since:
                continue
            try:
                datetime.strptime(finished, "%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                continue
            if latest is None or finished > latest["finished_utc"]:
                latest = result
        if latest is None:
            skipped[host] = NO_RESULT
        elif latest.get("status") != "applied":
            skipped[host] = f"deploy result is {json.dumps(latest.get('status'))}"
        else:
            applied.append(host)
    return applied, skipped


def _no_result_at_all(applied, skipped):
    """The sentence for a run that recorded no deploy result for any host, else None.

    The deploy playbook belongs to the project. A run that reached no switch
    and a playbook that never writes result files look the same here, and in
    the second case the switches did get the new config.
    """
    if applied or not skipped or any(reason != NO_RESULT for reason in skipped.values()):
        return None
    return ("Cannot tell which switches were deployed; no port was bounced: this run recorded no deploy "
            f"result for {', '.join(skipped)} (backups/<run>/<host>-result.json). Either every switch was "
            "unreachable or skipped, or the deploy playbook of this project does not write these result files.")


def restrict(playbook_path, root, since):
    """Narrow a prepared bounce playbook to the hosts this run deployed.

    Returns 0 when every host was deployed and 11 when none was (file untouched
    in both cases), 10 after dropping the hosts that were not, and 12 (file
    untouched) when the run recorded no deploy result for any host. Ports
    always come from the prepared snapshot, never from the plan or host_vars.
    """
    if not UTC_STAMP.fullmatch(since):
        raise ValueError("Invalid deploy start time")
    playbook_path = Path(playbook_path)
    playbook = json.loads(playbook_path.read_text())
    ports = playbook[0]["vars"]["nfa_bounce_ports"]
    applied, skipped = deployed_hosts(root, playbook[0]["hosts"], since,
                                      playbook[0]["vars"].get("nfa_prior_runs"))
    unknown = _no_result_at_all(applied, skipped)
    if unknown:
        # "NOT DEPLOYED" would be a false statement here
        print(unknown)
        return 12
    for host, reason in skipped.items():
        print(f"NOT DEPLOYED: {host} - {reason}; ports not bounced: {' '.join(ports[host])}")
    if not skipped:
        return 0
    if not applied:
        return 11
    playbook[0]["hosts"] = applied
    playbook[0]["vars"]["nfa_bounce_ports"] = {host: ports[host] for host in applied}
    playbook[1]["tasks"][0]["loop"] = applied
    playbook_path.write_text(json.dumps(playbook))
    return 10


def not_bounced(playbook_path, root, since):
    """Name what a failed deploy left unbounced; the snapshot is never changed."""
    if not UTC_STAMP.fullmatch(since):
        raise ValueError("Invalid deploy start time")
    playbook = json.loads(Path(playbook_path).read_text())
    ports = playbook[0]["vars"]["nfa_bounce_ports"]
    applied, skipped = deployed_hosts(root, playbook[0]["hosts"], since,
                                      playbook[0]["vars"].get("nfa_prior_runs"))
    unknown = _no_result_at_all(applied, skipped)
    if unknown:
        # Without any result "unreachable or skipped" is a guess: these
        # switches may run the new config
        print(unknown)
    for host in playbook[0]["hosts"]:
        if unknown:
            reason = "no deploy result recorded for this run"
        else:
            reason = skipped.get(host, 'deploy result is "applied" (the switch runs the new config)')
        print(f"NOT BOUNCED: {host} - {reason}; ports not bounced: {' '.join(ports[host])}")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--not-bounced"]:
        try:
            sys.exit(not_bounced(*sys.argv[2:]))
        except Exception as exc:
            print(f"Cannot tell which switches were deployed; no port was bounced: {exc}")
            sys.exit(1)
    if sys.argv[1:2] == ["--applied-only"]:
        try:
            sys.exit(restrict(*sys.argv[2:]))
        except Exception as exc:
            print(f"Cannot tell which switches were deployed; no port was bounced: {exc}")
            sys.exit(1)
    try:
        print(json.dumps(prepare(*sys.argv[1:])))
    except Exception as exc:
        print(f"Cannot prepare port bounce: {exc}", file=sys.stderr)
        sys.exit(1)
