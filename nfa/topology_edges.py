#!/usr/bin/env python3
"""Shared topology-edge and LLDP-neighbor semantics for NFA.

The wiring report and both topology generators must interpret ``topology.dot``
the same way.  This module intentionally implements the small, point-to-point
subset NFA supports while accepting normal DOT conveniences such as quoted or
unquoted identifiers, comments, attributes, semicolons, and multiple statements
on one line.  Edge chains are parsed for an actionable diagnostic, but normal
point-to-point semantics reject their reused middle endpoint.

Every endpoint is a physical ``(device, interface)`` identity.  Reusing one in
more than one configured edge is therefore rejected instead of silently
inflating report totals.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import re
import sys
from typing import Iterable, Iterator, Optional, Sequence


_KNOWN_HOST_SUFFIXES = (".cm.cluster", ".localdomain", ".local")
_LLDP_SEPARATOR_RE = re.compile(r"(?m)^-{20,}\s*$")


class TopologyError(ValueError):
    """Base class for topology input errors suitable for an operator."""


class TopologySyntaxError(TopologyError):
    """The DOT input contains an edge NFA cannot interpret."""


class TopologySemanticError(TopologyError):
    """The DOT input violates point-to-point topology semantics."""


@dataclass(frozen=True)
class TopologyEdge:
    left_device: str
    left_port: str
    right_device: str
    right_port: str
    line: int = 0
    column: int = 0

    def as_tuple(self) -> tuple[str, str, str, str]:
        return (
            self.left_device,
            self.left_port,
            self.right_device,
            self.right_port,
        )


@dataclass(frozen=True)
class LLDPNeighbor:
    local_port: str
    device: Optional[str]
    remote_port: Optional[str]
    said: str = field(default="", compare=False)      # its name as it sent it, or the address of a nameless one
    mac: str = field(default="", compare=False)       # of its port, where it names the port by that


@dataclass(frozen=True)
class _Token:
    kind: str
    value: str
    line: int
    column: int
    quoted: bool = False


def normalize_hostname(name: Optional[str]) -> str:
    """Normalize harmless LLDP hostname decoration while preserving spelling."""
    value = str(name or "").strip().rstrip(".")
    while value:
        folded = value.casefold()
        matched = next(
            (suffix for suffix in _KNOWN_HOST_SUFFIXES if folded.endswith(suffix)),
            None,
        )
        if not matched:
            break
        value = value[: -len(matched)].rstrip(".")
    return value


class DeviceNameResolver:
    """Resolve DNS-style case/FQDN variants to one known canonical spelling.

    A generic FQDN is shortened only when its first label uniquely identifies a
    known name.  Thus ``leaf-01.example.test`` can match configured ``LEAF-01``
    without conflating ``leaf-01.site-a`` and ``leaf-01.site-b``.
    """

    def __init__(self, known_names: Iterable[str] = (), *,
                 managed: Iterable[str] = (), allow_unlisted_fqdn: bool = True):
        self._allow_unlisted_fqdn = allow_unlisted_fqdn
        self.literal_ports: set[tuple[str, str]] = set()
        self.planned_ports: dict[str, dict[str, set[str]]] = {}
        self.planned_peers: dict[str, dict[str, set[str]]] = {}
        managed = list(managed)
        names: list[str] = []
        seen: set[str] = set()
        for raw in known_names:
            value = str(raw or "").strip().rstrip(".")
            if not value:
                continue
            folded = value.casefold()
            if folded in seen:
                continue
            seen.add(folded)
            names.append(value)

        # A known short label can alias one FQDN. A third, short spelling
        # in topology.dot must not merge two hosts from different sites.
        # Harmless LLDP suffixes do not count as additional sites.
        short_identities = {
            name.casefold() for name in names if "." not in name
        }
        fqdn_claims: dict[str, set[str]] = {}
        for name in names:
            if "." in name:
                fqdn = normalize_hostname(name).casefold()
                if "." in fqdn:
                    fqdn_claims.setdefault(fqdn.split(".", 1)[0], set()).add(fqdn)
        short_identities.difference_update(
            short for short, claims in fqdn_claims.items() if len(claims) > 1
        )
        # Two separately managed IPs can legitimately use a short host and
        # its qualified spelling. Keep each exact collection key addressable.
        managed_by_label: dict[str, set[str]] = {}
        for host in managed:
            exact = host.strip().rstrip(".").casefold()
            managed_by_label.setdefault(exact.split(".", 1)[0], set()).add(exact)
        distinct = {host for group in managed_by_label.values() if len(group) > 1
                    for host in group}
        short_identities.difference_update(host.split(".", 1)[0] for host in distinct)
        self._qualified_labels = set(fqdn_claims)
        self._canonical_by_key: dict[str, str] = {}
        self._exact_to_key: dict[str, str] = {}
        canonical_rank: dict[str, tuple[int, int]] = {}
        for position, name in enumerate(names):
            exact_key = name.casefold()
            short_key = name.split(".", 1)[0].casefold()
            normalized_key = normalize_hostname(name).casefold() or exact_key
            canonical_key = (
                short_key
                if "." in name and short_key in short_identities
                else normalized_key
            )
            if exact_key in distinct:
                canonical_key = exact_key
            self._exact_to_key[exact_key] = canonical_key

            # Wiring rows drive scope, rack and alias lookups by inventory
            # name. A shorter spelling from DOT must not replace that identity.
            # For unmanaged peers keep preferring the literal short name.
            if exact_key in managed_by_label.get(short_key, ()):
                rank = (0, position)
            else:
                rank = (1 if "." not in name else 2, position)
            if canonical_key not in canonical_rank or rank < canonical_rank[canonical_key]:
                canonical_rank[canonical_key] = rank
                self._canonical_by_key[canonical_key] = name

        aliases: dict[str, set[str]] = {}
        for name in names:
            exact_key = name.casefold()
            canonical_key = self._exact_to_key[exact_key]
            candidates = {
                exact_key,
                normalize_hostname(name).casefold(),
                canonical_key,
                name.split(".", 1)[0].casefold(),
            }
            for candidate in candidates:
                if candidate:
                    aliases.setdefault(candidate, set()).add(canonical_key)
        self._unique_aliases = {
            alias: next(iter(keys)) for alias, keys in aliases.items() if len(keys) == 1
        }
        self.managed = {self.key(name) for name in managed}

    def key(self, name: Optional[str], near: Optional[str] = None) -> str:
        """*near* is the device that hears the name: two sites can have a leaf-01 each."""
        raw = str(name or "").strip().rstrip(".")
        if not raw:
            return ""
        folded = raw.casefold()
        if folded in self._exact_to_key:
            return self._exact_to_key[folded]
        normalized = normalize_hostname(raw).casefold()
        if normalized in self._unique_aliases:
            return self._unique_aliases[normalized]
        short, dot, _ = normalized.partition(".")
        # leaf-01.site-a.example.com is leaf-01.site-a, and no other known name
        longer = normalized
        while longer.count(".") > 1:
            longer = longer.rpartition(".")[0]
            if longer in self._exact_to_key:
                return self._exact_to_key[longer]
        # Without a domain it is the one of the site of whoever hears it
        site = normalize_hostname(near).casefold().partition(".")[2]
        if not dot and site and f"{short}.{site}" in self._exact_to_key:
            return self._exact_to_key[f"{short}.{site}"]
        # A first label may complete a short name, never replace one
        # explicit DNS domain with another, even with only one known site.
        if dot and (not self._allow_unlisted_fqdn or short in self._qualified_labels):
            return normalized
        return self._unique_aliases.get(short, normalized)

    def is_known(self, name: Optional[str]) -> bool:
        return str(name or "").casefold() in self._exact_to_key

    def canonical(self, name: Optional[str], near: Optional[str] = None) -> str:
        raw = str(name or "").strip().rstrip(".")
        if not raw:
            return ""
        key = self.key(raw, near)
        # Preserve an unknown device's advertised spelling for diagnostics.  A
        # known FQDN/case variant still resolves to the configured canonical name.
        return self._canonical_by_key.get(key, raw)


def canonicalize_device_names(
    names: Iterable[str], authoritative_names: Iterable[str]
) -> set[str]:
    """Map name variants onto authoritative spellings without inventing aliases."""
    resolver = DeviceNameResolver(authoritative_names)
    canonical: set[str] = set()
    for name in names:
        resolved = resolver.canonical(name)
        if resolved:
            canonical.add(resolved)
    return canonical


def parse_endpoint_hosts(devices_yaml_path):
    """
    Parse endpoint_hosts from devices.yaml file.
    Returns exact hostnames and patterns.
    Patterns are entries containing '*' (e.g., *dgx*, spine-*)

    devices.yaml format:
        endpoint_hosts:
          - exact-hostname
          - "*dgx*"        # pattern
          - "firewall*"    # pattern
    """
    import fnmatch
    import yaml

    host_names = set()
    patterns = []
    try:
        with open(devices_yaml_path, 'r') as file:
            config = yaml.safe_load(file)

        endpoint_hosts = config.get('endpoint_hosts', [])
        if not endpoint_hosts:
            return host_names, patterns

        for entry in endpoint_hosts:
            if not entry or not isinstance(entry, str):
                continue
            entry = entry.strip()
            if '*' in entry:
                # Convert glob pattern to regex (fnmatch escapes other
                # regex metacharacters so one bad entry cannot abort the run)
                try:
                    patterns.append(re.compile(fnmatch.translate(entry), re.IGNORECASE))
                except re.error as exc:
                    print(f"Warning: skipping invalid endpoint_hosts pattern '{entry}': {exc}")
            else:
                host_names.add(entry)
    except (FileNotFoundError, yaml.YAMLError):
        pass
    return host_names, patterns

def advertised_names(directory, literal_ports=None):
    """Read unaliased identities, and where each was heard, before resolving any device."""
    names = {}
    raw = DeviceNameResolver()
    for filename in os.listdir(directory):
        if not filename.endswith("_lldp_result.ini"):
            continue
        try:
            with open(os.path.join(directory, filename), encoding="utf-8", errors="replace") as stream:
                content = stream.read()
                owner = filename[:-len("_lldp_result.ini")]
                if literal_ports is not None:
                    # Only hyphenated ports can be confused with a prefix.
                    for section in re.findall(r"===PORT_STATUS_START===(.*?)===PORT_STATUS_END===",
                                              content, re.DOTALL)[-1:]:
                        for line in section.splitlines():
                            parts = line.split()
                            if len(parts) >= 2 and "-" in parts[0]:
                                literal_ports.add((owner, parts[0]))
                for peer in iter_lldp_neighbors(content, resolver=raw):
                    if literal_ports is not None and "-" in peer.local_port:
                        literal_ports.add((owner, peer.local_port))
                    if peer.device and not is_eth0(peer.local_port) and not is_eth0(peer.remote_port):
                        names.setdefault(peer.device, set()).add(
                            (owner, port_key(peer.local_port), port_key(peer.remote_port)))
        except FileNotFoundError:
            continue
    return names


def collection_resolver(directory, configured, managed, planned):
    """Use the same host aliases and literal interface evidence on every page."""
    literal_ports = set()
    planned = list(planned)
    names = advertised_names(directory, literal_ports)
    resolver = observation_resolver(
        configured, _planned_domains(names, planned, DeviceNameResolver(configured, managed=managed)),
        managed=managed)
    for a, p, b, q in planned:
        if "-" in p:
            literal_ports.add((a, p))
        if "-" in q:
            literal_ports.add((b, q))
        for device, port, peer, far in ((a, p, b, q), (b, q, a, p)):
            resolver.planned_ports.setdefault(resolver.key(device), {}).setdefault(port_key(port), set()).add(far)
            resolver.planned_peers.setdefault(resolver.key(device), {}).setdefault(port_key(port), set()).add(peer)
    resolver.literal_ports = {(resolver.key(owner), port) for owner, port in literal_ports}
    return resolver, set(names)


def _host_label(name):
    return normalize_hostname(name).casefold().partition(".")[0]


def _planned_domains(heard, planned, owners):
    """Drop a second DNS domain that is heard only away from a host's own cables.

    A BMC can share the short name of its server under a domain of its own.
    That is not a second site: the cables planned for the name show which
    domain belongs to it. Cables with the planned remote port come first, so
    a BMC port planned under the server's name does not count either.
    """
    cables = {}
    for a, p, b, q in planned:
        cables.setdefault(_host_label(b), set()).add((owners.key(a), port_key(p), port_key(q)))
        cables.setdefault(_host_label(a), set()).add((owners.key(b), port_key(q), port_key(p)))
    ports = {label: {cable[:2] for cable in own} for label, own in cables.items()}
    confirmed = {}
    for name, places in heard.items():
        domain = normalize_hostname(name).casefold()
        label = _host_label(name)
        if "." not in domain or label not in cables:
            continue
        for owner, local, remote in places:
            place = (owners.key(owner), local)
            if place in ports[label]:
                exact = (*place, remote) in cables[label]
                confirmed.setdefault(label, {}).setdefault(exact, set()).add(domain)
    own = {label: found.get(True) or found[False] for label, found in confirmed.items()}
    return {name for name in heard if "." not in (domain := normalize_hostname(name).casefold())
            or domain in own.get(_host_label(name), (domain,))}


def observation_resolver(configured, observed, *, managed=()):
    """A configured site pins a short label. Otherwise consider all raw sites.

    Do not feed a foreign advertisement back into a pinned name's aliases.
    Where the configuration is silent, two observed domains must stay distinct.
    """
    names = list(configured)
    pinned = {value.split(".", 1)[0] for name in names
              if "." in (value := normalize_hostname(name).casefold())}
    names.extend(name for name in sorted(set(observed))
                 if normalize_hostname(name).casefold().split(".", 1)[0] not in pinned)
    return DeviceNameResolver(names, managed=managed)


def endpoint_inventory(managed, explicit, discovered, planned, resolver=None):
    """Resolve all endpoint aliases together, keeping inventory spelling first."""
    resolver = resolver or DeviceNameResolver([*managed, *sorted(explicit), *sorted(discovered), *sorted(planned)])
    names = {resolver.key(name): name for name in managed}
    for name in [*sorted(explicit), *sorted(discovered)]:
        names.setdefault(resolver.key(name), name)
    return ({names[resolver.key(name)] for name in explicit}, set(names.values()) - set(managed))


def managed_addresses(devices_yaml_path):
    """Return validated names and addresses, or None for legacy assets-only input."""
    try:
        from parse_devices import get_all_devices, load_devices_yaml
    except ImportError:
        from nfa.parse_devices import get_all_devices, load_devices_yaml
    try:
        config = load_devices_yaml(devices_yaml_path)
        if "devices" not in config:
            return None
        return {host: address for address, _user, host, _role in get_all_devices(config)}
    except SystemExit as exc:
        raise RuntimeError("Could not load managed devices.yaml inventory") from exc


def inventory_details(assets, addresses):
    """Assets enrich current devices, never define membership when inventory exists."""
    if addresses is None:
        return assets
    resolver = DeviceNameResolver([*addresses, *assets], managed=addresses)
    by_name = {resolver.key(name): info for name, info in assets.items()}
    return {name: {**by_name.get(resolver.key(name), {}), "primaryIP": address}
            for name, address in addresses.items()}


def normalize_port_name(port: Optional[str]) -> str:
    """Normalize LLDP punctuation without changing case-sensitive interface IDs."""
    return str(port or "").strip().strip(",")


def port_key(port: Optional[str]) -> str:
    """Interface names remain case-sensitive on Linux and network operating systems."""
    return normalize_port_name(port)


# One port in the words of its maker: Ethernet1/49, Eth1/49 and Et1/49, HundredGigE1/0/1 and Hu1/0/1
_LONG_PORT_NAMES = (
    ("ethernet", r"ethernet|eth|et"), ("1g", r"gigabitethernet|gige|gi"), ("10g", r"tengigabitethernet|tengige|te"),
    ("25g", r"twentyfivegigabitethernet|twentyfivegige|twe"), ("40g", r"fortygigabitethernet|fortygige|fo"),
    ("50g", r"fiftygigabitethernet|fiftygige|fi"), ("100g", r"hundredgigabitethernet|hundredgige|hu"),
    ("200g", r"twohundredgigabitethernet|twohundredgige|th"), ("400g", r"fourhundredgigabitethernet|fourhundredgige|f"),
)


def port_words(port: Optional[str]) -> tuple[str, str]:
    """(kind, number) of a port name, so that the long and the short form of one name are equal."""
    kind, number = re.fullmatch(r"([^\d]*)(.*)", normalize_port_name(port).casefold()).groups()
    for word, forms in _LONG_PORT_NAMES:
        if re.fullmatch(forms, kind):
            return word, number
    return kind, number


def is_same_port(planned: Optional[str], heard: Optional[str]) -> bool:
    """A plan often has the number alone, 1/0/24 for GigabitEthernet1/0/24, and some makes say no more."""
    (kind, number), (other, its) = port_words(planned), port_words(heard)
    return number == its and (kind == other or "/" in number and not (kind and other))


def can_be_compared(planned: Optional[str], heard: Optional[str]) -> bool:
    """Whether two names that differ are two ports, and no port that is counted in two ways, etp1 and Ethernet0."""
    (kind, number), (other, its) = port_words(planned), port_words(heard)
    return ("/" in number) == ("/" in its) and (
        kind == other or len(kind) == len(other) == 1 or "/" in number and (number != its or not (kind and other)))


def disputed_ports(advertised_ports, resolver):
    """Find ports claimed by multiple peers without a unique return observation."""
    incoming = {}
    outgoing = {}
    for device, ports in advertised_ports.items():
        for local, peers in ports.items():
            if is_eth0(local):
                continue
            source = (resolver.key(device), port_key(local))
            for name, port in peers:
                if not name or not port or is_eth0(port):
                    continue
                target = (resolver.key(name), port_key(port))
                outgoing.setdefault(source, set()).add(target)
                incoming.setdefault(target, set()).add(source)
    # With an unambiguous local observation, the normal per-cable mismatch
    # check rejects only stale peers, leaving a reciprocal cable usable.
    return {port for port, sources in incoming.items()
            if len(sources) > 1 and len(outgoing.get(port, ())) != 1}


def cannot_be_compared(device, port, planned, planned_is_switch, resolver):
    """Whether what a port hears neither confirms nor refutes its planned cable.

    The firmware of a network card speaks LLDP without a name, or with that of the card: it does
    not tell one server from another. ESXi, Windows and some routers call their port "port 12 on
    dvSwitch DSwitch-Prod" or 541, which is no interface. A switch that NFA reads names both.
    """
    return not port and not planned_is_switch and (not device or resolver.key(device) == resolver.key(planned))


def expected_link_state(link, advertised_ports, resolver, disputed=frozenset()):
    """Distinguish an up but silent LLDP port from an outage or a wiring mismatch."""
    state = link["is_missing"]
    # A neighbour may still cache the last advertisement after carrier loss.
    if any(link[end + "PortStatus"] == "DOWN" for end in ("src", "tgt")):
        return "fail" if state == "fail" else "yes"
    no_lldp = False
    for end, other in (("src", "tgt"), ("tgt", "src")):
        if (resolver.key(link[end + "Device"]), port_key(link[end + "IfName"])) in disputed:
            link["conflict"] = True
            return "fail" if state == "fail" else "yes"
        observed = advertised_ports.get(link[end + "Device"])
        if observed is None:
            continue
        status = link[end + "PortStatus"]
        planned = link[other + "Device"]
        peers = [peer for peer in observed.get(port_key(link[end + "IfName"])) or ()
                 if not cannot_be_compared(*peer, planned, resolver.key(planned) in resolver.managed, resolver)]
        if peers:
            # A stale one-way report cannot override a contradictory peer.
            # Partial advertisements still distinguish a busy port from silence.
            expected = (resolver.key(link[other + "Device"]), port_key(link[other + "IfName"]))
            if state == "yes" or any(
                    (resolver.key(name), port) != expected
                    for name, port in peers):
                if state == "fail":
                    # Keep the unexpected alarm without routing through the stale port.
                    link["conflict"] = True
                    return "fail"
                return "yes"
        elif status == "UP" and state != "fail":
            no_lldp = True
    return "no_lldp" if no_lldp else state


def is_eth0(port: Optional[str]) -> bool:
    return normalize_port_name(port).casefold() == "eth0"


# What a plan calls the management port of a switch or a server, which says "eth0" itself
_MANAGEMENT_PORT = re.compile(r"mgmt|bmc\d*$|^(?:management\d*|eth0|ma1|me0|ipmi|idrac|ilo|oob|rj-?45)$", re.IGNORECASE)
# server01.bmc.example.com
BMC_NAME = re.compile(r"^[^.]+\.(?:[^.]+\.)*(?:bmc|ipmi|idrac|ilo|oob|mgmt)(?:\.|$)", re.IGNORECASE)


def data_neighbors(neighbors, planned, devices, resolver):
    """Leave out what stands on an eth0: management has no cable in the fabric.

    Unless it is the only neighbor of a port that is *planned* ({port: far ports}) for a data port,
    and a device of the plan: then somebody has taken the wrong socket. A BMC that speaks from its
    eth0 while its server is off is none of them.
    """
    neighbors = list(neighbors)
    others = {peer.local_port for peer in neighbors if not is_eth0(peer.remote_port)}
    for peer in neighbors:
        if is_eth0(peer.local_port):
            continue
        if is_eth0(peer.remote_port):
            meant = planned.get(port_key(peer.local_port))
            if (not meant or any(map(_MANAGEMENT_PORT.search, meant)) or peer.local_port in others
                    or BMC_NAME.search(peer.said) or resolver.key(peer.device) not in devices):
                continue
        yield peer


def _strip_device_prefix(port: str, known_device_names: Iterable[str]) -> str:
    best = ""
    folded_port = port.casefold()
    for raw_name in known_device_names:
        name = str(raw_name or "").strip().rstrip(".")
        for candidate in (name, normalize_hostname(name)):
            prefix = candidate + "-"
            if candidate and folded_port.startswith(prefix.casefold()) and len(prefix) > len(best):
                best = prefix
    return port[len(best) :] if best else port


def _looks_like_a_port(word: str) -> bool:
    """swp1s0, xe-0/0/0, Ethernet1/1, enp1s0f0np0, 1/1/c1. A description is free text: "LEAF01_swp1", "agreed"."""
    return bool(re.fullmatch(r"(?:[A-Za-z]+(?:-[A-Za-z]+)?-?)?\d+(?:[a-z]{1,2}\d+)*(?:[-/.:][a-z]?\d+(?:[a-z]{1,2}\d+)*)*", word))


def normalize_advertised_port(
    port_id: Optional[str],
    port_description: Optional[str],
    known_device_names: Iterable[str] = (),
    own_names: Iterable[str] = (),
    free_text: bool = False,
    planned: Iterable[str] = (),
) -> Optional[str]:
    """Select and normalize one remote interface from LLDP TLVs consistently.

    A description can have one of the *own_names* of the device in front of its port, which stays here.
    Beside a MAC address it is the name of the interface, whatever that looks like ("storage_a"). As
    *free_text*, beside a name of the maker's own, it is what somebody typed, or the *planned* port.
    """
    candidate = normalize_port_name(port_id)
    if not candidate:
        description = str(port_description or "").strip()
        as_match = re.search(r"\bas\s+(\S+)", description, re.IGNORECASE)
        if as_match:
            candidate = normalize_port_name(as_match.group(1))
        elif description and not any(char.isspace() for char in description):
            candidate = normalize_port_name(description)
        # The aggregate report is whitespace-delimited.  A prose PortDescr
        # is not a safe interface identity and must remain explicitly unknown.
        if free_text and candidate not in planned and (candidate.isdecimal() or not _looks_like_a_port(_strip_device_prefix(candidate, [*known_device_names, *own_names]))):
            candidate = ""
    if not candidate or candidate.upper().startswith("TLV"):
        return None
    return _strip_device_prefix(candidate, known_device_names)


# What Cumulus calls the reasons, /etc/iproute2/protodown_reasons.d
_SHUT_REASONS = {
    "bpduguard": "BPDU guard", "clag": "MLAG", "frr": "FRR", "link-tracking": "link tracking",
    "linkflap": "link flap protection", "portsecurity": "port security",
}


def parse_shut_ports(content):
    """{port: why} of the ports that a switch holds down itself, from its raw file."""
    block = content.partition("===PORT_SHUT_START===")[2].partition("===PORT_SHUT_END===")[0]
    shut = {}
    for port, reasons in re.findall(r"^(\S+) ([\w,-]{1,100})$", block, re.M):
        shut[port] = ", ".join(_SHUT_REASONS.get(name, name) for name in reasons.split(",") if name)
    return shut


ADMIN_DOWN = "administratively down"


def parse_idle_ports(content):
    """({ports that somebody has shut}, {ports that have had no link since the switch started}), from its raw file."""
    block = content.partition("===PORT_IDLE_START===")[2].partition("===PORT_IDLE_END===")[0]
    return ({port for port, flags in re.findall(r"^(\S+)/flags:0x([0-9a-f]{1,8})$", block, re.M) if not int(flags, 16) & 1},
            set(re.findall(r"^(\S+)/carrier_up_count:0$", block, re.M)))


def add_shut_ports(links, directory, resolver):
    """Give every end of a link that its own switch holds down, or that somebody has shut there, the reason."""
    shut = {}
    for path in Path(directory).glob("*_lldp_result.ini"):
        content = path.read_text(encoding="utf-8", errors="replace")
        ports = {**dict.fromkeys(parse_idle_ports(content)[0], ADMIN_DOWN), **parse_shut_ports(content)}
        if ports:
            shut[resolver.key(path.name.removesuffix("_lldp_result.ini"))] = ports
    for link in links if shut else ():
        for side in ("src", "tgt"):
            reason = shut.get(resolver.key(link[side + "Device"]), {}).get(link[side + "IfName"])
            if reason:
                link[side + "PortShut"] = reason


def add_neighbors_seen(links, advertised_ports, resolver):
    """Give each port whose planned cable is missing the neighbor that it reports in its place.

    The minimal map leaves out a device that NFA does not know, and said of such
    a port only that it is up.
    """
    for link in links:
        for side, other in (("src", "tgt"), ("tgt", "src")) if link["is_missing"] in ("yes", "no_lldp") else ():
            planned = resolver.key(link[other + "Device"]), port_key(link[other + "IfName"])
            peers = (advertised_ports.get(link[side + "Device"]) or {}).get(port_key(link[side + "IfName"])) or ()
            seen = sorted(" ".join(filter(None, (peer[0] or "a neighbor without a name", peer[1]))) for peer in peers if resolver.key(peer[0]) != planned[0])
            if seen and link[side + "PortStatus"] != "DOWN":
                # The BMC of the planned server speaks on its port as well: the cable is right
                right = [" ".join(peer) for peer in peers if (resolver.key(peer[0]), peer[1]) == planned]
                link[side + "PortSees"] = (right[0] + " as planned, and to " if right else "") + ", ".join(seen)


def not_on_map(heard, nodes, resolver):
    """What the switches hear and the map does not draw: "leaf-07<tab>swp9<tab>visitor<tab>eth0".

    A switch that nobody knows of stood on no page, unless somebody asked just this leaf for its
    neighbors. A port where a device of the map answers as well has its cable on the map.
    """
    drawn = {resolver.key(node["name"]) for node in nodes}
    rows = [(device, port, name or "a neighbor without a name", its) for (device, port), peers in heard.items()
            if resolver.key(device) in drawn and not any(resolver.key(name) in drawn for name, _port in peers) for name, its in peers]
    natural = lambda text: [(0, int(part), "") if part.isdecimal() else (1, 0, part.lower()) for part in re.split(r"(\d+)", text) if part]
    return ["\t".join(part.replace("\t", " ") for part in row)
            for row in sorted(rows, key=lambda row: [natural(part) for part in row])]


def iter_lldp_neighbors(
    content: str,
    *,
    resolver: Optional[DeviceNameResolver] = None,
    known_device_names: Iterable[str] = (),
    cards=None,
    owner: Optional[str] = None,
) -> Iterator[LLDPNeighbor]:
    """Yield normalized neighbor records from one ``lldpctl`` capture, that of the switch *owner*.

    The LLDP agent in a NIC's firmware sends neither a system name nor an
    interface name, or calls itself "Broadcom Adv. Dual 25Gb Ethernet". Next to
    the host's own record on the same port it says nothing about the cable, so
    it must not make the port ambiguous. Alone it is the host that *cards* knows
    its address from (learn_cards).
    """
    records = []
    for record, anonymous in _lldp_records(content, resolver, known_device_names, owner):
        known = (cards or {}).get(record.mac) if anonymous and record.mac else None
        if known and known[0]:
            device = resolver.canonical(known[0]) if resolver else known[0]
            record, anonymous = replace(record, device=device, remote_port=known[1]), False
        records.append((record, anonymous))
    identified = {record.local_port for record, _ in records if record.device}
    return (record for record, anonymous in records
            if not anonymous or record.local_port not in identified)


CARD_SECONDS = 7 * 86400


def learn_cards(heard, before, now):
    """The network cards that speak LLDP beside their host: {address of the port: [host, port, last time]}.

    Where both use one address, lldpd keeps the frame that came last: the host in one scan and a
    neighbor without a name in the next. The card is remembered, and the name that came from its
    address. *heard* are the neighbors of this scan as [address, host or None, port or None], a list.
    """
    cards = {mac: list(known) for mac, known in (before or {}).items() if now - known[2] < CARD_SECONDS}
    for mac, device, port in heard:
        if mac and not device and not port:
            cards[mac] = [*cards.get(mac, [None, None])[:2], now]
    names = {}
    for mac, device, port in heard:
        if mac in cards and device and port:
            names.setdefault(mac, set()).add((device, port))
    for mac, found in names.items():
        # Two ports of one address, such as those of a bond, say nothing about either
        cards[mac] = [*(found.pop() if len(found) == 1 else (None, None)), now]
    return cards


def read_cards(path):
    """What learn_cards() left in the LLDP sidecar at *path*."""
    try:
        with open(path, encoding="utf-8") as stream:
            cards = json.load(stream).get("cards")
        return {mac: [device, port, float(at)] for mac, (device, port, at) in cards.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _lldp_records(content, resolver, known_device_names, owner=None):
    known_names = tuple(known_device_names)
    if resolver is None:
        resolver = DeviceNameResolver(known_names)
    own_plan, own_peers = (plan.get(resolver.key(owner), {}) for plan in (resolver.planned_ports, resolver.planned_peers))
    for section in _LLDP_SEPARATOR_RE.split(content):
        interface_match = re.search(r"Interface:\s*([^\s,]+)", section, re.IGNORECASE)
        if not interface_match or "\ufffd" in interface_match.group(1):
            continue
        sys_name_match = re.search(r"SysName:\s*([^\r\n]+)", section, re.IGNORECASE)
        # Dell OS9 writes "TenGigabitEthernet 0/12"
        port_id_match = re.search(
            r"PortID:\s+(?:ifname|ifalias)\s+([A-Za-z]+ (?=\d[\d/.:]*[ \t]*$)\S+|\S+)", section, re.IGNORECASE | re.MULTILINE
        )
        port_description_match = re.search(
            r"PortDescr:\s*([^\r\n]+)", section, re.IGNORECASE
        )
        # CDP, which a Nexus speaks when LLDP is off, puts the serial number behind the name
        raw_device = re.sub(r"\([A-Z]{3}[A-Z0-9]{8}\)$", "", sys_name_match.group(1).strip()) if sys_name_match else ""
        # A plan can write "Core Switch 1" with dashes only
        words = raw_device.split()
        raw_device = next((name for name in ("-".join(words), "_".join(words)) if len(words) > 1 and resolver.is_known(name)), raw_device)
        # Two sites have a border01 each, and a cable between them: the plan says which one is heard here
        local_port = port_key(interface_match.group(1))
        raw_device = next((name for name in sorted(own_peers.get(local_port, ()))
                           if name.casefold().startswith(raw_device.casefold().rstrip(".") + ".")), raw_device) if raw_device else ""
        # devices.yaml and the aggregate schema both require one hostname token.
        # Preserve the neighbor as Unknown in validation, but never serialize a
        # prose/malformed SysName into multiple report columns.
        device = (
            resolver.canonical(raw_device, near=owner)
            if raw_device and "\ufffd" not in raw_device and not any(char.isspace() for char in raw_device)
            else None
        )
        prefix_names = tuple(name for name in (raw_device, device) if name)
        # A qualified SysName may advertise <short>-swp1. Require a
        # unique short identity, except for the legacy management convention.
        short = raw_device.partition(".")[0]
        if short and (resolver.key(short) == resolver.key(device) or
                      (port_id_match and port_id_match.group(1).casefold() == short.casefold() + "-eth0")):
            prefix_names += (short,)
        description = port_description_match.group(1) if port_description_match else None
        # SONiC and ACI send "local etp1" or "local Eth1/1" beside a name or a description. A number is
        # the port of a ProCurve, and means nothing on a Juniper: the plan has it or not.
        local_id = re.search(r"PortID:\s+local\s+(\S+)[ \t]*$", section, re.IGNORECASE | re.MULTILINE)
        planned = sorted(own_plan.get(local_port, ()))
        remote_port = normalize_advertised_port(
            port_id_match.group(1).replace(" ", "") if port_id_match else None, description, own_names=prefix_names,
            free_text=bool(local_id), planned=planned)
        names = [remote_port] if remote_port else []
        if local_id:
            word = normalize_port_name(local_id.group(1))
            if word.isdecimal():
                names = [word] if any(port.isdecimal() for port in planned) or word == (description or "").strip() else names
            elif _looks_like_a_port(word) or word.casefold() in (port.casefold() for port in planned):
                names.append(word)
            names = [name for name in names if not resolver.is_known(name)]
        # RouterOS puts the bridge in front, "bridge/sfp28-1"
        spelled = [*names, *(tail for name in names for tail in [name.rpartition("/")[2]] if tail != name and tail[0:1].isalpha())]
        meant = next((port for port in planned for name in spelled if is_same_port(port, name)), None)
        if not meant and local_id and planned:
            # Nobody can tell a port that its maker counts in another way from a wrong one
            names = [name for name in names if any(can_be_compared(port, name) for port in planned)]
        remote_port = meant or next(iter(names), None)
        if remote_port and (resolver.key(device), remote_port) not in resolver.literal_ports:
            remote_port = _strip_device_prefix(remote_port, prefix_names)
        yield LLDPNeighbor(
            local_port=normalize_port_name(interface_match.group(1)),
            device=device or None,
            remote_port=None if "\ufffd" in (remote_port or "") else remote_port,
            said=raw_device or (re.search(r"ChassisID:\s*\S+\s+(\S+)", section) or ("", ""))[1],
            mac=(re.search(r"PortID:\s+mac\s+(\S+)", section) or ("", ""))[1].lower(),
        ), not remote_port and not device and "\ufffd" not in raw_device


# As a word processor or a mail program writes them. They are no quotes here:
# "leaf-01" in them would be another device, one that no switch ever names.
_TYPOGRAPHIC_QUOTES = re.compile("[\u201c\u201d\u201e\u201f\u00ab\u00bb]")


def _tokenize(content: str, source: str) -> list[_Token]:
    tokens: list[_Token] = []
    index = 0
    line = 1
    column = 1
    length = len(content)

    def advance(character: str) -> None:
        nonlocal line, column
        if character == "\n":
            line += 1
            column = 1
        else:
            column += 1

    while index < length:
        char = content[index]
        if char.isspace() or char == "\ufeff":  # the mark Windows puts before a text
            advance(char)
            index += 1
            continue

        if char == "#":
            while index < length and content[index] != "\n":
                advance(content[index])
                index += 1
            continue
        if char == "/" and index + 1 < length and content[index + 1] == "/":
            while index < length and content[index] != "\n":
                advance(content[index])
                index += 1
            continue
        if char == "/" and index + 1 < length and content[index + 1] == "*":
            start_line, start_column = line, column
            advance(char)
            advance(content[index + 1])
            index += 2
            while index + 1 < length and content[index : index + 2] != "*/":
                advance(content[index])
                index += 1
            if index + 1 >= length:
                raise TopologySyntaxError(
                    f"{source}:{start_line}:{start_column}: unterminated block comment"
                )
            advance(content[index])
            advance(content[index + 1])
            index += 2
            continue

        start_line, start_column = line, column
        if char == '"':
            index += 1
            advance(char)
            value: list[str] = []
            while index < length:
                current = content[index]
                if current == '"':
                    advance(current)
                    index += 1
                    break
                if current == "\\":
                    if index + 1 >= length:
                        raise TopologySyntaxError(
                            f"{source}:{start_line}:{start_column}: unterminated quoted identifier"
                        )
                    escaped = content[index + 1]
                    advance(current)
                    advance(escaped)
                    index += 2
                    if escaped != "\n":
                        value.append(escaped)
                    continue
                if current in "\r\n":
                    raise TopologySyntaxError(
                        f"{source}:{start_line}:{start_column}: newline in quoted identifier"
                    )
                value.append(current)
                advance(current)
                index += 1
            else:
                raise TopologySyntaxError(
                    f"{source}:{start_line}:{start_column}: unterminated quoted identifier"
                )
            tokens.append(
                _Token("ID", "".join(value), start_line, start_column, quoted=True)
            )
            continue

        if char == "[":
            depth = 1
            index += 1
            advance(char)
            quoted = False
            escaped = False
            while index < length and depth:
                current = content[index]
                if quoted:
                    if escaped:
                        escaped = False
                    elif current == "\\":
                        escaped = True
                    elif current == '"':
                        quoted = False
                else:
                    if current == '"':
                        quoted = True
                    elif current == "[":
                        depth += 1
                    elif current == "]":
                        depth -= 1
                advance(current)
                index += 1
            if depth:
                raise TopologySyntaxError(
                    f"{source}:{start_line}:{start_column}: unterminated attribute list"
                )
            continue

        if content.startswith("--", index):
            tokens.append(_Token("EDGE", "--", start_line, start_column))
            advance("-")
            advance("-")
            index += 2
            continue
        if content.startswith("->", index):
            raise TopologySyntaxError(
                f"{source}:{start_line}:{start_column}: directed edges are unsupported; use '--'"
            )
        punctuation = {":": "COLON", ";": "SEMI", "{": "LBRACE", "}": "RBRACE", ",": "COMMA", "=": "EQUAL"}
        if char in punctuation:
            tokens.append(_Token(punctuation[char], char, start_line, start_column))
            advance(char)
            index += 1
            continue

        value: list[str] = []
        while index < length:
            current = content[index]
            if current.isspace() or current in '"#:;{}[],=':
                break
            if content.startswith("--", index) or content.startswith("//", index) or content.startswith("/*", index):
                break
            value.append(current)
            advance(current)
            index += 1
        if not value:
            raise TopologySyntaxError(
                f"{source}:{start_line}:{start_column}: unsupported character {char!r}"
            )
        name = "".join(value)
        if _TYPOGRAPHIC_QUOTES.search(name):
            raise TopologySyntaxError(
                f"{source}:{start_line}:{start_column}: typographic quote in {name}; write it as \""
            )
        tokens.append(_Token("ID", name, start_line, start_column))

    return tokens


def _parse_endpoint(tokens: Sequence[_Token], index: int):
    if index >= len(tokens) or tokens[index].kind != "ID":
        return None
    if index + 2 >= len(tokens) or tokens[index + 1].kind != "COLON" or tokens[index + 2].kind != "ID":
        return None
    device = tokens[index].value
    port_parts = [tokens[index + 2].value]
    cursor = index + 3
    # Preserve legacy unquoted port IDs containing colons.
    while cursor + 1 < len(tokens) and tokens[cursor].kind == "COLON" and tokens[cursor + 1].kind == "ID":
        port_parts.append(tokens[cursor + 1].value)
        cursor += 2
    port = ":".join(port_parts)
    if not device or not port:
        return None
    return device, port, cursor, tokens[index]


def _validate_braces(tokens: Sequence[_Token], source: str) -> None:
    cursor = 0
    if (cursor < len(tokens) and tokens[cursor].kind == "ID"
            and not tokens[cursor].quoted
            and tokens[cursor].value.casefold() == "strict"):
        cursor += 1
    if (cursor >= len(tokens) or tokens[cursor].kind != "ID"
            or tokens[cursor].quoted
            or tokens[cursor].value.casefold() != "graph"):
        raise TopologySyntaxError(
            f"{source}: topology.dot must start with an undirected 'graph' declaration"
        )
    cursor += 1
    if cursor < len(tokens) and tokens[cursor].kind == "ID":
        cursor += 1
    if cursor >= len(tokens) or tokens[cursor].kind != "LBRACE":
        token = tokens[cursor] if cursor < len(tokens) else None
        location = f":{token.line}:{token.column}" if token else ""
        raise TopologySyntaxError(
            f"{source}{location}: graph declaration must be followed by '{{'"
        )

    header_brace_index = cursor
    depth = 0
    closing_index = None
    for token_index, token in enumerate(tokens[header_brace_index:], header_brace_index):
        if token.kind == "LBRACE":
            depth += 1
        elif token.kind == "RBRACE":
            depth -= 1
            if depth < 0:
                raise TopologySyntaxError(
                    f"{source}:{token.line}:{token.column}: unmatched closing brace"
                )
            if depth == 0:
                closing_index = token_index
                break
    if depth:
        raise TopologySyntaxError(f"{source}: topology graph has unbalanced braces")
    if closing_index is None:
        raise TopologySyntaxError(f"{source}: topology graph is missing a closing brace")
    for token in tokens[closing_index + 1:]:
        if token.kind != "SEMI":
            raise TopologySyntaxError(
                f"{source}:{token.line}:{token.column}: content appears after the top-level graph"
            )


def validate_topology_semantics(
    edges: Sequence[TopologyEdge], *, source: str = "topology.dot", managed=()
) -> None:
    resolver = DeviceNameResolver(
        [*managed, *(device for edge in edges for device in (edge.left_device, edge.right_device))],
        managed=managed,
    )
    seen_edges: dict[tuple[tuple[str, str], tuple[str, str]], TopologyEdge] = {}
    seen_endpoints: dict[tuple[str, str], TopologyEdge] = {}
    for edge in edges:
        for label, value in (
            ("device", edge.left_device),
            ("interface", edge.left_port),
            ("device", edge.right_device),
            ("interface", edge.right_port),
        ):
            if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
                raise TopologySemanticError(
                    f"{source}:{edge.line}: topology {label} {value!r} contains "
                    "whitespace or control characters unsupported by LLDP reports"
                )
        left = (resolver.key(edge.left_device), port_key(edge.left_port))
        right = (resolver.key(edge.right_device), port_key(edge.right_port))
        if left == right:
            raise TopologySemanticError(
                f"{source}:{edge.line}: topology edge connects endpoint "
                f"{edge.left_device}:{edge.left_port} to itself"
            )
        edge_key = tuple(sorted((left, right)))
        previous_edge = seen_edges.get(edge_key)
        if previous_edge is not None:
            raise TopologySemanticError(
                f"{source}:{edge.line}: duplicate topology edge; first defined on "
                f"line {previous_edge.line}"
            )
        for endpoint, display in (
            (left, f"{edge.left_device}:{edge.left_port}"),
            (right, f"{edge.right_device}:{edge.right_port}"),
        ):
            previous = seen_endpoints.get(endpoint)
            if previous is not None:
                raise TopologySemanticError(
                    f"{source}:{edge.line}: endpoint {display} is reused; first used "
                    f"on line {previous.line}"
                )
            seen_endpoints[endpoint] = edge
        seen_edges[edge_key] = edge


def parse_topology_text(
    content: str,
    *,
    source: str = "topology.dot",
    validate_semantics: bool = True,
    managed: Iterable[str] = (),
) -> list[TopologyEdge]:
    if not str(content or "").strip():
        raise TopologySyntaxError(f"{source}: topology.dot cannot be empty")
    tokens = _tokenize(content, source)
    _validate_braces(tokens, source)
    edges: list[TopologyEdge] = []
    consumed_edge_tokens: set[int] = set()
    consumed_endpoint_tokens: set[int] = set()
    index = 0
    while index < len(tokens):
        endpoint = _parse_endpoint(tokens, index)
        if endpoint is None:
            index += 1
            continue
        left_device, left_port, cursor, origin = endpoint
        if cursor >= len(tokens) or tokens[cursor].kind != "EDGE":
            index += 1
            continue
        consumed_endpoint_tokens.update(range(index, cursor))
        while cursor < len(tokens) and tokens[cursor].kind == "EDGE":
            consumed_edge_tokens.add(cursor)
            right = _parse_endpoint(tokens, cursor + 1)
            if right is None:
                token = tokens[cursor]
                raise TopologySyntaxError(
                    f"{source}:{token.line}:{token.column}: edge endpoint must be device:port"
                )
            right_device, right_port, next_cursor, _ = right
            consumed_endpoint_tokens.update(range(cursor + 1, next_cursor))
            edges.append(
                TopologyEdge(
                    left_device=left_device,
                    left_port=left_port,
                    right_device=right_device,
                    right_port=right_port,
                    line=origin.line,
                    column=origin.column,
                )
            )
            left_device, left_port = right_device, right_port
            cursor = next_cursor
        index = cursor

    for token_index, token in enumerate(tokens):
        if token.kind == "EDGE" and token_index not in consumed_edge_tokens:
            raise TopologySyntaxError(
                f"{source}:{token.line}:{token.column}: unsupported topology edge syntax"
            )
        if token.kind == "COLON" and token_index not in consumed_endpoint_tokens:
            raise TopologySyntaxError(
                f"{source}:{token.line}:{token.column}: device:port endpoint is not part of an edge"
            )
    if validate_semantics:
        validate_topology_semantics(edges, source=source, managed=tuple(managed))
    return edges


def parse_topology_file(
    path: str, *, validate_semantics: bool = True, managed: Iterable[str] = ()
) -> list[TopologyEdge]:
    with open(path, "r", encoding="utf-8") as handle:
        return parse_topology_text(
            handle.read(), source=os.path.abspath(path), validate_semantics=validate_semantics,
            managed=managed,
        )


def _main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Validate NFA topology edge semantics")
    parser.add_argument("--validate-stdin", action="store_true")
    parser.add_argument("--inventory", help="Validate using this candidate devices.yaml")
    parser.add_argument("path", nargs="?")
    args = parser.parse_args(argv)
    if not args.validate_stdin and not args.path:
        parser.error("provide a topology path or --validate-stdin")
    try:
        if args.validate_stdin:
            # The editor invokes the installed parser next to its inventory.
            path = args.inventory or os.path.join(os.path.dirname(os.path.abspath(__file__)), "devices.yaml")
            managed = (managed_addresses(path) or {}) if args.inventory or os.path.isfile(path) else {}
            edges = parse_topology_text(sys.stdin.read(), managed=managed)
        else:
            managed = (managed_addresses(args.inventory) or {}) if args.inventory else {}
            edges = parse_topology_file(args.path, managed=managed)
    except (OSError, TopologyError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"validated {len(edges)} topology edge(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
